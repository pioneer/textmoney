"""Saving in a journal with other equity accounts, with the new engine. Synthetic data."""

import asyncio
from datetime import date
from pathlib import Path

import pytest
from beancount import loader

from app.domain.ledger import CURRENCY_NOT_ALLOWED, LedgerError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

TODAY = date(2026, 6, 1)
SOURCE = """option "operating_currency" "EUR"

2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Assets:Usd USD
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances EUR
2026-01-01 open Equity:Balance-Adjustments EUR
2026-01-01 open Equity:Retained
  name: "Retained earnings"
  note: "kept"
2026-01-01 open Equity:Transfers EUR

2026-01-02 * "Deposit"
  Assets:Cash        100.00 EUR
  Equity:Transfers  -100.00 EUR

2026-01-03 * "Lunch"
  Expenses:Food   5.00 EUR
  Assets:Cash    -5.00 EUR

2026-01-31 * "Closing"
  Income:Pay         0.00 EUR
  Equity:Retained    0.00 EUR

2026-02-01 close Equity:Retained
"""
EQUITY_LINES = (
    "2026-01-01 open Equity:Retained",
    '  name: "Retained earnings"',
    '  note: "kept"',
    "2026-01-01 open Equity:Transfers EUR",
    '2026-01-02 * "Deposit"',
    "  Assets:Cash        100.00 EUR",
    "  Equity:Transfers  -100.00 EUR",
    '2026-01-31 * "Closing"',
    "  Income:Pay         0.00 EUR",
    "  Equity:Retained    0.00 EUR",
    "2026-02-01 close Equity:Retained",
)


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


def test_other_edits_leave_the_equity_entries_byte_for_byte(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.add_expense("Assets:Cash", "Expenses:Food", "3", "", "2026-02-02")
        lunch = next(t for t in journal.ledger.transactions if t.narration == "Lunch")
        await journal.edit_account("Assets:Cash", "Wallet", None, True, journal.source)
        await journal.edit_transaction(
            lunch.id,
            "Assets:Cash",
            "Expenses:Food",
            "6",
            "",
            "2026-01-03",
            lunch.timestamp,
            "Lunch",
            journal.source,
        )

        lines = journal.source.splitlines()
        for line in EQUITY_LINES:
            assert line in lines
        assert [lines.index(line) for line in EQUITY_LINES] == sorted(
            lines.index(line) for line in EQUITY_LINES
        )
        assert len(journal.ledger.equity_accounts) == 2
        valid(journal.source)

    asyncio.run(scenario())


def test_an_opening_balance_in_a_currency_the_equity_account_lacks_writes_nothing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.create_account("Dollars", "Dollars", "USD", "10")
        assert str(caught.value) == CURRENCY_NOT_ALLOWED
        with pytest.raises(LedgerError) as caught:
            await journal.edit_account(
                "Assets:Usd", "Usd", "10", True, journal.source, opening_date=date(2026, 2, 1)
            )
        assert str(caught.value) == CURRENCY_NOT_ALLOWED
        assert journal.source == before
        assert (tmp_path / FILENAME).read_bytes().decode() == before

    asyncio.run(scenario())


def test_a_balance_adjustment_in_a_currency_the_equity_account_lacks_writes_nothing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.add_incoming(
                "Assets:Usd",
                "Equity:Balance-Adjustments",
                "5",
                "",
                "2026-02-02",
                "adjustment",
                currency="USD",
            )
        assert str(caught.value) == CURRENCY_NOT_ALLOWED
        assert journal.source == before

        await journal.add_incoming(
            "Assets:Cash", "Equity:Balance-Adjustments", "5", "", "2026-02-02", "adjustment"
        )
        assert journal.ledger.transactions[-1].kind == "adjustment"
        assert journal.ledger.transactions[-1].postings[-1].currency == "EUR"
        valid(journal.source)

    asyncio.run(scenario())


def test_an_earlier_opening_moves_the_date_and_keeps_the_currency(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.create_account(
            "Early", "Early", "EUR", "10", opened=date(2025, 12, 1), opening_date=date(2025, 12, 1)
        )

        assert "2025-12-01 open Equity:Opening-Balances EUR" in journal.source
        valid(journal.source)

    asyncio.run(scenario())


def test_a_transaction_with_another_equity_account_cannot_be_edited(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        deposit = next(t for t in journal.ledger.transactions if t.narration == "Deposit")
        with pytest.raises(LedgerError) as caught:
            journal.transaction_for_edit(deposit.id)
        assert str(caught.value) == "crud_transaction_readonly"

    asyncio.run(scenario())
