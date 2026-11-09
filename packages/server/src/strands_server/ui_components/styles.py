# pyright: strict
"""Shared house stylesheet loader and visual helpers for Strands UI components."""

from __future__ import annotations

from pathlib import Path

from strands_server.ui_components.models import Place

_REPO_ROOT = Path(__file__).resolve().parents[5]
_HOUSE_CSS_PATH = _REPO_ROOT / "src" / "skills" / "prefab-design-system" / "assets" / "house.css"

HOUSE_CSS: str = _HOUSE_CSS_PATH.read_text(encoding="utf-8")


def category_icon(place: Place) -> str:
    """Return a Lucide icon name matching the place's category or kind."""
    cat = (place.category or "").lower()
    if any(k in cat for k in ("dent", "orthodont")):
        return "smile"
    if any(k in cat for k in ("cardio", "heart", "vascular")):
        return "heart-pulse"
    if any(k in cat for k in ("pharm", "drug", "med")):
        return "pill"
    if any(k in cat for k in ("eye", "optom", "ophth", "vision")):
        return "eye"
    if any(k in cat for k in ("coffee", "cafe", "bakery", "tea")):
        return "coffee"
    if any(k in cat for k in ("restaurant", "dining", "food", "bistro", "kitchen", "bar")):
        return "utensils"
    if any(k in cat for k in ("hotel", "lodging", "inn", "resort")):
        return "bed"
    if any(k in cat for k in ("gym", "fitness", "yoga", "pilates")):
        return "dumbbell"
    if place.kind == "provider":
        return "stethoscope"
    if place.kind == "facility":
        return "hospital"
    return "building-2"


def monogram_initials(name: str) -> str:
    """Extract up to 2 uppercase initials from a place name."""
    words = [w for w in name.replace("-", " ").split() if w and w[0].isalnum()]
    if not words:
        return "PL"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()
