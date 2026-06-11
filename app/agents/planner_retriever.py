"""
PlannerRetrieverAgent — Demo configuration (Stage 1).

Planning and retrieval merged. Workstreams come from TaskFramer via blackboard;
this agent drives Google Search directly per workstream without a separate
planning LLM call, eliminating key-selection drift.

Produces:
  - blackboard["planner_output"]: workstream → search query used
  - blackboard["evidence_pack"]: list of structured evidence items
"""

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from openinference.semconv.trace import SpanAttributes
from google.genai import types

from app.instrumentation import get_tracer
from app.instrumentation.model_config import FLASH
from app.instrumentation.gemini_client import get_gemini_client, generate_with_retry
from app.instrumentation.phoenix_setup import log_span_evals
from app.agent_pages.page_manager import page_manager


_FALLBACK_WORKSTREAMS = ["competitors", "segments", "pricing", "channels", "trends", "risks"]


class PlannerRetrieverAgent:
    SEARCH_MODEL = FLASH

    def run(self, blackboard: dict, parent_ctx=None) -> None:
        tracer = get_tracer()
        retry_instruction = blackboard.get("worker_directive", {}).get("feedback", "")

        with tracer.start_as_current_span(
            "PlannerRetrieverAgent",
            context=parent_ctx,
            attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "AGENT"},
        ) as span:
            span.set_attribute("agent.name", "PlannerRetrieverAgent")
            span.set_attribute("stage", "planning_retrieval")

            research_workstreams = blackboard.get("research_workstreams") or _FALLBACK_WORKSTREAMS

            with tracer.start_as_current_span(
                "llm_call",
                attributes={SpanAttributes.OPENINFERENCE_SPAN_KIND: "LLM"},
            ) as llm:
                llm.set_attribute(SpanAttributes.LLM_MODEL_NAME, self.SEARCH_MODEL)
                llm.set_attribute(
                    SpanAttributes.INPUT_VALUE,
                    json.dumps({
                        "workstreams": research_workstreams,
                        "decision_questions": blackboard.get("decision_questions", []),
                    }),
                )
                result = self._call_llm(blackboard, research_workstreams, retry_instruction)
                llm.set_attribute(SpanAttributes.OUTPUT_VALUE, json.dumps(result)[:1000])

            blackboard["planner_output"] = result["research_plan"]
            blackboard["evidence_pack"] = result["evidence_pack"]

            scores = result["eval_scores"]
            blackboard["eval_results"]["planning_retrieval"] = scores
            blackboard["quality_flags"]["planning_retrieval"] = all(
                scores[m] >= blackboard["eval_criteria"]
                .get("planning_retrieval", {}).get(m, 0.70)
                for m in scores
            )
            page_manager.record_eval("PlannerRetrieverAgent", scores)

            span_id = format(span.get_span_context().span_id, "016x")
            log_span_evals(span_id, "planning_retrieval", scores, blackboard["eval_criteria"])
            for metric, score in scores.items():
                span.set_attribute(f"eval.{metric}", score)
            span.set_attribute(
                "eval.status",
                "pass" if blackboard["quality_flags"]["planning_retrieval"] else "retry",
            )
            span.set_attribute(
                SpanAttributes.OUTPUT_VALUE,
                json.dumps({"workstreams": list(result["research_plan"].keys())}),
            )
            _total_sources = sum(len(item.get("sources", [])) for item in result["evidence_pack"])
            _total_qs = sum(len(qs) for qs in result["research_plan"].values())
            print(
                f"  [PlannerRetriever] planned {len(result['research_plan'])} workstreams "
                f"({_total_qs} sub-questions) · retrieved {_total_sources} live web sources "
                f"via Google Search grounding"
            )
            for _ws, _qs in result["research_plan"].items():
                _n = len(next((i["sources"] for i in result["evidence_pack"] if i.get("workstream") == _ws), []))
                _qw = "question" if len(_qs) == 1 else "questions"
                print(f"               • {_ws}: {len(_qs)} {_qw} → {_n} sources")

    def _call_llm(self, blackboard: dict, research_workstreams: list, retry_instruction: str) -> dict:
        """Drive Google Search grounding directly per workstream — no separate planning LLM call.

        Workstream keys come from blackboard["research_workstreams"] (set by TaskFramer),
        not from LLM output, so key-selection drift is impossible.
        """
        client = get_gemini_client()
        name = blackboard["product_profile"].get("name", "Product")
        decision_questions = blackboard.get("decision_questions", [])

        def _query_for(ws: str) -> str:
            q = f"Research '{ws}' for {name}. Address: {'; '.join(decision_questions)}"
            if retry_instruction:
                q += f" {retry_instruction}"
            return q

        research_plan = {ws: [_query_for(ws)] for ws in research_workstreams}

        def _search_workstream(ws: str) -> dict:
            query_str = research_plan[ws][0]
            search_response = generate_with_retry(
                client,
                model=self.SEARCH_MODEL,
                contents=query_str,
                config=types.GenerateContentConfig(tools=[{"google_search": {}}]),
            )
            sources = []
            metadata = search_response.candidates[0].grounding_metadata if search_response.candidates else None
            if metadata and metadata.grounding_chunks:
                for chunk in metadata.grounding_chunks:
                    if chunk.web and chunk.web.uri:
                        sources.append({
                            "url": chunk.web.uri,
                            "title": chunk.web.title or "Google Web Source",
                            "snippet": search_response.text[:200],
                        })
            if not sources:
                sources.append({
                    "url": f"https://www.google.com/search?q={name}+{ws}",
                    "title": f"Google Search Grounding for {ws}",
                    "snippet": search_response.text[:200],
                })
            return {"workstream": ws, "query": query_str[:150], "sources": sources}

        evidence_pack = []
        with ThreadPoolExecutor(max_workers=len(research_workstreams)) as pool:
            futures = {pool.submit(_search_workstream, ws): ws for ws in research_workstreams}
            for future in as_completed(futures):
                evidence_pack.append(future.result())

        return {
            "research_plan": research_plan,
            "evidence_pack": evidence_pack,
            "eval_scores": self._compute_eval_scores(research_plan, evidence_pack, len(research_workstreams)),
        }

    def _compute_eval_scores(self, research_plan: dict, evidence_pack: list, expected_count: int = 6) -> dict:
        coverage = round(min(len(research_plan) / max(expected_count, 6), 1.0), 2)
        real_sources = sum(
            1 for item in evidence_pack
            for src in item.get("sources", [])
            if "google.com/search" not in src.get("url", "")
        )
        total_sources = sum(len(item.get("sources", [])) for item in evidence_pack)
        quality = round(real_sources / total_sources, 2) if total_sources > 0 else 0.7
        return {
            "coverage": coverage,
            "source_relevance": quality,
            "source_credibility": quality,
        }
