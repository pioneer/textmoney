"""Other currency codes, small fractions and later dates in the screens. Synthetic data only."""

import asyncio
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import change, transaction_form

from app.domain.reporting import account_balances
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "EUR"
option "operating_currency" "BTC"
2026-01-01 open Assets:Bank EUR
  name: "Bank"
2026-01-01 open Assets:Vt VT
  name: "Shares"
2026-01-01 open Assets:Coins BTC
  name: "Coins"
2026-01-01 open Assets:Any
  name: "Any"
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 open Expenses:Rent
  name: "Rent"
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments

2026-01-01 * "Opening balance"
  Assets:Coins  0.00012345 BTC
  Equity:Opening-Balances  -0.00012345 BTC

2026-01-01 * "Opening balance"
  Assets:Vt  10.00 VT
  Equity:Opening-Balances  -10.00 VT

2026-01-02 * "Employer" "Salary"
  Assets:Bank  100.500 EUR
  Income:Pay  -100.500 EUR

2026-01-03 * "Shop" "Lunch"
  Expenses:Food  7.00 EUR
  Assets:Bank  -7.00 EUR

2026-01-04 * "Shop" "Treat"
  Expenses:Food  0.125 EUR
  Assets:Bank  -0.125 EUR

2026-01-05 * "Market" "Mushrooms"
  Expenses:Food  3.00 VT
  Assets:Vt  -3.00 VT

2026-09-01 * "Landlord" "September rent"
  Expenses:Rent  30.00 EUR
  Assets:Bank  -30.00 EUR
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


def test_a_day_after_today_reads_upcoming_in_the_recent_list_and_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        for found in (shown(view.home_activity.controls), shown(view.operations.history.controls)):
            assert "Upcoming · Sep 1, 2026" in found
            assert "Jan 5, 2026" in found
            assert "Jan 4, 2026" in found
            assert not any(text in {"Sep 1, 2026", "Upcoming · Jan 5, 2026"} for text in found)

    asyncio.run(scenario())


def test_the_history_of_an_account_marks_its_upcoming_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        view.operations_account.value = "Assets:Bank"
        view._refresh()

        assert "Upcoming · Sep 1, 2026" in shown(view.operations.history.controls)

    asyncio.run(scenario())


def test_the_day_arrives_and_the_heading_is_the_ordinary_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        journal.today = lambda: date(2026, 9, 1)
        # The screens are drawn again when the journal is read or saved, not at midnight.
        journal.ledger = replace(journal.ledger)

        view._refresh()

        found = shown(view.operations.history.controls)
        assert "Sep 1, 2026" in found
        assert "Upcoming · Sep 1, 2026" not in found

    asyncio.run(scenario())


def test_rows_show_amounts_with_all_their_decimals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        found = " | ".join(shown(view.operations.history.controls))

        assert "0.00012345 BTC" in found
        assert "0.125 EUR" in found
        assert "100.50 EUR" in found
        assert "100.500" not in found

    asyncio.run(scenario())


def test_the_balance_on_home_leaves_out_what_is_dated_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)

        assert journal.ledger.balances(today=TODAY)["Assets:Bank"]["EUR"] == Decimal("93.375")
        flat = " | ".join(shown(view.accounts_panel_content.controls))
        assert "93.375 EUR" in flat
        assert "63.375" not in flat

    asyncio.run(scenario())


def test_reports_count_what_is_dated_in_the_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        _, _, journal = await opened(tmp_path, monkeypatch)

        september = account_balances(journal.ledger, date(2026, 9, 1), date(2026, 9, 30))
        august = account_balances(journal.ledger, date(2026, 8, 1), date(2026, 8, 31))

        bank = {item.identifier: item for item in september}["Assets:Bank"]
        assert bank.change == Decimal("-30.00")
        assert {item.identifier: item for item in august}["Assets:Bank"].change == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("narration", ["Treat", "Salary", "September rent"])
def test_a_transaction_beyond_cents_or_later_opens_details_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, narration: str
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        row = next(t for t in journal.ledger.transactions if t.narration == narration)

        view._edit_transaction(MagicMock(control=MagicMock(data=row.id)))

        dialog = page.show_dialog.call_args.args[0]
        assert dialog.title == view.tr("details")

    asyncio.run(scenario())


def test_details_show_the_full_amounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        row = next(t for t in journal.ledger.transactions if t.narration == "Treat")

        view._edit_transaction(MagicMock(control=MagicMock(data=row.id)))

        found = " | ".join(texts(page.show_dialog.call_args.args[0].content))
        assert "0.125 EUR" in found

    asyncio.run(scenario())


def test_the_currency_menu_of_the_share_account_offers_its_code_and_the_expense_saves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        form = transaction_form(page.show_dialog.call_args.args[0])
        form.account.value = "Assets:Any"
        change(form.account)

        assert "VT" in {o.key for o in form.currency_menu.options}

        await journal.add_expense(
            "Assets:Any", "Expenses:Food", "1.00", "Market", "2026-02-01", currency="VT"
        )
        assert "-1.00 VT" in journal.source

    asyncio.run(scenario())


def test_the_account_form_of_an_account_with_an_opening_beyond_cents_has_no_opening_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        account = next(a for a in journal.ledger.accounts if a.id == "Assets:Coins")
        opening = next(
            t
            for t in journal.ledger.transactions
            if t.kind == "opening" and any(p.account == account.id for p in t.postings)
        )

        assert not view._can_edit_opening(journal, opening)

    asyncio.run(scenario())


def test_a_report_percentage_keeps_two_decimals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import localcontext

    from app.localization import format_amount

    with localcontext() as context:
        context.prec = 50
        share = Decimal("0.125") * 100 / Decimal("3")

    assert format_amount(share, "en", places=2) == "4.17"
