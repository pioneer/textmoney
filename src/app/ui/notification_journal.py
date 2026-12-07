"""Name the journal a notification targets and explain when it is not the open one."""

from collections.abc import Awaitable, Callable

import flet as ft

from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.notification_import import journal_identity
from app.infrastructure.notification_store import QueueItem
from app.journal import Journal
from app.ui.dialogs import show_dialog

# Stands in for a name while a sentence is translated, to find where it goes.
_NAME = "\x00"


def open_identity(journal: Journal | None) -> str | None:
    """The identity of the attached journal; None without one that drafts can target."""
    if journal is None or not isinstance(journal.storage.folder, AndroidFolder):
        return None
    return journal_identity(journal)


def targets_elsewhere(item: QueueItem, identity: str | None) -> bool:
    return identity is not None and item.journal_id is not None and item.journal_id != identity


def _named(translate: Callable[..., str], key: str, name: str) -> list[ft.TextSpan]:
    """A translated sentence with the journal's name standing out."""
    before, _, after = translate(key, name=_NAME).partition(_NAME)
    emphasis = ft.TextStyle(weight=ft.FontWeight.W_600)
    spans = [ft.TextSpan(before), ft.TextSpan(name, style=emphasis), ft.TextSpan(after)]
    return [span for span in spans if span.text]


def journal_line(
    translate: Callable[..., str], item: QueueItem, identity: str | None, label: str | None
) -> ft.Control:
    """Which journal a suggestion or unresolved save targets; not a tap target."""
    elsewhere = targets_elsewhere(item, identity)
    color = ft.Colors.ERROR if elsewhere else ft.Colors.ON_SURFACE_VARIANT
    emphasis = ft.TextStyle(weight=ft.FontWeight.W_600)
    if item.journal_id is None:
        value = [ft.TextSpan(translate("notification_journal_unassigned"), style=emphasis)]
    elif item.journal_id == identity:
        name = label or translate("notification_journal_open_unnamed")
        value = [ft.TextSpan(name, style=emphasis)]
    else:
        name = item.journal_label or translate("notification_journal_unknown")
        value = (
            _named(translate, "notification_journal_not_open", name)
            if elsewhere
            else [ft.TextSpan(name, style=emphasis)]
        )
    text_color = ft.Colors.ERROR if elsewhere else None
    return ft.MergeSemantics(
        content=ft.Row(
            [
                ft.Icon(
                    ft.Icons.WARNING_AMBER if elsewhere else ft.Icons.FOLDER_OUTLINED,
                    size=16,
                    color=color,
                ),
                ft.Text(translate("notification_journal_label"), size=12, color=color),
                # Wraps rather than truncates: the end of the line carries the warning.
                ft.Text(spans=value, size=12, color=text_color, expand=True),
            ],
            spacing=6,
        )
    )


def saves_to_line(translate: Callable[..., str], label: str | None) -> ft.Control:
    """Name the journal a review's Save writes to."""
    return ft.MergeSemantics(
        content=ft.Row(
            [
                ft.Icon(ft.Icons.FOLDER_OUTLINED, size=18, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text(translate("notification_review_saves_to_open"), expand=True)
                if label is None
                else ft.Text(
                    spans=_named(translate, "notification_review_saves_to", label), expand=True
                ),
            ],
            spacing=8,
        )
    )


class NotificationJournalDialog:
    """Say which journal a notification belongs to and offer the ways to resolve it."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        item: QueueItem,
        *,
        current_label: str | None,
        on_choose_folder: Callable[[], Awaitable[None]],
        on_use_open: Callable[[], None],
    ) -> None:
        self.page = page
        self.tr = translate
        self.on_choose_folder = on_choose_folder
        self.on_use_open = on_use_open
        self._resolved = False
        # An unresolved save can only be checked where it was started.
        saving = item.status == "saving"
        target = (
            self._folder(item.journal_label)
            if item.journal_label
            else self.tr("notification_journal_folder_unknown")
        )
        primary = ft.ButtonStyle(bgcolor=ft.Colors.PRIMARY, color=ft.Colors.ON_PRIMARY)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.choose = ft.TextButton(
            self.tr("select_folder"),
            style=primary if saving else None,
            on_click=self._choose,
        )
        self.use_open = (
            None
            if saving
            else ft.TextButton(
                self.tr("notification_journal_use_open"), style=primary, on_click=self._use_open
            )
        )
        if saving:
            lines = [self.tr("notification_journal_saving_body", target=target)]
        else:
            lines = [
                self.tr(
                    "notification_journal_mismatch_body",
                    target=target,
                    current=self._folder(current_label)
                    if current_label
                    else self.tr("notification_journal_current_unknown"),
                )
            ]
            if current_label is not None and item.journal_label == current_label:
                lines.append(self.tr("notification_journal_same_name"))
            lines.append(self.tr("notification_journal_mismatch_help"))
        self.dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=self.tr(
                "notification_journal_saving_title"
                if saving
                else "notification_journal_mismatch_title"
            ),
            content=ft.Column([ft.Text(line) for line in lines], tight=True, spacing=12, width=360),
            actions=[
                button for button in (self.cancel, self.choose, self.use_open) if button is not None
            ],
        )

    def _folder(self, name: str) -> str:
        return self.tr("notification_journal_folder_named", name=name)

    def open(self) -> ft.AlertDialog:
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> bool:
        # A second tap while the dialog is leaving must not act again.
        if self._resolved:
            return False
        self._resolved = True
        self.page.pop_dialog()
        return True

    def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _choose(self, event: ft.Event) -> None:
        if self._close():
            await self.on_choose_folder()

    def _use_open(self, event: ft.Event) -> None:
        if self._close():
            self.on_use_open()
