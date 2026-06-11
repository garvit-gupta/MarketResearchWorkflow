"""
ControlShellAgent — governance plane router.

Reads blackboard state after every stage and decides:
  - which worker fires next,
  - whether to retry, advance, or escalate.

This agent does NOT call workers directly; it writes a worker_directive
to the blackboard and the orchestrator (main.py) acts on it.
"""

import json
from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes

from app.instrumentation import get_tracer


class ControlShellAgent:
    """Route execution based on eval results and blackboard state."""

    def dispatch(self, stage: str, blackboard: dict, parent_ctx=None) -> dict:
        """
        Record the stage dispatch on the blackboard and emit a governance span.

        Returns the updated worker_directive.
        """
        tracer = get_tracer()
        blackboard["current_stage"] = stage
        blackboard["iteration_counts"].setdefault(stage, 0)
        blackboard["iteration_counts"][stage] += 1

        iteration = blackboard["iteration_counts"][stage]

        with tracer.start_as_current_span(
            "ControlShellAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "ControlShellAgent")
            span.set_attribute("dispatched_stage", stage)
            span.set_attribute("iteration", iteration)
            span.set_attribute("blackboard.status", blackboard["status"])

            directive = {
                "agent": stage,
                "iteration": iteration,
                "feedback": self._build_feedback(stage, blackboard),
            }
            blackboard["worker_directive"] = directive
            span.set_attribute("worker_directive", json.dumps(directive))

        print(
            f"\n[ControlShell] → stage={stage} "
            f"(iteration {iteration}) status={blackboard['status']}"
        )
        return directive

    def decide_after_stage(
        self, stage: str, blackboard: dict, parent_ctx=None
    ) -> str:
        """
        After a stage completes, examine eval results and return the routing decision.

        Returns: "advance" | "retry" | "escalate"
        """
        tracer = get_tracer()
        eval_result = blackboard["eval_results"].get(stage, {})
        iteration = blackboard["iteration_counts"].get(stage, 1)
        max_iter = blackboard["max_iterations"]

        if isinstance(eval_result, dict) and "status" in eval_result:
            status = eval_result["status"]
        else:
            all_pass = blackboard["quality_flags"].get(stage, False)
            status = "pass" if all_pass else "retry"

        if status == "pass":
            decision = "advance"
        elif iteration >= max_iter:
            # Graceful degradation: if all failing metrics are within 10% relative
            # tolerance, advance with a warning rather than hard-escalating.
            raw_scores = eval_result.get("scores", eval_result) if isinstance(eval_result, dict) else {}
            criteria = blackboard.get("eval_criteria", {}).get(stage, {})
            failing = {
                m: float(v) for m, v in raw_scores.items()
                if isinstance(v, (int, float)) and m in criteria and float(v) < criteria[m]
            }
            if failing and all(v >= criteria[m] * 0.90 for m, v in failing.items()):
                decision = "advance"
                blackboard["quality_warnings"].append({
                    "stage": stage,
                    "iteration": iteration,
                    "degraded": True,
                    "scores_below_threshold": {m: round(v, 3) for m, v in failing.items()},
                    "tolerance": "10% relative margin applied",
                })
            else:
                decision = "escalate"
        else:
            decision = "retry"

        blackboard["status"] = "running" if decision == "advance" else decision

        # Log quality warnings for regular passes that have borderline scores
        if status == "pass" and decision == "advance":
            raw_scores = eval_result.get("scores", eval_result) if isinstance(eval_result, dict) else {}
            criteria = blackboard.get("eval_criteria", {}).get(stage, {})
            below = {
                m: round(float(v), 3) for m, v in raw_scores.items()
                if isinstance(v, (int, float)) and m in criteria and float(v) < criteria[m]
            }
            if below:
                blackboard["quality_warnings"].append({
                    "stage": stage,
                    "iteration": iteration,
                    "scores_below_threshold": below,
                })

        with tracer.start_as_current_span(
            "ControlShell.decide",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN"},
        ) as span:
            span.set_attribute("stage", stage)
            span.set_attribute("eval_status", status)
            span.set_attribute("iteration", iteration)
            span.set_attribute("decision", decision)

        print(f"[ControlShell] ← stage={stage} eval={status} → {decision}")
        return decision

    def _build_feedback(self, stage: str, blackboard: dict) -> str:
        prev = blackboard["eval_results"].get(stage, {})
        if not prev:
            return ""
        if isinstance(prev, dict) and "feedback" in prev:
            return prev["feedback"]
        return f"Previous eval scores: {json.dumps(prev)}"
