"""
Auto-improve runner — Phoenix Inspector is the sole source of suggestions.

Two improvement paths exist in this system:
  1. Phoenix Inspector (this module) — reads real error traces from Arize Phoenix,
     proposes a targeted prompt addition, creates an 'inspector' iteration.
  2. Developer injection (page_manager.queue_injection) — engineer provides a
     direct rule; creates a 'developer' iteration immediately or at next cycle.

Budget (default 3 slots per page) applies to Phoenix-Inspector-driven iterations.
Developer injections are unlimited and do not consume the budget.
"""

from __future__ import annotations

from .page_manager import page_manager
from .dependency_tracker import get_agent_base_prompts


def preview_inspection(agent_name: str) -> dict:
    """
    Run the Phoenix Inspector for agent_name and return the proposal dict.

    Does NOT consume budget and does NOT create an iteration — call
    apply_inspection() after the user reviews the summary.

    Returns a proposal dict with keys: agent, change_type, rationale,
    suggested_addition, target_metric, expected_lift, experiment_dataset,
    and _pattern (failure cluster data for display).
    """
    from app.agents.phoenix_inspector import PhoenixInspectorAgent
    from app.instrumentation import PhoenixMCPUnavailable

    blackboard: dict = {
        "run_id": f"preview_{agent_name}",
        "improvement_log": [],
    }
    try:
        return PhoenixInspectorAgent().run(blackboard, apply=False)
    except ImportError as exc:
        return _unavailable_proposal(agent_name, f"ADK not installed: {exc}")
    except PhoenixMCPUnavailable as exc:
        return _unavailable_proposal(agent_name, str(exc))
    except Exception as exc:
        return _unavailable_proposal(agent_name, str(exc))


def apply_inspection(agent_name: str, proposal: dict) -> bool:
    """
    Apply a proposal that was previously returned by preview_inspection().

    Consumes one budget slot and creates a pending 'inspector' iteration.
    Returns False if the budget is exhausted.
    """
    consumed = page_manager.consume_auto_budget(agent_name)
    if not consumed:
        return False

    addition = proposal.get("suggested_addition", "")
    rationale = proposal.get("rationale", "")
    target = proposal.get("agent", agent_name)

    if addition and target != "n/a":
        page_manager.add_inspector_iteration(agent_name, addition, rationale)
    else:
        page_manager.add_inspector_iteration(
            agent_name,
            "Phoenix Inspector unavailable — no suggestion generated.",
            proposal.get("rationale", "No rationale available.")[:200],
        )

    page = page_manager.get_or_create_page(agent_name)
    print(
        f"  [AutoImprover] {agent_name}: applied inspector proposal "
        f"(budget remaining: {page.auto_budget_total - page.auto_budget_used})"
    )
    return True


def _unavailable_proposal(agent_name: str, reason: str) -> dict:
    return {
        "agent": agent_name,
        "change_type": "none",
        "rationale": reason,
        "suggested_addition": "",
        "target_metric": "n/a",
        "expected_lift": 0.0,
        "experiment_dataset": "n/a",
        "_pattern": {
            "pattern_name": "phoenix_unavailable",
            "dominant_stage": "n/a",
            "dominant_metric": "n/a",
            "affected_span_count": 0,
            "avg_failing_score": 0.0,
        },
    }


def run_auto_improve(agent_name: str) -> bool:
    """
    Run one Phoenix-Inspector-driven iteration for agent_name.

    Queries Arize Phoenix for real failed spans, asks Gemini to propose a
    targeted fix, and creates a pending 'inspector' iteration.

    Returns True if an iteration was created, False if budget is exhausted.
    """
    consumed = page_manager.consume_auto_budget(agent_name)
    if not consumed:
        print(f"  [AutoImprover] {agent_name}: budget exhausted — skipped")
        return False

    from app.agents.phoenix_inspector import PhoenixInspectorAgent
    from app.instrumentation import PhoenixMCPUnavailable

    blackboard: dict = {
        "run_id": f"auto_improve_{agent_name}",
        "improvement_log": [],
    }

    try:
        proposal = PhoenixInspectorAgent().run(blackboard)
        # PhoenixInspectorAgent.run() already calls page_manager.add_inspector_iteration()
        # for the agent it identifies. If it proposed for a different agent, also
        # create a generic inspector iteration for the requested agent.
        target = proposal.get("agent", "")
        addition = proposal.get("suggested_addition", "")
        rationale = proposal.get("rationale", "")
        if target and target != agent_name and target != "n/a" and addition:
            page_manager.add_inspector_iteration(agent_name, addition, rationale)
        elif not addition or target == "n/a":
            _add_phoenix_unavailable_iteration(agent_name, "Phoenix Inspector returned no suggestion.")
    except PhoenixMCPUnavailable as exc:
        print(f"  [AutoImprover] {agent_name}: Phoenix MCP unavailable ({exc})")
        _add_phoenix_unavailable_iteration(agent_name, str(exc))
    except Exception as exc:
        print(f"  [AutoImprover] {agent_name}: inspection failed ({exc})")
        _add_phoenix_unavailable_iteration(agent_name, str(exc))

    page = page_manager.get_or_create_page(agent_name)
    budget_left = page.auto_budget_total - page.auto_budget_used
    print(f"  [AutoImprover] {agent_name}: iteration created (budget remaining: {budget_left})")
    return True


def _add_phoenix_unavailable_iteration(agent_name: str, reason: str) -> None:
    """Fallback when Phoenix MCP is unreachable — records the attempt as a pending iteration."""
    page = page_manager.get_or_create_page(agent_name)
    head_iter = next(
        (it for it in page.iterations if it.iter_num == page.head_iter), None
    )
    current_prompt = (
        head_iter.prompt_snapshot
        if head_iter and head_iter.prompt_snapshot
        else get_agent_base_prompts().get(agent_name, "")
    )
    page_manager.add_inspector_iteration(
        agent_name,
        "Phoenix Inspector unavailable — no suggestion generated.",
        f"Inspection skipped: {reason[:200]}",
    )
