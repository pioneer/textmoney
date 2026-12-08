"""What notification access and turning imports off mean, and deleting captured data."""

import logging
import sqlite3
from collections.abc import Awaitable, Callable
from typing import Literal

import flet as ft

from app.infrastructure.notification_store import (
    CapturedData,
    NotificationStore,
    NotificationStoreError,
)
from app.ui.dialogs import deletion_title, show_dialog

logger = logging.getLogger(__name__)

# What stopped: manual checking, the whole feature, or monitoring one app.
Stopped = Literal["monitoring", "imports", "app"]


def _body(controls: list[ft.Control]) -> ft.Column:
    return ft.Column(controls, tight=True, spacing=12, width=360)


def show_access_explanation(
    page: ft.Page,
    translate: Callable[..., str],
    *,
    on_continue: Callable[[], Awaitable[None]] | None = None,
    busy: Callable[[], bool] = lambda: False,
) -> None:
    """Explain the system permission; with `on_continue`, do so before asking for it."""
    resolved = False

    def close(_: ft.Event) -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            page.pop_dialog()

    async def proceed(_: ft.Event) -> None:
        nonlocal resolved
        # A status read started on returning to the app may still be running. The
        # dialog stays, so the choice is not silently dropped.
        if resolved or busy() or on_continue is None:
            return
        resolved = True
        page.pop_dialog()
        await on_continue()

    actions: list[ft.Control] = [
        ft.TextButton(
            translate("notification_close" if on_continue is None else "crud_cancel"),
            on_click=close,
        )
    ]
    if on_continue is not None:
        actions.append(ft.TextButton(translate("notification_access_continue"), on_click=proceed))
    show_dialog(
        page,
        ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=translate("notification_access_about"),
            content=_body(
                [
                    ft.Text(translate(f"notification_access_{part}"))
                    for part in ("scope", "kept", "history", "processed", "untouched")
                ]
            ),
            actions=actions,
        ),
    )


def offer_captured_deletion(
    page: ft.Page,
    translate: Callable[..., str],
    captured: CapturedData,
    *,
    stopped: Stopped,
    on_delete: Callable[[], None],
    app_name: str = "",
    samples_removed: bool = False,
) -> None:
    """Say what happens to captured data after something stopped, and offer to delete it.

    Nothing is shown when nothing was captured. `on_delete` still has to confirm.
    """
    if not captured and not samples_removed:
        return
    lines = [
        translate(f"notification_captured_{kind}", count=count)
        for kind, count in (
            ("drafts", captured.drafts),
            ("samples", captured.samples),
            ("saving", captured.saving),
        )
        if count
    ]
    if captured:
        lines.append(translate(f"notification_stopped_{stopped}_kept"))
    if samples_removed:
        lines.append(translate("notification_stopped_app_removed"))
    lines.append(translate("notification_captured_untouched"))
    resolved = False

    def close(_: ft.Event) -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            page.pop_dialog()

    def delete(_: ft.Event) -> None:
        nonlocal resolved
        if not resolved:
            resolved = True
            page.pop_dialog()
            on_delete()

    actions: list[ft.Control] = [
        ft.TextButton(
            translate("notification_captured_keep" if captured else "notification_close"),
            on_click=close,
        )
    ]
    if captured:
        actions.append(ft.TextButton(translate("notification_settings_clear"), on_click=delete))
    show_dialog(
        page,
        ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=translate(f"notification_stopped_{stopped}_title", name=app_name),
            content=_body([ft.Text(line) for line in lines]),
            actions=actions,
        ),
    )


def confirm_captured_deletion(
    page: ft.Page,
    translate: Callable[..., str],
    store: NotificationStore,
    *,
    on_deleted: Callable[[], None],
    app_id: str | None = None,
    app_name: str = "",
) -> None:
    """Delete captured text and drafts, of one app or of all, only after confirmation."""
    error = ft.Text(color=ft.Colors.ERROR, selectable=True)

    def cancel(_: ft.Event) -> None:
        page.pop_dialog()

    def failed() -> None:
        error.value = translate("notification_captured_delete_failed")
        if error.parent is not None:
            error.update()

    def delete(_: ft.Event) -> None:
        try:
            store.clear_captured(app_id)
        except NotificationStoreError:
            logger.warning("Captured notification data deletion was refused")
            failed()
        except sqlite3.Error:
            logger.exception("Captured notification data deletion storage failed")
            failed()
        else:
            page.pop_dialog()
            on_deleted()

    help_text = (
        translate("notification_settings_clear_help")
        if app_id is None
        else translate("notification_captured_delete_app_help", name=app_name)
    )
    show_dialog(
        page,
        ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=deletion_title(translate("notification_settings_clear_title")),
            content=_body([ft.Text(help_text), error]),
            actions=[
                ft.TextButton(translate("crud_cancel"), on_click=cancel),
                ft.TextButton(translate("notification_settings_clear"), on_click=delete),
            ],
        ),
    )
