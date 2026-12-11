"""Private, bounded notification-import state; no journal writes or platform APIs."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.domain.notification_rules import MAX_NOTIFICATION_LENGTH, Rule
from app.domain.storage import folder_label
from app.infrastructure.notification_replica import Replica, transaction
from app.infrastructure.notification_rule_codec import decode_rule, encode_rule

DAY = 24 * 60 * 60
PENDING_AGE = 30 * DAY
SAMPLE_AGE = 7 * DAY
RECORD_AGE = 90 * DAY
MAX_PENDING = 500
MAX_SAMPLES = 200
MAX_RECORDS = 10_000
MAX_PAYLOAD_BYTES = 64 * 1024
MAX_SELECTED_APPS = 200
# Data folder names kept to say which journal a notification targets.
MAX_JOURNALS = 20
# Linked identical re-posts kept per notification, newest first.
MAX_REPOSTS = 20
_STATUSES = frozenset(
    {
        "pending",
        "saving",
        "imported",
        "skipped",
        "ignored",
        "unmatched",
        "uncertain",
        "expired",
        "cleared",
    }
)
# Statuses no journal save or user decision has closed yet.
_UNPROCESSED = ("pending", "unmatched", "ignored", "uncertain")
# Statuses whose record is listed in Processed.
_PROCESSED = ("imported", "skipped", "expired", "cleared")
# How the user closed a notification without an import; all are stored as "skipped".
_DISMISSALS = ("accepted", "skipped", "entered")
# Columns added since the first schema; none of them can be rebuilt from older data.
_DECISION_COLUMNS = (
    ("decision", "TEXT CHECK (decision IN ('imported', 'accepted', 'skipped', 'entered'))"),
    ("processed_at", "INTEGER"),
    ("rule_id", "TEXT"),
    ("txn_fp", "TEXT"),
    ("txn_date", "TEXT"),
    ("hidden", "INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1))"),
    # Set when another install made the decision: the name that install goes by.
    ("decided_by", "TEXT"),
    ("import_count", "INTEGER NOT NULL DEFAULT 0"),
    # Whether the decision is in the shared copy.
    ("shared", "INTEGER NOT NULL DEFAULT 0"),
    # Whether the record came from another install and has no content version yet.
    ("shared_version", "INTEGER NOT NULL DEFAULT 0"),
    # Whether the last successful check of the record's app saw none of its occurrences
    # in Android. Local to this install: not shared and not part of a snapshot.
    ("absent", "INTEGER NOT NULL DEFAULT 0 CHECK (absent IN (0, 1))"),
    # Whether the data folder brought other rules, so that a waiting notification is
    # to be sorted again. Local to this install, like `absent`.
    ("resort", "INTEGER NOT NULL DEFAULT 0 CHECK (resort IN (0, 1))"),
)
# Nothing is left to record for these, so they need not outlast their notification.
_SETTLED = (*_PROCESSED, "ignored")
# A record of `notification_items AS item` that is listed. A processed or ignored one
# leaves the list while it is absent, unless an unfinished undo still needs it.
_LISTED = (
    "item.hidden = 0 AND (item.absent = 0 "
    f"OR item.status NOT IN ({', '.join(repr(status) for status in _SETTLED)}) "
    "OR EXISTS (SELECT 1 FROM notification_undo WHERE item_id = item.id))"
)

Mode = Literal["off", "manual", "background"]
Dismissal = Literal["accepted", "skipped", "entered"]
Outcome = Literal["pending", "ignored", "unmatched"]
IntakeResult = Literal[
    "unselected",
    "off",
    "too_old",
    "duplicate",
    "updated",
    "changed",
    "uncertain",
    "reposted",
    "capacity",
    "recorded",
    "empty",
]


class NotificationStoreError(RuntimeError):
    """Notification state cannot safely be used."""


class NotificationCapacityError(NotificationStoreError):
    """Pending notification capacity has been exhausted."""


class NotificationJournalMismatch(NotificationStoreError):
    """The notification belongs to another journal than the one given."""


class NotificationGone(NotificationStoreError):
    """The notification can no longer be read from Android."""


@dataclass(frozen=True)
class ImportedTransaction:
    """The journal transaction an import created, as it was written."""

    fingerprint: str
    date: str


@dataclass(frozen=True)
class PendingUndo:
    """An import undo whose journal change has not been matched to the record yet."""

    item_id: int
    fingerprint: str
    journal_id: str


@dataclass(frozen=True)
class CapturedData:
    """How many records still hold notification text or a draft."""

    drafts: int = 0
    samples: int = 0
    saving: int = 0

    def __bool__(self) -> bool:
        return bool(self.drafts or self.samples or self.saving)


@dataclass(frozen=True)
class IncomingNotification:
    app_id: str
    key: str
    posted: int
    version: str
    title: str | None
    body: str | None
    posted_millis: int | None = None

    @property
    def has_text(self) -> bool:
        """Whether anything is left to match or review."""
        return bool((self.title or "").strip() or (self.body or "").strip())


@dataclass(frozen=True)
class Evaluation:
    outcome: Outcome
    rule_name: str | None = None
    draft: dict[str, object] | None = None
    journal_id: str | None = None


@dataclass(frozen=True)
class QueueItem:
    id: int
    app_id: str
    key: str
    posted: int
    posted_millis: int
    first_seen: int
    status: str
    rule_name: str | None
    title: str | None
    body: str | None
    draft: dict[str, object] | None
    changed: bool
    journal_id: str | None
    version: str
    snapshot: str
    review_snapshot: str
    stale_rule: bool
    # How a record that is not a plain first sighting arrived: "reposted" or "recovered".
    origin: str | None = None
    # The record that already held this Android notification key, while it is retained.
    previous_id: int | None = None
    previous_status: str | None = None
    previous_posted: int | None = None
    previous_same_text: bool = False
    # Identical re-posts linked to this record instead of becoming records of their own.
    repost_count: int = 0
    last_repost_millis: int | None = None
    # The target journal's data folder name, if known. It is not part of a snapshot,
    # so renaming a folder never invalidates a review.
    journal_label: str | None = None
    # What closed the notification. None for older records and automatic outcomes.
    decision: str | None = None
    processed_at: int | None = None
    transaction_fingerprint: str | None = None
    transaction_date: str | None = None
    # An import undo that still has to be completed or dropped.
    undoing: bool = False
    # The other install that made the decision, and how many imports installs recorded.
    decided_by: str | None = None
    import_count: int = 0


@dataclass(frozen=True)
class StoredRule:
    id: str
    rule: Rule


class NotificationStore:
    """SQLite state scoped to app-private storage on one device."""

    def __init__(self, path: Path) -> None:
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA secure_delete = ON")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS notification_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                mode TEXT NOT NULL CHECK (mode IN ('off', 'manual', 'background')),
                last_prune INTEGER NOT NULL,
                expired_count INTEGER NOT NULL DEFAULT 0,
                last_checked INTEGER
            );
            INSERT OR IGNORE INTO notification_settings (id, mode, last_prune)
                VALUES (1, 'off', 0);
            CREATE TABLE IF NOT EXISTS notification_apps (
                app_id TEXT PRIMARY KEY,
                selected INTEGER NOT NULL CHECK (selected IN (0, 1)),
                cutoff INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS notification_items (
                id INTEGER PRIMARY KEY,
                app_id TEXT NOT NULL REFERENCES notification_apps(app_id),
                notification_key TEXT NOT NULL,
                posted INTEGER NOT NULL,
                posted_millis INTEGER NOT NULL,
                version TEXT NOT NULL,
                first_seen INTEGER NOT NULL,
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'saving', 'imported', 'skipped',
                               'ignored', 'unmatched', 'uncertain', 'expired', 'cleared')
                ),
                rule_name TEXT,
                rule_revision TEXT,
                title TEXT,
                body TEXT,
                draft TEXT,
                journal_id TEXT,
                editing INTEGER NOT NULL DEFAULT 0 CHECK (editing IN (0, 1)),
                changed INTEGER NOT NULL DEFAULT 0 CHECK (changed IN (0, 1)),
                UNIQUE (app_id, notification_key, posted_millis)
            );
            CREATE INDEX IF NOT EXISTS notification_age
                ON notification_items (first_seen, id);
            CREATE TABLE IF NOT EXISTS notification_rules (
                id TEXT PRIMARY KEY,
                app_id TEXT NOT NULL REFERENCES notification_apps(app_id),
                position INTEGER NOT NULL,
                rule TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS notification_rule_order
                ON notification_rules (app_id, position, id);
            CREATE TABLE IF NOT EXISTS notification_reposts (
                item_id INTEGER NOT NULL
                    REFERENCES notification_items(id) ON DELETE CASCADE,
                posted_millis INTEGER NOT NULL,
                PRIMARY KEY (item_id, posted_millis)
            );
            CREATE INDEX IF NOT EXISTS notification_repost_time
                ON notification_reposts (posted_millis);
            CREATE TABLE IF NOT EXISTS notification_journals (
                journal_id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                seen INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notification_undo (
                item_id INTEGER PRIMARY KEY
                    REFERENCES notification_items(id) ON DELETE CASCADE,
                txn_fp TEXT NOT NULL,
                journal_id TEXT NOT NULL
            );
            """
        )
        with self._transaction():
            columns = {
                row["name"] for row in self._db.execute("PRAGMA table_info(notification_settings)")
            }
            if "last_checked" not in columns:
                self._db.execute(
                    "ALTER TABLE notification_settings ADD COLUMN last_checked INTEGER"
                )
            item_columns = {
                row["name"] for row in self._db.execute("PRAGMA table_info(notification_items)")
            }
            if "rule_revision" not in item_columns:
                self._db.execute("ALTER TABLE notification_items ADD COLUMN rule_revision TEXT")
            if "origin" not in item_columns:
                self._db.execute(
                    "ALTER TABLE notification_items ADD COLUMN origin TEXT "
                    "CHECK (origin IS NULL OR origin IN ('reposted', 'recovered'))"
                )
            if "previous_id" not in item_columns:
                # A real reference: row ids are reused, so a bare number could come to
                # point at an unrelated notification.
                self._db.execute(
                    "ALTER TABLE notification_items ADD COLUMN previous_id INTEGER "
                    "REFERENCES notification_items(id) ON DELETE SET NULL"
                )
            for name, definition in _DECISION_COLUMNS:
                if name not in item_columns:
                    self._db.execute(
                        f"ALTER TABLE notification_items ADD COLUMN {name} {definition}"
                    )
            if "set_aside" in item_columns:
                # An earlier build hid these until another folder was opened.
                self._db.execute(
                    "UPDATE notification_items SET resort = 1, set_aside = NULL "
                    "WHERE set_aside IS NOT NULL"
                )
            # Without it every deleted record scans the table for references to it.
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS notification_previous "
                "ON notification_items (previous_id)"
            )
        # Shared decisions and rules; a local change is recorded there with its write.
        self.replica = Replica(
            self._db, drop_captured=self._drop_captured, app_limit=MAX_SELECTED_APPS
        )

    def close(self) -> None:
        self._db.close()

    def _transaction(self) -> AbstractContextManager[None]:
        return transaction(self._db)

    def set_mode(self, mode: Mode) -> None:
        if mode not in ("off", "manual", "background"):
            raise NotificationStoreError("Invalid monitoring mode.")
        with self._transaction():
            self._db.execute("UPDATE notification_settings SET mode = ? WHERE id = 1", (mode,))

    def mode(self) -> Mode:
        value = self._db.execute("SELECT mode FROM notification_settings WHERE id = 1").fetchone()[
            "mode"
        ]
        if value == "off":
            return "off"
        if value == "manual":
            return "manual"
        if value == "background":
            return "background"
        raise NotificationStoreError("Invalid stored monitoring mode.")

    def last_checked(self) -> int | None:
        value = self._db.execute(
            "SELECT last_checked FROM notification_settings WHERE id = 1"
        ).fetchone()["last_checked"]
        if value is not None and (type(value) is not int or value <= 0):
            raise NotificationStoreError("Invalid last notification check time.")
        return value

    def record_check(
        self,
        now: int,
        selected: tuple[str, ...],
        shown: frozenset[tuple[str, str, int]] | None = None,
    ) -> None:
        """Record a completed explicit check only if its source selection is unchanged.

        `shown` holds the occurrences Android showed for those apps. Without it
        nothing is treated as removed.
        """
        with self._transaction():
            if now <= 0 or self.mode() == "off" or self.selected_apps() != selected:
                raise NotificationStoreError("Notification settings changed during the check.")
            previous = self.last_checked()
            if previous is not None and now < previous:
                raise NotificationStoreError("Device clock moved backwards; review is required.")
            self._db.execute(
                "UPDATE notification_settings SET last_checked = ? WHERE id = 1", (now,)
            )
            if shown is not None:
                self._mark_presence(selected, shown)

    def _mark_presence(self, apps: tuple[str, ...], shown: frozenset[tuple[str, str, int]]) -> None:
        """Note which records of these apps Android still shows, within a transaction."""
        if not apps:
            return
        placeholders = ",".join("?" for _ in apps)
        reposts: dict[int, list[int]] = {}
        for row in self._db.execute(
            "SELECT repost.item_id, repost.posted_millis "
            "FROM notification_reposts AS repost "
            "JOIN notification_items AS item ON item.id = repost.item_id "
            f"WHERE item.app_id IN ({placeholders})",
            apps,
        ):
            reposts.setdefault(row["item_id"], []).append(row["posted_millis"])
        records = self._db.execute(
            "SELECT id, app_id, notification_key, posted_millis, absent "
            f"FROM notification_items WHERE app_id IN ({placeholders})",
            apps,
        ).fetchall()
        changed: list[tuple[int, int]] = []
        for row in records:
            absent = int(
                not any(
                    (row["app_id"], row["notification_key"], millis) in shown
                    for millis in (row["posted_millis"], *reposts.get(row["id"], ()))
                )
            )
            if absent != row["absent"]:
                changed.append((absent, row["id"]))
        self._db.executemany("UPDATE notification_items SET absent = ? WHERE id = ?", changed)

    def set_app_selected(self, app_id: str, selected: bool) -> None:
        self._validate_identity(app_id, "App identity")
        with self._transaction():
            if selected:
                row = self._db.execute(
                    "SELECT selected FROM notification_apps WHERE app_id = ?", (app_id,)
                ).fetchone()
                count = self._db.execute(
                    "SELECT COUNT(*) FROM notification_apps WHERE selected = 1"
                ).fetchone()[0]
                if (row is None or not row["selected"]) and count >= MAX_SELECTED_APPS:
                    raise NotificationStoreError("Selected app capacity is exhausted.")
            self._db.execute(
                """
                INSERT INTO notification_apps (app_id, selected) VALUES (?, ?)
                ON CONFLICT(app_id) DO UPDATE SET selected = excluded.selected
                """,
                (app_id, int(selected)),
            )
            if not selected:
                self._drop_captured(app_id)
            self.replica.apps.record(app_id, selected)

    def _drop_captured(self, app_id: str) -> None:
        """Erase what an unticked app left unsorted or ignored, within a transaction."""
        self._db.execute(
            """
            UPDATE notification_items SET title = NULL, body = NULL, draft = NULL
            WHERE app_id = ? AND status IN ('unmatched', 'ignored', 'uncertain')
            """,
            (app_id,),
        )
        self._retire_textless_samples()

    def selected_apps(self) -> tuple[str, ...]:
        rows = self._db.execute(
            "SELECT app_id FROM notification_apps WHERE selected = 1 ORDER BY app_id"
        ).fetchall()
        return tuple(row["app_id"] for row in rows)

    def rules(self, app_id: str) -> tuple[StoredRule, ...]:
        self._validate_identity(app_id, "App identity")
        rows = self._db.execute(
            "SELECT id, rule FROM notification_rules WHERE app_id = ? ORDER BY position, id",
            (app_id,),
        ).fetchall()
        result: list[StoredRule] = []
        for row in rows:
            rule = decode_rule(row["rule"])
            if rule.app_id != app_id:
                raise NotificationStoreError("Stored rule source does not match its app.")
            result.append(StoredRule(row["id"], rule))
        return tuple(result)

    def rule_names(self, app_id: str) -> frozenset[str]:
        return frozenset(entry.rule.name for entry in self.rules(app_id))

    def rule_revision(self, app_id: str) -> str:
        self._validate_identity(app_id, "App identity")
        rows = self._db.execute(
            "SELECT id, position, rule FROM notification_rules "
            "WHERE app_id = ? ORDER BY position, id",
            (app_id,),
        )
        entries = [(row["id"], row["position"], row["rule"]) for row in rows]
        return hashlib.sha256(json.dumps(entries, ensure_ascii=False).encode("utf-8")).hexdigest()

    def save_rule(
        self,
        rule_id: str,
        rule: Rule,
        *,
        position: int | None = None,
        expected_revision: str | None = None,
    ) -> None:
        self._validate_identity(rule_id, "Rule identity")
        self._validate_identity(rule.app_id, "App identity")
        if rule.enabled and rule.missing_captures():
            raise NotificationStoreError("An enabled rule refers to an undefined capture.")
        encoded = encode_rule(rule)
        # Round-trip through the same strict decoder used for untrusted drafts.
        decode_rule(encoded)
        with self._transaction():
            if (
                expected_revision is not None
                and self.rule_revision(rule.app_id) != expected_revision
            ):
                raise NotificationStoreError("Rules changed; test the rule again.")
            if not self._db.execute(
                "SELECT 1 FROM notification_apps WHERE app_id = ? AND selected = 1",
                (rule.app_id,),
            ).fetchone():
                raise NotificationStoreError("Select the source app before saving its rules.")
            existing = self._db.execute(
                "SELECT app_id FROM notification_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            if existing is not None and existing["app_id"] != rule.app_id:
                raise NotificationStoreError("A rule cannot change its source app.")
            order: list[str] | None = None
            if position is not None:
                order = [
                    row["id"]
                    for row in self._db.execute(
                        "SELECT id FROM notification_rules "
                        "WHERE app_id = ? AND id != ? ORDER BY position, id",
                        (rule.app_id, rule_id),
                    )
                ]
                if type(position) is not int or not 0 <= position <= len(order):
                    raise NotificationStoreError("Rule position is invalid.")
                order.insert(position, rule_id)
            if existing is None:
                count = self._db.execute("SELECT COUNT(*) FROM notification_rules").fetchone()[0]
                if count >= 1000:
                    raise NotificationStoreError("Rule capacity is exhausted.")
                append_position = self._db.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 "
                    "FROM notification_rules WHERE app_id = ?",
                    (rule.app_id,),
                ).fetchone()[0]
                self._db.execute(
                    "INSERT INTO notification_rules (id, app_id, position, rule) "
                    "VALUES (?, ?, ?, ?)",
                    (rule_id, rule.app_id, append_position, encoded),
                )
            else:
                self._db.execute(
                    "UPDATE notification_rules SET rule = ? WHERE id = ?", (encoded, rule_id)
                )
            if order is not None:
                self._db.executemany(
                    "UPDATE notification_rules SET position = ? WHERE id = ? AND app_id = ?",
                    ((index, entry_id, rule.app_id) for index, entry_id in enumerate(order)),
                )
            self.replica.share_rules(rule.app_id)

    def reorder_rules(
        self,
        app_id: str,
        rule_ids: tuple[str, ...],
        *,
        expected_revision: str | None = None,
    ) -> None:
        self._validate_identity(app_id, "App identity")
        with self._transaction():
            if expected_revision is not None and self.rule_revision(app_id) != expected_revision:
                raise NotificationStoreError("Rules changed; refresh and try again.")
            existing = {
                row["id"]
                for row in self._db.execute(
                    "SELECT id FROM notification_rules WHERE app_id = ?", (app_id,)
                )
            }
            if len(rule_ids) != len(existing) or set(rule_ids) != existing:
                raise NotificationStoreError("Rule order must include each source-app rule once.")
            self._db.executemany(
                "UPDATE notification_rules SET position = ? WHERE id = ? AND app_id = ?",
                ((position, rule_id, app_id) for position, rule_id in enumerate(rule_ids)),
            )
            self.replica.share_rules(app_id)

    def delete_rule(self, rule_id: str, *, expected_revision: str | None = None) -> None:
        self._validate_identity(rule_id, "Rule identity")
        with self._transaction():
            row = self._db.execute(
                "SELECT app_id FROM notification_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            if row is None:
                raise NotificationStoreError("Rule is unavailable.")
            if (
                expected_revision is not None
                and self.rule_revision(row["app_id"]) != expected_revision
            ):
                raise NotificationStoreError("Rules changed; review the rule again.")
            if (
                self._db.execute("DELETE FROM notification_rules WHERE id = ?", (rule_id,)).rowcount
                != 1
            ):
                raise NotificationStoreError("Rule is unavailable.")
            self.replica.share_rules(row["app_id"])

    def unmonitored_rules(self) -> tuple[tuple[str, int], ...]:
        """Apps that have rules here but are not selected, such as shared ones."""
        rows = self._db.execute(
            """
            SELECT rule.app_id, COUNT(*) AS total FROM notification_rules AS rule
            JOIN notification_apps AS app ON app.app_id = rule.app_id
            WHERE app.selected = 0 GROUP BY rule.app_id ORDER BY rule.app_id
            """
        )
        return tuple((row["app_id"], row["total"]) for row in rows)

    @staticmethod
    def _validate_identity(value: str, label: str) -> None:
        if not value or len(value) > 1024 or any(ord(char) < 32 for char in value):
            raise NotificationStoreError(f"{label} is invalid.")

    @staticmethod
    def _validate_notification(item: IncomingNotification, now: int) -> None:
        NotificationStore._validate_identity(item.app_id, "App identity")
        NotificationStore._validate_identity(item.key, "Notification identity")
        NotificationStore._validate_identity(item.version, "Notification version")
        if item.posted <= 0 or now <= 0 or item.posted > now + 5 * 60:
            raise NotificationStoreError(
                "Notification time is uncertain; manual review is required."
            )
        if item.posted_millis is not None and (
            item.posted_millis <= 0 or item.posted_millis // 1000 != item.posted
        ):
            raise NotificationStoreError("Notification time is invalid.")
        if any(
            text is not None and len(text) > MAX_NOTIFICATION_LENGTH
            for text in (item.title, item.body)
        ):
            raise NotificationStoreError("Notification content exceeds the supported size.")

    @staticmethod
    def _encode(evaluation: Evaluation) -> str | None:
        if evaluation.outcome not in ("pending", "ignored", "unmatched"):
            raise NotificationStoreError("Invalid notification evaluation.")
        if evaluation.outcome == "pending" and evaluation.draft is None:
            raise NotificationStoreError("A pending notification needs a review draft.")
        if evaluation.outcome != "pending" and evaluation.draft is not None:
            raise NotificationStoreError("Only pending notifications may have a draft.")
        if evaluation.journal_id is not None:
            NotificationStore._validate_journal_id(evaluation.journal_id)
            if evaluation.outcome != "pending":
                raise NotificationStoreError("Only pending notifications can target a journal.")
        if evaluation.rule_name is not None and (
            not evaluation.rule_name.strip() or len(evaluation.rule_name) > 120
        ):
            raise NotificationStoreError("Rule name is invalid.")
        if evaluation.draft is None:
            return None
        try:
            encoded = json.dumps(evaluation.draft, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise NotificationStoreError("The notification draft cannot be stored.") from exc
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise NotificationStoreError("The notification draft exceeds the supported size.")
        return encoded

    @staticmethod
    def _validate_journal_id(journal_id: str) -> None:
        if len(journal_id) != 64 or any(char not in "0123456789abcdef" for char in journal_id):
            raise NotificationStoreError("Journal identity must be a SHA-256 fingerprint.")

    def change_marker(self) -> int:
        """Grow with every row written, so a reader can tell when to recompute.

        Counts this connection only, which is the store's sole writer.
        """
        return self._db.total_changes

    def check_clock(self, now: int) -> None:
        if type(now) is not int or now <= 0:
            raise NotificationStoreError("Invalid current time.")
        settings = self._db.execute(
            "SELECT last_prune FROM notification_settings WHERE id = 1"
        ).fetchone()
        if now < settings["last_prune"]:
            raise NotificationStoreError("Device clock moved backwards; review is required.")

    def _prune(self, now: int) -> None:
        self.check_clock(now)
        self._db.execute("UPDATE notification_settings SET last_prune = ? WHERE id = 1", (now,))
        expired = self._db.execute(
            """
            UPDATE notification_items
            SET status = 'expired', title = NULL, body = NULL, draft = NULL, editing = 0
            WHERE status = 'pending' AND first_seen <= ?
            """,
            (now - PENDING_AGE,),
        ).rowcount
        expired += self._db.execute(
            """
            UPDATE notification_items SET title = NULL, body = NULL, draft = NULL
            WHERE status = 'saving' AND draft IS NOT NULL AND first_seen <= ?
            """,
            (now - PENDING_AGE,),
        ).rowcount
        if expired:
            self._db.execute(
                "UPDATE notification_settings SET expired_count = expired_count + ? WHERE id = 1",
                (expired,),
            )
        self._db.execute(
            """
            UPDATE notification_items SET title = NULL, body = NULL
            WHERE status IN ('ignored', 'unmatched', 'uncertain') AND first_seen <= ?
            """,
            (now - SAMPLE_AGE,),
        )
        self._db.execute(
            """
            UPDATE notification_items SET title = NULL, body = NULL
            WHERE id IN (
                SELECT id FROM notification_items
                WHERE status IN ('ignored', 'unmatched', 'uncertain')
                    AND (title IS NOT NULL OR body IS NOT NULL)
                ORDER BY first_seen DESC, id DESC LIMIT -1 OFFSET ?
            )
            """,
            (MAX_SAMPLES,),
        )
        self._retire_textless_samples()
        old = self._db.execute(
            """
            SELECT id, app_id, posted FROM notification_items
            WHERE status NOT IN ('pending', 'saving') AND first_seen <= ?
                AND id NOT IN (SELECT item_id FROM notification_undo)
            ORDER BY first_seen, id
            """,
            (now - RECORD_AGE,),
        ).fetchall()
        self._forget(old)
        count = self._db.execute("SELECT COUNT(*) FROM notification_items").fetchone()[0]
        extra = max(0, count - MAX_RECORDS)
        if extra:
            excess = self._db.execute(
                """
                SELECT id, app_id, posted FROM notification_items
                WHERE status NOT IN ('pending', 'saving')
                    AND id NOT IN (SELECT item_id FROM notification_undo)
                ORDER BY first_seen, id LIMIT ?
                """,
                (extra,),
            ).fetchall()
            if len(excess) != extra:
                raise NotificationStoreError("Notification history capacity is exhausted.")
            self._forget(excess)
        self._prune_journals(now)

    def _prune_journals(self, now: int) -> None:
        """Drop names no notification needs, and bound the table."""
        self._db.execute(
            """
            DELETE FROM notification_journals
            WHERE seen <= ? AND journal_id NOT IN (
                SELECT journal_id FROM notification_items WHERE journal_id IS NOT NULL
            )
            """,
            (now - PENDING_AGE,),
        )
        self._db.execute(
            """
            DELETE FROM notification_journals WHERE journal_id IN (
                SELECT journal_id FROM notification_journals
                ORDER BY seen DESC, journal_id LIMIT -1 OFFSET ?
            )
            """,
            (MAX_JOURNALS,),
        )

    def remember_journal(self, journal_id: str, label: str, *, now: int) -> None:
        """Keep the data folder name of a journal the user has opened."""
        self._validate_journal_id(journal_id)
        name = folder_label(label)
        if name is None or type(now) is not int or now <= 0:
            raise NotificationStoreError("Journal name is invalid.")
        with self._transaction():
            self._db.execute(
                """
                INSERT INTO notification_journals (journal_id, label, seen) VALUES (?, ?, ?)
                ON CONFLICT(journal_id)
                    DO UPDATE SET label = excluded.label, seen = excluded.seen
                """,
                (journal_id, name, now),
            )

    def _retire_textless_samples(self) -> None:
        """Move samples with nothing left to review to processed."""
        self._db.execute(
            """
            UPDATE notification_items SET status = 'cleared'
            WHERE status IN ('ignored', 'unmatched', 'uncertain')
                AND title IS NULL AND body IS NULL
            """
        )

    def _forget(self, rows: list[sqlite3.Row]) -> None:
        for row in rows:
            reposted = self._db.execute(
                "SELECT MAX(posted_millis) FROM notification_reposts WHERE item_id = ?",
                (row["id"],),
            ).fetchone()[0]
            # A linked occurrence that is still visible must not come back as new.
            latest = row["posted"] if reposted is None else max(row["posted"], reposted // 1000)
            self._db.execute(
                "UPDATE notification_apps SET cutoff = MAX(cutoff, ?) WHERE app_id = ?",
                (latest, row["app_id"]),
            )
            self._db.execute("DELETE FROM notification_items WHERE id = ?", (row["id"],))

    def prune(self, now: int) -> None:
        with self._transaction():
            self._prune(now)

    def intake(
        self,
        item: IncomingNotification,
        *,
        now: int,
        source: Literal["manual", "background"],
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> IntakeResult:
        self._validate_identity(item.app_id, "App identity")
        if source not in ("manual", "background"):
            raise NotificationStoreError("Invalid notification intake source.")
        with self._transaction():
            self._prune(now)
            app = self._db.execute(
                "SELECT selected, cutoff FROM notification_apps WHERE app_id = ?", (item.app_id,)
            ).fetchone()
            if app is None or not app["selected"]:
                return "unselected"
            mode = self._db.execute(
                "SELECT mode FROM notification_settings WHERE id = 1"
            ).fetchone()["mode"]
            if mode == "off" or (source == "background" and mode != "background"):
                return "off"
            self._validate_notification(item, now)
            if not item.has_text:
                # Android adds a textless summary over bundled notifications and
                # re-creates it under one key, which would pile up as possible duplicates.
                return "empty"
            posted_millis = (
                item.posted_millis if item.posted_millis is not None else item.posted * 1000
            )
            old = self._db.execute(
                """
                SELECT * FROM notification_items
                WHERE app_id = ? AND notification_key = ? AND posted_millis = ?
                """,
                (item.app_id, item.key, posted_millis),
            ).fetchone()
            if old is not None:
                return self._update_retained(item, old, now=now, evaluate=evaluate)
            linked = self._linked_repost(item.app_id, item.key, posted_millis)
            if linked is not None:
                if linked["shared_version"] or linked["version"] == item.version:
                    return "duplicate"
                previous = linked
            else:
                if item.posted <= app["cutoff"]:
                    return "too_old"
                found = self.replica.resolve(item.app_id, item.key, frozenset({posted_millis}))
                if found is not None and found[1].closed:
                    # Another install, or an earlier history here, already decided it.
                    self.replica.apply(found[0], found[1], now)
                    return "duplicate"
                previous = self._latest_occurrence(item.app_id, item.key)
            return self._record_occurrence(
                item,
                posted_millis,
                previous,
                linked=linked is not None,
                now=now,
                evaluate=evaluate,
            )

    def _update_retained(
        self,
        item: IncomingNotification,
        old: sqlite3.Row,
        *,
        now: int,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> IntakeResult:
        """Handle another reading of an occurrence that already has its own record."""
        if old["shared_version"]:
            # The first reading here of a notification another install decided.
            self._db.execute(
                "UPDATE notification_items SET version = ?, shared_version = 0 WHERE id = ?",
                (item.version, old["id"]),
            )
            return "duplicate"
        if old["version"] == item.version:
            return "duplicate"
        if old["status"] == "uncertain":
            self._db.execute(
                """
                UPDATE notification_items
                SET version = ?, changed = 1,
                    title = CASE WHEN title IS NOT NULL OR body IS NOT NULL
                                 THEN ? ELSE NULL END,
                    body = CASE WHEN title IS NOT NULL OR body IS NOT NULL
                                THEN ? ELSE NULL END
                WHERE id = ?
                """,
                (item.version, item.title, item.body, old["id"]),
            )
            return "changed"
        if old["status"] in ("saving", "imported", "skipped", "expired", "cleared"):
            self._db.execute(
                "UPDATE notification_items SET version = ?, changed = 1 WHERE id = ?",
                (item.version, old["id"]),
            )
            return "changed"
        if old["status"] == "pending" and old["editing"]:
            self._db.execute("UPDATE notification_items SET changed = 1 WHERE id = ?", (old["id"],))
            return "changed"
        result = evaluate(item)
        draft = self._encode(result)
        rule_revision = self.rule_revision(item.app_id) if result.outcome == "pending" else None
        if (
            old["status"] == "pending"
            and old["journal_id"] is not None
            and old["journal_id"] != result.journal_id
        ):
            self._db.execute("UPDATE notification_items SET changed = 1 WHERE id = ?", (old["id"],))
            return "changed"
        if old["status"] == "pending" and result.outcome != "pending":
            self._db.execute(
                "UPDATE notification_items SET version = ?, changed = 1 WHERE id = ?",
                (item.version, old["id"]),
            )
            return "changed"
        if result.outcome == "pending" and old["status"] != "pending" and self._pending_full():
            return "capacity"
        self._db.execute(
            """
            UPDATE notification_items
            SET version = ?, status = ?, rule_name = ?, title = ?, body = ?, draft = ?,
                journal_id = COALESCE(journal_id, ?), rule_revision = ?, changed = 0,
                resort = 0
            WHERE id = ?
            """,
            (
                item.version,
                result.outcome,
                result.rule_name,
                item.title,
                item.body,
                draft,
                result.journal_id,
                rule_revision,
                old["id"],
            ),
        )
        self._prune(now)
        return "updated"

    def _record_occurrence(
        self,
        item: IncomingNotification,
        posted_millis: int,
        previous: sqlite3.Row | None,
        *,
        linked: bool,
        now: int,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> IntakeResult:
        """Place an occurrence that has no record of its own.

        `previous` is the record already holding this Android key, and `linked` says
        the occurrence is currently attached to it as a re-post. Without removal
        events, a re-post cannot be told from a new notification that reuses the
        key, so no earlier record is ever changed or reopened here.
        """
        # Posted before the newest occurrence seen: a clock change or out of order.
        out_of_order = (
            previous is not None and not linked and posted_millis < previous["latest_millis"]
        )
        # A record known only from another install cannot rule out the same text.
        same_text = previous is not None and bool(
            previous["shared_version"] or previous["version"] == item.version
        )
        previous_id: int | None = None if previous is None else previous["id"]
        if (
            previous is not None
            and same_text
            and not out_of_order
            and previous["status"] in _UNPROCESSED
        ):
            self._link_repost(previous["id"], posted_millis)
            return "reposted"
        result = evaluate(item)
        draft = self._encode(result)
        # An ignored result can never become a transaction, so it needs no warning.
        if (out_of_order or same_text) and result.outcome != "ignored":
            status, rule_name, draft, journal_id = "uncertain", None, None, None
        else:
            status, rule_name, journal_id = result.outcome, result.rule_name, result.journal_id
            if status == "pending" and self._pending_full():
                return "capacity"
        if linked:
            self._db.execute(
                "DELETE FROM notification_reposts WHERE item_id = ? AND posted_millis = ?",
                (previous_id, posted_millis),
            )
        self._insert_item(
            item,
            posted_millis,
            now=now,
            status=status,
            rule_name=rule_name,
            draft=draft,
            journal_id=journal_id,
            origin=None if previous is None else "reposted",
            previous_id=previous_id,
        )
        self._prune(now)
        return "uncertain" if status == "uncertain" else "recorded"

    def _insert_item(
        self,
        item: IncomingNotification,
        posted_millis: int,
        *,
        now: int,
        status: str,
        rule_name: str | None = None,
        draft: str | None = None,
        journal_id: str | None = None,
        origin: str | None = None,
        previous_id: int | None = None,
    ) -> int:
        cursor = self._db.execute(
            """
            INSERT INTO notification_items
            (app_id, notification_key, posted, posted_millis, version, first_seen, status,
             rule_name, title, body, draft, journal_id, rule_revision, origin, previous_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item.app_id,
                item.key,
                item.posted,
                posted_millis,
                item.version,
                now,
                status,
                rule_name,
                item.title,
                item.body,
                draft,
                journal_id,
                self.rule_revision(item.app_id) if status == "pending" else None,
                origin,
                previous_id,
            ),
        )
        if cursor.lastrowid is None:
            raise NotificationStoreError("Could not retain the notification for review.")
        return cursor.lastrowid

    def _pending_full(self) -> bool:
        return self.queue_full()

    def queue_full(self) -> bool:
        return (
            self._db.execute(
                "SELECT COUNT(*) FROM notification_items "
                "WHERE status IN ('pending', 'saving') AND hidden = 0"
            ).fetchone()[0]
            >= MAX_PENDING
        )

    def _linked_repost(self, app_id: str, key: str, posted_millis: int) -> sqlite3.Row | None:
        """The record this occurrence is attached to as an identical re-post."""
        return self._db.execute(
            """
            SELECT item.* FROM notification_reposts AS repost
            JOIN notification_items AS item ON item.id = repost.item_id
            WHERE repost.posted_millis = ? AND item.app_id = ? AND item.notification_key = ?
            """,
            (posted_millis, app_id, key),
        ).fetchone()

    def _latest_occurrence(self, app_id: str, key: str) -> sqlite3.Row | None:
        """The record holding the newest occurrence of an Android notification key."""
        return self._db.execute(
            """
            SELECT item.*, MAX(item.posted_millis, COALESCE(
                    (SELECT MAX(posted_millis) FROM notification_reposts
                     WHERE item_id = item.id), 0)
                ) AS latest_millis
            FROM notification_items AS item
            WHERE item.app_id = ? AND item.notification_key = ?
            ORDER BY latest_millis DESC, item.id DESC LIMIT 1
            """,
            (app_id, key),
        ).fetchone()

    def _link_repost(self, item_id: int, posted_millis: int) -> None:
        self._db.execute(
            "INSERT INTO notification_reposts (item_id, posted_millis) VALUES (?, ?)",
            (item_id, posted_millis),
        )
        # Android shows only the newest occurrence per key, so a dropped one cannot return.
        self._db.execute(
            """
            DELETE FROM notification_reposts
            WHERE item_id = ? AND posted_millis NOT IN (
                SELECT posted_millis FROM notification_reposts
                WHERE item_id = ? ORDER BY posted_millis DESC LIMIT ?
            )
            """,
            (item_id, item_id, MAX_REPOSTS),
        )

    def _is_retained(self, app_id: str, key: str, posted_millis: int) -> bool:
        """Whether an occurrence has its own record or is linked to one."""
        return (
            self._db.execute(
                "SELECT 1 FROM notification_items WHERE app_id = ? "
                "AND notification_key = ? AND posted_millis = ?",
                (app_id, key, posted_millis),
            ).fetchone()
            is not None
            or self._linked_repost(app_id, key, posted_millis) is not None
            or (
                (found := self.replica.resolve(app_id, key, frozenset({posted_millis}))) is not None
                and found[1].closed
            )
        )

    def old_recovery_candidates(
        self, notifications: tuple[IncomingNotification, ...], *, now: int
    ) -> tuple[IncomingNotification, ...]:
        """Find old visible items without evaluating or retaining their contents."""
        if self.mode() == "off":
            raise NotificationStoreError("Enable notification checking before recovery.")
        if len(notifications) > 10_000:
            raise NotificationStoreError("Too many notifications to review.")
        cutoffs = {
            row["app_id"]: row["cutoff"]
            for row in self._db.execute(
                "SELECT app_id, cutoff FROM notification_apps WHERE selected = 1"
            )
        }
        candidates: list[IncomingNotification] = []
        seen: set[tuple[str, str, int]] = set()
        for item in notifications:
            if item.app_id not in cutoffs:
                continue
            self._validate_notification(item, now)
            posted_millis = (
                item.posted_millis if item.posted_millis is not None else item.posted * 1000
            )
            identity = (item.app_id, item.key, posted_millis)
            if identity in seen or item.posted > cutoffs[item.app_id] or not item.has_text:
                continue
            seen.add(identity)
            if not self._is_retained(*identity):
                candidates.append(item)
        return tuple(candidates)

    def recover_old(
        self,
        item: IncomingNotification,
        *,
        now: int,
        confirm_possible_duplicate: bool,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> int:
        """Retain one explicitly selected old notification.

        The acknowledgement covers a notification whose Android key is unseen: the
        current rules sort it at once. A seen key stays a possible duplicate.
        """
        if confirm_possible_duplicate is not True:
            raise NotificationStoreError("Confirm review of a possible duplicate.")
        self._validate_identity(item.app_id, "App identity")
        with self._transaction():
            self._prune(now)
            app = self._db.execute(
                "SELECT selected, cutoff FROM notification_apps WHERE app_id = ?", (item.app_id,)
            ).fetchone()
            if app is None or not app["selected"]:
                raise NotificationStoreError("The notification's source app is not selected.")
            mode = self._db.execute(
                "SELECT mode FROM notification_settings WHERE id = 1"
            ).fetchone()["mode"]
            if mode == "off":
                raise NotificationStoreError("Enable notification checking before recovery.")
            self._validate_notification(item, now)
            if item.posted > app["cutoff"]:
                raise NotificationStoreError("Notification is not outside the replay cutoff.")
            posted_millis = (
                item.posted_millis if item.posted_millis is not None else item.posted * 1000
            )
            if self._is_retained(item.app_id, item.key, posted_millis):
                raise NotificationStoreError("Notification already has a retained record.")
            previous = self._latest_occurrence(item.app_id, item.key)
            if previous is not None:
                item_id = self._insert_item(
                    item,
                    posted_millis,
                    now=now,
                    status="uncertain",
                    origin="recovered",
                    previous_id=previous["id"],
                )
            else:
                result = evaluate(item)
                draft = self._encode(result)
                if result.outcome == "pending" and self._pending_full():
                    raise NotificationCapacityError("Pending notification capacity is exhausted.")
                item_id = self._insert_item(
                    item,
                    posted_millis,
                    now=now,
                    status=result.outcome,
                    rule_name=result.rule_name,
                    draft=draft,
                    journal_id=result.journal_id,
                    origin="recovered",
                )
            self._prune(now)
            return item_id

    def split_repost(
        self,
        item_id: int,
        *,
        repost_millis: int,
        snapshot: str,
        evaluation: Evaluation,
        now: int,
        confirm_possible_duplicate: bool,
    ) -> int:
        """Give the newest linked re-post a record of its own, as previewed."""
        if confirm_possible_duplicate is not True:
            raise NotificationStoreError("Confirm review of a possible duplicate.")
        draft = self._encode(evaluation)
        with self._transaction():
            self.check_clock(now)
            row = self._db.execute(
                "SELECT * FROM notification_items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None or row["status"] not in _UNPROCESSED:
                raise NotificationStoreError("Notification is unavailable.")
            if self._snapshot(row) != snapshot:
                raise NotificationStoreError("Notification changed; preview again.")
            newest = self._db.execute(
                "SELECT MAX(posted_millis) FROM notification_reposts WHERE item_id = ?",
                (item_id,),
            ).fetchone()[0]
            if newest is None or newest != repost_millis:
                raise NotificationStoreError("Notification changed; preview again.")
            if row["app_id"] not in self.selected_apps():
                raise NotificationStoreError("The notification's source app is not selected.")
            if row["title"] is None and row["body"] is None:
                raise NotificationStoreError("The original notification content is unavailable.")
            if evaluation.outcome == "pending" and self._pending_full():
                raise NotificationCapacityError("Pending notification capacity is exhausted.")
            self._db.execute(
                "DELETE FROM notification_reposts WHERE item_id = ? AND posted_millis = ?",
                (item_id, newest),
            )
            return self._insert_item(
                IncomingNotification(
                    row["app_id"],
                    row["notification_key"],
                    newest // 1000,
                    row["version"],
                    row["title"],
                    row["body"],
                ),
                newest,
                now=now,
                status=evaluation.outcome,
                rule_name=evaluation.rule_name,
                draft=draft,
                journal_id=evaluation.journal_id,
                origin="reposted",
                previous_id=item_id,
            )

    @staticmethod
    def _status_filter(statuses: tuple[str, ...]) -> str:
        if not statuses or not set(statuses) <= _STATUSES:
            raise NotificationStoreError("Invalid notification status filter.")
        return ",".join("?" for _ in statuses)

    def needs_setup(self) -> bool:
        """Whether no app is selected and no notification was ever recorded."""
        if self.selected_apps():
            return False
        return not self.count(tuple(sorted(_STATUSES)))

    def count(self, statuses: tuple[str, ...]) -> int:
        placeholders = self._status_filter(statuses)
        return self._db.execute(
            "SELECT COUNT(*) FROM notification_items AS item "
            f"WHERE {_LISTED} AND item.status IN ({placeholders})",
            statuses,
        ).fetchone()[0]

    def items(
        self,
        statuses: tuple[str, ...],
        *,
        limit: int | None = None,
        offset: int = 0,
        newest_first: bool = False,
        app_id: str | None = None,
        with_content: bool = False,
    ) -> tuple[QueueItem, ...]:
        placeholders = self._status_filter(statuses)
        if app_id is not None:
            self._validate_identity(app_id, "App identity")
        if (
            (limit is not None and (type(limit) is not int or not 1 <= limit <= MAX_PENDING))
            or type(offset) is not int
            or offset < 0
            or (offset and limit is None)
            or type(newest_first) is not bool
            or type(with_content) is not bool
        ):
            raise NotificationStoreError("Invalid notification page.")
        order = "DESC" if newest_first else "ASC"
        source = " AND item.app_id = ?" if app_id is not None else ""
        content = " AND (item.title IS NOT NULL OR item.body IS NOT NULL)" if with_content else ""
        paging = " LIMIT ? OFFSET ?" if limit is not None else ""
        parameters: tuple[object, ...] = statuses
        if app_id is not None:
            parameters += (app_id,)
        if limit is not None:
            parameters += (limit, offset)
        rows = self._db.execute(
            "SELECT item.*, previous.status AS previous_status, "
            "previous.posted AS previous_posted, previous.version AS previous_version, "
            "(SELECT COUNT(*) FROM notification_reposts WHERE item_id = item.id) "
            "AS repost_count, "
            "(SELECT MAX(posted_millis) FROM notification_reposts WHERE item_id = item.id) "
            "AS last_repost_millis, journal.label AS journal_label, "
            "EXISTS (SELECT 1 FROM notification_undo WHERE item_id = item.id) AS undoing "
            "FROM notification_items AS item "
            "LEFT JOIN notification_items AS previous ON previous.id = item.previous_id "
            "LEFT JOIN notification_journals AS journal "
            "ON journal.journal_id = item.journal_id "
            f"WHERE {_LISTED} AND item.status IN ({placeholders}){source}{content} "
            f"ORDER BY item.first_seen {order}, item.id {order}{paging}",
            parameters,
        ).fetchall()
        items: list[QueueItem] = []
        revisions: dict[str, str] = {}
        for row in rows:
            try:
                draft = json.loads(row["draft"]) if row["draft"] is not None else None
            except json.JSONDecodeError as exc:
                raise NotificationStoreError("Stored notification draft is invalid.") from exc
            if draft is not None and not isinstance(draft, dict):
                raise NotificationStoreError("Stored notification draft is invalid.")
            stale_rule = False
            if row["status"] == "pending":
                item_app_id: str = row["app_id"]
                if item_app_id not in revisions:
                    revisions[item_app_id] = self.rule_revision(item_app_id)
                stale_rule = row["rule_revision"] != revisions[item_app_id]
            items.append(
                QueueItem(
                    row["id"],
                    row["app_id"],
                    row["notification_key"],
                    row["posted"],
                    row["posted_millis"],
                    row["first_seen"],
                    row["status"],
                    row["rule_name"],
                    row["title"],
                    row["body"],
                    draft,
                    bool(row["changed"]),
                    row["journal_id"],
                    row["version"],
                    self._snapshot(row),
                    self._snapshot(row, include_rules=False),
                    stale_rule,
                    origin=row["origin"],
                    previous_id=row["previous_id"],
                    previous_status=row["previous_status"],
                    previous_posted=row["previous_posted"],
                    previous_same_text=row["previous_version"] == row["version"],
                    repost_count=row["repost_count"],
                    last_repost_millis=row["last_repost_millis"],
                    journal_label=row["journal_label"],
                    decision=row["decision"],
                    processed_at=row["processed_at"],
                    transaction_fingerprint=row["txn_fp"],
                    transaction_date=row["txn_date"],
                    undoing=bool(row["undoing"]),
                    decided_by=row["decided_by"],
                    import_count=row["import_count"],
                )
            )
        return tuple(items)

    def _snapshot(self, row: sqlite3.Row | dict[str, object], *, include_rules: bool = True) -> str:
        fields = (
            row["id"],
            row["app_id"],
            row["notification_key"],
            row["posted"],
            row["posted_millis"],
            row["version"],
            row["first_seen"],
            row["status"],
            row["rule_name"],
            row["rule_revision"],
            row["title"],
            row["body"],
            row["draft"],
            row["journal_id"],
            row["editing"],
            row["changed"],
        )
        if include_rules:
            rules = [
                (entry["id"], entry["position"], entry["rule"])
                for entry in self._db.execute(
                    "SELECT id, position, rule FROM notification_rules "
                    "WHERE app_id = ? ORDER BY position, id",
                    (row["app_id"],),
                )
            ]
            fields += (rules,)
        return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode("utf-8")).hexdigest()

    def apply_evaluation(
        self,
        item_id: int,
        snapshot: str,
        evaluation: Evaluation,
        *,
        overwrite_edits: bool = False,
        confirm_possible_duplicate: bool = False,
    ) -> None:
        """Apply one explicitly reviewed evaluation only to its unchanged source item."""
        with self._transaction():
            self._apply_evaluation(
                item_id,
                snapshot,
                evaluation,
                overwrite_edits=overwrite_edits,
                confirm_possible_duplicate=confirm_possible_duplicate,
            )

    def refresh_stale_suggestions(
        self,
        evaluate: Callable[[str, str | None, str | None], Evaluation],
        *,
        journal_id: str,
        skip_ids: frozenset[int] = frozenset(),
    ) -> int:
        """Re-evaluate pending suggestions written under older rules; return how many changed.

        A suggestion in ``skip_ids``, targeting another journal, or that would stop
        being a suggestion under the current rules is left as it is, still flagged as
        stale. The ``editing`` mark is not a reason to skip: opening a review sets it
        and cancelling leaves it set, so the caller names the reviews still open.
        """
        refreshed = 0
        with self._transaction():
            revisions: dict[str, str] = {}
            rows = self._db.execute(
                """
                SELECT item.id, item.app_id, item.title, item.body, item.rule_revision
                FROM notification_items AS item
                JOIN notification_apps AS app ON app.app_id = item.app_id
                WHERE item.status = 'pending' AND app.selected = 1
                  AND (item.title IS NOT NULL OR item.body IS NOT NULL)
                  AND (item.journal_id IS NULL OR item.journal_id = ?)
                """,
                (journal_id,),
            ).fetchall()
            for row in rows:
                app_id: str = row["app_id"]
                if row["id"] in skip_ids:
                    continue
                if app_id not in revisions:
                    revisions[app_id] = self.rule_revision(app_id)
                if row["rule_revision"] == revisions[app_id]:
                    continue
                result = evaluate(app_id, row["title"], row["body"])
                if result.outcome != "pending":
                    continue
                self._db.execute(
                    """
                    UPDATE notification_items
                    SET rule_name = ?, draft = ?, journal_id = COALESCE(journal_id, ?),
                        rule_revision = ?, editing = 0
                    WHERE id = ?
                    """,
                    (
                        result.rule_name,
                        self._encode(result),
                        result.journal_id,
                        revisions[app_id],
                        row["id"],
                    ),
                )
                refreshed += 1
        return refreshed

    def resort_waiting(
        self,
        evaluate: Callable[[str, str | None, str | None], Evaluation],
        *,
        skip_ids: frozenset[int] = frozenset(),
    ) -> int:
        """Sort the marked waiting notifications again; return how many were sorted.

        A notification in ``skip_ids``, or one that would become a suggestion while
        the queue is full, stays marked for a later pass.
        """
        sorted_again = 0
        with self._transaction():
            rows = self._db.execute(
                "SELECT id, app_id, status, title, body FROM notification_items "
                "WHERE resort = 1 AND status IN ('pending', 'unmatched', 'ignored') "
                "AND (title IS NOT NULL OR body IS NOT NULL)"
            ).fetchall()
            for row in rows:
                if row["id"] in skip_ids:
                    continue
                result = evaluate(row["app_id"], row["title"], row["body"])
                pending = result.outcome == "pending"
                if pending and row["status"] != "pending" and self._pending_full():
                    continue
                self._db.execute(
                    """
                    UPDATE notification_items
                    SET status = ?, rule_name = ?, draft = ?, journal_id = ?, rule_revision = ?,
                        editing = 0, changed = 0, resort = 0
                    WHERE id = ?
                    """,
                    (
                        result.outcome,
                        result.rule_name,
                        self._encode(result),
                        result.journal_id,
                        self.rule_revision(row["app_id"]) if pending else None,
                        row["id"],
                    ),
                )
                sorted_again += 1
        return sorted_again

    def apply_recent_evaluations(
        self, evaluations: tuple[tuple[int, str, Evaluation], ...], *, now: int
    ) -> None:
        """Atomically apply a reviewed batch of unchanged recent samples."""
        if (
            not evaluations
            or len(evaluations) > MAX_SAMPLES
            or len({item_id for item_id, _, _ in evaluations}) != len(evaluations)
            or type(now) is not int
            or now <= 0
        ):
            raise NotificationStoreError("Invalid recent notification preview.")
        with self._transaction():
            self.check_clock(now)
            for item_id, snapshot, evaluation in evaluations:
                self._apply_evaluation(item_id, snapshot, evaluation, recent_now=now)

    def _apply_evaluation(
        self,
        item_id: int,
        snapshot: str,
        evaluation: Evaluation,
        *,
        overwrite_edits: bool = False,
        confirm_possible_duplicate: bool = False,
        recent_now: int | None = None,
    ) -> None:
        if len(snapshot) != 64 or any(char not in "0123456789abcdef" for char in snapshot):
            raise NotificationStoreError("Invalid notification preview.")
        draft = self._encode(evaluation)
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        allowed = (
            ("unmatched", "ignored")
            if recent_now is not None
            else ("pending", "unmatched", "ignored", "uncertain")
        )
        if row is None or row["status"] not in allowed:
            raise NotificationStoreError("Notification is unavailable for re-evaluation.")
        if recent_now is not None and not row["first_seen"] <= recent_now < (
            row["first_seen"] + SAMPLE_AGE
        ):
            raise NotificationStoreError("Recent notification sample has expired.")
        if self._snapshot(row) != snapshot:
            raise NotificationStoreError("Notification changed; preview the rule again.")
        selected = self._db.execute(
            "SELECT selected FROM notification_apps WHERE app_id = ?", (row["app_id"],)
        ).fetchone()
        if selected is None or not selected["selected"]:
            raise NotificationStoreError("The notification's source app is not selected.")
        if row["editing"] and not overwrite_edits:
            raise NotificationStoreError("Confirm replacement of the active transaction draft.")
        if row["status"] == "uncertain" and not confirm_possible_duplicate:
            raise NotificationStoreError("Confirm review of a possible duplicate.")
        if row["title"] is None and row["body"] is None:
            raise NotificationStoreError("The original notification content is unavailable.")
        if (
            evaluation.outcome == "pending"
            and row["journal_id"] is not None
            and row["journal_id"] != evaluation.journal_id
        ):
            raise NotificationJournalMismatch("Draft targets another journal.")
        if evaluation.outcome == "pending" and row["status"] != "pending" and self._pending_full():
            raise NotificationCapacityError("Pending notification capacity is exhausted.")
        self._db.execute(
            """
            UPDATE notification_items
            SET status = ?, rule_name = ?, draft = ?, journal_id = ?, rule_revision = ?,
                editing = 0, changed = 0
            WHERE id = ?
            """,
            (
                evaluation.outcome,
                evaluation.rule_name,
                draft,
                evaluation.journal_id,
                self.rule_revision(row["app_id"]) if evaluation.outcome == "pending" else None,
                item_id,
            ),
        )

    def set_editing(self, item_id: int, editing: bool) -> None:
        with self._transaction():
            updated = self._db.execute(
                "UPDATE notification_items SET editing = ? WHERE id = ? AND status = 'pending'",
                (int(editing), item_id),
            ).rowcount
            if updated != 1:
                raise NotificationStoreError("Pending notification is unavailable.")

    def begin_review(self, item_id: int, snapshot: str, *, journal_id: str) -> QueueItem:
        """Protect the exact candidate presented to the editor.

        An unassigned draft stays unassigned until the user saves it.
        """
        self._validate_journal_id(journal_id)
        with self._transaction():
            row = self._db.execute(
                "SELECT * FROM notification_items WHERE id = ?", (item_id,)
            ).fetchone()
            if (
                row is None
                or row["status"] != "pending"
                or self._snapshot(row, include_rules=False) != snapshot
            ):
                raise NotificationStoreError("Notification changed; review it again.")
            if row["journal_id"] is not None and row["journal_id"] != journal_id:
                raise NotificationJournalMismatch("Draft targets another journal.")
            self._db.execute("UPDATE notification_items SET editing = 1 WHERE id = ?", (item_id,))
            return next(item for item in self.items(("pending",)) if item.id == item_id)

    def bound_review(self, item_id: int, snapshot: str) -> QueueItem | None:
        """The draft as a refused save left it, if binding it was the only change.

        Saving binds an unassigned draft, so the open review's snapshot no longer
        matches. Any other difference still requires a new review.
        """
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        if (
            row is None
            or row["status"] != "pending"
            or self._snapshot({**dict(row), "journal_id": None}, include_rules=False) != snapshot
        ):
            return None
        return next(item for item in self.items(("pending",)) if item.id == item_id)

    def retarget_journal(self, item_id: int, snapshot: str, *, from_id: str, to_id: str) -> None:
        """Move an unchanged suggestion to the journal the user chose; keep its draft."""
        self._validate_journal_id(from_id)
        self._validate_journal_id(to_id)
        with self._transaction():
            row = self._db.execute(
                "SELECT * FROM notification_items WHERE id = ?", (item_id,)
            ).fetchone()
            if (
                row is None
                # An unresolved save can only be checked where it was started.
                or row["status"] != "pending"
                or row["journal_id"] != from_id
                or self._snapshot(row, include_rules=False) != snapshot
            ):
                raise NotificationStoreError("Notification changed; review it again.")
            self._db.execute(
                "UPDATE notification_items SET journal_id = ? WHERE id = ?", (to_id, item_id)
            )

    def begin_import(self, item_id: int, *, journal_id: str, snapshot: str | None = None) -> None:
        """Reserve a draft for saving, binding an unassigned one to that journal."""
        self._validate_journal_id(journal_id)
        with self._transaction():
            row = self._db.execute(
                "SELECT * FROM notification_items WHERE id = ?", (item_id,)
            ).fetchone()
            if snapshot is not None and (
                row is None or self._snapshot(row, include_rules=False) != snapshot
            ):
                raise NotificationStoreError("Notification changed; review it again.")
            if row is None or row["status"] != "pending":
                raise NotificationStoreError("Notification is unavailable.")
            if row["journal_id"] is not None and row["journal_id"] != journal_id:
                raise NotificationJournalMismatch("Draft targets another journal.")
            self._db.execute(
                """
                UPDATE notification_items SET status = 'saving', editing = 0, journal_id = ?
                WHERE id = ?
                """,
                (journal_id, item_id),
            )

    def finish_import(
        self,
        item_id: int,
        *,
        saved: bool,
        journal_id: str | None = None,
        snapshot: str | None = None,
        now: int | None = None,
        rule_id: str | None = None,
        transaction: ImportedTransaction | None = None,
    ) -> None:
        """Resolve a save only after its outcome has been verified."""
        if journal_id is not None:
            self._validate_journal_id(journal_id)
        if transaction is not None:
            self._validate_fingerprint(transaction.fingerprint)
        with self._transaction():
            row = self._db.execute(
                "SELECT * FROM notification_items WHERE id = ? AND status = 'saving'",
                (item_id,),
            ).fetchone()
            if row is None:
                raise NotificationStoreError("There is no unresolved import for this notification.")
            if journal_id is not None and row["journal_id"] != journal_id:
                raise NotificationJournalMismatch("Draft targets another journal.")
            if snapshot is not None and self._snapshot(row, include_rules=False) != snapshot:
                raise NotificationStoreError("Notification changed; review it again.")
            status = "imported" if saved else "pending" if row["draft"] is not None else "cleared"
            updated = self._db.execute(
                """
                UPDATE notification_items SET status = ?,
                    title = CASE WHEN ? THEN NULL ELSE title END,
                    body = CASE WHEN ? THEN NULL ELSE body END,
                    draft = CASE WHEN ? THEN NULL ELSE draft END
                WHERE id = ? AND status = 'saving'
                """,
                (status, saved, saved, saved, item_id),
            ).rowcount
            if updated != 1:
                raise NotificationStoreError("There is no unresolved import for this notification.")
            if saved:
                self._record_decision(
                    item_id, "imported", now=now, rule_id=rule_id, transaction=transaction
                )
                self.replica.share_item(item_id)
            else:
                # Another install may have decided it while the save was unresolved.
                self.replica.reapply(item_id)

    def _record_decision(
        self,
        item_id: int,
        decision: str,
        *,
        now: int | None,
        rule_id: str | None,
        transaction: ImportedTransaction | None = None,
    ) -> None:
        self._db.execute(
            """
            UPDATE notification_items
            SET decision = ?, processed_at = ?, rule_id = ?, txn_fp = ?, txn_date = ?
            WHERE id = ?
            """,
            (
                decision,
                now,
                rule_id,
                None if transaction is None else transaction.fingerprint,
                None if transaction is None else transaction.date,
                item_id,
            ),
        )

    @staticmethod
    def _validate_fingerprint(fingerprint: str) -> None:
        if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
            raise NotificationStoreError("Transaction fingerprint is invalid.")

    def skip(
        self,
        item_id: int,
        *,
        snapshot: str | None = None,
        decision: Dismissal = "skipped",
        now: int | None = None,
        rule_id: str | None = None,
    ) -> None:
        """Move one reviewable notification to processed without writing to a journal."""
        if decision not in _DISMISSALS:
            raise NotificationStoreError("Invalid notification decision.")
        with self._transaction():
            if snapshot is not None:
                row = self._db.execute(
                    "SELECT * FROM notification_items WHERE id = ?", (item_id,)
                ).fetchone()
                if row is None or self._snapshot(row, include_rules=False) != snapshot:
                    raise NotificationStoreError("Notification changed; review it again.")
            updated = self._db.execute(
                """
                UPDATE notification_items
                SET status = 'skipped', title = NULL, body = NULL, draft = NULL, editing = 0
                WHERE id = ? AND status IN ('pending', 'unmatched', 'ignored', 'uncertain')
                """,
                (item_id,),
            ).rowcount
            if updated != 1:
                raise NotificationStoreError("Notification is unavailable.")
            self._record_decision(item_id, decision, now=now, rule_id=rule_id)
            self.replica.share_item(item_id)

    def imports_recorded(self, item_id: int) -> int:
        """How many installs are known to have imported this notification."""
        row = self._db.execute(
            "SELECT import_count FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        return 0 if row is None else row["import_count"]

    def decided_elsewhere(self, item_id: int) -> bool:
        """Whether another install has closed this record, deleted entries included."""
        return (
            self._db.execute(
                "SELECT 1 FROM notification_items WHERE id = ? AND decided_by IS NOT NULL "
                "AND status IN ('imported', 'skipped', 'cleared')",
                (item_id,),
            ).fetchone()
            is not None
        )

    def _processed_record(self, item_id: int, snapshot: str) -> sqlite3.Row:
        """The listed processed record exactly as the user last saw it."""
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ? AND hidden = 0", (item_id,)
        ).fetchone()
        if (
            row is None
            or row["status"] not in _PROCESSED
            or self._snapshot(row, include_rules=False) != snapshot
        ):
            raise NotificationStoreError("Notification changed; review it again.")
        return row

    def hide(self, item_id: int, *, snapshot: str, now: int) -> None:
        """Delete a processed entry, keeping its record so it is never offered again."""
        with self._transaction():
            self.check_clock(now)
            self._processed_record(item_id, snapshot)
            if self._pending_undo(item_id) is not None:
                raise NotificationStoreError("Finish undoing this import first.")
            self._db.execute("UPDATE notification_items SET hidden = 1 WHERE id = ?", (item_id,))
            self.replica.share_item(item_id)

    def check_revertible(self, item_id: int, *, snapshot: str, now: int) -> None:
        """Refuse an undo that could not return the notification; write nothing."""
        self.check_clock(now)
        row = self._processed_record(item_id, snapshot)
        if row["status"] not in ("imported", "skipped"):
            raise NotificationStoreError("There is no decision to undo.")
        if self.mode() == "off" or row["app_id"] not in self.selected_apps():
            raise NotificationStoreError("The notification's source app is not selected.")
        if self._pending_full():
            raise NotificationCapacityError("Pending notification capacity is exhausted.")

    def occurrences(self, item_id: int) -> frozenset[int]:
        """Every post time a record stands for: its own and its linked re-posts."""
        rows = self._db.execute(
            """
            SELECT posted_millis FROM notification_items WHERE id = ?1
            UNION SELECT posted_millis FROM notification_reposts WHERE item_id = ?1
            """,
            (item_id,),
        )
        return frozenset(row["posted_millis"] for row in rows)

    def import_claims(self, fingerprint: str, journal_id: str) -> int:
        """How many imports, deleted entries included, recorded this transaction."""
        local = self._db.execute(
            "SELECT COUNT(*) FROM notification_items "
            "WHERE status = 'imported' AND txn_fp = ? AND journal_id = ?",
            (fingerprint, journal_id),
        ).fetchone()[0]
        return max(local, self.replica.import_claims(journal_id, fingerprint))

    def revert(
        self,
        item_id: int,
        reading: IncomingNotification,
        *,
        snapshot: str,
        now: int,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> str:
        """Return a dismissed notification to Not processed from a live reading."""
        with self._transaction():
            if self._processed_record(item_id, snapshot)["status"] != "skipped":
                raise NotificationStoreError("There is no decision to undo.")
            self.check_revertible(item_id, snapshot=snapshot, now=now)
            return self._return_to_inbox(item_id, reading, now=now, evaluate=evaluate)

    def _return_to_inbox(
        self,
        item_id: int,
        reading: IncomingNotification,
        *,
        now: int,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> str:
        """Replace a processed record with the notification sorted by the current rules.

        The row keeps its identity, so linked re-posts stay linked to it. Nothing about
        the notification was kept, so everything comes from the new reading.
        """
        row = self._db.execute(
            "SELECT * FROM notification_items WHERE id = ?", (item_id,)
        ).fetchone()
        self._validate_notification(reading, now)
        posted_millis = (
            reading.posted_millis if reading.posted_millis is not None else reading.posted * 1000
        )
        if (
            reading.app_id != row["app_id"]
            or reading.key != row["notification_key"]
            or posted_millis not in self.occurrences(item_id)
        ):
            raise NotificationStoreError("Notification changed; review it again.")
        if not reading.has_text:
            raise NotificationGone("The notification no longer has any text.")
        result = evaluate(reading)
        draft = self._encode(result)
        status, rule_name, journal_id = result.outcome, result.rule_name, result.journal_id
        previous = self._db.execute(
            "SELECT version, shared_version, posted_millis FROM notification_items WHERE id = ?",
            (row["previous_id"],),
        ).fetchone()
        # What made it a possible duplicate when it arrived still does.
        if (
            previous is not None
            and result.outcome != "ignored"
            and (
                previous["shared_version"]
                or previous["version"] == reading.version
                or previous["posted_millis"] > row["posted_millis"]
                or row["origin"] == "recovered"
            )
        ):
            status, rule_name, draft, journal_id = "uncertain", None, None, None
        if status == "pending" and self._pending_full():
            raise NotificationCapacityError("Pending notification capacity is exhausted.")
        self._db.execute(
            """
            UPDATE notification_items
            SET status = ?, version = ?, first_seen = ?, rule_name = ?, rule_revision = ?,
                title = ?, body = ?, draft = ?, journal_id = ?, editing = 0, changed = 0,
                decision = NULL, processed_at = NULL, rule_id = NULL, txn_fp = NULL,
                txn_date = NULL, decided_by = NULL, import_count = 0, shared_version = 0,
                resort = 0
            WHERE id = ?
            """,
            (
                status,
                reading.version,
                now,
                rule_name,
                self.rule_revision(reading.app_id) if status == "pending" else None,
                reading.title,
                reading.body,
                draft,
                journal_id,
                item_id,
            ),
        )
        self.replica.share_item(item_id, reverted=True)
        self.replica.reapply(item_id)
        return status

    def _pending_undo(self, item_id: int) -> PendingUndo | None:
        row = self._db.execute(
            "SELECT * FROM notification_undo WHERE item_id = ?", (item_id,)
        ).fetchone()
        if row is None:
            return None
        return PendingUndo(row["item_id"], row["txn_fp"], row["journal_id"])

    def pending_undos(self) -> tuple[PendingUndo, ...]:
        rows = self._db.execute("SELECT item_id FROM notification_undo ORDER BY item_id")
        return tuple(
            undo for row in rows.fetchall() if (undo := self._pending_undo(row["item_id"]))
        )

    def begin_undo(self, item_id: int, *, snapshot: str, journal_id: str, now: int) -> None:
        """Remember an import undo before the journal changes, so it survives a crash."""
        self._validate_journal_id(journal_id)
        with self._transaction():
            self.check_revertible(item_id, snapshot=snapshot, now=now)
            row = self._processed_record(item_id, snapshot)
            if row["status"] != "imported" or row["txn_fp"] is None:
                raise NotificationStoreError("There is no recorded transaction to undo.")
            if row["journal_id"] != journal_id:
                raise NotificationJournalMismatch("Import targets another journal.")
            if self._pending_undo(item_id) is not None:
                raise NotificationStoreError("Finish undoing this import first.")
            self._db.execute(
                "INSERT INTO notification_undo (item_id, txn_fp, journal_id) VALUES (?, ?, ?)",
                (item_id, row["txn_fp"], journal_id),
            )

    def cancel_undo(self, item_id: int) -> None:
        """Forget an undo whose transaction is verifiably still in the journal."""
        with self._transaction():
            self._db.execute("DELETE FROM notification_undo WHERE item_id = ?", (item_id,))

    def finish_undo(
        self,
        item_id: int,
        reading: IncomingNotification | None,
        *,
        now: int,
        evaluate: Callable[[IncomingNotification], Evaluation],
    ) -> str:
        """Settle the record once its transaction is verifiably gone.

        Without a reading the record can only be closed as no longer imported: its
        notification left Android while the undo was unfinished.
        """
        with self._transaction():
            self.check_clock(now)
            if self._pending_undo(item_id) is None:
                raise NotificationStoreError("There is no unfinished undo.")
            self._db.execute("DELETE FROM notification_undo WHERE item_id = ?", (item_id,))
            if reading is not None:
                return self._return_to_inbox(item_id, reading, now=now, evaluate=evaluate)
            # The record stays, so the notification is not offered again by itself.
            self._db.execute(
                """
                UPDATE notification_items
                SET status = 'cleared', decision = NULL, processed_at = ?, txn_fp = NULL,
                    txn_date = NULL, import_count = 0
                WHERE id = ?
                """,
                (now, item_id),
            )
            self.replica.share_item(item_id)
            return "cleared"

    def captured_data(self, app_id: str | None = None) -> CapturedData:
        """What deleting captured data would remove, for one app or for all of them."""
        counts = {
            row["status"]: row["total"]
            for row in self._db.execute(
                """
                SELECT status, COUNT(*) AS total FROM notification_items
                WHERE (title IS NOT NULL OR body IS NOT NULL OR draft IS NOT NULL)
                    AND (?1 IS NULL OR app_id = ?1)
                GROUP BY status
                """,
                (app_id,),
            )
        }
        return CapturedData(
            drafts=counts.get("pending", 0),
            samples=sum(counts.get(status, 0) for status in ("ignored", "unmatched", "uncertain")),
            saving=counts.get("saving", 0),
        )

    def clear_captured(self, app_id: str | None = None) -> None:
        """Erase text and drafts, keeping the records that suppress duplicates."""
        with self._transaction():
            self._db.execute(
                """
                UPDATE notification_items
                SET status = CASE WHEN status = 'pending' THEN 'cleared' ELSE status END,
                    title = NULL, body = NULL, draft = NULL, editing = 0
                WHERE ?1 IS NULL OR app_id = ?1
                """,
                (app_id,),
            )
            self._retire_textless_samples()

    def reset_history(self, now: int) -> None:
        with self._transaction():
            self._prune(now)
            if self._db.execute(
                "SELECT 1 FROM notification_items WHERE status = 'saving' LIMIT 1"
            ).fetchone():
                raise NotificationStoreError("Resolve uncertain imports before resetting history.")
            if self.pending_undos():
                raise NotificationStoreError("Finish undoing imports before resetting history.")
            self._db.execute("DELETE FROM notification_items")
            self._db.execute("UPDATE notification_apps SET cutoff = MAX(cutoff, ?)", (now,))
            self._db.execute("UPDATE notification_settings SET expired_count = 0 WHERE id = 1")

    def expired_count(self) -> int:
        return self._db.execute(
            "SELECT expired_count FROM notification_settings WHERE id = 1"
        ).fetchone()[0]

    def acknowledge_expired(self, expected_count: int) -> None:
        with self._transaction():
            if type(expected_count) is not int or expected_count <= 0:
                raise NotificationStoreError("Invalid expired notification count.")
            updated = self._db.execute(
                "UPDATE notification_settings SET expired_count = 0 "
                "WHERE id = 1 AND expired_count = ?",
                (expected_count,),
            ).rowcount
            if updated != 1:
                raise NotificationStoreError("Expired notification count changed; review it again.")
