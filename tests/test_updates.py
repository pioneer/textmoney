import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.domain.updates import (
    MAX_NOTES_LENGTH,
    Release,
    UpdateState,
    asset_names,
    check_due,
    newest_update,
    parse_release_tag,
    parse_release_version,
    release_notes,
)
from app.infrastructure.updates import RELEASES_URL, UpdateCheckError, fetch_releases

NOW = datetime(2026, 12, 14, 18, 42, tzinfo=UTC)
V = parse_release_version


def release(version: str, assets: list[str] | None = None, notes: str = "") -> Release:
    parsed = V(version)
    names = assets if assets is not None else [f"textmoney-{version}-arm64-v8a.apk"]
    return Release(
        version=parsed,
        tag=f"v{version}",
        published=NOW,
        notes=notes,
        page_url=f"https://example.test/releases/v{version}",
        assets={name: f"https://example.test/download/{name}" for name in names},
    )


def pick(releases: list[Release], installed: str, **options: object) -> str | None:
    choice = newest_update(
        releases,
        V(installed),
        include_test=bool(options.get("include_test", False)),
        platform=options.get("platform", "android"),  # type: ignore[arg-type]
        abis=options.get("abis", ("arm64-v8a",)),  # type: ignore[arg-type]
        skipped=options.get("skipped"),  # type: ignore[arg-type]
    )
    return None if choice is None else str(choice[0].version)


def test_versions_order_prereleases_before_their_final_release() -> None:
    ordered = [
        "0.4.34-alpha1",
        "0.4.34-alpha2",
        "0.4.34-beta1",
        "0.4.34-rc1",
        "0.4.34",
        "0.4.35-alpha1",
        "0.5.0",
    ]
    assert sorted(ordered, key=V) == ordered
    assert [str(V(item)) for item in ordered] == ordered
    assert V("0.4.34-rc1").prerelease and not V("0.4.34").prerelease


@pytest.mark.parametrize("text", ["v1.2", "1.2.3-dev1", "v1.2.3-alpha", "1.02.3", "1.2.3-RC1"])
def test_parse_rejects_what_is_not_a_textmoney_version(text: str) -> None:
    with pytest.raises(ValueError):
        parse_release_version(text)
    with pytest.raises(ValueError):
        parse_release_tag(text)


def test_tags_need_the_v_prefix() -> None:
    assert parse_release_tag("v0.4.34") == V("0.4.34")
    with pytest.raises(ValueError):
        parse_release_tag("0.4.34")


def test_stable_users_never_see_prereleases_and_test_users_do() -> None:
    releases = [release("0.4.34-alpha2"), release("0.4.33")]
    assert pick(releases, "0.4.32") == "0.4.33"
    assert pick(releases, "0.4.33") is None
    assert pick(releases, "0.4.33", include_test=True) == "0.4.34-alpha2"
    assert pick([release("0.4.33")], "0.4.33-alpha5", include_test=True) == "0.4.33"


def test_the_highest_eligible_version_wins_and_nothing_older_is_offered() -> None:
    releases = [release("0.4.31"), release("0.4.35"), release("0.4.33")]
    assert pick(releases, "0.4.32") == "0.4.35"
    assert pick(releases, "0.4.35") is None
    assert pick([], "0.4.35") is None


def test_android_follows_device_abi_order_and_skips_releases_without_a_file() -> None:
    arm64_only = release("0.4.34-alpha1")
    full = release(
        "0.4.33",
        [
            "textmoney-0.4.33-arm64-v8a.apk",
            "textmoney-0.4.33-armeabi-v7a.apk",
            "textmoney-0.4.33-x86_64.apk",
        ],
    )
    choice = newest_update(
        [full],
        V("0.4.32"),
        include_test=False,
        platform="android",
        abis=("x86_64", "arm64-v8a"),
    )
    assert choice is not None and choice[1].endswith("textmoney-0.4.33-x86_64.apk")
    # A 32-bit phone gets no arm64-only alpha, but still the stable release.
    assert pick([arm64_only, full], "0.4.32", include_test=True, abis=("armeabi-v7a",)) == "0.4.33"
    assert pick([arm64_only], "0.4.32", include_test=True, abis=("armeabi-v7a",)) is None
    assert pick([full], "0.4.32", abis=()) is None


def test_windows_and_linux_asset_names_match_the_release_tooling() -> None:
    tools = pytest.importorskip("tools.release")
    version = V("0.4.34")
    assert asset_names(version, "windows", ()) == tools.platform_artifact_names("windows", "0.4.34")
    assert asset_names(version, "linux", ()) == tools.platform_artifact_names("linux", "0.4.34")
    assert asset_names(version, "android", ("arm64-v8a",)) == ("textmoney-0.4.34-arm64-v8a.apk",)
    windows = release("0.4.34", ["TextMoney-0.4.34-windows-x64-setup.exe", "other.zip"])
    linux = release("0.4.34", ["TextMoney-0.4.34-x86_64.AppImage"])
    assert pick([windows], "0.4.33", platform="windows") == "0.4.34"
    assert pick([windows], "0.4.33", platform="linux") is None
    assert pick([linux], "0.4.33", platform="linux") == "0.4.34"
    assert pick([linux], "0.4.33", platform="windows") is None


def test_a_skipped_version_is_hidden_until_a_strictly_newer_one_appears() -> None:
    releases = [release("0.4.34"), release("0.4.33")]
    assert pick(releases, "0.4.32", skipped=V("0.4.34")) is None
    assert pick(releases + [release("0.4.35")], "0.4.32", skipped=V("0.4.34")) == "0.4.35"
    assert pick(releases, "0.4.32", skipped=V("0.4.33")) == "0.4.34"


def test_check_due_boundaries() -> None:
    assert check_due(None, NOW)
    assert not check_due(NOW, NOW)
    assert not check_due(NOW - timedelta(hours=24) + timedelta(seconds=1), NOW)
    assert check_due(NOW - timedelta(hours=24), NOW)
    assert check_due(NOW + timedelta(seconds=1), NOW)


def test_release_notes_drop_the_changelog_line_and_are_bounded() -> None:
    assert release_notes("**Full Changelog**: https://example.test/compare/a...b") == ""
    assert (
        release_notes("  Fixed things.\n\n**Full Changelog**: https://x.test\n") == "Fixed things."
    )
    assert release_notes("- a\n- b\n") == "- a\n- b"


def test_long_release_notes_are_cut_after_a_whole_line() -> None:
    bullets = [
        f"- Change number {number} that is described in a sentence." for number in range(400)
    ]
    notes = release_notes("\n".join(bullets) + "\n\n**Full Changelog**: https://example.test")
    assert len(notes) <= MAX_NOTES_LENGTH
    assert notes.endswith("\n\n…")
    kept = notes.removesuffix("\n\n…").splitlines()
    assert kept == bullets[: len(kept)] and 0 < len(kept) < len(bullets)
    # One endless line has no boundary to cut at.
    single = release_notes("x" * 20000)
    assert len(single) == MAX_NOTES_LENGTH and single.endswith("x\n\n…")
    assert len(release_notes("x" * MAX_NOTES_LENGTH)) == MAX_NOTES_LENGTH
    assert not release_notes("x" * MAX_NOTES_LENGTH).endswith("…")
    assert release_notes("Keep **Full Changelog** inside a line") == (
        "Keep **Full Changelog** inside a line"
    )


def test_state_round_trips_and_defaults_the_test_channel_to_the_installed_kind() -> None:
    state = UpdateState(
        enabled=True,
        include_test=False,
        checked_at=NOW,
        failed_at=NOW + timedelta(hours=1),
        failure="timeout",
        found=release("0.4.34", notes="Notes"),
        skipped="0.4.30",
        announced="0.4.34",
    )
    assert UpdateState.parse(state.to_json()) == state
    assert UpdateState.parse(UpdateState().to_json()) == UpdateState()
    assert state.last_attempt == NOW + timedelta(hours=1)
    assert UpdateState().tests_included(V("0.4.33-alpha1"))
    assert not UpdateState().tests_included(V("0.4.33"))
    assert not UpdateState(include_test=False).tests_included(V("0.4.33-alpha1"))
    assert UpdateState(include_test=True).tests_included(V("0.4.33"))


def test_state_available_requires_the_switch_a_newer_unskipped_version_and_a_file() -> None:
    found = release("0.4.34")
    installed = V("0.4.33")
    options = {"platform": "android", "abis": ("arm64-v8a",)}
    base = UpdateState(enabled=True, found=found)
    assert base.available(installed, **options) is not None  # type: ignore[arg-type]
    assert UpdateState(found=found).available(installed, **options) is None  # type: ignore[arg-type]
    assert base.available(V("0.4.34"), **options) is None  # type: ignore[arg-type]
    assert base.available(installed, platform="android", abis=("x86_64",)) is None
    assert (
        UpdateState(enabled=True, found=found, skipped="0.4.34").available(
            installed,
            **options,  # type: ignore[arg-type]
        )
        is None
    )
    alpha = UpdateState(enabled=True, found=release("0.4.34-alpha1"), include_test=False)
    assert alpha.available(installed, **options) is None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "not json",
        '{"unknown": 1}',
        '{"enabled": "yes"}',
        '{"include_test": 1}',
        '{"failure": "boom"}',
        '{"checked_at": "2026-12-14T18:42:00"}',
        '{"checked_at": 5}',
        '{"skipped": "v1"}',
        '{"announced": 3}',
        '{"found": {"tag": "v0.4.34"}}',
        '{"found": {"tag": "0.4.34", "published": "2026-12-14T18:42:00+00:00", "notes": "",'
        ' "page_url": "https://x.test", "assets": {}}}',
        '{"found": {"tag": "v0.4.34", "published": "2026-12-14T18:42:00+00:00", "notes": "",'
        ' "page_url": "http://x.test", "assets": {}}}',
        '{"found": {"tag": "v0.4.34", "published": "2026-12-14T18:42:00+00:00", "notes": "",'
        ' "page_url": "https://x.test", "assets": {"a": "ftp://x"}}}',
    ],
)
def test_state_parse_is_strict(text: str) -> None:
    with pytest.raises(ValueError):
        UpdateState.parse(text)


def item(
    tag: str,
    *,
    draft: bool = False,
    prerelease: bool = False,
    published: str | None = "2026-12-14T10:00:00Z",
    assets: object = None,
    body: object = "",
) -> dict[str, object]:
    result: dict[str, object] = {
        "tag_name": tag,
        "draft": draft,
        "prerelease": prerelease,
        "html_url": f"https://github.com/example/releases/tag/{tag}",
        "body": body,
        "assets": assets
        if assets is not None
        else [
            {
                "name": f"textmoney-{tag[1:]}-arm64-v8a.apk",
                "browser_download_url": f"https://github.com/example/download/{tag}.apk",
            }
        ],
    }
    if published is not None:
        result["published_at"] = published
    return result


def serve(
    response: httpx.Response | Exception, seen: list[httpx.Request] | None = None
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if isinstance(response, Exception):
            raise response
        return response

    return httpx.MockTransport(handler)


def fetch(response: httpx.Response | Exception, seen: list[httpx.Request] | None = None):
    return asyncio.run(fetch_releases("0.4.33", transport=serve(response, seen)))


def test_fetch_parses_releases_and_ignores_drafts_and_foreign_tags() -> None:
    items = [
        item("v0.4.34", body="Fixes.\n\n**Full Changelog**: https://example.test"),
        item("v0.4.35-alpha1", prerelease=True),
        item("v0.4.36", draft=True),
        item("nightly"),
        item("v1.2"),
        item("v0.4.37", published=None),
        item("v0.4.38", published="2026-12-14T10:00:00"),
        item("v0.4.39", assets="none"),
        "not a release",
        item("v0.4.40", assets=[{"name": "a", "browser_download_url": "http://insecure"}, 7]),
    ]
    releases = fetch(httpx.Response(200, json=items))
    assert [str(entry.version) for entry in releases] == [
        "0.4.34",
        "0.4.35-alpha1",
        "0.4.39",
        "0.4.40",
    ]
    first = releases[0]
    assert first.notes == "Fixes."
    assert first.published == datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    assert first.page_url == "https://github.com/example/releases/tag/v0.4.34"
    assert dict(first.assets) == {
        "textmoney-0.4.34-arm64-v8a.apk": "https://github.com/example/download/v0.4.34.apk"
    }
    assert releases[2].assets == {} and releases[3].assets == {}


def test_fetch_sends_only_what_the_check_needs() -> None:
    seen: list[httpx.Request] = []
    fetch(httpx.Response(200, json=[]), seen)
    (request,) = seen
    assert str(request.url) == RELEASES_URL
    assert request.method == "GET"
    assert request.headers["User-Agent"] == "TextMoney/0.4.33"
    assert request.headers["Accept"] == "application/vnd.github+json"
    assert request.headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert not {"authorization", "cookie", "if-none-match"} & set(request.headers)
    assert request.content == b""


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectTimeout("slow"), "timeout"),
        (httpx.ConnectError("down"), "offline"),
        (httpx.Response(403), "rate_limited"),
        (httpx.Response(429), "rate_limited"),
        (httpx.Response(500), "invalid"),
        (httpx.Response(404), "invalid"),
        (httpx.Response(200, content=b"<html>"), "invalid"),
        (httpx.Response(200, json={"message": "hi"}), "invalid"),
        (httpx.Response(200, content=b"[" + b"0," * 3_000_000 + b"0]"), "invalid"),
    ],
)
def test_fetch_maps_failures_to_reasons_and_keeps_the_cause(
    response: httpx.Response | Exception, code: str
) -> None:
    with pytest.raises(UpdateCheckError) as raised:
        fetch(response)
    assert raised.value.code == code
    if isinstance(response, Exception):
        assert raised.value.__cause__ is not None


def test_fetch_output_feeds_the_domain_choice() -> None:
    payload = json.dumps([item("v0.4.34"), item("v0.4.33")])
    releases = fetch(httpx.Response(200, content=payload))
    assert pick(list(releases), "0.4.33") == "0.4.34"
