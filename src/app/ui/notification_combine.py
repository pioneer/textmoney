"""Preview and confirm the first combination of this install's rules with the shared ones."""

import logging
import sqlite3
from collections.abc import Callable

import flet as ft

from app.infrastructure.notification_replica import CombineLine
from app.notification_sharing import NotificationSharing
from app.ui.dialogs import show_dialog

logger = logging.getLogger(__name__)


def _line(translate: Callable[..., str], position: str, line: CombineLine) -> ft.Control:
    notes = [translate(f"notification_combine_source_{line.source}")]
    if not line.enabled:
        notes.append(translate("notification_settings_rule_disabled"))
    muted = line.source == "duplicate"
    return ft.Row(
        [
            ft.Text(position, width=24),
            ft.Column(
                [
                    ft.Text(
                        line.name,
                        color=ft.Colors.ON_SURFACE_VARIANT if muted else None,
                    ),
                    ft.Text(" · ".join(notes), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=0,
                tight=True,
                expand=True,
            ),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


def show_combine(
    page: ft.Page,
    translate: Callable[..., str],
    sharing: NotificationSharing,
    *,
    app_name: Callable[[str], str],
    on_done: Callable[[], None],
) -> None:
    """Show the resulting order; nothing is shared until it is confirmed."""
    try:
        plan = sharing.combine_plan()
    except (ValueError, sqlite3.Error):
        logger.exception("The combined rules could not be previewed")
        show_dialog(
            page,
            ft.AlertDialog(
                modal=True,
                content=ft.Text(translate("notification_combine_failed")),
                actions=[
                    ft.TextButton(
                        translate("notification_undo_ok"), on_click=lambda _: page.pop_dialog()
                    )
                ],
            ),
        )
        return
    joining = any(line.source != "local" for line in plan.lines)
    rows: list[ft.Control] = []
    app_id = None
    position = 0
    for line in plan.lines:
        if line.app_id != app_id:
            app_id, position = line.app_id, 0
            rows.append(ft.Text(app_name(line.app_id), weight=ft.FontWeight.W_600))
        if line.source == "duplicate":
            rows.append(_line(translate, "–", line))
        else:
            position += 1
            rows.append(_line(translate, f"{position}.", line))
    if joining:
        rows.append(ft.Text(translate("notification_combine_order_note")))
    rows.append(ft.Text(translate("notification_combine_folder_note")))
    rows.append(ft.Text(translate("notification_combine_history_note")))
    error = ft.Text(color=ft.Colors.ERROR, visible=False)
    rows.append(error)
    cancel = ft.TextButton(translate("notification_combine_not_now"))
    confirm = ft.TextButton(
        translate("notification_combine_confirm" if joining else "notification_share_confirm")
    )

    def close(_: ft.Event) -> None:
        page.pop_dialog()

    async def combine(_: ft.Event) -> None:
        if confirm.disabled:
            return
        confirm.disabled = cancel.disabled = True
        page.update()
        try:
            await sharing.combine(plan.token)
        except (ValueError, sqlite3.Error):
            # Rules changed since the preview, or some shared file cannot be read.
            logger.warning("Combining notification rules was refused", exc_info=True)
            error.value = translate("notification_combine_failed")
            error.visible = True
            cancel.disabled = False
            page.update()
            return
        page.pop_dialog()
        on_done()

    cancel.on_click = close
    confirm.on_click = combine
    show_dialog(
        page,
        ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=ft.Text(
                translate("notification_combine_title" if joining else "notification_share_title")
            ),
            content=ft.Column(rows, tight=True, spacing=10, width=360),
            actions=[cancel, confirm],
        ),
    )
