"""Explicit notification checking and review queue presentation."""

import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Literal

import flet as ft

from app.domain.ledger import LedgerError
from app.domain.notification_duplicates import DuplicateMatch, notification_duplicates
from app.infrastructure.notification_import import (
    RecentRulePreview,
    check_notifications,
    journal_identity,
    preview_recent_re_evaluation,
)
from app.infrastructure.notification_store import (
    DAY,
    PENDING_AGE,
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
from app.localization import format_epoch_compact
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.notification_discard import NotificationDiscardDialog, review_label_key
from app.ui.notification_duplicates import NotificationDuplicateSheet
from app.ui.notification_old_history import NotificationOldHistory
from app.ui.notification_rules import describe_draft_errors, describe_draft_fields
from app.ui.notification_text import compact_notification_text

logger = logging.getLogger(__name__)
InboxTab = Literal["unprocessed", "processed"]
_TAB_IDS: tuple[InboxTab, ...] = ("unprocessed", "processed")
# Groups are listed in order, so newer samples never bury suggestions awaiting review.
_TAB_STATUS_GROUPS: dict[InboxTab, tuple[tuple[str, ...], ...]] = {
    "unprocessed": (("pending", "saving"), ("unmatched", "ignored", "uncertain")),
    "processed": (("imported", "skipped", "expired", "cleared"),),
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
        on_settings: Callable[[], None],
        on_changed: Callable[[], None],
        on_operations: Callable[[], None] = lambda: None,
        language: Callable[[], str] = lambda: "en",
        on_ai: Callable[[QueueItem], Awaitable[None]] | None = None,
        access: Callable[[], NotificationAccess | None] = lambda: None,
        access_failed: Callable[[], bool] = lambda: False,
        apps: Callable[[], tuple[NotificationApp, ...]] = lambda: (),
        now: Callable[[], int] = lambda: int(time.time()),
        today: Callable[[], date] = date.today,
    ) -> None:
        self.tr = translate
        self.bridge = bridge
        self.store = store
        self.page = page
        self.journal = journal
        self.on_review = on_review
        self.on_rules = on_rules
        self.on_recovery = on_recovery
        self.on_settings = on_settings
        self.on_changed = on_changed
        self.on_operations = on_operations
        self.language = language
        self.on_ai = on_ai
        self.access = access
        self.access_failed = access_failed
        self.apps = apps
        self.now = now
        self.today = today
        self.tab: InboxTab = "unprocessed"
        self.busy = False
        self.notice: str | None = None
        self.title = ft.Text(size=20, weight=ft.FontWeight.W_600)
        self.operations = ft.TextButton(icon=ft.Icons.ARROW_BACK, on_click=self._operations)
        self.status = ft.Text(selectable=True)
        self.access_status = ft.Text(selectable=True)
        self.check = ft.Button(on_click=self._check)
        self.settings = ft.TextButton(on_click=self._settings)
        self.old_history = ft.TextButton(on_click=self._old_history)
        self.re_evaluate = ft.TextButton(on_click=self._re_evaluate)
        self.tab_items: dict[InboxTab, ft.Tab] = {tab: ft.Tab() for tab in _TAB_IDS}
        self.tab_bar = ft.TabBar(tabs=list(self.tab_items.values()), scrollable=True)
        self.tabs = ft.Tabs(
            length=len(_TAB_IDS),
            selected_index=0,
            content=self.tab_bar,
            on_change=self._select_tab,
        )
        self.content = ft.Column(spacing=6)
        self.control = ft.Column(
            [
                ft.Row(
                    [self.operations, self.title], vertical_alignment=ft.CrossAxisAlignment.CENTER
                ),
                ft.Row([self.check, self.settings, self.old_history, self.re_evaluate], wrap=True),
                self.status,
                self.access_status,
                self.tabs,
                self.content,
            ],
            spacing=8,
        )
        self.render()

    def pending_count(self) -> int:
        return self.store.count(("pending", "saving"))

    def focus_available(self) -> None:
        if self._tab_count("unprocessed"):
            self.tab = "unprocessed"

    def _tab_count(self, tab: InboxTab) -> int:
        return sum(self.store.count(statuses) for statuses in _TAB_STATUS_GROUPS[tab])

    def apply_current_rules(self) -> None:
        if not self.store.count(("unmatched", "ignored")):
            return
        try:
            journal = self.journal()
            ready = journal is not None and journal.ready
            previews = preview_recent_re_evaluation(
                self.store,
                journal.ledger if ready and journal else None,
                now=self.now(),
                today=journal.today() if ready and journal else self.today(),
                journal_id=journal_identity(journal) if ready and journal else None,
            )
            if not previews:
                return
            self.store.apply_recent_evaluations(
                tuple(
                    (entry.item.id, entry.preview.snapshot, entry.preview.evaluation)
                    for entry in previews
                ),
                now=self.now(),
            )
        except NotificationCapacityError:
            logger.warning("Current-rule application exceeded pending capacity")
            self.notice = "notification_inbox_capacity"
        except (LedgerError, NotificationStoreError, ValueError):
            logger.warning("Current-rule application was refused")
            self.notice = "notification_recent_failed"
        except sqlite3.Error:
            logger.exception("Current-rule application storage failed")
            self.notice = "notification_recent_failed"
        else:
            self.notice = "notification_recent_applied"
            self.focus_available()
            self.on_changed()

    def render(self) -> None:
        self.title.value = self.tr("notification_inbox_title")
        self.operations.content = self.tr("nav_transactions")
        self.check.content = self.tr("notification_inbox_check")
        self.check.disabled = (
            self.busy or self.store.mode() == "off" or not self.store.selected_apps()
        )
        self.settings.content = self.tr("notification_inbox_settings")
        self.settings.disabled = self.busy
        self.old_history.content = self.tr("notification_old_title")
        self.old_history.disabled = self.check.disabled
        self.re_evaluate.content = self.tr("notification_recent_title")
        self.re_evaluate.disabled = self.busy
        for tab, tab_control in self.tab_items.items():
            label = self.tr(f"notification_inbox_tab_{tab}")
            count = self._tab_count(tab)
            tab_control.label = f"{label} ({count})" if count else label
        self.tabs.selected_index = _TAB_IDS.index(self.tab)
        if self.notice:
            self.status.value = self.tr(self.notice)
        elif self.store.mode() == "off" or not self.store.selected_apps():
            self.status.value = self.tr("notification_inbox_setup")
        else:
            self.status.value = ""
        access = self.access()
        access_key = None
        if self.store.mode() != "off" and self.store.selected_apps():
            if self.access_failed():
                access_key = "notification_settings_bridge_error"
            elif access is None:
                access_key = "notification_settings_access_unknown"
            elif not access.granted:
                access_key = "notification_settings_access_required"
            elif not access.connected:
                access_key = "notification_settings_disconnected"
        self.access_status.value = self.tr(access_key) if access_key else ""
        items = tuple(
            item
            for statuses in _TAB_STATUS_GROUPS[self.tab]
            for item in self.store.items(statuses, newest_first=True)
        )
        controls: list[ft.Control] = []
        expired = self.store.expired_count()
        if self.tab == "unprocessed" and expired:
            controls.append(
                ft.Row(
                    [
                        ft.Text(self.tr("notification_inbox_expired", count=expired)),
                        ft.TextButton(
                            self.tr("notification_inbox_acknowledge_expired"),
                            data=expired,
                            disabled=self.busy,
                            on_click=self._acknowledge_expired,
                        ),
                    ],
                    wrap=True,
                )
            )
        selected = set(self.store.selected_apps())
        apps = {app.id: app for app in self.apps()}
        journal = self.journal()
        ledger = journal.ledger if journal is not None and journal.ready else None
        account_names = {account.id: account.name for account in ledger.accounts} if ledger else {}
        category_names = (
            {category.id: category.name for category in ledger.categories} if ledger else {}
        )
        for item in items:
            app = apps.get(item.app_id)
            name = app.name if app is not None else None
            source = name or item.app_id
            status = self.tr(
                "notification_inbox_match_caught"
                if item.status == "pending"
                else f"notification_inbox_status_{item.status}"
            )
            app_identity: list[ft.Control] = []
            if app is not None and app.icon is not None:
                app_identity.append(
                    ft.Image(
                        src=app.icon,
                        width=24,
                        height=24,
                        border_radius=5,
                        semantics_label=source,
                    )
                )
            else:
                app_identity.append(
                    ft.Icon(ft.Icons.APPS, size=20, color=ft.Colors.ON_SURFACE_VARIANT)
                )
            app_identity.extend(
                [
                    ft.Text(
                        source,
                        size=15,
                        weight=ft.FontWeight.W_600,
                        max_lines=1,
                        expand=True,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    ft.Text(
                        format_epoch_compact(item.posted, self.language()),
                        size=11,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ]
            )
            header: list[ft.Control] = [
                ft.Row(
                    app_identity,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
            header.append(self._status_chip(status, item.status))
            details: list[ft.Control] = [
                *header,
            ]
            duplicates = (
                notification_duplicates(ledger, item.draft)
                if ledger is not None and item.status == "pending"
                else ()
            )
            if duplicates:
                details.append(self._duplicate_indicator(item, duplicates))
            if item.rule_name:
                details.append(
                    ft.Row(
                        [
                            ft.Text(
                                self.tr("notification_inbox_rule_label"),
                                size=12,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Text(
                                item.rule_name,
                                size=12,
                                weight=ft.FontWeight.W_600,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                        ],
                        wrap=True,
                        spacing=4,
                    )
                )
            if item.stale_rule:
                details.append(
                    ft.Text(
                        self.tr("notification_inbox_stale_rule"),
                        size=11,
                        color=ft.Colors.ERROR,
                    )
                )
            if item.changed:
                details.append(
                    ft.Text(
                        self.tr("notification_inbox_changed_source"),
                        size=11,
                        color=ft.Colors.ERROR,
                    )
                )
            if item.status == "pending" and item.first_seen + PENDING_AGE - self.now() <= 7 * DAY:
                details.append(
                    ft.Text(
                        self.tr("notification_inbox_expiring"),
                        size=11,
                        color=ft.Colors.ERROR,
                    )
                )
            # Selection comes from the surrounding SelectionArea: Flet's selectable
            # text always occupies max_lines, which leaves empty lines in the card.
            source_content: list[ft.Control] = []
            title = compact_notification_text(item.title)
            body = compact_notification_text(item.body)
            if title:
                source_content.append(
                    ft.Text(
                        title,
                        size=13,
                        weight=ft.FontWeight.W_600,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                )
            if body:
                source_content.append(
                    ft.Text(
                        body,
                        size=13,
                        max_lines=4,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    )
                )
            elif item.status in ("pending", "unmatched", "ignored", "uncertain"):
                source_content.append(
                    ft.Text(self.tr("notification_inbox_body_unavailable"), size=12)
                )
            if source_content:
                details.append(
                    ft.Container(
                        content=ft.SelectionArea(
                            content=ft.Column(source_content, spacing=0, tight=True)
                        ),
                        padding=10,
                        bgcolor=ft.Colors.SURFACE_DIM,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        border_radius=8,
                    )
                )
            errors: list[str] = []
            if item.status == "pending":
                details.extend(
                    ft.Text(
                        value,
                        size=12,
                        selectable=True,
                    )
                    for value in self._draft_fields(item.draft, account_names, category_names)
                )
                errors = describe_draft_errors(self.tr, item.draft)
                if errors:
                    details.append(self._needs_input(item, errors))
            ai = (
                self._action(
                    ft.Icons.AUTO_AWESOME,
                    self.tr("notification_ai_title"),
                    item,
                    self._ai,
                )
                if self.on_ai is not None
                and item.status in ("pending", "unmatched", "ignored", "uncertain")
                and item.app_id in selected
                and (item.title is not None or item.body is not None)
                else None
            )
            if item.status == "pending":
                details.extend(self._suggestion_actions(item, errors, ai))
            else:
                actions: list[ft.Control] = []
                if item.status == "saving":
                    actions = [
                        self._action(
                            ft.Icons.HISTORY,
                            self.tr("notification_inbox_recover"),
                            item,
                            self._recover,
                        )
                    ]
                elif item.status in ("unmatched", "ignored", "uncertain") and (
                    item.title is not None or item.body is not None
                ):
                    actions = [
                        self._action(
                            ft.Icons.ADD_CIRCLE_OUTLINE,
                            self.tr("notification_inbox_rule"),
                            item,
                            self._rules,
                            disabled=item.app_id not in selected,
                        )
                    ]
                if actions:
                    if ai is not None:
                        actions.append(ai)
                    details.append(
                        ft.Row(
                            actions,
                            alignment=ft.MainAxisAlignment.END,
                            wrap=True,
                            spacing=0,
                        )
                    )
                if item.status in ("unmatched", "ignored", "uncertain"):
                    details.append(
                        ft.OutlinedButton(
                            self.tr("notification_inbox_mark_processed"),
                            icon=ft.Icons.TASK_ALT,
                            data=item,
                            on_click=self._mark_processed,
                        )
                    )
            card = ft.Container(
                content=ft.Column(details, spacing=2),
                padding=12,
                border_radius=12,
                clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            )
            self._style_card(card, item.status)
            controls.append(card)
        if not items:
            key = (
                "notification_inbox_waiting"
                if self.tab == "unprocessed" and self.store.mode() == "background"
                else f"notification_inbox_empty_{self.tab}"
            )
            controls.append(ft.Text(self.tr(key)))
        self.content.controls = controls
        if self.control.parent is not None:
            self.control.update()

    def _status_chip(self, label: str, status: str) -> ft.Container:
        colors = self._status_colors(status)
        return ft.Container(
            content=ft.Text(
                label,
                size=11,
                weight=ft.FontWeight.W_600,
                max_lines=2,
                overflow=ft.TextOverflow.ELLIPSIS,
                color=colors[1],
            ),
            padding=ft.Padding.symmetric(horizontal=8, vertical=4),
            bgcolor=colors[0],
            border_radius=12,
        )

    @staticmethod
    def _status_colors(status: str) -> tuple[ft.ColorValue, ft.ColorValue]:
        if status in ("pending", "imported"):
            return ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER
        if status == "unmatched":
            return ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER
        if status == "uncertain":
            return ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER
        if status == "saving":
            return ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER
        return ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT

    @staticmethod
    def _style_card(card: ft.Container, status: str) -> None:
        if status in ("pending", "imported"):
            card.bgcolor = ft.Colors.SURFACE
            card.border = ft.Border.all(1, ft.Colors.PRIMARY)
        elif status == "unmatched":
            card.bgcolor = ft.Colors.SURFACE
            card.border = ft.Border.all(1, ft.Colors.ERROR)
        elif status == "uncertain":
            card.bgcolor = ft.Colors.SURFACE
            card.border = ft.Border.all(1, ft.Colors.TERTIARY)
        elif status == "saving":
            card.bgcolor = ft.Colors.ERROR_CONTAINER
            card.border = ft.Border.all(1, ft.Colors.ERROR)
        else:
            card.bgcolor = ft.Colors.SURFACE_DIM
            card.border = ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)

    def _duplicate_indicator(
        self, item: QueueItem, matches: tuple[DuplicateMatch, ...]
    ) -> ft.Container:
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(
                        ft.Icons.WARNING_AMBER,
                        size=20,
                        color=ft.Colors.ON_TERTIARY_CONTAINER,
                    ),
                    ft.Text(
                        self.tr("notification_duplicate_possible"),
                        weight=ft.FontWeight.W_600,
                        expand=True,
                    ),
                    ft.Icon(
                        ft.Icons.CHEVRON_RIGHT,
                        size=18,
                        color=ft.Colors.ON_TERTIARY_CONTAINER,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=(item, matches),
            on_click=self._show_duplicates,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _needs_input(self, item: QueueItem, errors: list[str]) -> ft.Container:
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.WARNING_AMBER, size=20, color=ft.Colors.ON_ERROR_CONTAINER),
                    ft.Column(
                        [
                            ft.Text(
                                self.tr("notification_inbox_needs_input"),
                                weight=ft.FontWeight.W_600,
                                color=ft.Colors.ON_ERROR_CONTAINER,
                            ),
                            *(
                                ft.Text(error, size=12, color=ft.Colors.ON_ERROR_CONTAINER)
                                for error in errors
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=ft.Colors.ON_ERROR_CONTAINER),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=item,
            on_click=self._review,
            ink=True,
            margin=ft.Margin.only(top=6),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.ERROR_CONTAINER,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _suggestion_actions(
        self, item: QueueItem, errors: list[str], ai: ft.IconButton | None
    ) -> list[ft.Control]:
        """Lead with review; leaving a suggestion unsaved stays deliberately quiet."""
        primary: list[ft.Control] = [
            ft.FilledButton(
                self.tr(review_label_key(errors)),
                icon=ft.Icons.FACT_CHECK,
                data=item,
                on_click=self._review,
                expand=True,
            )
        ]
        if ai is not None:
            primary.append(ai)
        return [
            ft.Container(content=ft.Row(primary, spacing=4), padding=ft.Padding.only(top=6)),
            ft.Row(
                [
                    ft.TextButton(
                        self.tr("notification_inbox_mark_processed"),
                        style=ft.ButtonStyle(color=ft.Colors.ON_SURFACE_VARIANT),
                        data=item,
                        on_click=self._mark_processed,
                    )
                ],
                alignment=ft.MainAxisAlignment.CENTER,
            ),
        ]

    def _action(
        self,
        icon: ft.IconData,
        tooltip: str,
        item: QueueItem,
        on_click: Callable,
        *,
        disabled: bool = False,
    ) -> ft.IconButton:
        return ft.IconButton(
            icon=icon,
            tooltip=tooltip,
            data=item,
            on_click=on_click,
            disabled=disabled,
            icon_size=20,
            padding=8,
            visual_density=ft.VisualDensity.COMPACT,
            size_constraints=ft.BoxConstraints(min_width=40, min_height=40),
        )

    def _draft_fields(
        self,
        draft: dict[str, object] | None,
        account_names: dict[str, str],
        category_names: dict[str, str],
    ) -> list[str]:
        if draft is None:
            return []
        result: list[str] = []
        amount = draft.get("amount")
        currency = draft.get("currency")
        if isinstance(amount, str) and amount:
            value = f"{amount} {currency}" if isinstance(currency, str) and currency else amount
            result.append(f"{self.tr('notification_rule_amount')}: {value}")
        destination_amount = draft.get("destination_amount")
        if isinstance(destination_amount, str) and destination_amount:
            result.append(
                f"{self.tr('notification_rule_destination_amount')}: {destination_amount}"
            )
        fee = draft.get("fee")
        fee_currency = draft.get("fee_currency")
        if isinstance(fee, str) and fee and fee != "0":
            value = f"{fee} {fee_currency}" if isinstance(fee_currency, str) else fee
            result.append(f"{self.tr('transfer_fee')}: {value}")
        labels = {
            "payee": "notification_rule_payee",
            "description": "notification_rule_description",
            "date": "notification_rule_date",
            "time": "notification_rule_time",
        }
        for field, names, label in (
            ("account", account_names, "notification_rule_account"),
            ("destination", account_names, "notification_rule_destination"),
            ("category", category_names, "notification_rule_category"),
        ):
            identifier = draft.get(field)
            if not isinstance(identifier, str) or not identifier:
                continue
            display = names.get(identifier)
            value = f"{display} ({identifier})" if display and display != identifier else identifier
            result.append(f"{self.tr(label)}: {value}")
        result.extend(
            f"{self.tr(label)}: {draft[field]}"
            for field, label in labels.items()
            if isinstance(draft.get(field), str) and draft[field]
        )
        return result

    async def _check(self, event: ft.Event) -> None:
        if self.busy:
            return
        self.busy = True
        self.notice = None
        self.render()
        try:
            journal = self.journal()
            ready = journal is not None and journal.ready
            result = await check_notifications(
                self.bridge,
                self.store,
                journal.ledger if ready and journal else None,
                now=self.now(),
                today=journal.today() if ready and journal else self.today(),
                journal_id=journal_identity(journal) if ready and journal else None,
            )
            self.notice = (
                "notification_inbox_capacity" if result.capacity else "notification_inbox_checked"
            )
            self.apply_current_rules()
            self.focus_available()
        except NotificationBridgeError as exc:
            logger.warning("Notification check failed (code=%s)", exc.code)
            self.notice = "notification_inbox_access_error"
        except (NotificationStoreError, ValueError):
            logger.warning("Notification check was refused")
            self.notice = "notification_inbox_check_error"
        except sqlite3.Error:
            logger.exception("Notification check storage failed")
            self.notice = "notification_inbox_check_error"
        finally:
            self.busy = False
            self.render()
            self.on_changed()

    def _mark_processed(self, event: ft.Event) -> None:
        item: QueueItem = event.control.data
        if item.status != "pending":
            self._discard(item)
            return
        duplicates = self._duplicates(item)
        if duplicates:
            self._open_duplicate_sheet(item, duplicates)
            return
        NotificationDiscardDialog(
            self.page,
            self.tr,
            item,
            describe_draft_errors(self.tr, item.draft),
            on_review=self._open_review,
            on_discard=self._discard,
        ).open()

    def _discard(self, item: QueueItem) -> None:
        try:
            self.store.skip(item.id, snapshot=item.review_snapshot)
        except NotificationStoreError:
            logger.warning("Marking a notification processed was refused")
            self.notice = "notification_inbox_changed"
        except sqlite3.Error:
            logger.exception("Marking a notification processed failed in storage")
            self.notice = "notification_inbox_storage_error"
            self.status.value = self.tr(self.notice)
            if self.status.parent is not None:
                self.status.update()
            return
        else:
            self.notice = "notification_inbox_marked_processed"
        self.render()
        self.on_changed()

    def _select_tab(self, event: ft.Event[ft.Tabs]) -> None:
        self.tab = _TAB_IDS[event.control.selected_index]
        self.render()

    async def _old_history(self, event: ft.Event) -> None:
        if self.busy:
            return
        self.busy = True
        self.notice = None
        self.render()
        try:
            selected = self.store.selected_apps()
            if self.store.mode() == "off" or not selected:
                raise NotificationStoreError("Enable checking and select source apps.")
            visible = await self.bridge.active(selected)
            candidates = self.store.old_recovery_candidates(visible, now=self.now())
            if not candidates:
                self.notice = "notification_old_empty"
            else:
                NotificationOldHistory(
                    self.page,
                    self.tr,
                    self.store,
                    candidates,
                    now=self.now,
                    language=self.language,
                    on_recovered=self._old_recovered,
                ).open()
        except NotificationBridgeError as exc:
            logger.warning("Old notification lookup failed (code=%s)", exc.code)
            self.notice = "notification_inbox_access_error"
        except NotificationStoreError:
            logger.warning("Old notification lookup was refused")
            self.notice = "notification_inbox_check_error"
        except sqlite3.Error:
            logger.exception("Old notification lookup storage failed")
            self.notice = "notification_inbox_check_error"
        finally:
            self.busy = False
            self.render()

    def _old_recovered(self) -> None:
        self.tab = "unprocessed"
        self.notice = "notification_old_recovered"
        self.render()
        self.on_changed()

    def _re_evaluate(self, event: ft.Event) -> None:
        if self.busy:
            return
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
                self.notice = "notification_recent_empty"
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
            ).open()
        except (NotificationStoreError, ValueError):
            logger.warning("Recent notification preview was refused")
            self.notice = "notification_recent_failed"
            self.render()
        except sqlite3.Error:
            logger.exception("Recent notification preview storage failed")
            self.notice = "notification_recent_failed"
            self.render()

    def _recent_applied(self) -> None:
        self.notice = "notification_recent_applied"
        self.render()
        self.on_changed()

    def _settings(self, event: ft.Event) -> None:
        self.on_settings()

    def _operations(self, event: ft.Event) -> None:
        self.on_operations()

    def _review(self, event: ft.Event) -> None:
        self._open_review(event.control.data)

    def _open_review(self, item: QueueItem) -> None:
        duplicates = self._duplicates(item)
        if duplicates:
            self._open_duplicate_sheet(item, duplicates)
            return
        self.on_review(item)

    def _duplicates(self, item: QueueItem) -> tuple[DuplicateMatch, ...]:
        journal = self.journal()
        if journal is None or not journal.ready:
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
        ).open()

    def _duplicate_changed(self) -> None:
        self.notice = "notification_inbox_marked_processed"
        self.render()
        self.on_changed()

    def _rules(self, event: ft.Event[ft.TextButton]) -> None:
        self.on_rules(event.control.data)

    async def _ai(self, event: ft.Event[ft.TextButton]) -> None:
        if self.on_ai is not None:
            await self.on_ai(event.control.data)

    def _recover(self, event: ft.Event[ft.TextButton]) -> None:
        self.on_recovery(event.control.data)

    def _acknowledge_expired(self, event: ft.Event[ft.TextButton]) -> None:
        try:
            self.store.acknowledge_expired(event.control.data)
        except NotificationStoreError:
            logger.warning("Expired notification acknowledgement was refused")
            self.notice = "notification_inbox_expired_changed"
        except sqlite3.Error:
            logger.exception("Expired notification acknowledgement storage failed")
            self.notice = "notification_inbox_storage_error"
            self.status.value = self.tr(self.notice)
            if self.status.parent is not None:
                self.status.update()
            return
        else:
            self.notice = None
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
                    ft.Text(f"{item.app_id} · {timestamp}", weight=ft.FontWeight.W_600),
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
