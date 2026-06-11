"""
GenericEvaluatorAgent — task-agnostic LLM-as-judge evaluator.

Receives (stage_output, eval_criteria) from the blackboard.
Scores every metric defined in eval_criteria for that stage.
Writes structured {metric: score, status, feedback} back to the blackboard.
Tags the corresponding Phoenix span with eval scores.

The criteria are DATA not CODE — changing the task requires only changing
eval_criteria in the blackboard.
"""

import json
from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.instrumentation.phoenix_setup import log_span_evals
from app.prompts import GENERIC_EVALUATOR_PROMPT, fetch_prompt
from app.agent_pages.dependency_tracker import STAGE_AGENT_MAP
from app.agent_pages.page_manager import page_manager


class EvaluatorResponse(BaseModel):
    scores: dict[str, float] = Field(description="A dictionary mapping each metric name in the criteria to a numeric score between 0.0 and 1.0")
    status: str = Field(description="'pass' if all scored metrics meet or exceed their respective thresholds, otherwise 'retry'")
    feedback: str = Field(description="Detailed evaluation feedback explaining the rationale for the scores")
    retry_instruction: str = Field(description="If status is 'retry', a specific, actionable instruction on how to improve. Otherwise empty.")


class GenericEvaluatorAgent:
    """Score a stage output against configurable eval criteria."""

    MODEL = _model()

    def evaluate(
        self,
        stage: str,
        stage_output: dict,
        blackboard: dict,
        parent_ctx=None,
    ) -> dict:
        """
        Run LLM-as-judge evaluation for `stage`.

        Returns eval_result dict: {scores, status, feedback, retry_instruction}.
        Updates blackboard["eval_results"][stage] and blackboard["quality_flags"][stage].
        """
        tracer = get_tracer()
        criteria = blackboard["eval_criteria"].get(stage, {})
        rubric = blackboard.get("eval_rubrics", {}).get(stage, {})

        with tracer.start_as_current_span(
            f"GenericEvaluator[{stage}]",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "EVALUATOR"},
        ) as span:
            span.set_attribute("agent.name", "GenericEvaluatorAgent")
            span.set_attribute("stage", stage)
            span.set_attribute("criteria", json.dumps(criteria))
            span.set_attribute("rubric", json.dumps(rubric))

            prompt = fetch_prompt("generic_evaluator_prompt", GENERIC_EVALUATOR_PROMPT, blackboard=blackboard, agent_name="GenericEvaluatorAgent").format(
                stage=stage,
                stage_output=json.dumps(stage_output, indent=2),
                eval_criteria=json.dumps(criteria, indent=2),
                eval_rubric=json.dumps(rubric, indent=2),
            )

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm_span:
                llm_span.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                llm_span.set_attribute(SpanAttributes.INPUT_VALUE, prompt)
                result = self._call_llm(stage, criteria, stage_output, blackboard, rubric)
                llm_span.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(result))

            scores = result["scores"]
            status = result["status"]
            feedback = result["feedback"]

            # Annotate span
            for metric, score in scores.items():
                span.set_attribute(f"eval.{metric}", score)
            span.set_attribute("eval.status", status)
            span.set_attribute("eval.feedback", feedback[:3000])

            if status != "pass":
                span.set_status(
                    otel_trace.StatusCode.ERROR,
                    f"Stage {stage} eval {status}: {feedback[:200]}",
                )

            # Log to Phoenix
            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(span_id, stage, scores, blackboard["eval_criteria"])

        # Write to blackboard
        eval_record = {
            "scores": scores,
            "status": status,
            "feedback": feedback,
            "retry_instruction": result.get("retry_instruction", ""),
        }
        blackboard["eval_results"][stage] = eval_record
        blackboard["quality_flags"][stage] = status == "pass"

        # Wire scores into the Agent Pages dashboard
        agent_name = STAGE_AGENT_MAP.get(stage)
        if agent_name:
            page_manager.record_eval(agent_name, scores)

        _marks = "  ".join(
            f"{'✓' if v >= criteria.get(m, 0.0) else '✗'} {m} {v:.2f}"
            for m, v in scores.items()
        )
        print(f"  [Evaluator:{stage}] {_marks} → {status.upper()}")
        if status != "pass" and feedback:
            print(f"               ↳ {feedback[:160]}")
        return eval_record

    def _call_llm(self, stage: str, criteria: dict, stage_output: dict, blackboard: dict | None = None, rubric: dict | None = None) -> dict:
        """Call Gemini to run evaluation of stage output against criteria."""
        client = get_gemini_client()
        template = fetch_prompt("generic_evaluator_prompt", GENERIC_EVALUATOR_PROMPT, blackboard=blackboard, agent_name="GenericEvaluatorAgent")
        prompt = template.format(
            stage=stage,
            stage_output=json.dumps(stage_output, indent=2),
            eval_criteria=json.dumps(criteria, indent=2),
            eval_rubric=json.dumps(rubric or {}, indent=2),
        )

        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=EvaluatorResponse,
                temperature=0.2,
            ),
        )
        return json.loads(response.text)
