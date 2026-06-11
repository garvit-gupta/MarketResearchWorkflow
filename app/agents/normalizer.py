"""
SourceNormalizerAgent — Production configuration (Stage 3).

Converts all raw documents from source_batches into a common NormalizedSource schema.
Calls Gemini to extract key passages and infer metadata from each raw source.
An after_agent_callback verifies schema completeness.
"""

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from openinference.semconv.trace import SpanAttributes
from pydantic import BaseModel, Field
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import FLASH
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry


class NormalizedSourceSchema(BaseModel):
    passages: list[str] = Field(description="2-4 key factual passages extracted from the source content")
    publisher: str = Field(description="Publisher or website domain name inferred from URL or content")
    source_type: str = Field(description="One of: news, research_report, industry_website, blog, search_result")
    pub_date: str = Field(description="Estimated publication date YYYY-MM-DD, or '2025-01-01' if unknown")
    trust_signal: float = Field(description="Credibility score 0.0-1.0: 0.9+ for major publications, 0.7 for industry sites, 0.5 for blogs/search_results")


class SourceNormalizerAgent:
    MODEL = FLASH

    REQUIRED_FIELDS = {
        "source_id", "url", "publisher", "source_type",
        "pub_date", "geography", "workstream", "passages", "trust_signal",
    }

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()

        with tracer.start_as_current_span(
            "SourceNormalizerAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "SourceNormalizerAgent")
            span.set_attribute("stage", "normalization")

            source_batches = blackboard["source_batches"]
            total = sum(len(v) for v in source_batches.values())
            geography = blackboard["product_profile"].get("geography", "US")

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.MODEL)
                llm.set_attribute(SpanAttributes.INPUT_VALUE, f"Normalise {total} raw sources")
                normalized = self._normalize_all(source_batches, geography)
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, f"{len(normalized)} sources normalised")

            blackboard["normalized_sources"].update(normalized)

            missing_fields = self._check_schema(blackboard["normalized_sources"])
            if missing_fields:
                span.set_attribute("schema_errors", str(missing_fields))

            span.set_attribute("sources_normalised", len(blackboard["normalized_sources"]))
            print(f"  [Normalizer] {len(blackboard['normalized_sources'])} sources normalised")

    def _normalize_all(self, source_batches: dict, geography: str) -> dict:
        all_sources = [
            (ws, s) for ws, sources in source_batches.items() for s in sources
        ]
        results = {}
        with ThreadPoolExecutor(max_workers=max(len(source_batches), 6)) as pool:
            futures = {
                pool.submit(self._normalize_one, ws, source, geography): source["source_id"]
                for ws, source in all_sources
            }
            for future in as_completed(futures):
                sid = futures[future]
                try:
                    results[sid] = future.result()
                except Exception:
                    results[sid] = self._fallback_normalize(sid, all_sources, geography)
        return results

    def _normalize_one(self, workstream: str, source: dict, geography: str) -> dict:
        client = get_gemini_client()
        raw = source.get("raw", "")
        url = source.get("url", "unknown")
        prompt = (
            f"You are normalizing a web source for market research.\n"
            f"URL: {url}\n"
            f"Raw content:\n{raw[:1500]}\n\n"
            f"Extract 2-4 key factual passages relevant to market research, "
            f"infer the publisher and source type, estimate the publication date, "
            f"and assign a credibility score."
        )
        response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=NormalizedSourceSchema,
                temperature=0.1,
            ),
        )
        data = json.loads(response.text)
        return {
            "source_id": source["source_id"],
            "url": url,
            "workstream": workstream,
            "geography": geography,
            "passages": data.get("passages") or [raw[:300]],
            "publisher": data.get("publisher", "unknown"),
            "source_type": data.get("source_type", "website"),
            "pub_date": data.get("pub_date", "2025-01-01"),
            "trust_signal": float(data.get("trust_signal", 0.7)),
        }

    def _fallback_normalize(self, sid: str, all_sources: list, geography: str) -> dict:
        source = next((s for _, s in all_sources if s["source_id"] == sid), {})
        ws = next((ws for ws, s in all_sources if s["source_id"] == sid), "unknown")
        return {
            "source_id": sid,
            "url": source.get("url", ""),
            "workstream": ws,
            "geography": geography,
            "passages": [source.get("raw", "")[:300]],
            "publisher": "unknown",
            "source_type": "website",
            "pub_date": "2025-01-01",
            "trust_signal": 0.5,
        }

    def _check_schema(self, normalized_sources: dict) -> list:
        errors = []
        for sid, source in normalized_sources.items():
            missing = self.REQUIRED_FIELDS - set(source.keys())
            if missing:
                errors.append({"source_id": sid, "missing": list(missing)})
        return errors
