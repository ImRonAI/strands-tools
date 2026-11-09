# pyright: strict
"""Tests for the curated Prefab UI & Custom HTML Map MCP App components (`ui_components`)."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import TypeGuard, cast

REPO_ROOT = Path(__file__).resolve().parents[3]
for pkg_src in (
    REPO_ROOT / "packages" / "server" / "src",
    REPO_ROOT / "packages" / "client" / "src",
):
    if str(pkg_src) not in sys.path:
        sys.path.insert(0, str(pkg_src))

import httpx2
import pytest
from fastmcp import Client, FastMCP
from fastmcp.client.transports import ClientTransport
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.utilities.tests import asgi_client
from fastmcp_tasks import TasksExtension

from strands_server import build_server
from strands_server.ui_components import (
    HOUSE_CSS,
    MAP_URI,
    ComparisonCell,
    ComparisonField,
    ComparisonProfile,
    Place,
    ProfileSection,
    Source,
    SuggestedField,
)
from strands_server.ui_components.photos import fetch_data_uri, inline_photos
from strands_server.ui_components.weather import render_weather_bundle


def _is_str_mapping(val: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(val, Mapping)


@pytest.fixture(scope="module")
def server_instance() -> FastMCP:
    return build_server(
        auth=StaticTokenVerifier(
            tokens={"test-token": {"client_id": "pytest", "scopes": []}}
        ),
        tasks=TasksExtension(url="memory://"),
    )


@pytest.fixture
async def mcp_client(server_instance: FastMCP) -> AsyncIterator[Client[ClientTransport]]:
    ctx_mgr = cast(
        object,
        asgi_client(server_instance, auth="test-token"),
    )
    aenter = getattr(ctx_mgr, "__aenter__")
    aexit = getattr(ctx_mgr, "__aexit__")
    client = cast(Client[ClientTransport], await aenter())
    try:
        yield client
    finally:
        await aexit(None, None, None)


def _sample_places() -> list[dict[str, object]]:
    return [
        Place(
            id="austin-heart",
            name="Austin Heart & Vascular Clinic",
            kind="facility",
            category="Cardiology",
            latitude=30.3072,
            longitude=-97.7559,
            address="3801 N Lamar Blvd, Austin, TX 78756",
            phone="(512) 555-0140",
            website="https://austinheart.example.com",
            rating=4.9,
            review_count=318,
            price_level="In-network",
            open_now=True,
            hours=["Mon–Fri: 7:30 AM – 5:30 PM"],
            distance="1.4 mi",
            highlights=["Accepting new patients", "Same-week consults", "On-site echo"],
            summary="Full-service preventive and interventional cardiology facility.",
            source="NPPES Registry",
            source_url="https://npiregistry.cms.hhs.gov",
        ).model_dump(),
        Place(
            id="dr-patel",
            name="Dr. Maya Patel, DDS",
            kind="provider",
            category="Dentist",
            latitude=30.2515,
            longitude=-97.7688,
            address="2110 S Lamar Blvd, Austin, TX 78704",
            phone="(512) 555-0192",
            website="https://pateldds.example.com",
            rating=4.8,
            review_count=194,
            price_level="$$",
            open_now=False,
            hours=["Mon–Thu: 8:00 AM – 5:00 PM", "Fri: 8:00 AM – 1:00 PM"],
            distance="2.1 mi",
            highlights=["Accepting new patients", "Evening slots"],
            summary="Restorative and cosmetic dentistry with digital imaging.",
            source="Web",
        ).model_dump(),
        Place(
            id="no-coords-clinic",
            name="South Congress Urgent Care",
            kind="facility",
            category="Urgent Care",
            latitude=None,
            longitude=None,
            address="1600 S Congress Ave, Austin, TX 78704",
            phone="(512) 555-0111",
            rating=4.6,
            review_count=89,
            open_now=True,
            distance="0.9 mi",
            summary="Walk-in urgent care clinic.",
        ).model_dump(),
    ]


async def test_curated_ui_tools_and_map_resource_registered_at_root(
    mcp_client: Client[ClientTransport],
) -> None:
    tools = await mcp_client.list_tools()
    by_name = {t.name: t for t in tools}

    for expected in (
        "show_places",
        "show_places_map",
        "show_weather",
        "show_comparison",
        "show_comparison_profiles",
    ):
        assert expected in by_name, f"Missing root UI tool: {expected}"

    for prefab_tool_name in (
        "show_places",
        "show_weather",
        "show_comparison",
        "show_comparison_profiles",
    ):
        t_meta = by_name[prefab_tool_name].meta or {}
        ui_meta = t_meta.get("ui")
        assert _is_str_mapping(ui_meta)
        res_uri = str(ui_meta.get("resourceUri", ""))
        assert res_uri.startswith("ui://prefab/tool/") and res_uri.endswith("/renderer.html")

    map_meta = by_name["show_places_map"].meta or {}
    map_ui = map_meta.get("ui")
    assert _is_str_mapping(map_ui)
    assert map_ui.get("resourceUri") == MAP_URI
    assert map_ui.get("visibility") == ["model"]

    # Verify custom HTML map resource content & metadata
    resources = await mcp_client.list_resources()
    res_by_uri = {str(r.uri): r for r in resources}
    assert MAP_URI in res_by_uri
    map_res_entry = res_by_uri[MAP_URI]
    assert getattr(map_res_entry, "mime_type", None) == "text/html;profile=mcp-app"
    res_meta = map_res_entry.meta or {}
    res_ui = res_meta.get("ui")
    assert _is_str_mapping(res_ui)
    csp_meta = res_ui.get("csp")
    assert _is_str_mapping(csp_meta)
    assert "https://unpkg.com" in str(csp_meta.get("resourceDomains"))
    assert "https://tiles.openfreemap.org" in str(csp_meta.get("connectDomains"))
    perms_meta = res_ui.get("permissions")
    assert _is_str_mapping(perms_meta)
    assert "clipboardWrite" in perms_meta

    read_contents = await mcp_client.read_resource(MAP_URI)
    assert len(read_contents) == 1
    html_text = getattr(read_contents[0], "text", "")
    assert "maplibre-gl@5.24.0" in html_text
    assert "@modelcontextprotocol/ext-apps@2.0.4/app-with-deps" in html_text
    assert "tiles.openfreemap.org/styles/positron" in html_text
    assert "tiles.openfreemap.org/styles/dark" in html_text
    assert "--color-background-primary" in html_text


async def test_show_places_renders_styled_cards_actions_and_shortlist_tray(
    mcp_client: Client[ClientTransport],
) -> None:
    places_arg = _sample_places()
    res = await mcp_client.call_tool(
        "show_places",
        {
            "places": places_arg,
            "title": "Austin Care Options",
            "subtitle": "Top providers and clinics near 78704",
        },
    )
    assert not res.is_error
    assert "Austin Heart & Vascular Clinic" in str(res.content)

    sc = res.structured_content or {}
    prefab_meta = sc.get("$prefab")
    assert _is_str_mapping(prefab_meta)
    assert prefab_meta.get("version") == "0.3"

    serialized = json.dumps(sc)
    assert "--color-background-primary" in serialized
    assert "sx-card" in serialized
    assert "sx-tray" in serialized
    assert '"action": "openLink"' in serialized
    assert '"action": "sendMessage"' in serialized
    assert '"action": "toggleState"' in serialized
    assert "https://www.google.com/maps/dir/?api=1&destination=30.3072,-97.7559" in serialized
    assert "tel:+5125550140" in serialized or "tel:(512)555-0140" in serialized or "tel:5125550140" in serialized
    assert "Compare (" in serialized


async def test_show_places_map_assigns_pins_and_handles_missing_coordinates(
    mcp_client: Client[ClientTransport],
) -> None:
    res = await mcp_client.call_tool(
        "show_places_map",
        {
            "places": _sample_places(),
            "title": "Austin Map",
        },
    )
    assert not res.is_error
    summary_text = str(res.content)
    assert "Showing 2 pinned location(s)" in summary_text
    assert "South Congress Urgent Care" in summary_text

    sc = res.structured_content or {}
    assert sc.get("pinned_count") == 2
    places_raw = sc.get("places")
    assert isinstance(places_raw, list)
    places_list = cast(list[object], places_raw)
    assert len(places_list) == 3

    p0 = cast(Mapping[str, object], places_list[0])
    p1 = cast(Mapping[str, object], places_list[1])
    p2 = cast(Mapping[str, object], places_list[2])
    assert p0.get("pin_number") == 1
    assert p1.get("pin_number") == 2
    assert p2.get("pin_number") is None
    assert p0.get("cta_label") == "Book"
    assert "https://www.google.com/maps/dir/" in str(p0.get("directions_url"))


async def test_photo_inlining_and_fallback() -> None:
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    def _mock_handler(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == "https://img.example.com/ok.png":
            return httpx2.Response(200, headers={"content-type": "image/png"}, content=png_1x1)
        if url == "https://img.example.com/not-image.txt":
            return httpx2.Response(200, headers={"content-type": "text/plain"}, content=b"hello")
        if url == "https://img.example.com/huge.png":
            return httpx2.Response(
                200,
                headers={"content-type": "image/png"},
                content=b"x" * (500 * 1024),
            )
        return httpx2.Response(404)

    transport = httpx2.MockTransport(_mock_handler)
    async with httpx2.AsyncClient(transport=transport) as client:
        ok_uri = await fetch_data_uri("https://img.example.com/ok.png", client)
        assert ok_uri is not None and ok_uri.startswith("data:image/png;base64,")

        http_uri = await fetch_data_uri("http://img.example.com/ok.png", client)
        assert http_uri is None

        txt_uri = await fetch_data_uri("https://img.example.com/not-image.txt", client)
        assert txt_uri is None

        huge_uri = await fetch_data_uri("https://img.example.com/huge.png", client)
        assert huge_uri is None

    # Verify inline_photos gracefully skips unreachable URLs
    places = [
        Place(id="p1", name="One", photo_url="http://insecure.example.com/a.jpg"),
    ]
    res_map = await inline_photos(places)
    assert res_map == {}


async def test_three_level_comparison_flow_table_and_profiles(
    mcp_client: Client[ClientTransport],
) -> None:
    places_arg = _sample_places()[:2]
    fields_arg = [
        ComparisonField(
            key="wait_time",
            label="Next Available Appointment",
            group="Access & Availability",
            cells={
                "austin-heart": ComparisonCell(
                    value="2 business days",
                    note="Same-week consults",
                    source=1,
                ),
                "dr-patel": ComparisonCell(
                    value="5 business days",
                    note="Evening slots on Tue/Thu",
                    source=2,
                ),
            },
            best=["austin-heart"],
        ).model_dump(),
        ComparisonField(
            key="insurance",
            label="Insurance & Coverage",
            group="Cost & Coverage",
            cells={
                "austin-heart": ComparisonCell(value="In-network (BCBS, Aetna, Medicare)", source=1),
                "dr-patel": ComparisonCell(value="PPO plans accepted", source=2),
            },
            best=["austin-heart", "dr-patel"],
        ).model_dump(),
    ]
    sources_arg = [
        Source(title="Austin Heart Directory", url="https://austinheart.example.com/coverage").model_dump(),
        Source(title="Patel DDS FAQ", url="https://pateldds.example.com/faq").model_dump(),
    ]
    suggested_arg = [
        SuggestedField(
            key="parking",
            label="Parking & Transit Access",
            why="Compare garage fees and bus lines",
        ).model_dump(),
        SuggestedField(
            key="telehealth",
            label="Telehealth Follow-ups",
            why="Check virtual visit availability",
        ).model_dump(),
    ]

    # Level 1: show_comparison
    l1_res = await mcp_client.call_tool(
        "show_comparison",
        {
            "places": places_arg,
            "fields": fields_arg,
            "title": "Austin Provider Comparison",
            "sources": sources_arg,
            "user_priorities": ["Fast scheduling", "In-network coverage"],
            "suggested_fields": suggested_arg,
            "verdict": "Austin Heart leads on same-week availability; Dr. Patel offers evening hours.",
        },
    )
    assert not l1_res.is_error
    l1_json = json.dumps(l1_res.structured_content, ensure_ascii=False)
    assert "sx-best" in l1_json
    assert "Add & refresh" in l1_json
    assert "Go deeper → Comparison Profiles" in l1_json
    assert "suggest.parking" in l1_json

    # Level 2 & Level 3: show_comparison_profiles
    profiles_arg = [
        ComparisonProfile(
            place=Place.model_validate(places_arg[0]),
            fit_score=94,
            fit_rationale="Matches both fast scheduling and broad in-network coverage.",
            summary="Premier cardiology center with on-site diagnostics and 48-hour consult turnaround.",
            strengths=["Same-week consults", "On-site echocardiography", "Broad insurer network"],
            watch_outs=["Busy north-central parking lot during peak morning hours"],
            key_facts={"Wait Time": "2 days", "Parking": "Free surface lot", "Telehealth": "Yes"},
            sections=[
                ProfileSection(
                    key="clinical_depth",
                    title="Clinical Subspecialties & Diagnostics",
                    body="Covers preventive cardiology, electrophysiology, and vascular imaging under one roof.",
                    bullets=["Board-certified cardiologists", "Accredited vascular lab"],
                    sources=[1],
                )
            ],
        ).model_dump(),
        ComparisonProfile(
            place=Place.model_validate(places_arg[1]),
            fit_score=86,
            fit_rationale="Strong evening availability and transparent PPO billing.",
            summary="Highly rated South Lamar practice focused on patient comfort and modern imaging.",
            strengths=["Evening hours twice weekly", "Digital 3D imaging"],
            watch_outs=["Closed Fridays after 1:00 PM"],
            key_facts={"Wait Time": "5 days", "Evening Hours": "Tue & Thu until 7 PM"},
            sections=[
                ProfileSection(
                    key="patient_experience",
                    title="Patient Comfort & Technology",
                    body="Uses low-radiation cone-beam CT and offers sedation options.",
                    bullets=["Online intake forms", "Transparent treatment estimates"],
                    sources=[2],
                )
            ],
        ).model_dump(),
    ]

    l2_res = await mcp_client.call_tool(
        "show_comparison_profiles",
        {
            "profiles": profiles_arg,
            "title": "Deep Comparison Profiles",
            "sources": sources_arg,
            "user_priorities": ["Fast scheduling", "In-network coverage"],
        },
    )
    assert not l2_res.is_error
    l2_json = json.dumps(l2_res.structured_content)
    assert '"type": "Ring"' in l2_json
    assert "94%" in l2_json
    assert "Dig deeper: Clinical Subspecialties & Diagnostics" in l2_json
    assert "Dig deeper into Austin Heart & Vascular Clinic" in l2_json


def test_weather_bundle_rendering_imperial_and_metric() -> None:
    current_fixture: dict[str, object] = {
        "isDaytime": True,
        "temperature": {"unit": "FAHRENHEIT", "degrees": 74.6},
        "feelsLikeTemperature": {"unit": "FAHRENHEIT", "degrees": 76.1},
        "relativeHumidity": 58,
        "uvIndex": 6,
        "weatherCondition": {
            "iconBaseUri": "https://maps.gstatic.com/weather/v1/partly_cloudy",
            "description": {"text": "Partly cloudy"},
            "type": "PARTLY_CLOUDY",
        },
        "precipitation": {"probability": {"percent": 15, "type": "RAIN"}},
        "wind": {
            "direction": {"cardinal": "SOUTH_SOUTHEAST", "degrees": 160},
            "speed": {"unit": "MILES_PER_HOUR", "value": 9.4},
            "gust": {"unit": "MILES_PER_HOUR", "value": 16.2},
        },
        "currentConditionsHistory": {
            "maxTemperature": {"degrees": 79.0},
            "minTemperature": {"degrees": 61.0},
        },
    }
    hours_fixture: dict[str, object] = {
        "forecastHours": [
            {
                "displayDateTime": {"hours": 14, "minutes": 0},
                "temperature": {"degrees": 75.0},
                "precipitation": {"probability": {"percent": 15}},
            },
            {
                "displayDateTime": {"hours": 15, "minutes": 0},
                "temperature": {"degrees": 77.2},
                "precipitation": {"probability": {"percent": 20}},
            },
        ]
    }
    days_fixture: dict[str, object] = {
        "forecastDays": [
            {
                "displayDate": {"year": 2026, "month": 11, "day": 8},
                "maxTemperature": {"degrees": 79.0},
                "minTemperature": {"degrees": 61.0},
                "daytimeForecast": {
                    "weatherCondition": {
                        "iconBaseUri": "https://maps.gstatic.com/weather/v1/partly_cloudy",
                        "description": {"text": "Partly cloudy"},
                        "type": "PARTLY_CLOUDY",
                    },
                    "precipitation": {"probability": {"percent": 15}},
                },
            },
            {
                "displayDate": {"year": 2026, "month": 11, "day": 9},
                "maxTemperature": {"degrees": 81.0},
                "minTemperature": {"degrees": 63.0},
                "daytimeForecast": {
                    "weatherCondition": {
                        "iconBaseUri": "https://maps.gstatic.com/weather/v1/sunny",
                        "description": {"text": "Sunny"},
                        "type": "CLEAR",
                    },
                    "precipitation": {"probability": {"percent": 5}},
                },
            },
        ]
    }

    res_imp = render_weather_bundle(
        resolved_label="Austin, TX, USA",
        units="imperial",
        current_data=current_fixture,
        hours_data=hours_fixture,
        days_data=days_fixture,
    )
    assert "75°F" in str(res_imp.content)
    assert "9 mph" in str(res_imp.content)
    imp_json = json.dumps(res_imp.structured_content)
    assert '"type": "AreaChart"' in imp_json
    assert "7-Day Forecast" in imp_json
    assert "SSE" in imp_json


@pytest.mark.skipif(
    not os.environ.get("GOOGLE_MAPS_API_KEY"),
    reason="GOOGLE_MAPS_API_KEY not set in environment",
)
async def test_show_weather_live_google_weather_api(
    mcp_client: Client[ClientTransport],
) -> None:
    res = await mcp_client.call_tool(
        "show_weather",
        {"location": "Austin, TX"},
    )
    assert not res.is_error
    assert "°F" in str(res.content)
    sc = res.structured_content or {}
    prefab_meta = sc.get("$prefab")
    assert _is_str_mapping(prefab_meta)
    assert prefab_meta.get("version") == "0.3"


async def test_prefab_design_system_skill_resources_discoverable(
    mcp_client: Client[ClientTransport],
) -> None:
    exec_res = await mcp_client.call_tool(
        "execute",
        {
            "code": (
                "skill_md = await call_tool('read_resource', {'uri': 'skill://prefab-design-system/SKILL.md'})\n"
                "css = await call_tool('read_resource', {'uri': 'skill://prefab-design-system/assets/house.css'})\n"
                "recipes = await call_tool('read_resource', {'uri': 'skill://prefab-design-system/references/recipes.md'})\n"
                "return {'skill_md': skill_md, 'css': css, 'recipes': recipes}"
            )
        },
    )
    assert not exec_res.is_error
    payload_str = str(exec_res.structured_content)
    assert "show_places_map" in payload_str
    assert "--color-background-primary" in payload_str
    assert "sx-card" in payload_str
    assert len(HOUSE_CSS) > 1000
