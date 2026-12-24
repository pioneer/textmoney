"""Delete and undo of processed notifications: the journal only loses what it gained."""

import asyncio
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_import import save_reviewed_notification
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
    QueueItem,
)
from app.infrastructure.notification_undo import (
    UndoIncomplete,
    UndoRefused,
    prepare_import_undo,
    settle_undos,
    undo_dismissal,
    undo_import,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationBridgeError,
    NotificationReading,
)
from app.journal import FILENAME, Journal
from app.storage import WriteError
from app.ui.notification_inbox import NotificationInbox

NOW = 1_000
TODAY = date(2026, 11, 23)
READING = IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR", 100_000)


def _now() -> int:
    return NOW


def _suggest(_: IncomingNotification) -> Evaluation:
    return Evaluation("pending", "Purchases", {"amount": "5", "currency": "EUR"})


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NotificationStore]:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as database:
        database.set_mode("manual")
        database.set_app_selected("bank.app", True)
        database.intake(READING, now=NOW, source="manual", evaluate=_suggest)
        yield database


def _bridge(*readings: IncomingNotification) -> MagicMock:
    bridge = MagicMock(spec=AndroidNotifications)
    bridge.read = AsyncMock(return_value=NotificationReading(readings))
    return bridge


async def _journal(tmp_path: Path) -> Journal:
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
    await journal.load()
    await journal.create_account("Card", "Card", "EUR", "100", opened=date(2020, 1, 1))
    await journal.create_category("Food", "Food", opened=date(2020, 1, 1))
    return journal


async def _purchase(journal: Journal) -> str | None:
    # A fixed time, so that a second purchase is identical to the first.
    return await journal.add_expense(
        "Assets:Card",
        "Expenses:Food",
        "5",
        "Example Shop",
        TODAY.isoformat(),
        timestamp="2026-11-23T10:00:00+00:00",
    )


def _processed(store: NotificationStore) -> QueueItem:
    return store.items(("imported", "skipped", "cleared"))[0]


@pytest.fixture(autouse=True)
def android_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("notification_import", "notification_undo"):
        monkeypatch.setattr(
            f"app.infrastructure.{module}.journal_identity", lambda journal: "a" * 64
        )


async def _imported(store: NotificationStore, tmp_path: Path) -> tuple[Journal, str]:
    journal = await _journal(tmp_path)
    before = journal.source
    item = store.items(("pending",))[0]
    await save_reviewed_notification(
        store,
        item.id,
        journal,
        lambda: _purchase(journal),
        snapshot=item.review_snapshot,
        now=_now,
    )
    return journal, before


def test_fingerprint_ignores_layout_but_not_content() -> None:
    codec = JournalCodec(today=lambda: TODAY)
    entry = '2026-01-01 * "Example Shop" "Food"\n  Assets:Card  -5 EUR\n  Expenses:Food  5 EUR\n'

    def fingerprint(source: str) -> str:
        return next(iter(codec.fingerprints(source)))

    original = fingerprint(entry)
    assert fingerprint("; heading\n" + entry.replace("  ", "      ")) == original
    assert fingerprint(entry.replace("\n", "\r\n")) == original
    assert fingerprint(entry.replace("-5 EUR", "-6 EUR").replace("  5 EUR", "  6 EUR")) != original
    assert fingerprint(entry + "  ; note\n") != original
    appended = codec.appended_transaction(entry, entry + "\n" + entry)
    assert appended == (original, date(2026, 1, 1))
    assert codec.appended_transaction(entry, entry.replace("Food", "Fuel") + entry) is None
    assert codec.appended_transaction(entry, entry + "\n" + entry + "\n" + entry) is None


def test_undo_import_removes_that_transaction_and_returns_the_notification(
    store: NotificationStore, tmp_path: Path
) -> None:
    async def scenario() -> None:
        journal, before = await _imported(store, tmp_path)
        item = _processed(store)
        assert item.status == "imported" and item.decision == "imported"
        assert item.transaction_fingerprint is not None and item.body is None
        bridge = _bridge(READING)
        plan = await prepare_import_undo(store, bridge, item, journal, now=_now)
        status, backup = await undo_import(store, bridge, plan, journal, now=_now)

        # Sorted by the current rules, of which there are none here.
        assert status == "unmatched" and backup
        assert journal.source.strip() == before.strip()
        returned = store.items(("unmatched",))[0]
        assert returned.body == "Paid 5 EUR" and returned.decision is None
        assert returned.transaction_fingerprint is None and not store.pending_undos()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("edited", "missing"),
        ("repeated", "ambiguous"),
        ("gone", "gone"),
        ("access", "access"),
        ("unselected", "unselected"),
        ("legacy", "legacy"),
    ],
)
def test_refused_import_undo_changes_nothing(
    store: NotificationStore, tmp_path: Path, case: str, reason: str
) -> None:
    async def scenario() -> None:
        journal, _ = await _imported(store, tmp_path)
        bridge = _bridge(READING)
        if case == "edited":
            path = tmp_path / FILENAME
            path.write_text(path.read_text().replace("Example Shop", "Corner Shop"))
        elif case == "repeated":
            await _purchase(journal)
        elif case == "gone":
            bridge = _bridge()
        elif case == "access":
            bridge.read.side_effect = NotificationBridgeError("listener_unavailable")
        elif case == "unselected":
            store.set_app_selected("bank.app", False)
        elif case == "legacy":
            store._db.execute("UPDATE notification_items SET txn_fp = NULL")
        item = _processed(store)
        on_disk = (tmp_path / FILENAME).read_bytes()

        with pytest.raises(UndoRefused) as refused:
            await prepare_import_undo(store, bridge, item, journal, now=_now)

        assert refused.value.reason == reason
        assert (tmp_path / FILENAME).read_bytes() == on_disk
        assert _processed(store) == item and not store.pending_undos()

    asyncio.run(scenario())


def test_journal_changed_after_confirmation_is_refused(
    store: NotificationStore, tmp_path: Path
) -> None:
    async def scenario() -> None:
        journal, _ = await _imported(store, tmp_path)
        bridge = _bridge(READING)
        plan = await prepare_import_undo(store, bridge, _processed(store), journal, now=_now)
        await _purchase(journal)
        source = journal.source

        with pytest.raises(UndoRefused) as refused:
            await undo_import(store, bridge, plan, journal, now=_now)

        assert refused.value.reason == "conflict" and journal.source == source
        assert not store.pending_undos()

    asyncio.run(scenario())


@pytest.mark.parametrize("removed", [True, False])
def test_uncertain_removal_is_settled_from_the_journal(
    store: NotificationStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, removed: bool
) -> None:
    async def scenario() -> None:
        journal, _ = await _imported(store, tmp_path)
        bridge = _bridge(READING)
        plan = await prepare_import_undo(store, bridge, _processed(store), journal, now=_now)
        delete = journal.delete_fingerprinted

        async def interrupted(fingerprint: str, source: str) -> str | None:
            if removed:
                await delete(fingerprint, source)
            journal.ready = journal.storage.loaded = False
            raise WriteError("interrupted", committed=None)

        monkeypatch.setattr(journal, "delete_fingerprinted", interrupted)
        with pytest.raises(UndoIncomplete):
            await undo_import(store, bridge, plan, journal, now=_now)
        assert _processed(store).undoing
        assert await settle_undos(store, bridge, journal, now=_now) == ()

        await journal.load()
        source = journal.source
        settled = await settle_undos(store, bridge, journal, now=_now)

        assert [entry.result for entry in settled] == ["returned" if removed else "kept"]
        assert journal.source == source and not store.pending_undos()
        assert store.count(("unmatched",)) == int(removed)
        assert store.count(("imported",)) == int(not removed)

    asyncio.run(scenario())


def test_undo_of_a_skip_reads_the_notification_again(store: NotificationStore) -> None:
    store.skip(store.items(("pending",))[0].id, decision="accepted", now=NOW)
    item = _processed(store)
    other = IncomingNotification("bank.app", "other", 100, "v1", "Bank", "Other", 100_000)

    async def undo(bridge: MagicMock) -> str:
        return await undo_dismissal(store, bridge, item, None, now=_now, today=lambda: TODAY)

    with pytest.raises(UndoRefused, match="gone"):
        asyncio.run(undo(_bridge(other)))
    assert _processed(store) == item

    asyncio.run(undo(_bridge(other, READING)))

    # Only the undone notification is recorded from that read.
    assert [entry.key for entry in store.items(("unmatched", "pending"))] == ["key"]
    assert store.count(("skipped",)) == 0


def test_deleted_entry_is_never_offered_again(store: NotificationStore) -> None:
    store.skip(store.items(("pending",))[0].id, now=NOW)
    item = _processed(store)

    store.hide(item.id, snapshot=item.review_snapshot, now=NOW)

    assert store.count(("skipped",)) == 0 and not store.items(("skipped",))
    assert store.intake(READING, now=NOW, source="manual", evaluate=_suggest) == "duplicate"
    # Retention forgets the record but keeps the notification behind the cutoff.
    later = NOW + 91 * 24 * 60 * 60
    store.prune(later)
    assert store.intake(READING, now=later, source="manual", evaluate=_suggest) == "too_old"


def test_store_from_before_decisions_were_recorded_keeps_its_records(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite"
    with closing(NotificationStore(path)) as database:
        database.set_mode("manual")
        database.set_app_selected("bank.app", True)
        database.intake(READING, now=NOW, source="manual", evaluate=_suggest)
        database.skip(database.items(("pending",))[0].id)
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("DROP TABLE notification_undo")
        for column in ("decision", "processed_at", "rule_id", "txn_fp", "txn_date", "hidden"):
            raw.execute(f"ALTER TABLE notification_items DROP COLUMN {column}")

    with closing(NotificationStore(path)) as database:
        item = database.items(("skipped",))[0]
        assert item.key == "key" and item.decision is None
        database.hide(item.id, snapshot=item.review_snapshot, now=NOW)


def test_unfinished_undo_is_settled_after_its_notification_leaves_android(
    store: NotificationStore, tmp_path: Path
) -> None:
    async def scenario() -> None:
        journal, _ = await _imported(store, tmp_path)
        item = _processed(store)
        identity = "a" * 64
        store.begin_undo(item.id, snapshot=item.review_snapshot, journal_id=identity, now=NOW)
        plan = item.transaction_fingerprint
        assert plan is not None
        await journal.delete_fingerprinted(plan, journal.source)
        store.record_check(NOW, store.selected_apps(), frozenset())
        assert _processed(store).undoing

        settled = await settle_undos(store, _bridge(), journal, now=_now)

        assert [entry.result for entry in settled] == ["closed"]
        # With the undo finished, the absent entry leaves the list like any other.
        assert not store.pending_undos() and store.count(("imported", "cleared")) == 0

    asyncio.run(scenario())


def test_inbox_indexes_the_journal_before_processed_is_opened(
    store: NotificationStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart the amount and category line must not wait for the first visit."""
    monkeypatch.setattr("app.ui.notification_inbox.open_identity", lambda journal: "a" * 64)

    async def scenario() -> None:
        journal, _ = await _imported(store, tmp_path)
        # A fresh start: the journal is loaded but nothing has indexed it yet.
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
        await journal.load()
        assert journal.known_fingerprints() is None
        page = MagicMock()
        page.run_task = lambda task, *args: asyncio.ensure_future(task(*args))
        inbox = NotificationInbox(
            lambda key, **values: key,
            _bridge(),
            store,
            page=page,
            journal=lambda: journal,
            on_review=MagicMock(),
            on_rules=MagicMock(),
            on_recovery=MagicMock(),
            on_apply_rules=MagicMock(),
            on_split=MagicMock(),
            on_settings=MagicMock(),
            on_changed=MagicMock(),
            minimum_check_seconds=0,
            now=_now,
            today=lambda: TODAY,
        )
        inbox.warm_index()
        for _ in range(100):
            if journal.known_fingerprints() is not None:
                break
            await asyncio.sleep(0.01)
        assert journal.known_fingerprints() is not None
        # Processed now names the transaction at once, without starting another index.
        page.run_task = MagicMock()
        lines = inbox._import_lines(journal)
        assert [(line.found, line.text) for line in lines.values()] == [
            (True, "−5.00 EUR · Expense")
        ]
        page.run_task.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "other",
    ["", '2026-01-02 * "Earlier"\n  Assets:Card  -1 EUR\n  Expenses:Food  1 EUR\n'],
    ids=["empty file", "file with an entry"],
)
def test_an_import_into_an_included_file_can_be_undone(
    store: NotificationStore, tmp_path: Path, other: str
) -> None:
    async def scenario() -> None:
        journal = await _journal(tmp_path)
        (tmp_path / "other.beancount").write_text(other)
        main = (tmp_path / FILENAME).read_text() + 'include "other.beancount"\n'
        (tmp_path / FILENAME).write_text(main)
        await journal.load()
        item = store.items(("pending",))[0]
        await save_reviewed_notification(
            store,
            item.id,
            journal,
            lambda: journal.add_expense(
                "Assets:Card",
                "Expenses:Food",
                "5",
                "Example Shop",
                "2026-11-23",
                "Food",
                "2026-11-23T12:00:00+00:00",
                into="other.beancount",
            ),
            snapshot=item.review_snapshot,
            now=_now,
        )
        assert '"Example Shop"' in (tmp_path / "other.beancount").read_text()
        processed = _processed(store)
        assert processed.transaction_fingerprint is not None
        bridge = _bridge(READING)
        plan = await prepare_import_undo(store, bridge, processed, journal, now=_now)
        _, backup = await undo_import(store, bridge, plan, journal, now=_now)
        assert backup
        assert (tmp_path / "other.beancount").read_text().strip() == other.strip()
        assert (tmp_path / FILENAME).read_text() == main

    asyncio.run(scenario())
