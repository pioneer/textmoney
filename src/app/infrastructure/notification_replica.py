"""This install's copy of the shared notification state, kept beside its private queue.

A local decision or rule change updates the copy in the same SQLite transaction, so
publishing it can be retried at any time. Incoming copies are merged here and then
applied to the queue and the rule table, which the rest of the app reads unchanged.
"""

import hashlib
import json
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from uuid import uuid4

from app.domain.notification_sharing import (
    CONFLICT_PREFIX,
    MAX_OUTCOMES,
    MAX_RULES,
    Document,
    ImportRecord,
    OrderEntry,
    Outcome,
    RuleEntry,
    SharedStateError,
    State,
    encode_document,
    merge_order,
    merge_outcome,
    merge_rule,
    next_stamp,
    order_data,
    outcome_data,
    parse_order,
    parse_outcome,
    parse_rule,
    rule_data,
)
from app.infrastructure.notification_app_choices import AppChoices
from app.infrastructure.notification_rule_codec import decode_rule

# The same age the private queue keeps its records for.
SHARED_AGE = 90 * 24 * 60 * 60
# The placeholder content version of a record created from another install's decision.
SHARED_VERSION = "shared"
_MAX_LOCAL_RULES = 1000


@dataclass(frozen=True)
class CombinePlan:
    """What combining two rule sets does; `token` ties a confirmation to it."""

    shared: int
    added: int
    # Rules of this install that are identical to one already counted.
    duplicates: int
    token: str


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    finally:
        if db.in_transaction:
            db.rollback()


def _entry_key(outcome: Outcome) -> str:
    return json.dumps([outcome.app_id, outcome.key, outcome.posted_millis], ensure_ascii=False)


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def effective_rules(state: State) -> dict[str, list[RuleEntry]]:
    """Each app's live rules in their shared order."""
    by_app: dict[str, dict[str, RuleEntry]] = {}
    for entry in state.rules.values():
        if entry.rule is not None:
            by_app.setdefault(entry.app_id, {})[entry.id] = entry
    result: dict[str, list[RuleEntry]] = {}
    for app_id in sorted(by_app):
        rules = by_app[app_id]
        order = state.orders.get(app_id)
        listed = [rules[item] for item in (order.ids if order else ()) if item in rules]
        known = {entry.id for entry in listed}
        # Rules no order names yet, such as a kept conflict copy, go last.
        listed += sorted(
            (entry for entry in rules.values() if entry.id not in known),
            key=lambda entry: (entry.id.startswith(CONFLICT_PREFIX), entry.stamp.at, entry.id),
        )
        result[app_id] = listed
    return result


class Replica:
    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        drop_captured: Callable[[str], None],
        app_limit: int,
    ) -> None:
        self._db = db
        self.clock: Callable[[], int] = lambda: int(time.time())
        self.apps = AppChoices(
            db,
            install_id=lambda: self.install_id,
            clock=lambda: self.clock(),
            touch=self._touch,
            drop_captured=drop_captured,
            limit=app_limit,
        )
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS notification_sharing (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                install_id TEXT NOT NULL,
                label TEXT NOT NULL,
                current_scope TEXT,
                rules_scope TEXT
            );
            CREATE TABLE IF NOT EXISTS notification_shared_folders (
                scope TEXT PRIMARY KEY,
                sequence INTEGER NOT NULL DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 0,
                published INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS notification_replica (
                scope TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('rule', 'order', 'outcome', 'cutoff')),
                entry TEXT NOT NULL,
                app_id TEXT NOT NULL,
                notification_key TEXT,
                at INTEGER NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (scope, kind, entry)
            );
            CREATE INDEX IF NOT EXISTS notification_replica_key
                ON notification_replica (app_id, notification_key);
            CREATE TABLE IF NOT EXISTS notification_shared_seen (
                scope TEXT NOT NULL,
                name TEXT NOT NULL,
                PRIMARY KEY (scope, name)
            );
            CREATE TABLE IF NOT EXISTS notification_shared_installs (
                scope TEXT NOT NULL,
                install_id TEXT NOT NULL,
                label TEXT NOT NULL,
                PRIMARY KEY (scope, install_id)
            );
            """
        )
        db.execute(
            "INSERT OR IGNORE INTO notification_sharing (id, install_id, label) VALUES (1, ?, ?)",
            (secrets.token_hex(8), "TextMoney"),
        )

    # Identity and the folder in use.

    def _settings(self) -> sqlite3.Row:
        return self._db.execute("SELECT * FROM notification_sharing WHERE id = 1").fetchone()

    @property
    def install_id(self) -> str:
        return self._settings()["install_id"]

    @property
    def label(self) -> str:
        return self._settings()["label"]

    @property
    def current_scope(self) -> str | None:
        return self._settings()["current_scope"]

    @property
    def rules_scope(self) -> str | None:
        """The folder whose shared rules the rule table holds; None before joining."""
        return self._settings()["rules_scope"]

    @property
    def joined(self) -> bool:
        return self.rules_scope is not None

    def set_label(self, label: str) -> None:
        with transaction(self._db):
            self._db.execute("UPDATE notification_sharing SET label = ? WHERE id = 1", (label,))

    def attach(self, scope: str) -> None:
        with transaction(self._db):
            self._db.execute(
                "UPDATE notification_sharing SET current_scope = ? WHERE id = 1", (scope,)
            )

    def needs_combine(self) -> bool:
        """Own rules not shared yet; nothing is published while this holds."""
        return (
            not self.joined
            and self._db.execute("SELECT 1 FROM notification_rules LIMIT 1").fetchone() is not None
        )

    def rules_differ(self, scope: str) -> bool:
        """Whether this install's rules and the folder's both exist and do not match.

        Order matters, since the first matching rule wins.
        """
        local = {
            app_id: [rule for _, rule in rules] for app_id, rules in self._local_rules().items()
        }
        shared = {
            app_id: [entry.rule for entry in entries]
            for app_id, entries in effective_rules(self.state(scope)).items()
        }
        return bool(local and shared) and local != shared

    def combine_offer(self, scope: str) -> bool:
        """Whether the user has to confirm before this install's rules are shared."""
        return self.needs_combine() and self.rules_differ(scope)

    def other_installs(self, scope: str) -> tuple[str, ...]:
        rows = self._db.execute(
            "SELECT label FROM notification_shared_installs WHERE scope = ? "
            "ORDER BY label, install_id",
            (scope,),
        )
        return tuple(row["label"] for row in rows)

    # Rows.

    def _put(
        self,
        scope: str,
        kind: str,
        entry: str,
        app_id: str,
        data: object,
        *,
        key: str | None = None,
        at: int = 0,
    ) -> None:
        self._db.execute(
            "INSERT INTO notification_replica "
            "(scope, kind, entry, app_id, notification_key, at, data) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(scope, kind, entry) DO UPDATE SET "
            "app_id = excluded.app_id, at = excluded.at, data = excluded.data",
            (scope, kind, entry, app_id, key, at, _dumps(data)),
        )

    def _put_rule(self, scope: str, entry: RuleEntry) -> None:
        self._put(scope, "rule", entry.id, entry.app_id, rule_data(entry), at=entry.stamp.at)

    def _put_order(self, scope: str, entry: OrderEntry) -> None:
        self._put(scope, "order", entry.app_id, entry.app_id, order_data(entry), at=entry.stamp.at)

    def _put_outcome(self, scope: str, entry: Outcome, key: str | None = None) -> None:
        self._put(
            scope,
            "outcome",
            key or _entry_key(entry),
            entry.app_id,
            outcome_data(entry),
            key=entry.key,
            at=entry.stamp.at,
        )

    def _raise_cutoff(self, scope: str, app_id: str, cutoff: int) -> None:
        row = self._db.execute(
            "SELECT data FROM notification_replica "
            "WHERE scope = ? AND kind = 'cutoff' AND entry = ?",
            (scope, app_id),
        ).fetchone()
        if row is None or json.loads(row["data"]) < cutoff:
            self._put(scope, "cutoff", app_id, app_id, cutoff)

    def state(self, scope: str) -> State:
        rules: dict[str, RuleEntry] = {}
        orders: dict[str, OrderEntry] = {}
        outcomes: dict[tuple[str, str, int], Outcome] = {}
        cutoffs: dict[str, int] = {}
        for row in self._db.execute(
            "SELECT kind, entry, data FROM notification_replica WHERE scope = ?", (scope,)
        ):
            data = json.loads(row["data"])
            if row["kind"] == "rule":
                rules[row["entry"]] = parse_rule(data)
            elif row["kind"] == "order":
                orders[row["entry"]] = parse_order(data)
            elif row["kind"] == "cutoff":
                cutoffs[row["entry"]] = data
            else:
                outcome = parse_outcome(data)
                outcomes[(outcome.app_id, outcome.key, outcome.posted_millis)] = outcome
        return State(rules, orders, outcomes, cutoffs, self.apps.state(scope))

    def _touch(self, scope: str) -> None:
        """Note that this folder has something this install has not published."""
        self._db.execute(
            "INSERT INTO notification_shared_folders (scope, revision) VALUES (?, 1) "
            "ON CONFLICT(scope) DO UPDATE SET revision = revision + 1",
            (scope,),
        )

    # Decisions.

    def _matching(
        self, app_id: str, key: str, occurrences: frozenset[int]
    ) -> list[tuple[str, str, Outcome]]:
        rows = self._db.execute(
            "SELECT scope, entry, data FROM notification_replica "
            "WHERE app_id = ? AND notification_key = ? AND kind = 'outcome' "
            "ORDER BY scope, entry",
            (app_id, key),
        )
        found = (
            (row["scope"], row["entry"], parse_outcome(json.loads(row["data"]))) for row in rows
        )
        return [match for match in found if match[2].occurrences & occurrences]

    def resolve(
        self, app_id: str, key: str, occurrences: frozenset[int]
    ) -> tuple[str, Outcome] | None:
        """What is known about a notification, and the folder that knows it."""
        matches = self._matching(app_id, key, occurrences)
        if not matches:
            return None
        current = self.current_scope
        matches.sort(key=lambda match: match[0] != current)
        merged = matches[0][2]
        for _, _, outcome in matches[1:]:
            merged = merge_outcome(merged, outcome)
        return matches[0][0], merged

    def _item_occurrences(self, row: sqlite3.Row) -> frozenset[int]:
        reposts = self._db.execute(
            "SELECT posted_millis FROM notification_reposts WHERE item_id = ?", (row["id"],)
        )
        return frozenset((row["posted_millis"], *(item["posted_millis"] for item in reposts)))

    def share_item(self, item_id: int, *, reverted: bool = False) -> None:
        """Record a local decision, deletion or undo. Runs in the caller's transaction."""
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        if row is None or not self.joined:
            return
        occurrences = self._item_occurrences(row)
        matches = self._matching(row["app_id"], row["notification_key"], occurrences)
        # An import belongs to its journal's folder; anything else to the open one.
        scope = (row["journal_id"] if row["status"] == "imported" else None) or self.current_scope
        # Never published means that no install has anything to take back.
        if not matches and (reverted or scope is None):
            return
        install, label = self.install_id, self.label
        state = (
            "reverted"
            if reverted
            else "imported"
            if row["status"] == "imported"
            else row["decision"] or "skipped"
            if row["status"] == "skipped"
            else "closed"
        )
        at = (
            self.clock()
            if matches
            else row["processed_at"]
            if row["processed_at"] is not None
            else row["first_seen"]
        )
        previous = tuple(match[2] for match in matches)
        stamp = next_stamp(tuple(entry.stamp for entry in previous), install, at)
        same = next((entry for entry in previous if entry.state == state), None)
        imports: tuple[ImportRecord, ...] = ()
        if state == "imported":
            recorded = {
                item.install: item
                for entry in previous
                if entry.state == "imported"
                for item in entry.imports
            }
            # An import not published yet is this install's own journal write.
            if not row["shared"] or not recorded:
                recorded[install] = ImportRecord(install, row["txn_fp"], row["txn_date"])
            imports = tuple(recorded[key] for key in sorted(recorded))
        hidden = bool(row["hidden"]) or any(entry.hidden for entry in previous)
        rule_id = None if reverted else row["rule_id"]
        rule_name = None if reverted else row["rule_name"]

        def written(posted_millis: int, extra: frozenset[int]) -> Outcome:
            return Outcome(
                row["app_id"],
                row["notification_key"],
                posted_millis,
                tuple(sorted((occurrences | extra) - {posted_millis}))[-20:],
                state,
                rule_id if rule_id is not None or same is None else same.rule_id,
                rule_name if rule_name is not None or same is None else same.rule_name,
                imports,
                hidden,
                same.decider if same is not None else install,
                same.label if same is not None else label,
                stamp,
            )

        targets: list[tuple[str, str | None, Outcome]] = [
            (folder, entry_key, written(entry.posted_millis, entry.occurrences))
            for folder, entry_key, entry in matches
        ]
        if not targets and scope is not None:
            targets.append((scope, None, written(row["posted_millis"], frozenset())))
        for folder, entry_key, outcome in targets:
            self._put_outcome(folder, outcome, entry_key)
            self._touch(folder)
        self._db.execute(
            "UPDATE notification_items SET shared = ? WHERE id = ?", (int(not reverted), item_id)
        )

    def reapply(self, item_id: int) -> None:
        """Close a record that returned although another install had closed it."""
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        if row is None:
            return
        found = self.resolve(row["app_id"], row["notification_key"], self._item_occurrences(row))
        if found is not None and found[1].closed:
            self.apply(found[0], found[1], self.clock())

    def _local_items(self, outcome: Outcome) -> list[sqlite3.Row]:
        times = sorted(outcome.occurrences)
        marks = ",".join("?" for _ in times)
        return self._db.execute(
            f"""
            SELECT * FROM notification_items
            WHERE app_id = ? AND notification_key = ? AND (
                posted_millis IN ({marks}) OR id IN (
                    SELECT item_id FROM notification_reposts WHERE posted_millis IN ({marks})
                )
            )
            ORDER BY id
            """,
            (outcome.app_id, outcome.key, *times, *times),
        ).fetchall()

    def _ensure_app(self, app_id: str) -> int:
        """The app's replay cutoff; an app named only by shared data stays unselected."""
        self._db.execute(
            "INSERT OR IGNORE INTO notification_apps (app_id, selected) VALUES (?, 0)", (app_id,)
        )
        return self._db.execute(
            "SELECT cutoff FROM notification_apps WHERE app_id = ?", (app_id,)
        ).fetchone()["cutoff"]

    def apply(self, scope: str, outcome: Outcome, now: int) -> None:
        """Make the private queue agree with what the installs decided.

        A save in progress and an unfinished undo are left alone; they are settled by
        their own recovery, which publishes again.
        """
        items = [
            row
            for row in self._local_items(outcome)
            if row["status"] != "saving"
            and not self._db.execute(
                "SELECT 1 FROM notification_undo WHERE item_id = ?", (row["id"],)
            ).fetchone()
        ]
        if not outcome.closed:
            # Undone elsewhere: forget the decision, so the next check reads it again.
            for row in items:
                if row["status"] in ("imported", "skipped"):
                    self._db.execute("DELETE FROM notification_items WHERE id = ?", (row["id"],))
            return
        status = {"imported": "imported", "closed": "cleared", "reverted": "cleared"}.get(
            outcome.state, "skipped"
        )
        decision = outcome.state if outcome.state not in ("closed", "reverted") else None
        first = outcome.imports[0] if outcome.imports else None
        fingerprint = first.fingerprint if first else None
        occurred = first.date if first else None
        decided_by = None if outcome.decider == self.install_id else outcome.label
        count = len(outcome.imports)
        if not items:
            if self._local_items(outcome):
                return
            posted = outcome.posted_millis // 1000
            if posted <= self._ensure_app(outcome.app_id):
                return
            cursor = self._db.execute(
                """
                INSERT INTO notification_items
                (app_id, notification_key, posted, posted_millis, version, first_seen, status,
                 rule_name, rule_id, journal_id, decision, processed_at, txn_fp, txn_date,
                 hidden, decided_by, import_count, shared, shared_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1)
                """,
                (
                    outcome.app_id,
                    outcome.key,
                    posted,
                    outcome.posted_millis,
                    SHARED_VERSION,
                    min(now, outcome.stamp.at),
                    status,
                    outcome.rule_name,
                    outcome.rule_id,
                    scope if status == "imported" else None,
                    decision,
                    outcome.stamp.at,
                    fingerprint,
                    occurred,
                    int(outcome.hidden),
                    decided_by,
                    count,
                ),
            )
            for millis in outcome.reposts:
                self._db.execute(
                    "INSERT OR IGNORE INTO notification_reposts (item_id, posted_millis) "
                    "VALUES (?, ?)",
                    (cursor.lastrowid, millis),
                )
            return
        for row in items:
            hidden = int(outcome.hidden or row["hidden"])
            if row["status"] == "imported" and not row["shared"]:
                # This install's own journal write, not yet published: keep its record.
                others = sum(item.install != self.install_id for item in outcome.imports)
                total = 1 + others if outcome.state == "imported" else 0
                self._db.execute(
                    "UPDATE notification_items SET hidden = ?, import_count = ? WHERE id = ?",
                    (hidden, total, row["id"]),
                )
                continue
            changed = (
                row["status"],
                row["decision"],
                row["txn_fp"],
                row["hidden"],
                row["import_count"],
            ) != (status, decision, fingerprint, hidden, count)
            if not changed:
                continue
            # A deletion alone keeps the record of when and how it was decided.
            self._db.execute(
                """
                UPDATE notification_items
                SET status = ?, title = NULL, body = NULL, draft = NULL, editing = 0, changed = 0,
                    decision = ?, processed_at = ?, rule_name = COALESCE(?, rule_name),
                    rule_id = COALESCE(?, rule_id), txn_fp = ?, txn_date = ?, hidden = ?,
                    decided_by = ?, import_count = ?, shared = 1,
                    journal_id = CASE WHEN ? = 'imported' THEN ? ELSE journal_id END
                WHERE id = ?
                """,
                (
                    status,
                    decision,
                    row["processed_at"]
                    if row["status"] == status and row["decision"] == decision
                    else outcome.stamp.at,
                    outcome.rule_name,
                    outcome.rule_id,
                    fingerprint,
                    occurred,
                    hidden,
                    decided_by,
                    count,
                    status,
                    scope,
                    row["id"],
                ),
            )

    def import_claims(self, scope: str, fingerprint: str) -> int:
        """How many shared imports recorded this transaction."""
        rows = self._db.execute(
            "SELECT data FROM notification_replica WHERE scope = ? AND kind = 'outcome'", (scope,)
        )
        return sum(
            any(item.fingerprint == fingerprint for item in outcome.imports)
            for outcome in (parse_outcome(json.loads(row["data"])) for row in rows)
            if outcome.state == "imported"
        )

    # Rules.

    def _local_rules(self) -> dict[str, list[tuple[str, str]]]:
        result: dict[str, list[tuple[str, str]]] = {}
        for row in self._db.execute(
            "SELECT id, app_id, rule FROM notification_rules ORDER BY app_id, position, id"
        ):
            result.setdefault(row["app_id"], []).append((row["id"], row["rule"]))
        return result

    def share_rules(self, app_id: str) -> None:
        """Record a local rule change. Runs in the caller's transaction."""
        scope = self.rules_scope
        if scope is None:
            return
        state = self.state(scope)
        local = self._local_rules().get(app_id, [])
        install, at = self.install_id, self.clock()
        changed = False
        for rule_id, encoded in local:
            entry = state.rules.get(rule_id)
            if entry is None or entry.rule != encoded:
                previous = (entry.stamp,) if entry else ()
                self._put_rule(
                    scope,
                    RuleEntry(rule_id, app_id, encoded, next_stamp(previous, install, at)),
                )
                changed = True
        kept = {rule_id for rule_id, _ in local}
        for entry in state.rules.values():
            if entry.app_id == app_id and entry.rule is not None and entry.id not in kept:
                stamp = next_stamp((entry.stamp,), install, at)
                self._put_rule(scope, replace(entry, rule=None, stamp=stamp))
                changed = True
        order = tuple(rule_id for rule_id, _ in local)
        listed = tuple(entry.id for entry in effective_rules(self.state(scope)).get(app_id, []))
        if order != listed or (changed and app_id not in state.orders):
            previous_order = state.orders.get(app_id)
            previous = (previous_order.stamp,) if previous_order else ()
            self._put_order(scope, OrderEntry(app_id, order, next_stamp(previous, install, at)))
            changed = True
        if changed:
            self._touch(scope)

    def _rebuild_rules(self, scope: str) -> bool:
        """Replace the rule table with the folder's rules; report whether it changed."""
        desired = [
            (entry.id, app_id, position, entry.rule)
            for app_id, entries in effective_rules(self.state(scope)).items()
            for position, entry in enumerate(entries)
        ]
        current = [
            (row["id"], row["app_id"], row["position"], row["rule"])
            for row in self._db.execute(
                "SELECT id, app_id, position, rule FROM notification_rules "
                "ORDER BY app_id, position, id"
            )
        ]
        if desired == current:
            return False
        if len(desired) > _MAX_LOCAL_RULES:
            raise SharedStateError("Shared rule capacity is exhausted.")
        self._db.execute("DELETE FROM notification_rules")
        for rule_id, app_id, position, rule in desired:
            self._ensure_app(app_id)
            self._db.execute(
                "INSERT INTO notification_rules (id, app_id, position, rule) VALUES (?, ?, ?, ?)",
                (rule_id, app_id, position, rule),
            )
        return True

    def adopt(self, scope: str) -> bool:
        """Join a folder by itself unless it already has different rules.

        An install without rules, or one that already shares, takes the rules of
        whichever folder is open; the previous folder's stay in its copy. Rules never
        shared before are published when the folder has none, and joined to the
        folder's when they are the same. Different ones wait for the user. The
        monitored apps follow the folder too, which needs no answer.
        """
        offered = self.combine_offer(scope)
        join_rules = self.rules_scope != scope and not offered
        if not join_rules and self.apps.scope == scope:
            return False
        with transaction(self._db):
            previous = self.rules_scope or self.apps.scope
            changed = self.apps.adopt(scope)
            if join_rules:
                if self.needs_combine():
                    # The folder either has these very rules already, or none at all.
                    added = (
                        []
                        if effective_rules(self.state(scope))
                        else [
                            (rule_id, app_id, encoded)
                            for app_id, rules in self._local_rules().items()
                            for rule_id, encoded in rules
                        ]
                    )
                    self._combine(scope, added)
                else:
                    changed = self._join(scope) or changed
            # What the previous folder's rules and apps sorted waits for that folder, so
            # it is not shown or sorted again under others that never applied to it.
            # Unfinished saves stay listed, and a folder with the very same rules and
            # apps changes nothing.
            if changed and previous is not None and previous != scope:
                self._db.execute(
                    "UPDATE notification_items SET set_aside = ? WHERE set_aside IS NULL "
                    "AND status IN ('pending', 'unmatched', 'ignored')",
                    (previous,),
                )
            self._release(scope)
        return True

    def _join(self, scope: str) -> bool:
        """Take the folder's rules; report whether they differ from those held."""
        self._db.execute("UPDATE notification_sharing SET rules_scope = ? WHERE id = 1", (scope,))
        return self._rebuild_rules(scope)

    def _release(self, scope: str) -> None:
        """List again what waited for this folder."""
        self._db.execute(
            "UPDATE notification_items SET set_aside = NULL WHERE set_aside = ?", (scope,)
        )

    @staticmethod
    def _validate_rule(entry: RuleEntry) -> None:
        if entry.rule is None:
            return
        rule = decode_rule(entry.rule)
        if rule.app_id != entry.app_id or (rule.enabled and rule.missing_captures()):
            raise SharedStateError("A shared rule is invalid.")

    def validate(self, document: Document) -> None:
        """Refuse a document holding a rule this app would not save itself."""
        try:
            for entry in document.state.rules.values():
                self._validate_rule(entry)
        except SharedStateError:
            raise
        except ValueError as exc:
            raise SharedStateError("A shared rule is invalid.") from exc

    # Reading, publishing and retention.

    def seen(self, scope: str) -> frozenset[str]:
        rows = self._db.execute(
            "SELECT name FROM notification_shared_seen WHERE scope = ?", (scope,)
        )
        return frozenset(row["name"] for row in rows)

    def merge(self, scope: str, documents: tuple[tuple[str, Document], ...], *, now: int) -> bool:
        """Merge copies read from the folder; report whether anything here changed."""
        if not documents:
            return False
        with transaction(self._db):
            before = self._db.total_changes
            self.apps.merge(scope, (document.state.apps for _, document in documents))
            changed_outcomes: list[Outcome] = []
            rules_changed = False
            for name, document in documents:
                state = self.state(scope)
                for app_id, cutoff in document.state.cutoffs.items():
                    self._raise_cutoff(scope, app_id, cutoff)
                for entry in document.state.rules.values():
                    mine = state.rules.get(entry.id)
                    merged, copy = merge_rule(mine, entry) if mine else (entry, None)
                    if merged != mine:
                        self._put_rule(scope, merged)
                        rules_changed = True
                    if copy is not None:
                        held = state.rules.get(copy.id)
                        kept = merge_rule(held, copy)[0] if held else copy
                        if kept != held:
                            self._put_rule(scope, kept)
                            rules_changed = True
                for order in document.state.orders.values():
                    mine_order = state.orders.get(order.app_id)
                    ordered = merge_order(mine_order, order) if mine_order else order
                    if ordered != mine_order:
                        self._put_order(scope, ordered)
                        rules_changed = True
                for identity, outcome in document.state.outcomes.items():
                    # Too old to keep: remember only that it must not be offered.
                    if outcome.stamp.at <= now - SHARED_AGE:
                        self._raise_cutoff(scope, outcome.app_id, max(outcome.occurrences) // 1000)
                        continue
                    held_outcome = state.outcomes.get(identity)
                    result = merge_outcome(held_outcome, outcome) if held_outcome else outcome
                    if result != held_outcome:
                        self._put_outcome(scope, result)
                        changed_outcomes.append(result)
                self._db.execute(
                    "INSERT OR IGNORE INTO notification_shared_seen (scope, name) VALUES (?, ?)",
                    (scope, name),
                )
                if document.install != self.install_id:
                    self._db.execute(
                        "INSERT INTO notification_shared_installs (scope, install_id, label) "
                        "VALUES (?, ?, ?) ON CONFLICT(scope, install_id) "
                        "DO UPDATE SET label = excluded.label",
                        (scope, document.install, document.label),
                    )
            for outcome in changed_outcomes:
                found = self.resolve(outcome.app_id, outcome.key, outcome.occurrences)
                if found is not None:
                    self.apply(scope, found[1], now)
            self._apply_cutoffs(scope)
            if rules_changed and self.rules_scope == scope:
                self._collapse_twins(scope)
                self._rebuild_rules(scope)
            return self._db.total_changes != before

    def _collapse_twins(self, scope: str) -> None:
        """Keep once a rule that installs added without knowing of each other's.

        This happens when both share into a folder before either's file arrives. Only
        rules unchanged since they were first written count, and only when different
        installs wrote them. Every install keeps the smallest id, so they agree.
        """
        twins: dict[tuple[str, str], list[RuleEntry]] = {}
        for entry in self.state(scope).rules.values():
            if entry.rule is not None and entry.stamp.clock == ((entry.stamp.writer, 1),):
                twins.setdefault((entry.app_id, entry.rule), []).append(entry)
        install, at = self.install_id, self.clock()
        for entries in twins.values():
            if len({entry.stamp.writer for entry in entries}) < 2:
                continue
            for entry in sorted(entries, key=lambda item: item.id)[1:]:
                stamp = next_stamp((entry.stamp,), install, at)
                self._put_rule(scope, replace(entry, rule=None, stamp=stamp))
                self._touch(scope)

    def _apply_cutoffs(self, scope: str) -> None:
        rows = self._db.execute(
            "SELECT app_id, data FROM notification_replica WHERE scope = ? AND kind = 'cutoff'",
            (scope,),
        ).fetchall()
        for row in rows:
            cutoff = json.loads(row["data"])
            if self._ensure_app(row["app_id"]) < cutoff:
                self._db.execute(
                    "UPDATE notification_apps SET cutoff = ? WHERE app_id = ?",
                    (cutoff, row["app_id"]),
                )

    def backfill(self, scope: str) -> None:
        """Publish decisions made before joining or while no folder was open."""
        if not self.joined or self.current_scope != scope:
            return
        with transaction(self._db):
            rows = self._db.execute(
                """
                SELECT id FROM notification_items
                WHERE shared = 0
                    AND (status IN ('imported', 'skipped') OR hidden = 1)
                    AND (status != 'imported' OR journal_id IS NULL OR journal_id = ?)
                    AND id NOT IN (SELECT item_id FROM notification_undo)
                ORDER BY id
                """,
                (scope,),
            ).fetchall()
            for row in rows:
                self.share_item(row["id"])

    def expire(self, scope: str, now: int) -> None:
        """Drop old decisions, leaving a cutoff so none of them is offered again."""
        with transaction(self._db):
            expired = self._db.execute(
                "SELECT entry, data FROM notification_replica "
                "WHERE scope = ? AND kind = 'outcome' AND at <= ?",
                (scope, now - SHARED_AGE),
            ).fetchall()
            expired += self._db.execute(
                "SELECT entry, data FROM notification_replica "
                "WHERE scope = ? AND kind = 'outcome' AND at > ? "
                "ORDER BY at DESC, entry LIMIT -1 OFFSET ?",
                (scope, now - SHARED_AGE, MAX_OUTCOMES),
            ).fetchall()
            for row in expired:
                outcome = parse_outcome(json.loads(row["data"]))
                self._raise_cutoff(scope, outcome.app_id, max(outcome.occurrences) // 1000)
                self._db.execute(
                    "DELETE FROM notification_replica "
                    "WHERE scope = ? AND kind = 'outcome' AND entry = ?",
                    (scope, row["entry"]),
                )
            # Deleted rules are remembered, so a copy read late cannot bring one back.
            self._db.execute(
                """
                DELETE FROM notification_replica
                WHERE scope = ?1 AND kind = 'rule' AND entry IN (
                    SELECT entry FROM notification_replica
                    WHERE scope = ?1 AND kind = 'rule'
                        AND json_extract(data, '$.rule') IS NULL
                    ORDER BY at DESC, entry LIMIT -1 OFFSET ?2
                )
                """,
                (scope, MAX_RULES // 2),
            )
            if expired:
                self._apply_cutoffs(scope)
                self._touch(scope)

    def unpublished(self, scope: str) -> bool:
        row = self._db.execute(
            "SELECT revision > published AS pending FROM notification_shared_folders "
            "WHERE scope = ?",
            (scope,),
        ).fetchone()
        return bool(row and row["pending"])

    def export(self, scope: str, listed_sequence: int) -> tuple[bytes, int, int]:
        """The whole copy to publish, its revision and the file sequence to use."""
        row = self._db.execute(
            "SELECT sequence, revision FROM notification_shared_folders WHERE scope = ?", (scope,)
        ).fetchone()
        sequence = max(row["sequence"] if row else 0, listed_sequence) + 1
        data = encode_document(Document(self.install_id, self.label, sequence, self.state(scope)))
        return data, row["revision"] if row else 0, sequence

    def published(self, scope: str, revision: int, sequence: int, name: str) -> None:
        with transaction(self._db):
            # This install's own file needs no reading back.
            self._db.execute(
                "INSERT OR IGNORE INTO notification_shared_seen (scope, name) VALUES (?, ?)",
                (scope, name),
            )
            self._db.execute(
                "INSERT INTO notification_shared_folders "
                "(scope, sequence, revision, published) VALUES (?1, ?2, ?3, ?3) "
                "ON CONFLICT(scope) DO UPDATE SET sequence = ?2, published = ?3",
                (scope, sequence, revision),
            )

    # The first combination of two rule sets.

    def _plan(self, scope: str) -> tuple[CombinePlan, list[tuple[str, str, str]]]:
        """The summary, and the local rules that would be added as (id, app, rule)."""
        shared = effective_rules(self.state(scope))
        local = self._local_rules()
        added: list[tuple[str, str, str]] = []
        duplicates = 0
        for app_id, rules in local.items():
            known = {entry.rule for entry in shared.get(app_id, [])}
            for rule_id, encoded in rules:
                if encoded in known:
                    duplicates += 1
                else:
                    known.add(encoded)
                    added.append((rule_id, app_id, encoded))
        token = hashlib.sha256(
            _dumps(
                [
                    sorted(local.items()),
                    [
                        (app_id, [(entry.id, entry.rule) for entry in entries])
                        for app_id, entries in sorted(shared.items())
                    ],
                ]
            ).encode()
        ).hexdigest()
        total = sum(len(entries) for entries in shared.values())
        return CombinePlan(total, len(added), duplicates, token), added

    def combine_plan(self, scope: str) -> CombinePlan:
        return self._plan(scope)[0]

    def combine(self, scope: str, token: str) -> None:
        """Join both rule sets exactly as confirmed, and start publishing."""
        with transaction(self._db):
            plan, added = self._plan(scope)
            if plan.token != token or self.current_scope != scope:
                raise SharedStateError("Rules changed; review them again.")
            if plan.shared + plan.added > _MAX_LOCAL_RULES:
                raise SharedStateError("Shared rule capacity is exhausted.")
            self._combine(scope, added)

    def _combine(self, scope: str, added: list[tuple[str, str, str]]) -> None:
        """Append these local rules to the folder's and join it, in the caller's transaction."""
        state = self.state(scope)
        install, at = self.install_id, self.clock()
        orders = {
            app_id: [entry.id for entry in entries]
            for app_id, entries in effective_rules(state).items()
        }
        for rule_id, app_id, encoded in added:
            if rule_id in state.rules:
                rule_id = uuid4().hex
            self._put_rule(scope, RuleEntry(rule_id, app_id, encoded, next_stamp((), install, at)))
            orders.setdefault(app_id, []).append(rule_id)
        for app_id in {app_id for _, app_id, _ in added}:
            previous = state.orders.get(app_id)
            stamps = (previous.stamp,) if previous else ()
            self._put_order(
                scope, OrderEntry(app_id, tuple(orders[app_id]), next_stamp(stamps, install, at))
            )
        self._join(scope)
        self._release(scope)
        self._touch(scope)
