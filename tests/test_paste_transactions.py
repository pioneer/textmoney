"""Adding transactions from pasted Beancount text, at the journal. Synthetic data."""

import asyncio
import logging
from datetime import date
from pathlib import Path

import pytest

from app.domain.ledger import LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.beancount_journal import append, appended_line
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import (
    FILENAME,
    Journal,
    PastedDuplicates,
    TransactionTextRefused,
    _leading_blank_lines,
)

TODAY = date(2026, 6, 1)
NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
HEAD = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Assets:Bank EUR\n"
    "2026-01-01 open Assets:Usd USD\n"
    "2026-01-01 open Expenses:Food\n"
    "2026-01-01 open Income:Pay\n"
    "2026-01-01 open Equity:Opening-Balances\n"
    "2026-01-01 open Expenses:Old\n"
    '2026-01-01 * "Opening"\n  Assets:Cash  100.00 EUR\n  Equity:Opening-Balances  -100.00 EUR\n'
    '\n2026-01-02 * "Cafe" "Synthetic coffee"\n  Expenses:Food  4.50 EUR\n'
    "  Assets:Cash  -4.50 EUR\n"
)
LEFT_OUT = '2026-02-01 * "Shop" "Left out"\n  Expenses:Food  2.00 EUR\n  Assets:Cash'
PRICED = (
    '2026-02-02 * "Exchange" "Priced"\n  Assets:Usd  10.00 USD @ 0.90 EUR\n  Assets:Cash  -9.00 EUR'
)
FUTURE = '2027-01-01 * "Later" "Not yet"\n  Expenses:Food  3.00 EUR\n  Assets:Cash  -3.00 EUR'
TWO = f"{LEFT_OUT}\n\n{FUTURE}"


async def opened(
    directory: Path, engine: bool = True, source: str = HEAD, nl: str = "\n"
) -> Journal:
    (directory / FILENAME).write_bytes(source.replace("\n", nl).encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME),
        today=lambda: TODAY,
        reader=reader_factory(engine),
    )
    await journal.load()
    return journal


def files(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file()}


@pytest.mark.parametrize(
    "source", ["", "a", "a\n", "a\r\n", "a\n\n", "a\nb", "a\r\nb\r\n"], ids=repr
)
def test_the_first_appended_line_is_where_append_puts_it(source: str) -> None:
    marker = "FIRST"
    lines = append(source, marker).replace("\r\n", "\n").split("\n")
    assert lines[appended_line(source) - 1] == marker


def test_blank_lines_above_a_text_are_counted() -> None:
    assert _leading_blank_lines("a") == 0
    assert _leading_blank_lines("\n  \r\n\na\n") == 3
    assert _leading_blank_lines("") == 1
    assert _leading_blank_lines("\n\n") == 3


@NEW_ENGINE
def test_transactions_are_appended_as_written_in_one_save(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = files(tmp_path)
        text = f"; first\n{LEFT_OUT}\n  ; kept\n\n{PRICED}\n; between\n{FUTURE}"

        backup, count = await journal.add_transactions_text(f"\n\n{text}\n\n", journal.source)

        assert count == 3 and backup is not None
        assert (tmp_path / FILENAME).read_text() == append(HEAD, text)
        assert (tmp_path / backup).read_bytes() == before[FILENAME]
        assert len(files(tmp_path)) == len(before) + 1  # one backup
        names = {t.narration for t in journal.ledger.transactions}
        assert {"Left out", "Priced", "Not yet"} <= names
        left_out = next(t for t in journal.ledger.transactions if t.narration == "Left out")
        assert [str(p.amount) for p in left_out.postings] == ["2.00", "-2.00"]
        priced = next(t for t in journal.ledger.transactions if t.narration == "Priced")
        assert any(p.has_price for p in priced.postings)
        again = Journal(
            DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY, reader=reader_factory(True)
        )
        await again.load()
        assert again.ledger.transactions == journal.ledger.transactions
        balances = again.ledger.balances(today=TODAY)
        assert balances == journal.ledger.balances(today=TODAY)
        # The upcoming transaction is there but not counted yet.
        assert str(balances["Assets:Cash"]["EUR"]) == "84.50"
        assert str(again.ledger.balances(today=date(2027, 2, 1))["Assets:Cash"]["EUR"]) == "81.50"

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_crlf_journal_gets_crlf(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, nl="\r\n")
        await journal.add_transactions_text(TWO.replace("\n", "\r\n"), journal.source)
        assert (tmp_path / FILENAME).read_bytes() == (
            HEAD.replace("\n", "\r\n") + "\r\n" + TWO.replace("\n", "\r\n") + "\r\n"
        ).encode()

    asyncio.run(scenario())


@NEW_ENGINE
def test_pasting_into_a_journal_without_a_final_newline(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, source=HEAD.rstrip("\n"))
        await journal.add_transactions_text(LEFT_OUT, journal.source)
        assert (tmp_path / FILENAME).read_text() == HEAD.rstrip("\n") + "\n\n" + LEFT_OUT + "\n"

    asyncio.run(scenario())


def refusal_of(directory: Path, text: str, source: str = HEAD) -> TransactionTextRefused:
    async def scenario() -> TransactionTextRefused:
        journal = await opened(directory, source=source)
        before = files(directory)
        with pytest.raises(TransactionTextRefused) as caught:
            await journal.add_transactions_text(text, journal.source)
        assert files(directory) == before
        return caught.value

    return asyncio.run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize("text", ["", "   \n\n", "; only a comment\n\n; another"])
def test_text_without_a_transaction_is_refused(tmp_path: Path, text: str) -> None:
    refused = refusal_of(tmp_path, text)
    assert refused.reason == "paste_empty" and refused.entry_line is None


@NEW_ENGINE
@pytest.mark.parametrize(
    ("directive", "line"),
    [
        ("2026-03-01 open Assets:New EUR", 1),
        ("2026-03-01 balance Assets:Cash 100.00 EUR", 1),
        ("2026-03-01 close Expenses:Old", 1),
        ("2026-03-01 pad Assets:Cash Equity:Opening-Balances", 1),
        ("2026-03-01 price USD 0.9 EUR", 1),
        ('option "title" "Changed"', 1),
        ("pushtag #trip", 1),
        ('plugin "anything"', 1),
        ('include "other.beancount"', 1),
        ('2026-03-01 note Assets:Cash "A note"', 1),
        ('2026-03-01 custom "budget" Expenses:Food "monthly" 10 EUR', 1),
    ],
)
def test_another_directive_is_refused_at_its_line(
    tmp_path: Path, directive: str, line: int
) -> None:
    text = f"\n{LEFT_OUT}\n\n; comment\n{directive}\n"
    refused = refusal_of(tmp_path, text)
    assert refused.reason == "paste_only_transactions"
    # The field shows a blank line, the transaction (3 lines), a blank line and a comment first.
    assert refused.entry_line == 1 + 3 + 1 + 1 + line


@NEW_ENGINE
def test_a_syntax_error_names_the_line_of_the_field(tmp_path: Path) -> None:
    refused = refusal_of(
        tmp_path, f'\n\n{LEFT_OUT}\n\n2026-02-03 * "Broken\n  Expenses:Food 1 EUR\n'
    )
    assert refused.entry_line is not None and refused.entry_line >= 7
    assert refused.reason


@NEW_ENGINE
@pytest.mark.parametrize(
    "bad",
    [
        '2026-02-03 * "Unknown"\n  Expenses:Nothing  1.00 EUR\n  Assets:Cash  -1.00 EUR',
        '2026-02-03 * "Wrong currency"\n  Expenses:Food  1.00 USD\n  Assets:Cash  -1.00 USD',
        '2026-02-03 * "Unbalanced"\n  Expenses:Food  1.00 EUR\n  Assets:Cash  -2.00 EUR',
        '2026-02-03 * "Cost"\n  Assets:Bank  1 AAA {2.00 EUR}\n  Assets:Cash  -2.00 EUR',
        '2026-02-03 T "Letter"\n  Expenses:Food  1.00 EUR\n  Assets:Cash  -1.00 EUR',
    ],
    ids=["unknown", "currency", "unbalanced", "cost", "flag"],
)
def test_a_refused_transaction_adds_none_of_them(tmp_path: Path, bad: str) -> None:
    text = f"{LEFT_OUT}\n\n{bad}\n\n{FUTURE}"
    refused = refusal_of(tmp_path, f"\n{text}")
    # The first good transaction takes 3 lines, then a blank line; the field starts with a blank.
    assert refused.entry_line is not None
    assert 6 <= refused.entry_line <= 9


@NEW_ENGINE
def test_a_closed_account_is_refused(tmp_path: Path) -> None:
    source = HEAD + "\n2026-01-10 close Expenses:Old\n"
    refused = refusal_of(
        tmp_path,
        '2026-02-03 * "Late"\n  Expenses:Old  1.00 EUR\n  Assets:Cash  -1.00 EUR',
        source,
    )
    assert refused.entry_line is not None and refused.entry_line <= 3


@NEW_ENGINE
def test_a_problem_outside_the_text_has_no_line(tmp_path: Path) -> None:
    source = (
        HEAD
        + "\n2026-01-02 pad Assets:Bank Equity:Opening-Balances\n"
        + "2026-01-10 balance Assets:Bank 10.00 EUR\n"
    )
    move = '2026-01-04 * "Move"\n  Assets:Bank  10.00 EUR\n  Assets:Cash  -10.00 EUR'
    refused = refusal_of(tmp_path, move, source)
    assert refused.entry_line is None and refused.reason


@NEW_ENGINE
def test_inactive_and_equity_accounts_are_accepted(tmp_path: Path) -> None:
    source = HEAD.replace(
        "2026-01-01 open Expenses:Old\n",
        '2026-01-01 open Expenses:Old\n  name: "Old"\n  textmoney-active: FALSE\n'
        "2026-01-01 open Equity:Other\n",
    )

    async def scenario() -> None:
        journal = await opened(tmp_path, source=source)
        text = (
            '2026-02-03 * "Old thing"\n  Expenses:Old  1.00 EUR\n  Assets:Cash  -1.00 EUR\n\n'
            '2026-02-04 * "Adjust"\n  Equity:Other  5.00 EUR\n  Assets:Cash  -5.00 EUR'
        )
        _, count = await journal.add_transactions_text(text, journal.source)
        assert count == 2

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_transaction_already_in_the_journal_is_flagged(tmp_path: Path) -> None:
    cafe = (
        '2026-01-02 * "Cafe" "Synthetic coffee"\n'
        "  Expenses:Food  4.50 EUR\n  Assets:Cash  -4.50 EUR"
    )
    # Layout does not matter; any change in what it says does.
    spaced = (
        '2026-01-02  *  "Cafe"  "Synthetic coffee"\n'
        "    Expenses:Food    4.50 EUR   \n\tAssets:Cash  -4.50 EUR"
    )
    timed = cafe + '\n  time: "08:15"'

    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = files(tmp_path)
        text = f"{LEFT_OUT}\n\n{cafe}"
        with pytest.raises(PastedDuplicates) as caught:
            await journal.add_transactions_text(text, journal.source)
        assert (caught.value.count, caught.value.total) == (1, 2)
        assert files(tmp_path) == before
        with pytest.raises(PastedDuplicates):
            await journal.add_transactions_text(spaced, journal.source)
        assert files(tmp_path) == before

        _, count = await journal.add_transactions_text(timed, journal.source)
        assert count == 1
        _, count = await journal.add_transactions_text(text, journal.source, allow_duplicates=True)
        assert count == 2
        assert (tmp_path / FILENAME).read_text().count('"Synthetic coffee"') == 3

    asyncio.run(scenario())


@NEW_ENGINE
def test_two_equal_transactions_in_one_paste_are_not_flagged(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        _, count = await journal.add_transactions_text(f"{LEFT_OUT}\n\n{LEFT_OUT}", journal.source)
        assert count == 2

    asyncio.run(scenario())


def test_the_established_reader_refuses_to_add(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine=False)
        before = files(tmp_path)
        with pytest.raises(LedgerError, match="paste_needs_engine"):
            await journal.add_transactions_text(LEFT_OUT, journal.source)
        assert files(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_changed_journal_is_a_conflict(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        stale = journal.source
        await journal.add_transactions_text(LEFT_OUT, journal.source)
        before = files(tmp_path)
        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.add_transactions_text(FUTURE, stale)
        assert files(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_live_check_needs_no_journal_read_and_counts_the_field(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        await journal.check_pasted_text(f"{LEFT_OUT}\n\n{FUTURE}")
        # An unknown account is the engine's to refuse, not the live check's.
        await journal.check_pasted_text(
            '2026-02-03 * "Unknown"\n  Expenses:Nothing  1.00 EUR\n  Assets:Cash  -1.00 EUR'
        )
        with pytest.raises(TransactionTextRefused) as empty:
            await journal.check_pasted_text("\n \n")
        assert empty.value.reason == "paste_empty"
        with pytest.raises(TransactionTextRefused) as other:
            await journal.check_pasted_text(f"\n\n{LEFT_OUT}\n2026-03-01 open Assets:New")
        assert other.value.reason == "paste_only_transactions"
        assert other.value.entry_line == 2 + 3 + 1

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_pasted_text_is_never_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    secret = '2026-02-03 * "Private payee" "Private narration"'
    good = f"{secret}\n  Expenses:Food  1.00 EUR\n  Assets:Cash  -1.00 EUR"
    bad = good.replace("Expenses:Food", "Expenses:Nothing")

    async def scenario() -> None:
        journal = await opened(tmp_path)
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(TransactionTextRefused):
                await journal.add_transactions_text(bad, journal.source)
            with pytest.raises(TransactionTextRefused):
                await journal.check_pasted_text(f"{good}\n2026-03-01 open Assets:New")
            await journal.add_transactions_text(good, journal.source)

    asyncio.run(scenario())
    assert "Private" not in caplog.text
    assert "Added 1 pasted transactions" in caplog.text
