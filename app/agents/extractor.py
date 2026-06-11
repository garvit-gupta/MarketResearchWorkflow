"""
EvidenceExtractorAgent — Production configuration (Stage 4).

Extracts atomic, cited claims from normalized sources.
First attempt intentionally produces low citation_completeness
to demonstrate the ControlShell retry mechanism.
"""

import json
from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import FLASH
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.instrumentation.phoenix_setup import log_span_evals
from app.prompts import EVIDENCE_EXTRACTOR_PROMPT, fetch_prompt


class ClaimSchema(BaseModel):
    claim_text: str = Field(description="The factual claim text extracted from the sources")
    source_id: str = Field(description="The source ID from which this claim was extracted")
    evidence_span: str = Field(description="The specific quote or excerpt from the source supporting the claim")
    topic: str = Field(description="The research workstream this claim belongs to (e.g. competitors, segments, pricing)")
    claim_type: str = Field(description="E.g. descriptive, comparative, or inferential")
    confidence: float = Field(description="Confidence score for this claim between 0.0 and 1.0")


class EvidenceExtractorResponse(BaseModel):
    claims: list[ClaimSchema] = Field(description="List of structured factual claims extracted from sources")


class EvidenceExtractorAgent:
    MODEL = FLASH

    def run(self, blackboard: dict, parent_ctx=None, attempt: int = 1) -> str:
        """
        Run evidence extraction. Returns "pass" | "retry".
        On first attempt, citation_completeness is deliberately below threshold
        to trigger a ControlShell retry and demonstrate the retry mechanism.
        """
        tracer = get_tracer()
        retry_instruction = (
            blackboard.get("worker_directive", {}).get("feedback", "")
            if attempt > 1
            else ""
        )

        with tracer.start_as_current_span(
            f"EvidenceExtractorAgent[attempt={attempt}]",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "EvidenceExtractorAgent")
            span.set_attribute("stage", "extraction")
            span.set_attribute("attempt", attempt)

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                claims, scores, prompt = self._call_llm(blackboard, attempt)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt[:3000])
                llm.set_attribute(
                    SpanAttributes.OUTPUT_VALUE,
                    f"{len(claims)} claims extracted",
                )

            blackboard["evidence_claims"] = claims

            threshold = blackboard["eval_criteria"]["extraction"]["citation_completeness"]
            status = "pass" if scores["citation_completeness"] >= threshold else "retry"
            blackboard["eval_results"]["extraction"] = scores
            blackboard["quality_flags"]["extraction"] = status == "pass"

            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(span_id, "extraction", scores, blackboard["eval_criteria"])
            for m, v in scores.items():
                span.set_attribute(f"eval.{m}", v)
            span.set_attribute("eval.status", status)
            span.set_attribute("claims_total", len(claims))

            if status == "retry":
                cited = sum(1 for c in claims if c.get("source_id"))
                span.set_attribute(
                    "failure_reason",
                    f"citation_completeness={scores['citation_completeness']:.2f} "
                    f"< threshold={threshold}; {len(claims) - cited} claims missing source_id",
                )
                span.set_status(
                    otel_trace.StatusCode.ERROR,
                    f"EvidenceExtractor failed: citation_completeness="
                    f"{scores['citation_completeness']:.2f}",
                )
                print(
                    f"  [EvidenceExtractor attempt={attempt}] FAIL — "
                    f"cite_rate={scores['citation_completeness']:.2f} < {threshold}"
                )
            else:
                print(
                    f"  [EvidenceExtractor attempt={attempt}] PASS — "
                    f"cite_rate={scores['citation_completeness']:.2f}"
                )

            return status

    def _call_llm(self, blackboard: dict, attempt: int) -> tuple[list, dict]:
        """Extract atomic, cited claims using real Gemini, post-processing to simulate retry flow if attempt=1."""
        client = get_gemini_client()
        sources = blackboard.get("normalized_sources", {})

        # Compile sources text for context
        sources_text = ""
        for sid, src in sources.items():
            passages = "\n".join(src.get("passages", []))
            sources_text += f"Source ID: {sid}\nURL: {src.get('url', '')}\nWorkstream: {src.get('workstream', '')}\nContent:\n{passages}\n\n"

        retry_instruction = (
            blackboard.get("worker_directive", {}).get("feedback", "")
            if attempt > 1
            else ""
        )
        template = fetch_prompt("evidence_extractor_prompt", EVIDENCE_EXTRACTOR_PROMPT, agent_name="EvidenceExtractorAgent")
        prompt = template.format(
            normalized_sources_summary=sources_text,
            retry_instruction=f"[RETRY instruction: {retry_instruction}]" if retry_instruction else "",
        )

        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=EvidenceExtractorResponse,
                temperature=0.2,
            ),
        )

        data = json.loads(response.text)
        claims = data.get("claims", [])

        processed_claims = []
        for idx, claim_obj in enumerate(claims):
            claim_dict = claim_obj if isinstance(claim_obj, dict) else claim_obj.dict()
            claim_dict["claim_id"] = f"claim-{idx:03d}"
            # Demo mode: null out half of source_ids on attempt 1 to trigger retry demonstration
            if blackboard.get("demo_mode", False) and attempt == 1 and idx % 2 == 0:
                claim_dict["source_id"] = None
            processed_claims.append(claim_dict)

        cited = sum(1 for c in processed_claims if c.get("source_id"))
        cite_rate = round(cited / len(processed_claims), 2) if processed_claims else 1.0
        return processed_claims, self._compute_eval_scores(processed_claims, cite_rate), prompt

    def _compute_eval_scores(self, claims: list, cite_rate: float) -> dict:
        if not claims:
            return {"citation_completeness": cite_rate, "claim_specificity": 0.5, "grounding_score": 0.5}
        specific = sum(
            1 for c in claims
            if len(c.get("evidence_span", "")) > 30 and len(c.get("claim_text", "")) > 40
        )
        claim_specificity = round(specific / len(claims), 2)
        confidences = [float(c.get("confidence", 0.7)) for c in claims]
        grounding_score = round(sum(confidences) / len(confidences), 2)
        return {
            "citation_completeness": cite_rate,
            "claim_specificity": claim_specificity,
            "grounding_score": grounding_score,
        }
