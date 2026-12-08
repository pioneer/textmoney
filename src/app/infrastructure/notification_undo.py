"""Undo a processed notification, or refuse and change nothing.

Nothing about a processed notification is retained for this: its text is read again
from Android, and an import is found in the journal by the content it was saved with.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from app.domain.ledger import LedgerError, Transaction
from app.domain.storage import ConflictError
from app.infrastructure.notification_import import journal_identity, rules_evaluator
from app.infrastructure.notification_store import (
    MAX_PENDING,
    Evaluation,
    IncomingNotification,
    NotificationGone,
    NotificationStore,
    NotificationStoreError,
    PendingUndo,
    QueueItem,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationBridgeError,
)
from app.journal import Journal
from app.notification_sharing import NotificationSharing
from app.storage import StorageError

logger = logging.getLogger(__name__)

# Why an undo was refused. Each has its own explanation in the interface.
Refusal = Literal[
    "unselected",
    "access",
    "gone",
    "capacity",
    "changed",
    "clock",
    "legacy",
    "journal",
    "other_journal",
    "missing",
    "ambiguous",
    "conflict",
    "unfinished",
    "incomplete",
    "combine",
]


class UndoRefused(RuntimeError):
    """The undo did not happen, and neither the journal nor the record changed."""

    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason)
        self.reason: Refusal = reason


class UndoIncomplete(RuntimeError):
    """The journal may have changed; the undo is remembered and settled later."""

    def __init__(self, *, removed: bool) -> None:
        super().__init__("undo incomplete")
        # Whether the transaction is known to be gone.
        self.removed = removed


@dataclass(frozen=True)
class ImportUndo:
    """One import undo that passed every check, for the user to confirm."""

    item: QueueItem
    transaction: Transaction
    source: str


@dataclass(frozen=True)
class UndoSettlement:
    """What became of an undo that an earlier attempt left unfinished."""

    item_id: int
    # "kept": the transaction is still there. "returned" and "closed": it is gone.
    result: Literal["kept", "returned", "closed"]


async def _check_shared(sharing: NotificationSharing | None, item: QueueItem) -> None:
    """Take in what other installs did; refuse when that cannot be known or shared."""
    if sharing is None:
        return
    status = await sharing.sync()
    if not status.complete:
        raise UndoRefused("incomplete")
    # Until the rules are combined nothing is published, so the install that made
    # the decision would never learn that it was taken back.
    if item.decided_by is not None and not sharing.store.replica.joined:
        raise UndoRefused("combine")


def _check_single_import(store: NotificationStore, item: QueueItem) -> None:
    # Two installs saved it: which transaction to remove cannot be told. Read now,
    # because the other import may have arrived after the entry was listed.
    if store.imports_recorded(item.id) > 1:
        raise UndoRefused("ambiguous")


def _check_record(store: NotificationStore, item: QueueItem, *, now: int) -> None:
    try:
        store.check_clock(now)
    except NotificationStoreError as exc:
        raise UndoRefused("clock") from exc
    if store.mode() == "off" or item.app_id not in store.selected_apps():
        raise UndoRefused("unselected")
    if store.count(("pending", "saving")) >= MAX_PENDING:
        raise UndoRefused("capacity")
    if any(undo.item_id == item.id for undo in store.pending_undos()):
        raise UndoRefused("unfinished")
    try:
        store.check_revertible(item.id, snapshot=item.review_snapshot, now=now)
    except NotificationStoreError as exc:
        raise UndoRefused("changed") from exc


async def _live_reading(
    store: NotificationStore, bridge: AndroidNotifications, item_id: int, app_id: str, key: str
) -> IncomingNotification:
    """Read this one notification from Android; nothing else read here is kept."""
    try:
        reading = await bridge.read((app_id,))
    except NotificationBridgeError as exc:
        logger.warning("Reading a notification to undo it failed (code=%s)", exc.code)
        raise UndoRefused("access") from exc
    wanted = store.occurrences(item_id)
    for notification in reading.notifications:
        posted_millis = (
            notification.posted_millis
            if notification.posted_millis is not None
            else notification.posted * 1000
        )
        if (
            notification.app_id == app_id
            and notification.key == key
            and posted_millis in wanted
            and notification.has_text
        ):
            return notification
    raise UndoRefused("gone")


def _evaluator(
    store: NotificationStore, journal: Journal | None
) -> Callable[[IncomingNotification], Evaluation]:
    if journal is None or not journal.ready:
        raise UndoRefused("journal")
    return rules_evaluator(
        store,
        journal.ledger,
        today=journal.today(),
        journal_id=journal_identity(journal),
    )


async def undo_dismissal(
    store: NotificationStore,
    bridge: AndroidNotifications,
    item: QueueItem,
    journal: Journal | None,
    *,
    now: Callable[[], int],
    today: Callable[[], date],
    sharing: NotificationSharing | None = None,
) -> str:
    """Return an accepted, skipped or already entered notification to Not processed."""
    if item.status != "skipped":
        raise UndoRefused("changed")
    await _check_shared(sharing, item)
    _check_record(store, item, now=now())
    reading = await _live_reading(store, bridge, item.id, item.app_id, item.key)
    ready = journal is not None and journal.ready
    evaluate = rules_evaluator(
        store,
        journal.ledger if ready and journal else None,
        today=journal.today() if ready and journal else today(),
        journal_id=journal_identity(journal) if ready and journal else None,
    )
    try:
        return store.revert(
            item.id, reading, snapshot=item.review_snapshot, now=now(), evaluate=evaluate
        )
    except NotificationGone as exc:
        raise UndoRefused("gone") from exc
    except NotificationStoreError as exc:
        logger.warning("Returning a notification was refused")
        raise UndoRefused("changed") from exc


async def _ready_journal(journal: Journal | None) -> Journal:
    """The open journal, read again, with nothing unsaved or unrecovered."""
    if journal is None or not journal.ready or not journal.storage.loaded:
        raise UndoRefused("journal")
    try:
        await journal.poll()
    except (StorageError, ConflictError, LedgerError, TimeoutError) as exc:
        logger.warning("Journal unavailable for an undo (%s)", type(exc).__name__)
        raise UndoRefused("journal") from exc
    if not journal.ready or not journal.storage.loaded or journal.storage.draft != journal.source:
        raise UndoRefused("journal")
    return journal


async def prepare_import_undo(
    store: NotificationStore,
    bridge: AndroidNotifications,
    item: QueueItem,
    journal: Journal | None,
    *,
    now: Callable[[], int],
    sharing: NotificationSharing | None = None,
) -> ImportUndo:
    """Run every check before anything changes, and name the transaction to remove."""
    if item.status != "imported":
        raise UndoRefused("changed")
    if item.transaction_fingerprint is None:
        raise UndoRefused("legacy")
    await _check_shared(sharing, item)
    _check_single_import(store, item)
    _check_record(store, item, now=now())
    journal = await _ready_journal(journal)
    identity = journal_identity(journal)
    if item.journal_id != identity:
        raise UndoRefused("other_journal")
    await _live_reading(store, bridge, item.id, item.app_id, item.key)
    source = journal.source
    matches = list((await journal.fingerprints()).get(item.transaction_fingerprint, ()))
    if not matches:
        raise UndoRefused("missing")
    # Fewer transactions than imports that recorded this content: one was already
    # removed, and the remaining one may belong to the other import.
    if len(matches) > 1 or store.import_claims(item.transaction_fingerprint, identity) > 1:
        raise UndoRefused("ambiguous")
    transaction = next(
        (entry for entry in journal.ledger.transactions if entry.id == matches[0]), None
    )
    if transaction is None or journal.source != source:
        raise UndoRefused("conflict")
    return ImportUndo(item, transaction, source)


async def undo_import(
    store: NotificationStore,
    bridge: AndroidNotifications,
    plan: ImportUndo,
    journal: Journal | None,
    *,
    now: Callable[[], int],
    sharing: NotificationSharing | None = None,
) -> tuple[str, str | None]:
    """Remove the confirmed transaction and return its notification.

    Gives the returned notification's status and the journal backup's name.
    """
    item = plan.item
    fingerprint = item.transaction_fingerprint
    assert fingerprint is not None
    await _check_shared(sharing, item)
    _check_single_import(store, item)
    _check_record(store, item, now=now())
    journal = await _ready_journal(journal)
    identity = journal_identity(journal)
    if item.journal_id != identity:
        raise UndoRefused("other_journal")
    if journal.source != plan.source:
        raise UndoRefused("conflict")
    # Read again: it may have been dismissed while the confirmation was open.
    reading = await _live_reading(store, bridge, item.id, item.app_id, item.key)
    try:
        store.begin_undo(item.id, snapshot=item.review_snapshot, journal_id=identity, now=now())
    except NotificationStoreError as exc:
        logger.warning("Starting an import undo was refused")
        raise UndoRefused("changed") from exc
    try:
        backup = await journal.delete_fingerprinted(fingerprint, plan.source)
    except (LedgerError, ConflictError) as exc:
        if journal.ready and journal.storage.loaded and journal.source == plan.source:
            store.cancel_undo(item.id)
            logger.warning("Removing an imported transaction was refused")
            raise UndoRefused("conflict") from exc
        logger.exception("Removing an imported transaction has an unknown outcome")
        raise UndoIncomplete(removed=False) from exc
    except (StorageError, TimeoutError) as exc:
        logger.exception("Removing an imported transaction has an unknown outcome")
        raise UndoIncomplete(removed=False) from exc
    try:
        # Sorted against the journal as it is now, without the removed transaction.
        outcome = store.finish_undo(
            item.id, reading, now=now(), evaluate=_evaluator(store, journal)
        )
    except Exception as exc:
        logger.exception("The transaction was removed but its notification was not returned")
        raise UndoIncomplete(removed=True) from exc
    return outcome, backup


async def settle_undos(
    store: NotificationStore,
    bridge: AndroidNotifications,
    journal: Journal | None,
    *,
    now: Callable[[], int],
) -> tuple[UndoSettlement, ...]:
    """Finish or drop undos left unfinished, once their journal can tell which.

    The transaction still being there means nothing was removed. Its absence
    completes the undo. The journal is never changed here.
    """
    pending = store.pending_undos()
    if not pending or journal is None or not journal.ready:
        return ()
    journal = await _ready_journal(journal)
    identity = journal_identity(journal)
    settled: list[UndoSettlement] = []
    for undo in pending:
        if undo.journal_id != identity:
            continue
        result = await _settle(store, bridge, undo, journal, now=now)
        if result is not None:
            settled.append(UndoSettlement(undo.item_id, result))
    return tuple(settled)


async def _settle(
    store: NotificationStore,
    bridge: AndroidNotifications,
    undo: PendingUndo,
    journal: Journal,
    *,
    now: Callable[[], int],
) -> Literal["kept", "returned", "closed"] | None:
    if undo.fingerprint in await journal.fingerprints():
        store.cancel_undo(undo.item_id)
        return "kept"
    item = next(
        (entry for entry in store.items(("imported",)) if entry.id == undo.item_id),
        None,
    )
    if item is None:
        raise NotificationStoreError("The record of an unfinished undo is unavailable.")
    reading: IncomingNotification | None = None
    # Without a way to read it the notification may still be there; try again later.
    if store.mode() == "off" or item.app_id not in store.selected_apps():
        return None
    try:
        reading = await _live_reading(store, bridge, item.id, item.app_id, item.key)
    except UndoRefused as exc:
        if exc.reason != "gone":
            return None
    store.finish_undo(item.id, reading, now=now(), evaluate=_evaluator(store, journal))
    return "closed" if reading is None else "returned"
