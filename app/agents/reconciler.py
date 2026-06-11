"""
ReconcilerAgent — Stage 7.

Merges the draft brief and skeptic memo into an improved final market brief.
Addresses each skeptic challenge explicitly.
Writes blackboard["final_brief"].
"""

import json
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.prompts import RECONCILER_PROMPT, fetch_prompt


class ReconciledSectionsSchema(BaseModel):
    competitive_landscape: str = Field(description="Reconciled competitive environment details")
    customer_segments: str = Field(description="Reconciled target segments and pains")
    pricing_anchors: str = Field(description="Reconciled pricing structures")
    channels: str = Field(description="Reconciled marketing/distribution channels")
    trends: str = Field(description="Reconciled trends details")
    risks_and_barriers: str = Field(description="Reconciled risks and barriers details")


class ReconcilerResponse(BaseModel):
    executive_summary: str = Field(description="The reconciled executive summary incorporating skeptic feedback")
    recommendation: str = Field(description="The final launch recommendation with robust reasoning and risk adjustments")
    sections: ReconciledSectionsSchema = Field(description="Reconciled detailed sections of the brief")
    caveats: list[str] = Field(description="Skeptic challenges that could not be fully answered, represented as launch caveats")
    addressed_challenges: list[str] = Field(description="Skeptic challenges that were successfully addressed in the final brief")
    decision_question_answers: list[str] = Field(description="One direct, evidence-based answer per decision question, in the same order as the questions provided")


class ReconcilerAgent:
    MODEL = _model()

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "ReconcilerAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "ReconcilerAgent")
            span.set_attribute("stage", "reconciliation")

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                final, prompt = self._call_llm(blackboard)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt[:3000])
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(final)[:500])

            blackboard["final_brief"] = final
            _rec = (final.get("recommendation") or "").strip()
            _rec = (_rec[:400] + "…") if len(_rec) > 400 else _rec
            _addressed = final.get("addressed_challenges") or []
            _caveats = final.get("caveats") or []
            print(
                f"  [Reconciler] final brief merged · {len(_addressed)} skeptic challenge(s) addressed · "
                f"{len(_caveats)} caveat(s) added\n"
                f"               final recommendation: \"{_rec}\""
            )

    def _call_llm(self, blackboard: dict) -> dict:
        client = get_gemini_client()
        template = fetch_prompt("reconciler_prompt", RECONCILER_PROMPT, blackboard=blackboard, agent_name="ReconcilerAgent")
        prompt = template.format(
            draft_brief=json.dumps(blackboard.get("draft_brief", {}), indent=2),
            skeptic_memo=json.dumps(blackboard.get("skeptic_memo", {}), indent=2),
            decision_questions=json.dumps(blackboard.get("decision_questions", []), indent=2),
        )
        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ReconcilerResponse,
                temperature=0.3,
            ),
        )
        return json.loads(response.text), prompt
