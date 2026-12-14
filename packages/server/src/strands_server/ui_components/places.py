# pyright: strict
"""Curated Prefab UI component for businesses, healthcare providers, and facilities (`show_places`)."""

from __future__ import annotations

from collections.abc import Sequence

from fastmcp.tools.base import ToolResult
from prefab_ui.actions.mcp import SendMessage
from prefab_ui.actions.navigation import OpenLink
from prefab_ui.actions.state import ToggleState
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    Accordion,
    AccordionItem,
    Badge,
    Button,
    Card,
    CardContent,
    CardFooter,
    Column,
    Div,
    Grid,
    Heading,
    Icon,
    Image,
    Link,
    Muted,
    Row,
    Text,
)
from prefab_ui.components.control_flow import If
from prefab_ui.rx import STATE, Rx

from strands_server.ui_components.actions import (
     ask_message,
    compare_message_rx,
    cta_icon,
    cta_label,
    directions_url,
    tel_url,
)
from strands_server.ui_components.models import Place
from strands_server.ui_components.photos import inline_photos
from strands_server.ui_components.styles import HOUSE_CSS, category_icon


def render_place_action_footer(place: Place) -> None:
    """Render the condensed action bar (Directions / Call / Website icons + primary Book/Ask CTA)."""
    dir_link = directions_url(place)
    phone_link = tel_url(place.phone)

    with Row(justify="between", align="center", gap=2, css_class="sx-actions"):
        with Row(gap=1, align="center"):
            if dir_link:
                Button(
                    "",
                    icon="navigation",
                    variant="outline",
                    size="icon-sm",
                    on_click=OpenLink(dir_link),
                )
            if phone_link:
                Button(
                    "",
                    icon="phone",
                    variant="outline",
                    size="icon-sm",
                    on_click=OpenLink(phone_link),
                )
            if place.website:
                Button(
                    "",
                    icon="globe",
                    variant="outline",
                    size="icon-sm",
                    on_click=OpenLink(place.website),
                )
        Button(
            cta_label(place),
            icon=cta_icon(place),
            variant="default",
            size="sm",
            css_class="sx-cta",
            on_click=SendMessage(ask_message(place)),
        )


def _render_place_card(place: Place, index: int, photo_uri: str | None) -> None:
    meta_parts: list[str] = []
    if place.category:
        meta_parts.append(place.category)
    else:
        meta_parts.append(place.kind.title())
    if place.price_level:
        meta_parts.append(place.price_level)
    if place.distance:
        meta_parts.append(place.distance)
    meta_line = " · ".join(meta_parts)

    shortlist_rx = Rx(f"places.{index}.shortlisted")

    with Card(css_class="sx-card"):
        with Div(css_class="sx-media"):
            if photo_uri:
                Image(src=photo_uri, alt=place.name, css_class="sx-media-img")
            else:
                with Div(css_class="sx-monogram"):
                    Icon(category_icon(place), size="lg")
                    Text(place.category or place.kind.title(), css_class="sx-eyebrow")

            with Div(css_class="sx-media-top"):
                if place.open_now is True:
                    Badge("Open now", variant="success", css_class="sx-glass-pill")
                elif place.open_now is False:
                    Badge("Closed", variant="secondary", css_class="sx-glass-pill")
                else:
                    Badge(
                        place.category or place.kind.title(),
                        variant="secondary",
                        css_class="sx-glass-pill",
                    )

                Button(
                    str(shortlist_rx.then("Shortlisted", "Shortlist")),
                    icon="bookmark",
                    variant="secondary",
                    size="xs",
                    css_class="sx-glass-pill",
                    on_click=ToggleState(f"places.{index}.shortlisted"),
                )

        with CardContent():
            with Column(gap=2):
                Heading(place.name, level=3)
                with Row(gap=2, align="center"):
                    if place.rating is not None:
                        with Row(gap=1, align="center", css_class="sx-rating"):
                            Icon("star", size="sm", css_class="sx-star")
                            Text(f"{place.rating:.1f}")
                        if place.review_count is not None:
                            Muted(f"({place.review_count:,})", css_class="sx-meta")
                    if meta_line:
                        Muted(meta_line, css_class="sx-meta")

                if place.highlights:
                    with Row(gap=1, css_class="sx-highlights"):
                        for tag in place.highlights[:3]:
                            Badge(tag, variant="secondary")

                if place.summary:
                    Text(place.summary, css_class="sx-summary")

                with Accordion(collapsible=True):
                    with AccordionItem("Details"):
                        with Column(gap=1):
                            if place.address:
                                with Row(gap=1, align="center"):
                                    Icon("map-pin", size="sm")
                                    Text(place.address, css_class="sx-meta")
                            if place.phone:
                                with Row(gap=1, align="center"):
                                    Icon("phone", size="sm")
                                    Text(place.phone, css_class="sx-meta")
                            if place.hours:
                                Muted("Hours:")
                                for h_line in place.hours:
                                    Text(h_line, css_class="sx-meta")
                            if place.summary:
                                Text(place.summary, css_class="sx-sub")
                            if place.latitude is None or place.longitude is None:
                                Muted("No map coordinates supplied for this location.")
                            if place.source:
                                if place.source_url:
                                    Link(
                                        f"Source: {place.source} ↗",
                                        href=place.source_url,
                                        target="_blank",
                                    )
                                else:
                                    Muted(f"Source: {place.source}")

        with CardFooter():
            render_place_action_footer(place)


def _format_places_summary(places: Sequence[Place], title: str) -> str:
    if not places:
        return f"{title}: 0 places."
    snippets: list[str] = []
    for p in places:
        bits = [p.name]
        if p.rating is not None:
            bits.append(f"{p.rating:.1f}★")
        if p.distance:
            bits.append(p.distance)
        snippets.append(" ".join(bits))
    return f"Showing {len(places)} place(s) in '{title}': " + "; ".join(snippets)


async def show_places(
    places: list[Place],
    title: str = "Results",
    subtitle: str | None = None,
) -> ToolResult:
    """Render any set of comparable options or directory items (e.g., products, contacts, vendors,
    software plans, businesses, healthcare providers, or facilities) as host-adaptive Prefab UI cards.

    Includes a photo or monogram media tile, status badge, rating/price metadata, highlights,
    action buttons (Website, Call, Directions, and primary Ask agent / Book CTA),
    an expandable Details panel, and a Shortlist bookmark toggle with a sticky
    'Compare (n)' tray that launches the interactive 3-level comparison flow.
    """
    photos = await inline_photos(places)
    shortlisted_count = STATE.places.selectattr("shortlisted").length()

    with Column(gap=4, css_class="sx-shell") as view:
        with Column(gap=1, css_class="sx-header"):
            Text(f"{len(places)} LOCATIONS", css_class="sx-eyebrow")
            Heading(title, level=2, css_class="sx-title")
            if subtitle:
                Muted(subtitle, css_class="sx-sub")

        if not places:
            with Div(css_class="sx-empty"):
                with Column(gap=2, align="center"):
                    Icon("search-x", size="lg")
                    Heading("No matching locations found", level=3)
                    Muted("Try broadening the search area or adjusting criteria.")
        else:
            with Grid(columns={"default": 1, "md": 2, "lg": 3}, gap=4):
                for i, place in enumerate(places):
                    _render_place_card(place, i, photos.get(place.id))

            with If(shortlisted_count > 0):
                with Div(css_class="sx-tray"):
                    with Row(justify="between", align="center", gap=3):
                        with Column(gap=0):
                            with Row(gap=2, align="center"):
                                Icon("bookmark", size="sm")
                                Text(
                                    f"{shortlisted_count} shortlisted for comparison",
                                    bold=True,
                                )
                            Muted(
                                "Click Compare so the agent researches additional criteria and builds a side-by-side table."
                            )
                        Button(
                            f"Compare ({shortlisted_count})",
                            icon="git-compare",
                            variant="default",
                            size="sm",
                            css_class="sx-cta",
                            on_click=SendMessage(compare_message_rx(places)),
                        )

    app = PrefabApp(
        title=title,
        view=view,
        css=[HOUSE_CSS],
        state={
            "places": [
                {"id": p.id, "name": p.name, "shortlisted": False}
                for p in places
            ],
        },
    )
    return ToolResult(
        content=_format_places_summary(places, title),
        structured_content=app,
    )
