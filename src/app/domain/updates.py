"""Which published release, if any, is a newer version this device can install."""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, NamedTuple, TypeGuard

Platform = Literal["android", "windows", "linux"]

STAGES = {"alpha": 0, "beta": 1, "rc": 2}
FINAL_STAGE = len(STAGES)
CHECK_INTERVAL = timedelta(hours=24)
# The release tooling allows 8,000 characters in a stable release body.
MAX_NOTES_LENGTH = 8000
FAILURES = frozenset({"offline", "timeout", "rate_limited", "invalid"})
_VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-(alpha|beta|rc)(0|[1-9]\d*))?")


class ReleaseVersion(NamedTuple):
    """Comparable version; a prerelease always sorts before its final release."""

    major: int
    minor: int
    patch: int
    stage: int
    number: int

    @property
    def prerelease(self) -> bool:
        return self.stage != FINAL_STAGE

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if not self.prerelease:
            return base
        label = next(name for name, stage in STAGES.items() if stage == self.stage)
        return f"{base}-{label}{self.number}"


def parse_release_version(text: str) -> ReleaseVersion:
    """Parse ``X.Y.Z`` or ``X.Y.Z-(alpha|beta|rc)N``, the form the app reports."""
    match = _VERSION.fullmatch(text)
    if match is None:
        raise ValueError("Not a TextMoney version.")
    numbers = (int(match[1]), int(match[2]), int(match[3]))
    if match[4] is None:
        return ReleaseVersion(*numbers, FINAL_STAGE, 0)
    return ReleaseVersion(*numbers, STAGES[match[4]], int(match[5]))


def parse_release_tag(tag: str) -> ReleaseVersion:
    """Parse a release tag: the version with a leading ``v``."""
    if not tag.startswith("v"):
        raise ValueError("Not a TextMoney release tag.")
    return parse_release_version(tag[1:])


@dataclass(frozen=True)
class Release:
    version: ReleaseVersion
    tag: str
    published: datetime
    notes: str
    page_url: str
    assets: Mapping[str, str]


def release_notes(body: str) -> str:
    """Release text a person can read: no changelog link line, trimmed and bounded.

    Text over the bound is cut after its last whole line and ends in an ellipsis.
    """
    lines = [
        line for line in body.splitlines() if not line.strip().startswith("**Full Changelog**")
    ]
    text = "\n".join(lines).strip()
    if len(text) <= MAX_NOTES_LENGTH:
        return text
    room = MAX_NOTES_LENGTH - len("\n\n…")
    cut = text.rfind("\n", 0, room + 1)
    return text[: cut if cut > 0 else room].rstrip() + "\n\n…"


def asset_names(
    version: ReleaseVersion, platform: Platform, abis: Sequence[str]
) -> tuple[str, ...]:
    """File names that install ``version`` on a device, most suitable first."""
    if platform == "android":
        return tuple(f"textmoney-{version}-{abi}.apk" for abi in abis)
    if platform == "windows":
        return (f"TextMoney-{version}-windows-x64-setup.exe",)
    return (f"TextMoney-{version}-x86_64.AppImage",)


def newest_update(
    releases: Iterable[Release],
    installed: ReleaseVersion,
    *,
    include_test: bool,
    platform: Platform,
    abis: Sequence[str],
    skipped: ReleaseVersion | None = None,
) -> tuple[Release, str] | None:
    """The highest newer release with a file for this device, and where to get that file."""
    best: tuple[Release, str] | None = None
    for release in releases:
        version = release.version
        if (
            version <= installed
            or (version.prerelease and not include_test)
            or (skipped is not None and version <= skipped)
            or (best is not None and version <= best[0].version)
        ):
            continue
        url = next(
            (
                release.assets[name]
                for name in asset_names(version, platform, abis)
                if name in release.assets
            ),
            None,
        )
        if url is not None:
            best = (release, url)
    return best


def check_due(last: datetime | None, now: datetime) -> bool:
    """A check is due when none was made, a day has passed or the clock went backwards."""
    return last is None or last > now or now - last >= CHECK_INTERVAL


@dataclass(frozen=True)
class UpdateState:
    """Device-local update-check settings and the last result."""

    enabled: bool = False
    include_test: bool | None = None
    checked_at: datetime | None = None
    failed_at: datetime | None = None
    failure: str | None = None
    found: Release | None = None
    skipped: str | None = None
    announced: str | None = None

    @property
    def last_attempt(self) -> datetime | None:
        attempts = [moment for moment in (self.checked_at, self.failed_at) if moment is not None]
        return max(attempts, default=None)

    def tests_included(self, installed: ReleaseVersion) -> bool:
        """The saved choice, or by default test versions only for someone already on one."""
        return installed.prerelease if self.include_test is None else self.include_test

    def available(
        self, installed: ReleaseVersion, *, platform: Platform, abis: Sequence[str]
    ) -> tuple[Release, str] | None:
        """The stored result while it still offers something newer than what is installed."""
        if not self.enabled or self.found is None:
            return None
        return newest_update(
            [self.found],
            installed,
            include_test=self.tests_included(installed),
            platform=platform,
            abis=abis,
            skipped=parse_release_version(self.skipped) if self.skipped else None,
        )

    def to_json(self) -> str:
        found = self.found
        return json.dumps(
            {
                "enabled": self.enabled,
                "include_test": self.include_test,
                "checked_at": _dump_time(self.checked_at),
                "failed_at": _dump_time(self.failed_at),
                "failure": self.failure,
                "found": None
                if found is None
                else {
                    "tag": found.tag,
                    "published": _dump_time(found.published),
                    "notes": found.notes,
                    "page_url": found.page_url,
                    "assets": dict(found.assets),
                },
                "skipped": self.skipped,
                "announced": self.announced,
            },
            ensure_ascii=False,
            sort_keys=True,
        )

    @classmethod
    def parse(cls, text: str) -> "UpdateState":
        """Read a stored state; anything unexpected is a ``ValueError``."""
        try:
            values = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("The update state is not JSON.") from exc
        if not isinstance(values, dict) or not values.keys() <= _STATE_KEYS:
            raise ValueError("The update state has unexpected fields.")
        enabled = values.get("enabled", False)
        include_test = values.get("include_test")
        if type(enabled) is not bool or (
            include_test is not None and type(include_test) is not bool
        ):
            raise ValueError("The update state has an invalid switch.")
        failure = values.get("failure")
        if failure is not None and failure not in FAILURES:
            raise ValueError("The update state has an unknown failure.")
        found = _parse_found(values.get("found"))
        marks = []
        for key in ("skipped", "announced"):
            mark = values.get(key)
            if mark is not None:
                parse_release_version(mark if isinstance(mark, str) else "")
            marks.append(mark)
        return cls(
            enabled=enabled,
            include_test=include_test,
            checked_at=_parse_time(values.get("checked_at")),
            failed_at=_parse_time(values.get("failed_at")),
            failure=failure,
            found=found,
            skipped=marks[0],
            announced=marks[1],
        )


_STATE_KEYS = frozenset(
    {
        "enabled",
        "include_test",
        "checked_at",
        "failed_at",
        "failure",
        "found",
        "skipped",
        "announced",
    }
)


def _https(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and value.startswith("https://")


def _dump_time(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _parse_time(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("The update state has an invalid time.")
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("The update state has a time without a zone.")
    return moment.astimezone(UTC)


def _parse_found(value: object) -> Release | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.keys() != {
        "tag",
        "published",
        "notes",
        "page_url",
        "assets",
    }:
        raise ValueError("The update state has an invalid release.")
    tag, notes, page_url, assets = (
        value["tag"],
        value["notes"],
        value["page_url"],
        value["assets"],
    )
    published = _parse_time(value["published"])
    if (
        not isinstance(tag, str)
        or not isinstance(notes, str)
        or not _https(page_url)
        or published is None
        or not isinstance(assets, dict)
        or any(not isinstance(name, str) or not _https(url) for name, url in assets.items())
    ):
        raise ValueError("The update state has an invalid release.")
    return Release(parse_release_tag(tag), tag, published, notes, page_url, assets)
