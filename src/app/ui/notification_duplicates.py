"""Review possible journal duplicates for one pending notification."""

import logging
import sqlite3
import time
from collections.abc import Callable

import flet as ft

from app.domain.notification_duplicates import DuplicateMatch
from app.infrastructure.notification_import import dismiss_notification
from app.infrastructure.notification_store import (
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.localization import format_date_compact
from app.ui.entity_labels import entity_display_name
from app.ui.operation_summary import transaction_title

logger = logging.getLogger(__name__)


class NotificationDuplicateSheet:
    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        store: NotificationStore,
        item: QueueItem,
        matches: tuple[DuplicateMatch, ...],
        account_names: dict[str, str],
        *,
        language: Callable[[], str] = lambda: "en",
        on_review: Callable[[QueueItem], None],
        on_changed: Callable[[], None],
        now: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        self.page = page
        self.tr = translate
        self.store = store
        self.item = item
        self.matches = matches
        self.account_names = account_names
        self.language = language
        self.on_review = on_review
        self.on_changed = on_changed
        self.now = now
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.sheet = ft.BottomSheet(
            content=ft.Container(
                content=self._content(),
                padding=16,
            ),
            show_drag_handle=True,
            scrollable=True,
            use_safe_area=True,
        )

    def _content(self) -> ft.Column:
        controls: list[ft.Control] = [
            ft.Text(
                self.tr("notification_duplicate_title"),
                size=20,
                weight=ft.FontWeight.W_600,
            ),
            ft.Text(self.tr("notification_duplicate_count", count=len(self.matches))),
        ]
        for match in self.matches:
            transaction = match.transaction
            account = " → ".join(
                entity_display_name(identifier, self.account_names.get(identifier, ""))
                for identifier in match.transfer_accounts or (match.account,)
            )
            occurred = format_date_compact(transaction.date, self.language())
            clock = (
                match.transaction_time.strftime("%H:%M")
                if match.transaction_time is not None
                else self.tr("notification_duplicate_no_time")
            )
            if match.days_apart == 0:
                signals = [self.tr("notification_duplicate_date_amount")]
            else:
                signals = [
                    self.tr("notification_duplicate_amount"),
                    self.tr(
                        "notification_duplicate_day_earlier"
                        if match.days_apart < 0
                        else "notification_duplicate_day_later"
                    ),
                ]
            if match.account_matches is True:
                signals.append(self.tr("notification_duplicate_account_match"))
            if match.time_matches is True:
                signals.append(self.tr("notification_duplicate_time_match"))
            elif match.transaction_time is not None and match.time_difference_minutes is not None:
                signals.append(
                    f"{self.tr('notification_duplicate_time_difference')} "
                    f"{match.time_difference_minutes} "
                    f"{self.tr('notification_duplicate_minutes')}"
                )
            controls.append(
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Text(
                                transaction_title(transaction)
                                or self.tr(
                                    "kind_transfer"
                                    if match.transfer_accounts
                                    else "notification_duplicate_entry"
                                ),
                                weight=ft.FontWeight.W_600,
                            ),
                            ft.Text(
                                f"{match.amount} {match.currency} · {account}",
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Text(
                                f"{occurred} · {clock}",
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                size=12,
                            ),
                            ft.Text(
                                " · ".join(signals),
                                size=12,
                                color=ft.Colors.SECONDARY,
                            ),
                        ],
                        spacing=4,
                        tight=True,
                    ),
                    padding=12,
                    border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                    border_radius=10,
                )
            )
        controls.extend(
            [
                self.status,
                ft.Text(self.tr("notification_duplicate_source_stays")),
                ft.Button(
                    self.tr("notification_duplicate_mark_entered"),
                    on_click=self._mark_entered,
                ),
                ft.OutlinedButton(
                    self.tr("notification_duplicate_import_separate"),
                    on_click=self._import_separate,
                ),
            ]
        )
        return ft.Column(controls, spacing=12)

    def open(self) -> ft.BottomSheet:
        self.page.show_dialog(self.sheet)
        return self.sheet

    async def _mark_entered(self, event: ft.Event) -> None:
        try:
            dismiss_notification(self.store, self.item, "entered", now=self.now())
        except NotificationStoreError:
            logger.warning("Duplicate notification acknowledgement was refused")
            self.status.value = self.tr("notification_duplicate_failed")
            if self.status.parent is not None:
                self.status.update()
            return
        except sqlite3.Error:
            logger.exception("Duplicate notification acknowledgement storage failed")
            self.status.value = self.tr("notification_duplicate_failed")
            if self.status.parent is not None:
                self.status.update()
            return
        self.page.pop_dialog()
        self.on_changed()

    async def _import_separate(self, event: ft.Event) -> None:
        self.page.pop_dialog()
        self.on_review(self.item)
