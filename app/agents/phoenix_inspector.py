"""
PhoenixInspectorAgent — Governance plane, outer loop.

Queries the Arize Phoenix MCP server for real operational data:
  - Recent traces and spans in this project
  - Span annotations (eval scores) and errored spans
  - Prompt versions registered in Phoenix Prompt Hub
  - Datasets and experiment history

Uses Gemini 2.5 Pro to analyse the real failure clusters + current prompt content
and propose a structured improvement proposal. Writes the proposal to the
blackboard's improvement_log.

Runs both inline (end of pipeline) and out-of-band via `python -m app.inspect`.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from typing import Any

from google.genai import types
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field

from app.instrumentation import (
    PhoenixMCPUnavailable,
    SyncPhoenixMCPClient,
    get_gemini_client,
    generate_with_retry,
    get_tracer,
)
from app.instrumentation.model_config import model as _model
from app.instrumentation.phoenix_setup import PROJECT_NAME


class ImprovementProposal(BaseModel):
    agent: str = Field(description="Agent whose prompt should be updated, e.g. EvidenceExtractorAgent")
    change_type: str = Field(description="One of: prompt_update | threshold_change | routing_change")
    rationale: str = Field(description="Why this change addresses the failure pattern, citing real span data")
    suggested_addition: str = Field(description="Concrete text to append to the existing prompt")
    target_metric: str = Field(description="The failing metric this change is meant to lift")
    expected_lift: float = Field(description="Estimated absolute lift in target_metric (0.0–1.0)")
    experiment_dataset: str = Field(description="Phoenix dataset to validate this change against")


class PhoenixInspectorAgent:
    """Real Phoenix-MCP-driven introspection + Gemini-driven proposal."""

    MODEL = _model()

    # Stage → owning agent, used to remap a hallucinated proposal target back
    # onto a real pipeline agent.
    _STAGE_TO_AGENT = {
        "task_framing": "TaskFramerAgent",
        "planning": "PlannerAgent",
        "planning_retrieval": "PlannerRetrieverAgent",
        "retrieval": "RetrieverAgent",
        "normalization": "SourceNormalizerAgent",
        "extraction": "EvidenceExtractorAgent",
        "mapping": "MarketMapperAgent",
        "synthesis": "SynthesisAgent",
        "skeptic": "SkepticAgent",
        "reconciliation": "ReconcilerAgent",
    }
    # The only agent names a proposal may target.
    _VALID_AGENTS = set(_STAGE_TO_AGENT.values()) | {"GenericEvaluatorAgent"}

    def _resolve_agent(self, proposed: str, pattern: dict) -> str:
        """Pin a proposed agent name to a real pipeline agent.

        Gemini sometimes invents agent names (e.g. 'SystemResponseAgent'). If the
        proposal does not name a real agent, remap from the dominant failing stage.
        """
        if proposed in self._VALID_AGENTS:
            return proposed
        return self._STAGE_TO_AGENT.get(
            pattern.get("dominant_stage", ""), "GenericEvaluatorAgent"
        )

    def run(self, blackboard: dict, parent_ctx=None, apply: bool = True) -> dict:
        """
        Run the Phoenix Inspector.

        Args:
            blackboard:  Shared pipeline state dict.
            parent_ctx:  Optional OpenTelemetry context to attach the span to.
            apply:       If True (default), append the proposal to
                         blackboard["improvement_log"].  Set False for a
                         preview/dry-run — the proposal is returned but nothing
                         is written to the log (used by preview_inspection()).
        """
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "PhoenixInspectorAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "PhoenixInspectorAgent")
            span.set_attribute("stage", "phoenix_inspection")
            span.set_attribute("mcp.server", "@arizeai/phoenix-mcp")
            span.set_attribute("mcp.base_url", os.getenv("PHOENIX_BASE_URL", ""))
            span.set_attribute("apply", apply)

            try:
                evidence = self._gather_evidence_via_mcp(span)
            except PhoenixMCPUnavailable as exc:
                span.set_attribute("mcp.error", str(exc))
                print(f"  [PhoenixInspector] MCP unavailable: {exc}")
                return self._empty_proposal(blackboard, reason=str(exc), apply=apply)

            pattern = self._cluster_failures(evidence["failed_spans"])
            span.set_attribute("failure_pattern.name", pattern["pattern_name"])
            span.set_attribute(
                "failure_pattern.affected_span_count", pattern["affected_span_count"]
            )
            scanned = evidence.get("spans_scanned", 0)

            # Nothing genuinely failed → don't invent a fix; report system health.
            if pattern["pattern_name"] == "no_recent_failures":
                proposal = self._healthy_proposal(pattern)
                if apply:
                    blackboard["improvement_log"].append({
                        "timestamp": datetime.now().isoformat(),
                        "run_id": blackboard.get("run_id", ""),
                        "status": "no_action",
                        "reason": "no quality failures found in recent traces",
                    })
                span.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(proposal)[:500])
                print(
                    "\n  ━━ Self-improvement (Arize Phoenix outer loop) ━━━━━━━━━━━━━━━━━━━\n"
                    f"  [PhoenixInspector] scanned {scanned} spans via MCP → 0 quality failures\n"
                    "  [PhoenixInspector] system healthy — no prompt change proposed this cycle\n"
                    "  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
                )
                return proposal

            proposal = self._propose_with_gemini(pattern, evidence, span)
            # Always attach the failure cluster so callers (e.g. the dashboard
            # preview panel) can display it without a separate call.
            proposal["_pattern"] = pattern

            if apply:
                log_entry = {
                    "timestamp": datetime.now().isoformat(),
                    "run_id": blackboard.get("run_id", ""),
                    "pattern": pattern,
                    "proposal": proposal,
                    "evidence_sample": {
                        "failed_span_ids": [
                            _attr(s, "context.span_id") or _attr(s, "span_id") or _attr(s, "id") or ""
                            for s in evidence["failed_spans"][:5]
                        ],
                        "active_prompts": evidence["prompt_summary"],
                        "datasets_available": evidence["datasets_available"],
                    },
                    "status": "proposed",
                }
                blackboard["improvement_log"].append(log_entry)

            span.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(proposal)[:500])
            mode = "apply" if apply else "preview"
            _add = (proposal.get("suggested_addition") or "").strip().replace("\n", " ")
            _add = (_add[:300] + "…") if len(_add) > 300 else _add
            _rat = (proposal.get("rationale") or "").strip().replace("\n", " ")
            _rat = (_rat[:300] + "…") if len(_rat) > 300 else _rat
            _agent = proposal["agent"]
            try:
                from app.agent_pages.page_manager import page_manager as _pm
                _pg = _pm.get_page(_agent)
                _cur = _pg.image_version if _pg else "v1.0"
            except Exception:
                _cur = "v1.0"
            _vp = _cur.lstrip("v").split(".")
            _next = f"v{_vp[0]}.{int(_vp[1]) + 1}" if len(_vp) > 1 and _vp[1].isdigit() else "v1.1"
            print(
                "\n  ━━ Self-improvement (Arize Phoenix outer loop) ━━━━━━━━━━━━━━━━━━━\n"
                f"  [PhoenixInspector] scanned {scanned} spans via MCP → "
                f"{pattern['affected_span_count']} quality failure(s) in "
                f"'{pattern['dominant_stage']}'\n"
                f"  [PhoenixInspector] failure pattern: '{pattern['dominant_metric']}' "
                f"below threshold (avg failing score {pattern['avg_failing_score']:.2f})\n"
                f"  [PhoenixInspector] proposed fix → {_agent} ({proposal['change_type']})\n"
                f"        why:  {_rat}\n"
                f"        add:  \"{_add}\"\n"
                f"        target: {proposal.get('target_metric', '?')} · "
                f"expected lift: +{float(proposal.get('expected_lift', 0.0)):.2f} · "
                f"validate on: {proposal.get('experiment_dataset', '?')}\n"
                f"  [PhoenixInspector] apply → {_agent} prompt {_cur} → {_next} "
                f"(new iteration, re-scored next run) [{mode}]\n"
                "  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
            )
        return proposal

    # ── real MCP-driven evidence gathering ───────────────────────────────────

    def _gather_evidence_via_mcp(self, parent_span) -> dict:
        """Pull the real evidence the proposer will reason over."""
        with SyncPhoenixMCPClient() as mcp:
            parent_span.set_attribute(
                "mcp.available_tools", json.dumps(sorted(mcp.available_tools))
            )

            projects = mcp.list_projects()
            project_name = self._select_project(projects, PROJECT_NAME)
            parent_span.set_attribute("mcp.project_used", project_name or "<none>")

            # Gather BOTH explicitly-errored spans and recent spans, then keep only
            # those carrying a real governance signal (a stage/agent + an eval.*
            # metric). Auto-instrumented LLM error spans (e.g. 429 rate-limit
            # retries) carry no quality signal and would otherwise masquerade as
            # "failures" with stage=unknown / score=0.00.
            raw_spans: list[dict] = []
            try:
                raw_spans += _spans_from_payload(mcp.get_spans(
                    project_identifier=project_name, status_codes=["ERROR"], limit=50,
                ))
            except Exception as exc:
                parent_span.set_attribute("mcp.spans_error", str(exc)[:200])
            try:
                raw_spans += _spans_from_payload(mcp.get_spans(
                    project_identifier=project_name, limit=100,
                ))
            except Exception as exc:
                parent_span.set_attribute("mcp.recent_error", str(exc)[:200])

            # Dedupe by span id, then keep only genuine quality failures.
            seen: set = set()
            deduped: list[dict] = []
            for s in raw_spans:
                sid = (_attr(s, "context.span_id") or _attr(s, "span_id")
                       or _attr(s, "id") or id(s))
                if sid in seen:
                    continue
                seen.add(sid)
                deduped.append(s)
            failed_spans = [s for s in deduped if _is_quality_failure(s)]
            scanned = len(deduped)
            parent_span.set_attribute("mcp.spans_scanned", scanned)

            try:
                prompts_payload = mcp.list_prompts(limit=20)
                prompt_summary = _summarize_prompts(prompts_payload)
            except Exception:
                prompt_summary = []

            try:
                datasets_payload = mcp.list_datasets()
                datasets_available = _names_from_payload(datasets_payload)
            except Exception:
                datasets_available = []

            parent_span.set_attribute("mcp.failed_span_count", len(failed_spans))
            parent_span.set_attribute("mcp.prompt_count", len(prompt_summary))
            parent_span.set_attribute("mcp.dataset_count", len(datasets_available))

            return {
                "project": project_name,
                "failed_spans": failed_spans,
                "spans_scanned": scanned,
                "prompt_summary": prompt_summary,
                "datasets_available": datasets_available,
            }

    # ── analysis ─────────────────────────────────────────────────────────────

    def _cluster_failures(self, failed_spans: list[dict]) -> dict:
        if not failed_spans:
            return {
                "pattern_name": "no_recent_failures",
                "dominant_stage": "none",
                "dominant_metric": "none",
                "affected_span_count": 0,
                "avg_failing_score": 0.0,
            }

        stages: Counter = Counter()
        metrics: Counter = Counter()
        scores: list[float] = []
        for s in failed_spans:
            attrs = _flatten_attrs(s)
            stages[attrs.get("stage") or attrs.get("agent.name") or "unknown"] += 1
            for k, v in attrs.items():
                if k.startswith("eval.") and k != "eval.status" and isinstance(v, (int, float)):
                    metric = k.split(".", 1)[1]
                    metrics[metric] += 1
                    if v < 0.9:
                        scores.append(float(v))

        dominant_stage = stages.most_common(1)[0][0] if stages else "unknown"
        dominant_metric = metrics.most_common(1)[0][0] if metrics else "groundedness"
        avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0

        return {
            "pattern_name": f"{dominant_stage}:{dominant_metric}_failure",
            "dominant_stage": dominant_stage,
            "dominant_metric": dominant_metric,
            "affected_span_count": len(failed_spans),
            "avg_failing_score": avg_score,
        }

    def _propose_with_gemini(
        self, pattern: dict, evidence: dict, parent_span
    ) -> dict:
        """Ask Gemini 2.5 Pro to read the failure pattern + active prompts and propose a fix."""
        tracer = get_tracer()
        client = get_gemini_client()

        prompt = self._build_proposal_prompt(pattern, evidence)
        with tracer.start_as_current_span(
            "llm_call",
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
        ) as llm_span:
            llm_span.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
            llm_span.set_attribute(SpanAttributes.INPUT_VALUE, prompt[:2000])
            try:
                response = generate_with_retry(
                    client,
                    model=self.MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=ImprovementProposal,
                        temperature=0.2,
                    ),
                )
                proposal = json.loads(response.text)
                proposal["agent"] = self._resolve_agent(
                    proposal.get("agent", ""), pattern
                )
                llm_span.set_attribute(
                    SpanAttributes.OUTPUT_VALUE, json.dumps(proposal)[:1000]
                )
            except Exception as exc:
                llm_span.record_exception(exc)
                proposal = self._fallback_proposal(pattern, evidence)

        return proposal

    def _build_proposal_prompt(self, pattern: dict, evidence: dict) -> str:
        return (
            "You are the PhoenixInspectorAgent. You have just queried Arize Phoenix via MCP\n"
            "and gathered real operational data from the running multi-agent system.\n\n"
            "## Failure pattern (real, computed from Phoenix spans)\n"
            f"{json.dumps(pattern, indent=2)}\n\n"
            "## Sample of failed spans (real Phoenix data)\n"
            f"{json.dumps(evidence['failed_spans'][:5], indent=2, default=str)[:2000]}\n\n"
            "## Active prompts registered in Phoenix Prompt Hub\n"
            f"{json.dumps(evidence['prompt_summary'], indent=2)[:1500]}\n\n"
            "## Datasets available for validation\n"
            f"{json.dumps(evidence['datasets_available'])}\n\n"
            "## Your task\n"
            "Propose ONE concrete prompt or threshold change that, if applied, would lift\n"
            "the dominant failing metric. Be specific: name the agent, the metric, the\n"
            "exact text to append to its prompt, and a Phoenix dataset to validate against."
        )

    def _fallback_proposal(self, pattern: dict, evidence: dict) -> dict:
        agent = self._STAGE_TO_AGENT.get(
            pattern["dominant_stage"], "GenericEvaluatorAgent"
        )
        return {
            "agent": agent,
            "change_type": "prompt_update",
            "rationale": (
                f"Stage '{pattern['dominant_stage']}' shows recurring "
                f"'{pattern['dominant_metric']}' failures across "
                f"{pattern['affected_span_count']} real Phoenix spans "
                f"(avg failing score {pattern['avg_failing_score']:.2f})."
            ),
            "suggested_addition": (
                f"[IMPORTANT] Every output item MUST satisfy the "
                f"'{pattern['dominant_metric']}' requirement. "
                "Verify compliance before returning."
            ),
            "target_metric": pattern["dominant_metric"],
            "expected_lift": 0.15,
            "experiment_dataset": (
                evidence["datasets_available"][0]
                if evidence["datasets_available"]
                else "dataset_llm_launch"
            ),
        }

    def _healthy_proposal(self, pattern: dict) -> dict:
        """Returned when no genuine quality failure exists — no fix is invented."""
        return {
            "agent": "n/a",
            "change_type": "none",
            "rationale": "No quality failures found in recent Phoenix traces.",
            "suggested_addition": "",
            "target_metric": "n/a",
            "expected_lift": 0.0,
            "experiment_dataset": "n/a",
            "_pattern": pattern,
        }

    def _empty_proposal(self, blackboard: dict, reason: str, apply: bool = True) -> dict:
        if apply:
            blackboard["improvement_log"].append({
                "timestamp": datetime.now().isoformat(),
                "run_id": blackboard.get("run_id", ""),
                "status": "skipped",
                "reason": reason,
            })
        return {
            "agent": "n/a",
            "change_type": "none",
            "rationale": reason,
            "suggested_addition": "",
            "target_metric": "n/a",
            "expected_lift": 0.0,
            "experiment_dataset": "n/a",
            "_pattern": {
                "pattern_name": "phoenix_unavailable",
                "dominant_stage": "n/a",
                "dominant_metric": "n/a",
                "affected_span_count": 0,
                "avg_failing_score": 0.0,
            },
        }

    def promote_prompt(
        self, agent_name: str, new_version_id: str, blackboard: dict
    ) -> None:
        blackboard["active_prompt_versions"][agent_name] = new_version_id
        entry = next(
            (
                e
                for e in blackboard["improvement_log"]
                if e.get("proposal", {}).get("agent") == agent_name
            ),
            None,
        )
        if entry:
            entry["status"] = "promoted"
        print(
            f"  [PhoenixInspector] promoted {agent_name} → prompt version {new_version_id}"
        )

    # ── helpers ──────────────────────────────────────────────────────────────

    def _select_project(self, projects_payload: dict, preferred: str) -> str | None:
        items = _items(projects_payload)
        names = [it.get("name") for it in items if isinstance(it, dict)]
        if preferred in names:
            return preferred
        return names[0] if names else None


# ── payload helpers ──────────────────────────────────────────────────────────


def _items(payload: dict) -> list[dict]:
    if not isinstance(payload, dict):
        return []
    for key in ("items", "data", "projects", "spans", "prompts", "datasets", "annotations", "results"):
        if isinstance(payload.get(key), list):
            return [x for x in payload[key] if isinstance(x, dict)]
    return [payload] if payload else []


def _spans_from_payload(payload: Any) -> list[dict]:
    if isinstance(payload, list):
        return [s for s in payload if isinstance(s, dict)]
    return _items(payload)


def _names_from_payload(payload: dict) -> list[str]:
    return [it.get("name") for it in _items(payload) if isinstance(it, dict) and it.get("name")]


def _summarize_prompts(payload: dict) -> list[dict]:
    out: list[dict] = []
    for it in _items(payload):
        out.append({
            "name": it.get("name"),
            "id": it.get("id"),
            "description": (it.get("description") or "")[:120],
        })
    return out


def _flatten_attrs(span: dict) -> dict:
    """Flatten a span's attributes to a {dotted_key: scalar} view, tolerating
    the three shapes Phoenix MCP may return: flat-dotted keys, nested objects
    (e.g. eval.groundedness -> {"eval": {"groundedness": ...}}), and the OTel
    key/value list form ([{"key": ..., "value": {"doubleValue": ...}}]).
    """
    flat: dict = {}

    def _add(key: str, val):
        if isinstance(val, dict):
            for t in ("stringValue", "doubleValue", "intValue", "boolValue", "value"):
                if t in val:
                    flat[key] = val[t]
                    return
            for k2, v2 in val.items():
                _add(f"{key}.{k2}" if key else k2, v2)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, dict) and "key" in item and "value" in item:
                    _add(item["key"], item["value"])
        else:
            flat[key] = val

    attrs = span.get("attributes")
    if isinstance(attrs, (dict, list)):
        _add("", attrs)
    for k, v in span.items():
        if k != "attributes" and not isinstance(v, (dict, list)):
            flat.setdefault(k, v)
    return flat


def _is_quality_failure(span: dict) -> bool:
    """True only for real governance failures — a span that carries a stage/agent
    AND an eval.* metric AND is failing. Excludes raw LLM error spans (e.g. 429
    rate-limit retries) that have no quality signal.
    """
    attrs = _flatten_attrs(span)
    has_stage = bool(attrs.get("stage") or attrs.get("agent.name"))
    has_metric = any(
        k.startswith("eval.") and k != "eval.status" and isinstance(v, (int, float))
        for k, v in attrs.items()
    )
    failing = (
        attrs.get("eval.status") in ("retry", "fail", "warn")
        or attrs.get("status_code") == "ERROR"
        or attrs.get("status.code") == "ERROR"
    )
    return has_stage and has_metric and failing


def _attr(span: dict, key: str):
    if not isinstance(span, dict):
        return None
    if key in span:
        return span[key]
    attrs = span.get("attributes")
    if isinstance(attrs, dict) and key in attrs:
        return attrs[key]
    return _flatten_attrs(span).get(key)
