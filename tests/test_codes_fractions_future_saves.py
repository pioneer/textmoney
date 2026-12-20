"""Saving in a journal with other currency codes, small fractions, later dates, queries and
options, with the new engine. Synthetic data."""

import asyncio
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader

from app.domain.ledger import CURRENCY_REASON, JournalRefused, LedgerError, same_exchange_value
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

TODAY = date(2026, 6, 1)
OPTIONS = """option "title" "Synthetic"
option "operating_currency" "EUR"
option "render_commas" "TRUE"
option "documents" "docs"
option "booking_method" "FIFO"
option "long_string_maxlines" "64"
option "conversion_currency" "NOTHING"
option "account_previous_balances" "Equity:Opening-Balances"
option "account_previous_earnings" "Equity:Earnings:Previous"
option "account_previous_conversions" "Equity:Conversions:Previous"
option "account_current_earnings" "Equity:Earnings:Current"
option "account_current_conversions" "Equity:Conversions:Current"
option "account_unrealized_gains" "Income:Unrealized"
option "account_rounding" "Equity:Rounding"
"""
SOURCE = (
    OPTIONS
    + """
2026-01-01 open Assets:Bank EUR
  name: "Bank"
2026-01-01 open Assets:Vt VT
  name: "Shares"
2026-01-01 open Assets:Brk BRK.B
2026-01-01 open Assets:Btc BTC
  name: "Coins"
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments
2026-01-01 query "cash" "SELECT account, sum(position)"

2026-01-01 * "Opening balance"
  Assets:Btc  0.125 BTC
  Equity:Opening-Balances  -0.125 BTC

2026-01-02 * "Employer" "Salary"
  Assets:Bank  1.500 EUR
  Income:Pay  -1.500 EUR

2026-01-03 * "Shop" "Snack"
  Expenses:Food  0.125 EUR
  Assets:Bank  -0.125 EUR

2026-01-04 * "Broker" "Buy"
  Assets:Brk  -200.00 BRK.B @@ 2.125 VT
  Assets:Vt  2.125 VT

2026-01-05 * "Kiosk" "Coffee"
  Expenses:Food  1.00 VT
  Assets:Vt  -1.00 VT

2026-01-06 * "Shop" "Lunch"
  Expenses:Food  7.00 EUR
  Assets:Bank  -7.00 EUR

2026-09-01 * "Later" "Not yet"
  Expenses:Food  3.00 EUR
  Assets:Bank  -3.00 EUR
"""
)
# Everything that must stay as written, whatever is saved.
KEPT = [
    *OPTIONS.splitlines(),
    '2026-01-01 query "cash" "SELECT account, sum(position)"',
    "  Assets:Btc  0.125 BTC",
    "  Equity:Opening-Balances  -0.125 BTC",
    "  Assets:Bank  1.500 EUR",
    "  Expenses:Food  0.125 EUR",
    "  Assets:Brk  -200.00 BRK.B @@ 2.125 VT",
    "  Assets:Vt  2.125 VT",
    '2026-09-01 * "Later" "Not yet"',
    "  Assets:Bank  -3.00 EUR",
    "2026-01-01 open Assets:Vt VT",
    "2026-01-01 open Assets:Brk BRK.B",
]


async def opened(directory: Path, *, engine: bool = True, source: str = SOURCE) -> Journal:
    directory.mkdir(exist_ok=True)
    (directory / FILENAME).write_bytes(source.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME),
        today=lambda: TODAY,
        reader=reader_factory(engine),
    )
    await journal.load()
    return journal


def valid(source: str) -> None:
    assert [error.message for error in loader.load_string(source)[1]] == []


def narrated(journal: Journal, narration: str) -> str:
    return next(t.id for t in journal.ledger.transactions if t.narration == narration)


def lines_kept(source: str) -> None:
    lines = source.splitlines()
    for line in KEPT:
        assert line in lines, line


def test_the_journal_opens_with_what_beancount_accepts(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)

        assert journal.ledger.operating_currencies == ("EUR",)
        assert {a.id: a.currencies for a in journal.ledger.accounts}["Assets:Brk"] == ("BRK.B",)
        valid(journal.source)
        balances = journal.ledger.balances(today=TODAY)
        assert balances["Assets:Btc"]["BTC"] == Decimal("0.125")
        assert balances["Assets:Bank"]["EUR"] == Decimal("1.500") - Decimal("0.125") - 7
        # The one dated after today is not counted until its day.
        later = journal.ledger.balances(today=date(2026, 9, 1))
        assert later["Assets:Bank"]["EUR"] == balances["Assets:Bank"]["EUR"] - 3

    asyncio.run(scenario())


def test_saves_leave_options_queries_and_amounts_beyond_cents_as_written(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.add_expense("Assets:Bank", "Expenses:Food", "2.50", "Bakery", "2026-02-01")
        lines_kept(journal.source)
        await journal.edit_expense(
            narrated(journal, "Lunch"),
            "Assets:Bank",
            "Expenses:Food",
            "8.00",
            "Shop",
            "2026-01-06",
            "2026-01-06T12:00:00+00:00",
            "Lunch",
            journal.source,
        )
        lines_kept(journal.source)
        assert "Assets:Bank  -8.00 EUR" in journal.source
        valid(journal.source)
        assert (tmp_path / FILENAME).read_bytes().decode() == journal.source

    asyncio.run(scenario())


def test_saving_the_display_currencies_changes_only_the_operating_currency_lines(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source.splitlines()

        await journal.set_operating_currencies("EUR VT BRK.B", journal.source)

        after = journal.source.splitlines()
        operating = 'option "operating_currency" "EUR"'
        assert [x for x in after if "operating_currency" in x] == [
            operating,
            'option "operating_currency" "VT"',
            'option "operating_currency" "BRK.B"',
        ]
        assert [x for x in after if x and "operating_currency" not in x] == [
            x for x in before if x and "operating_currency" not in x
        ]
        assert journal.ledger.operating_currencies == ("EUR", "VT", "BRK.B")
        valid(journal.source)

    asyncio.run(scenario())


def test_a_display_currency_beancount_refuses_writes_nothing(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.set_operating_currencies("EUR EUR.", journal.source)
        assert str(caught.value) == CURRENCY_REASON
        assert journal.source == before

    asyncio.run(scenario())


@pytest.mark.parametrize("narration", ["Snack", "Salary", "Buy", "Not yet", "Opening balance"])
def test_a_transaction_with_an_amount_beyond_cents_or_a_later_date_has_no_editor(
    tmp_path: Path, narration: str
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        identifier = next(
            t.id
            for t in journal.ledger.transactions
            if narration in {t.narration, t.payee} or t.narration == narration
        )
        with pytest.raises(LedgerError) as caught:
            journal.transaction_for_edit(identifier)
        assert str(caught.value) == "crud_transaction_readonly"
        with pytest.raises(LedgerError):
            await journal.delete_transaction(identifier, journal.source)

    asyncio.run(scenario())


def test_a_share_expense_with_two_decimals_stays_editable_and_saves(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        identifier = narrated(journal, "Coffee")

        assert journal.transaction_for_edit(identifier).id == identifier
        await journal.edit_transaction(
            identifier,
            "Assets:Vt",
            "Expenses:Food",
            "1.50",
            "Kiosk",
            "2026-01-05",
            "2026-01-05T12:00:00+00:00",
            "Coffee",
            journal.source,
            currency="VT",
        )
        assert "-1.50 VT" in journal.source
        await journal.add_expense(
            "Assets:Vt", "Expenses:Food", "0.50", "Kiosk", "2026-02-01", currency="VT"
        )
        assert "-0.50 VT" in journal.source
        lines_kept(journal.source)
        valid(journal.source)

    asyncio.run(scenario())


def test_an_opening_balance_beyond_cents_is_not_editable_but_the_account_is(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        with pytest.raises(LedgerError) as caught:
            journal.opening_balance("Assets:Btc")
        assert str(caught.value) == "crud_opening_complex"

        await journal.edit_account("Assets:Btc", "Coins and more", None, True, journal.source)

        assert 'name: "Coins and more"' in journal.source
        lines_kept(journal.source)
        valid(journal.source)

    asyncio.run(scenario())


def test_a_new_account_takes_any_code_beancount_accepts(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.create_account("Fund", "Fund", "vt")
        assert "open Assets:Fund VT" in journal.source
        await journal.create_account("Dot", "Dot", "brk.b")
        assert "open Assets:Dot BRK.B" in journal.source
        before = journal.source
        with pytest.raises(LedgerError) as caught:
            await journal.create_account("Bad", "Bad", "EUR.")
        assert str(caught.value) == CURRENCY_REASON
        assert journal.source == before
        valid(journal.source)

    asyncio.run(scenario())


def test_the_established_reader_refuses_each_kind_and_changes_nothing(tmp_path: Path) -> None:
    head = "2026-01-01 open Assets:Bank EUR\n2026-01-01 open Expenses:Food\n"
    sources = {
        "currency": head.replace("EUR", "VT"),
        "decimals": head
        + '2026-01-02 * "x"\n  Expenses:Food 0.125 EUR\n  Assets:Bank -0.125 EUR\n',
        "future": head + '2026-09-01 * "x"\n  Expenses:Food 1 EUR\n  Assets:Bank -1 EUR\n',
        "query": head + '2026-01-02 query "q" "SELECT 1"\n',
        "option": 'option "render_commas" "TRUE"\n' + head,
    }

    async def scenario() -> None:
        for name, source in sources.items():
            directory = tmp_path / name
            directory.mkdir()
            (directory / FILENAME).write_bytes(source.encode())
            journal = Journal(
                DesktopFolder(str(directory), FILENAME),
                today=lambda: TODAY,
                reader=reader_factory(False),
            )
            with pytest.raises(JournalRefused):
                await journal.load()
            assert journal.refusal is not None, name
            assert (directory / FILENAME).read_bytes().decode() == source

    asyncio.run(scenario())


EXCHANGE_LEFT_OUT = """\
option "operating_currency" "USD"
2026-01-01 open Assets:Usd USD
2026-01-01 open Assets:Uah UAH
2026-01-01 open Equity:Opening-Balances

2026-01-01 * "Opening"
  Assets:Usd  40000.00 USD
  Equity:Opening-Balances

2026-01-02 * "Bank" "Exchange"
  Assets:Usd  -39151 USD @@ 490.56 UAH
  Assets:Uah
"""


def test_an_exchange_whose_amount_was_left_out_matches_what_beancount_works_out(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, source=EXCHANGE_LEFT_OUT)
        exchange = next(t for t in journal.ledger.transactions if t.narration == "Exchange")

        # Beancount rounds the left-out amount at 28 digits: 490.5599999999999999999999998.
        assert exchange.postings[1].amount != Decimal("490.56")
        details = journal.transfer_details(exchange)
        assert (details.source.currency, details.target.currency) == ("USD", "UAH")

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("stated", "left_out", "same"),
    [
        ("490.56", "490.5599999999999999999999998", True),
        ("490.56", "490.5600000000000000000000002", True),
        ("0.125", "0.125", True),
        ("490.56", "490.5599", False),
        ("490.56", "490.57", False),
        ("0.001", "0.002", False),
        ("1E+3", "1000.0000000000000000000000001", True),
    ],
)
def test_the_exchange_tolerance_covers_only_the_rounding_of_the_last_digits(
    stated: str, left_out: str, same: bool
) -> None:
    assert same_exchange_value(Decimal(stated), Decimal(left_out)) is same
