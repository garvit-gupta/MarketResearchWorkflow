"""
Blackboard contracts and dependency regression detection.

BLACKBOARD_CONTRACTS maps each agent to the blackboard keys it reads and writes.
When an agent is promoted, the runtime checks whether any downstream agent
(one that reads what the promoted agent writes) has regressed in eval scores.
If so, a DependencyFlag is raised — the developer decides how to handle it.
"""

from __future__ import annotations

# ── Blackboard I/O contracts ──────────────────────────────────────────────────

BLACKBOARD_CONTRACTS: dict[str, dict[str, list[str]]] = {
    "TaskFramerAgent": {
        "reads": ["task_input"],
        "writes": ["product_profile", "decision_questions", "scope_constraints"],
    },
    "PlannerRetrieverAgent": {
        "reads": ["product_profile", "decision_questions"],
        "writes": ["planner_output", "evidence_pack"],
    },
    "PlannerAgent": {
        "reads": ["product_profile", "decision_questions"],
        "writes": ["research_plan"],
    },
    "RetrieverAgent": {
        "reads": ["research_plan"],
        "writes": ["source_batches"],
    },
    "SourceNormalizerAgent": {
        "reads": ["source_batches"],
        "writes": ["normalized_sources"],
    },
    "EvidenceExtractorAgent": {
        "reads": ["normalized_sources"],
        "writes": ["evidence_claims"],
    },
    "MarketMapperAgent": {
        "reads": ["evidence_claims"],
        "writes": ["market_map"],
    },
    "SynthesisAgent": {
        "reads": ["market_map", "evidence_pack", "decision_questions", "evidence_claims"],
        "writes": ["draft_brief"],
    },
    "SkepticAgent": {
        "reads": ["draft_brief"],
        "writes": ["skeptic_memo"],
    },
    "ReconcilerAgent": {
        "reads": ["draft_brief", "skeptic_memo"],
        "writes": ["final_brief"],
    },
    "GenericEvaluatorAgent": {
        "reads": ["eval_criteria", "eval_rubrics"],
        "writes": ["eval_results", "quality_flags"],
    },
}

# Maps pipeline stage name → agent class name (used by evaluator hook)
STAGE_AGENT_MAP: dict[str, str] = {
    "task_framing": "TaskFramerAgent",
    "planning_retrieval": "PlannerRetrieverAgent",
    "planning": "PlannerAgent",
    "retrieval": "RetrieverAgent",
    "normalization": "SourceNormalizerAgent",
    "extraction": "EvidenceExtractorAgent",
    "mapping": "MarketMapperAgent",
    "synthesis": "SynthesisAgent",
    "skeptic": "SkepticAgent",
    "reconciliation": "ReconcilerAgent",
    "final_brief": "ReconcilerAgent",
}

# Maps agent class name → pipeline stage name
AGENT_STAGE_MAP: dict[str, str] = {v: k for k, v in STAGE_AGENT_MAP.items()}


# ── Base prompt lookup (imported lazily to avoid circular imports) ─────────────

def get_agent_base_prompts() -> dict[str, str]:
    from app.prompts import (
        TASK_FRAMER_PROMPT,
        PLANNER_RETRIEVER_PROMPT,
        PLANNER_PROMPT,
        EVIDENCE_EXTRACTOR_PROMPT,
        SYNTHESIS_PROMPT,
        SKEPTIC_PROMPT,
        RECONCILER_PROMPT,
        GENERIC_EVALUATOR_PROMPT,
    )
    return {
        "TaskFramerAgent": TASK_FRAMER_PROMPT,
        "PlannerRetrieverAgent": PLANNER_RETRIEVER_PROMPT,
        "PlannerAgent": PLANNER_PROMPT,
        "EvidenceExtractorAgent": EVIDENCE_EXTRACTOR_PROMPT,
        "SynthesisAgent": SYNTHESIS_PROMPT,
        "SkepticAgent": SKEPTIC_PROMPT,
        "ReconcilerAgent": RECONCILER_PROMPT,
        "GenericEvaluatorAgent": GENERIC_EVALUATOR_PROMPT,
    }


# ── Dependency graph helpers ──────────────────────────────────────────────────

def get_downstream_agents(promoted_agent: str) -> list[str]:
    """Return agents whose reads overlap with promoted_agent's writes."""
    writes = set(BLACKBOARD_CONTRACTS.get(promoted_agent, {}).get("writes", []))
    return [
        agent
        for agent, contract in BLACKBOARD_CONTRACTS.items()
        if agent != promoted_agent and writes & set(contract.get("reads", []))
    ]


def detect_regression(
    pre_scores: dict[str, float],
    post_scores: dict[str, float],
    tolerance: float = 0.05,
) -> bool:
    """Return True if any shared metric dropped by more than tolerance."""
    for metric, pre_val in pre_scores.items():
        post_val = post_scores.get(metric, pre_val)
        if pre_val - post_val > tolerance:
            return True
    return False
