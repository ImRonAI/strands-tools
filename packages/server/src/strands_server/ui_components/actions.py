# pyright: strict
"""Action URL and follow-up prompt builders shared across Places, Map, and Comparison UIs."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import quote_plus

from mcp.types import ToolAnnotations
from prefab_ui.rx import Rx

from strands_server.ui_components.models import Place, SuggestedField

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


def directions_url(place: Place) -> str | None:
    """Build a public Google Maps Directions outbound URL from coordinates or street address."""
    if place.latitude is not None and place.longitude is not None:
        return (
            f"https://www.google.com/maps/dir/?api=1"
            f"&destination={place.latitude},{place.longitude}"
        )
    if place.address and place.address.strip():
        return (
            f"https://www.google.com/maps/dir/?api=1"
            f"&destination={quote_plus(place.address.strip())}"
        )
    return None


def tel_url(phone: str | None) -> str | None:
    """Build a `tel:` URI from a phone string, or `None` if no digits are present."""
    if not phone:
        return None
    allowed = set("+0123456789*#,")
    cleaned = "".join(ch for ch in phone if ch in allowed)
    if not any(ch.isdigit() for ch in cleaned):
        return None
    return f"tel:{cleaned}"


def cta_label(place: Place) -> str:
    """Return the primary CTA button label for a place ('Book' vs 'Ask agent')."""
    return "Book" if place.kind in ("provider", "facility") else "Ask agent"


def cta_icon(place: Place) -> str:
    """Return the primary CTA button icon name for a place."""
    return "calendar" if place.kind in ("provider", "facility") else "sparkles"


def ask_message(place: Place) -> str:
    """Build the `SendMessage` prompt for a place's primary CTA button."""
    loc = f" ({place.address})" if place.address else ""
    if place.kind in ("provider", "facility"):
        return (
            f"Help me book an appointment or check availability at {place.name}{loc}. "
            f"Share what details I need and any preparation steps."
        )
    return f"Tell me more about {place.name}{loc} and help me with next steps."


def compare_message_rx(places: Sequence[Place]) -> str:
    """Build a reactive `SendMessage` template listing all currently shortlisted places."""
    parts = [
        str(
            Rx(f"places.{i}.shortlisted").then(
                f"{p.name} ({p.category or p.kind}"
                + (f", {p.address}" if p.address else "")
                + "); ",
                "",
            )
        )
        for i, p in enumerate(places)
    ]
    joined = "".join(parts)
    return (
        f"Compare these shortlisted places: {joined}"
        "Research additional fields of interest that matter for choosing between them "
        "(with sources), then call `show_comparison` to render a side-by-side comparison."
    )


def add_fields_message_rx(
    places: Sequence[Place],
    suggested_fields: Sequence[SuggestedField],
) -> str:
    """Build a reactive `SendMessage` template for 'Add & refresh' chip selection in Level-1 comparison."""
    place_names = ", ".join(p.name for p in places)
    chip_parts = [
        str(Rx(f"suggest.{sf.key}").then(f"{sf.label}; ", ""))
        for sf in suggested_fields
    ]
    selected_expr = "".join(chip_parts)
    return (
        f"For the comparison of {place_names}, research and add these fields: {selected_expr}"
        "Then re-render `show_comparison` with the updated rows and sources."
    )


def deeper_message(places: Sequence[Place], priorities: Sequence[str] = ()) -> str:
    """Build the Level-1 -> Level-2 'Go deeper' `SendMessage` prompt."""
    place_names = ", ".join(p.name for p in places)
    prio_clause = (
        f" prioritizing {', '.join(priorities)}"
        if priorities
        else ""
    )
    return (
        f"Go one level deeper and build rich comparison profiles for: {place_names}{prio_clause}. "
        "Research each place's strengths, watch-outs, key facts, fit score (0–100) with rationale, "
        "and detailed topic sections with sources, then call `show_comparison_profiles`."
    )


def dig_message(place: Place, topic: str | None = None) -> str:
    """Build the Level-2 -> Level-3 'Dig deeper' `SendMessage` prompt for a specific place or section."""
    if topic:
        return (
            f"Dig deeper into '{topic}' for {place.name}. "
            "Research specific evidence, details, and citations, then re-render "
            "`show_comparison_profiles` with an expanded or newly added section."
        )
    return (
        f"Dig deeper into {place.name}: research deeper credentials, patient/customer sentiment, "
        "pricing/coverage specifics, and edge-case watch-outs, then re-render "
        "`show_comparison_profiles` with the new section added."
    )
