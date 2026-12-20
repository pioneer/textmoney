"""Saving on accounts that declare no currency or several, with the new engine. Synthetic data."""

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader

from app.domain.ledger import BANK_FEES, CURRENCY_NOT_ALLOWED, CURRENCY_REQUIRED, LedgerError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

TODAY = date(2026, 6, 1)
SOURCE = """option "operating_currency" "EUR"

2026-01-01 open Assets:Wallet EUR,USD
  name: "Wallet"
  note: "kept"
2026-01-01 open Assets:Any
2026-01-01 open Assets:Bank EUR
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 open Expenses:Gift EUR,USD
  name: "Gift"
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments

2026-01-10 * "Lunch"
  Assets:Wallet  -5.00 USD
  Expenses:Food   5.00 USD
"""


async def opened(directory: Path) -> Journal:
    directory.mkdir(exist_ok=True)
    (directory / FILENAME).write_bytes(SOURCE.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME), today=lambda: TODAY, reader=reader_factory(True)
    )
    await journal.load()
    return journal


def valid(source: str) -> None:
    assert [error.message for error in loader.load_string(source)[1]] == []


def test_editing_a_names_changes_only_its_metadata_line(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        await journal.edit_account("Assets:Wallet", "Pocket", None, True, journal.source)
        await journal.edit_category("Expenses:Gift", "Presents", True, journal.source)

        changed = [
            (old, new)
            for old, new in zip(before.splitlines(), journal.source.splitlines(), strict=True)
            if old != new
        ]
        assert changed == [
            ('  name: "Wallet"', '  name: "Pocket"'),
            ('  name: "Gift"', '  name: "Presents"'),
        ]
        assert "open Assets:Wallet EUR,USD" in journal.source
        assert "open Expenses:Gift EUR,USD" in journal.source
        valid(journal.source)

    asyncio.run(scenario())


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_an_expense_is_written_in_the_chosen_currency(tmp_path: Path, currency: str) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.add_expense(
            "Assets:Wallet", "Expenses:Food", "3", "", "2026-02-01", currency=currency
        )

        assert f"Assets:Wallet -3 {currency}" in journal.source
        valid(journal.source)
        assert journal.ledger.balances()["Assets:Wallet"][currency] == Decimal(
            "-3" if currency == "EUR" else "-8"
        )

    asyncio.run(scenario())


def test_an_expense_needs_a_currency_where_there_are_several(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.add_expense("Assets:Wallet", "Expenses:Food", "3", "", "2026-02-01")
        assert str(caught.value) == CURRENCY_REQUIRED
        assert journal.source == before

    asyncio.run(scenario())


def test_a_currency_the_account_does_not_declare_writes_nothing(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.add_expense(
                "Assets:Wallet", "Expenses:Food", "3", "", "2026-02-01", currency="GBP"
            )
        assert str(caught.value) == CURRENCY_NOT_ALLOWED
        assert journal.source == before
        assert (tmp_path / FILENAME).read_bytes().decode() == before

    asyncio.run(scenario())


def test_an_account_with_no_currency_takes_any_code(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.add_expense(
            "Assets:Any", "Expenses:Food", "3", "", "2026-02-01", currency="CHF"
        )
        assert "Assets:Any -3 CHF" in journal.source
        valid(journal.source)

    asyncio.run(scenario())


def test_income_is_written_in_the_chosen_currency(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.add_incoming(
            "Assets:Wallet", "Income:Pay", "40", "", "2026-02-02", "income", currency="USD"
        )
        assert "Assets:Wallet 40 USD" in journal.source
        valid(journal.source)
        assert journal.ledger.balances()["Assets:Wallet"]["USD"] == Decimal("35.00")

    asyncio.run(scenario())


def test_editing_without_a_currency_keeps_the_original(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        lunch = journal.ledger.transactions[0]
        await journal.edit_transaction(
            lunch.id,
            "Assets:Wallet",
            "Expenses:Food",
            "6",
            lunch.payee,
            "2026-01-10",
            "2026-01-10T12:00:00",
            "Lunch",
            journal.source,
        )
        assert "Assets:Wallet  -6 USD" in journal.source
        assert "EUR" not in journal.source.split("2026-01-10 *")[1]
        valid(journal.source)

    asyncio.run(scenario())


def test_a_transfer_between_two_currencies_of_a_wallet(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.save_transfer(
            "Assets:Wallet",
            "Assets:Bank",
            "10",
            "0",
            BANK_FEES,
            "added",
            "2026-02-03",
            "2026-02-03T09:00:00",
            "Move",
            "",
            journal.source,
            currency="EUR",
        )
        assert "Assets:Wallet -10 EUR" in journal.source
        valid(journal.source)
        assert journal.ledger.balances()["Assets:Bank"]["EUR"] == Decimal("10.00")

    asyncio.run(scenario())


def test_a_transfer_in_a_currency_the_destination_lacks_is_refused(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError):
            await journal.save_transfer(
                "Assets:Wallet",
                "Assets:Bank",
                "10",
                "0",
                BANK_FEES,
                "added",
                "2026-02-03",
                "2026-02-03T09:00:00",
                "Move",
                "",
                journal.source,
                currency="USD",
                destination_currency="USD",
            )
        assert journal.source == before

    asyncio.run(scenario())


def test_a_balance_check_names_its_currency(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        with pytest.raises(LedgerError) as caught:
            await journal.save_balance_check(
                "Assets:Wallet", date(2026, 2, 1), "10", journal.source
            )
        assert str(caught.value) == CURRENCY_REQUIRED
        await journal.save_balance_check(
            "Assets:Wallet", date(2026, 2, 1), "-5", journal.source, currency="USD"
        )
        line = next(x for x in journal.source.splitlines() if " balance Assets:Wallet" in x)
        assert line.endswith("USD") and "-5" in line
        valid(journal.source)

    asyncio.run(scenario())


def test_an_opening_balance_needs_one_currency(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.edit_account(
                "Assets:Wallet", "Wallet", "10", True, journal.source, opening_date=date(2026, 1, 1)
            )
        assert str(caught.value) == "crud_opening_complex"
        assert journal.source == before

    asyncio.run(scenario())
