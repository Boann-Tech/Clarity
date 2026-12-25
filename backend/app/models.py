"""Pydantic models for the Clarity API."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class SourceTier(str, Enum):
    primary = "primary"
    fact_check = "fact_check"
    research_paper = "research_paper"
    secondary_news = "secondary_news"
    excluded = "excluded"


class Verdict(str, Enum):
    supported = "supported"
    contradicted = "contradicted"
    misleading = "misleading"
    unverified = "unverified"
    not_checkable = "not_checkable"


class ClaimDomain(str, Enum):
    health_science = "health_science"
    economics_finance = "economics_finance"
    politics_government = "politics_government"
    historical = "historical"
    current_event = "current_event"
    quote_attribution = "quote_attribution"
    other = "other"


# ── Request ──


class PageContext(BaseModel):
    """What the page around a claim says, to complete a sentence such as
    "Prices fell in August" that does not stand alone.
    """

    title: str = Field("", max_length=300)
    site: str = Field("", max_length=253, pattern=r"^[A-Za-z0-9._:\[\]-]*$", description="Host name only")
    published_date: Optional[str] = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$")

    @field_validator("title")
    @classmethod
    def normalize_title(cls, v: str) -> str:
        return " ".join(v.split())


class CheckRequest(BaseModel):
    claim: str = Field(..., min_length=10, max_length=500, description="The claim to check")
    context: Optional[PageContext] = None

    @field_validator("claim")
    @classmethod
    def normalize_claim(cls, v: str) -> str:
        return " ".join(v.split())  # normalize whitespace


class BatchCheckRequest(BaseModel):
    claims: list[str] = Field(..., min_length=1, max_length=10)
    context: Optional[PageContext] = Field(None, description="The page all of the claims come from")

    @field_validator("claims")
    @classmethod
    def validate_claims(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for claim in value:
            claim = " ".join(claim.split())
            if len(claim) < 10 or len(claim) > 500:
                raise ValueError("each claim must be between 10 and 500 characters")
            normalized.append(claim)
        return normalized


# ── Response pieces ──


class CitationSource(BaseModel):
    title: str = Field(..., max_length=300)
    publisher: str = Field(..., max_length=200)
    url: str = Field(..., max_length=2048)
    published_date: Optional[str] = Field(None, description="ISO date or null")
    accessed_at: str = Field(..., description="ISO datetime of retrieval")
    tier: SourceTier
    snippet: str = Field(..., max_length=800, description="Relevant passage from the source")
    relation: Literal["supports", "contradicts", "context"] = Field(
        default="context",
        description="What the passage says about the claim",
    )
    relevance_score: float = Field(default=0.0, ge=0.0, le=1.0)
    retrieval_status: str = Field(
        default="ok",
        description="ok, fetch_error, parse_error, too_large, blocked",
    )


class Assessment(BaseModel):
    verdict: Verdict
    confidence: float = Field(..., ge=0.0, le=1.0)
    explanation: str = Field(..., max_length=600)
    domain: Optional[ClaimDomain] = None


class CheckResponse(BaseModel):
    request_id: str
    claim: str
    normalized_claim: str
    checked_at: str
    assessment: Assessment
    citations: list[CitationSource] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    policy_version: str = "3.0"


class BatchCheckResponse(BaseModel):
    request_id: str
    results: list[CheckResponse]