# pyright: strict
"""Curated Prefab UI component for Google Weather API + Geocoding (`show_weather`)."""

from __future__ import annotations

import asyncio
import datetime
import os
from collections.abc import Mapping, Sequence
from typing import Literal, TypeGuard

import httpx2
from fastmcp.tools.base import ToolResult
from prefab_ui.app import PrefabApp
from prefab_ui.components import (
    Alert,
    AlertDescription,
    AlertTitle,
    Badge,
    Card,
    CardContent,
    CardHeader,
    CardTitle,
    Column,
    Div,
    Grid,
    Heading,
    Icon,
    Image,
    Muted,
    Progress,
    Ring,
    Row,
    Text,
)
from prefab_ui.components.charts import AreaChart, ChartSeries

from strands_server.ui_components.photos import fetch_data_uri
from strands_server.ui_components.styles import HOUSE_CSS

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
WEATHER_CURRENT_URL = "https://weather.googleapis.com/v1/currentConditions:lookup"
WEATHER_HOURS_URL = "https://weather.googleapis.com/v1/forecast/hours:lookup"
WEATHER_DAYS_URL = "https://weather.googleapis.com/v1/forecast/days:lookup"

_CARDINAL_ABBR: dict[str, str] = {
    "NORTH": "N",
    "NORTH_NORTHEAST": "NNE",
    "NORTHEAST": "NE",
    "EAST_NORTHEAST": "ENE",
    "EAST": "E",
    "EAST_SOUTHEAST": "ESE",
    "SOUTHEAST": "SE",
    "SOUTH_SOUTHEAST": "SSE",
    "SOUTH": "S",
    "SOUTH_SOUTHWEST": "SSW",
    "SOUTHWEST": "SW",
    "WEST_SOUTHWEST": "WSW",
    "WEST": "W",
    "WEST_NORTHWEST": "WNW",
    "NORTHWEST": "NW",
    "NORTH_NORTHWEST": "NNW",
}


def _is_mapping(val: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(val, Mapping)


def _is_seq(val: object) -> TypeGuard[Sequence[object]]:
    return isinstance(val, Sequence) and not isinstance(val, (str, bytes))


def _as_float(val: object) -> float | None:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    return None


def _as_int(val: object) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    if isinstance(val, float):
        return int(round(val))
    return None


def _extract_degrees(obj: object) -> float | None:
    if _is_mapping(obj):
        return _as_float(obj.get("degrees"))
    return None


def _hero_variant_class(condition_type: str, is_daytime: bool) -> str:
    upper = condition_type.upper()
    if not is_daytime and ("CLEAR" in upper or "CLOUD" in upper):
        return "sx-wx-hero sx-wx-hero-night"
    if any(k in upper for k in ("THUNDER", "STORM", "TORNADO", "HURRICANE")):
        return "sx-wx-hero sx-wx-hero-storm"
    if any(k in upper for k in ("SNOW", "FLURR", "ICE", "SLEET", "BLIZZARD", "HAIL")):
        return "sx-wx-hero sx-wx-hero-snow"
    if any(k in upper for k in ("RAIN", "DRIZZLE", "SHOWER")):
        return "sx-wx-hero sx-wx-hero-rain"
    if any(k in upper for k in ("CLOUD", "OVERCAST", "FOG", "HAZE", "MIST")):
        return "sx-wx-hero sx-wx-hero-cloudy"
    return "sx-wx-hero sx-wx-hero-clear"


def _fallback_weather_icon(condition_type: str, is_daytime: bool = True) -> str:
    upper = condition_type.upper()
    if any(k in upper for k in ("THUNDER", "STORM")):
        return "cloud-lightning"
    if any(k in upper for k in ("SNOW", "FLURR", "ICE", "SLEET")):
        return "snowflake"
    if any(k in upper for k in ("RAIN", "DRIZZLE", "SHOWER")):
        return "cloud-rain"
    if any(k in upper for k in ("CLOUD", "OVERCAST", "FOG")):
        return "cloud"
    return "sun" if is_daytime else "moon"


def _format_hour_label(hour_24: int) -> str:
    if hour_24 == 0:
        return "12a"
    if hour_24 < 12:
        return f"{hour_24}a"
    if hour_24 == 12:
        return "12p"
    return f"{hour_24 - 12}p"


def _format_weekday(date_map: object, index: int) -> str:
    if index == 0:
        return "Today"
    if _is_mapping(date_map):
        y = _as_int(date_map.get("year"))
        m = _as_int(date_map.get("month"))
        d = _as_int(date_map.get("day"))
        if y and m and d:
            try:
                dt = datetime.date(y, m, d)
                return dt.strftime("%a %b %-d")
            except ValueError:
                pass
    return f"Day {index + 1}"


async def _inline_weather_icons(
    icon_bases: set[str],
    client: httpx2.AsyncClient,
) -> dict[str, tuple[str | None, str | None]]:
    """Fetch light (`.svg`) and dark (`_dark.svg`) Google Weather icons as `data:` URIs."""
    bases = sorted(b for b in icon_bases if b.startswith("https://"))
    if not bases:
        return {}

    light_tasks = [fetch_data_uri(f"{b}.svg", client) for b in bases]
    dark_tasks = [fetch_data_uri(f"{b}_dark.svg", client) for b in bases]
    all_res = await asyncio.gather(*light_tasks, *dark_tasks, return_exceptions=True)
    half = len(bases)
    lights = all_res[:half]
    darks = all_res[half:]

    out: dict[str, tuple[str | None, str | None]] = {}
    for base, l_uri, d_uri in zip(bases, lights, darks, strict=False):
        l_str = l_uri if isinstance(l_uri, str) else None
        d_str = d_uri if isinstance(d_uri, str) else l_str
        out[base] = (l_str, d_str)
    return out


def _render_condition_icon(
    icon_base: str | None,
    icons_map: Mapping[str, tuple[str | None, str | None]],
    condition_type: str,
    *,
    is_daytime: bool = True,
    size_px: str = "40px",
) -> None:
    pair = icons_map.get(icon_base or "")
    light_uri = pair[0] if pair else None
    dark_uri = pair[1] if pair else None
    if light_uri:
        Image(
            src=light_uri,
            alt=condition_type,
            width=size_px,
            height=size_px,
            css_class="sx-wx-icon-light",
        )
        Image(
            src=dark_uri or light_uri,
            alt=condition_type,
            width=size_px,
            height=size_px,
            css_class="sx-wx-icon-dark",
        )
    else:
        Icon(_fallback_weather_icon(condition_type, is_daytime), size="lg")


def render_weather_bundle(
    *,
    resolved_label: str,
    units: Literal["imperial", "metric"],
    current_data: Mapping[str, object],
    hours_data: Mapping[str, object],
    days_data: Mapping[str, object],
    icons_map: Mapping[str, tuple[str | None, str | None]] | None = None,
) -> ToolResult:
    """Build the PrefabApp and ToolResult from parsed Google Weather API payloads."""
    icons = icons_map or {}
    temp_unit_sym = "°F" if units == "imperial" else "°C"
    speed_unit_sym = "mph" if units == "imperial" else "km/h"

    cur_temp = _extract_degrees(current_data.get("temperature"))
    feels_like = _extract_degrees(current_data.get("feelsLikeTemperature"))
    is_daytime = bool(current_data.get("isDaytime", True))

    cond_obj = current_data.get("weatherCondition")
    cond_text = "Current conditions"
    cond_type = "CLEAR"
    cond_icon_base: str | None = None
    if _is_mapping(cond_obj):
        desc = cond_obj.get("description")
        if _is_mapping(desc) and isinstance(desc.get("text"), str):
            cond_text = str(desc["text"])
        if isinstance(cond_obj.get("type"), str):
            cond_type = str(cond_obj["type"])
        if isinstance(cond_obj.get("iconBaseUri"), str):
            cond_icon_base = str(cond_obj["iconBaseUri"])

    humidity = _as_int(current_data.get("relativeHumidity"))
    uv_index = _as_int(current_data.get("uvIndex"))

    precip_prob: int | None = None
    precip_obj = current_data.get("precipitation")
    if _is_mapping(precip_obj):
        prob_obj = precip_obj.get("probability")
        if _is_mapping(prob_obj):
            precip_prob = _as_int(prob_obj.get("percent"))

    wind_speed: float | None = None
    wind_gust: float | None = None
    wind_cardinal = ""
    wind_obj = current_data.get("wind")
    if _is_mapping(wind_obj):
        sp = wind_obj.get("speed")
        if _is_mapping(sp):
            wind_speed = _as_float(sp.get("value"))
        gu = wind_obj.get("gust")
        if _is_mapping(gu):
            wind_gust = _as_float(gu.get("value"))
        dir_obj = wind_obj.get("direction")
        if _is_mapping(dir_obj) and isinstance(dir_obj.get("cardinal"), str):
            raw_card = str(dir_obj["cardinal"])
            wind_cardinal = _CARDINAL_ABBR.get(raw_card, raw_card)

    hist_high: float | None = None
    hist_low: float | None = None
    hist_obj = current_data.get("currentConditionsHistory")
    if _is_mapping(hist_obj):
        hist_high = _extract_degrees(hist_obj.get("maxTemperature"))
        hist_low = _extract_degrees(hist_obj.get("minTemperature"))

    # Parse 24-hour forecast
    hourly_points: list[dict[str, object]] = []
    raw_hours = hours_data.get("forecastHours")
    if _is_seq(raw_hours):
        for idx, item in enumerate(raw_hours[:24]):
            if not _is_mapping(item):
                continue
            dt_obj = item.get("displayDateTime")
            hr_val = idx
            if _is_mapping(dt_obj):
                parsed_hr = _as_int(dt_obj.get("hours"))
                if parsed_hr is not None:
                    hr_val = parsed_hr
            h_temp = _extract_degrees(item.get("temperature"))
            h_pop = 0
            h_precip = item.get("precipitation")
            if _is_mapping(h_precip):
                h_prob = h_precip.get("probability")
                if _is_mapping(h_prob):
                    h_pop = _as_int(h_prob.get("percent")) or 0
            if h_temp is not None:
                hourly_points.append(
                    {
                        "hour": _format_hour_label(hr_val),
                        "temperature": round(h_temp, 1),
                        "precip_chance": h_pop,
                    }
                )

    # Parse 7-day forecast
    daily_rows: list[dict[str, object]] = []
    raw_days = days_data.get("forecastDays")
    if _is_seq(raw_days):
        for idx, day_item in enumerate(raw_days[:7]):
            if not _is_mapping(day_item):
                continue
            d_max = _extract_degrees(day_item.get("maxTemperature"))
            d_min = _extract_degrees(day_item.get("minTemperature"))
            day_fc = day_item.get("daytimeForecast")
            d_cond_text = ""
            d_cond_type = "CLEAR"
            d_icon_base: str | None = None
            d_pop = 0
            if _is_mapping(day_fc):
                wc = day_fc.get("weatherCondition")
                if _is_mapping(wc):
                    desc = wc.get("description")
                    if _is_mapping(desc) and isinstance(desc.get("text"), str):
                        d_cond_text = str(desc["text"])
                    if isinstance(wc.get("type"), str):
                        d_cond_type = str(wc["type"])
                    if isinstance(wc.get("iconBaseUri"), str):
                        d_icon_base = str(wc["iconBaseUri"])
                pr = day_fc.get("precipitation")
                if _is_mapping(pr):
                    pr_prob = pr.get("probability")
                    if _is_mapping(pr_prob):
                        d_pop = _as_int(pr_prob.get("percent")) or 0
            daily_rows.append(
                {
                    "label": _format_weekday(day_item.get("displayDate"), idx),
                    "max": d_max,
                    "min": d_min,
                    "cond_text": d_cond_text or cond_text,
                    "cond_type": d_cond_type,
                    "icon_base": d_icon_base,
                    "pop": d_pop,
                }
            )

    if daily_rows:
        first_max = _as_float(daily_rows[0].get("max"))
        first_min = _as_float(daily_rows[0].get("min"))
        if hist_high is None:
            hist_high = first_max
        if hist_low is None:
            hist_low = first_min

    temp_display = f"{round(cur_temp)}{temp_unit_sym}" if cur_temp is not None else f"--{temp_unit_sym}"
    hero_cls = _hero_variant_class(cond_type, is_daytime)

    with Column(gap=4, css_class="sx-shell") as view:
        # 1. Hero Card
        with Div(css_class=hero_cls):
            with Row(justify="between", align="center", gap=4):
                with Column(gap=1):
                    Text("LIVE WEATHER", css_class="sx-eyebrow")
                    Heading(resolved_label, level=2, css_class="sx-title")
                    with Row(gap=3, align="center"):
                        Text(temp_display, css_class="sx-wx-temp")
                        with Column(gap=0):
                            Text(cond_text, bold=True)
                            feels_bits: list[str] = []
                            if feels_like is not None:
                                feels_bits.append(f"Feels like {round(feels_like)}{temp_unit_sym}")
                            if hist_high is not None and hist_low is not None:
                                feels_bits.append(
                                    f"H: {round(hist_high)}{temp_unit_sym} · L: {round(hist_low)}{temp_unit_sym}"
                                )
                            if feels_bits:
                                Muted(" · ".join(feels_bits), css_class="sx-meta")
                _render_condition_icon(
                    cond_icon_base,
                    icons,
                    cond_type,
                    is_daytime=is_daytime,
                    size_px="56px",
                )

        # 2. Metric Row (Humidity, Wind, UV Ring, Precipitation)
        with Grid(columns={"default": 2, "md": 4}, gap=3):
            with Div(css_class="sx-wx-metric"):
                with Column(gap=1):
                    Muted("Humidity")
                    Heading(
                        f"{humidity}%" if humidity is not None else "--",
                        level=3,
                    )
                    if humidity is not None:
                        Progress(value=humidity, min=0, max=100, size="sm", variant="info")

            with Div(css_class="sx-wx-metric"):
                with Column(gap=1):
                    Muted("Wind")
                    wind_str = (
                        f"{round(wind_speed)} {speed_unit_sym}"
                        + (f" {wind_cardinal}" if wind_cardinal else "")
                        if wind_speed is not None
                        else "--"
                    )
                    Heading(wind_str, level=3)
                    if wind_gust is not None:
                        Muted(f"Gusts to {round(wind_gust)} {speed_unit_sym}", css_class="sx-meta")

            with Div(css_class="sx-wx-metric"):
                with Row(justify="between", align="center"):
                    with Column(gap=1):
                        Muted("UV Index")
                        Heading(str(uv_index) if uv_index is not None else "--", level=3)
                    if uv_index is not None:
                        Ring(
                            value=min(uv_index, 11),
                            min=0,
                            max=11,
                            size="sm",
                            variant="warning" if uv_index >= 6 else "success",
                        )

            with Div(css_class="sx-wx-metric"):
                with Column(gap=1):
                    Muted("Precipitation")
                    Heading(
                        f"{precip_prob}%" if precip_prob is not None else "0%",
                        level=3,
                    )
                    Muted("Chance right now", css_class="sx-meta")

        # 3. 24-Hour Temperature & Precipitation Outlook
        if hourly_points:
            with Card(css_class="sx-card"):
                with CardHeader():
                    CardTitle(f"Next 24 Hours ({temp_unit_sym})")
                with CardContent():
                    AreaChart(
                        data=hourly_points,
                        xAxis="hour",
                        series=[
                            ChartSeries(dataKey="temperature", label=f"Temp ({temp_unit_sym})"),
                            ChartSeries(dataKey="precip_chance", label="Rain %"),
                        ],
                        height=210,
                        curve="smooth",
                        showGrid=True,
                        showTooltip=True,
                    )

        # 4. 7-Day Forecast
        if daily_rows:
            all_mins = [_as_float(r.get("min")) for r in daily_rows]
            all_maxs = [_as_float(r.get("max")) for r in daily_rows]
            valid_mins = [v for v in all_mins if v is not None]
            valid_maxs = [v for v in all_maxs if v is not None]
            week_min = min(valid_mins) if valid_mins else 0.0
            week_max = max(valid_maxs) if valid_maxs else 100.0
            week_span = max(week_max - week_min, 1.0)

            with Card(css_class="sx-card"):
                with CardHeader():
                    CardTitle("7-Day Forecast")
                with CardContent():
                    with Column(gap=2):
                        for row in daily_rows:
                            d_min_v = _as_float(row.get("min"))
                            d_max_v = _as_float(row.get("max"))
                            d_pop_v = _as_int(row.get("pop")) or 0
                            d_label = str(row.get("label", ""))
                            d_cond = str(row.get("cond_text", ""))
                            d_type = str(row.get("cond_type", "CLEAR"))
                            d_ibase = row.get("icon_base")
                            d_ibase_str = str(d_ibase) if isinstance(d_ibase, str) else None

                            fill_pct = (
                                int(round(((d_max_v - week_min) / week_span) * 100))
                                if d_max_v is not None
                                else 50
                            )

                            with Div(css_class="sx-wx-day"):
                                with Row(justify="between", align="center", gap=3):
                                    with Row(gap=2, align="center"):
                                        _render_condition_icon(
                                            d_ibase_str,
                                            icons,
                                            d_type,
                                            is_daytime=True,
                                            size_px="28px",
                                        )
                                        with Column(gap=0):
                                            Text(d_label, bold=True)
                                            Muted(d_cond, css_class="sx-meta")

                                    with Row(gap=3, align="center"):
                                        if d_pop_v > 0:
                                            Badge(f"{d_pop_v}% rain", variant="info")
                                        Muted(
                                            f"{round(d_min_v)}{temp_unit_sym}"
                                            if d_min_v is not None
                                            else "--",
                                            css_class="sx-meta",
                                        )
                                        with Div(css_class="sx-wx-range-track"):
                                            Div(
                                                css_class="sx-wx-range-fill",
                                                style={"width": f"{max(15, min(100, fill_pct))}%"},
                                            )
                                        Text(
                                            f"{round(d_max_v)}{temp_unit_sym}"
                                            if d_max_v is not None
                                            else "--",
                                            bold=True,
                                        )

    summary = (
        f"Weather for {resolved_label}: {temp_display}, {cond_text}"
        + (f", humidity {humidity}%" if humidity is not None else "")
        + (
            f", wind {round(wind_speed)} {speed_unit_sym}"
            if wind_speed is not None
            else ""
        )
        + "."
    )
    return ToolResult(
        content=summary,
        structured_content=PrefabApp(title=f"Weather — {resolved_label}", view=view, css=[HOUSE_CSS]),
    )


def _render_weather_error(title: str, message: str) -> ToolResult:
    with Column(gap=3, css_class="sx-shell") as view:
        with Alert(variant="destructive", icon="alert-triangle"):
            AlertTitle(title)
            AlertDescription(message)
    return ToolResult(
        content=f"{title}: {message}",
        structured_content=PrefabApp(title=title, view=view, css=[HOUSE_CSS]),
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
    api_key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not api_key:
        return _render_weather_error(
            "Weather API key not configured",
            "Set GOOGLE_MAPS_API_KEY in the server environment to enable live weather lookups.",
        )

    if (latitude is None or longitude is None) and not (location and location.strip()):
        return _render_weather_error(
            "Location required",
            "Provide either a location name/ZIP code or both latitude and longitude.",
        )

    units_system = "IMPERIAL" if units == "imperial" else "METRIC"
    resolved_label = (location or "").strip()

    async with httpx2.AsyncClient(timeout=8.0) as client:
        lat = latitude
        lng = longitude
        if lat is None or lng is None:
            try:
                geo_resp = await client.get(
                    GEOCODE_URL,
                    params={"address": resolved_label, "key": api_key},
                )
                geo_json: object = geo_resp.json()
            except Exception as exc:
                return _render_weather_error("Geocoding request failed", str(exc))

            if not _is_mapping(geo_json) or geo_json.get("status") != "OK":
                status_str = str(geo_json.get("status", "UNKNOWN")) if _is_mapping(geo_json) else "INVALID"
                geo_detail = f"Google Geocoding returned status {status_str}."
                # Google explains a non-OK status in `error_message` (for example a closed billing account).
                geo_reason = geo_json.get("error_message") if _is_mapping(geo_json) else None
                if isinstance(geo_reason, str) and geo_reason:
                    geo_detail = f"{geo_detail} {geo_reason}"
                return _render_weather_error(f"Could not resolve '{resolved_label}'", geo_detail)

            results = geo_json.get("results")
            if not _is_seq(results) or not results or not _is_mapping(results[0]):
                return _render_weather_error(
                    f"No results for '{resolved_label}'",
                    "Try a more specific city, state, or ZIP code.",
                )

            first_hit = results[0]
            if isinstance(first_hit.get("formatted_address"), str):
                resolved_label = str(first_hit["formatted_address"])
            geom = first_hit.get("geometry")
            loc_obj = geom.get("location") if _is_mapping(geom) else None
            lat = _as_float(loc_obj.get("lat")) if _is_mapping(loc_obj) else None
            lng = _as_float(loc_obj.get("lng")) if _is_mapping(loc_obj) else None
            if lat is None or lng is None:
                return _render_weather_error(
                    "Missing coordinates",
                    f"Geocoding result for '{resolved_label}' did not include lat/lng.",
                )

        if not resolved_label:
            resolved_label = f"{lat:.4f}, {lng:.4f}"

        base_params: dict[str, str | float | int] = {
            "key": api_key,
            "location.latitude": lat,
            "location.longitude": lng,
            "unitsSystem": units_system,
        }

        try:
            cur_resp, hrs_resp, days_resp = await asyncio.gather(
                client.get(WEATHER_CURRENT_URL, params=base_params),
                client.get(
                    WEATHER_HOURS_URL,
                    params={**base_params, "hours": 24, "pageSize": 24},
                ),
                client.get(
                    WEATHER_DAYS_URL,
                    params={**base_params, "days": 7, "pageSize": 7},
                ),
            )
            cur_json: object = cur_resp.json()
            hrs_json: object = hrs_resp.json()
            days_json: object = days_resp.json()
        except Exception as exc:
            return _render_weather_error("Weather API request failed", str(exc))

        if cur_resp.status_code != 200 or not _is_mapping(cur_json):
            weather_detail = f"Google Weather API returned HTTP {cur_resp.status_code}."
            # Google explains a failed call in `error.message` (for example a missing permission).
            weather_error = cur_json.get("error") if _is_mapping(cur_json) else None
            weather_reason = weather_error.get("message") if _is_mapping(weather_error) else None
            if isinstance(weather_reason, str) and weather_reason:
                weather_detail = f"{weather_detail} {weather_reason}"
            return _render_weather_error("Weather lookup failed", weather_detail)

        hours_map: Mapping[str, object] = hrs_json if _is_mapping(hrs_json) else {}
        days_map: Mapping[str, object] = days_json if _is_mapping(days_json) else {}

        # Collect all distinct iconBaseUri values to inline as data: URIs
        icon_bases: set[str] = set()
        wc_cur = cur_json.get("weatherCondition")
        if _is_mapping(wc_cur) and isinstance(wc_cur.get("iconBaseUri"), str):
            icon_bases.add(str(wc_cur["iconBaseUri"]))

        raw_days = days_map.get("forecastDays")
        if _is_seq(raw_days):
            for d_item in raw_days[:7]:
                if _is_mapping(d_item):
                    dfc = d_item.get("daytimeForecast")
                    if _is_mapping(dfc):
                        dwc = dfc.get("weatherCondition")
                        if _is_mapping(dwc) and isinstance(dwc.get("iconBaseUri"), str):
                            icon_bases.add(str(dwc["iconBaseUri"]))

        icons_map = await _inline_weather_icons(icon_bases, client)

    return render_weather_bundle(
        resolved_label=resolved_label,
        units=units,
        current_data=cur_json,
        hours_data=hours_map,
        days_data=days_map,
        icons_map=icons_map,
    )
