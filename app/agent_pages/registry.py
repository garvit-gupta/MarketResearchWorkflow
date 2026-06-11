"""
Image Registry — tracks every promoted Agent Image and every pipeline run.

AgentImage lifecycle:
  AgentPage (self-improving) → promote() → ImageRecord tagged in registry
  Each ImageRecord is immutable: version, scores, prompt, list of improvements.

PipelineRun lifecycle:
  run_market_research() starts → record_pipeline_run() called at end
  Each run captures which image version was active per agent.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from .models import ImageRecord, PipelineRun
from . import store


# ── Image registry ────────────────────────────────────────────────────────────

def tag_image(
    agent_name: str,
    version: str,
    iter_num: int,
    prompt_snapshot: str,
    scores: dict[str, float],
    improvements: list[str],
    description: str = "",
) -> ImageRecord:
    """Create an immutable ImageRecord for a promoted agent iteration."""
    if not description:
        description = (
            f"{agent_name} promoted to {version} with "
            f"{len(improvements)} improvement(s)."
        )
    record = ImageRecord(
        image_id=str(uuid.uuid4()),
        agent_name=agent_name,
        version=version,
        description=description,
        iter_num=iter_num,
        scores=scores,
        prompt_snapshot=prompt_snapshot,
        improvements=improvements,
    )
    store.save_image_record(record)
    print(f"  [Registry] tagged {agent_name} → {version} (image_id={record.image_id[:8]})")
    return record


def get_image_history(agent_name: str) -> list[ImageRecord]:
    return store.load_image_history(agent_name)


def get_all_images() -> list[ImageRecord]:
    return store.load_all_image_records()


def get_current_image(agent_name: str) -> ImageRecord | None:
    """Return the most recently tagged image for agent_name."""
    history = store.load_image_history(agent_name)
    return history[0] if history else None


def get_image_by_id(image_id: str) -> ImageRecord | None:
    return store.load_image_by_id(image_id)


def rollback_to_image(image_id: str):
    """Restore an agent page to a previously promoted image. Returns the updated AgentPage."""
    from app.agent_pages.page_manager import page_manager
    return page_manager.rollback_to_image(image_id)


# ── Pipeline run history ──────────────────────────────────────────────────────

def record_pipeline_run(
    run_id: str,
    mode: str,
    product_name: str,
    status: str,
    trace_id: str,
    stage_scores: dict[str, dict],
    active_image_versions: dict[str, str],
) -> PipelineRun:
    """Persist a record of one full pipeline execution."""
    run = PipelineRun(
        run_id=run_id,
        mode=mode,
        product_name=product_name,
        status=status,
        trace_id=trace_id,
        stage_scores=stage_scores,
        active_image_versions=active_image_versions,
    )
    store.save_pipeline_run(run)
    return run


def get_run_history(limit: int = 50) -> list[PipelineRun]:
    return store.load_pipeline_runs(limit)
