"""Every single-line input of the main forms sits in a `FieldSurface`.

A field added without one has no box, which no other test would notice.
"""

import asyncio
from dataclasses import fields
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import change, transaction_form

from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.ui.fields import FieldSurface
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "USD"
2000-01-01 open Assets:Bank USD
2000-01-01 open Assets:Cash EUR
2000-01-01 open Expenses:Food
2000-01-01 open Expenses:Fees
"""


def bare_inputs(root: ft.Control) -> tuple[list[str], int]:
    """Labels of the inputs below `root` without a box, and the number of boxed ones."""
    bare: list[str] = []
    boxed = 0
    seen: set[int] = set()
    stack: list[object] = [root]
    while stack:
        control = stack.pop()
        if not isinstance(control, ft.BaseControl) or id(control) in seen:
            continue
        seen.add(id(control))
        if isinstance(control, FieldSurface):
            boxed += 1
            # Whatever wraps the input is inside the box with it.
            continue
        if (
            isinstance(control, ft.Dropdown)
            or isinstance(control, ft.TextField)
            and not control.multiline
        ):
            bare.append(str(control.label or control.hint_text or control.data))
        for field in fields(control):
            if field.name.startswith("_") or field.name == "parent":
                continue
            value = getattr(control, field.name, None)
            stack += value if isinstance(value, list) else [value]
    return bare, boxed


@pytest.mark.parametrize("width", [390, 1366])
def test_every_input_of_settings_filters_and_the_editor_has_its_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.width = width
        page._dialogs = MagicMock(controls=[])
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        (tmp_path / FILENAME).write_text(SOURCE, encoding="utf-8")
        view = FinanceView()
        view.startup_complete = True
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        view._apply_layout(width)
        view._refresh()

        for name, root in (
            ("settings", view.settings_screen),
            ("operations filters", view.operations_filters),
            ("budgets", view.budgets),
            ("reports", view.reports_screen),
        ):
            bare, boxed = bare_inputs(root)
            assert not bare and boxed, (name, bare)

        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        assert bare_inputs(dialog.content)[0] == []
        form.sign.selected = {"transfer"}
        change(form.sign)
        form.fee_enabled.value = True
        change(form.fee_enabled)
        bare, boxed = bare_inputs(dialog.content)
        assert not bare and boxed

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform,height", [(ft.PagePlatform.ANDROID, 56), (ft.PagePlatform.LINUX, 48)]
)
def test_the_motion_menu_is_as_tall_as_the_fields_around_it(
    monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, height: int
) -> None:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    page.platform = platform
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.startup_complete = True
    view._apply_layout(390)
    assert view.motion_box.height == height
