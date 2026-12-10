"""What the installs on one phone share about notification imports, and how copies merge.

Each install publishes its whole merged state. Merging is commutative and
idempotent, so files may arrive late, twice or in any order. Every entry carries a
version vector: a change made with knowledge of another replaces it, and changes
made without knowledge of each other are resolved by the rules below. Nothing here
holds notification text, a draft or a credential.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from typing import cast

VERSION = 2
MAX_DOCUMENT = 8 * 1024 * 1024
MAX_OUTCOMES = 10_000
MAX_RULES = 2_000
MAX_REPOSTS = 20
MAX_APPS = 1_000
# A rule version that lost a concurrent edit is kept under an id with this prefix.
CONFLICT_PREFIX = "conflict-"
# Every state but "reverted" means the notification is not to be offered again.
STATES = ("imported", "accepted", "skipped", "entered", "closed", "reverted")

_INSTALL = re.compile(r"^[a-f0-9]{16}$")
_HEX = re.compile(r"^[a-f0-9]{64}$")


class SharedStateError(ValueError):
    """Shared notification data cannot be used."""


@dataclass(frozen=True)
class Stamp:
    """Which changes an entry already includes, and when it was last written."""

    clock: tuple[tuple[str, int], ...]
    at: int
    writer: str

    def includes(self, other: "Stamp") -> bool:
        mine = dict(self.clock)
        return all(mine.get(install, 0) >= count for install, count in other.clock)

    def joined(self, other: "Stamp") -> tuple[tuple[str, int], ...]:
        merged = dict(self.clock)
        for install, count in other.clock:
            merged[install] = max(count, merged.get(install, 0))
        return tuple(sorted(merged.items()))


def next_stamp(previous: tuple[Stamp, ...], install: str, at: int) -> Stamp:
    """A change made on top of every version this install currently knows."""
    clock: dict[str, int] = {}
    for stamp in previous:
        for writer, count in stamp.clock:
            clock[writer] = max(count, clock.get(writer, 0))
    clock[install] = clock.get(install, 0) + 1
    return Stamp(tuple(sorted(clock.items())), at, install)


def phone_key(manufacturer: str, model: str, name: str) -> str:
    """The same for every install on one phone, whatever key signed it.

    Two phones of one model that also have the same device name count as one.
    """
    text = "\n".join((manufacturer, model, name))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@dataclass(frozen=True)
class AppChoice:
    """Whether an app is monitored, as last chosen."""

    app_id: str
    selected: bool
    stamp: Stamp


@dataclass(frozen=True)
class RuleEntry:
    id: str
    app_id: str
    # The encoded rule, or None once deleted.
    rule: str | None
    stamp: Stamp


@dataclass(frozen=True)
class OrderEntry:
    app_id: str
    ids: tuple[str, ...]
    stamp: Stamp


@dataclass(frozen=True)
class ImportRecord:
    """One journal write an install made for a notification."""

    install: str
    fingerprint: str | None
    date: str | None


@dataclass(frozen=True)
class Outcome:
    """What was decided about one notification occurrence."""

    app_id: str
    key: str
    posted_millis: int
    reposts: tuple[int, ...]
    state: str
    rule_id: str | None
    rule_name: str | None
    imports: tuple[ImportRecord, ...]
    hidden: bool
    # The install that decided, and the name it shows to people.
    decider: str
    label: str
    stamp: Stamp

    @property
    def occurrences(self) -> frozenset[int]:
        return frozenset((self.posted_millis, *self.reposts))

    @property
    def closed(self) -> bool:
        """Whether the notification must not be offered again."""
        return self.hidden or self.state != "reverted"


@dataclass(frozen=True)
class State:
    rules: Mapping[str, RuleEntry] = field(default_factory=dict)
    orders: Mapping[str, OrderEntry] = field(default_factory=dict)
    # Keyed by app, notification key and post time.
    outcomes: Mapping[tuple[str, str, int], Outcome] = field(default_factory=dict)
    # Per app: post times at or before this are too old to be offered by themselves.
    cutoffs: Mapping[str, int] = field(default_factory=dict)
    # The monitored apps, and those no longer monitored.
    apps: Mapping[str, AppChoice] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.rules or self.orders or self.outcomes or self.cutoffs or self.apps)


def conflict_copy(entry: RuleEntry, stamp: Stamp) -> RuleEntry:
    """Keep the losing version of a rule as a separate rule that is turned off."""
    assert entry.rule is not None
    value = json.loads(entry.rule)
    value["enabled"] = False
    identity = hashlib.sha256(f"{entry.id}\n{entry.rule}".encode()).hexdigest()[:32]
    return RuleEntry(
        CONFLICT_PREFIX + identity,
        entry.app_id,
        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        stamp,
    )


def merge_rule(first: RuleEntry, second: RuleEntry) -> tuple[RuleEntry, RuleEntry | None]:
    """The current version of a rule, and a copy of a version that would be lost."""
    if first == second:
        return first, None
    if first.stamp.clock != second.stamp.clock:
        if first.stamp.includes(second.stamp):
            return first, None
        if second.stamp.includes(first.stamp):
            return second, None
    clock = first.stamp.joined(second.stamp)
    # Changed without knowledge of each other. An edit outlives a deletion.
    loser, winner = sorted(
        (first, second),
        key=lambda entry: (
            entry.rule is not None,
            entry.stamp.at,
            entry.stamp.writer,
            entry.rule or "",
        ),
    )
    merged = replace(winner, stamp=replace(winner.stamp, clock=clock))
    if loser.rule is None or loser.rule == winner.rule:
        return merged, None
    return merged, conflict_copy(loser, replace(loser.stamp, clock=clock))


def merge_order(first: OrderEntry, second: OrderEntry) -> OrderEntry:
    if first == second:
        return first
    if first.stamp.clock != second.stamp.clock:
        if first.stamp.includes(second.stamp):
            return first
        if second.stamp.includes(first.stamp):
            return second
    clock = first.stamp.joined(second.stamp)
    loser, winner = sorted(
        (first, second), key=lambda entry: (entry.stamp.at, entry.stamp.writer, entry.ids)
    )
    extra = tuple(rule_id for rule_id in loser.ids if rule_id not in winner.ids)
    return OrderEntry(winner.app_id, winner.ids + extra, replace(winner.stamp, clock=clock))


def merge_choice(first: AppChoice, second: AppChoice) -> AppChoice:
    """The later choice; one made knowing the other replaces it."""
    if first == second:
        return first
    if first.stamp.clock != second.stamp.clock:
        if first.stamp.includes(second.stamp):
            return first
        if second.stamp.includes(first.stamp):
            return second
    clock = first.stamp.joined(second.stamp)
    winner = max(
        (first, second),
        key=lambda entry: (entry.stamp.at, entry.stamp.writer, entry.selected),
    )
    return replace(winner, stamp=replace(winner.stamp, clock=clock))


def _rank(state: str) -> int:
    # Between changes made apart, a journal write beats a dismissal, and a dismissal
    # beats an undo: the safe direction is not to offer the notification again.
    return {"imported": 2, "reverted": 0}.get(state, 1)


def merge_outcome(first: Outcome, second: Outcome) -> Outcome:
    """Merge two versions; the first one's occurrence identity is kept."""
    if first == second:
        return first
    if first.stamp.clock != second.stamp.clock and first.stamp.includes(second.stamp):
        base = first
    elif first.stamp.clock != second.stamp.clock and second.stamp.includes(first.stamp):
        base = second
    else:
        loser, base = sorted(
            (first, second),
            key=lambda entry: (
                _rank(entry.state),
                entry.stamp.at,
                entry.stamp.writer,
                entry.state,
                entry.decider,
            ),
        )
        if base.state == loser.state == "imported":
            imports = {entry.install: entry for entry in (*loser.imports, *base.imports)}
            base = replace(base, imports=tuple(imports[key] for key in sorted(imports)))
    occurrences = first.occurrences | second.occurrences
    reposts = tuple(sorted(occurrences - {first.posted_millis}))[-MAX_REPOSTS:]
    return replace(
        base,
        posted_millis=first.posted_millis,
        reposts=reposts,
        # A deletion is never undone by another version.
        hidden=first.hidden or second.hidden,
        stamp=replace(base.stamp, clock=first.stamp.joined(second.stamp)),
    )


def _stamp_data(stamp: Stamp) -> dict[str, object]:
    return {"clock": dict(stamp.clock), "at": stamp.at, "writer": stamp.writer}


def rule_data(entry: RuleEntry) -> dict[str, object]:
    return {"id": entry.id, "app": entry.app_id, "rule": entry.rule, **_stamp_data(entry.stamp)}


def order_data(entry: OrderEntry) -> dict[str, object]:
    return {"app": entry.app_id, "ids": list(entry.ids), **_stamp_data(entry.stamp)}


def choice_data(entry: AppChoice) -> dict[str, object]:
    return {"app": entry.app_id, "selected": entry.selected, **_stamp_data(entry.stamp)}


def outcome_data(entry: Outcome) -> dict[str, object]:
    return {
        "app": entry.app_id,
        "key": entry.key,
        "posted": entry.posted_millis,
        "reposts": list(entry.reposts),
        "state": entry.state,
        "rule_id": entry.rule_id,
        "rule_name": entry.rule_name,
        "imports": [[item.install, item.fingerprint, item.date] for item in entry.imports],
        "hidden": entry.hidden,
        "decider": entry.decider,
        "label": entry.label,
        **_stamp_data(entry.stamp),
    }


def _check(condition: bool) -> None:
    if not condition:
        raise SharedStateError("Shared notification data is invalid.")


def _text(value: object, limit: int = 1024) -> str:
    _check(
        isinstance(value, str)
        and 0 < len(value) <= limit
        and not any(ord(char) < 32 for char in value)
    )
    return cast(str, value)


def _optional_text(value: object, limit: int = 1024) -> str | None:
    return None if value is None else _text(value, limit)


def _number(value: object) -> int:
    _check(type(value) is int and 0 <= cast(int, value) < 10**15)
    return cast(int, value)


def _list(value: object, limit: int) -> list[object]:
    _check(isinstance(value, list) and len(value) <= limit)
    return cast(list[object], value)


def _object(value: object, keys: set[str]) -> dict[str, object]:
    _check(isinstance(value, dict) and set(cast(dict[str, object], value)) == keys)
    return cast(dict[str, object], value)


def _install(value: object) -> str:
    _check(isinstance(value, str) and _INSTALL.fullmatch(value) is not None)
    return cast(str, value)


_STAMP_KEYS = {"clock", "at", "writer"}


def _stamp(data: dict[str, object]) -> Stamp:
    clock = data["clock"]
    _check(isinstance(clock, dict) and 0 < len(cast(dict[str, object], clock)) <= 64)
    return Stamp(
        tuple(
            sorted(
                (_install(key), _number(value))
                for key, value in cast(dict[str, object], clock).items()
            )
        ),
        _number(data["at"]),
        _install(data["writer"]),
    )


def parse_rule(value: object) -> RuleEntry:
    data = _object(value, {"id", "app", "rule"} | _STAMP_KEYS)
    rule = data["rule"]
    _check(rule is None or (isinstance(rule, str) and len(rule.encode()) <= 64 * 1024))
    return RuleEntry(_text(data["id"]), _text(data["app"]), cast(str | None, rule), _stamp(data))


def parse_order(value: object) -> OrderEntry:
    data = _object(value, {"app", "ids"} | _STAMP_KEYS)
    ids = tuple(_text(item) for item in _list(data["ids"], MAX_RULES))
    _check(len(set(ids)) == len(ids))
    return OrderEntry(_text(data["app"]), ids, _stamp(data))


def parse_choice(value: object) -> AppChoice:
    data = _object(value, {"app", "selected"} | _STAMP_KEYS)
    _check(type(data["selected"]) is bool)
    return AppChoice(_text(data["app"]), cast(bool, data["selected"]), _stamp(data))


def _import(value: object) -> ImportRecord:
    parts = _list(value, 3)
    _check(len(parts) == 3)
    fingerprint, occurred = parts[1], parts[2]
    if fingerprint is not None:
        _check(isinstance(fingerprint, str) and _HEX.fullmatch(fingerprint) is not None)
    if occurred is not None:
        try:
            date.fromisoformat(_text(occurred, 10))
        except ValueError as exc:
            raise SharedStateError("Shared notification date is invalid.") from exc
    return ImportRecord(
        _install(parts[0]), cast(str | None, fingerprint), cast(str | None, occurred)
    )


def parse_outcome(value: object) -> Outcome:
    data = _object(
        value,
        {
            "app",
            "key",
            "posted",
            "reposts",
            "state",
            "rule_id",
            "rule_name",
            "imports",
            "hidden",
            "decider",
            "label",
        }
        | _STAMP_KEYS,
    )
    _check(data["state"] in STATES and type(data["hidden"]) is bool)
    posted = _number(data["posted"])
    _check(posted >= 1000)
    reposts = tuple(_number(item) for item in _list(data["reposts"], MAX_REPOSTS))
    _check(all(item >= 1000 for item in reposts))
    return Outcome(
        _text(data["app"]),
        _text(data["key"]),
        posted,
        reposts,
        cast(str, data["state"]),
        _optional_text(data["rule_id"]),
        _optional_text(data["rule_name"], 120),
        tuple(_import(item) for item in _list(data["imports"], 16)),
        cast(bool, data["hidden"]),
        _install(data["decider"]),
        _text(data["label"], 64),
        _stamp(data),
    )


@dataclass(frozen=True)
class Document:
    install: str
    label: str
    sequence: int
    state: State


def encode_document(document: Document) -> bytes:
    state = document.state
    data = json.dumps(
        {
            "version": VERSION,
            "install": document.install,
            "label": document.label,
            "sequence": document.sequence,
            "rules": [rule_data(state.rules[key]) for key in sorted(state.rules)],
            "orders": [order_data(state.orders[key]) for key in sorted(state.orders)],
            "outcomes": [outcome_data(state.outcomes[key]) for key in sorted(state.outcomes)],
            "cutoffs": dict(state.cutoffs),
            "apps": [choice_data(state.apps[key]) for key in sorted(state.apps)],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    if len(data) > MAX_DOCUMENT:
        raise SharedStateError("Shared notification data exceeds its size limit.")
    return data


def decode_document(data: bytes) -> Document:
    _check(len(data) <= MAX_DOCUMENT)
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise SharedStateError("Shared notification data is incomplete.") from exc
    record = _object(
        value,
        {
            "version",
            "install",
            "label",
            "sequence",
            "rules",
            "orders",
            "outcomes",
            "cutoffs",
            "apps",
        },
    )
    _check(type(record["version"]) is int and record["version"] == VERSION)
    rules = [parse_rule(item) for item in _list(record["rules"], MAX_RULES)]
    orders = [parse_order(item) for item in _list(record["orders"], MAX_RULES)]
    outcomes = [parse_outcome(item) for item in _list(record["outcomes"], MAX_OUTCOMES)]
    apps = [parse_choice(item) for item in _list(record["apps"], MAX_APPS)]
    cutoffs = record["cutoffs"]
    _check(isinstance(cutoffs, dict) and len(cast(dict[str, object], cutoffs)) <= 1000)
    return Document(
        _install(record["install"]),
        _text(record["label"], 64),
        _number(record["sequence"]),
        State(
            {entry.id: entry for entry in rules},
            {entry.app_id: entry for entry in orders},
            {(entry.app_id, entry.key, entry.posted_millis): entry for entry in outcomes},
            {
                _text(app): _number(cutoff)
                for app, cutoff in cast(dict[str, object], cutoffs).items()
            },
            {entry.app_id: entry for entry in apps},
        ),
    )
