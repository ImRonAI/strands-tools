# pyright: strict
"""FastMCP sub-server registering the 5 curated UI tools and the custom HTML map resource."""

from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.apps.config import AppConfig

from strands_server.ui_components.actions import READ_ONLY
from strands_server.ui_components.comparison import (
    show_comparison,
    show_comparison_profiles,
)
from strands_server.ui_components.place_map import (
    MAP_RESOURCE_APP_CONFIG,
    MAP_URI,
    places_map_view,
    show_places_map,
)
from strands_server.ui_components.places import show_places
from strands_server.ui_components.weather import show_weather


def build_ui_server() -> FastMCP:
    """Create the FastMCP sub-server exposing the 5 curated UI tools and map resource."""
    ui = FastMCP("Strands Curated UI")

    ui.tool(
        name="show_places",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "places", "cards", "providers", "facilities"},
    )(show_places)

    ui.tool(
        name="show_places_map",
        app=AppConfig(resource_uri=MAP_URI, visibility=["model"]),
        annotations=READ_ONLY,
        tags={"ui", "places", "map", "providers", "facilities"},
    )(show_places_map)

    ui.resource(
        MAP_URI,
        name="Strands Places Map",
        description="Interactive MapLibre GL + OpenFreeMap vector map with action hover cards.",
        app=MAP_RESOURCE_APP_CONFIG,
    )(places_map_view)

    ui.tool(
        name="show_weather",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "weather", "forecast"},
    )(show_weather)

    ui.tool(
        name="show_comparison",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "comparison", "places"},
    )(show_comparison)

    ui.tool(
        name="show_comparison_profiles",
        app=True,
        annotations=READ_ONLY,
        tags={"ui", "comparison", "profiles", "places"},
    )(show_comparison_profiles)

    return ui
