"""Confirm the first merge of this install's rules with different shared ones."""

import logging
import sqlite3
from collections.abc import Callable

import flet as ft

from app.infrastructure.notification_replica import CombinePlan
from app.localization import translate_plural
from app.notification_sharing import NotificationSharing
from app.ui.dialogs import show_dialog

logger = logging.getLogger(__name__)


def _summary(translate: Callable[..., str], language: str, plan: CombinePlan) -> str:
    sentences = [
        translate_plural(
            language,
            "notification_combine_shared",
            "notification_combine_shared.plural",
            plan.shared,
        )
    ]
    if plan.added:
        sentences.append(
            translate_plural(
                language,
                "notification_combine_added",
                "notification_combine_added.plural",
                plan.added,
            )
        )
    if plan.duplicates:
        sentences.append(
            translate_plural(
                language,
                "notification_combine_duplicates",
                "notification_combine_duplicates.plural",
                plan.duplicates,
            )
        )
    sentences.append(translate("notification_combine_history_note"))
    sentences.append(translate("notification_combine_after"))
    return " ".join(sentences)


def show_combine(
    page: ft.Page,
    translate: Callable[..., str],
    sharing: NotificationSharing,
    *,
    language: str,
    on_done: Callable[[], None],
) -> None:
    """Say what merging does; nothing is shared until it is confirmed."""
    try:
        plan = sharing.combine_plan()
    except (ValueError, sqlite3.Error):
        logger.exception("The rule merge could not be prepared")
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
    error = ft.Text(color=ft.Colors.ERROR, visible=False)
    cancel = ft.TextButton(translate("notification_combine_not_now"))
    confirm = ft.TextButton(translate("notification_combine_confirm"))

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
            # Rules changed since the dialog opened, or some shared file cannot be read.
            logger.warning("Merging notification rules was refused", exc_info=True)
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
            title=ft.Text(translate("notification_combine_title")),
            content=ft.Column(
                [ft.Text(_summary(translate, language, plan)), error],
                tight=True,
                spacing=10,
                width=360,
            ),
            actions=[cancel, confirm],
        ),
    )
