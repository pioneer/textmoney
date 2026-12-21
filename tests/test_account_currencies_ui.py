"""Accounts with no currency or several, in the screens and the form. Synthetic data only."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import change, transaction_form

from app.domain.ledger import CURRENCY_REASON
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.localization import format_amount, localized_error
from app.ui import finance
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "EUR"
2026-01-01 open Assets:Bank EUR,USD
  name: "Bank"
2026-01-01 open Assets:Wallet
  name: "Wallet"
2026-01-01 open Assets:Spare
  name: "Spare"
2026-01-01 open Assets:Card EUR
  name: "Card"
2026-01-01 open Liabilities:Loan EUR,USD
  name: "Loan"
2026-01-01 open Expenses:Food EUR
  name: "Food"
2026-01-01 open Expenses:Gift
  name: "Gift"
2026-01-01 open Expenses:Gbp GBP
  name: "Gbp only"
2026-01-01 open Income:Pay
  name: "Pay"
2026-01-01 open Equity:Opening-Balances
2026-01-02 * "Opening"
  Assets:Bank 1250.00 EUR
  Equity:Opening-Balances -1250.00 EUR
2026-01-02 * "Opening dollars"
  Assets:Bank 300.00 USD
  Equity:Opening-Balances -300.00 USD
2026-01-02 * "Opening pounds"
  Assets:Wallet 20.00 GBP
  Equity:Opening-Balances -20.00 GBP
2026-01-02 * "Opening card"
  Assets:Card 80.00 EUR
  Equity:Opening-Balances -80.00 EUR
2026-01-03 * "Loan taken"
  Assets:Card 5.00 EUR
  Liabilities:Loan -5.00 EUR
"""
TODAY = date(2026, 6, 1)
needs_engine = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
pytestmark = needs_engine


@pytest.fixture(autouse=True)
def fixed_form_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> "FixedDatetime":
            value = cls(2026, 5, 20, 12).astimezone()
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr("app.ui.datetime_fields.datetime", FixedDatetime)


async def opened(
    path: Path, monkeypatch: pytest.MonkeyPatch, width: int = 1366
) -> tuple[FinanceView, MagicMock, Journal]:
    (path / FILENAME).write_text(SOURCE, newline="")
    journal = Journal(
        DesktopFolder(str(path), FILENAME), today=lambda: TODAY, reader=reader_factory(True)
    )
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = width
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.language, view.timezone_name, view.journal = "uk", "UTC", journal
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


def buttons(control: object) -> list[ft.IconButton]:
    found: list[ft.IconButton] = []
    if isinstance(control, ft.IconButton):
        found.append(control)
    for attribute in ("controls", "content"):
        child = getattr(control, attribute, None)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(buttons(item))
    return found


def select(control: ft.Dropdown) -> None:
    """Fire the dropdown's selection handler the way Flet does."""
    assert control.on_select is not None
    cast(Callable[[object], object], control.on_select)(MagicMock(control=control))


def cards(view: FinanceView, group: ft.Column | ft.Row) -> dict[str, list[str]]:
    """Each card's title and the texts below it, keyed by the title."""
    result = {}
    for card in group.controls:
        found = texts(card)
        result[found[0]] = found[1:]
    return result


def title(view: FinanceView, currency: str) -> str:
    return view.tr("currency_group", currency=currency)


def test_home_lists_an_account_in_each_currency_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        home = cards(view, view.home_balances)

        assert set(home) == {title(view, c) for c in ("EUR", "USD", "GBP")}
        assert "Bank" in home[title(view, "EUR")] and "Card" in home[title(view, "EUR")]
        assert home[title(view, "USD")][0] == "Bank"
        assert home[title(view, "GBP")][0] == "Wallet"
        assert not any("Spare" in found for found in home.values())
        # Each card shows that currency's balance, and nothing is added across currencies.
        euros = format_amount(Decimal("1250.00"), view.language, "EUR")
        dollars = format_amount(Decimal("300.00"), view.language, "USD")
        assert euros in home[title(view, "EUR")] and dollars in home[title(view, "USD")]

    asyncio.run(scenario())


def test_accounts_end_with_a_card_for_those_with_no_currency_yet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        accounts = cards(view, view.account_list)

        assert list(accounts)[-1] == view.tr("no_currency_group")
        assert accounts[view.tr("no_currency_group")] == ["Spare"]
        assert "Bank" in accounts[title(view, "USD")]
        assert "Spare" not in accounts[title(view, "GBP")]
        assert "Loan" in accounts[title(view, "USD")]

    asyncio.run(scenario())


def test_totals_stay_per_currency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        shown = texts(view.operations_totals_values)

        assert len(shown) == 3  # EUR, USD and GBP, never one figure

    asyncio.run(scenario())


def find(view: FinanceView, group: ft.Column, currency: str, name: str) -> list[ft.IconButton]:
    for card in group.controls:
        found = texts(card)
        if found[0] != title(view, currency):
            continue
        for row in card.content.controls[1].controls:  # type: ignore[attr-defined]
            if name in texts(row):
                return buttons(row)
    raise AssertionError(f"{name} is not listed in {currency}")


def test_a_row_of_an_account_with_several_currencies_acts_on_its_own_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)
        view._navigate = MagicMock()  # type: ignore[method-assign]
        dialog = MagicMock()
        monkeypatch.setattr("app.ui.finance.BalanceCheckDialog", dialog)

        operations, check, *_ = find(view, view.account_list, "USD", "Bank")
        assert operations.data == ("account", "Assets:Bank", "USD")
        view._show_entity_operations(MagicMock(control=operations))
        location = view._navigate.call_args.kwargs["operations"]
        assert (location.account, location.scope.currency) == ("Assets:Bank", "USD")

        assert check.data == ("account", "Assets:Bank", "USD")
        view._check_balance(MagicMock(control=check))
        assert dialog.call_args.kwargs["currency"] == "USD"

    asyncio.run(scenario())


def test_a_row_of_a_one_currency_account_is_not_limited_to_a_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)
        view._navigate = MagicMock()  # type: ignore[method-assign]
        dialog = MagicMock()
        monkeypatch.setattr("app.ui.finance.BalanceCheckDialog", dialog)

        operations, check, *_ = find(view, view.account_list, "EUR", "Card")
        assert operations.data == ("account", "Assets:Card")
        view._show_entity_operations(MagicMock(control=operations))
        assert view._navigate.call_args.kwargs["operations"].scope.currency == ""
        view._check_balance(MagicMock(control=check))
        assert dialog.call_args.kwargs["currency"] == "EUR"

    asyncio.run(scenario())


def test_an_account_with_no_currency_yet_offers_no_balance_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        tooltips = [b.tooltip for b in buttons(view.account_list.controls[-1])]

        assert view.tr("balance_check_action") not in tooltips
        assert view.tr("crud_edit") in tooltips and view.tr("crud_delete") in tooltips

    asyncio.run(scenario())


def open_form(view: FinanceView, page: MagicMock):  # noqa: ANN201
    view._new_transaction(MagicMock())
    return transaction_form(page.show_dialog.call_args.args[0])


def test_the_transaction_fields_have_stable_keys_for_ui_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)
        assert form.description.key == finance.TRANSACTION_DESCRIPTION_KEY
        assert form.amount.key == finance.TRANSACTION_AMOUNT_KEY

    asyncio.run(scenario())


def choose_account(form, identifier: str) -> None:  # noqa: ANN001
    form.account.value = identifier
    change(form.account)


def test_the_form_has_a_menu_only_for_an_account_without_exactly_one_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)

        choose_account(form, "Assets:Card")
        assert not form.currency_menu.visible
        assert form.amount.label == f"{view.tr('amount')} (EUR)"

        choose_account(form, "Assets:Bank")
        assert form.currency_menu.visible and not form.currency_menu.editable
        assert [o.key for o in form.currency_menu.options] == ["EUR", "USD"]
        assert form.currency_menu.value == "EUR"
        assert form.amount.label == view.tr("amount")

        choose_account(form, "Assets:Wallet")
        assert form.currency_menu.visible and form.currency_menu.editable
        keys = [o.key for o in form.currency_menu.options]
        assert keys[:2] == ["EUR", "GBP"] and set(keys) == {"EUR", "GBP", "USD"}

    asyncio.run(scenario())


def test_the_menu_offers_only_what_the_category_also_takes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)
        choose_account(form, "Assets:Bank")

        form.category.value = "Expenses:Food"
        select(form.category)
        assert [o.key for o in form.currency_menu.options] == ["EUR"]

        form.category.value = "Expenses:Gbp"
        select(form.category)
        assert form.currency_menu.error_text == view.tr("form_currency_none")
        assert form.currency_menu.value is None

        form.category.value = "Expenses:Gift"
        select(form.category)
        assert [o.key for o in form.currency_menu.options] == ["EUR", "USD"]
        assert form.currency_menu.error_text is None

    asyncio.run(scenario())


async def fill_and_save(
    view: FinanceView, form, dialog: ft.AlertDialog, category: str, amount: str = "3.00"
) -> None:  # noqa: ANN001
    form.sign.selected = ["-"]
    change(form.sign)
    form.category.value = category
    select(form.category)
    form.amount.value = amount
    form.when.occurred.value, form.when.clock.value = "20.05.2026", "12:00"
    save = dialog.actions[-1]
    assert isinstance(save, ft.TextButton) and save.on_click is not None
    await cast(Callable[[object], Awaitable[None]], save.on_click)(MagicMock())


def test_an_expense_is_saved_in_the_chosen_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        choose_account(form, "Assets:Bank")
        form.currency_menu.value = "USD"
        select(form.currency_menu)

        await fill_and_save(view, form, dialog, "Expenses:Gift")

        assert view.error_message is None
        last = journal.ledger.transactions[-1]
        assert {p.currency for p in last.postings} == {"USD"}
        assert journal.ledger.balances(today=TODAY)["Assets:Bank"]["USD"] == Decimal("297.00")
        assert "open Assets:Bank EUR,USD" in journal.source

    asyncio.run(scenario())


def test_a_typed_code_is_used_for_an_account_that_takes_any_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        choose_account(form, "Assets:Wallet")
        form.currency_menu.text = "chf"
        assert form.currency_menu.on_text_change is not None
        cast(Callable[[object], object], form.currency_menu.on_text_change)(
            MagicMock(control=form.currency_menu)
        )

        await fill_and_save(view, form, dialog, "Expenses:Gift")

        assert view.error_message is None
        assert {p.currency for p in journal.ledger.transactions[-1].postings} == {"CHF"}

    asyncio.run(scenario())


def test_a_typed_code_that_is_not_a_currency_is_refused_with_the_usual_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        before = journal.source
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        choose_account(form, "Assets:Wallet")
        form.currency_menu.text = "CH-"
        assert form.currency_menu.on_text_change is not None
        cast(Callable[[object], object], form.currency_menu.on_text_change)(
            MagicMock(control=form.currency_menu)
        )

        await fill_and_save(view, form, dialog, "Expenses:Gift")

        assert journal.source == before
        message = page.show_dialog.call_args.args[0].content
        assert isinstance(message, ft.Text)
        assert localized_error(view.language, CURRENCY_REASON) in (message.value or "")

    asyncio.run(scenario())


def test_a_transfer_into_a_flexible_account_can_become_an_exchange(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        form.sign.selected = ["transfer"]
        change(form.sign)
        choose_account(form, "Assets:Bank")
        form.second_account.value = "Assets:Wallet"
        change(form.second_account)

        # The wallet takes the paid currency, so this is an ordinary transfer to begin with.
        assert form.received_currency.visible and form.received_currency.value == "EUR"
        assert not form.second_amount.visible

        form.received_currency.value = "GBP"
        select(form.received_currency)
        assert form.second_amount.visible

        form.amount.value, form.second_amount.value = "10.00", "8.50"
        form.when.occurred.value, form.when.clock.value = "20.05.2026", "12:00"
        save = dialog.actions[-1]
        assert isinstance(save, ft.TextButton) and save.on_click is not None
        await cast(Callable[[object], Awaitable[None]], save.on_click)(MagicMock())

        assert view.error_message is None
        details = journal.transfer_details(journal.ledger.transactions[-1])
        assert (details.source.currency, details.target.currency) == ("EUR", "GBP")
        assert details.target.amount == Decimal("8.50")

    asyncio.run(scenario())


def test_the_destination_menu_follows_the_paid_currency_until_it_is_picked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)
        form.sign.selected = ["transfer"]
        change(form.sign)
        choose_account(form, "Assets:Bank")
        form.second_account.value = "Assets:Wallet"
        change(form.second_account)
        form.currency_menu.value = "USD"
        select(form.currency_menu)

        assert form.received_currency.value == "USD"

    asyncio.run(scenario())


def test_the_batch_button_waits_for_an_account_with_one_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)
        batch = next(
            c for c in transaction_form_controls(page) if getattr(c, "data", None) == "batch_start"
        )

        choose_account(form, "Assets:Card")
        assert not batch.disabled
        choose_account(form, "Assets:Bank")
        assert batch.disabled

    asyncio.run(scenario())


def test_the_batch_dialog_lists_only_accounts_with_one_currency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)
        form = open_form(view, page)
        choose_account(form, "Assets:Card")
        batch = next(
            c for c in transaction_form_controls(page) if getattr(c, "data", None) == "batch_start"
        )
        assert isinstance(batch, ft.TextButton) and batch.on_click is not None
        cast(Callable[[object], object], batch.on_click)(MagicMock())

        shared = next(
            c
            for c in transaction_form_controls(page)
            if getattr(c, "data", None) == "batch_account"
        )
        assert isinstance(shared, ft.Dropdown)
        assert [option.key for option in shared.options or []] == ["Assets:Card"]

    asyncio.run(scenario())


def transaction_form_controls(page: MagicMock) -> list[ft.Control]:
    found: list[ft.Control] = []

    def visit(control: object) -> None:
        if isinstance(control, ft.Control):
            found.append(control)
        for attribute in ("controls", "content"):
            child = getattr(control, attribute, None)
            for item in child if isinstance(child, list) else [child]:
                if item is not None and not isinstance(item, (str, int, float)):
                    visit(item)

    visit(page.show_dialog.call_args.args[0].content)
    return found


def test_the_edit_dialog_names_the_currencies_an_account_declares(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)

        def edit(kind: str, identifier: str) -> list[str]:
            view._edit_entity(MagicMock(control=MagicMock(data=(kind, identifier))))
            return texts(page.show_dialog.call_args.args[0].content)

        assert view.tr("account_currencies", currencies="EUR, USD") in edit(
            "account", "Assets:Bank"
        )
        assert view.tr("account_any_currency") in edit("account", "Assets:Wallet")
        assert view.tr("account_currencies", currencies="EUR") in edit("category", "Expenses:Food")
        shown = edit("category", "Expenses:Gift")
        assert not any(
            text.startswith(view.tr("account_currencies", currencies="")) for text in shown
        )

    asyncio.run(scenario())


def test_the_opening_balance_of_an_account_with_several_currencies_is_not_edited_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await opened(tmp_path, monkeypatch)

        view._edit_entity(MagicMock(control=MagicMock(data=("account", "Assets:Spare"))))
        shown = texts(page.show_dialog.call_args.args[0].content)

        assert view.tr("crud_opening_several") in shown
        # Bank has two opening transactions: too complex, as it always was.
        view._edit_entity(MagicMock(control=MagicMock(data=("account", "Assets:Bank"))))
        assert view.tr("crud_opening_complex") in texts(page.show_dialog.call_args.args[0].content)

    asyncio.run(scenario())
