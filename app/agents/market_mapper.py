"""
MarketMapperAgent — Production configuration (Stage 5).

Pre-condition: only runs if all retrieval workstreams passed their eval thresholds.
Skipped entirely if retrieval was escalated (blackboard["status"] == "escalate").

Clusters evidence claims into market map dimensions.
Writes blackboard["market_map"].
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


class CompetitorSchema(BaseModel):
    name: str = Field(description="Name of competitor")
    positioning: str = Field(description="Market positioning of competitor")
    pricing: str = Field(description="Competitor pricing model")
    strengths: list[str] = Field(description="Key strengths")
    weaknesses: list[str] = Field(description="Key weaknesses")


class SegmentSchema(BaseModel):
    profile: str = Field(description="Target customer segment profile")
    pain: str = Field(description="Primary pain points or needs")


class PricingSchema(BaseModel):
    floor: float = Field(description="Estimated price floor")
    ceiling: float = Field(description="Estimated price ceiling")
    anchor: str = Field(description="Anchor pricing strategy")


class RiskSchema(BaseModel):
    name: str = Field(description="Type of launch risk")
    severity: str = Field(description="Severity e.g. low, medium, high")


class MarketMapperResponse(BaseModel):
    competitors: list[CompetitorSchema] = Field(description="List of direct/indirect competitors analyzed")
    segments: list[SegmentSchema] = Field(description="Key market segments mapped")
    pricing: PricingSchema = Field(description="Market pricing bounds")
    channels: list[str] = Field(description="Effective marketing/distribution channels identified")
    trends: list[str] = Field(description="Key market/industry trends")
    risks: list[RiskSchema] = Field(description="Top launch risks identified")
    open_gaps: list[str] = Field(description="Open questions or data gaps identified")
    additional_dimensions: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Findings from product-specific research dimensions beyond the standard six, keyed by dimension name",
    )


class MarketMapperAgent:
    MODEL = FLASH

    def should_run(self, blackboard: dict) -> bool:
        """Gate check: only run if all retrievers passed."""
        if blackboard.get("status") == "escalate":
            return False
        criteria = blackboard["eval_criteria"].get("retrieval", {})
        for ws in blackboard.get("research_plan", {}):
            scores = blackboard["eval_results"].get(f"retrieval_{ws}", {})
            if any(scores.get(m, 0) < t for m, t in criteria.items()):
                return False
        return True

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "MarketMapperAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "MarketMapperAgent")
            span.set_attribute("stage", "mapping")
            span.set_attribute("claims_count", len(blackboard["evidence_claims"]))

            prompt = (
                f"Cluster {len(blackboard['evidence_claims'])} claims "
                "into market map dimensions"
            )

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, prompt)
                market_map = self._call_llm(blackboard)
                llm.set_attribute(
                    SpanAttributes.OUTPUT_VALUE,
                    json.dumps({k: len(v) if isinstance(v, list) else v
                                for k, v in market_map.items()})
                )

            blackboard["market_map"] = market_map

            scores = self._compute_eval_scores(market_map)
            threshold = blackboard["eval_criteria"]["mapping"]["dimension_coverage"]
            if scores["dimension_coverage"] < threshold:
                status = "warn"
                missing = [d for d in self._REQUIRED_DIMENSIONS if not market_map.get(d)]
                span.set_attribute(
                    "warning",
                    f"dimension_coverage below threshold; missing standard dimensions: {missing}",
                )
            else:
                status = "pass"

            blackboard["eval_results"]["mapping"] = scores
            blackboard["quality_flags"]["mapping"] = status != "retry"

            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(span_id, "mapping", scores, blackboard["eval_criteria"])
            for m, v in scores.items():
                span.set_attribute(f"eval.{m}", v)
            span.set_attribute("eval.status", status)
            span.set_attribute(
                "open_gaps", json.dumps(market_map.get("open_gaps", []))
            )

            print(
                f"  [MarketMapper] market_map complete, "
                f"eval={status} "
                f"(dimension_coverage={scores['dimension_coverage']:.2f})"
            )

    _REQUIRED_DIMENSIONS = ["competitors", "segments", "pricing", "channels", "trends", "risks"]

    def _compute_eval_scores(self, market_map: dict) -> dict:
        standard_filled = sum(1 for d in self._REQUIRED_DIMENSIONS if market_map.get(d))
        dimension_coverage = round(standard_filled / len(self._REQUIRED_DIMENSIONS), 2)

        competitors = market_map.get("competitors") or []
        if competitors:
            consistent = sum(1 for c in competitors if c.get("name") and c.get("positioning"))
            internal_consistency = round(consistent / len(competitors), 2)
        else:
            internal_consistency = 0.5

        return {
            "dimension_coverage": dimension_coverage,
            "internal_consistency": internal_consistency,
        }

    def _call_llm(self, blackboard: dict) -> dict:
        """Call Gemini to cluster extracted claims into organized mapping dimensions."""
        client = get_gemini_client()
        claims = blackboard.get("evidence_claims", [])
        claims_text = "\n".join([
            f"- Topic: {c.get('topic', '')} | Claim: {c.get('claim_text', '')} | Source: {c.get('source_id', '')}"
            for c in claims
        ])

        research_plan = blackboard.get("research_plan", {})
        extra_dims = [k for k in research_plan if k not in self._REQUIRED_DIMENSIONS]
        extra_note = (
            f" Cluster claims from product-specific dimensions ({', '.join(extra_dims)}) into additional_dimensions."
            if extra_dims else ""
        )
        prompt = (
            f"Analyze and cluster the following extracted factual claims into market map dimensions "
            f"for the product {blackboard['product_profile'].get('name', 'Product')}.\n"
            f"Cluster standard-dimension claims (competitors, segments, pricing, channels, trends, risks) "
            f"into their respective structured fields.{extra_note}\n\n"
            f"Claims:\n{claims_text}\n"
        )

        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=MarketMapperResponse,
                temperature=0.2,
            ),
        )
        return json.loads(response.text)
