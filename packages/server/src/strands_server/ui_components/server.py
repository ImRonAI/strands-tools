# pyright: strict
"""FastMCP sub-server registering the 5 curated UI tools and the custom HTML map resource."""

from __future__ import annotations

from typing import Literal

from fastmcp import FastMCP
from fastmcp.apps.config import AppConfig
from fastmcp.tools.base import ToolResult

from strands_server.ui_components.actions import READ_ONLY
from strands_server.ui_components.comparison import (
    build_comparison_profiles_result,
    build_comparison_result,
)
from strands_server.ui_components.models import (
    ComparisonField,
    ComparisonProfile,
    Place,
    Source,
    SuggestedField,
)
from strands_server.ui_components.place_map import (
    MAP_HTML,
    MAP_RESOURCE_APP_CONFIG,
    MAP_URI,
    build_places_map_result,
)
from strands_server.ui_components.places import build_places_result
from strands_server.ui_components.weather import build_weather_result


def build_ui_server() -> FastMCP:
    """Create the FastMCP sub-server exposing the 5 curated UI tools and map resource."""
    ui = FastMCP("Strands Curated UI")

    @ui.tool(
        name="show_places",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "places", "cards", "providers", "facilities"},
    )
    async def show_places(
        places: list[Place],
        title: str = "Results",
        subtitle: str | None = None,
    ) -> ToolResult:
        """Render businesses, healthcare providers, or facilities as host-adaptive Prefab UI cards.

        Includes a photo or monogram media tile, open/closed badge, rating, highlights,
        action buttons (Directions, Call, Website, and primary Book / Ask agent CTA),
        an expandable Details panel, and a Shortlist bookmark toggle with a sticky
        'Compare (n)' tray that launches the 3-level comparison flow.
        """
        return await build_places_result(places=places, title=title, subtitle=subtitle)

    @ui.tool(
        name="show_places_map",
        app=AppConfig(resource_uri=MAP_URI, visibility=["model"]),
        annotations=READ_ONLY,
        tags={"ui", "places", "map", "providers", "facilities"},
    )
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
        return await build_places_map_result(
            places=places, title=title, subtitle=subtitle
        )

    @ui.resource(
        MAP_URI,
        name="Strands Places Map",
        description="Interactive MapLibre GL + OpenFreeMap vector map with action hover cards.",
        app=MAP_RESOURCE_APP_CONFIG,
    )
    def places_map_view() -> str:
        return MAP_HTML

    @ui.tool(
        name="show_weather",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "weather", "forecast"},
    )
    async def show_weather(
        location: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
        units: Literal["imperial", "metric"] = "imperial",
    ) -> ToolResult:
        """Render current weather conditions, key metrics, a 24-hour temperature/precipitation chart, and a 7-day forecast.

        Powered server-side by the Google Weather API and Google Geocoding API.
        Pass either `location` (city, address, or ZIP code) OR `latitude` and `longitude`.
        Defaults to `units="imperial"` (°F and mph).
        """
        return await build_weather_result(
            location=location,
            latitude=latitude,
            longitude=longitude,
            units=units,
        )

    @ui.tool(
        name="show_comparison",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "comparison", "places"},
    )
    async def show_comparison(
        places: list[Place],
        fields: list[ComparisonField],
        title: str = "Side-by-Side Comparison",
        sources: list[Source] | None = None,
        user_priorities: list[str] | None = None,
        suggested_fields: list[SuggestedField] | None = None,
        verdict: str | None = None,
    ) -> ToolResult:
        """Render Level 1 of the comparison flow: a side-by-side comparison table across shortlisted places.

        Highlights the best option(s) per row (`.sx-best`), links `[n]` source citations,
        presents selectable `suggested_fields` chips with an 'Add & refresh' button,
        and provides a 'Go deeper → Comparison Profiles' button to escalate to Level 2.
        """
        return await build_comparison_result(
            places=places,
            fields=fields,
            title=title,
            sources=sources or (),
            user_priorities=user_priorities or (),
            suggested_fields=suggested_fields or (),
            verdict=verdict,
        )

    @ui.tool(
        name="show_comparison_profiles",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "comparison", "profiles", "places"},
    )
    async def show_comparison_profiles(
        profiles: list[ComparisonProfile],
        title: str = "Comparison Profiles",
        sources: list[Source] | None = None,
        user_priorities: list[str] | None = None,
    ) -> ToolResult:
        """Render Level 2 and Level 3 of the comparison flow: rich side-by-side Comparison Profiles.

        Each profile displays a 0–100 fit-score Ring and rationale, executive summary,
        strengths, watch-outs, key facts, expandable deep-dive topic sections, and
        Level-3 'Dig deeper' buttons on every section and profile so the user can
        request targeted follow-up research that re-renders this component with new sections.
        """
        return await build_comparison_profiles_result(
            profiles=profiles,
            title=title,
            sources=sources or (),
            user_priorities=user_priorities or (),
        )

    return ui
