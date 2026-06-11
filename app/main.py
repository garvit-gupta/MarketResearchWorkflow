"""
Entry point — SurfCoders for Agentic AI.

Two execution modes selectable via WORKFLOW_MODE env var:
  demo        5-agent inner loop (default): TaskFramer → PlannerRetriever →
              Parallel(Synthesis + Skeptic) → Reconciler → FinalEval
  production  9-agent inner loop: adds Planner, parallel Retrievers,
              SourceNormalizer, EvidenceExtractor, MarketMapper

Both modes are governed by ControlShellAgent + GenericEvaluatorAgent (outer loop).
All spans are sent to Phoenix via OTLP.
"""

import json
import os
import time
from datetime import datetime
from pathlib import Path

from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes

from app.instrumentation import register_tracer, get_tracer
from app.instrumentation.phoenix_setup import get_provider
from app.schemas.blackboard import new_blackboard

from app.agent_pages import registry as agent_registry
from app.agent_pages.dependency_tracker import STAGE_AGENT_MAP
from app.agent_pages.page_manager import page_manager as _page_manager

from app.agents.control_shell import ControlShellAgent
from app.agents.evaluator import GenericEvaluatorAgent
from app.agents.task_framer import TaskFramerAgent
from app.agents.planner_retriever import PlannerRetrieverAgent
from app.agents.planner import PlannerAgent
from app.agents.retrievers import run_parallel_retrieval
from app.agents.normalizer import SourceNormalizerAgent
from app.agents.extractor import EvidenceExtractorAgent
from app.agents.market_mapper import MarketMapperAgent
from app.agents.synthesis import SynthesisAgent
from app.agents.skeptic import SkepticAgent
from app.agents.reconciler import ReconcilerAgent
from app.agents.phoenix_inspector import PhoenixInspectorAgent


# ── Playground: partial re-run constants ─────────────────────────────────────

# Ordered sequence of agents in the demo pipeline
DEMO_AGENT_SEQUENCE: list[str] = [
    "TaskFramerAgent",
    "PlannerRetrieverAgent",
    "SynthesisAgent",
    "SkepticAgent",
    "ReconcilerAgent",
    "GenericEvaluatorAgent",
]

# Blackboard keys that must be copied from a saved run when starting mid-pipeline
_UPSTREAM_CONTEXT_KEYS: dict[str, list[str]] = {
    "TaskFramerAgent": [],
    "PlannerRetrieverAgent": ["product_profile", "decision_questions", "scope_constraints"],
    "SynthesisAgent": [
        "product_profile", "decision_questions", "scope_constraints",
        "planner_output", "evidence_pack",
    ],
    "SkepticAgent": [
        "product_profile", "decision_questions", "scope_constraints",
        "planner_output", "evidence_pack", "draft_brief",
    ],
    "ReconcilerAgent": [
        "product_profile", "decision_questions", "scope_constraints",
        "planner_output", "evidence_pack", "draft_brief", "skeptic_memo",
    ],
    "GenericEvaluatorAgent": [
        "product_profile", "decision_questions", "scope_constraints",
        "planner_output", "evidence_pack", "draft_brief", "skeptic_memo", "final_brief",
    ],
}


# ── Product input loader ──────────────────────────────────────────────────────

_PRODUCT_INPUTS_FILE = Path(__file__).parent.parent / "product_inputs.json"
DEFAULT_PRODUCT_KEY = "lashcomb_pro"


def load_task_input(product_key: str = DEFAULT_PRODUCT_KEY) -> dict:
    """Load a single product's task_input dict from product_inputs.json by key."""
    with open(_PRODUCT_INPUTS_FILE) as f:
        data = json.load(f)
    if product_key not in data:
        available = ", ".join(data.keys())
        raise ValueError(
            f"Unknown product key '{product_key}'. Available: {available}"
        )
    return data[product_key]


# ── Demo workflow (5-agent) ───────────────────────────────────────────────────

def run_demo_workflow(blackboard: dict, root_ctx) -> None:
    """
    Hackathon demo: 5-agent inner loop.
    TaskFramer → PlannerRetriever → Parallel(Synthesis+Skeptic) → Reconciler → FinalEval
    """
    shell = ControlShellAgent()
    evaluator = GenericEvaluatorAgent()

    # Stage 0 — Task framing
    shell.dispatch("task_framing", blackboard, root_ctx)
    TaskFramerAgent().run(blackboard, root_ctx)

    # Stage 1 — Planning + Retrieval (merged for demo stability)
    for attempt in range(1, blackboard["max_iterations"] + 1):
        shell.dispatch("planning_retrieval", blackboard, root_ctx)
        PlannerRetrieverAgent().run(blackboard, root_ctx)
        decision = shell.decide_after_stage("planning_retrieval", blackboard, root_ctx)
        if decision == "advance":
            break
        if decision == "escalate":
            print("[ControlShell] planning_retrieval escalated — aborting")
            return

    # Stage 2 — Synthesis then (optionally) Skeptic
    shell.dispatch("synthesis", blackboard, root_ctx)
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "SynthesisAndSkeptic",
        context=root_ctx,
        attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN"},
    ) as syn_span:
        syn_span.set_attribute("stage", "synthesis+skeptic")
        syn_ctx = otel_trace.set_span_in_context(syn_span)
        SynthesisAgent().run(blackboard, syn_ctx)
        eval_result = evaluator.evaluate("synthesis", blackboard["draft_brief"], blackboard, syn_ctx)
        syn_span.set_attribute("synthesis.eval_status", eval_result["status"])
        # Skip Skeptic only when synthesis itself passed — not based on upstream planning scores
        skip_skeptic = eval_result["status"] == "pass"
        syn_span.set_attribute("skeptic_skipped", skip_skeptic)
        if skip_skeptic:
            blackboard["skeptic_memo"] = {
                "weak_claims": [],
                "challenges": [],
                "note": "skipped — synthesis eval passed",
            }
            print("  [ControlShell] synthesis passed, Skeptic skipped")
        else:
            print(f"  [ControlShell] synthesis eval={eval_result['status']} — running Skeptic")
            SkepticAgent().run(blackboard, syn_ctx)

    # Stage 3 — Reconciler
    shell.dispatch("reconciliation", blackboard, root_ctx)
    ReconcilerAgent().run(blackboard, root_ctx)

    # Stage 4 — Final eval gate (up to max_iterations)
    for attempt in range(1, blackboard["max_iterations"] + 1):
        shell.dispatch("final_gate", blackboard, root_ctx)
        eval_result = evaluator.evaluate(
            "final_brief", blackboard["final_brief"], blackboard, root_ctx
        )
        if eval_result["status"] == "pass":
            blackboard["status"] = "pass"
            break
        if attempt == blackboard["max_iterations"]:
            blackboard["status"] = "escalate"
            print("[ControlShell] final gate escalated after max retries")
        else:
            print(f"[ControlShell] final gate retry (attempt {attempt+1})")
            blackboard["worker_directive"]["feedback"] = eval_result.get(
                "retry_instruction", ""
            )
            ReconcilerAgent().run(blackboard, root_ctx)


# ── Production workflow (9-agent) ─────────────────────────────────────────────

def run_production_workflow(blackboard: dict, root_ctx) -> None:
    """
    Production: 9-agent inner loop with parallel retrieval, gating, and full eval.
    """
    shell = ControlShellAgent()
    evaluator = GenericEvaluatorAgent()

    # Stage 0 — Task framing
    shell.dispatch("task_framing", blackboard, root_ctx)
    TaskFramerAgent().run(blackboard, root_ctx)

    # Stage 1 — Planning
    shell.dispatch("planning", blackboard, root_ctx)
    PlannerAgent().run(blackboard, root_ctx)
    evaluator.evaluate("planning", blackboard["research_plan"], blackboard, root_ctx)

    # Stage 2 — Parallel retrieval with gate
    shell.dispatch("retrieval", blackboard, root_ctx)
    failed = run_parallel_retrieval(blackboard, root_ctx, attempt=1)

    attempt = 1
    while failed and attempt < blackboard["max_iterations"]:
        attempt += 1
        print(
            f"[ControlShell] retrieval gate: {failed} failing — "
            f"targeted retry (attempt {attempt})"
        )
        failed = run_parallel_retrieval(
            blackboard, root_ctx, attempt=attempt, workstreams=failed
        )

    if failed:
        print(
            f"[ControlShell] retrieval gate blocked: {failed} "
            f"still failing — escalating, MarketMapper will NOT run"
        )
        blackboard["status"] = "escalate"
        return

    # Stage 3 — Source normalisation
    shell.dispatch("normalization", blackboard, root_ctx)
    SourceNormalizerAgent().run(blackboard, root_ctx)

    # Stage 4 — Evidence extraction (with retry)
    for attempt in range(1, blackboard["max_iterations"] + 1):
        shell.dispatch("extraction", blackboard, root_ctx)
        status = EvidenceExtractorAgent().run(blackboard, root_ctx, attempt=attempt)
        if status == "pass":
            break
        if attempt < blackboard["max_iterations"]:
            print(
                "[ControlShell] extraction failed — "
                "sending targeted retry with citation feedback"
            )
            blackboard["worker_directive"]["feedback"] = (
                "Ensure every claim includes a source_id citation."
            )
        else:
            blackboard["status"] = "escalate"
            print("[ControlShell] extraction escalated after max retries")
            return

    # Stage 5 — Market mapping (gated)
    mapper = MarketMapperAgent()
    if mapper.should_run(blackboard):
        shell.dispatch("mapping", blackboard, root_ctx)
        mapper.run(blackboard, root_ctx)
    else:
        print("[ControlShell] MarketMapper gate: skipped")

    # Stage 6 — Synthesis then (optionally) Skeptic
    shell.dispatch("synthesis", blackboard, root_ctx)
    tracer = get_tracer()
    with tracer.start_as_current_span(
        "SynthesisAndSkeptic",
        context=root_ctx,
        attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN"},
    ) as syn_span:
        syn_span.set_attribute("stage", "synthesis+skeptic")
        syn_ctx = otel_trace.set_span_in_context(syn_span)
        SynthesisAgent().run(blackboard, syn_ctx)
        eval_result = evaluator.evaluate("synthesis", blackboard["draft_brief"], blackboard, syn_ctx)
        syn_span.set_attribute("synthesis.eval_status", eval_result["status"])
        # Skip Skeptic only when synthesis itself passed — not based on upstream retrieval scores
        skip_skeptic = eval_result["status"] == "pass"
        syn_span.set_attribute("skeptic_skipped", skip_skeptic)
        if skip_skeptic:
            blackboard["skeptic_memo"] = {
                "weak_claims": [],
                "challenges": [],
                "note": "skipped — synthesis eval passed",
            }
            print("  [ControlShell] synthesis passed, Skeptic skipped")
        else:
            print(f"  [ControlShell] synthesis eval={eval_result['status']} — running Skeptic")
            SkepticAgent().run(blackboard, syn_ctx)

    # Stage 7 — Reconcile
    shell.dispatch("reconciliation", blackboard, root_ctx)
    ReconcilerAgent().run(blackboard, root_ctx)

    # Stage 8 — Final eval gate
    for attempt in range(1, blackboard["max_iterations"] + 1):
        shell.dispatch("final_gate", blackboard, root_ctx)
        eval_result = evaluator.evaluate(
            "final_brief", blackboard["final_brief"], blackboard, root_ctx
        )
        if eval_result["status"] == "pass":
            blackboard["status"] = "pass"
            break
        if attempt == blackboard["max_iterations"]:
            blackboard["status"] = "escalate"
        else:
            blackboard["worker_directive"]["feedback"] = eval_result.get(
                "retry_instruction", ""
            )
            ReconcilerAgent().run(blackboard, root_ctx)


# ── Final brief output ────────────────────────────────────────────────────────

_OUTPUT_DIR = Path(__file__).parent.parent / "outputs"


def write_final_brief(blackboard: dict, output_dir: Path | str = _OUTPUT_DIR) -> Path | None:
    """
    Write blackboard["final_brief"] to <output_dir>/final_brief_<run_id>.json.

    Returns the path written, or None if this run has no final_brief.
    """
    final_brief = blackboard.get("final_brief")
    if not final_brief:
        return None

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "run_id": blackboard.get("run_id"),
        "status": blackboard.get("status"),
        "product_name": blackboard.get("task_input", {}).get("product_name"),
        "final_brief": final_brief,
    }

    path = output_dir / f"final_brief_{blackboard.get('run_id')}.json"
    path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    print(f"  [final_brief] written to {path}")
    return path


# ── Main orchestrator ─────────────────────────────────────────────────────────

def run_market_research(
    task_input: dict | None = None,
    product_key: str = DEFAULT_PRODUCT_KEY,
    mode: str | None = None,
    run_inspector: bool = True,
    synthesis_prompt_override: str | None = None,
) -> dict:
    """
    Run the full market research pipeline.

    Args:
        task_input: Product brief dict. If None, loads from product_inputs.json
                    using `product_key`.
        product_key: Key in product_inputs.json to use when task_input is None.
                     Defaults to "lashcomb_pro" (2-in-1 eyelash curler).
        mode: "demo" | "production". Reads WORKFLOW_MODE env var if not set.
        run_inspector: Whether to run PhoenixInspectorAgent after the pipeline.

    Returns:
        The completed blackboard dict.
    """
    if task_input is None:
        task_input = load_task_input(product_key)
    if mode is None:
        mode = os.getenv("WORKFLOW_MODE", "demo")

    register_tracer()
    tracer = get_tracer()
    blackboard = new_blackboard(task_input)
    blackboard["demo_mode"] = (mode != "production")
    if synthesis_prompt_override:
        blackboard["synthesis_prompt_override"] = synthesis_prompt_override

    print(f"\n{'='*60}")
    print(f"  Market Research Workflow — mode={mode}")
    print(f"  run_id={blackboard['run_id']}")
    print(f"  Product: {task_input.get('product_name', 'unknown')}")
    print(f"{'='*60}")

    with tracer.start_as_current_span(
        "MarketResearchPipeline",
        attributes={
            SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN",
            "run_id": blackboard["run_id"],
            "mode": mode,
            "product_name": task_input.get("product_name", ""),
        },
    ) as root_span:
        root_ctx = otel_trace.set_span_in_context(root_span)
        blackboard["trace_id"] = format(
            root_span.get_span_context().trace_id, "032x"
        )
        print(f"  trace_id={blackboard['trace_id']}\n")

        if mode == "production":
            run_production_workflow(blackboard, root_ctx)
        else:
            run_demo_workflow(blackboard, root_ctx)

        root_span.set_attribute("final_status", blackboard["status"])
        root_span.set_attribute("total_stages", len(blackboard["iteration_counts"]))

    # Outer loop: Phoenix inspection (runs after pipeline completes)
    if run_inspector and blackboard["status"] in ("pass", "escalate"):
        PhoenixInspectorAgent().run(blackboard)

    # Record this run in the Agent Pages dashboard
    stage_scores = {
        stage: result["scores"]
        for stage, result in blackboard.get("eval_results", {}).items()
        if isinstance(result, dict) and result.get("scores")
    }
    active_image_versions = {
        agent_name: (
            _page_manager.get_page(agent_name).image_version
            if _page_manager.get_page(agent_name) else "v1.0"
        )
        for agent_name in STAGE_AGENT_MAP.values()
    }
    agent_registry.record_pipeline_run(
        run_id=blackboard["run_id"],
        mode=mode,
        product_name=task_input.get("product_name", "unknown"),
        status=blackboard["status"],
        trace_id=blackboard.get("trace_id", ""),
        stage_scores=stage_scores,
        active_image_versions=active_image_versions,
    )

    # Persist blackboard for Playground partial re-runs
    from app.agent_pages import store as _ap_store
    _ap_store.save_last_blackboard(blackboard["run_id"], dict(blackboard))

    # Flush OTLP exporter
    time.sleep(1.5)
    get_provider().force_flush()

    _counts = dict(blackboard["iteration_counts"])
    _retries = sum(max(0, c - 1) for c in _counts.values())
    _rec = (blackboard.get("final_brief", {}).get("recommendation") or "").strip()
    _warnings = len(blackboard.get("quality_warnings", []))
    _proposals = len(blackboard.get("improvement_log", []))
    print(f"\n{'='*60}")
    print(f"  Run complete — status={str(blackboard['status']).upper()}")
    if _rec:
        print(f"  Recommendation: {_rec[:200]}{'…' if len(_rec) > 200 else ''}")
    print(f"  {len(_counts)} stages · {_retries} retries · {_warnings} quality warnings")
    print(f"  {_proposals} self-improvement proposal(s) logged")
    print(f"  trace_id={blackboard['trace_id']}")
    print(f"{'='*60}\n")

    write_final_brief(blackboard)

    return blackboard


# ── Playground: partial pipeline re-run ──────────────────────────────────────

def run_from_agent(
    start_agent: str,
    product_key: str = DEFAULT_PRODUCT_KEY,
) -> dict:
    """
    Re-run the demo pipeline starting from start_agent.

    Loads the most recent saved blackboard to restore upstream context
    (evidence_pack, draft_brief, etc.) so only start_agent and its
    downstream agents need to call the LLM.

    If no saved context exists, or start_agent is TaskFramerAgent,
    runs the full pipeline from scratch.

    Returns the completed blackboard dict.
    """
    from app.agent_pages import store as _ap_store

    saved = _ap_store.load_last_blackboard()
    base = (saved or {}).get("blackboard", {})
    task_input = base.get("task_input") or load_task_input(product_key)

    if not base or start_agent == "TaskFramerAgent":
        return run_market_research(task_input=task_input, run_inspector=False)

    register_tracer()
    tracer = get_tracer()
    blackboard = new_blackboard(task_input)

    # Restore upstream outputs so only the selected agent + downstream re-run
    for key in _UPSTREAM_CONTEXT_KEYS.get(start_agent, []):
        if key in base:
            blackboard[key] = base[key]

    print(f"\n{'='*60}")
    print(f"  Playground Re-run — start_agent={start_agent}")
    print(f"  run_id={blackboard['run_id']}")
    print(f"{'='*60}")

    with tracer.start_as_current_span(
        "PlaygroundRun",
        attributes={
            SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN",
            "run_id": blackboard["run_id"],
            "start_agent": start_agent,
            "mode": "demo-partial",
        },
    ) as root_span:
        root_ctx = otel_trace.set_span_in_context(root_span)
        blackboard["trace_id"] = format(root_span.get_span_context().trace_id, "032x")
        _run_partial_demo(start_agent, blackboard, root_ctx)
        root_span.set_attribute("final_status", blackboard["status"])

    # Persist updated blackboard and flush traces
    _ap_store.save_last_blackboard(blackboard["run_id"], dict(blackboard))
    time.sleep(1.5)
    get_provider().force_flush()

    # Record in run history
    stage_scores = {
        stage: result["scores"]
        for stage, result in blackboard.get("eval_results", {}).items()
        if isinstance(result, dict) and result.get("scores")
    }
    active_image_versions = {
        agent_name: (
            _page_manager.get_page(agent_name).image_version
            if _page_manager.get_page(agent_name) else "v1.0"
        )
        for agent_name in STAGE_AGENT_MAP.values()
    }
    agent_registry.record_pipeline_run(
        run_id=blackboard["run_id"],
        mode="demo-partial",
        product_name=task_input.get("product_name", "unknown"),
        status=blackboard["status"],
        trace_id=blackboard.get("trace_id", ""),
        stage_scores=stage_scores,
        active_image_versions=active_image_versions,
    )

    print(f"\n{'='*60}")
    print(f"  Playground run complete — status={blackboard['status']}")
    print(f"  trace_id={blackboard['trace_id']}")
    print(f"{'='*60}\n")

    write_final_brief(blackboard)

    return blackboard


def _run_partial_demo(start_agent: str, blackboard: dict, root_ctx) -> None:
    """Execute only start_agent and its downstream agents in demo order."""
    shell = ControlShellAgent()
    evaluator = GenericEvaluatorAgent()
    tracer = get_tracer()

    start_idx = (
        DEMO_AGENT_SEQUENCE.index(start_agent)
        if start_agent in DEMO_AGENT_SEQUENCE else 0
    )
    to_run = set(DEMO_AGENT_SEQUENCE[start_idx:])

    if "TaskFramerAgent" in to_run:
        shell.dispatch("task_framing", blackboard, root_ctx)
        TaskFramerAgent().run(blackboard, root_ctx)

    if "PlannerRetrieverAgent" in to_run:
        for attempt in range(1, blackboard["max_iterations"] + 1):
            shell.dispatch("planning_retrieval", blackboard, root_ctx)
            PlannerRetrieverAgent().run(blackboard, root_ctx)
            decision = shell.decide_after_stage("planning_retrieval", blackboard, root_ctx)
            if decision in ("advance", "escalate"):
                break

    run_syn_skep = "SynthesisAgent" in to_run or "SkepticAgent" in to_run
    if run_syn_skep:
        planning_scores = (
            blackboard["eval_results"].get("planning_retrieval", {}).get("scores", {})
        )
        skip_skeptic = (
            bool(planning_scores) and all(v >= 1.0 for v in planning_scores.values())
        )
        shell.dispatch("synthesis", blackboard, root_ctx)
        with tracer.start_as_current_span(
            "SynthesisAndSkeptic",
            context=root_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN"},
        ) as syn_span:
            syn_ctx = otel_trace.set_span_in_context(syn_span)
            syn_span.set_attribute("skeptic_skipped", skip_skeptic)

            if "SynthesisAgent" in to_run:
                SynthesisAgent().run(blackboard, syn_ctx)
                eval_result = evaluator.evaluate(
                    "synthesis", blackboard["draft_brief"], blackboard, syn_ctx
                )
                syn_span.set_attribute("synthesis.eval_status", eval_result["status"])

            if "SkepticAgent" in to_run:
                if skip_skeptic and "SynthesisAgent" in to_run:
                    blackboard["skeptic_memo"] = {
                        "weak_claims": [], "challenges": [],
                        "note": "skipped — planning/retrieval scored 1.0",
                    }
                else:
                    SkepticAgent().run(blackboard, syn_ctx)

    if "ReconcilerAgent" in to_run:
        shell.dispatch("reconciliation", blackboard, root_ctx)
        ReconcilerAgent().run(blackboard, root_ctx)

    if "GenericEvaluatorAgent" in to_run:
        for attempt in range(1, blackboard["max_iterations"] + 1):
            shell.dispatch("final_gate", blackboard, root_ctx)
            eval_result = evaluator.evaluate(
                "final_brief", blackboard["final_brief"], blackboard, root_ctx
            )
            if eval_result["status"] == "pass":
                blackboard["status"] = "pass"
                break
            if attempt == blackboard["max_iterations"]:
                blackboard["status"] = "escalate"
            else:
                blackboard["worker_directive"]["feedback"] = eval_result.get(
                    "retry_instruction", ""
                )
                ReconcilerAgent().run(blackboard, root_ctx)


if __name__ == "__main__":
    import sys
    key = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_PRODUCT_KEY
    run_market_research(product_key=key)
