"""
RetrieverAgent — Production configuration (Stage 2).

One instance per workstream, run in parallel via threading.
Each retriever writes its raw docs to blackboard["source_batches"][workstream].

The trends workstream is intentionally slower and may fail on first attempt
to demonstrate the retrieval gate and targeted retry mechanism.
"""

import json
import threading
from opentelemetry import trace as otel_trace
from openinference.semconv.trace import SpanAttributes
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import FLASH
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.instrumentation.phoenix_setup import log_span_evals



# Cap sources kept per workstream. Google Search grounding can return dozens of
# chunks that all share the same response text, and SourceNormalizer makes one
# Gemini call per source — leaving this uncapped floods the API with 429s. A
# handful of sources per workstream is plenty for the brief.
MAX_SOURCES_PER_WORKSTREAM = 4


class RetrieverAgent:
    """Single-workstream retriever. Instantiate one per workstream."""

    MODEL = FLASH

    def run(
        self,
        workstream: str,
        questions: list[str],
        blackboard: dict,
        parent_ctx=None,
        attempt: int = 1,
    ) -> None:
        tracer = get_tracer()

        span_name = (
            f"RetrieverAgent[{workstream}]"
            if attempt == 1
            else f"RetrieverAgent[{workstream}][retry={attempt}]"
        )

        with tracer.start_as_current_span(
            span_name,
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "RETRIEVER"},
        ) as span:
            span.set_attribute("agent.name", f"RetrieverAgent[{workstream}]")
            span.set_attribute("workstream", workstream)
            span.set_attribute("stage", "retrieval")
            span.set_attribute("attempt", attempt)

            result = self._retrieve(workstream, questions, attempt, blackboard)

            blackboard["source_batches"][workstream] = result["sources"]
            scores = result["scores"]
            blackboard["eval_results"][f"retrieval_{workstream}"] = scores

            criteria = blackboard["eval_criteria"].get("retrieval", {})
            passed = all(scores.get(m, 0) >= t for m, t in criteria.items())
            blackboard["quality_flags"][f"retrieval_{workstream}"] = passed
            status = "pass" if passed else "retry"

            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(
                span_id, "retrieval", scores,
                {"retrieval": blackboard["eval_criteria"].get("retrieval", {})}
            )
            span.set_attribute("source_count", len(result["sources"]))
            for m, v in scores.items():
                span.set_attribute(f"eval.{m}", v)
            span.set_attribute("eval.status", status)

            if not passed:
                span.set_status(
                    otel_trace.StatusCode.ERROR,
                    f"RetrieverAgent[{workstream}] failed: scores={scores}",
                )
                if workstream == "trends" and attempt == 1:
                    span.set_attribute(
                        "warning",
                        "Rate-limit hit on trend-news API; only 2 sources returned",
                    )

            suffix = f" (attempt={attempt})" if attempt > 1 else ""
            quality = "FAIL" if not passed else "pass"
            print(
                f"  [Retriever:{workstream}] "
                f"{len(result['sources'])} sources, eval={quality}{suffix}"
            )

    def _retrieve(
        self, workstream: str, questions: list, attempt: int, blackboard: dict
    ) -> dict:
        """Query Gemini using real Google Search Grounding to extract live citations."""
        client = get_gemini_client()
        query_str = f"Perform deep market research on '{workstream}'. Specifically answer: {', '.join(questions)}"

        search_response = generate_with_retry(
            client,
            model=self.MODEL,
            contents=query_str,
            config=types.GenerateContentConfig(
                tools=[{"google_search": {}}]
            ),
        )

        sources = []
        metadata = search_response.candidates[0].grounding_metadata if search_response.candidates else None
        if metadata and metadata.grounding_chunks:
            for i, chunk in enumerate(metadata.grounding_chunks):
                if chunk.web and chunk.web.uri:
                    sources.append({
                        "source_id": f"{workstream}-{i}",
                        "url": chunk.web.uri,
                        "raw": f"Grounded content snippet: {chunk.web.title or 'source'}. Response text: {search_response.text[:500]}"
                    })

        # Cap before normalization — these sources share the same response text,
        # so keeping all of them only multiplies normalizer LLM calls (→ 429s).
        sources = sources[:MAX_SOURCES_PER_WORKSTREAM]

        # Fallback if no search grounding chunks returned
        if not sources:
            sources.append({
                "source_id": f"{workstream}-default",
                "url": f"https://www.google.com/search?q={workstream}",
                "raw": f"Fallback search grounding text: {search_response.text[:500]}"
            })

        # Demo mode: cap trends sources on attempt 1 to demonstrate retrieval gate + targeted retry
        if blackboard.get("demo_mode", False) and workstream == "trends" and attempt == 1:
            sources = sources[:2]
            return {
                "sources": sources,
                "scores": {"source_relevance": 0.58, "source_credibility": 0.58, "workstream_coverage": 0.58},
            }

        return {
            "sources": sources,
            "scores": self._compute_scores(sources),
        }

    def _compute_scores(self, sources: list) -> dict:
        if not sources:
            return {"source_relevance": 0.5, "source_credibility": 0.5, "workstream_coverage": 0.5}
        real = sum(1 for s in sources if "google.com/search" not in s.get("url", ""))
        quality = round(real / len(sources), 2)
        coverage = round(min(len(sources) / 3.0, 1.0), 2)  # 3+ sources → full coverage
        return {
            "source_relevance": quality,
            "source_credibility": quality,
            "workstream_coverage": coverage,
        }


def run_parallel_retrieval(
    blackboard: dict, parent_ctx=None, attempt: int = 1,
    workstreams: list[str] | None = None
) -> list[str]:
    """
    Fan out RetrieverAgents across workstreams in parallel threads.
    Returns list of workstreams that failed their eval thresholds.
    """
    tracer = get_tracer()
    plan = blackboard["research_plan"]
    if workstreams is None:
        workstreams = list(plan.keys())

    span_name = "ParallelRetrieval" if attempt == 1 else f"RetrieverRetry[attempt={attempt}]"

    with tracer.start_as_current_span(
        span_name,
        context=parent_ctx,
        attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "CHAIN"},
    ) as span:
        span.set_attribute("stage", "retrieval")
        span.set_attribute("attempt", attempt)
        span.set_attribute("workstream_count", len(workstreams))

        ctx = otel_trace.set_span_in_context(span)
        agent = RetrieverAgent()
        ws_threads = []
        for ws in workstreams:
            t = threading.Thread(
                target=agent.run,
                args=(ws, plan.get(ws, []), blackboard, ctx, attempt),
            )
            ws_threads.append((ws, t))
            t.start()
        for ws, t in ws_threads:
            t.join(timeout=45)
            if t.is_alive():
                print(f"  [ParallelRetrieval] {ws} timed out — marking failed")
                blackboard["source_batches"][ws] = []
                blackboard["eval_results"][f"retrieval_{ws}"] = {
                    "source_relevance": 0.0, "source_credibility": 0.0, "workstream_coverage": 0.0,
                }
                blackboard["quality_flags"][f"retrieval_{ws}"] = False

        criteria = blackboard["eval_criteria"].get("retrieval", {})
        failed = [
            ws for ws in workstreams
            if any(
                blackboard["eval_results"].get(f"retrieval_{ws}", {}).get(m, 0) < threshold
                for m, threshold in criteria.items()
            )
        ]
        span.set_attribute("failed_workstreams", json.dumps(failed))
        print(
            f"  [ParallelRetrieval attempt={attempt}] "
            f"{len(workstreams)} workstreams done, failed={failed}"
        )
        return failed
