"""Two installs, separate databases, one disposable data folder."""

import asyncio
import itertools
import json
import shutil
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from finance_saf import FinanceSaf

from app.domain.ledger import Ledger
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.domain.notification_sharing import (
    CONFLICT_PREFIX,
    MAX_DOCUMENT,
    ImportRecord,
    Outcome,
    RuleEntry,
    Stamp,
    decode_document,
    merge_outcome,
    merge_rule,
    phone_key,
)
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_import import (
    NotificationProcessedElsewhere,
    SharedHistoryIncomplete,
    dismiss_notification,
    resort_waiting_notifications,
    rules_evaluator,
    save_reviewed_notification,
)
from app.infrastructure.notification_share_files import (
    DIRECTORY,
    FILE_NAME,
    MAX_FILES,
    AndroidSharingFiles,
    DesktopSharingFiles,
)
from app.infrastructure.notification_store import (
    Dismissal,
    IncomingNotification,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.infrastructure.notification_undo import (
    UndoRefused,
    prepare_import_undo,
    settle_undos,
    undo_dismissal,
    undo_import,
)
from app.infrastructure.notifications_android import AndroidNotifications, NotificationReading
from app.journal import FILENAME, Journal
from app.notification_sharing import NotificationSharing
from app.storage import StorageError

APP = "bank.app"
SCOPE = "a" * 64
NOW = 10_000_000
PHONE = "f" * 16
TODAY = date(2026, 11, 23)
DAY = 24 * 60 * 60


def _reading(
    key: str = "key", body: str = "Paid 5 EUR", posted: int = NOW - 100
) -> IncomingNotification:
    return IncomingNotification(APP, key, posted, f"v:{body}", "Bank", body, posted * 1000)


def _rule(name: str, text: str = "Paid", *, enabled: bool = True) -> Rule:
    return Rule(name, APP, "ignore", body=Pattern.parse(f"{text} {{rest}}"), enabled=enabled)


@dataclass
class Install:
    store: NotificationStore
    sharing: NotificationSharing
    folder: Path
    clock: list[int]

    def check(self, *readings: IncomingNotification, scope: str | None = None) -> list[str]:
        evaluate = rules_evaluator(self.store, None, today=TODAY, journal_id=scope or SCOPE)
        return [
            self.store.intake(item, now=self.clock[0], source="manual", evaluate=evaluate)
            for item in readings
        ]

    def sync(self):
        return asyncio.run(self.sharing.sync())

    def resort(self, scope: str = SCOPE, *, skip_ids: frozenset[int] = frozenset()) -> int:
        return resort_waiting_notifications(
            self.store, None, today=TODAY, journal_id=scope, skip_ids=skip_ids
        )

    def attach(self, folder: Path, scope: str = SCOPE) -> None:
        folder.mkdir(exist_ok=True)
        self.folder = folder
        self.sharing.attach(scope, DesktopSharingFiles(DesktopFolder(str(folder), FILENAME)))

    def items(self, *statuses: str) -> tuple[QueueItem, ...]:
        return self.store.items(statuses or ("pending", "unmatched", "ignored", "uncertain"))

    def processed(self) -> tuple[QueueItem, ...]:
        return self.items("imported", "skipped", "cleared", "expired")

    def names(self) -> list[str]:
        return [entry.rule.name for entry in self.store.rules(APP)]

    def skip(self, decision: Dismissal = "skipped") -> QueueItem:
        item = self.items()[0]
        dismiss_notification(self.store, item, decision, now=self.clock[0])
        return item

    def combine(self) -> None:
        asyncio.run(self.sharing.combine(self.sharing.combine_plan().token))


@pytest.fixture
def clock() -> list[int]:
    return [NOW]


@pytest.fixture
def installs(tmp_path: Path, clock: list[int]) -> Iterator[tuple[Install, Install]]:
    created: list[Install] = []
    for name, label in (("a", "TextMoney"), ("b", "TextMoney Dev")):
        store = NotificationStore(tmp_path / f"{name}.sqlite")
        store.replica.set_label(label)
        store.replica.clock = lambda: clock[0]
        store.set_mode("manual")
        store.set_app_selected(APP, True)
        install = Install(
            store,
            NotificationSharing(store, phone=PHONE, now=lambda: clock[0]),
            tmp_path / "data",
            clock,
        )
        install.attach(tmp_path / "data")
        created.append(install)
    yield created[0], created[1]
    for install in created:
        install.store.close()


@pytest.fixture(autouse=True)
def android_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("notification_import", "notification_undo"):
        monkeypatch.setattr(f"app.infrastructure.{module}.journal_identity", lambda journal: SCOPE)


def _shared_files(install: Install) -> list[Path]:
    directory = install.folder / DIRECTORY
    return sorted(directory.glob("*.json")) if directory.exists() else []


def _own_files(install: Install) -> list[Path]:
    identity = install.store.replica.install_id
    return [path for path in _shared_files(install) if f"-{identity}-" in path.name]


def _name(install: str = "f" * 16, *, phone: str = PHONE) -> str:
    return f"{phone}-{install}-00000001.json"


def _share(first: Install, second: Install) -> None:
    for install in (first, second):
        install.sync()


@pytest.mark.parametrize("decision", ["accepted", "skipped", "entered"])
def test_decision_closes_the_other_installs_card_without_sharing_text(
    installs: tuple[Install, Install], decision: Dismissal
) -> None:
    a, b = installs
    _share(a, b)
    a.check(_reading())
    b.check(_reading())
    a.skip(decision)
    a.sync()
    b.sync()

    assert not b.items()
    [entry] = b.processed()
    assert entry.decision == decision and entry.decided_by == "TextMoney"
    assert entry.title is None and entry.body is None and entry.draft is None
    assert a.processed()[0].decided_by is None
    for path in _shared_files(a):
        data = path.read_text()
        assert "Paid 5 EUR" not in data and "v:Paid" not in data and '"Bank"' not in data


def test_decision_made_before_the_other_install_ever_read_it_is_never_offered(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.check(_reading())
    a.sync()
    a.skip()
    a.sync()
    b.sync()

    assert b.check(_reading()) == ["duplicate"] and not b.items()
    # The first reading adopts the content version instead of calling it changed.
    assert b.check(_reading()) == ["duplicate"]
    assert not b.processed()[0].changed


def test_new_post_under_a_key_known_only_from_the_other_install_needs_review(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.check(_reading())
    a.sync()
    a.skip()
    a.sync()
    b.sync()

    assert b.check(_reading(posted=NOW - 50)) == ["uncertain"]


def test_linked_repost_is_covered_by_the_decision(installs: tuple[Install, Install]) -> None:
    a, b = installs
    a.check(_reading(), _reading(posted=NOW - 50))
    a.sync()
    a.skip()
    a.sync()
    b.check(_reading(posted=NOW - 50))
    b.sync()

    assert not b.items() and len(b.processed()) == 1


def test_delete_stays_deleted_through_rereads_restarts_and_late_files(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, b = installs
    a.check(_reading())
    a.sync()
    b.sync()
    a.skip()
    a.sync()
    [before_delete] = _own_files(a)
    late = (before_delete.name, before_delete.read_bytes())
    b.sync()
    item = b.processed()[0]
    b.store.hide(item.id, snapshot=item.review_snapshot, now=NOW)
    b.sync()
    a.sync()

    assert not a.processed() and not b.processed()
    # A copy from before the deletion arrives again.
    (a.folder / DIRECTORY / late[0]).write_bytes(late[1])
    _share(a, b)
    for install in (a, b):
        assert install.check(_reading()) == ["duplicate"]
        assert not install.items() and not install.processed()
    reopened = NotificationStore(tmp_path / "a.sqlite")
    assert not reopened.items(("skipped", "pending"))
    reopened.close()
    # Even without any local record, the shared deletion keeps it away.
    a.store._db.execute("DELETE FROM notification_items")
    assert a.check(_reading()) == ["duplicate"] and not a.items() and not a.processed()


def test_retention_leaves_a_cutoff_so_old_decisions_do_not_return(
    installs: tuple[Install, Install], clock: list[int], tmp_path: Path
) -> None:
    a, b = installs
    reading = _reading()
    a.check(reading)
    a.sync()
    a.skip()
    a.sync()
    clock[0] = NOW + 91 * DAY
    a.store.prune(clock[0])
    a.sync()
    [published] = _shared_files(a)
    assert not decode_document(published.read_bytes()).state.outcomes

    b.sync()
    assert b.check(reading) == ["too_old"] and not b.items()


def test_undo_in_the_other_install_returns_the_notification_in_both(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _share(a, b)
    a.check(_reading())
    a.skip("accepted")
    a.sync()
    b.sync()
    item = b.processed()[0]
    bridge = _bridge(_reading())

    asyncio.run(
        undo_dismissal(
            b.store, bridge, item, None, now=lambda: NOW, today=lambda: TODAY, sharing=b.sharing
        )
    )
    b.sync()
    a.sync()

    assert [entry.body for entry in b.items()] == ["Paid 5 EUR"]
    assert not a.processed()
    assert a.check(_reading()) == ["recorded"] and a.items()
    # A new decision replaces the undo everywhere.
    a.skip()
    a.sync()
    b.sync()
    assert not b.items() and b.processed()[0].decision == "skipped"


def _bridge(*readings: IncomingNotification) -> MagicMock:
    bridge = MagicMock(spec=AndroidNotifications)
    bridge.read = AsyncMock(return_value=NotificationReading(readings))
    return bridge


async def _journal(folder: Path) -> Journal:
    journal = Journal(DesktopFolder(str(folder), FILENAME), today=lambda: TODAY)
    await journal.load()
    if not journal.ledger.accounts:
        await journal.create_account("Card", "Card", "EUR", "100", opened=date(2020, 1, 1))
        await journal.create_category("Food", "Food", opened=date(2020, 1, 1))
    return journal


async def _purchase(journal: Journal, payee: str = "Example Shop") -> str | None:
    return await journal.add_expense(
        "Assets:Card",
        "Expenses:Food",
        "5",
        payee,
        TODAY.isoformat(),
        timestamp="2026-11-23T10:00:00+00:00",
    )


def _suggesting() -> Rule:
    return Rule(
        "Purchases",
        APP,
        "suggest",
        body=Pattern.parse("Paid {rest}"),
        enabled=True,
        mapping=TransactionMapping(kind=Value("expense")),
    )


async def _import(
    install: Install, journal: Journal, *, acknowledged: bool = False, payee: str = "Example Shop"
) -> None:
    item = install.items("pending")[0]
    await save_reviewed_notification(
        install.store,
        item.id,
        journal,
        lambda: _purchase(journal, payee),
        snapshot=item.review_snapshot,
        now=lambda: NOW,
        sharing=install.sharing,
        acknowledged_incomplete=acknowledged,
    )


def _both_pending(installs: tuple[Install, Install]) -> None:
    a, b = installs
    a.store.save_rule("purchases", _suggesting())
    a.sync()
    b.sync()
    a.check(_reading())
    b.check(_reading())
    assert a.items("pending") and b.items("pending")


def test_import_blocks_a_stale_review_and_can_be_undone_from_the_other_install(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _both_pending(installs)
    stale = b.items("pending")[0]
    b.store.set_editing(stale.id, True)

    async def scenario() -> None:
        journal = await _journal(a.folder)
        before = journal.source
        await _import(a, journal)
        await a.sharing.sync()
        other = await _journal(b.folder)
        with pytest.raises(NotificationProcessedElsewhere):
            await _import(b, other)
        assert other.source == journal.source

        entry = b.processed()[0]
        assert entry.status == "imported" and entry.decided_by == "TextMoney"
        assert entry.rule_name == "Purchases" and entry.transaction_fingerprint
        bridge = _bridge(_reading())
        plan = await prepare_import_undo(
            b.store, bridge, entry, other, now=lambda: NOW, sharing=b.sharing
        )
        await undo_import(b.store, bridge, plan, other, now=lambda: NOW, sharing=b.sharing)
        await b.sharing.sync()
        await a.sharing.sync()

        assert other.source.strip() == before.strip()
        assert b.items("pending") and not a.processed()
        assert a.check(_reading()) == ["recorded"] and a.items("pending")

    asyncio.run(scenario())


def test_interrupted_undo_publishes_once_it_is_settled(
    installs: tuple[Install, Install], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = installs
    _both_pending(installs)

    async def scenario() -> None:
        journal = await _journal(a.folder)
        await _import(a, journal)
        await a.sharing.sync()
        await b.sharing.sync()
        entry = a.processed()[0]
        bridge = _bridge(_reading())
        plan = await prepare_import_undo(
            a.store, bridge, entry, journal, now=lambda: NOW, sharing=a.sharing
        )
        with monkeypatch.context() as patch:
            patch.setattr(a.store, "finish_undo", MagicMock(side_effect=OSError("stopped")))
            with pytest.raises(Exception, match="undo incomplete"):
                await undo_import(
                    a.store, bridge, plan, journal, now=lambda: NOW, sharing=a.sharing
                )
        # The transaction is gone, but nothing says so to the other install yet.
        await a.sharing.sync()
        await b.sharing.sync()
        assert b.processed()[0].status == "imported"

        await settle_undos(a.store, bridge, journal, now=lambda: NOW)
        await a.sharing.sync()
        await b.sharing.sync()
        assert not b.processed()

    asyncio.run(scenario())


@pytest.mark.parametrize("damage", ["partial", "unknown", "mismatch", "newer"])
def test_unusable_file_pauses_undo_and_asks_before_saving(
    installs: tuple[Install, Install], damage: str
) -> None:
    a, b = installs
    _both_pending(installs)
    b.check(_reading("other", "Paid 7 EUR"))
    item = next(entry for entry in b.items("pending") if entry.key == "other")
    dismiss_notification(b.store, item, "skipped", now=NOW)
    b.sync()
    directory = a.folder / DIRECTORY
    name = _name()
    published = _shared_files(a)[0].read_bytes()
    if damage == "partial":
        (directory / name).write_bytes(published[: len(published) // 2])
    elif damage == "unknown":
        (directory / "conflicted copy.json").write_bytes(published)
    elif damage == "mismatch":
        (directory / name).write_bytes(published)
    else:
        value = json.loads(published)
        value.update(version=3, install="f" * 16, sequence=1)
        (directory / name).write_text(json.dumps(value))

    async def scenario() -> None:
        assert (await a.sharing.sync()).problem == "unreadable"
        skipped = next(entry for entry in a.processed() if entry.key == "other")
        with pytest.raises(UndoRefused) as refused:
            await undo_dismissal(
                a.store,
                _bridge(_reading("other", "Paid 7 EUR")),
                skipped,
                None,
                now=lambda: NOW,
                today=lambda: TODAY,
                sharing=a.sharing,
            )
        assert refused.value.reason == "incomplete"
        journal = await _journal(a.folder)
        before = journal.source
        with pytest.raises(SharedHistoryIncomplete):
            await _import(a, journal)
        assert journal.source == before and a.items("pending")
        await _import(a, journal, acknowledged=True)
        assert journal.source != before

    asyncio.run(scenario())


def test_failed_publication_is_kept_and_retried(
    installs: tuple[Install, Install], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = installs
    _share(a, b)
    a.check(_reading())
    a.skip()
    files = a.sharing.files
    assert files is not None
    published = _own_files(a)
    with monkeypatch.context() as patch:
        patch.setattr(files, "create", AsyncMock(side_effect=StorageError("no space")))
        assert a.sync().unpublished
    assert _own_files(a) == published

    assert not a.sync().unpublished
    assert len(_own_files(a)) == 1 and _own_files(a) != published
    b.sync()
    assert b.processed()
    # Nothing new: nothing is written again.
    before = _own_files(a)
    a.sync()
    assert _own_files(a) == before


def test_one_file_per_install_and_a_lost_one_is_restored(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _share(a, b)
    for number in range(3):
        a.check(_reading(f"key{number}"))
        a.skip()
        a.sync()
    assert len(_own_files(a)) == 1
    _own_files(a)[0].unlink()
    a.sync()
    assert len(_own_files(a)) == 1


def test_history_made_before_sharing_is_published_when_an_install_joins(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.sharing.detach()
    a.check(_reading())
    a.skip()
    a.attach(a.folder)
    a.sync()
    b.sync()
    assert b.check(_reading()) == ["duplicate"]


def test_installs_that_both_hold_rules_are_not_left_waiting_for_each_other(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.save_rule("a-same", _rule("Cards"))
    a.store.save_rule("a-own", _rule("Refused", "Declined"))
    b.store.save_rule("b-same", _rule("Cards"))
    b.store.save_rule("b-own", _rule("Salary", "Received"))

    status = a.sync()
    assert a.store.replica.joined and not status.needs_combine
    assert len(_shared_files(a)) == 1

    status = b.sync()
    assert status.needs_combine and status.others == ("TextMoney",)
    assert not b.store.replica.joined


def test_first_install_shares_its_rules_without_asking(
    installs: tuple[Install, Install],
) -> None:
    a, _ = installs
    a.store.save_rule("two", _rule("Two", "Declined"))
    a.store.save_rule("one", _rule("One"), position=0)

    status = a.sync()

    assert a.store.replica.joined and not status.needs_combine and not status.unpublished
    assert len(_shared_files(a)) == 1
    assert a.names() == ["One", "Two"]


def test_different_rules_wait_for_the_merge_then_travel_both_ways(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.save_rule("shared-1", _rule("Cards"))
    a.store.save_rule("shared-2", _rule("Refused", "Declined"))
    a.sync()
    b.store.save_rule("own-same", _rule("Cards"))
    b.store.save_rule("own-new", _rule("Salary", "Received"))
    b.check(_reading())
    b.skip()
    status = b.sync()
    assert status.needs_combine and status.others == ("TextMoney",)
    assert len(_shared_files(a)) == 1
    assert b.names() == ["Cards", "Salary"]

    plan = b.sharing.combine_plan()
    assert (plan.shared, plan.added, plan.duplicates) == (2, 1, 1)
    b.combine()
    a.sync()

    assert a.names() == b.names() == ["Cards", "Refused", "Salary"]
    assert not b.sharing.status.needs_combine
    assert len(_shared_files(a)) == 2
    # The history B kept back is shared with the merge.
    assert a.processed()

    for writer, reader in ((b, a), (a, b)):
        first, second, third = (entry.id for entry in writer.store.rules(APP))
        writer.store.save_rule("extra", _rule("Extra", "Refund"))
        writer.store.save_rule(first, _rule("Edited"))
        writer.store.save_rule(second, _rule("Off", "Declined", enabled=False))
        writer.store.reorder_rules(APP, ("extra", third, second, first))
        writer.sync()
        reader.sync()
        assert reader.store.rules(APP) == writer.store.rules(APP)
        assert reader.names() == ["Extra", "Salary", "Off", "Edited"]

        writer.store.delete_rule("extra")
        writer.sync()
        reader.sync()
        assert reader.names() == writer.names() == ["Salary", "Off", "Edited"]

        # Back to the merged list for the other direction.
        writer.store.save_rule(first, _rule("Cards"))
        writer.store.save_rule(second, _rule("Refused", "Declined"))
        writer.store.reorder_rules(APP, (first, second, third))
        writer.sync()
        reader.sync()
        assert reader.names() == ["Cards", "Refused", "Salary"]


@pytest.mark.parametrize("reordered", [False, True])
def test_the_same_rules_join_by_themselves_only_in_the_same_order(
    installs: tuple[Install, Install], reordered: bool
) -> None:
    a, b = installs
    rules = [_rule("Cards"), _rule("Refused", "Declined")]
    for number, rule in enumerate(rules):
        a.store.save_rule(f"a{number}", rule)
    a.sync()
    for number, rule in enumerate(reversed(rules) if reordered else rules):
        b.store.save_rule(f"b{number}", rule)

    status = b.sync()

    assert status.needs_combine is reordered
    assert b.store.replica.joined is not reordered
    assert b.names() == (["Refused", "Cards"] if reordered else ["Cards", "Refused"])
    assert len(_shared_files(a)) == (1 if reordered else 2)
    a.sync()
    assert a.names() == ["Cards", "Refused"]


def test_rules_are_not_shared_while_a_file_cannot_be_read(
    installs: tuple[Install, Install],
) -> None:
    a, _ = installs
    a.store.save_rule("one", _rule("Cards"))
    (a.folder / DIRECTORY).mkdir()
    damaged = a.folder / DIRECTORY / _name()
    damaged.write_text("{")

    status = a.sync()

    assert status.problem == "unreadable" and not status.needs_combine
    assert not a.store.replica.joined and _shared_files(a) == [damaged]
    damaged.unlink()
    a.sync()
    assert a.store.replica.joined and len(_shared_files(a)) == 1


@pytest.mark.parametrize("shared", ["decisions", "deleted rules"])
def test_a_folder_without_live_rules_takes_this_installs_rules(
    installs: tuple[Install, Install], shared: str
) -> None:
    a, b = installs
    if shared == "decisions":
        a.sync()
        a.check(_reading())
        a.skip()
    else:
        a.store.save_rule("gone", _rule("Gone", "Declined"))
        a.sync()
        a.store.delete_rule("gone")
    a.sync()
    assert _shared_files(a)
    b.store.save_rule("own", _rule("Salary", "Received"))

    status = b.sync()

    assert b.store.replica.joined and not status.needs_combine
    assert status.others == ("TextMoney",)
    a.sync()
    assert a.names() == b.names() == ["Salary"]


def test_combine_refuses_rules_changed_since_the_preview(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.save_rule("one", _rule("Cards"))
    a.sync()
    b.store.save_rule("two", _rule("Salary", "Received"))
    assert b.sync().needs_combine
    token = b.sharing.combine_plan().token
    b.store.save_rule("three", _rule("Refused", "Declined"))

    with pytest.raises(ValueError):
        asyncio.run(b.sharing.combine(token))
    assert b.store.replica.needs_combine() and len(_shared_files(a)) == 1


def _share_at_once(first: Install, second: Install) -> None:
    """Both publish before either install's file reaches the other."""
    first.sync()
    arriving = {path: path.read_bytes() for path in _shared_files(first)}
    for path in arriving:
        path.unlink()
    second.sync()
    for path, data in arriving.items():
        path.write_bytes(data)


def test_installs_sharing_at_once_keep_an_identical_rule_once(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.save_rule("a-same", _rule("Cards"))
    a.store.save_rule("a-own", _rule("Refused", "Declined"))
    b.store.save_rule("b-same", _rule("Cards"))
    b.store.save_rule("b-own", _rule("Salary", "Received"))

    _share_at_once(a, b)
    assert a.store.replica.joined and b.store.replica.joined
    _share(a, b)
    _share(a, b)

    assert a.names() == b.names()
    assert sorted(a.names()) == ["Cards", "Refused", "Salary"]
    assert a.store.rules(APP) == b.store.rules(APP)


def test_duplicates_made_on_purpose_or_edited_since_are_kept(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    # One install's own duplicate survives being shared and read back.
    a.store.save_rule("one", _rule("Cards"))
    a.store.save_rule("two", _rule("Cards"))
    a.sync()
    assert a.names() == ["Cards", "Cards"]
    b.sync()
    b.store.save_rule("three", _rule("Salary", "Received"))
    _share(a, b)
    _share(a, b)
    assert a.names() == b.names() == ["Cards", "Cards", "Salary"]


def test_a_twin_edited_before_the_other_arrives_is_kept(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.save_rule("a-same", _rule("Cards"))
    b.store.save_rule("b-same", _rule("Cards"))
    a.sync()
    # Edited and back again: no longer an untouched first copy.
    a.store.save_rule("a-same", _rule("Changed"))
    a.store.save_rule("a-same", _rule("Cards"))
    _share_at_once(a, b)
    _share(a, b)
    _share(a, b)

    assert a.names() == b.names() == ["Cards", "Cards"]


def _joined(installs: tuple[Install, Install]) -> None:
    a, b = installs
    a.store.save_rule("one", _rule("One"))
    a.store.save_rule("two", _rule("Two", "Declined"))
    a.sync()
    b.sync()
    assert b.names() == ["One", "Two"]


def test_rule_changes_travel_both_ways(installs: tuple[Install, Install]) -> None:
    a, b = installs
    _joined(installs)
    revision = a.store.rule_revision(APP)

    b.store.save_rule("one", _rule("Renamed"))
    b.store.save_rule("three", _rule("Three", "Received"))
    b.store.reorder_rules(APP, ("three", "two", "one"))
    b.store.save_rule("two", _rule("Two", "Declined", enabled=False))
    b.sync()
    a.sync()

    assert a.names() == ["Three", "Two", "Renamed"]
    assert not a.store.rules(APP)[1].rule.enabled
    # A rule list drawn before the change can no longer be saved over it.
    with pytest.raises(NotificationStoreError):
        a.store.reorder_rules(APP, ("one", "two", "three"), expected_revision=revision)

    a.store.delete_rule("two")
    a.sync()
    b.sync()
    assert b.names() == a.names() == ["Three", "Renamed"]


def test_concurrent_edits_keep_both_versions(
    installs: tuple[Install, Install], clock: list[int]
) -> None:
    a, b = installs
    _joined(installs)
    a.store.save_rule("one", _rule("From A"))
    clock[0] = NOW + 10
    b.store.save_rule("one", _rule("From B"))
    _share(a, b)
    _share(a, b)

    assert a.names() == b.names() == ["From B", "Two", "From A"]
    copy = a.store.rules(APP)[2]
    assert copy.id.startswith(CONFLICT_PREFIX) and not copy.rule.enabled
    # Removing the copy is final, however often old files are read again.
    a.store.delete_rule(copy.id)
    _share(a, b)
    _share(a, b)
    assert a.names() == b.names() == ["From B", "Two"]


def test_an_edit_outlives_a_concurrent_deletion(
    installs: tuple[Install, Install], clock: list[int]
) -> None:
    a, b = installs
    _joined(installs)
    b.store.save_rule("one", _rule("Edited"))
    clock[0] = NOW + 10
    a.store.delete_rule("one")
    _share(a, b)
    _share(a, b)

    assert a.names() == b.names()
    assert sorted(a.names()) == ["Edited", "Two"]


def test_concurrent_reorders_agree_and_keep_every_rule(
    installs: tuple[Install, Install], clock: list[int]
) -> None:
    a, b = installs
    _joined(installs)
    b.store.save_rule("three", _rule("Three", "Received"), position=0)
    clock[0] = NOW + 10
    a.store.reorder_rules(APP, ("two", "one"))
    _share(a, b)
    _share(a, b)

    assert a.names() == b.names() == ["Two", "One", "Three"]


def test_rules_belong_to_their_data_folder(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, b = installs
    _joined(installs)
    a.attach(tmp_path / "other", "b" * 64)
    a.sync()
    assert a.names() == [] and a.store.selected_apps() == (APP,)
    a.store.save_rule("elsewhere", _rule("Elsewhere"))
    a.sync()
    a.attach(tmp_path / "data")
    a.sync()
    assert a.names() == ["One", "Two"]
    a.attach(tmp_path / "other", "b" * 64)
    a.sync()
    assert a.names() == ["Elsewhere"]
    b.sync()
    assert b.names() == ["One", "Two"]


def test_rules_for_an_app_not_selected_here_are_kept_and_reported(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _joined(installs)
    b.store.set_app_selected(APP, False)
    b.sync()
    a.sync()
    assert a.store.unmonitored_rules() == b.store.unmonitored_rules() == ((APP, 2),)


def test_shared_rule_naming_a_missing_account_asks_for_it(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    rule = _suggesting()
    assert rule.mapping is not None
    a.store.save_rule(
        "purchases", replace(rule, mapping=replace(rule.mapping, account=Value("Assets:Gone")))
    )
    a.sync()
    b.sync()
    evaluate = rules_evaluator(b.store, Ledger(), today=TODAY, journal_id=SCOPE)
    draft = evaluate(_reading()).draft
    assert draft is not None
    # The review form asks for the account instead of substituting one.
    assert "account" in dict(draft["errors"])  # type: ignore[arg-type]


def _outcome(install: str, state: str, count: int, at: int = NOW, **changes) -> Outcome:
    imports = (ImportRecord(install, "c" * 64, "2026-11-23"),) if state == "imported" else ()
    values = {
        "app_id": APP,
        "key": "key",
        "posted_millis": 5_000,
        "reposts": (),
        "state": state,
        "rule_id": None,
        "rule_name": None,
        "imports": imports,
        "hidden": False,
        "decider": install,
        "label": "TextMoney",
        "stamp": Stamp(((install, count),), at, install),
    }
    values.update(changes)
    return Outcome(**values)


def test_merge_does_not_depend_on_delivery_order() -> None:
    first, second, third = "1" * 16, "2" * 16, "3" * 16
    entries = [
        _outcome(first, "reverted", 1, NOW + 30),
        _outcome(second, "skipped", 1, NOW + 20),
        _outcome(third, "imported", 1, NOW + 10),
        _outcome(first, "reverted", 1, NOW + 30, hidden=True),
    ]
    results = set()
    for order in itertools.permutations(entries):
        merged = order[0]
        for entry in order[1:]:
            merged = merge_outcome(merged, entry)
        assert merge_outcome(merged, merged) == merged
        results.add((merged.state, merged.hidden, merged.stamp.clock))
    assert len(results) == 1
    assert next(iter(results))[:2] == ("imported", True)


def test_imports_made_apart_are_both_remembered() -> None:
    merged = merge_outcome(_outcome("1" * 16, "imported", 1), _outcome("2" * 16, "imported", 1))
    assert len(merged.imports) == 2


def test_concurrent_rule_copies_are_the_same_in_either_direction() -> None:
    value = '{"enabled":true,"name":"%s"}'
    first = RuleEntry("one", APP, value % "A", Stamp((("1" * 16, 2),), NOW, "1" * 16))
    second = RuleEntry("one", APP, value % "B", Stamp((("2" * 16, 1),), NOW, "2" * 16))
    assert merge_rule(first, second) == merge_rule(second, first)


def test_android_files_pass_only_known_names_and_report_bridge_failures() -> None:
    name = _name("0" * 16)
    bridge = MagicMock(spec=FinanceSaf)
    files = AndroidSharingFiles(AndroidFolder(bridge, "content://synthetic/tree/one", FILENAME))

    async def scenario() -> None:
        bridge.call = AsyncMock(return_value={"ok": True, "value": [name, ".hidden", "a.tmp"]})
        assert await files.list_names() == [name]
        bridge.call = AsyncMock(return_value={"ok": True, "value": "e30="})
        assert await files.read(name) == b"{}"
        assert bridge.call.await_args is not None
        assert bridge.call.await_args.args == ("notifications_read",)
        assert bridge.call.await_args.kwargs["name"] == name
        bridge.call = AsyncMock(return_value={"ok": True, "value": True})
        await files.create(name, b"{}")
        await files.delete(name)
        assert [call.args[0] for call in bridge.call.await_args_list] == [
            "notifications_create",
            "notifications_delete",
        ]
        bridge.call.reset_mock()
        for other in ("../textmoney.beancount", "textmoney.beancount"):
            with pytest.raises(StorageError):
                await files.delete(other)
        bridge.call.assert_not_awaited()
        bridge.call = AsyncMock(return_value={"ok": False, "error": "Provider refused."})
        with pytest.raises(StorageError):
            await files.list_names()

    asyncio.run(scenario())


def test_android_bridge_implements_the_shared_directory_contract() -> None:
    bridge = (
        Path(__file__).resolve().parents[1]
        / "extensions/finance-saf/src/flutter/finance_saf/lib/src/extension.dart"
    ).read_text()
    for method in ("list", "read", "create", "delete"):
        assert f"'notifications_{method}'" in bridge
    assert f"? '{DIRECTORY}'" in bridge
    assert f": '{DIRECTORY}-${{_backupPrefix(target)}}';" in bridge
    assert f"const maxFile = {MAX_DOCUMENT};" in bridge
    assert f"const maxFiles = {MAX_FILES};" in bridge
    assert "r'^[a-f0-9]{16}-[a-f0-9]{16}-[0-9]{8}\\.json$'" in bridge
    assert FILE_NAME.fullmatch(_name())


def test_moved_data_folder_brings_back_its_rules_from_this_installs_own_file(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, _ = installs
    a.store.save_rule("one", _rule("Cards"))
    a.sync()
    a.folder.rename(tmp_path / "moved")

    # The same files under another location are a new folder to the app.
    a.attach(tmp_path / "moved", "c" * 64)
    a.sync()

    assert a.names() == ["Cards"]
    assert a.sharing.status.complete and not a.sharing.status.others


def test_imports_made_before_combining_are_both_kept_and_not_undone(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    for install in (a, b):
        install.store.save_rule("purchases", _suggesting())
        install.check(_reading())
    # Different rules, so that B waits for the merge while A already shares.
    b.store.save_rule("own", _rule("Salary", "Received"))

    async def scenario() -> None:
        journal = await _journal(a.folder)
        await _import(a, journal)
        await _import(b, await _journal(b.folder))
        await a.sharing.sync()
        assert (await b.sharing.sync()).needs_combine

        # B has not combined: its own record of the write survives A's.
        [mine] = b.processed()
        assert mine.status == "imported" and mine.decided_by is None and mine.import_count == 2
        await b.sharing.combine(b.sharing.combine_plan().token)
        await a.sharing.sync()

        for install in (a, b):
            [entry] = install.processed()
            assert entry.import_count == 2
            with pytest.raises(UndoRefused, match="ambiguous"):
                await prepare_import_undo(
                    install.store,
                    _bridge(_reading()),
                    entry,
                    await _journal(install.folder),
                    now=lambda: NOW,
                    sharing=install.sharing,
                )

    asyncio.run(scenario())


def test_second_import_arriving_while_undo_is_confirmed_refuses_it(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _both_pending(installs)

    async def scenario() -> None:
        journal = await _journal(a.folder)
        # Neither install has seen the other's save yet.
        await _import(a, journal)
        other = await _journal(b.folder)
        await _import(b, other, payee="Another Shop")
        bridge = _bridge(_reading())
        entry = a.processed()[0]
        plan = await prepare_import_undo(
            a.store, bridge, entry, other, now=lambda: NOW, sharing=a.sharing
        )
        await b.sharing.sync()
        before = other.source

        with pytest.raises(UndoRefused, match="ambiguous"):
            await undo_import(a.store, bridge, plan, other, now=lambda: NOW, sharing=a.sharing)
        assert other.source == before

    asyncio.run(scenario())


def test_leaving_android_is_never_shared(installs: tuple[Install, Install]) -> None:
    first, second = installs
    first.check(_reading())
    second.check(_reading())
    first.skip()
    first.sync()
    second.sync()
    assert len(second.processed()) == 1

    def shared_rows() -> list[tuple[object, ...]]:
        return [
            tuple(row) for row in second.store._db.execute("SELECT * FROM notification_replica")
        ]

    def shared_files() -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in (second.folder / DIRECTORY).iterdir()}

    rows, files = shared_rows(), shared_files()
    second.store.set_mode("manual")

    second.store.record_check(NOW, second.store.selected_apps(), frozenset())
    second.sync()

    assert second.processed() == ()
    assert shared_rows() == rows and shared_files() == files
    first.sync()
    assert len(first.processed()) == 1
    # A deletion still reaches the other install, and absence does not undo it.
    (item,) = first.processed()
    first.store.hide(item.id, snapshot=item.review_snapshot, now=NOW)
    first.sync()
    second.sync()
    second.store.record_check(
        NOW, second.store.selected_apps(), frozenset({(APP, "key", (NOW - 100) * 1000)})
    )
    assert second.processed() == () and first.processed() == ()


def _waiting(install: Install) -> list[tuple[str, str | None]]:
    return [(item.status, item.rule_name) for item in install.items()]


def test_what_waits_is_sorted_by_the_open_folders_rules(
    installs: tuple[Install, Install],
) -> None:
    a, _ = installs
    a.store.save_rule("first", _rule("Ignore paid"))
    a.sync()
    a.check(_reading("known"), _reading("other", "Declined"))
    home, sorted_there = a.folder, sorted(_waiting(a))
    assert sorted_there == [("ignored", "Ignore paid"), ("unmatched", None)]
    assert a.resort() == 0

    a.attach(home.with_name("empty"), scope="empty-folder")
    a.sync()
    assert a.resort("empty-folder") == 2
    assert a.names() == []
    assert _waiting(a) == [("unmatched", None), ("unmatched", None)]

    a.attach(home)
    a.sync()
    assert a.resort() == 2
    assert sorted(_waiting(a)) == sorted_there


def test_a_suggestion_follows_the_open_folders_rules(
    installs: tuple[Install, Install],
) -> None:
    a, _ = installs
    a.store.save_rule("first", _suggesting())
    a.sync()
    a.check(_reading())
    home = a.folder

    a.attach(home.with_name("empty"), scope="empty-folder")
    a.sync()
    (item,) = a.items()
    # A review that is still open keeps what it was opened with.
    assert a.resort("empty-folder", skip_ids=frozenset((item.id,))) == 0
    assert a.items() == (item,)
    assert a.resort("empty-folder") == 1
    assert _waiting(a) == [("unmatched", None)]

    a.attach(home)
    a.sync()
    a.resort()
    (item,) = a.items("pending")
    assert (item.rule_name, item.journal_id) == ("Purchases", SCOPE)


def test_rules_from_the_other_install_sort_what_waits(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    _share(a, b)
    b.check(_reading())
    assert b.resort() == 0
    a.store.save_rule("one", _rule("Cards"))
    a.sync()

    b.sync()
    b.resort()

    assert _waiting(b) == [("ignored", "Cards")]


def test_a_folder_with_the_same_rules_sorts_nothing_again(
    installs: tuple[Install, Install],
) -> None:
    a, _ = installs
    a.store.save_rule("first", _rule("Ignore paid"))
    a.sync()
    a.check(_reading())
    moved = a.folder.with_name("moved")
    shutil.copytree(a.folder, moved)

    a.attach(moved, scope="moved-folder")
    a.sync()

    assert a.resort("moved-folder") == 0
    assert _waiting(a) == [("ignored", "Ignore paid")]


def test_notifications_an_earlier_build_hid_are_listed_and_sorted_again(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, _ = installs
    a.check(_reading())
    # What that build left behind.
    with closing(sqlite3.connect(tmp_path / "a.sqlite")) as db, db:
        db.execute("ALTER TABLE notification_items ADD COLUMN set_aside TEXT")
        db.execute("UPDATE notification_items SET set_aside = 'empty-folder'")
    a.store.save_rule("one", _rule("Cards"))

    a.store = NotificationStore(tmp_path / "a.sqlite")

    assert a.resort() == 1
    assert _waiting(a) == [("ignored", "Cards")]


def test_an_unfinished_save_is_never_sorted_again(installs: tuple[Install, Install]) -> None:
    a, _ = installs
    a.store.save_rule("first", _suggesting())
    a.sync()
    a.check(_reading())
    (item,) = a.items()
    a.store.begin_import(item.id, journal_id=SCOPE)

    a.attach(a.folder.with_name("empty"), scope="empty-folder")
    a.sync()

    assert a.resort("empty-folder") == 0
    assert [entry.status for entry in a.items("saving")] == ["saving"]


OTHER = "wallet.app"


def test_another_phone_shares_nothing_through_the_folder(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    b.sharing.phone = "e" * 16
    a.store.set_app_selected(OTHER, True)
    a.store.save_rule("one", _rule("Cards"))
    a.check(_reading())
    a.skip()
    a.sync()

    status = b.sync()

    assert status.problem is None and not status.needs_combine
    assert b.store.selected_apps() == (APP,) and b.names() == []
    assert b.check(_reading()) == ["recorded"]
    # Each phone keeps its own file, and neither removes the other's.
    b.store.save_rule("two", _rule("Refused"))
    b.sync()
    a.sync()
    assert a.names() == ["Cards"] and len(_shared_files(a)) == 2


def test_installs_on_one_phone_are_told_apart_from_other_phones() -> None:
    key = phone_key("Maker", "Model 1", "My phone")
    assert key == phone_key("Maker", "Model 1", "My phone") and len(key) == 16
    assert key != phone_key("Maker", "Model 1", "Another phone")
    assert key != phone_key("Maker", "Model 2", "My phone")


def test_a_renamed_phone_replaces_its_file(installs: tuple[Install, Install]) -> None:
    a, _ = installs
    a.store.save_rule("one", _rule("Cards"))
    a.sync()
    a.sharing.phone = "e" * 16

    a.sync()

    [published] = _own_files(a)
    assert published.name.startswith("e" * 16)
    assert a.names() == ["Cards"]


def test_apps_ticked_in_either_install_are_combined_at_first(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs
    a.store.set_app_selected(APP, False)
    a.store.set_app_selected(OTHER, True)
    a.sync()

    assert b.sync().changed
    a.sync()

    assert a.store.selected_apps() == b.store.selected_apps() == (APP, OTHER)


def test_later_ticks_and_unticks_reach_the_other_install(
    installs: tuple[Install, Install], clock: list[int]
) -> None:
    a, b = installs
    _share(a, b)
    b.check(_reading())
    clock[0] += 1
    a.store.set_app_selected(APP, False)
    a.store.set_app_selected(OTHER, True)
    assert a.sharing.pending()
    a.sync()

    assert b.sync().changed

    assert b.store.selected_apps() == (OTHER,)
    # As if unticked there: the captured text is gone.
    assert b.items() == () and b.processed()[0].body is None
    clock[0] += 1
    b.store.set_app_selected(APP, True)
    b.sync()
    a.sync()
    assert a.store.selected_apps() == b.store.selected_apps() == (APP, OTHER)


def test_of_two_choices_made_apart_the_later_one_wins(
    installs: tuple[Install, Install], clock: list[int]
) -> None:
    a, b = installs
    _share(a, b)
    a.sync()
    a.store.set_app_selected(APP, False)
    clock[0] += 1
    b.store.set_app_selected(APP, False)
    b.store.set_app_selected(APP, True)

    _share(a, b)
    a.sync()

    assert a.store.selected_apps() == b.store.selected_apps() == (APP,)


def test_a_folder_without_an_app_list_keeps_the_ticks(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, _ = installs
    a.sync()
    a.check(_reading())
    home, captured = a.folder, a.items()

    a.attach(tmp_path / "empty", scope="empty-folder")
    a.sync()
    assert a.store.selected_apps() == (APP,) and a.items() == captured
    a.store.set_app_selected(OTHER, True)
    a.attach(home)
    a.sync()
    assert a.store.selected_apps() == (APP,)

    a.attach(tmp_path / "empty", scope="empty-folder")
    a.sync()
    assert a.store.selected_apps() == (APP, OTHER)


def test_the_app_list_follows_the_folder_without_erasing_text(
    installs: tuple[Install, Install], tmp_path: Path
) -> None:
    a, _ = installs
    a.sync()
    home = a.folder
    a.attach(tmp_path / "other", scope="other-folder")
    a.sync()
    a.store.set_app_selected(APP, False)
    a.attach(home)
    a.sync()
    a.check(_reading())
    captured = a.items()

    a.attach(tmp_path / "other", scope="other-folder")
    a.sync()
    # The app is not ticked there, and what was captured from it stays listed.
    assert a.store.selected_apps() == () and a.items() == captured

    a.attach(home)
    a.sync()
    assert a.store.selected_apps() == (APP,) and a.items() == captured


def test_two_journals_of_one_folder_share_nothing_with_each_other(
    installs: tuple[Install, Install],
) -> None:
    a, b = installs

    def open_journal(filename: str) -> None:
        folder = DesktopFolder(str(a.folder), filename)
        b.sharing.attach(SCOPE, DesktopSharingFiles(folder))

    def published(directory: str) -> list[str]:
        return sorted(path.name for path in (a.folder / directory).glob("*.json"))

    open_journal("books.beancount")
    _share(a, b)
    a.check(_reading())
    b.check(_reading())
    a.skip()
    _share(a, b)

    assert b.items() and not b.processed()
    own = f"-{b.store.replica.install_id}-"
    # The usual name keeps the directory it always had.
    assert published(DIRECTORY) and not any(own in name for name in published(DIRECTORY))
    assert any(own in name for name in published(f"{DIRECTORY}-books"))

    # After a rename the journal publishes again, under its new name.
    open_journal("renamed.beancount")
    b.sync()
    assert any(own in name for name in published(f"{DIRECTORY}-renamed"))
