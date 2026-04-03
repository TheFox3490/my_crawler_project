from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


IncidentCategory = Literal[
    "Database",
    "Network",
    "Security/DDoS",
    "Hardware",
    "Application",
    "Configuration",
    "Deployment",
    "Capacity",
    "Performance/Latency",
    "Data Integrity/Corruption",
    "Human Error/Operational",
    "Authentication/Authorization",
    "Third-party dependency",
    "Unknown",
]

InfrastructureKind = Literal[
    "Cloud",
    "Bare-metal",
    "Network Provider",
    "CDN",
    "DNS",
    "Kubernetes",
    "Datacenter",
    "Third-party service",
    "Message Broker/Queue",
    "Serverless",
    "Virtualization/Hypervisor",
    "Unknown",
]

DocumentKind = Literal[
    "postmortem",
    "incident_report",
    "status_update",
    "unknown",
]


class SearchIncidentsInput(BaseModel):
    query_text: Optional[str] = Field(
        default=None,
        description="Natural-language semantic query. Prefer using this for the main retrieval signal.",
    )
    document_kinds: list[DocumentKind] = Field(
        default_factory=list,
        description="Optional normalized document kinds to filter by.",
    )
    incident_categories: list[IncidentCategory] = Field(
        default_factory=list,
        description="Optional normalized incident categories. Use canonical enum values only.",
    )
    infrastructure: list[InfrastructureKind] = Field(
        default_factory=list,
        description="Optional normalized infrastructure categories. Use canonical enum values only.",
    )
    company: Optional[str] = Field(
        default=None,
        description="Optional exact company filter.",
    )
    tech_stack_text: Optional[str] = Field(
        default=None,
        description="Optional text refinement for tech_stack_text. Use cautiously because text search may be strict.",
    )
    key_terms_text: Optional[str] = Field(
        default=None,
        description="Optional text refinement for key_terms_text. Use cautiously because text search may be strict.",
    )
    limit: int = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum number of brief hits to return.",
    )


class GetIncidentDetailsInput(BaseModel):
    point_id: Optional[str] = Field(
        default=None,
        description="Qdrant point_id. Prefer this when available.",
    )
    url: Optional[str] = Field(
        default=None,
        description="Document URL. Use when point_id is not available.",
    )
    include_markdown: bool = Field(
        default=False,
        description="Whether to include markdown_content in the result.",
    )
    markdown_char_limit: int = Field(
        default=4000,
        ge=500,
        le=20000,
        description="Maximum number of markdown characters to include if include_markdown=True.",
    )


class SimilarIncidentReference(BaseModel):
    point_id: str = Field(description="Qdrant point_id of the similar incident.")
    url: str = Field(description="Source URL of the similar incident.")
    company: Optional[str] = Field(default=None, description="Company name if known.")
    name: Optional[str] = Field(default=None, description="Document title if known.")
    why_relevant: str = Field(description="Why this incident is relevant to the user's question.")


class SubmitFinalAnswerInput(BaseModel):
    summary: str = Field(description="Short grounded summary answering the user's request.")
    likely_patterns: list[str] = Field(default_factory=list)
    similar_incidents: list[SimilarIncidentReference] = Field(default_factory=list)
    recommended_checks: list[str] = Field(default_factory=list)
    possible_mitigations: list[str] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)
    references: list[str] = Field(
        default_factory=list,
        description="Usually source URLs or brief source identifiers.",
    )