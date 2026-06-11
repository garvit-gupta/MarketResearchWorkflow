"""Pydantic models for all research artifacts produced by worker agents."""

from __future__ import annotations
from typing import Literal, Optional
from pydantic import BaseModel, Field


class ProductProfile(BaseModel):
    name: str
    category: str
    geography: str
    buyer: str
    primary_decision: str
    constraints: dict = Field(default_factory=dict)


class ResearchPlan(BaseModel):
    """Mapping of workstream name → list of sub-questions."""
    workstreams: dict[str, list[str]] = Field(default_factory=dict)


class NormalizedSource(BaseModel):
    source_id: str
    url: str
    publisher: str
    source_type: str
    pub_date: str
    geography: str
    workstream: str
    passages: list[str]
    trust_signal: float = Field(ge=0.0, le=1.0)


class EvidenceClaim(BaseModel):
    claim_id: str
    claim_text: str
    source_id: Optional[str]
    evidence_span: str
    topic: str
    claim_type: Literal["descriptive", "comparative", "inferential"]
    confidence: float = Field(ge=0.0, le=1.0)


class Competitor(BaseModel):
    name: str
    positioning: str
    pricing: str
    strengths: list[str]
    weaknesses: list[str]


class CustomerSegment(BaseModel):
    profile: str
    pain: str


class Risk(BaseModel):
    name: str
    severity: Literal["low", "medium", "high"]


class MarketMap(BaseModel):
    competitors: list[Competitor] = Field(default_factory=list)
    segments: list[CustomerSegment] = Field(default_factory=list)
    pricing: dict = Field(default_factory=dict)
    channels: list[str] = Field(default_factory=list)
    trends: list[str] = Field(default_factory=list)
    risks: list[Risk] = Field(default_factory=list)
    open_gaps: list[str] = Field(default_factory=list)


class DraftBrief(BaseModel):
    executive_summary: str = ""
    recommendation: str = ""
    sections: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class SkepticMemo(BaseModel):
    weak_claims: list[str] = Field(default_factory=list)
    missing_alternatives: list[str] = Field(default_factory=list)
    unsupported_assumptions: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)


class FinalBrief(BaseModel):
    executive_summary: str = ""
    recommendation: str = ""
    sections: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    addressed_challenges: list[str] = Field(default_factory=list)
    decision_question_answers: dict[str, str] = Field(default_factory=dict)
