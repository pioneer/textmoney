"""Explicit notification checking and review queue presentation."""

import asyncio
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import date
from functools import partial
from typing import Literal

import flet as ft

from app.domain.notification_duplicates import DuplicateMatch, notification_duplicates
from app.infrastructure.notification_import import (
    CheckResult,
    RecentOutcomeChange,
    RecentRulePreview,
    check_notifications,
    dismiss_notification,
    journal_identity,
    preview_recent_re_evaluation,
    recent_outcome_changes,
    recover_old_notification,
)
from app.infrastructure.notification_store import (
    Dismissal,
    IncomingNotification,
    NotificationCapacityError,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationAccess,
    NotificationApp,
    NotificationBridgeError,
)
from app.journal import Journal
from app.localization import format_date_compact, format_epoch_compact, translate_plural
from app.notification_sharing import NotificationSharing
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.layout import menu_item
from app.ui.notification_cards import (
    CardContext,
    CardHandlers,
    ImportLine,
    NotificationCards,
)
from app.ui.notification_discard import NotificationDiscardDialog
from app.ui.notification_draft import local_moment
from app.ui.notification_duplicates import NotificationDuplicateSheet
from app.ui.notification_feedback import (
    BannerAction,
    InboxSnackbar,
    banner,
    check_summary,
    empty_state,
    note,
)
from app.ui.notification_journal import open_identity, targets_elsewhere
from app.ui.notification_old_history import NotificationOldHistory
from app.ui.notification_rules import describe_draft_errors, describe_draft_fields
from app.ui.notification_undo import ProcessedActions, movement
from app.ui.operation_summary import EntityIcon, no_entity_icon

logger = logging.getLogger(__name__)
InboxTab = Literal["unprocessed", "processed"]
MAX_INBOX_WIDTH = 720
# Reading the device can take milliseconds, too briefly to show that a check ran.
MINIMUM_CHECK_SECONDS = 0.8


async def _run_directly(action: Callable[[], Awaitable[None]]) -> None:
    await action()


_CHECK_FAILURES = frozenset({"notification_inbox_access_error", "notification_inbox_check_error"})
_TAB_IDS: tuple[InboxTab, ...] = ("unprocessed", "processed")
# Triage order: unresolved saves, money movements, noise to confirm, then the undecided.
_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("notification_inbox_section_attention", ("saving",)),
    ("notification_inbox_section_suggested", ("pending",)),
    ("notification_inbox_section_ignored", ("ignored",)),
    ("notification_inbox_status_unmatched", ("unmatched", "uncertain")),
)
_TAB_STATUSES: dict[InboxTab, tuple[str, ...]] = {
    "unprocessed": tuple(status for _, statuses in _SECTIONS for status in statuses),
    "processed": ("imported", "skipped", "expired", "cleared"),
}


class NotificationInbox:
    def __init__(
        self,
        translate: Callable[..., str],
        bridge: AndroidNotifications,
        store: NotificationStore,
        *,
        page: ft.Page,
        journal: Callable[[], Journal | None],
        on_review: Callable[[QueueItem], None],
        on_rules: Callable[[QueueItem], None],
        on_recovery: Callable[[QueueItem], None],
        on_apply_rules: Callable[[QueueItem], None],
        on_split: Callable[[QueueItem], None],
        on_settings: Callable[[], None],
        on_changed: Callable[[], None],
        on_operations: Callable[[], None] = lambda: None,
        language: Callable[[], str] = lambda: "en",
        on_ai: Callable[[QueueItem], Awaitable[None]] | None = None,
        on_ai_settings: Callable[[], Awaitable[None]] | None = None,
        ai_ready: Callable[[], bool] = lambda: True,
        access: Callable[[], NotificationAccess | None] = lambda: None,
        access_failed: Callable[[], bool] = lambda: False,
        access_loaded: Callable[[], bool] = lambda: True,
        apps: Callable[[], tuple[NotificationApp, ...]] = lambda: (),
        apps_loaded: Callable[[], bool] = lambda: True,
        now: Callable[[], int] = lambda: int(time.time()),
        today: Callable[[], date] = date.today,
        minimum_check_seconds: float = MINIMUM_CHECK_SECONDS,
        entity_icon: EntityIcon = no_entity_icon,
        journal_label: Callable[[], str | None] = lambda: None,
        journal_task: Callable[[Callable[[], Awaitable[None]]], Awaitable[None]] = _run_directly,
        sharing: NotificationSharing | None = None,
        on_sync: Callable[[], Awaitable[None]] | None = None,
        on_combine: Callable[[], None] = lambda: None,
    ) -> None:
        self.tr = translate
        self.sharing = sharing
        self.on_sync = on_sync
        self.on_combine = on_combine
        self.minimum_check_seconds = minimum_check_seconds
        self.bridge = bridge
        self.store = store
        self.page = page
        self.journal = journal
        self.journal_label = journal_label
        self.on_review = on_review
        self.on_rules = on_rules
        self.on_recovery = on_recovery
        self.on_apply_rules = on_apply_rules
        self.on_split = on_split
        self.on_settings = on_settings
        self.on_changed = on_changed
        self.on_operations = on_operations
        self.language = language
        self.entity_icon = entity_icon
        self.on_ai = on_ai
        self.on_ai_settings = on_ai_settings
        self.ai_ready = ai_ready
        self.access = access
        self.access_failed = access_failed
        self.access_loaded = access_loaded
        self.apps = apps
        self.apps_loaded = apps_loaded
        self.now = now
        self.today = today
        self.tab: InboxTab = "unprocessed"
        self.busy = False
        # An undo reads Android and may write the journal; a check waits for it.
        self.working = False
        self._indexing: tuple[Journal, str] | None = None
        # A condition that stays on screen until a later operation replaces it.
        self.failure: str | None = None
        # What "Not now" put aside. Kept in memory only, so a restart asks again.
        self.hidden_changes: frozenset[RecentOutcomeChange] = frozenset()
        self._recent_cache: tuple[tuple[int, int], frozenset[RecentOutcomeChange]] | None = None
        self.title = ft.Text(
            size=18,
            weight=ft.FontWeight.W_600,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.subtitle = ft.Text(
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.operations = ft.IconButton(ft.Icons.ARROW_BACK, on_click=self._operations)
        self.snackbar = InboxSnackbar(page, held_changed=self._held_changed)
        self.processed = ProcessedActions(
            page,
            lambda key, **values: self.tr(key, **values),
            bridge,
            store,
            journal=journal,
            journal_task=journal_task,
            journal_label=journal_label,
            language=lambda: self.language(),
            now=lambda: self.now(),
            today=lambda: self.today(),
            entity_icon=entity_icon,
            hold_delete=self._hold_delete,
            flush=self.snackbar.flush,
            busy=lambda: self.busy,
            working=self._set_working,
            changed=self._processed_changed,
            report=self._report_undo,
            failed=self._storage_failed,
            open_operations=on_operations,
            sharing=sharing,
        )
        self.check = ft.IconButton(ft.Icons.REFRESH, on_click=self._check)
        # Takes the check button's place, so the app bar never shifts while busy.
        self.spinner = ft.Container(
            ft.ProgressRing(width=24, height=24, stroke_width=3),
            width=48,
            height=48,
            alignment=ft.Alignment.CENTER,
            visible=False,
        )
        self.settings_label, self.old_history_label, self.re_evaluate_label = (
            ft.Text(),
            ft.Text(),
            ft.Text(),
        )
        self.settings = menu_item(
            ft.Icons.SETTINGS_OUTLINED, self.settings_label, on_click=self._settings
        )
        self.old_history = menu_item(
            ft.Icons.RESTORE, self.old_history_label, on_click=self._old_history
        )
        self.re_evaluate = menu_item(
            ft.Icons.MANAGE_HISTORY, self.re_evaluate_label, on_click=self._re_evaluate
        )
        self.menu = ft.PopupMenuButton(
            icon=ft.Icons.MORE_VERT,
            menu_position=ft.PopupMenuPosition.UNDER,
            items=[self.settings, self.old_history, self.re_evaluate],
        )
        self.app_bar = ft.Container(
            ft.Row(
                [
                    self.operations,
                    ft.Column(
                        [self.title, self.subtitle],
                        spacing=0,
                        expand=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                    self.check,
                    self.spinner,
                    self.menu,
                ],
                spacing=0,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            height=64,
        )
        self.tab_labels: dict[InboxTab, ft.Text] = {
            tab: ft.Text(max_lines=1, overflow=ft.TextOverflow.ELLIPSIS) for tab in _TAB_IDS
        }
        self.tab_counts: dict[InboxTab, ft.Container] = {
            tab: ft.Container(
                ft.Text(size=11, weight=ft.FontWeight.W_700),
                padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                border_radius=9,
            )
            for tab in _TAB_IDS
        }
        self.tab_items: dict[InboxTab, ft.Tab] = {
            tab: ft.Tab(
                label=ft.Row(
                    [
                        ft.Container(self.tab_labels[tab], expand=True, expand_loose=True),
                        self.tab_counts[tab],
                    ],
                    spacing=6,
                    alignment=ft.MainAxisAlignment.CENTER,
                )
            )
            for tab in _TAB_IDS
        }
        self.tab_bar = ft.TabBar(
            tabs=list(self.tab_items.values()),
            scrollable=False,
            # The default side padding truncates longer labels on a 360 dp screen.
            label_padding=ft.Padding.symmetric(horizontal=4),
        )
        self.tabs = ft.Tabs(
            length=len(_TAB_IDS),
            selected_index=0,
            content=self.tab_bar,
            on_change=self._select_tab,
        )
        self.progress = ft.ProgressBar(bar_height=4, visible=False)
        self.content = ft.ListView(expand=True, padding=ft.Padding.only(top=4, bottom=24))
        self.cards = NotificationCards(
            lambda key, **values: self.tr(key, **values),
            CardHandlers(
                review=self._review,
                skip_suggestion=self._skip_suggestion,
                skip=self._skip,
                accept=self._accept,
                rules=self._rules,
                ai=self._ai if on_ai is not None else None,
                ai_settings=self._ai_settings if on_ai_settings is not None else None,
                recover=self._recover,
                show_duplicates=self._show_duplicates,
                apply_rules=self._apply_rules,
                split=self._split,
                undo=self._undo_processed,
                delete=self._delete_processed,
                finish_undo=self._finish_undo,
                menu_failed=self._menu_failed,
            ),
            language=lambda: self.language(),
            now=lambda: self.now(),
        )
        # Only the list scrolls. Wide screens keep the same column, centred.
        # An aligning container fills its parent's width, which a column would not.
        self.control = ft.Container(
            ft.Container(
                ft.Column(
                    [self.app_bar, self.tabs, self.progress, self.content],
                    spacing=0,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                max_width=MAX_INBOX_WIDTH,
            ),
            alignment=ft.Alignment.TOP_CENTER,
            expand=True,
        )
        self.render()

    def pending_count(self) -> int:
        return self.store.count(("pending", "saving"))

    def focus_available(self) -> None:
        if self._tab_count("unprocessed"):
            self.tab = "unprocessed"

    def _tab_count(self, tab: InboxTab) -> int:
        if self.snackbar.held_ids:
            return len(self._visible(_TAB_STATUSES[tab]))
        return self.store.count(_TAB_STATUSES[tab])

    def _visible(self, statuses: tuple[str, ...]) -> tuple[QueueItem, ...]:
        """Newest first, without notifications that are waiting behind Undo."""
        held = self.snackbar.held_ids
        return tuple(
            item for item in self.store.items(statuses, newest_first=True) if item.id not in held
        )

    def _recent_changes(self) -> frozenset[RecentOutcomeChange]:
        """Recent samples the current rules would sort differently; nothing is written.

        Rendering is frequent, so the samples are matched again only after a write,
        or hourly as they age out of the recent window.
        """
        try:
            now = self.now()
            key = (self.store.change_marker(), now // 3600)
            if self._recent_cache is None or self._recent_cache[0] != key:
                changes = frozenset(recent_outcome_changes(self.store, now=now))
                self._recent_cache = (key, changes)
        except (NotificationStoreError, ValueError):
            logger.warning("Recent notification count was refused")
            return frozenset()
        except sqlite3.Error:
            logger.exception("Recent notification count storage failed")
            return frozenset()
        return self._recent_cache[1]

    def _recent_banner(self) -> ft.Container | None:
        if self.tab != "unprocessed" or not self._configured():
            return None
        held = self.snackbar.held_ids
        changes = tuple(entry for entry in self._recent_changes() if entry.item_id not in held)
        # Samples leaving the set are no news; a new one or a new proposal is.
        if self.hidden_changes.issuperset(changes):
            return None
        return banner(
            "notification_recent_available",
            translate_plural(
                self.language(),
                "notification_recent_available",
                "notification_recent_available.plural",
                len(changes),
            ),
            ft.Icons.MANAGE_HISTORY,
            "info",
            [
                (self.tr("notification_recent_review"), self._re_evaluate, None),
                (self.tr("notification_recent_not_now"), self._hide_recent_changes, None),
            ],
            disabled=self.busy,
        )

    def _hide_recent_changes(self, event: ft.Event) -> None:
        self.hidden_changes = self._recent_changes()
        self.render()

    def render(self) -> None:
        self._render_app_bar()
        self._render_tabs()
        journal = self.journal()
        context = CardContext(
            {app.id: app for app in self.apps()},
            frozenset(self.store.selected_apps()),
            journal.ledger if journal is not None and journal.ready else None,
            self.ai_ready(),
            apps_loaded=self.apps_loaded(),
            entity_icon=self.entity_icon,
            journal_id=open_identity(journal),
            journal_label=self.journal_label(),
            imports=self._import_lines(journal) if self.tab == "processed" else {},
        )
        rows = self._unprocessed(context) if self.tab == "unprocessed" else self._processed(context)
        controls = self._banners(has_items=bool(rows))
        if self.tab == "processed" and rows:
            controls.append(note("processed_note", self.tr("notification_processed_shade_note")))
        controls.extend(rows)
        if not rows:
            controls.append(self._empty())
        self.content.controls = controls
        if self.control.parent is not None:
            self.control.update()

    def _empty(self) -> ft.Container:
        action: ft.Control | None = None
        if self.tab == "processed":
            icon = ft.Icons.HISTORY
            title, message = (
                "notification_inbox_processed_title",
                "notification_inbox_empty_processed",
            )
        elif not self._configured():
            icon = ft.Icons.NOTIFICATIONS_OFF
            title, message = "notification_inbox_setup_title", "notification_inbox_setup"
            action = ft.FilledButton(
                self.tr("notification_inbox_settings"),
                icon=ft.Icons.SETTINGS_OUTLINED,
                on_click=self._settings,
                disabled=self.busy,
            )
        elif self.store.mode() == "background":
            icon = ft.Icons.NOTIFICATIONS_ACTIVE
            title, message = "notification_inbox_caught_up", "notification_inbox_waiting"
        else:
            icon = ft.Icons.DONE_ALL
            title, message = "notification_inbox_caught_up", "notification_inbox_empty_unprocessed"
            action = ft.FilledTonalButton(
                self.tr("notification_inbox_check"),
                icon=ft.Icons.REFRESH,
                on_click=self._check,
                disabled=self.busy,
            )
        return empty_state(message, icon, self.tr(title), self.tr(message), action)

    def _unprocessed(self, context: CardContext) -> list[ft.Control]:
        rows: list[ft.Control] = []
        for title, statuses in _SECTIONS:
            items = self._visible(statuses)
            if not items:
                continue
            # Only an ignore rule's own matches can be confirmed together.
            action = (
                ft.TextButton(
                    self.tr("notification_inbox_accept_all", count=len(items)),
                    icon=ft.Icons.DONE_ALL,
                    data=items,
                    on_click=self._accept_all,
                )
                if statuses == ("ignored",) and len(items) >= 2
                else None
            )
            rows.append(self.cards.section(title, len(items), action))
            rows.extend(self.cards.card(item, context) for item in items)
        return rows

    def _processed(self, context: CardContext) -> list[ft.Control]:
        return self.cards.processed_rows(self._visible(_TAB_STATUSES["processed"]), context)

    def _import_lines(self, journal: Journal | None) -> dict[int, ImportLine]:
        """Name each import's transaction, once the open journal has been indexed."""
        identity = open_identity(journal)
        if journal is None or not journal.ready or identity is None:
            return {}
        imported = tuple(
            item
            for item in self.store.items(("imported",))
            if item.journal_id == identity and item.transaction_fingerprint is not None
        )
        if not imported:
            return {}
        index = journal.known_fingerprints()
        if index is None:
            # Indexing reads the whole journal, so it runs off the interface thread.
            if self._indexing != (journal, journal.source):
                self._indexing = (journal, journal.source)
                self.page.run_task(self._index_journal, journal)
            return {}
        transactions = {entry.id: entry for entry in journal.ledger.transactions}
        lines: dict[int, ImportLine] = {}
        for item in imported:
            matches = index.get(item.transaction_fingerprint or "", ())
            transaction = transactions.get(matches[0]) if matches else None
            if transaction is None:
                lines[item.id] = ImportLine(self.tr("notification_processed_changed"), found=False)
                continue
            shown = movement(transaction, journal.ledger, self.language())
            lines[item.id] = ImportLine(f"{shown.amount} · {shown.title or shown.route.text}")
        return lines

    async def _index_journal(self, journal: Journal) -> None:
        try:
            await journal.fingerprints()
        except Exception:
            # The entries stay listed without their transaction lines.
            logger.exception("Journal could not be indexed for processed notifications")
            return
        self.render()

    def _render_tabs(self) -> None:
        self.tabs.selected_index = _TAB_IDS.index(self.tab)
        for tab in _TAB_IDS:
            self.tab_labels[tab].value = self.tr(f"notification_inbox_tab_{tab}")
            count = self._tab_count(tab)
            pill = self.tab_counts[tab]
            selected = tab == self.tab
            pill.visible = bool(count)
            pill.bgcolor = ft.Colors.PRIMARY if selected else ft.Colors.SECONDARY_CONTAINER
            assert isinstance(pill.content, ft.Text)
            pill.content.value = str(count)
            pill.content.color = (
                ft.Colors.ON_PRIMARY if selected else ft.Colors.ON_SECONDARY_CONTAINER
            )

    def _configured(self) -> bool:
        return self.store.mode() != "off" and bool(self.store.selected_apps())

    def _access_problem(self) -> str | None:
        if not self._configured():
            return None
        if self.access_failed():
            return "notification_settings_bridge_error"
        # No read has finished yet, so there is no problem to report.
        if not self.access_loaded():
            return None
        access = self.access()
        if access is None:
            return "notification_settings_access_unknown"
        if not access.granted:
            return "notification_settings_access_required"
        if not access.connected:
            return "notification_settings_disconnected"
        return None

    def _banners(self, *, has_items: bool) -> list[ft.Control]:
        """Persistent conditions, each with the actions that can resolve it."""
        banners: list[ft.Control] = []
        problem = self._access_problem()
        if problem is not None:
            banners.append(
                banner(
                    problem,
                    self.tr(problem),
                    ft.Icons.NOTIFICATIONS_OFF,
                    "error",
                    [(self.tr("nav_settings"), self._settings, None)],
                    disabled=self.busy,
                )
            )
        elif has_items and not self._configured():
            banners.append(
                banner(
                    "notification_inbox_setup",
                    self.tr("notification_inbox_setup"),
                    ft.Icons.NOTIFICATIONS_OFF,
                    "info",
                    [(self.tr("nav_settings"), self._settings, None)],
                    disabled=self.busy,
                )
            )
        if self.failure is not None:
            banners.append(self._failure_banner())
        banners.extend(self._sharing_banners())
        recent = self._recent_banner()
        if recent is not None:
            banners.append(recent)
        expired = self.store.expired_count()
        if self.tab == "unprocessed" and expired:
            banners.append(
                banner(
                    "notification_inbox_expired",
                    self.tr("notification_inbox_expired", count=expired),
                    ft.Icons.HOURGLASS_DISABLED,
                    "warning",
                    [
                        (
                            self.tr("notification_inbox_acknowledge_expired"),
                            self._acknowledge_expired,
                            expired,
                        )
                    ],
                    disabled=self.busy,
                )
            )
        return banners

    def _sharing_banners(self) -> list[ft.Control]:
        if self.sharing is None or not self.sharing.status.attached:
            return []
        status = self.sharing.status
        banners: list[ft.Control] = []
        if status.problem is not None:
            key = f"notification_sharing_problem_{status.problem}"
            banners.append(
                banner(
                    key,
                    self.tr(key),
                    ft.Icons.SYNC_PROBLEM,
                    "warning",
                    [(self.tr("notification_sharing_refresh"), self._retry_sharing, None)],
                    disabled=self.busy,
                )
            )
        elif status.unpublished:
            banners.append(
                banner(
                    "notification_sharing_unpublished",
                    self.tr("notification_sharing_unpublished"),
                    ft.Icons.SYNC_PROBLEM,
                    "warning",
                    [(self.tr("notification_inbox_retry"), self._retry_sharing, None)],
                    disabled=self.busy,
                )
            )
        # The folder has other rules; until merging, this install publishes nothing.
        if status.needs_combine:
            banners.append(
                banner(
                    "notification_sharing_not_combined",
                    self.tr("notification_sharing_not_combined"),
                    ft.Icons.MERGE,
                    "info",
                    [(self.tr("notification_combine_review"), self._combine, None)],
                    disabled=self.busy or status.problem is not None,
                )
            )
        return banners

    async def _retry_sharing(self, event: ft.Event) -> None:
        if self.on_sync is not None:
            await self.on_sync()
        self.render()

    def _combine(self, event: ft.Event) -> None:
        self.on_combine()

    def _failure_banner(self) -> ft.Container:
        key = self.failure
        assert key is not None
        capacity = key == "notification_inbox_capacity"
        actions: list[BannerAction] = []
        if key in _CHECK_FAILURES or key == "notification_recent_failed":
            actions.append((self.tr("nav_settings"), self._settings, None))
        if key in _CHECK_FAILURES:
            actions.append((self.tr("notification_inbox_retry"), self._check, None))
        return banner(
            key,
            self.tr(key),
            ft.Icons.WARNING_AMBER if capacity else ft.Icons.ERROR_OUTLINE,
            "warning" if capacity else "error",
            actions,
            disabled=self.busy,
        )

    def _succeeded(self, key: str, **values: object) -> None:
        """A completed operation clears the last failure and reports briefly."""
        self.failure = None
        self.snackbar.show(self.tr(key, **values))

    def _storage_failed(self) -> None:
        """Report a failed write even when the queue cannot be read back."""
        self.failure = "notification_inbox_storage_error"
        try:
            self.render()
        except sqlite3.Error:
            logger.exception("Notification inbox could not be redrawn")
            self.content.controls.insert(0, self._failure_banner())
            if self.control.parent is not None:
                self.control.update()

    def leave(self) -> None:
        """Write what waits behind Undo: the inbox is going out of view."""
        self.snackbar.leave()

    def _write_dismissed(self, decision: Dismissal, items: tuple[QueueItem, ...]) -> None:
        """Erase captured content now that Undo is no longer offered."""
        self._write_held(
            items, lambda item: dismiss_notification(self.store, item, decision, now=self.now())
        )

    def _write_deleted(self, items: tuple[QueueItem, ...]) -> None:
        self._write_held(
            items,
            lambda item: self.store.hide(item.id, snapshot=item.review_snapshot, now=self.now()),
        )

    def _write_held(self, items: tuple[QueueItem, ...], write: Callable[[QueueItem], None]) -> None:
        """Write a held batch.

        A refused or failed write leaves its notification in the store, so the
        card returns beside the reason.
        """
        storage_failed = False
        for item in items:
            try:
                write(item)
            except NotificationStoreError:
                logger.warning("Processing a held notification was refused")
                self.failure = "notification_inbox_changed"
            except sqlite3.Error:
                logger.exception("Processing a held notification failed in storage")
                storage_failed = True
        if storage_failed:
            self._storage_failed()
            return
        self.render()
        self.on_changed()

    def _held_changed(self) -> None:
        self.render()
        self.on_changed()

    def _render_app_bar(self) -> None:
        configured = self._configured()
        self.title.value = self.tr("notification_inbox_short_title")
        self.subtitle.value = self._subtitle(configured)
        self.operations.tooltip = self.tr("nav_transactions")
        self.check.tooltip = self.tr("notification_inbox_check")
        self.check.disabled = self.busy or self.working or not configured
        self.check.visible = not self.busy
        self.spinner.visible = self.busy
        self.progress.visible = self.busy or self.working
        self.progress.semantics_label = self.tr("notification_inbox_checking")
        self.menu.tooltip = self.tr("nav_more")
        self.settings_label.value = self.tr("notification_inbox_settings")
        self.settings.disabled = self.busy
        self.old_history_label.value = self.tr("notification_inbox_menu_older")
        self.old_history.disabled = self.busy or not configured
        self.re_evaluate_label.value = self.tr("notification_inbox_menu_reapply")
        self.re_evaluate.disabled = self.busy

    def _subtitle(self, configured: bool) -> str:
        if self.busy:
            return self.tr("notification_inbox_checking")
        if self.failure in _CHECK_FAILURES:
            return self.tr("notification_inbox_check_failed")
        if not configured:
            return self.tr("notification_inbox_not_set_up")
        checked = self.store.last_checked()
        if checked is None:
            return self.tr(
                "notification_inbox_background_on"
                if self.store.mode() == "background"
                else "notification_inbox_never_checked"
            )
        moment = local_moment(checked)
        clock = f"{moment:%H:%M}"
        age = (local_moment(self.now()).date() - moment.date()).days
        if age == 0:
            return self.tr("notification_inbox_checked_today", time=clock)
        if age == 1:
            return self.tr("notification_inbox_checked_yesterday", time=clock)
        return self.tr(
            "notification_inbox_checked_on",
            date=format_date_compact(moment.date(), self.language()),
            time=clock,
        )

    async def _check(self, event: ft.Event) -> None:
        if self.busy or self.working:
            return
        self.busy = True
        self.failure = None
        self.render()
        result: CheckResult | None = None
        started = time.monotonic()
        try:
            result = await self._run_check()
            remaining = self.minimum_check_seconds - (time.monotonic() - started)
            await asyncio.sleep(max(0.0, remaining))
        finally:
            self.busy = False
            self.render()
            self.on_changed()
        if result is not None:
            self.snackbar.show(check_summary(self.language(), result))
            await self.processed.settle()

    async def _run_check(self) -> CheckResult | None:
        """Check once, turning each expected failure into its persistent notice."""
        result: CheckResult | None = None
        try:
            if self.sharing is not None:
                # Decisions made elsewhere must be known before anything is recorded.
                await self.sharing.sync()
            journal = self.journal()
            ready = journal is not None and journal.ready
            result = await check_notifications(
                self.bridge,
                self.store,
                journal.ledger if ready and journal else None,
                now=self.now(),
                today=journal.today() if ready and journal else self.today(),
                journal_id=journal_identity(journal) if ready and journal else None,
                # Recording could change a held notification and spoil its write.
                before_intake=self.snackbar.flush,
            )
            if result.capacity and self.failure is None:
                self.failure = "notification_inbox_capacity"
            self.focus_available()
        except NotificationBridgeError as exc:
            logger.warning("Notification check failed (code=%s)", exc.code)
            self.failure = "notification_inbox_access_error"
        except (NotificationStoreError, ValueError):
            logger.warning("Notification check was refused")
            self.failure = "notification_inbox_check_error"
        except sqlite3.Error:
            logger.exception("Notification check storage failed")
            self.failure = "notification_inbox_check_error"
        return result

    def _skip_suggestion(self, event: ft.Event) -> None:
        """Leaving a money movement unsaved is confirmed, never merely undoable."""
        item: QueueItem = event.control.data
        duplicates = self._duplicates(item)
        if duplicates:
            self._open_duplicate_sheet(item, duplicates)
            return
        NotificationDiscardDialog(
            self.page,
            self.tr,
            item,
            describe_draft_errors(self.tr, item.draft),
            on_review=self.open_review,
            on_discard=self._discard,
        ).open()

    def _discard(self, item: QueueItem) -> None:
        try:
            dismiss_notification(self.store, item, "skipped", now=self.now())
        except NotificationStoreError:
            logger.warning("Marking a notification processed was refused")
            self.failure = "notification_inbox_changed"
        except sqlite3.Error:
            logger.exception("Marking a notification processed failed in storage")
            self._storage_failed()
            return
        else:
            self._succeeded("notification_inbox_marked_processed")
        self.render()
        self.on_changed()

    def _accept(self, event: ft.Event) -> None:
        self._hold((event.control.data,), "accepted", self.tr("notification_inbox_accepted"))

    def _accept_all(self, event: ft.Event) -> None:
        items: tuple[QueueItem, ...] = event.control.data
        message = translate_plural(
            self.language(),
            "notification_inbox_accepted_count",
            "notification_inbox_accepted_count.plural",
            len(items),
        )
        self._hold(items, "accepted", message)

    def _skip(self, event: ft.Event) -> None:
        self._hold((event.control.data,), "skipped", self.tr("notification_inbox_skipped"))

    def _hold(self, items: tuple[QueueItem, ...], decision: Dismissal, message: str) -> None:
        """Take notifications off the list now; they are written after Undo expires."""
        self.failure = None
        self.snackbar.hold(
            items,
            message,
            undo=self.tr("notification_inbox_undo"),
            write=partial(self._write_dismissed, decision),
        )

    def _hold_delete(self, item: QueueItem) -> None:
        self.failure = None
        self.snackbar.hold(
            (item,),
            self.tr("notification_delete_done"),
            undo=self.tr("notification_inbox_undo"),
            write=self._write_deleted,
        )

    def _delete_processed(self, event: ft.Event) -> None:
        self.processed.delete(event.control.data)

    async def _undo_processed(self, event: ft.Event) -> None:
        await self.processed.undo(event.control.data)

    async def _finish_undo(self, event: ft.Event) -> None:
        await self.processed.settle(asked=True)

    def _menu_failed(self) -> None:
        self.failure = "notification_inbox_changed"
        self.render()

    def _set_working(self, working: bool) -> None:
        self.working = working
        self.render()

    def _processed_changed(self) -> None:
        self.render()
        self.on_changed()

    def _report_undo(self, key: str, returned: bool) -> None:
        self.failure = None
        self.snackbar.show(
            self.tr(key),
            action=(self.tr("notification_undo_show"), self._show_unprocessed)
            if returned
            else None,
        )

    def _show_unprocessed(self) -> None:
        self.tab = "unprocessed"
        self.render()
        if self.content.parent is not None:
            self.page.run_task(self._scroll_to_top)

    def _select_tab(self, event: ft.Event[ft.Tabs]) -> None:
        self.tab = _TAB_IDS[event.control.selected_index]
        self.render()
        # Both tabs share one list; a new tab starts at its top.
        if self.content.parent is not None:
            self.page.run_task(self._scroll_to_top)

    async def _scroll_to_top(self) -> None:
        await self.content.scroll_to(offset=0, duration=0)

    async def _old_history(self, event: ft.Event) -> None:
        if self.busy:
            return
        self.busy = True
        self.failure = None
        self.render()
        try:
            selected = self.store.selected_apps()
            if self.store.mode() == "off" or not selected:
                raise NotificationStoreError("Enable checking and select source apps.")
            visible = await self.bridge.active(selected)
            candidates = self.store.old_recovery_candidates(visible, now=self.now())
            if not candidates:
                self._succeeded("notification_old_empty")
            else:
                NotificationOldHistory(
                    self.page,
                    self.tr,
                    candidates,
                    recover=self._recover_notification,
                    language=self.language,
                    on_recovered=self._old_recovered,
                ).open()
        except NotificationBridgeError as exc:
            logger.warning("Old notification lookup failed (code=%s)", exc.code)
            self.failure = "notification_inbox_access_error"
        except NotificationStoreError:
            logger.warning("Old notification lookup was refused")
            self.failure = "notification_inbox_check_error"
        except sqlite3.Error:
            logger.exception("Old notification lookup storage failed")
            self.failure = "notification_inbox_check_error"
        finally:
            self.busy = False
            self.render()

    def _recover_notification(self, notification: IncomingNotification) -> int:
        """Recover against the journal as it is when the user confirms."""
        journal = self.journal()
        ready = journal is not None and journal.ready
        return recover_old_notification(
            self.store,
            notification,
            journal.ledger if ready and journal else None,
            now=self.now(),
            today=journal.today() if ready and journal else self.today(),
            journal_id=journal_identity(journal) if ready and journal else None,
        )

    def _old_recovered(self) -> None:
        self.tab = "unprocessed"
        self._succeeded("notification_old_recovered")
        self.render()
        self.on_changed()

    def _re_evaluate(self, event: ft.Event) -> None:
        if self.busy:
            return
        self.failure = None
        # The preview must not offer to revive a notification that is on its way out.
        self.snackbar.flush()
        # The preview is computed afresh, so the banner's count is too.
        self._recent_cache = None
        try:
            journal = self.journal()
            ready = journal is not None and journal.ready
            journal_id = journal_identity(journal) if ready and journal else None
            source = journal.source if ready and journal else None
            previews = preview_recent_re_evaluation(
                self.store,
                journal.ledger if ready and journal else None,
                now=self.now(),
                today=journal.today() if ready and journal else self.today(),
                journal_id=journal_id,
            )
            if not previews:
                self.snackbar.show(self.tr("notification_recent_empty"))
                self.render()
                return
            NotificationRecentPreview(
                self.page,
                self.tr,
                self.store,
                previews,
                now=self.now,
                language=self.language,
                journal=self.journal,
                journal_snapshot=(journal_id, source)
                if journal_id and source is not None
                else None,
                on_applied=self._recent_applied,
                app_names={app.id: app.name for app in self.apps()},
            ).open()
        except (NotificationStoreError, ValueError):
            logger.warning("Recent notification preview was refused")
            self.failure = "notification_recent_failed"
            self.render()
        except sqlite3.Error:
            logger.exception("Recent notification preview storage failed")
            self.failure = "notification_recent_failed"
            self.render()

    def _recent_applied(self) -> None:
        self.hidden_changes = frozenset()
        self._succeeded("notification_recent_applied")
        self.render()
        self.on_changed()

    def _settings(self, event: ft.Event) -> None:
        self.on_settings()

    def _operations(self, event: ft.Event) -> None:
        self.on_operations()

    def _review(self, event: ft.Event) -> None:
        self.open_review(event.control.data)

    def open_review(self, item: QueueItem) -> None:
        """Review a suggestion, first showing journal transactions it may repeat."""
        duplicates = self._duplicates(item)
        if duplicates:
            self._open_duplicate_sheet(item, duplicates)
            return
        self.on_review(item)

    def _duplicates(self, item: QueueItem) -> tuple[DuplicateMatch, ...]:
        journal = self.journal()
        if journal is None or not journal.ready or targets_elsewhere(item, open_identity(journal)):
            return ()
        return notification_duplicates(journal.ledger, item.draft)

    def _show_duplicates(self, event: ft.Event[ft.Container]) -> None:
        item, matches = event.control.data
        self._open_duplicate_sheet(item, matches)

    def _open_duplicate_sheet(self, item: QueueItem, matches: tuple[DuplicateMatch, ...]) -> None:
        journal = self.journal()
        account_names = (
            {account.id: account.name for account in journal.ledger.accounts}
            if journal is not None and journal.ready
            else {}
        )
        NotificationDuplicateSheet(
            self.page,
            self.tr,
            self.store,
            item,
            matches,
            account_names,
            language=self.language,
            on_review=self.on_review,
            on_changed=self._duplicate_changed,
            now=self.now,
        ).open()

    def _duplicate_changed(self) -> None:
        self._succeeded("notification_inbox_marked_processed")
        self.render()
        self.on_changed()

    def _rules(self, event: ft.Event) -> None:
        self.on_rules(event.control.data)

    async def _ai(self, event: ft.Event) -> None:
        if self.on_ai is not None and self.ai_ready():
            await self.on_ai(event.control.data)

    async def _ai_settings(self, event: ft.Event) -> None:
        if self.on_ai_settings is not None:
            await self.on_ai_settings()

    def _recover(self, event: ft.Event) -> None:
        self.on_recovery(event.control.data)

    def _apply_rules(self, event: ft.Event) -> None:
        item: QueueItem = event.control.data
        # Re-evaluating writes what an Undo is still holding.
        self.snackbar.flush()
        self.on_apply_rules(item)

    def _split(self, event: ft.Event) -> None:
        item: QueueItem = event.control.data
        self.snackbar.flush()
        self.on_split(item)

    def _acknowledge_expired(self, event: ft.Event[ft.TextButton]) -> None:
        try:
            self.store.acknowledge_expired(event.control.data)
        except NotificationStoreError:
            logger.warning("Expired notification acknowledgement was refused")
            self.failure = "notification_inbox_expired_changed"
        except sqlite3.Error:
            logger.exception("Expired notification acknowledgement storage failed")
            self._storage_failed()
            return
        else:
            self.failure = None
        self.render()
        self.on_changed()


class NotificationRecentPreview:
    """Review changed recent outcomes before applying them atomically."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        store: NotificationStore,
        previews: tuple[RecentRulePreview, ...],
        *,
        now: Callable[[], int],
        language: Callable[[], str] = lambda: "en",
        journal: Callable[[], Journal | None],
        journal_snapshot: tuple[str, str] | None,
        on_applied: Callable[[], None],
        app_names: Mapping[str, str] | None = None,
    ) -> None:
        self.page = page
        self.tr = translate
        self.store = store
        self.previews = previews
        self.now = now
        self.language = language
        self.journal = journal
        self.journal_snapshot = journal_snapshot
        self.on_applied = on_applied
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.confirm = ft.TextButton(self.tr("notification_recent_confirm"), on_click=self._confirm)
        details: list[ft.Control] = [
            ft.Text(self.tr("notification_recent_help")),
            ft.Text(self.tr("notification_recent_count", count=len(previews))),
        ]
        for entry in previews:
            item, evaluation = entry.item, entry.preview.evaluation
            timestamp = format_epoch_compact(item.posted, self.language())
            details.extend(
                [
                    ft.Text(
                        f"{(app_names or {}).get(item.app_id) or item.app_id} · {timestamp}",
                        weight=ft.FontWeight.W_600,
                    ),
                    ft.Text(
                        self.tr(
                            "notification_recent_transition",
                            before=self.tr(f"notification_inbox_status_{item.status}"),
                            after=self.tr(f"notification_inbox_status_{evaluation.outcome}"),
                        )
                    ),
                    ft.Text(
                        self.tr(
                            "notification_recent_previous_rule",
                            name=item.rule_name or self.tr("notification_no_rule"),
                        )
                    ),
                    ft.Text(
                        self.tr(
                            "notification_apply_winner",
                            name=evaluation.rule_name or self.tr("notification_no_rule"),
                        )
                    ),
                ]
            )
            details.extend(
                ft.Text(part, selectable=True)
                for part in (item.title, item.body)
                if part is not None
            )
            details.extend(
                ft.Text(value, selectable=True)
                for value in describe_draft_fields(self.tr, evaluation.draft)
            )
            errors = describe_draft_errors(self.tr, evaluation.draft)
            if errors:
                details.append(
                    ft.Text(self.tr("notification_rule_test_errors", errors="; ".join(errors)))
                )
        details.append(self.status)
        self.form = ft.Column(details, spacing=10)
        self.dialog: EditorDialog | None = None

    def open(self) -> EditorDialog:
        self.dialog = EditorDialog(
            self.tr("notification_recent_title"),
            self.form,
            [self.cancel, self.confirm],
            compact=lambda: (self.page.width or 600) <= 599,
            cancel_on_back=self._close,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> None:
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _confirm(self, event: ft.Event) -> None:
        try:
            current = self.journal()
            snapshot = (
                (journal_identity(current), current.source)
                if current is not None and current.ready
                else None
            )
            if snapshot != self.journal_snapshot:
                raise NotificationStoreError("Selected journal changed; preview again.")
            self.store.apply_recent_evaluations(
                tuple(
                    (entry.item.id, entry.preview.snapshot, entry.preview.evaluation)
                    for entry in self.previews
                ),
                now=self.now(),
            )
        except NotificationCapacityError:
            logger.warning("Recent notification application exceeded pending capacity")
            self.status.value = self.tr("notification_inbox_capacity")
        except (NotificationStoreError, ValueError):
            logger.warning("Recent notification application was refused")
            self.status.value = self.tr("notification_recent_failed")
        except sqlite3.Error:
            logger.exception("Recent notification application storage failed")
            self.status.value = self.tr("notification_recent_failed")
        else:
            self._close()
            self.on_applied()
            return
        if self.dialog and self.dialog.parent is not None:
            self.dialog.update()
