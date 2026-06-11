"""
PlannerAgent — Production configuration (Stage 1).

Decomposes the research contract into workstreams and sub-questions.
Writes blackboard["research_plan"].
"""

import json
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.instrumentation.phoenix_setup import log_span_evals
from app.prompts import PLANNER_PROMPT, fetch_prompt


class PlannerResponse(BaseModel):
    workstreams: dict[str, list[str]] = Field(
        description="A dictionary mapping each workstream to a list of specific search questions"
    )


class PlannerAgent:
    MODEL = _model()

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "PlannerAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "PlannerAgent")
            span.set_attribute("stage", "planning")

            research_workstreams = blackboard.get("research_workstreams", [])
            prompt = fetch_prompt("planner_prompt", PLANNER_PROMPT, agent_name="PlannerAgent").format(
                product_profile=json.dumps(blackboard["product_profile"], indent=2),
                decision_questions=json.dumps(blackboard["decision_questions"], indent=2),
                research_workstreams=json.dumps(research_workstreams, indent=2),
            )

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt)
                result = self._call_llm(blackboard)
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(result)[:800])

            blackboard["research_plan"] = result["workstreams"]

            scores = self._compute_eval_scores(result["workstreams"], len(research_workstreams))
            blackboard["eval_results"]["planning"] = scores
            blackboard["quality_flags"]["planning"] = all(
                scores.get(m, 0) >= blackboard["eval_criteria"].get("planning", {}).get(m, 0.75)
                for m in scores
            )

            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(span_id, "planning", scores, blackboard["eval_criteria"])
            for m, v in scores.items():
                span.set_attribute(f"eval.{m}", v)
            eval_status = "pass" if blackboard["quality_flags"]["planning"] else "retry"
            span.set_attribute("eval.status", eval_status)
            span.set_attribute(
                SpanAttributes.OUTPUT_VALUE,
                json.dumps({"workstreams": list(result["workstreams"].keys())}),
            )
            print(f"  [Planner] plan={list(result['workstreams'].keys())}, eval={eval_status}")

    def _compute_eval_scores(self, workstreams: dict, expected_count: int = 6) -> dict:
        workstream_coverage = round(min(len(workstreams) / max(expected_count, 6), 1.0), 2)
        total_qs = sum(len(qs) for qs in workstreams.values())
        avg_qs = total_qs / max(len(workstreams), 1)
        specificity = round(min(avg_qs / 3.0, 1.0), 2)
        return {
            "workstream_coverage": workstream_coverage,
            "specificity": specificity,
        }

    def _call_llm(self, blackboard: dict) -> dict:
        """Call Gemini to decompose the research contract into specific questions."""
        client = get_gemini_client()
        research_workstreams = blackboard.get("research_workstreams") or ["competitors", "segments", "pricing", "channels", "trends", "risks"]
        prompt = fetch_prompt("planner_prompt", PLANNER_PROMPT, agent_name="PlannerAgent").format(
            product_profile=json.dumps(blackboard["product_profile"], indent=2),
            decision_questions=json.dumps(blackboard["decision_questions"], indent=2),
            research_workstreams=json.dumps(research_workstreams, indent=2),
        )

        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=PlannerResponse,
                temperature=0.2,
            ),
        )
        return json.loads(response.text)
