"""
Data models for the Agent Page system.

AgentPage   — lifecycle record for one agent's self-improvement history.
Iteration   — a single snapshot (prompt + scores) within a page.
InjectionRequest — a developer-supplied change queued for the next iteration.
DependencyFlag   — raised when an upstream promotion causes a downstream regression.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Iteration(BaseModel):
    iter_num: int
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())
    source: Literal["base", "auto", "developer", "inspector"]
    prompt_snapshot: str = ""
    scores: dict[str, float] = Field(default_factory=dict)
    delta_overall: Optional[float] = None  # % change vs previous scored iteration
    notes: str = ""
    on_path: bool = True        # False when HEAD has been moved past this iteration
    scores_pending: bool = False  # True until the next pipeline run fills in scores


class InjectionRequest(BaseModel):
    injection_id: str
    instruction: str
    change_type: Literal["prompt_rule", "threshold_change", "routing_change"]
    apply_mode: Literal["next_iteration", "immediate"]
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    author: str = ""
    applied_at_iter: Optional[int] = None


class DependencyFlag(BaseModel):
    flag_id: str
    agent_name: str
    upstream_agent: str
    upstream_version: str
    detected_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    pre_scores: dict[str, float] = Field(default_factory=dict)
    post_scores: dict[str, float] = Field(default_factory=dict)
    status: Literal["open", "dismissed", "auto_improving", "resolving_manual", "resolved"] = "open"
    resolution_notes: str = ""


class ImageRecord(BaseModel):
    """Immutable snapshot created every time a page is promoted to a new image version."""
    image_id: str
    agent_name: str
    version: str
    tagged_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    description: str = ""
    iter_num: int = 1
    scores: dict[str, float] = Field(default_factory=dict)
    prompt_snapshot: str = ""
    improvements: list[str] = Field(default_factory=list)


class PipelineRun(BaseModel):
    """Record of a single end-to-end pipeline execution."""
    run_id: str
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat())
    mode: str = "demo"
    product_name: str = ""
    status: str = "unknown"
    trace_id: str = ""
    stage_scores: dict[str, dict] = Field(default_factory=dict)
    active_image_versions: dict[str, str] = Field(default_factory=dict)


class AgentPage(BaseModel):
    page_id: str
    agent_name: str
    image_version: str = "v1.0"
    stage: str = ""
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat())
    status: Literal["improving", "auto_locked", "manual", "ready", "promoted", "stable"] = "stable"
    auto_budget_used: int = 0
    auto_budget_total: int = 3
    head_iter: int = 1
    iterations: list[Iteration] = Field(default_factory=list)
    dependency_flags: list[DependencyFlag] = Field(default_factory=list)
    blackboard_reads: list[str] = Field(default_factory=list)
    blackboard_writes: list[str] = Field(default_factory=list)
    injection_queue: list[InjectionRequest] = Field(default_factory=list)
