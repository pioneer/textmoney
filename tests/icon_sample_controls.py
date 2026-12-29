"""Drive the icon sample chooser the way taps do."""

from collections.abc import Callable
from typing import cast
from unittest.mock import MagicMock

import flet as ft
from flet.messaging.session import Session
from test_daily_summary import walk

from app.ui.icon_samples import IconSampleDialog
from app.ui.icons import IconPicker


def open_samples(picker: IconPicker) -> IconSampleDialog:
    handler = picker.ai_reference.on_click
    assert handler is not None
    cast(Callable[[object], object], handler)(MagicMock(control=picker.ai_reference))
    assert picker.sample_dialog is not None
    return picker.sample_dialog


def sample_rows(dialog: IconSampleDialog) -> dict[str, ft.ListTile | ft.Container]:
    """Tappable rows in display order, including those inside collapsed branches."""
    return {
        control.data: control
        for control in walk(dialog.form)
        if isinstance(control, (ft.ListTile, ft.Container))
        and control.on_click is not None
        and isinstance(control.data, str)
    }


async def switch_tab(session: Session, dialog: IconSampleDialog, index: int) -> None:
    dialog.tabs.selected_index = index
    await session.dispatch_event(dialog.tabs._i, "change", index)


async def open_chooser(session: Session, picker: IconPicker) -> IconSampleDialog:
    picker.ai_section.visible = True
    await session.dispatch_event(picker.ai_reference._i, "click", None)
    dialog = session.page._dialogs.controls[-1]
    assert isinstance(dialog, IconSampleDialog) and dialog is picker.sample_dialog
    return dialog


async def dismissed(session: Session, dialog: IconSampleDialog) -> None:
    """The client reports the closed route; only then does it leave the dialog stack."""
    await session.dispatch_event(dialog._i, "dismiss", None)


async def choose_sample(session: Session, picker: IconPicker, key: str) -> None:
    dialog = await open_chooser(session, picker)
    if key not in sample_rows(dialog):
        await switch_tab(session, dialog, 1 - dialog.tab)
    await session.dispatch_event(sample_rows(dialog)[key]._i, "click", None)
    await dismissed(session, dialog)
    assert session.page._dialogs.controls[-1] is picker
