# pyright: strict
"""Custom HTML MCP App for pinned places on a MapLibre GL + OpenFreeMap vector map (`show_places_map`)."""

from __future__ import annotations

from pathlib import Path

from fastmcp.apps.config import AppConfig, ResourceCSP, ResourcePermissions
from fastmcp.tools.base import ToolResult

from strands_server.ui_components.actions import (
    ask_message,
    cta_label,
    directions_url,
    tel_url,
)
from strands_server.ui_components.models import Place
from strands_server.ui_components.photos import inline_photos
from strands_server.ui_components.styles import HOUSE_CSS, monogram_initials

MAP_URI = "ui://strands-ui/places-map.html"

_HTML_TEMPLATE = (Path(__file__).parent / "place_map.html").read_text(encoding="utf-8")
MAP_HTML: str = _HTML_TEMPLATE.replace("/* __HOUSE_CSS__ */", HOUSE_CSS)

MAP_RESOURCE_APP_CONFIG = AppConfig(
    csp=ResourceCSP(
        resource_domains=["https://unpkg.com", "https://tiles.openfreemap.org"],
        connect_domains=["https://tiles.openfreemap.org"],
    ),
    permissions=ResourcePermissions(clipboard_write={}),
)


def serialize_place_for_map(
    place: Place,
    photo_data_uri: str | None,
    pin_number: int | None,
) -> dict[str, object]:
    """Serialize a `Place` into the structured dictionary consumed by `place_map.html`."""
    payload = place.model_dump()
    payload["photo_data_uri"] = photo_data_uri
    payload["pin_number"] = pin_number
    payload["monogram"] = monogram_initials(place.name)
    payload["directions_url"] = directions_url(place)
    payload["tel_url"] = tel_url(place.phone)
    payload["cta_label"] = cta_label(place)
    payload["ask_message"] = ask_message(place)
    return payload


def places_map_view() -> str:
    """Return the custom HTML map view with `HOUSE_CSS` injected."""
    return MAP_HTML


async def show_places_map(
    places: list[Place],
    title: str = "Map",
    subtitle: str | None = None,
) -> ToolResult:
    """Render businesses, healthcare providers, or facilities on an interactive MapLibre + OpenFreeMap vector map.

    Features numbered pins, rich hover/tap popup cards with working host actions
    (Directions, Call, Website, Copy address, Shortlist toggle, and Book / Ask agent),
    a synchronized side list, and a sticky 'Compare (n)' shortlist tray.

    IMPORTANT:
    - Each place requires `latitude` and `longitude` to appear as a pin on the map.
      If you only have a ZIP code or street address, web-search the ZIP code or address
      for coordinates before calling this tool. Places without coordinates are still
      shown in the side list with a 'No pin' indicator.
    - Do NOT pass Google Places API results to this tool (Google Maps Platform terms
      prohibit displaying Google Places content on non-Google maps).
    """
    photos = await inline_photos(places)
    serialized: list[dict[str, object]] = []
    pin_counter = 0
    pinned_names: list[str] = []
    unpinned_names: list[str] = []

    for p in places:
        has_coords = p.latitude is not None and p.longitude is not None
        if has_coords:
            pin_counter += 1
            pin_no: int | None = pin_counter
            pinned_names.append(f"{pin_counter}. {p.name}")
        else:
            pin_no = None
            unpinned_names.append(p.name)
        serialized.append(serialize_place_for_map(p, photos.get(p.id), pin_no))

    summary_parts = [
        f"Showing {pin_counter} pinned location(s) on map '{title}'"
        + (f": {', '.join(pinned_names)}" if pinned_names else ".")
    ]
    if unpinned_names:
        summary_parts.append(
            f"Listed without map pin (missing coordinates): {', '.join(unpinned_names)}."
        )

    return ToolResult(
        content=" ".join(summary_parts),
        structured_content={
            "title": title,
            "subtitle": subtitle,
            "pinned_count": pin_counter,
            "places": serialized,
        },
    )
