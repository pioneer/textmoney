"""Ask GitHub which versions of TextMoney have been published."""

import asyncio
import json
from datetime import UTC, datetime
from typing import TypeGuard

import httpx

from app.domain.updates import Release, parse_release_tag, release_notes

RELEASES_URL = "https://api.github.com/repos/pioneer/textmoney/releases?per_page=30"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class UpdateCheckError(Exception):
    """The check failed for a reason a person can act on: ``code`` names it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def fetch_releases(
    version: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[Release, ...]:
    """Published releases, newest first. Sends no credentials and nothing about the device."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": f"TextMoney/{version}",
    }
    try:
        async with (
            asyncio.timeout(30),
            httpx.AsyncClient(
                transport=transport, trust_env=False, timeout=httpx.Timeout(15, connect=10)
            ) as client,
            client.stream("GET", RELEASES_URL, headers=headers) as response,
        ):
            if response.status_code in {403, 429}:
                raise UpdateCheckError("rate_limited")
            if response.status_code != 200:
                raise UpdateCheckError("invalid")
            payload = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                payload.extend(chunk)
                if len(payload) > MAX_RESPONSE_BYTES:
                    raise UpdateCheckError("invalid")
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise UpdateCheckError("timeout") from exc
    except httpx.RequestError as exc:
        raise UpdateCheckError("offline") from exc
    try:
        items = json.loads(payload)
    except ValueError as exc:
        raise UpdateCheckError("invalid") from exc
    if not isinstance(items, list):
        raise UpdateCheckError("invalid")
    releases = (_release(item) for item in items)
    return tuple(release for release in releases if release is not None)


def _release(item: object) -> Release | None:
    """One published release, or ``None`` for a draft or anything that is not a TextMoney one."""
    if not isinstance(item, dict) or item.get("draft") is not False:
        return None
    tag, published, page_url = item.get("tag_name"), item.get("published_at"), item.get("html_url")
    if not isinstance(tag, str) or not isinstance(published, str) or not _https(page_url):
        return None
    try:
        version = parse_release_tag(tag)
        moment = datetime.fromisoformat(published)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    body = item.get("body")
    return Release(
        version=version,
        tag=tag,
        published=moment.astimezone(UTC),
        notes=release_notes(body) if isinstance(body, str) else "",
        page_url=page_url,
        assets=_assets(item.get("assets")),
    )


def _assets(value: object) -> dict[str, str]:
    if not isinstance(value, list):
        return {}
    assets: dict[str, str] = {}
    for asset in value:
        if isinstance(asset, dict):
            name, url = asset.get("name"), asset.get("browser_download_url")
            if isinstance(name, str) and _https(url):
                assets[name] = url
    return assets


def _https(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and value.startswith("https://")
