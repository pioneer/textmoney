"""Account and category codes follow the shared setting, except in create/edit forms."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest

from app.domain.ledger import EPOCH
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.ui.finance import FinanceView

CODES = ("Assets:Cash", "Expenses:Food:Groceries")


def texts(control: ft.Control | None) -> Iterator[str]:
    if control is None:
        return
    if isinstance(control, ft.Text) and control.value:
        yield control.value
    for attribute in ("content", "title", "leading", "trailing"):
        child = getattr(control, attribute, None)
        if isinstance(child, ft.Control):
            yield from texts(child)
    for child in getattr(control, "controls", None) or ():
        yield from texts(child)


async def build(
    directory: Path, monkeypatch: pytest.MonkeyPatch, *, show_codes: bool
) -> tuple[FinanceView, MagicMock]:
    journal = Journal(DesktopFolder(str(directory), FILENAME))
    await journal.load()
    await journal.create_account("Cash", "Wallet", "UAH", "100", opened=EPOCH, opening_date=EPOCH)
    await journal.create_category("Food:Groceries", "Groceries", opened=EPOCH)
    page = MagicMock(spec=ft.Page)
    page.width = 1200
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal, view.show_codes = journal, show_codes
    view._refresh()
    return view, page


@pytest.mark.parametrize("show_codes", [False, True])
def test_lists_show_codes_only_when_the_setting_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, _ = await build(tmp_path, monkeypatch, show_codes=show_codes)
        shown = [
            *texts(ft.Column(view.account_list.controls)),
            *texts(ft.Column(view.category_list.controls)),
        ]
        assert "Wallet" in shown and "Groceries" in shown
        assert all((code in shown) is show_codes for code in CODES)

    asyncio.run(scenario())


@pytest.mark.parametrize("show_codes", [False, True])
def test_create_and_edit_forms_always_show_the_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, page = await build(tmp_path, monkeypatch, show_codes=show_codes)
        view._create_account(MagicMock())
        account_form = page.show_dialog.call_args.args[0]
        assert view.account_id in list(_flatten(account_form))
        view._create_category(MagicMock())
        category_form = page.show_dialog.call_args.args[0]
        assert view.category_id in list(_flatten(category_form))
        for kind, identifier in (("account", "Assets:Cash"), ("category", CODES[1])):
            event = MagicMock()
            event.control.data = (kind, identifier)
            view._edit_entity(event)
            assert identifier in list(texts(page.show_dialog.call_args.args[0]))

    asyncio.run(scenario())


def _flatten(control: ft.Control | None) -> Iterator[ft.Control]:
    if control is None:
        return
    yield control
    for attribute in ("content", "title", "leading", "trailing"):
        child = getattr(control, attribute, None)
        if isinstance(child, ft.Control):
            yield from _flatten(child)
    for child in getattr(control, "controls", None) or ():
        yield from _flatten(child)
    for child in getattr(control, "actions", None) or ():
        yield from _flatten(child)
