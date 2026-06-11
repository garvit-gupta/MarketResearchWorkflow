"""
SynthesisAgent — Stage 6a (runs before SkepticAgent).

Drafts the market brief and go-to-market recommendation.
Writes blackboard["draft_brief"].
"""

import json
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import model as _model
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.prompts import SYNTHESIS_PROMPT, fetch_prompt


class BriefSectionsSchema(BaseModel):
    competitive_landscape: str = Field(description="Summary of the competitive environment and players")
    customer_segments: str = Field(description="Analysis of key target segments and pains")
    pricing_anchors: str = Field(description="Pricing strategy and competitive anchors")
    channels: str = Field(description="Key distribution and awareness channels")
    trends: str = Field(description="Crucial market and technological trends")
    risks_and_barriers: str = Field(description="Potential risks and launch barriers")


class SynthesisResponse(BaseModel):
    executive_summary: str = Field(description="High-level executive summary")
    recommendation: str = Field(description="Go/No-Go launch recommendation and primary rationale")
    sections: BriefSectionsSchema = Field(description="Detailed market analysis sections")
    decision_question_answers: list[str] = Field(
        description="One direct, evidence-based answer for each decision question, in the same order as the questions provided"
    )
    assumptions: list[str] = Field(description="List of key assumptions made during synthesis")
    open_questions: list[str] = Field(description="Open questions or follow-up items needing primary research")


class SynthesisAgent:
    MODEL = _model()

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "SynthesisAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "SynthesisAgent")
            span.set_attribute("stage", "synthesis")

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                draft, prompt = self._call_llm(blackboard)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt[:3000])
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(draft)[:500])

            blackboard["draft_brief"] = draft
            _rec = (draft.get("recommendation") or "").strip()
            _rec = (_rec[:400] + "…") if len(_rec) > 400 else _rec
            _ans = draft.get("decision_question_answers") or []
            _secs = draft.get("sections") or {}
            print(
                f"  [SynthesisAgent] draft brief written · {len(_secs)} sections · "
                f"{len(_ans)} decision questions answered · "
                f"{len(draft.get('assumptions', []))} assumptions flagged\n"
                f"               recommendation: \"{_rec}\""
            )

    def _call_llm(self, blackboard: dict) -> dict:
        client = get_gemini_client()
        market_map = blackboard.get("market_map") or blackboard.get("evidence_pack", [])
        # Blackboard override takes priority (used by experiments); then Prompt Hub; then local.
        template = blackboard.get("synthesis_prompt_override") or fetch_prompt(
            "synthesis_prompt", SYNTHESIS_PROMPT, blackboard=blackboard, agent_name="SynthesisAgent"
        )
        evidence_claims = blackboard.get("evidence_claims", [])
        if evidence_claims:
            evidence_summary = (
                f"## Evidence claims (for grounding)\n"
                f"{len(evidence_claims)} evidence claims available\n\n"
            )
        else:
            evidence_summary = ""
        prompt = template.format(
            market_map=json.dumps(market_map, indent=2),
            decision_questions=json.dumps(blackboard["decision_questions"], indent=2),
            research_workstreams=json.dumps(blackboard.get("research_workstreams", []), indent=2),
            evidence_summary=evidence_summary,
        )
        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=SynthesisResponse,
                temperature=0.3,
            ),
        )
        return json.loads(response.text), prompt
