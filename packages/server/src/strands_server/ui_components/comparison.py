# pyright: strict
"""Curated 3-level comparison Prefab UI components (`show_comparison` and `show_comparison_profiles`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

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
    CardHeader,
    CardTitle,
    Column,
    Div,
    Grid,
    Heading,
    Icon,
    Image,
    Link,
    Muted,
    Ring,
    Row,
    Tab,
    Table,
    TableBody,
    TableCell,
    TableHead,
    TableHeader,
    TableRow,
    Tabs,
    Text,
)
from prefab_ui.rx import Rx

from strands_server.ui_components.actions import (
    add_fields_message_rx,
    deeper_message,
    dig_message,
)
from strands_server.ui_components.models import (
    ComparisonField,
    ComparisonProfile,
    Place,
    Source,
    SuggestedField,
)
from strands_server.ui_components.photos import inline_photos
from strands_server.ui_components.places import render_place_action_footer
from strands_server.ui_components.styles import HOUSE_CSS, category_icon


def _render_sources_footer(sources: Sequence[Source]) -> None:
    if not sources:
        return
    with Card(css_class="sx-card"):
        with CardHeader():
            CardTitle("Sources & Citations")
        with CardContent():
            with Row(gap=2, css_class="sx-highlights"):
                for idx, src in enumerate(sources, start=1):
                    Link(
                        f"[{idx}] {src.title} ↗",
                        href=src.url,
                        target="_blank",
                    )


def _source_url_for(index_1_based: int | None, sources: Sequence[Source]) -> str | None:
    if index_1_based is None or index_1_based < 1 or index_1_based > len(sources):
        return None
    return sources[index_1_based - 1].url


async def show_comparison(
    places: list[Place],
    fields: list[ComparisonField],
    title: str = "Side-by-Side Comparison",
    sources: list[Source] | None = None,
    user_priorities: list[str] | None = None,
    suggested_fields: list[SuggestedField] | None = None,
    verdict: str | None = None,
) -> ToolResult:
    """Render Level 1 of the interactive comparison flow: a side-by-side table across any shortlisted
    options (e.g., products, contacts, vendors, software plans, businesses, providers, or facilities).

    Highlights the best option(s) per row (`.sx-best`), links `[n]` source citations,
    presents selectable `suggested_fields` chips with an 'Add & refresh' button,
    and provides a 'Go deeper → Comparison Profiles' button to escalate to Level 2.
    """
    resolved_sources: Sequence[Source] = sources or ()
    resolved_priorities: Sequence[str] = user_priorities or ()
    resolved_suggested: Sequence[SuggestedField] = suggested_fields or ()
    photos = await inline_photos(places)
    suggest_state: dict[str, bool] = {sf.key: False for sf in resolved_suggested}

    with Column(gap=4, css_class="sx-shell") as view:
        with Column(gap=1, css_class="sx-header"):
            Text("LEVEL 1 · SIDE-BY-SIDE COMPARISON", css_class="sx-eyebrow")
            Heading(title, level=2, css_class="sx-title")
            if resolved_priorities:
                with Row(gap=1, align="center"):
                    Muted("Priorities:")
                    for prio in resolved_priorities:
                        Badge(prio, variant="secondary")

        if verdict:
            with Div(css_class="sx-verdict"):
                with Column(gap=1):
                    with Row(gap=1, align="center"):
                        Icon("award", size="sm")
                        Text("BOTTOM LINE", css_class="sx-eyebrow")
                    Text(verdict)

        if not places:
            with Div(css_class="sx-empty"):
                with Column(gap=2, align="center"):
                    Icon("git-compare", size="lg")
                    Heading("No places supplied for comparison", level=3)
        else:
            with Table():
                with TableHeader():
                    with TableRow():
                        TableHead("Criterion", css_class="sx-sticky-col")
                        for p in places:
                            with TableHead():
                                with Column(gap=1):
                                    with Row(gap=2, align="center"):
                                        Icon(category_icon(p), size="sm")
                                        Text(p.name, bold=True)
                                    meta_bits: list[str] = []
                                    if p.rating is not None:
                                        meta_bits.append(f"{p.rating:.1f}★")
                                    if p.category:
                                        meta_bits.append(p.category)
                                    if p.distance:
                                        meta_bits.append(p.distance)
                                    if meta_bits:
                                        Muted(" · ".join(meta_bits), css_class="sx-meta")

                with TableBody():
                    for field in fields:
                        with TableRow():
                            with TableCell(css_class="sx-sticky-col"):
                                with Column(gap=0):
                                    if field.group:
                                        Text(field.group, css_class="sx-eyebrow")
                                    Text(field.label, bold=True)

                            for p in places:
                                cell = field.cells.get(p.id)
                                is_best = p.id in field.best
                                cell_cls = "sx-best" if is_best else None
                                with TableCell(css_class=cell_cls):
                                    if cell is None:
                                        Muted("—")
                                    else:
                                        with Column(gap=1):
                                            with Row(gap=2, align="center"):
                                                Text(cell.value, bold=is_best)
                                                if is_best:
                                                    Badge("Best", variant="success")
                                                src_url = _source_url_for(cell.source, resolved_sources)
                                                if src_url and cell.source is not None:
                                                    Button(
                                                        f"[{cell.source}]",
                                                        variant="ghost",
                                                        size="xs",
                                                        on_click=OpenLink(src_url),
                                                    )
                                            if cell.note:
                                                Muted(cell.note, css_class="sx-meta")

                    with TableRow():
                        with TableCell(css_class="sx-sticky-col"):
                            Text("Actions", bold=True)
                        for p in places:
                            with TableCell():
                                render_place_action_footer(p)

        if resolved_suggested:
            with Card(css_class="sx-card"):
                with CardHeader():
                    CardTitle("Add More Comparison Fields")
                with CardContent():
                    with Column(gap=3):
                        Muted(
                            "Select any additional criteria below and click 'Add & refresh' so the agent researches and adds them to this table."
                        )
                        with Row(gap=2, css_class="sx-highlights"):
                            for sf in resolved_suggested:
                                chip_rx = Rx(f"suggest.{sf.key}")
                                Button(
                                    str(chip_rx.then(f"✓ {sf.label}", f"+ {sf.label}")),
                                    variant="outline",
                                    size="xs",
                                    on_click=ToggleState(f"suggest.{sf.key}"),
                                )
                        with Row(justify="end"):
                            Button(
                                "Add & refresh",
                                icon="refresh-cw",
                                variant="secondary",
                                size="sm",
                                on_click=SendMessage(
                                    add_fields_message_rx(places, resolved_suggested)
                                ),
                            )

        if places:
            with Div(css_class="sx-tray"):
                with Row(justify="between", align="center", gap=3):
                    with Column(gap=0):
                        Text("Want a full breakdown of each option?", bold=True)
                        Muted(
                            "Level 2 builds side-by-side Comparison Profiles with fit scores, strengths, watch-outs, and deep-dive sections."
                        )
                    Button(
                        "Go deeper → Comparison Profiles",
                        icon="layers",
                        variant="default",
                        size="sm",
                        css_class="sx-cta",
                        on_click=SendMessage(deeper_message(places, resolved_priorities)),
                    )

        _render_sources_footer(resolved_sources)

    place_names = ", ".join(p.name for p in places)
    summary = (
        f"Side-by-side comparison '{title}' across {len(places)} place(s) ({place_names}) "
        f"and {len(fields)} field(s)."
        + (f" Verdict: {verdict}" if verdict else "")
    )
    app = PrefabApp(
        title=title,
        view=view,
        css=[HOUSE_CSS],
        state={"suggest": suggest_state, "photos_loaded": len(photos)},
    )
    return ToolResult(content=summary, structured_content=app)


def _render_single_profile_card(
    profile: ComparisonProfile,
    photo_uri: str | None,
    sources: Sequence[Source],
) -> None:
    place = profile.place
    with Card(css_class="sx-profile-card"):
        with Div(css_class="sx-media"):
            if photo_uri:
                Image(src=photo_uri, alt=place.name, css_class="sx-media-img")
            else:
                with Div(css_class="sx-monogram"):
                    Icon(category_icon(place), size="lg")
                    Text(place.category or place.kind.title(), css_class="sx-eyebrow")

            with Div(css_class="sx-media-top"):
                Badge(
                    place.category or place.kind.title(),
                    variant="secondary",
                    css_class="sx-glass-pill",
                )
                if place.open_now is True:
                    Badge("Open now", variant="success", css_class="sx-glass-pill")

        with CardContent():
            with Column(gap=3):
                with Row(justify="between", align="center", gap=3):
                    with Column(gap=1):
                        Heading(place.name, level=3)
                        meta_parts: list[str] = []
                        if place.rating is not None:
                            meta_parts.append(f"{place.rating:.1f}★")
                        if place.review_count is not None:
                            meta_parts.append(f"({place.review_count:,})")
                        if place.price_level:
                            meta_parts.append(place.price_level)
                        if place.distance:
                            meta_parts.append(place.distance)
                        if meta_parts:
                            Muted(" · ".join(meta_parts), css_class="sx-meta")

                    if profile.fit_score is not None:
                        Ring(
                            value=profile.fit_score,
                            min=0,
                            max=100,
                            label=f"{profile.fit_score}%",
                            size="default",
                            variant="success" if profile.fit_score >= 80 else "info",
                        )

                if profile.fit_rationale:
                    Muted(f"Fit rationale: {profile.fit_rationale}", css_class="sx-meta")

                Text(profile.summary)

                if profile.strengths:
                    with Column(gap=1):
                        Text("STRENGTHS", css_class="sx-eyebrow")
                        for item in profile.strengths:
                            with Row(gap=2, align="center"):
                                Icon("check", size="sm")
                                Text(item, css_class="sx-sub")

                if profile.watch_outs:
                    with Column(gap=1):
                        Text("WATCH-OUTS", css_class="sx-eyebrow")
                        for item in profile.watch_outs:
                            with Row(gap=2, align="center"):
                                Icon("alert-triangle", size="sm")
                                Text(item, css_class="sx-sub")

                if profile.key_facts:
                    with Column(gap=0):
                        Text("KEY FACTS", css_class="sx-eyebrow")
                        for k, v in profile.key_facts.items():
                            with Row(
                                justify="between",
                                align="center",
                                gap=2,
                                css_class="sx-fact-row",
                            ):
                                Muted(k, css_class="sx-meta")
                                Text(v, bold=True, css_class="sx-meta")

                if profile.sections:
                    with Accordion(multiple=True, collapsible=True):
                        for sec in profile.sections:
                            with AccordionItem(sec.title):
                                with Column(gap=2):
                                    Text(sec.body, css_class="sx-sub")
                                    for b in sec.bullets:
                                        with Row(gap=2, align="center"):
                                            Icon("chevron-right", size="sm")
                                            Text(b, css_class="sx-meta")
                                    if sec.sources:
                                        with Row(gap=1, align="center"):
                                            for s_idx in sec.sources:
                                                s_url = _source_url_for(s_idx, sources)
                                                if s_url:
                                                    Button(
                                                        f"Source [{s_idx}]",
                                                        variant="ghost",
                                                        size="xs",
                                                        on_click=OpenLink(s_url),
                                                    )
                                    with Row(justify="end"):
                                        Button(
                                            f"Dig deeper: {sec.title}",
                                            icon="search",
                                            variant="outline",
                                            size="xs",
                                            on_click=SendMessage(
                                                dig_message(place, sec.title)
                                            ),
                                        )

                with Row(justify="end"):
                    Button(
                        f"Dig deeper into {place.name}",
                        icon="sparkles",
                        variant="secondary",
                        size="sm",
                        on_click=SendMessage(dig_message(place)),
                    )

        with CardFooter():
            render_place_action_footer(place)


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
    resolved_sources: Sequence[Source] = sources or ()
    resolved_priorities: Sequence[str] = user_priorities or ()
    places = [prof.place for prof in profiles]
    photos: Mapping[str, str] = await inline_photos(places)

    with Column(gap=4, css_class="sx-shell") as view:
        with Column(gap=1, css_class="sx-header"):
            Text("LEVEL 2 / 3 · DEEP COMPARISON PROFILES", css_class="sx-eyebrow")
            Heading(title, level=2, css_class="sx-title")
            if resolved_priorities:
                with Row(gap=1, align="center"):
                    Muted("Priorities:")
                    for prio in resolved_priorities:
                        Badge(prio, variant="secondary")

        if not profiles:
            with Div(css_class="sx-empty"):
                with Column(gap=2, align="center"):
                    Icon("layers", size="lg")
                    Heading("No comparison profiles supplied", level=3)
        elif len(profiles) <= 3:
            with Grid(
                columns={"default": 1, "md": max(1, len(profiles))},
                gap=4,
            ):
                for prof in profiles:
                    _render_single_profile_card(
                        prof,
                        photos.get(prof.place.id),
                        resolved_sources,
                    )
        else:
            with Tabs():
                for prof in profiles:
                    with Tab(prof.place.name):
                        _render_single_profile_card(
                            prof,
                            photos.get(prof.place.id),
                            resolved_sources,
                        )

        _render_sources_footer(resolved_sources)

    summary_parts = [
        f"{prof.place.name}"
        + (f" (fit {prof.fit_score}%)" if prof.fit_score is not None else "")
        for prof in profiles
    ]
    summary = (
        f"Showing {len(profiles)} comparison profile(s) in '{title}': "
        + "; ".join(summary_parts)
    )
    app = PrefabApp(
        title=title,
        view=view,
        css=[HOUSE_CSS],
        state={"profile_count": len(profiles)},
    )
    return ToolResult(content=summary, structured_content=app)
