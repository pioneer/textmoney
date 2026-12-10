"""Review possible journal duplicates for one pending notification."""

from collections.abc import Callable

import flet as ft

from app.domain.notification_duplicates import DuplicateMatch
from app.infrastructure.notification_store import QueueItem
from app.localization import format_date_compact
from app.ui.entity_labels import entity_display_name
from app.ui.operation_summary import transaction_title


class NotificationDuplicateSheet:
    """Ask whether a suggestion is already in the journal.

    Leaving by Cancel, Back or a swipe decides nothing. Nothing here writes. Opened
    from Skip, it also offers Skip, which hands over to the usual confirmation.
    """

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        item: QueueItem,
        matches: tuple[DuplicateMatch, ...],
        account_names: dict[str, str],
        *,
        language: Callable[[], str] = lambda: "en",
        on_review: Callable[[QueueItem], None],
        on_entered: Callable[[QueueItem], None],
        on_skip: Callable[[QueueItem], None] | None = None,
    ) -> None:
        self.page = page
        self.tr = translate
        self.item = item
        self.matches = matches
        self.account_names = account_names
        self.language = language
        self.on_review = on_review
        self.on_entered = on_entered
        self.on_skip = on_skip
        self._shown = False
        self._resolved = False
        self._dismissed = False
        self.sheet = ft.BottomSheet(
            # The sheet's own safe area leaves out the bottom, where the actions are.
            content=ft.SafeArea(
                content=ft.Container(
                    content=self._content(),
                    padding=ft.Padding.only(left=16, right=16, bottom=16),
                ),
                avoid_intrusions_top=False,
            ),
            show_drag_handle=True,
            draggable=True,
            scrollable=True,
            use_safe_area=True,
            # Back, a swipe and a tap outside report here; they decide nothing.
            on_dismiss=self._on_dismiss,
        )

    @property
    def showing(self) -> bool:
        """Shown and not yet left by an action, Cancel, Back or a swipe."""
        return self._shown and not self._resolved and not self._dismissed

    def _content(self) -> ft.Column:
        """Scroll the matches between a fixed heading and fixed actions."""
        heading = ft.Column(
            [
                ft.Text(
                    self.tr("notification_duplicate_title"),
                    size=20,
                    weight=ft.FontWeight.W_600,
                ),
                ft.Text(self.tr("notification_duplicate_count", count=len(self.matches))),
            ],
            spacing=4,
            tight=True,
        )
        cards: list[ft.Control] = []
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
            cards.append(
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
        actions = ft.Column(
            [
                ft.Text(self.tr("notification_duplicate_source_stays")),
                ft.OutlinedButton(
                    self.tr("notification_duplicate_mark_entered"),
                    on_click=self._mark_entered,
                ),
                ft.OutlinedButton(
                    self.tr("notification_duplicate_import_separate"),
                    on_click=self._import_separate,
                ),
                *(
                    (ft.OutlinedButton(self.tr("notification_inbox_skip"), on_click=self._skip),)
                    if self.on_skip is not None
                    else ()
                ),
                ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel),
            ],
            spacing=8,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        return ft.Column(
            [
                heading,
                # Loose, so a few matches keep the sheet short and many scroll.
                ft.Column(
                    cards,
                    spacing=12,
                    scroll=ft.ScrollMode.AUTO,
                    expand=True,
                    expand_loose=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                actions,
            ],
            spacing=12,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def open(self) -> ft.BottomSheet:
        self._shown = True
        self.page.show_dialog(self.sheet)
        return self.sheet

    def _on_dismiss(self, event: ft.Event) -> None:
        self._dismissed = True

    def _close(self) -> bool:
        # A second tap while the sheet is leaving, or after Back or a swipe, must not act.
        if self._resolved or self._dismissed:
            return False
        self._resolved = True
        self.page.pop_dialog()
        return True

    def _cancel(self, event: ft.Event) -> None:
        self._close()

    def _mark_entered(self, event: ft.Event) -> None:
        if self._close():
            self.on_entered(self.item)

    def _import_separate(self, event: ft.Event) -> None:
        if self._close():
            self.on_review(self.item)

    def _skip(self, event: ft.Event) -> None:
        if self.on_skip is not None and self._close():
            self.on_skip(self.item)
