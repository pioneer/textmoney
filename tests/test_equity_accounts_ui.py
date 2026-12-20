"""Transactions with other equity accounts in the screens. Synthetic data only."""

import asyncio
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import change, transaction_form

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Assets:Any
  name: "Any"
2026-01-01 open Assets:Usd USD
2026-01-01 open Expenses:Food
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments EUR
2026-01-01 open Equity:Retained
  name: "Retained earnings"
2026-01-01 open Equity:Transfers EUR
2026-01-02 * "Deposit"
  Assets:Cash        100.00 EUR
  Equity:Transfers  -100.00 EUR
2026-01-03 * "Withdrawal"
  Assets:Cash       -10.00 EUR
  Equity:Retained    10.00 EUR
2026-01-04 * "Closing"
  Income:Pay         5.00 EUR
  Equity:Retained   -5.00 EUR
2026-01-05 pad Assets:Cash Equity:Transfers
2026-01-06 balance Assets:Cash 150.00 EUR
2026-01-07 balance Equity:Retained 7.00 EUR
"""
TODAY = date(2026, 6, 1)
pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)


async def opened(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[FinanceView, MagicMock, Journal]:
    (path / FILENAME).write_text(SOURCE, newline="")
    journal = Journal(
        DesktopFolder(str(path), FILENAME), today=lambda: TODAY, reader=reader_factory(True)
    )
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = 1366
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.language, view.timezone_name, view.journal = "en", "UTC", journal
    view.new_engine_enabled, view.new_engine_status = True, "available"
    view.preferences = DesktopPreferences(path / "preferences.json")
    await view._load_shared_defaults(reset=("account", "commission"))
    view._refresh()
    return view, page, journal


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


def shown(controls: list[ft.Control]) -> list[str]:
    return [text for control in controls for text in texts(control)]


def test_home_and_operations_name_the_equity_account_in_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        for found in (shown(view.home_activity.controls), shown(view.operations.history.controls)):
            assert "Transfers → Cash" in found
            assert "Cash → Retained earnings" in found
            assert "Retained earnings → Pay" in found
            assert "Opening balance" not in " ".join(found)
            assert not any(text.startswith("-") for text in found if text.endswith("EUR"))

    asyncio.run(scenario())


def test_the_history_of_the_other_account_has_the_equity_transactions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        view.operations_account.value = "Assets:Cash"
        view._refresh()

        found = shown(view.operations.history.controls)
        assert "Transfers → Cash" in found and "Cash → Retained earnings" in found
        assert "Retained earnings → Pay" not in found

    asyncio.run(scenario())


def test_the_padding_row_names_its_equity_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)

        padding = next(t for t in journal.ledger.transactions if t.kind == "padding")

        assert texts(view._transaction_card(padding, view._display_names(journal)))[2] == (
            "Transfers → Cash"
        )

    asyncio.run(scenario())


def test_details_name_every_equity_posting_and_offer_no_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        closing = next(t for t in journal.ledger.transactions if t.narration == "Closing")

        view._edit_transaction(MagicMock(control=MagicMock(data=closing.id)))

        dialog = page.show_dialog.call_args.args[0]
        assert dialog.title == view.tr("details")
        found = texts(dialog.content)
        assert any(text.startswith("Retained earnings:") for text in found)
        assert any(text.startswith("Pay:") for text in found)

    asyncio.run(scenario())


def test_a_failing_check_on_an_equity_account_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)

        failing = [c for c in journal.ledger.balance_checks if c.failed]

        assert [view._check_name(journal.ledger, c.account) for c in failing] == [
            "Retained earnings"
        ]

    asyncio.run(scenario())


def test_the_adjustment_form_offers_only_the_currencies_the_adjustment_account_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        form = transaction_form(page.show_dialog.call_args.args[0])
        form.account.value = "Assets:Any"
        change(form.account)
        assert {o.key for o in form.currency_menu.options} == {"EUR", "USD"}

        form.sign.selected = ["+"]
        change(form.sign)
        form.special.value = "adjustment"
        change(form.special)

        assert [o.key for o in form.currency_menu.options] == ["EUR"]

        # Declaring nothing, the account leaves every currency open.
        journal.ledger = replace(journal.ledger, reserved_currencies=())
        view._new_transaction(MagicMock())
        form = transaction_form(page.show_dialog.call_args.args[0])
        form.account.value = "Assets:Any"
        change(form.account)
        form.sign.selected = ["+"]
        change(form.sign)
        form.special.value = "adjustment"
        change(form.special)

        assert {o.key for o in form.currency_menu.options} == {"EUR", "USD"}

    asyncio.run(scenario())
