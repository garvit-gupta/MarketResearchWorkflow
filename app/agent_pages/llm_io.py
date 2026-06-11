"""
Phoenix LLM I/O fetcher — shared by the dashboard router (and the legacy
Streamlit playground) to pull the most recent LLM input/output for an agent.
"""

from __future__ import annotations

from typing import Optional


def _attr(span: dict, key: str):
    if not isinstance(span, dict):
        return None
    if key in span:
        return span[key]
    attrs = span.get("attributes") or {}
    if isinstance(attrs, dict):
        return attrs.get(key)
    return None


def _spans_list(payload) -> list[dict]:
    if isinstance(payload, list):
        return [s for s in payload if isinstance(s, dict)]
    if isinstance(payload, dict):
        for k in ("items", "data", "spans", "results"):
            if isinstance(payload.get(k), list):
                return [s for s in payload[k] if isinstance(s, dict)]
    return []


def fetch_llm_io(agent_name: str, trace_id: Optional[str]) -> dict:
    """Pull the most recent LLM span for agent_name from Arize Phoenix via MCP."""
    try:
        from app.instrumentation import SyncPhoenixMCPClient
        from app.instrumentation.phoenix_setup import PROJECT_NAME

        with SyncPhoenixMCPClient() as mcp:
            raw = mcp.get_spans(project_identifier=PROJECT_NAME, limit=300)

        spans = _spans_list(raw)

        # Build ID → span map for parent lookup
        span_by_id: dict[str, dict] = {}
        for s in spans:
            sid = (
                _attr(s, "context.span_id")
                or (_attr(s, "context") or {}).get("span_id")
                or _attr(s, "span_id")
                or _attr(s, "id")
                or ""
            )
            if sid:
                span_by_id[sid] = s

        # Collect span IDs belonging to our target agent
        agent_span_ids: set[str] = set()
        for s in spans:
            if _attr(s, "agent.name") == agent_name:
                sid = (
                    _attr(s, "context.span_id")
                    or (_attr(s, "context") or {}).get("span_id")
                    or _attr(s, "span_id")
                    or _attr(s, "id")
                    or ""
                )
                if sid:
                    agent_span_ids.add(sid)

        # LLM spans whose parent is one of the agent spans
        llm_spans = []
        for s in spans:
            kind = _attr(s, "openinference.span.kind") or ""
            if kind != "LLM" and _attr(s, "name") != "llm_call":
                continue
            parent_id = (
                _attr(s, "parent_id")
                or (_attr(s, "context") or {}).get("parent_id")
                or ""
            )
            if parent_id in agent_span_ids:
                llm_spans.append(s)

        # Prefer spans from the last known trace
        if trace_id and llm_spans:
            in_trace = [
                s for s in llm_spans
                if (
                    _attr(s, "context.trace_id")
                    or (_attr(s, "context") or {}).get("trace_id")
                    or _attr(s, "trace_id")
                ) == trace_id
            ]
            if in_trace:
                llm_spans = in_trace

        # Fallback: any LLM span that has input.value
        if not llm_spans:
            llm_spans = [
                s for s in spans
                if (
                    _attr(s, "openinference.span.kind") == "LLM"
                    or _attr(s, "name") == "llm_call"
                )
                and _attr(s, "input.value")
            ]

        if not llm_spans:
            return {"error": f"No LLM spans found for {agent_name}. Run the pipeline first."}

        span = llm_spans[0]
        span_id = (
            _attr(span, "context.span_id")
            or (_attr(span, "context") or {}).get("span_id")
            or _attr(span, "span_id")
            or _attr(span, "id")
            or ""
        )
        return {
            "input":   _attr(span, "input.value") or "(not captured)",
            "output":  _attr(span, "output.value") or "(not captured)",
            "model":   _attr(span, "llm.model_name") or "—",
            "span_id": span_id[:20],
        }

    except Exception as exc:
        return {"error": str(exc)}
