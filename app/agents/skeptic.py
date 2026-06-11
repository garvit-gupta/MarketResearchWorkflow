"""
SkepticAgent — Stage 6b (runs after SynthesisAgent).

Adversarially reviews the draft brief.
Produces a structured challenge memo.
Writes blackboard["skeptic_memo"].
"""

import json
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.prompts import SKEPTIC_PROMPT, fetch_prompt


class SkepticResponse(BaseModel):
    weak_claims: list[str] = Field(description="Claims in the brief that lack sufficient supporting evidence")
    missing_alternatives: list[str] = Field(description="Direct or indirect market substitutes/options ignored by the brief")
    unsupported_assumptions: list[str] = Field(description="Implicit assumptions that have no cited backing")
    evidence_gaps: list[str] = Field(description="Crucial market dimensions where data is missing")
    contradicting_evidence: list[str] = Field(description="Evidence in the package that contradicts the brief's assertions")


class SkepticAgent:
    MODEL = _model()

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "SkepticAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "SkepticAgent")
            span.set_attribute("stage", "skeptic")

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                memo, prompt = self._call_llm(blackboard)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt[:3000])
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(memo)[:500])

            blackboard["skeptic_memo"] = memo
            span.set_attribute(
                "challenge_count",
                len(memo.get("weak_claims", []))
                + len(memo.get("unsupported_assumptions", [])),
            )
            print(
                f"  [SkepticAgent] skeptic_memo written, "
                f"{len(memo.get('weak_claims', []))} weak claims flagged"
            )

    def _call_llm(self, blackboard: dict) -> dict:
        client = get_gemini_client()
        evidence_summary = (
            f"{len(blackboard.get('evidence_claims', []))} evidence claims available"
        )
        prompt = fetch_prompt("skeptic_prompt", SKEPTIC_PROMPT, agent_name="SkepticAgent").format(
            draft_brief=json.dumps(blackboard.get("draft_brief", {}), indent=2),
            evidence_summary=evidence_summary,
        )
        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=SkepticResponse,
                temperature=0.3,
            ),
        )
        return json.loads(response.text), prompt
