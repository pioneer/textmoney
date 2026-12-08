"""Processed entries: delete, undo, and how an undo's outcome is explained."""

import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import flet as ft

from app.domain.ledger import Ledger, LedgerError, Transaction
from app.infrastructure.notification_store import (
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.infrastructure.notification_undo import (
    ImportUndo,
    Refusal,
    UndoIncomplete,
    UndoRefused,
    prepare_import_undo,
    settle_undos,
    undo_dismissal,
    undo_import,
)
from app.infrastructure.notifications_android import AndroidNotifications
from app.journal import Journal
from app.localization import format_date_compact
from app.notification_sharing import NotificationSharing
from app.storage import StorageError
from app.ui.dialogs import deletion_title, show_dialog
from app.ui.entity_labels import entity_display_name
from app.ui.operation_summary import (
    EntityIcon,
    Route,
    amount_text,
    movement_amount,
    operation_row,
    transaction_title,
)

logger = logging.getLogger(__name__)

# Refusals the user can work around by removing the transaction themselves.
_BY_HAND: frozenset[Refusal] = frozenset({"legacy", "missing", "ambiguous"})


@dataclass(frozen=True)
class Movement:
    """How an imported transaction reads, from the journal as it is now."""

    kind: str
    amount: str
    title: str
    route: Route
    debited: str | None = None


def movement(transaction: Transaction, ledger: Ledger, language: str) -> Movement:
    names = {entry.id: entry.name for entry in (*ledger.accounts, *ledger.categories)}
    source = min(transaction.postings, key=lambda posting: posting.amount)
    target = max(transaction.postings, key=lambda posting: posting.amount)
    kind = transaction.kind if transaction.kind in ("expense", "income") else "transfer"
    received = target if kind == "income" else source
    exchanged = kind == "transfer" and source.currency != target.currency
    shown = target if exchanged else received
    return Movement(
        kind,
        movement_amount(abs(shown.amount), language, shown.currency, kind),
        transaction_title(transaction),
        Route(
            entity_display_name(source.account, names.get(source.account, "")),
            entity_display_name(target.account, names.get(target.account, "")),
            source.account,
            target.account,
        ),
        movement_amount(abs(source.amount), language, source.currency, "expense")
        if exchanged
        else None,
    )


def _transaction_card(
    translate: Callable[..., str],
    language: str,
    transaction: Transaction,
    ledger: Ledger,
    entity_icon: EntityIcon,
) -> ft.Control:
    shown = movement(transaction, ledger, language)
    return ft.Container(
        ft.Column(
            [
                ft.Text(
                    format_date_compact(transaction.date, language),
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                operation_row(
                    name=shown.title,
                    amount=amount_text(translate, shown.amount, shown.kind),
                    route=shown.route,
                    debited=shown.debited,
                    exchange_name=translate("kind_transfer"),
                    entity_icon=entity_icon,
                    max_lines=2,
                ),
            ],
            spacing=4,
            tight=True,
        ),
        padding=12,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=10,
    )


class ProcessedActions:
    """Run what a processed entry's menu offers, one action at a time."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        bridge: AndroidNotifications,
        store: NotificationStore,
        *,
        journal: Callable[[], Journal | None],
        # Journal reads and writes wait their turn with the rest of the app.
        journal_task: Callable[[Callable[[], Awaitable[None]]], Awaitable[None]],
        journal_label: Callable[[], str | None],
        language: Callable[[], str],
        now: Callable[[], int],
        today: Callable,
        entity_icon: EntityIcon,
        hold_delete: Callable[[QueueItem], None],
        flush: Callable[[], None],
        busy: Callable[[], bool],
        working: Callable[[bool], None],
        changed: Callable[[], None],
        report: Callable[[str, bool], None],
        failed: Callable[[], None],
        open_operations: Callable[[], None],
        sharing: NotificationSharing | None = None,
    ) -> None:
        self.page = page
        self.sharing = sharing
        self.tr = translate
        self.bridge = bridge
        self.store = store
        self.journal = journal
        self.journal_task = journal_task
        self.journal_label = journal_label
        self.language = language
        self.now = now
        self.today = today
        self.entity_icon = entity_icon
        self.hold_delete = hold_delete
        self.flush = flush
        self.busy = busy
        self.working = working
        self.changed = changed
        # A brief result, and whether to offer the way to Not processed.
        self.report = report
        self.failed = failed
        self.open_operations = open_operations
        self.running = False

    def _available(self) -> bool:
        return not self.running and not self.busy()

    async def _run(self, operation: Callable[[], Awaitable[None]]) -> None:
        """Show progress and redraw once, whatever the operation did."""
        if not self._available():
            return
        self.running = True
        self.working(True)
        try:
            await operation()
        except (sqlite3.Error, NotificationStoreError):
            logger.exception("A processed notification action failed in storage")
            self.failed()
        except (LedgerError, StorageError, TimeoutError, ValueError):
            logger.exception("A processed notification action failed")
            self.failed()
        finally:
            self.running = False
            self.working(False)
            self.changed()

    def delete(self, item: QueueItem) -> None:
        if not self._available():
            return
        self.flush()
        # Until the rules are combined nothing is published, so the install that made
        # the decision would keep listing it.
        if (
            item.decided_by is not None
            and self.sharing is not None
            and not self.sharing.store.replica.joined
        ):
            self._message(
                "notification_delete_refused_title", ["notification_undo_refused_combine"]
            )
            return
        body: list[ft.Control] = [ft.Text(self.tr("notification_delete_body"))]
        if item.status == "imported" and item.transaction_fingerprint is not None:
            body.append(ft.Text(self.tr("notification_delete_import_body")))

        def confirm(event: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()
            self.hold_delete(item)

        self._confirmation(
            deletion_title(self.tr("notification_delete_title")),
            body,
            self.tr("crud_delete"),
            confirm,
        )

    async def undo(self, item: QueueItem) -> None:
        if not self._available():
            return
        self.flush()
        if item.status == "imported":
            await self._offer_import_undo(item)
            return

        async def confirm(event: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()
            await self._run(lambda: self._undo_dismissal(item))

        self._confirmation(
            ft.Text(self.tr("notification_undo_title")),
            [ft.Text(self.tr("notification_undo_body"))],
            self.tr("notification_undo_confirm"),
            confirm,
        )

    async def _undo_dismissal(self, item: QueueItem) -> None:
        try:
            await undo_dismissal(
                self.store,
                self.bridge,
                item,
                self.journal(),
                now=self.now,
                today=self.today,
                sharing=self.sharing,
            )
        except UndoRefused as exc:
            self._refused(exc.reason, imported=False)
            return
        self.report("notification_undo_returned", True)

    async def _offer_import_undo(self, item: QueueItem) -> None:
        plans: list[ImportUndo] = []

        async def prepare() -> None:
            try:
                plans.append(
                    await prepare_import_undo(
                        self.store,
                        self.bridge,
                        item,
                        self.journal(),
                        now=self.now,
                        sharing=self.sharing,
                    )
                )
            except UndoRefused as exc:
                self._refused(exc.reason, imported=True)

        await self._run(lambda: self.journal_task(prepare))
        journal = self.journal()
        if not plans or journal is None:
            return
        plan = plans[0]
        label = self.journal_label()

        async def confirm(event: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()
            await self._run(lambda: self.journal_task(lambda: self._undo_import(plan)))

        self._confirmation(
            ft.Text(self.tr("notification_undo_import_title")),
            [
                ft.Text(
                    self.tr("notification_undo_import_body", name=label)
                    if label
                    else self.tr("notification_undo_import_body_unnamed")
                ),
                _transaction_card(
                    self.tr, self.language(), plan.transaction, journal.ledger, self.entity_icon
                ),
                ft.Text(self.tr("notification_undo_import_note")),
            ],
            self.tr("notification_undo_confirm"),
            confirm,
        )

    async def _undo_import(self, plan: ImportUndo) -> None:
        try:
            await undo_import(
                self.store,
                self.bridge,
                plan,
                self.journal(),
                now=self.now,
                sharing=self.sharing,
            )
        except UndoRefused as exc:
            self._refused(exc.reason, imported=True)
            return
        except UndoIncomplete as exc:
            self._message(
                "notification_undo_incomplete_title",
                [
                    "notification_undo_incomplete_removed"
                    if exc.removed
                    else "notification_undo_incomplete_unknown"
                ],
            )
            return
        self.report("notification_undo_returned_import", True)

    async def settle(self, *, asked: bool = False) -> None:
        """Complete or drop unfinished undos; explain when asked and nothing can be."""
        try:
            if not self.store.pending_undos():
                return
        except sqlite3.Error:
            logger.exception("Unfinished undos could not be read")
            self.failed()
            return

        async def finish() -> None:
            try:
                settled = await settle_undos(self.store, self.bridge, self.journal(), now=self.now)
            except UndoRefused:
                settled = ()
            for entry in settled:
                if entry.result == "kept":
                    self.report("notification_undo_settled_kept", False)
                elif entry.result == "returned":
                    self.report("notification_undo_returned_import", True)
                else:
                    self.report("notification_undo_settled_closed", False)
            if asked and not settled:
                self._message("notification_undo_incomplete_title", ["notification_undo_unsettled"])

        await self._run(lambda: self.journal_task(finish))

    def _confirmation(
        self,
        title: ft.Control,
        body: list[ft.Control],
        submit: str,
        on_submit: Callable,
    ) -> None:
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=title,
                content=ft.Column(body, tight=True, spacing=12, width=360),
                actions=[
                    ft.TextButton(self.tr("crud_cancel"), on_click=self._close),
                    ft.TextButton(submit, on_click=on_submit),
                ],
            ),
        )

    def _message(self, title: str, keys: list[str], *, operations: bool = False) -> None:
        actions: list[ft.Control] = [
            ft.TextButton(self.tr("notification_undo_ok"), on_click=self._close)
        ]
        if operations:
            actions.append(
                ft.TextButton(
                    self.tr("notification_undo_open_operations"), on_click=self._operations
                )
            )
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=ft.Text(self.tr(title)),
                content=ft.Column(
                    [ft.Text(self.tr(key)) for key in keys], tight=True, spacing=12, width=360
                ),
                actions=actions,
            ),
        )

    def _refused(self, reason: Refusal, *, imported: bool) -> None:
        logger.warning("Undo refused (%s)", reason)
        keys = [f"notification_undo_refused_{reason}", "notification_undo_nothing_changed"]
        by_hand = imported and reason in _BY_HAND
        if by_hand:
            keys.append("notification_undo_by_hand")
        self._message(
            "notification_undo_refused_import_title"
            if imported
            else "notification_undo_refused_title",
            keys,
            operations=by_hand,
        )

    def _close(self, event: ft.Event[ft.TextButton]) -> None:
        self.page.pop_dialog()

    def _operations(self, event: ft.Event[ft.TextButton]) -> None:
        self.page.pop_dialog()
        self.open_operations()
