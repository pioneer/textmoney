"""Confirm marking a suggested transaction processed without saving it."""

from collections.abc import Callable

import flet as ft

from app.infrastructure.notification_store import QueueItem
from app.ui.dialogs import deletion_title, show_dialog


def review_label_key(errors: list[str]) -> str:
    """Name the review action by what the suggestion still needs."""
    return "notification_inbox_complete" if errors else "notification_inbox_review"


class NotificationDiscardDialog:
    """Warn that a suggestion would be erased without reaching the journal.

    Review is the dialog's submit action, so a bare Enter on desktop never discards.
    """

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        item: QueueItem,
        errors: list[str],
        *,
        on_review: Callable[[QueueItem], None],
        on_discard: Callable[[QueueItem], None],
    ) -> None:
        self.page = page
        self.tr = translate
        self.item = item
        self.on_review = on_review
        self.on_discard = on_discard
        self._resolved = False
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.review = ft.TextButton(
            self.tr(review_label_key(errors)),
            style=ft.ButtonStyle(bgcolor=ft.Colors.PRIMARY, color=ft.Colors.ON_PRIMARY),
            on_click=self._review,
        )
        self.discard = ft.TextButton(
            self.tr("notification_discard_confirm"),
            style=ft.ButtonStyle(color=ft.Colors.ERROR),
            on_click=self._discard,
        )
        self.dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=deletion_title(self.tr("notification_discard_title")),
            content=ft.Column(
                [
                    self._state(errors),
                    ft.Text(self._consequence()),
                    ft.Text(self.tr("notification_discard_erase")),
                    self.discard,
                ],
                tight=True,
                spacing=12,
                width=360,
            ),
            actions=[self.cancel, self.review],
        )

    def _state(self, errors: list[str]) -> ft.Control:
        if not errors:
            return ft.Text(self.tr("notification_discard_ready"))
        return ft.Container(
            content=ft.Column(
                [
                    ft.Text(
                        self.tr("notification_discard_incomplete"),
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.ON_ERROR_CONTAINER,
                    ),
                    *(
                        ft.Text(f"• {error}", color=ft.Colors.ON_ERROR_CONTAINER)
                        for error in errors
                    ),
                ],
                tight=True,
                spacing=4,
            ),
            padding=12,
            border_radius=8,
            bgcolor=ft.Colors.ERROR_CONTAINER,
        )

    def _consequence(self) -> str:
        draft = self.item.draft or {}
        amount, currency = draft.get("amount"), draft.get("currency")
        if not isinstance(amount, str) or not amount:
            return self.tr("notification_discard_no_amount")
        value = f"{amount} {currency}" if isinstance(currency, str) and currency else amount
        return self.tr("notification_discard_amount", amount=value)

    def open(self) -> ft.AlertDialog:
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> bool:
        # A focused body button can receive Enter along with the submit action;
        # only the first of the two may act.
        if self._resolved:
            return False
        self._resolved = True
        self.page.pop_dialog()
        return True

    def _cancel(self, event: ft.Event) -> None:
        self._close()

    def _review(self, event: ft.Event) -> None:
        if self._close():
            self.on_review(self.item)

    def _discard(self, event: ft.Event) -> None:
        if self._close():
            self.on_discard(self.item)
