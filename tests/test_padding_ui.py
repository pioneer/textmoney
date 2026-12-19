"""Amounts a Beancount `pad` calculates, in the rows and Details. Synthetic data only."""

import asyncio
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest

from app.domain.ledger import Padding, Posting, Transaction
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Wallet"
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 pad Assets:Cash Equity:Opening-Balances
2026-01-05 * "Lunch"
  Expenses:Food  10.00 EUR
  Assets:Cash  -10.00 EUR
2026-01-10 balance Assets:Cash 100.00 EUR
"""
NAMES = {"Assets:Cash": "Wallet", "Expenses:Food": "Food"}
needs_engine = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)


def padding(amount: str = "110.00", source: str = "Equity:Opening-Balances") -> Transaction:
    return Transaction(
        "pad-line-8-EUR",
        date(2026, 1, 1),
        "2026-01-01T00:00:00",
        "",
        "",
        (
            Posting("Assets:Cash", Decimal(amount), "EUR"),
            Posting(source, -Decimal(amount), "EUR"),
        ),
        "padding",
        padding=Padding(8, 12, date(2026, 1, 10), Decimal("100.00")),
    )


def texts(control: object) -> list[str]:
    found: list[str] = []
    if isinstance(control, ft.Text):
        found.append(control.value or "")
    for attribute in ("controls", "content", "title"):
        child = getattr(control, attribute, None)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(texts(item))
    return found


def row_content(row: ft.Control) -> ft.Row:
    """The operation row inside a card, whatever wraps it on the phone."""
    control = row
    while not isinstance(control, ft.Row):
        control = (
            control.content.content.content.content  # type: ignore[attr-defined]
            if isinstance(control, ft.ContextMenu)
            else control.content  # type: ignore[attr-defined]
        )
    return control


def menu_of(row: ft.Control) -> ft.ContextMenu:
    control = row
    while not isinstance(control, ft.ContextMenu):
        control = control.content  # type: ignore[attr-defined]
    return control


@pytest.mark.parametrize("compact", [False, True])
def test_a_padding_row_reads_as_calculated_without_a_sign(compact: bool) -> None:
    view = FinanceView()
    row = view._transaction_card(padding(), NAMES, compact)

    assert texts(row) == [
        "Filled in for a balance check",
        "110.00 EUR",
        "Opening balance → Wallet",
        "Calculated",
    ]


def test_a_negative_padding_reads_from_the_account_to_the_equity_account() -> None:
    view = FinanceView()

    shown = texts(view._transaction_card(padding("-30.00"), NAMES))
    adjusted = texts(view._transaction_card(padding("30.00", "Equity:Balance-Adjustments"), NAMES))

    assert shown[1:3] == ["30.00 EUR", "Wallet → Opening balance"]
    assert adjusted[2] == "Balance adjustment → Wallet"


def test_a_category_source_reads_with_its_own_name() -> None:
    row = FinanceView()._transaction_card(padding("5.00", "Expenses:Food"), NAMES)

    assert texts(row)[2] == "Food → Wallet"


def test_a_wide_row_has_only_a_details_button() -> None:
    view = FinanceView()
    row = row_content(view._transaction_card(padding(), NAMES))

    (action,) = [c for c in row.controls if isinstance(c, ft.IconButton)]
    assert action.icon == ft.Icons.INFO_OUTLINE
    assert action.tooltip == "Details"
    assert action.data == "pad-line-8-EUR"
    assert action.on_click == view._edit_transaction
    assert not any(isinstance(c, ft.PopupMenuButton) for c in row.controls)


def test_a_compact_row_has_only_details_in_its_menu() -> None:
    row = row_content(FinanceView()._transaction_card(padding(), NAMES, True))

    (menu,) = [c for c in row.controls if isinstance(c, ft.PopupMenuButton)]
    assert [texts(item.content) for item in menu.items] == [["Details"]]
    assert [item.data for item in menu.items] == ["pad-line-8-EUR"]


def test_a_phone_row_taps_into_a_menu_with_only_details() -> None:
    view = FinanceView()
    view._mobile_item_actions = True

    row = view._transaction_card(padding(), NAMES, True)

    menu = menu_of(row)
    assert [texts(item.content) for item in menu.items[1:]] == [["Details"]]
    container = menu.content.content.content  # type: ignore[attr-defined]
    # The whole row ripples inside its own bounds when tapped.
    assert isinstance(container, ft.Container)
    assert container.ink and container.clip_behavior == ft.ClipBehavior.HARD_EDGE
    assert not any(isinstance(c, ft.IconButton) for c in row_content(row).controls)


def test_an_opening_balance_and_an_adjustment_keep_their_labels() -> None:
    view = FinanceView()
    opening = replace(padding(), kind="opening")
    adjustment = replace(padding("30.00", "Equity:Balance-Adjustments"), kind="adjustment")

    assert texts(view._transaction_card(opening, NAMES))[0] == "Opening balance → Wallet"
    assert "Balance adjustment → Wallet" in texts(view._transaction_card(adjustment, NAMES))[:3]
    assert "Calculated" not in texts(view._transaction_card(opening, NAMES))


async def opened(path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FinanceView, MagicMock]:
    (path / FILENAME).write_text(SOURCE, newline="")
    journal = Journal(
        DesktopFolder(str(path), FILENAME),
        today=lambda: date(2026, 6, 1),
        reader=reader_factory(True),
    )
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = 1366
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal = journal
    view.preferences = DesktopPreferences(path / "preferences.json")
    view._refresh()
    return view, page


@needs_engine
def test_details_of_a_padding_explain_where_it_comes_from_and_open_no_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page = await opened(tmp_path, monkeypatch)
        assert view.journal is not None
        (calculated,) = [t for t in view.journal.ledger.transactions if t.kind == "padding"]
        shown: list[ft.AlertDialog] = []
        monkeypatch.setattr("app.ui.finance.show_dialog", lambda _, dialog: shown.append(dialog))
        before = view.journal.source

        view._edit_transaction(MagicMock(control=MagicMock(data=calculated.id)))

        (dialog,) = shown
        assert isinstance(dialog, ft.AlertDialog)
        assert dialog.title == "Details"
        lines = texts(dialog.content)
        assert lines[0] == (
            "This amount is calculated, not written in the file. The pad on line 8 adds what "
            "Wallet needs to hold 100.00 EUR on Jan 10, 2026, as the balance check on line 12 "
            "says. Change those lines in the file to change it."
        )
        assert any("Wallet: 110.00 EUR" in line for line in lines)
        assert "Opening balance: −110.00 EUR" in lines
        assert [a.content for a in dialog.actions] == [view.tr("crud_cancel")]  # type: ignore[attr-defined]
        assert view.journal.source == before

    asyncio.run(scenario())
