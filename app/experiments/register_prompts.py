"""
Register all agent prompts in Phoenix Prompt Hub (v0 baseline versions).

Run once to seed the Prompt Hub. Re-running is safe — it creates new versions
of existing prompts rather than erroring.

Usage:
    uv run python -m app.experiments.register_prompts
"""

import app  # loads .env / RUN_MODE
from app.instrumentation.phoenix_setup import get_phoenix_client
from phoenix.client.types import PromptVersion
from phoenix.client.__generated__.v1 import PromptMessage

from app.prompts.task_framer_prompt import TASK_FRAMER_PROMPT
from app.prompts.planner_retriever_prompt import PLANNER_RETRIEVER_PROMPT
from app.prompts.synthesis_prompt import SYNTHESIS_PROMPT
from app.prompts.skeptic_prompt import SKEPTIC_PROMPT
from app.prompts.reconciler_prompt import RECONCILER_PROMPT
from app.prompts.generic_evaluator_prompt import GENERIC_EVALUATOR_PROMPT
from app.prompts.evidence_extractor_prompt import EVIDENCE_EXTRACTOR_PROMPT
from app.instrumentation.model_config import FLASH, PRO


_REGISTRY = [
    ("task_framer_prompt",          TASK_FRAMER_PROMPT,          PRO,   "TaskFramerAgent — structures product brief into research contract"),
    ("planner_retriever_prompt",    PLANNER_RETRIEVER_PROMPT,    PRO,   "PlannerRetrieverAgent — decomposes brief and retrieves web evidence"),
    ("synthesis_prompt",            SYNTHESIS_PROMPT,            PRO,   "SynthesisAgent — drafts market brief from evidence (v0 baseline)"),
    ("skeptic_prompt",              SKEPTIC_PROMPT,              PRO,   "SkepticAgent — adversarially reviews the draft brief"),
    ("reconciler_prompt",           RECONCILER_PROMPT,           PRO,   "ReconcilerAgent — merges draft brief and skeptic memo"),
    ("generic_evaluator_prompt",    GENERIC_EVALUATOR_PROMPT,    PRO,   "GenericEvaluatorAgent — LLM-as-judge for any stage"),
    ("evidence_extractor_prompt",   EVIDENCE_EXTRACTOR_PROMPT,   FLASH, "EvidenceExtractorAgent — extracts atomic claims with citations"),
]


def _make_version(template: str, model_name: str) -> PromptVersion:
    return PromptVersion(
        [PromptMessage(role="user", content=template)],
        model_name=model_name,
        model_provider="GOOGLE",
        template_format="F_STRING",
    )


def main() -> None:
    client = get_phoenix_client()
    print("Registering prompts in Phoenix Prompt Hub...\n")
    for name, template, model, description in _REGISTRY:
        version = _make_version(template, model)
        try:
            client.prompts.create(
                version=version,
                name=name,
                prompt_description=description,
            )
            print(f"  [{name}] registered")
        except Exception as exc:
            print(f"  [{name}] error: {exc}")
    print("\nDone. Prompts are now visible in Phoenix Prompt Hub.")


if __name__ == "__main__":
    main()
