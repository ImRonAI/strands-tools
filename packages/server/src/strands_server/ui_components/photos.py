# pyright: strict
"""Server-side HTTPS image inlining as data: URIs for CSP-safe card and map rendering."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Sequence

import httpx2

from strands_server.ui_components.models import Place

MAX_PHOTO_BYTES = 400 * 1024
PHOTO_TIMEOUT_SECONDS = 4.0


async def fetch_data_uri(
    url: str,
    client: httpx2.AsyncClient,
    *,
    max_bytes: int = MAX_PHOTO_BYTES,
) -> str | None:
    """Fetch an HTTPS image URL and return a base64 `data:` URI, or `None` on any validation/network failure."""
    normalized = url.strip()
    if not normalized.startswith("https://"):
        return None
    try:
        response = await client.get(normalized, follow_redirects=True)
    except Exception:
        return None

    if response.status_code != 200:
        return None

    raw_ct = response.headers.get("content-type", "")
    mime = raw_ct.split(";", 1)[0].strip().lower()
    if not mime.startswith("image/"):
        return None

    body = response.content
    if not body or len(body) > max_bytes:
        return None

    encoded = base64.b64encode(body).decode("ascii")
    return f"data:{mime};base64,{encoded}"


async def inline_photos(
    places: Sequence[Place],
    *,
    max_bytes: int = MAX_PHOTO_BYTES,
    timeout: float = PHOTO_TIMEOUT_SECONDS,
) -> dict[str, str]:
    """Fetch and inline `photo_url` for all places in parallel, returning `{place.id: data_uri}`."""
    candidates: list[tuple[str, str]] = [
        (p.id, p.photo_url)
        for p in places
        if p.photo_url is not None and p.photo_url.strip().startswith("https://")
    ]
    if not candidates:
        return {}

    async with httpx2.AsyncClient(timeout=timeout) as client:
        tasks = [
            fetch_data_uri(url, client, max_bytes=max_bytes)
            for _, url in candidates
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    inlined: dict[str, str] = {}
    for (place_id, _), res in zip(candidates, results, strict=False):
        if isinstance(res, str) and res.startswith("data:image/"):
            inlined[place_id] = res
    return inlined
