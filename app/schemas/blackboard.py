"""
Blackboard (shared state) schema.

All agents read from and write to a single shared dict.
This module defines the Pydantic model for type-safe construction
and the default factory for new runs.
"""

from __future__ import annotations
import threading
from datetime import datetime
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class EvalCriteria(BaseModel):
    """Per-metric threshold config for a single stage."""
    model_config = {"extra": "allow"}


class EvalResult(BaseModel):
    """Evaluation output for a single stage."""
    scores: dict[str, float] = Field(default_factory=dict)
    status: Literal["pass", "retry", "escalate", "warn"] = "retry"
    feedback: str = ""


class Blackboard(BaseModel):
    # ── Task definition ──────────────────────────────────────────────────────
    task_type: str = "market_research"
    task_input: dict[str, Any] = Field(default_factory=dict)
    product_profile: dict[str, Any] = Field(default_factory=dict)
    decision_questions: list[str] = Field(default_factory=list)
    scope_constraints: dict[str, Any] = Field(default_factory=dict)

    # ── Run configuration ────────────────────────────────────────────────────
    demo_mode: bool = False
    research_workstreams: list[str] = Field(default_factory=list)

    # ── Research artifacts (production) ──────────────────────────────────────
    research_plan: dict[str, list[str]] = Field(default_factory=dict)
    source_batches: dict[str, list[dict]] = Field(default_factory=dict)
    normalized_sources: dict[str, dict] = Field(default_factory=dict)
    evidence_claims: list[dict] = Field(default_factory=list)
    market_map: dict[str, Any] = Field(default_factory=dict)

    # ── Research artifacts (hackathon / shared) ───────────────────────────────
    planner_output: dict[str, Any] = Field(default_factory=dict)
    evidence_pack: list[dict] = Field(default_factory=list)
    draft_brief: dict[str, Any] = Field(default_factory=dict)
    skeptic_memo: dict[str, Any] = Field(default_factory=dict)
    final_brief: dict[str, Any] = Field(default_factory=dict)

    # ── Governance ───────────────────────────────────────────────────────────
    eval_criteria: dict[str, dict[str, float]] = Field(default_factory=dict)
    eval_rubrics: dict[str, dict[str, str]] = Field(default_factory=dict)
    eval_results: dict[str, Any] = Field(default_factory=dict)
    quality_flags: dict[str, bool] = Field(default_factory=dict)
    worker_directive: dict[str, Any] = Field(default_factory=dict)
    current_stage: str = ""
    iteration_counts: dict[str, int] = Field(default_factory=dict)
    max_iterations: int = 3
    status: Literal["running", "pass", "retry", "escalate", "failed"] = "running"

    # ── Phoenix integration ──────────────────────────────────────────────────
    trace_id: str = ""
    run_id: str = ""
    dataset_ids: list[str] = Field(default_factory=list)
    experiment_ids: list[str] = Field(default_factory=list)
    active_prompt_versions: dict[str, str] = Field(default_factory=dict)
    improvement_log: list[dict] = Field(default_factory=list)
    quality_warnings: list[dict] = Field(default_factory=list)


DEFAULT_EVAL_CRITERIA: dict[str, dict[str, float]] = {
    "planning_retrieval": {
        "coverage": 0.80,
        "source_relevance": 0.70,
        "source_credibility": 0.70,
    },
    "planning": {
        "workstream_coverage": 0.85,
        "specificity": 0.75,
        "decision_alignment": 0.80,
    },
    "retrieval": {
        "source_relevance": 0.70,
        "source_credibility": 0.70,
        "workstream_coverage": 0.80,
    },
    "extraction": {
        "citation_completeness": 0.90,
        "claim_specificity": 0.75,
        "grounding_score": 0.80,
    },
    "mapping": {
        "dimension_coverage": 0.85,
        "internal_consistency": 0.80,
    },
    "synthesis": {
        "groundedness": 0.80,
        "completeness": 0.80,
        "assumption_explicitness": 0.75,
        "recommendation_defensibility": 0.75,
    },
    "final_brief": {
        "recommendation_defensibility": 0.75,
        "decision_alignment": 0.70,
    },
}


# Per-metric rubric definitions used by GenericEvaluatorAgent (LLM-as-judge).
# Each entry defines what the metric measures and what separates a high score
# from a low one, so the judge scores against an explicit definition rather
# than inferring meaning from the metric name alone. Metric names are reused
# across stages, so this is a single global lookup.
METRIC_RUBRICS: dict[str, str] = {
    # ── planning_retrieval / retrieval ──
    "coverage": (
        "Fraction of the research plan's topics/workstreams for which at least "
        "one credible source was retrieved.\n"
        "0.8-1.0: every workstream has 2+ relevant sources. "
        "0.5-0.79: most workstreams covered, one has zero sources. "
        "0.0-0.49: multiple workstreams have no sources retrieved."
    ),
    "source_relevance": (
        "How directly retrieved sources address the workstream they were "
        "retrieved for (topic match, not just keyword overlap).\n"
        "0.8-1.0: sources are on-topic and substantive for their workstream. "
        "0.5-0.79: some sources are tangential or only partially on-topic. "
        "0.0-0.49: many sources are off-topic or generic SEO content."
    ),
    "source_credibility": (
        "Quality/authority of retrieved sources (primary research, recognized "
        "industry publications, official filings vs. blogs, forums, "
        "unattributed content).\n"
        "0.8-1.0: majority are primary/authoritative sources. "
        "0.5-0.79: a healthy mix with some low-authority sources. "
        "0.0-0.49: dominated by low-authority or unverifiable sources."
    ),

    # ── planning ──
    "workstream_coverage": (
        "Whether the research workstreams collectively span every dimension "
        "needed to answer decision_questions and product_profile (competitors, "
        "market size, customers, pricing, regulatory, etc. as applicable).\n"
        "0.8-1.0: no relevant dimension lacks a workstream. "
        "0.5-0.79: one secondary dimension is missing. "
        "0.0-0.49: a dimension central to a decision question has no workstream."
    ),
    "specificity": (
        "Whether each workstream's research questions name concrete entities, "
        "metrics, geographies, or segments rather than generic phrasing.\n"
        "0.8-1.0: every workstream specifies what/who/where to investigate. "
        "0.5-0.79: most workstreams are specific, one is generic. "
        "0.0-0.49: workstreams read as boilerplate ('research the market')."
    ),
    "decision_alignment": (
        "Whether each item in decision_questions maps to a workstream "
        "(planning) or a section/recommendation (final_brief) that directly "
        "answers it.\n"
        "0.8-1.0: every decision question has a clear, traceable owner. "
        "0.5-0.79: mapping exists but is indirect for one question. "
        "0.0-0.49: one or more decision questions have no traceable answer."
    ),

    # ── extraction (currently self-scored; included for consistency) ──
    "citation_completeness": (
        "Fraction of extracted claims that carry a valid source_id present in "
        "normalized_sources.\n"
        "0.9-1.0: effectively all claims are cited. "
        "0.7-0.89: a small minority are uncited. "
        "0.0-0.69: a material share of claims are uncited or unverifiable."
    ),
    "claim_specificity": (
        "Fraction of claims that are concrete, atomic statements with a "
        "specific evidence_span (>30 chars) and claim_text (>40 chars), rather "
        "than vague paraphrases.\n"
        "0.8-1.0: nearly all claims are specific and atomic. "
        "0.5-0.79: a noticeable share are vague or compound. "
        "0.0-0.49: most claims are generic or unsupported by a real span."
    ),
    "grounding_score": (
        "Average confidence across extracted claims, reflecting how directly "
        "each claim is supported by its cited passage.\n"
        "0.8-1.0: claims are tightly supported by their cited text. "
        "0.5-0.79: some claims require inference beyond the cited passage. "
        "0.0-0.49: claims are weakly or speculatively connected to sources."
    ),

    # ── mapping ──
    "dimension_coverage": (
        "Whether the market_map covers all dimensions relevant to the "
        "decision_questions (e.g. competitive landscape, market sizing, "
        "customer segments, trends/regulatory factors) with populated, "
        "non-empty content for each.\n"
        "0.8-1.0: all relevant dimensions populated with substantive content. "
        "0.5-0.79: one dimension is thin or missing. "
        "0.0-0.49: multiple dimensions missing or placeholder-only."
    ),
    "internal_consistency": (
        "Whether facts/figures/claims within the market_map agree with each "
        "other and with evidence_claims (no contradictory numbers, competitor "
        "positions, or trend directions across sections).\n"
        "0.8-1.0: no contradictions found. "
        "0.5-0.79: a minor inconsistency in a non-critical detail. "
        "0.0-0.49: contradictory claims about the same fact across sections."
    ),

    # ── synthesis / final_brief ──
    "groundedness": (
        "Whether every substantive claim, statistic, or recommendation in the "
        "output traces to a source_id present in evidence_claims/evidence_pack "
        "— no fabricated figures.\n"
        "0.8-1.0: all load-bearing claims are traceable to real sources. "
        "0.5-0.79: minor framing/transition statements are uncited but key "
        "claims are. "
        "0.0-0.49: a load-bearing claim (market size, competitor data) is "
        "uncited or cites a nonexistent source_id."
    ),
    "completeness": (
        "Whether the output substantively answers every item in "
        "decision_questions and includes all expected sections (executive "
        "summary, market analysis, recommendation, risks).\n"
        "0.8-1.0: every decision question answered specifically; all sections "
        "populated. "
        "0.5-0.79: all questions touched but one or more answers are generic "
        "or shallow. "
        "0.0-0.49: at least one decision question is unaddressed or a required "
        "section is missing/empty."
    ),
    "assumption_explicitness": (
        "Whether projections, extrapolations, or inferences that go beyond "
        "cited evidence are explicitly flagged as assumptions/estimates rather "
        "than stated as fact.\n"
        "0.8-1.0: every extrapolation is clearly labeled with its basis. "
        "0.5-0.79: most are flagged; one or two inferences read as fact. "
        "0.0-0.49: speculation and evidence-backed claims are "
        "indistinguishable."
    ),
    "recommendation_defensibility": (
        "Whether the recommendation follows logically from the cited evidence "
        "and (for final_brief) addresses risks/counterpoints raised in "
        "skeptic_memo.\n"
        "0.8-1.0: recommendation is directly evidence-backed and addresses "
        "raised counterpoints. "
        "0.5-0.79: reasonable and mostly evidence-based but a counterpoint is "
        "unaddressed. "
        "0.0-0.49: recommendation contradicts the evidence or ignores major "
        "risks."
    ),
}


# Per-stage rubric, derived from DEFAULT_EVAL_CRITERIA so each stage only sees
# rubric entries for the metrics it is actually scored on.
DEFAULT_EVAL_RUBRICS: dict[str, dict[str, str]] = {
    stage: {metric: METRIC_RUBRICS[metric] for metric in metrics if metric in METRIC_RUBRICS}
    for stage, metrics in DEFAULT_EVAL_CRITERIA.items()
}


class ThreadSafeBlackboard(dict):
    """
    Thread-safe subclass of dict.
    Protects all read/write operations with a threading.Lock.
    Automatically wraps any nested dictionaries in ThreadSafeBlackboard (sharing the same lock)
    so that nested mutations (e.g. blackboard["eval_results"]["synthesis"] = ...) are also thread-safe.
    """
    def __init__(self, data=None, lock=None):
        self._lock = lock if lock is not None else threading.RLock()
        if data is not None:
            # Recursively convert input data
            wrapped_data = {}
            for k, v in data.items():
                if isinstance(v, dict) and not isinstance(v, ThreadSafeBlackboard):
                    wrapped_data[k] = ThreadSafeBlackboard(v, lock=self._lock)
                elif isinstance(v, list):
                    wrapped_data[k] = [
                        ThreadSafeBlackboard(item, lock=self._lock) if isinstance(item, dict) and not isinstance(item, ThreadSafeBlackboard) else item
                        for item in v
                    ]
                else:
                    wrapped_data[k] = v
            super().__init__(wrapped_data)
        else:
            super().__init__()

    def __getitem__(self, key):
        with self._lock:
            return super().__getitem__(key)

    def __setitem__(self, key, value):
        with self._lock:
            if isinstance(value, dict) and not isinstance(value, ThreadSafeBlackboard):
                value = ThreadSafeBlackboard(value, lock=self._lock)
            elif isinstance(value, list):
                value = [
                    ThreadSafeBlackboard(item, lock=self._lock) if isinstance(item, dict) and not isinstance(item, ThreadSafeBlackboard) else item
                    for item in value
                ]
            super().__setitem__(key, value)

    def __delitem__(self, key):
        with self._lock:
            super().__delitem__(key)

    def __contains__(self, key):
        with self._lock:
            return super().__contains__(key)

    def get(self, key, default=None):
        with self._lock:
            return super().get(key, default)

    def setdefault(self, key, default=None):
        with self._lock:
            if isinstance(default, dict) and not isinstance(default, ThreadSafeBlackboard):
                default = ThreadSafeBlackboard(default, lock=self._lock)
            val = super().setdefault(key, default)
            return val

    def update(self, *args, **kwargs):
        with self._lock:
            temp = dict(*args, **kwargs)
            for k, v in temp.items():
                self[k] = v

    def keys(self):
        with self._lock:
            return super().keys()

    def values(self):
        with self._lock:
            return super().values()

    def items(self):
        with self._lock:
            return super().items()

    def copy(self):
        with self._lock:
            raw_dict = {}
            for k, v in super().items():
                if isinstance(v, ThreadSafeBlackboard):
                    raw_dict[k] = v.copy()
                else:
                    raw_dict[k] = v
            return ThreadSafeBlackboard(raw_dict, lock=self._lock)


def new_blackboard(task_input: dict, run_id: Optional[str] = None) -> ThreadSafeBlackboard:
    """Return a fresh blackboard dict for a new run, wrapped in a thread-safe container."""
    if run_id is None:
        run_id = f"run-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    bb = Blackboard(
        task_input=task_input,
        eval_criteria=DEFAULT_EVAL_CRITERIA,
        eval_rubrics=DEFAULT_EVAL_RUBRICS,
        run_id=run_id,
    )
    return ThreadSafeBlackboard(bb.model_dump())
