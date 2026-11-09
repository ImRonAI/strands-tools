# pyright: strict
"""Pydantic models for curated Prefab UI & Custom HTML MCP App tools."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Place(BaseModel):
    """Normalized business, healthcare provider, or facility record."""

    id: str = Field(description="Stable identifier for this place within the result set.")
    name: str = Field(description="Display name of the business, provider, or facility.")
    kind: Literal["business", "provider", "facility"] = Field(
        default="business",
        description="Entity kind. 'provider' and 'facility' use a primary 'Book' CTA; 'business' uses 'Ask agent'.",
    )
    category: str | None = Field(
        default=None,
        description="Primary category or specialty (e.g. 'Dentist', 'Urgent Care', 'Coffee Shop').",
    )
    latitude: float | None = Field(
        default=None,
        ge=-90.0,
        le=90.0,
        description="WGS84 latitude. Required to place a pin on show_places_map.",
    )
    longitude: float | None = Field(
        default=None,
        ge=-180.0,
        le=180.0,
        description="WGS84 longitude. Required to place a pin on show_places_map.",
    )
    address: str | None = Field(
        default=None,
        description="Formatted street address or locality.",
    )
    phone: str | None = Field(
        default=None,
        description="Contact phone number for tel: action.",
    )
    website: str | None = Field(
        default=None,
        description="Official website URL (https:// or http://).",
    )
    rating: float | None = Field(
        default=None,
        ge=0.0,
        le=5.0,
        description="Average star rating on a 0–5 scale.",
    )
    review_count: int | None = Field(
        default=None,
        ge=0,
        description="Total number of reviews.",
    )
    price_level: str | None = Field(
        default=None,
        description="Price tier indicator (e.g. '$', '$$', '$$$', or 'In-network').",
    )
    open_now: bool | None = Field(
        default=None,
        description="Whether the place is currently open.",
    )
    hours: list[str] = Field(
        default_factory=list,
        description="Formatted operating hours lines (e.g. ['Mon–Fri: 8:00 AM – 5:00 PM']).",
    )
    distance: str | None = Field(
        default=None,
        description="Formatted distance from search origin (e.g. '1.2 mi').",
    )
    photo_url: str | None = Field(
        default=None,
        description="HTTPS image URL to inline server-side as a data: URI (falls back to monogram on failure).",
    )
    highlights: list[str] = Field(
        default_factory=list,
        description="Short highlight tags (e.g. 'Accepting new patients', 'Same-day appointments').",
    )
    summary: str | None = Field(
        default=None,
        description="Concise 1–2 sentence description of the place.",
    )
    source: str | None = Field(
        default=None,
        description="Source attribution label (e.g. 'NPPES Registry', 'CMS Care Compare', 'Web').",
    )
    source_url: str | None = Field(
        default=None,
        description="Optional outbound URL for the source attribution.",
    )


class Source(BaseModel):
    """Citation source for comparison tables and comparison profiles."""

    title: str = Field(description="Short citation title or domain label.")
    url: str = Field(description="Source URL (https://...).")


class ComparisonCell(BaseModel):
    """Single place's value for a comparison row."""

    value: str = Field(description="Primary compared value for this place and field.")
    note: str | None = Field(
        default=None,
        description="Optional qualifier or context shown beneath the primary value.",
    )
    source: int | None = Field(
        default=None,
        ge=1,
        description="1-based index into the top-level sources list.",
    )


class ComparisonField(BaseModel):
    """One row in the Level-1 side-by-side comparison table."""

    key: str = Field(description="Machine key for this comparison criterion.")
    label: str = Field(description="Human-readable row header label.")
    group: str | None = Field(
        default=None,
        description="Optional section group label (e.g. 'Access & Availability', 'Cost & Coverage').",
    )
    cells: dict[str, ComparisonCell] = Field(
        default_factory=dict,
        description="Mapping from place.id to ComparisonCell.",
    )
    best: list[str] = Field(
        default_factory=list,
        description="List of place.id values that lead on this criterion (highlighted with .sx-best).",
    )


class SuggestedField(BaseModel):
    """Unresearched comparison criterion the user can toggle and ask the agent to add."""

    key: str = Field(description="State key slug (alphanumeric/underscore).")
    label: str = Field(description="Chip label shown to the user.")
    why: str | None = Field(
        default=None,
        description="Short explanation of why this criterion is useful.",
    )


def _empty_int_list() -> list[int]:
    return []


def _empty_section_list() -> list[ProfileSection]:
    return []


class ProfileSection(BaseModel):
    """Expandable deep-research section inside a Level-2/Level-3 ComparisonProfile."""

    key: str = Field(description="Stable section key.")
    title: str = Field(description="Section heading.")
    body: str = Field(description="Detailed narrative findings for this section.")
    bullets: list[str] = Field(
        default_factory=list,
        description="Key bullet points for quick scanning.",
    )
    sources: list[int] = Field(
        default_factory=_empty_int_list,
        description="1-based indices into the top-level sources list.",
    )


class ComparisonProfile(BaseModel):
    """Deep comparison profile for a single place (Level 2 & Level 3)."""

    place: Place = Field(description="Place metadata and contact actions.")
    fit_score: int | None = Field(
        default=None,
        ge=0,
        le=100,
        description="0–100 fit score against the user's priorities.",
    )
    fit_rationale: str | None = Field(
        default=None,
        description="1-sentence explanation of the fit score.",
    )
    summary: str = Field(description="Executive summary of how this place stacks up.")
    strengths: list[str] = Field(
        default_factory=list,
        description="Standout advantages of this option.",
    )
    watch_outs: list[str] = Field(
        default_factory=list,
        description="Trade-offs, caveats, or things to verify.",
    )
    key_facts: dict[str, str] = Field(
        default_factory=dict,
        description="Ordered key-value pairs for quick reference.",
    )
    sections: list[ProfileSection] = Field(
        default_factory=_empty_section_list,
        description="Deep-dive topic sections (expanded by Level-3 'Dig deeper' requests).",
    )
