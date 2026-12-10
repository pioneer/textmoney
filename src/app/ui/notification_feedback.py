"""Inbox feedback: banners, empty states, brief results and processing that can be undone."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import flet as ft

from app.infrastructure.notification_import import CheckResult
from app.infrastructure.notification_store import QueueItem
from app.localization import translate, translate_plural

UNDO_SECONDS = 5
BannerTone = Literal["info", "warning", "error"]
BannerAction = tuple[str, Callable, object]
_TONES: dict[BannerTone, tuple[ft.ColorValue, ft.ColorValue]] = {
    "info": (ft.Colors.SECONDARY_CONTAINER, ft.Colors.ON_SECONDARY_CONTAINER),
    "warning": (ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER),
    "error": (ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER),
}


def banner(
    key: str,
    message: str,
    icon: ft.IconData,
    tone: BannerTone,
    actions: list[BannerAction],
    *,
    disabled: bool = False,
) -> ft.Container:
    """A condition that stays until resolved; `data` names it for the owner."""
    background, foreground = _TONES[tone]
    body: list[ft.Control] = [ft.Text(message, color=foreground, selectable=True)]
    if actions:
        body.append(
            ft.Row(
                [
                    ft.TextButton(
                        label,
                        data=data,
                        on_click=handler,
                        disabled=disabled,
                        style=ft.ButtonStyle(color=foreground),
                    )
                    for label, handler, data in actions
                ],
                alignment=ft.MainAxisAlignment.END,
                wrap=True,
            )
        )
    return ft.Container(
        ft.Row(
            [
                ft.Icon(icon, size=22, color=foreground),
                ft.Column(body, spacing=4, tight=True, expand=True),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        data=key,
        padding=ft.Padding.only(left=14, top=12, right=8, bottom=8 if actions else 12),
        margin=ft.Margin.only(bottom=8),
        border_radius=12,
        bgcolor=background,
    )


def empty_state(
    key: str,
    icon: ft.IconData,
    title: str,
    message: str,
    action: ft.Control | None = None,
) -> ft.Container:
    """Say why a tab has nothing, and offer the next step where there is one."""
    body: list[ft.Control] = [
        ft.Icon(icon, size=48, color=ft.Colors.ON_SURFACE_VARIANT),
        ft.Text(title, size=18, weight=ft.FontWeight.W_600, text_align=ft.TextAlign.CENTER),
        ft.Text(message, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER),
    ]
    if action is not None:
        body.append(action)
    return ft.Container(
        ft.Column(body, spacing=10, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        data=("empty", key),
        padding=ft.Padding.only(left=28, top=64, right=28, bottom=24),
    )


def note(key: str, message: str) -> ft.Container:
    """A standing, muted explanation above a list; nothing in it can be tapped."""
    return ft.Container(
        ft.Row(
            [
                ft.Icon(ft.Icons.INFO_OUTLINE, size=18, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text(
                    message,
                    size=12,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    selectable=True,
                    expand=True,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        data=key,
        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
        margin=ft.Margin.only(bottom=4),
    )


def check_summary(language: str, result: CheckResult) -> str:
    """Say what a completed manual check brought in, and what it could not."""

    def counted(key: str, count: int) -> str:
        return translate_plural(language, key, f"{key}.plural", count)

    parts = [
        counted("notification_inbox_new_count", result.recorded)
        if result.recorded
        else translate(language, "notification_inbox_no_new")
    ]
    changed = result.updated + result.changed
    if changed:
        parts.append(counted("notification_inbox_changed_count", changed))
    if result.capacity:
        parts.append(counted("notification_inbox_capacity_count", result.capacity))
    if result.skipped:
        parts.append(counted("notification_inbox_skipped_count", result.skipped))
    if result.older:
        parts.append(counted("notification_inbox_older_count", result.older))
    return " ".join(parts)


HeldWrite = Callable[[tuple[QueueItem, ...]], None]


@dataclass(eq=False)
class _Held:
    items: tuple[QueueItem, ...]
    write: HeldWrite
    bar: ft.SnackBar | None = None


class InboxSnackbar:
    """Show one message at a time and hold at most one undoable write behind it.

    Held notifications are written when their snackbar closes, when another batch is
    held, or earlier through `flush`. A message never ends Undo: it waits for the
    held snackbar to close. Nothing is persisted before that, so a terminated app leaves them
    unprocessed. Snackbars live in the page overlay rather than the dialog stack,
    where `pop_dialog` could close one in place of the dialog it was meant for.
    """

    def __init__(
        self,
        page: ft.Page,
        *,
        held_changed: Callable[[], None],
    ) -> None:
        self.page = page
        self.held_changed = held_changed
        self._held: _Held | None = None
        self._waiting: str | None = None

    @property
    def held_ids(self) -> frozenset[int]:
        return frozenset(item.id for item in self._held.items) if self._held else frozenset()

    def show(self, message: str, *, action: tuple[str, Callable[[], None]] | None = None) -> None:
        """Report a result now, or after the pending Undo; the latest one wins.

        A message that has to wait is shown without its action.
        """
        if self._held is not None:
            # Opening another snackbar would remove the offered one, writing it early.
            self._waiting = message
            return
        self._waiting = None
        bar = self._bar(message)
        if action is not None:
            bar.action, handler = action
            bar.persist = False
            bar.on_action = lambda: handler()
        self._open(bar)

    def hold(
        self, items: tuple[QueueItem, ...], message: str, *, undo: str, write: HeldWrite
    ) -> None:
        """Hide notifications now and write them once Undo is no longer offered."""
        # A repeated click on a card that is already leaving must not write early.
        items = tuple(item for item in items if item.id not in self.held_ids)
        if not items:
            return
        self.flush(close=False)
        held = _Held(items, write)
        bar = self._bar(message)
        bar.action = undo
        # Flutter keeps a snackbar with an action open unless told otherwise.
        bar.persist = False
        bar.duration = ft.Duration(seconds=UNDO_SECONDS)
        bar.on_action = lambda: self._undo(held)
        held.bar = bar
        self._held = held
        self.held_changed()
        self._open(bar)

    def flush(self, *, close: bool = True) -> None:
        """Write whatever is held. A newer snackbar replaces the old one by itself."""
        held, self._held = self._held, None
        if held is None:
            return
        if close and held.bar is not None and held.bar.open:
            held.bar.open = False
            self.page.update()
        held.write(held.items)

    def leave(self) -> None:
        """Write what is held; a message still waiting belongs to the view being left."""
        self._waiting = None
        self.flush()

    def _undo(self, held: _Held) -> None:
        # The client reports the action before the dismissal it causes. Once the
        # batch is released here, that dismissal has nothing left to write.
        if self._held is held:
            self._held = None
            self.held_changed()

    def _bar(self, message: str) -> ft.SnackBar:
        bar = ft.SnackBar(ft.Text(message), behavior=ft.SnackBarBehavior.FLOATING)
        bar.on_dismiss = lambda: self._dismissed(bar)
        return bar

    def _open(self, bar: ft.SnackBar) -> None:
        bar.open = True
        self.page.overlay.append(bar)
        self.page.update()

    def _dismissed(self, bar: ft.SnackBar) -> None:
        # Controls compare by value, so find this particular one by identity.
        for index, control in enumerate(self.page.overlay):
            if control is bar:
                del self.page.overlay[index]
                break
        if self._held is not None and self._held.bar is bar:
            self.flush(close=False)
        if self._held is None and self._waiting is not None:
            self.show(self._waiting)
        self.page.update()
