"""
Prompt templates for all agents.

All prompts are plain strings with {}-style placeholders.
Constants here are the v0 baseline. Use fetch_prompt() to load the active
version from Phoenix Prompt Hub at runtime (falls back to the local constant
if Phoenix is unreachable or the prompt has not been registered yet).
"""

from .task_framer_prompt import TASK_FRAMER_PROMPT
from .planner_retriever_prompt import PLANNER_RETRIEVER_PROMPT
from .planner_prompt import PLANNER_PROMPT
from .evidence_extractor_prompt import EVIDENCE_EXTRACTOR_PROMPT
from .synthesis_prompt import SYNTHESIS_PROMPT
from .skeptic_prompt import SKEPTIC_PROMPT
from .reconciler_prompt import RECONCILER_PROMPT
from .generic_evaluator_prompt import GENERIC_EVALUATOR_PROMPT

__all__ = [
    "TASK_FRAMER_PROMPT",
    "PLANNER_RETRIEVER_PROMPT",
    "PLANNER_PROMPT",
    "EVIDENCE_EXTRACTOR_PROMPT",
    "SYNTHESIS_PROMPT",
    "SKEPTIC_PROMPT",
    "RECONCILER_PROMPT",
    "GENERIC_EVALUATOR_PROMPT",
    "fetch_prompt",
]


def fetch_prompt(
    name: str,
    fallback: str,
    tag: str = "production",
    blackboard: dict | None = None,
    agent_name: str | None = None,
) -> str:
    """
    Fetch the active prompt template for an agent.

    Resolution order:
      1. HEAD iteration snapshot from pages.db (agent_name required) — picks up
         applied inspector/developer changes immediately without promotion, so
         each iteration can be scored independently before choosing one to promote.
      2. Promoted image snapshot in the agent page registry — last known stable version.
      3. blackboard["active_prompt_versions"][name] — version promoted by PhoenixInspector
      4. Phoenix Prompt Hub tagged version (tag="production"), then latest
      5. Local fallback constant

    Never raises — observability must not crash the pipeline.
    """
    if agent_name:
        try:
            from app.agent_pages.page_manager import page_manager as _pm
            page = _pm.get_page(agent_name)
            if page and page.iterations:
                head = next(
                    (it for it in page.iterations if it.iter_num == page.head_iter), None
                )
                if head and head.prompt_snapshot:
                    return head.prompt_snapshot
        except Exception:
            pass

    if agent_name:
        try:
            from app.agent_pages import registry as _reg
            img = _reg.get_current_image(agent_name)
            if img and img.prompt_snapshot:
                return img.prompt_snapshot
        except Exception:
            pass

    try:
        from app.instrumentation.phoenix_setup import get_phoenix_client
        client = get_phoenix_client()

        # Step 1: check blackboard for a promoted version ID
        if blackboard:
            version_id = (blackboard.get("active_prompt_versions") or {}).get(name)
            if version_id:
                try:
                    pv = client.prompts.get(prompt_version_id=version_id)
                    dumped = pv._dumps()
                    messages = dumped.get("template", {}).get("messages", [])
                    if messages:
                        content = messages[0].get("content", "")
                        if isinstance(content, str) and content.strip():
                            return content
                except Exception:
                    pass

        # Step 2: try tagged version, then latest
        try:
            pv = client.prompts.get(prompt_identifier=name, tag=tag)
        except Exception:
            pv = client.prompts.get(prompt_identifier=name)
        dumped = pv._dumps()
        messages = dumped.get("template", {}).get("messages", [])
        if messages:
            content = messages[0].get("content", "")
            if isinstance(content, str) and content.strip():
                return content
    except Exception:
        pass
    return fallback
