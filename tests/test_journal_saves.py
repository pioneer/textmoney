"""Saving through the entries' own text, with either engine. Synthetic journals only."""

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from datetime import date, datetime, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from autobean_refactor import models
from beancount import loader
from journal_fixtures import flat_balances, source_transaction

from app.domain.ledger import ADJUSTMENTS, BANK_FEES, CLOSED_REASON, JournalRefused, LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.beancount_journal import (
    JournalCodec,
    render,
    replace_directive,
    transaction_fingerprint,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

TODAY = date(2026, 6, 1)
FIXTURE = Path(__file__).parent / "fixtures" / "compatibility.beancount"
NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
ENGINES = pytest.mark.parametrize(
    "engine", [False, pytest.param(True, marks=NEW_ENGINE)], ids=["codec", "ledgermill"]
)
NEWLINES = pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])

JOURNAL = """option "title" "Synthetic"
option "operating_currency" "EUR"
option "operating_currency" "USD"

; accounts
2026-01-01 open Assets:Cash EUR
  name: "Cash"
  note: "kept"
2026-01-01 open Assets:Bank EUR
2026-01-01 open Assets:Usd USD
2026-01-01 open Assets:Empty EUR
2026-01-05 open Equity:Opening-Balances
2026-02-01 open Equity:Balance-Adjustments
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Home
2026-01-01 open Expenses:Spare
  ; spare note
2026-01-01 open Expenses:Planned
2026-01-01 open Income:Pay
2026-01-01 open Income:Gift

2026-01-01 custom "budget" Expenses:Food "monthly" 100.00 EUR
  ; budget note
2026-01-01 custom "budget" Expenses:Planned "monthly" 5.00 EUR

* Operations

2026-01-05 * "Opening balance"
  Assets:Cash  500.00 EUR
  Equity:Opening-Balances  -500.00 EUR

; lunch comment
2026-01-10 * "Cafe" "Lunch" #trip ^keep ; header note
  time: "12:30"
  custom-key: "kept"
  Expenses:Food  10.00 EUR ; posting note
  Assets:Cash  -10.00 EUR
2026-01-11 * "Shop" "Split"
  Expenses:Food  4 EUR
  Expenses:Home  6 EUR
  Assets:Cash  -10 EUR

2026-01-12 * "Work" "Split income"
  Assets:Bank  100 EUR
  Income:Pay  -60 EUR
  Income:Gift  -40 EUR

2026-01-13 * "Move"
  Assets:Bank  -20 EUR
  Assets:Cash  20 EUR
; after the move

2026-01-14 * "Exchange"
  Assets:Bank  -10 EUR @@ 11 USD
  Assets:Usd  11 USD

2026-01-15 * "Undone"
  Expenses:Food  1 EUR
  Assets:Cash  -1 EUR
"""


class FixedClock(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> "FixedClock":
        return cls(2026, 6, 1, 9, 30, tzinfo=tz)


@pytest.fixture(autouse=True)
def repeatable_saves(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Fixed time and identifiers, so that two runs can write the same bytes."""

    def restart() -> None:
        numbers = itertools.count(1)
        monkeypatch.setattr("app.journal.uuid4", lambda: UUID(int=next(numbers)))

    monkeypatch.setattr("app.journal.datetime", FixedClock)
    restart()
    return restart


async def opened(directory: Path, text: str, engine: bool) -> Journal:
    directory.mkdir(exist_ok=True)
    (directory / FILENAME).write_bytes(text.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME), today=lambda: TODAY, reader=reader_factory(engine)
    )
    await journal.load()
    return journal


def stored(directory: Path) -> str:
    return (directory / FILENAME).read_bytes().decode()


def backups(directory: Path) -> set[Path]:
    return set((directory / "backups").glob("*"))


def valid(source: str) -> None:
    assert [error.message for error in loader.load_string(source)[1]] == []


def named(journal: Journal, narration: str) -> str:
    return next(t.id for t in journal.ledger.transactions if t.narration == narration)


Step = Callable[[Journal], Awaitable[object]]


def edit(narration: str, account: str, category: str, amount: str, **options: object) -> Step:
    async def step(journal: Journal) -> object:
        original = journal.transaction_for_edit(named(journal, narration))
        rest = dict(options)
        occurred = str(rest.pop("occurred", original.date.isoformat()))
        timestamp = str(rest.pop("timestamp", original.timestamp))
        return await journal.edit_transaction(
            original.id,
            account,
            category,
            amount,
            original.payee,
            occurred,
            timestamp,
            original.narration,
            journal.source,
            **rest,  # type: ignore[arg-type]
        )

    return step


def transfer(narration: str, destination: str, amount: str, fee: str, **options: object) -> Step:
    async def step(journal: Journal) -> object:
        original = journal.transaction_for_edit(named(journal, narration))
        return await journal.save_transfer(
            "Assets:Bank",
            destination,
            amount,
            fee,
            BANK_FEES,
            "added",
            original.date.isoformat(),
            original.timestamp,
            original.narration,
            original.payee,
            journal.source,
            identifier=original.id,
            **options,  # type: ignore[arg-type]
        )

    return step


async def reimburse(journal: Journal) -> object:
    return await journal.add_incoming(
        "Assets:Cash",
        "Expenses:Food",
        "2",
        "",
        "2026-01-20",
        "reimbursement",
        "Refund",
        "2026-01-20T10:00:00",
        named(journal, "Split"),
        journal.source,
    )


async def adjust(journal: Journal) -> object:
    return await journal.add_incoming(
        "Assets:Cash",
        ADJUSTMENTS,
        "3",
        "",
        "2026-01-21",
        "adjustment",
        "Found",
        "2026-01-21T10:00:00",
    )


def account(
    identifier: str, name: str, opening: str | None, active: bool = True, on: date | None = None
) -> Step:
    return lambda j: j.edit_account(
        identifier, name, opening, active, j.source, opening_date=on or None
    )


async def undo(journal: Journal) -> object:
    entry = source_transaction(journal.codec.document(journal.source), named(journal, "Undone"))
    return await journal.delete_fingerprinted(transaction_fingerprint(entry), journal.source)


def undo_by_index() -> Step:
    """The same removal without this test parsing the whole journal itself."""

    async def step(journal: Journal) -> object:
        identifier = named(journal, "Undone")
        index = await journal.fingerprints()
        fingerprint = next(key for key, found in index.items() if found == (identifier,))
        return await journal.delete_fingerprinted(fingerprint, journal.source)

    return step


WORKFLOW: list[tuple[str, Step]] = [
    (
        "edit expense",
        edit(
            "Lunch",
            "Assets:Bank",
            "Expenses:Home",
            "12.50",
            occurred="2026-01-09",
            timestamp="2026-01-09T08:15:00",
        ),
    ),
    (
        "add fee",
        edit(
            "Lunch",
            "Assets:Bank",
            "Expenses:Home",
            "12.50",
            fee="1",
            fee_category=BANK_FEES,
        ),
    ),
    ("remove fee", edit("Lunch", "Assets:Bank", "Expenses:Home", "12.50", fee="0")),
    (
        "split expense",
        edit(
            "Split",
            "Assets:Cash",
            "Expenses:Food",
            "10",
            lines=[("Expenses:Home", "7"), ("Expenses:Food", "3")],
        ),
    ),
    (
        "split income",
        edit(
            "Split income",
            "Assets:Bank",
            "Income:Pay",
            "100",
            lines=[("Income:Pay", "70"), ("Income:Gift", "30")],
        ),
    ),
    ("transfer", transfer("Move", "Assets:Cash", "25", "0")),
    ("transfer fee", transfer("Move", "Assets:Cash", "25", "0.50")),
    ("exchange", transfer("Exchange", "Assets:Usd", "12", "0", destination_amount="13")),
    ("reimbursement", reimburse),
    ("adjustment", adjust),
    ("rename account", account("Assets:Cash", "Wallet", "500.00")),
    ("opening balance", account("Assets:Cash", "Wallet", "600")),
    ("opening date", account("Assets:Cash", "Wallet", "600", on=date(2026, 1, 3))),
    ("first opening", account("Assets:Bank", "Bank", "50", on=date(2026, 1, 2))),
    ("deactivate account", account("Assets:Empty", "Empty", None, False)),
    (
        "edit category",
        lambda j: j.edit_category(
            "Expenses:Home", "House", False, j.source, opened=date(2025, 12, 31)
        ),
    ),
    ("delete category", lambda j: j.delete_category("Expenses:Spare", j.source)),
    ("delete account", lambda j: j.delete_account("Assets:Empty", j.source)),
    (
        "new budget",
        lambda j: j.save_budget(
            "Expenses:Food", date(2026, 2, 1), "monthly", "120", "EUR", j.source
        ),
    ),
    (
        "edit budget",
        lambda j: j.save_budget(
            "Expenses:Food",
            date(2026, 1, 1),
            "weekly",
            "30",
            "EUR",
            j.source,
            identifier=j.ledger.budgets[0].id,
        ),
    ),
    ("delete budget", lambda j: j.delete_budget(j.ledger.budgets[0].id, j.source)),
    ("swap currencies", lambda j: j.set_operating_currencies("USD EUR", j.source)),
    ("remove currency", lambda j: j.set_operating_currencies("USD", j.source)),
    ("add currencies", lambda j: j.set_operating_currencies("USD EUR UAH", j.source)),
    (
        "create account",
        lambda j: j.create_account(
            "New", "New", "EUR", "5", opened=date(2025, 12, 1), opening_date=date(2025, 12, 1)
        ),
    ),
    (
        "delete expense",
        lambda j: j.delete_transaction(named(j, "Lunch"), j.source),
    ),
    ("undo import", undo_by_index()),
]


async def run_workflow(journal: Journal, directory: Path) -> list[str]:
    results = []
    for label, step in WORKFLOW:
        before = stored(directory)
        await step(journal)
        after = stored(directory)
        assert after != before, label
        assert after == journal.source, label
        valid(after)
        results.append(after)
    return results


@NEW_ENGINE
@NEWLINES
def test_both_engines_save_the_same_valid_bytes(
    tmp_path: Path, newline: str, repeatable_saves: Callable[[], None]
) -> None:
    text = JOURNAL.replace("\n", newline)
    valid(text)

    async def run(engine: bool) -> list[str]:
        repeatable_saves()
        directory = tmp_path / str(engine)
        return await run_workflow(await opened(directory, text, engine), directory)

    old, new = asyncio.run(run(False)), asyncio.run(run(True))

    for (label, _step), expected, actual in zip(WORKFLOW, old, new, strict=True):
        assert actual == expected, label
    final = old[-1]
    for kept in ("; accounts", "; lunch comment", "; after the move", "; budget note"):
        assert kept in final


HAND_WRITTEN = '2026-1-16 * "Hand \\q written"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n'
HAND_WRITTEN_JOURNAL = (
    "* Book\n"
    + JOURNAL.replace('option "operating_currency" "USD"', 'option "operating_currency" "usd"')
    + HAND_WRITTEN
)
# These rewrite the `option` lines, which this journal writes its own way.
CURRENCY_STEPS = {"swap currencies", "remove currency", "add currencies"}


@NEW_ENGINE
@NEWLINES
def test_hand_written_forms_survive_saves_with_both_engines(
    tmp_path: Path, newline: str, repeatable_saves: Callable[[], None]
) -> None:
    text = HAND_WRITTEN_JOURNAL.replace("\n", newline)
    valid(text)
    steps = [(label, step) for label, step in WORKFLOW if label not in CURRENCY_STEPS]

    async def run(engine: bool) -> list[str]:
        repeatable_saves()
        directory = tmp_path / str(engine)
        journal = await opened(directory, text, engine)
        assert stored(directory) == text, "opening rewrites nothing"
        results = []
        for label, step in steps:
            await step(journal)
            results.append(stored(directory))
            assert results[-1] == journal.source, label
            valid(results[-1])
        return results

    old, new = asyncio.run(run(False)), asyncio.run(run(True))

    for (label, _step), expected, actual in zip(steps, old, new, strict=True):
        assert actual == expected, label
    final = new[-1].replace(newline, "\n")
    assert final.startswith("* Book\n")
    assert 'option "operating_currency" "usd"\n' in final
    assert HAND_WRITTEN in final


@NEW_ENGINE
@NEWLINES
def test_editing_a_hand_written_transaction_saves_the_same_bytes_with_both_engines(
    tmp_path: Path, newline: str, repeatable_saves: Callable[[], None]
) -> None:
    text = HAND_WRITTEN_JOURNAL.replace("\n", newline)

    async def run(engine: bool) -> str:
        repeatable_saves()
        directory = tmp_path / str(engine)
        journal = await opened(directory, text, engine)
        await edit("Hand q written", "Assets:Cash", "Expenses:Food", "2")(journal)
        valid(stored(directory))
        return stored(directory)

    old, new = asyncio.run(run(False)), asyncio.run(run(True))

    assert new == old
    assert new != text
    assert new.startswith("* Book" + newline)
    assert f'option "operating_currency" "usd"{newline}' in new


@NEW_ENGINE
@NEWLINES
def test_repeated_options_survive_saves_with_both_engines(
    tmp_path: Path, newline: str, repeatable_saves: Callable[[], None]
) -> None:
    options = JOURNAL.split("\n\n", 1)[0] + "\n"
    text = (options + JOURNAL).replace("\n", newline)
    valid(text)

    async def run(engine: bool) -> list[str]:
        repeatable_saves()
        directory = tmp_path / str(engine)
        return await run_workflow(await opened(directory, text, engine), directory)

    old, new = asyncio.run(run(False)), asyncio.run(run(True))

    for (label, _step), expected, actual in zip(WORKFLOW, old, new, strict=True):
        assert actual == expected, label


@ENGINES
def test_each_save_keeps_the_journal_valid(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, engine)
        await run_workflow(journal, tmp_path)
        assert journal.ready

    asyncio.run(scenario())


@NEW_ENGINE
def test_saving_with_the_new_engine_never_parses_the_whole_journal_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import textmoney_engine

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the whole journal was parsed by the established reader")

    for name in ("parse", "_parse", "read", "document"):
        monkeypatch.setattr(JournalCodec, name, forbidden)
    loads: list[str] = []
    load_text = textmoney_engine.load_text

    def counted(text: str, **options: Any) -> textmoney_engine.Loaded:
        loads.append(text)
        return load_text(text, **options)

    monkeypatch.setattr(textmoney_engine, "load_text", counted)

    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, True)
        for label, step in WORKFLOW:
            loads.clear()
            await step(journal)
            assert loads == [journal.source], label

    asyncio.run(scenario())


def decorated() -> str:
    """Every kind of entry with comments, tags, links and user metadata around it."""
    blocks = JOURNAL.split("\n2026-01-10")[0]
    for day in range(10, 16):
        blocks += (
            f"\n; above {day}\n"
            f'2026-01-{day} * "Payee {day}" "Entry {day}" #tag ^link-{day} ; header {day}\n'
            '  time: "10:00"\n'
            "  ; inside\n"
            '  user-note: "kept"\n'
            f"  Expenses:Food  {day}.00 EUR ; posting {day}\n"
            f"  Assets:Cash  -{day}.00 EUR\n"
            "  ; after the postings\n"
        )
    return blocks


SOURCES = {
    "decorated": decorated,
    "compatibility": lambda: FIXTURE.read_text(encoding="utf-8"),
}


@ENGINES
@NEWLINES
@pytest.mark.parametrize("source", list(SOURCES))
def test_deleting_each_transaction_matches_a_whole_document_splice(
    tmp_path: Path, engine: bool, newline: str, source: str
) -> None:
    text = SOURCES[source]().replace("\n", newline)
    document = JournalCodec(today=lambda: TODAY).document(text)
    entries = [e for e in document.raw_directives if isinstance(e, models.Transaction)]

    async def scenario() -> None:
        for entry in entries:
            journal = await opened(tmp_path, text, engine)
            await journal.delete_fingerprinted(transaction_fingerprint(entry), journal.source)
            assert stored(tmp_path) == replace_directive(text, entry, None)

    assert entries
    asyncio.run(scenario())


@ENGINES
@NEWLINES
@pytest.mark.parametrize("source", list(SOURCES))
def test_editing_each_expense_and_name_matches_a_whole_document_splice(
    tmp_path: Path, engine: bool, newline: str, source: str
) -> None:
    text = SOURCES[source]().replace("\n", newline)
    codec = JournalCodec(today=lambda: TODAY)

    async def scenario() -> None:
        journal = await opened(tmp_path, text, engine)
        ledger = journal.ledger
        edited = 0
        for transaction in ledger.transactions:
            if transaction.kind != "expense" or len(transaction.postings) != 2:
                continue
            asset, category = sorted(transaction.postings, key=lambda p: p.amount)
            if not ledger.category_active(category.account):
                continue
            journal = await opened(tmp_path, text, engine)
            await journal.edit_transaction(
                transaction.id,
                asset.account,
                category.account,
                str(category.amount),
                transaction.payee,
                transaction.date.isoformat(),
                transaction.timestamp,
                "Changed",
                journal.source,
            )
            entry = source_transaction(codec.document(text), transaction.id)
            expected = replace_directive(
                text, entry, lambda e=entry: setattr(e, "narration", "Changed")
            )
            assert stored(tmp_path) == expected, transaction.id
            edited += 1
        assert edited

        for item in (*ledger.accounts, *ledger.categories):
            journal = await opened(tmp_path, text, engine)
            if item.id.startswith(("Expenses:", "Income:")):
                await journal.edit_category(item.id, "Renamed", item.active, journal.source)
            else:
                await journal.edit_account(item.id, "Renamed", None, item.active, journal.source)
            opening = next(
                e
                for e in codec.document(text).raw_directives
                if isinstance(e, models.Open) and e.account == item.id
            )

            def rename(entry: models.Open = opening, active: bool = item.active) -> None:
                entry.meta["name"] = "Renamed"
                if not active or "textmoney-active" in entry.meta:
                    entry.meta["textmoney-active"] = active

            assert stored(tmp_path) == replace_directive(text, opening, rename), item.id

        for budget in ledger.budgets:
            journal = await opened(tmp_path, text, engine)
            await journal.delete_budget(budget.id, journal.source)
            line = int(budget.id.rsplit("-", 1)[1])
            entry = next(
                e
                for e in codec.document(text).raw_directives
                if isinstance(e, models.Custom)
                and e.token_store.get_position(e.raw_date.first_token).line + 1 == line
            )
            assert stored(tmp_path) == replace_directive(text, entry, None), budget.id

    asyncio.run(scenario())


@ENGINES
def test_a_save_of_several_entries_is_one_write_with_one_backup(
    tmp_path: Path, engine: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, engine)
        writes = 0
        write = journal.storage.write

        async def counted(*files: Any, **options: bool) -> str | None:
            nonlocal writes
            writes += 1
            return await write(*files, **options)

        monkeypatch.setattr(journal.storage, "write", counted)
        before = backups(tmp_path)
        # The name, the opening balance and the equity account's opening date.
        backup = await journal.edit_account(
            "Assets:Cash", "Wallet", "600", True, journal.source, opening_date=date(2026, 1, 3)
        )

        assert writes == 1
        assert backups(tmp_path) - before == {tmp_path / str(backup)}
        assert (tmp_path / str(backup)).read_bytes().decode() == JOURNAL
        assert "2026-01-03 open Equity:Opening-Balances" in journal.source
        assert '2026-01-03 * "Opening balance"\n  Assets:Cash  600 EUR' in journal.source

    asyncio.run(scenario())


@ENGINES
def test_a_refused_change_writes_nothing(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, engine)
        before = backups(tmp_path)

        with pytest.raises(JournalRefused):
            # Food is used in January, before this opening date.
            await journal.edit_category(
                "Expenses:Food", "Food", True, journal.source, opened=date(2026, 3, 1)
            )
        with pytest.raises(LedgerError, match="crud_referenced"):
            await journal.delete_category("Expenses:Planned", journal.source)

        assert stored(tmp_path) == JOURNAL == journal.source
        assert backups(tmp_path) == before
        assert journal.ready and journal.refusal is None
        await journal.delete_transaction(named(journal, "Lunch"), journal.source)

    asyncio.run(scenario())


@ENGINES
def test_a_journal_changed_since_the_form_opened_is_a_conflict(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, engine)
        form = journal.source
        lunch = named(journal, "Lunch")
        await journal.set_operating_currencies("EUR", journal.source)
        saved = stored(tmp_path)

        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.delete_transaction(lunch, form)
        assert stored(tmp_path) == saved

        outside = saved + "; written by another app\n"
        (tmp_path / FILENAME).write_bytes(outside.encode())
        with pytest.raises(ConflictError):
            await journal.delete_transaction(named(journal, "Lunch"), journal.source)
        assert stored(tmp_path) == outside

    asyncio.run(scenario())


def test_save_durations_are_logged_without_journal_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, JOURNAL, False)
        caplog.set_level("INFO", logger="app.journal")
        await journal.delete_transaction(named(journal, "Lunch"), journal.source)

    asyncio.run(scenario())

    (message,) = [r.getMessage() for r in caplog.records if r.name == "app.journal"]
    assert message.startswith("Journal saved in ")
    assert "changes" in message and "check" in message and "write" in message
    assert "Lunch" not in message


# Journals that leave amounts out for Beancount to work out. Only the new engine opens them.
LEFT_OUT_JOURNAL = """option "operating_currency" "EUR"

2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Assets:Bank EUR
2026-01-05 open Equity:Opening-Balances
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Home
2026-01-01 open Income:Pay
2026-01-01 custom "budget" Expenses:Food "monthly" 100.00 EUR

* Operations

2026-01-05 * "Opening balance"
  Assets:Cash  500.00 EUR
  Equity:Opening-Balances

; lunch comment
2026-01-10 * "Cafe" "Lunch" #trip ^keep ; header note
  time: "12:30"
  custom-key: "kept"
  Expenses:Food  10.00 EUR ; posting note
  Assets:Cash

2026-01-11 * "Shop" "Category"
  Expenses:Food
  Assets:Cash  -4.50 EUR

2026-01-12 * "Shop" "Plain number"
  Expenses:Food  4.50
  Assets:Cash  -4.50 EUR

2026-01-13 * "Shop" "Only currency"
  Expenses:Food  3.00 EUR
  Assets:Cash  EUR

2026-01-14 * "Shop" "Zero line"
  Expenses:Food  6.00 EUR
  Assets:Cash  -6.00 EUR
  Expenses:Home

2026-01-15 * "Move"
  Assets:Bank
  Assets:Cash  20.00 EUR

2026-01-16 * "Shop" "Other"
  Expenses:Food  1.00 EUR
  Assets:Cash  -1.00 EUR

2026-01-17 * "Shop" "Split"
  Expenses:Food  4.00 EUR
  Expenses:Home
  Assets:Cash  -10.00 EUR

2026-01-18 * "Work" "Pay"
  Assets:Bank
  Income:Pay  -100.00 EUR

2026-01-19 * "Shop" "Refund"
  Assets:Cash
  Expenses:Food  -2.00 EUR
"""
# The lines that leave something out, and how many there are of each.
LEFT_OUT_LINES = {
    "  Equity:Opening-Balances\n": 1,
    "  Assets:Cash\n": 2,
    "  Expenses:Food\n": 1,
    "  Expenses:Food  4.50\n": 1,
    "  Assets:Cash  EUR\n": 1,
    "  Expenses:Home\n": 2,
    "  Assets:Bank\n": 2,
}
# Which of them belong to which transaction.
LEFT_OUT_OF = {
    "Opening balance": ["  Equity:Opening-Balances\n"],
    "Lunch": ["  Assets:Cash\n"],
    "Category": ["  Expenses:Food\n"],
    "Plain number": ["  Expenses:Food  4.50\n"],
    "Only currency": ["  Assets:Cash  EUR\n"],
    "Zero line": ["  Expenses:Home\n"],
    "Move": ["  Assets:Bank\n"],
    "Split": ["  Expenses:Home\n"],
    "Pay": ["  Assets:Bank\n"],
    "Refund": ["  Assets:Cash\n"],
}


def left_out_lines(source: str) -> dict[str, int]:
    text = "\n" + source.replace("\r\n", "\n")
    return {line: text.count("\n" + line) for line in LEFT_OUT_LINES}


async def opened_left_out(directory: Path, newline: str = "\n") -> Journal:
    return await opened(directory, LEFT_OUT_JOURNAL.replace("\n", newline), True)


def parsed(source: str) -> models.File:
    """The text as written, with no accounting: the reader refuses left-out amounts."""
    return JournalCodec(today=lambda: TODAY).parser.parse(source, models.File)


def written_postings(source: str, narration: str) -> list[tuple[str, Any, str | None]]:
    entry = next(
        e
        for e in parsed(source).raw_directives
        if isinstance(e, models.Transaction) and (e.narration or e.payee) == narration
    )
    return [
        (p.account, p.number, p.currency) for p in entry.postings if isinstance(p, models.Posting)
    ]


@NEW_ENGINE
@NEWLINES
def test_a_journal_with_left_out_amounts_opens_and_is_not_written(
    tmp_path: Path, newline: str
) -> None:
    text = LEFT_OUT_JOURNAL.replace("\n", newline)
    valid(text)

    async def scenario() -> None:
        journal = await opened_left_out(tmp_path, newline)
        assert journal.ready and journal.refusal is None
        assert stored(tmp_path) == text
        assert not (tmp_path / "backups").exists()
        postings = {
            t.narration: [(p.account, p.amount, p.currency) for p in t.postings]
            for t in journal.ledger.transactions
        }
        assert postings["Lunch"] == [
            ("Expenses:Food", Decimal("10.00"), "EUR"),
            ("Assets:Cash", Decimal("-10.00"), "EUR"),
        ]
        assert postings["Category"][0] == ("Expenses:Food", Decimal("4.50"), "EUR")
        assert postings["Plain number"][0] == ("Expenses:Food", Decimal("4.50"), "EUR")
        assert postings["Only currency"][1] == ("Assets:Cash", Decimal("-3.00"), "EUR")
        assert [p[0] for p in postings["Zero line"]] == ["Expenses:Food", "Assets:Cash"]
        assert postings["Move"][0] == ("Assets:Bank", Decimal("-20.00"), "EUR")
        assert postings["Opening balance"][1] == (
            "Equity:Opening-Balances",
            Decimal("-500.00"),
            "EUR",
        )

    asyncio.run(scenario())


OTHER_ENTRIES: list[tuple[str, Step]] = [
    ("add expense", lambda j: j.add_expense("Assets:Bank", "Expenses:Home", "3", "", "2026-01-20")),
    ("edit another transaction", edit("Other", "Assets:Bank", "Expenses:Home", "2")),
    ("delete another transaction", lambda j: j.delete_transaction(named(j, "Other"), j.source)),
    (
        "edit a budget",
        lambda j: j.save_budget(
            "Expenses:Food",
            date(2026, 1, 1),
            "weekly",
            "30",
            "EUR",
            j.source,
            identifier=j.ledger.budgets[0].id,
        ),
    ),
    ("rename an account", account("Assets:Cash", "Wallet", "500.00")),
    ("deactivate an account", account("Assets:Bank", "Bank", None, False)),
    (
        "link a refund to a left-out expense",
        lambda j: j.add_incoming(
            "Assets:Cash",
            "Expenses:Food",
            "2",
            "",
            "2026-01-20",
            "reimbursement",
            "Refund",
            "2026-01-20T10:00:00",
            named(j, "Lunch"),
            j.source,
        ),
    ),
]


@NEW_ENGINE
def test_saving_another_entry_leaves_every_left_out_line_as_written(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        for label, step in OTHER_ENTRIES:
            before = stored(tmp_path)
            await step(journal)
            after = stored(tmp_path)
            assert after != before, label
            assert after == journal.source, label
            valid(after)
            assert left_out_lines(after) == LEFT_OUT_LINES, label
            assert journal.ready, label

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_a_category_branch_leaves_left_out_amounts_left_out(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        before = stored(tmp_path)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:Meals", before)
        await journal.migrate_category(plan)
        after = stored(tmp_path)
        valid(after)
        assert after == before.replace("Expenses:Food", "Expenses:Meals")
        assert after.count("\n  Expenses:Meals\n") == 1
        assert "\n  Expenses:Meals  4.50\n" in after
        assert journal.ready

    asyncio.run(scenario())


FORM_EDITS: dict[str, Step] = {
    "Lunch": edit("Lunch", "Assets:Cash", "Expenses:Food", "11.00"),
    "Category": edit("Category", "Assets:Cash", "Expenses:Home", "4.50"),
    "Plain number": edit("Plain number", "Assets:Cash", "Expenses:Food", "5"),
    "Only currency": edit("Only currency", "Assets:Cash", "Expenses:Food", "3.50"),
    "Zero line": edit("Zero line", "Assets:Cash", "Expenses:Food", "7"),
    "Move": transfer("Move", "Assets:Cash", "25", "0"),
    "Split": edit(
        "Split",
        "Assets:Cash",
        "Expenses:Food",
        "10",
        lines=[("Expenses:Home", "7"), ("Expenses:Food", "3")],
    ),
    "Pay": edit("Pay", "Assets:Bank", "Income:Pay", "120"),
    "Refund": edit("Refund", "Assets:Cash", "Expenses:Food", "3"),
    "Opening balance": account("Assets:Cash", "Cash", "600"),
}


@NEW_ENGINE
@pytest.mark.parametrize("narration", list(FORM_EDITS))
def test_editing_a_left_out_transaction_writes_its_amounts_and_keeps_the_rest(
    tmp_path: Path, narration: str
) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        before = stored(tmp_path)
        await FORM_EDITS[narration](journal)
        after = stored(tmp_path)
        valid(after)
        assert after == journal.source and journal.ready
        # Every other transaction still leaves out what it left out.
        expected = dict(LEFT_OUT_LINES)
        for line in LEFT_OUT_OF[narration]:
            if narration != "Zero line":
                expected[line] -= 1
        assert left_out_lines(after) == expected
        written = written_postings(after, narration)
        if narration == "Zero line":
            # The line worked out as zero is not one the form knows; it stays as written.
            assert [p[0] for p in written] == ["Expenses:Food", "Assets:Cash", "Expenses:Home"]
            written = written[:2]
        assert all(number is not None and currency is not None for _, number, currency in written)
        # Nothing else changed: every other transaction is in the text as it was written.
        for entry in parsed(before).raw_directives:
            if isinstance(entry, models.Transaction) and (entry.narration or "") != narration:
                assert render(entry) in after
        assert "; lunch comment" in after and "^keep" in after

    asyncio.run(scenario())


@NEW_ENGINE
def test_changing_only_the_description_still_writes_the_amounts(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        original = journal.transaction_for_edit(named(journal, "Lunch"))
        await journal.edit_transaction(
            original.id,
            "Assets:Cash",
            "Expenses:Food",
            "10.00",
            original.payee,
            original.date.isoformat(),
            original.timestamp,
            "Late lunch",
            journal.source,
        )
        after = stored(tmp_path)
        valid(after)
        assert [(a, n, c) for a, n, c in written_postings(after, "Late lunch")] == [
            ("Expenses:Food", Decimal("10.00"), "EUR"),
            ("Assets:Cash", Decimal("-10.00"), "EUR"),
        ]
        for kept in ("#trip ^keep", "; header note", 'custom-key: "kept"', "; posting note"):
            assert kept in after
        assert 'time: "12:30"' in after

    asyncio.run(scenario())


@NEW_ENGINE
def test_deleting_a_left_out_transaction_removes_exactly_its_text(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        before = stored(tmp_path)
        entry = source_transaction(parsed(before), named(journal, "Lunch"))
        await journal.delete_transaction(named(journal, "Lunch"), journal.source)
        assert stored(tmp_path) == replace_directive(before, entry, None)
        valid(stored(tmp_path))

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_left_out_transaction_has_a_fingerprint_and_is_deleted_by_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened_left_out(tmp_path)
        before = stored(tmp_path)
        identifier = named(journal, "Zero line")
        entry = source_transaction(parsed(before), identifier)
        fingerprint = transaction_fingerprint(entry)
        assert (identifier,) == (await journal.fingerprints())[fingerprint]
        await journal.delete_fingerprinted(fingerprint, journal.source)
        assert stored(tmp_path) == replace_directive(before, entry, None)
        valid(stored(tmp_path))

    asyncio.run(scenario())


# A journal with closed accounts and categories, the `close` lines among the other entries.
CLOSED_JOURNAL = (
    JOURNAL.replace(
        "2026-01-01 open Assets:Empty EUR\n",
        "2026-01-01 open Assets:Empty EUR\n"
        "2026-01-01 open Assets:Old EUR\n"
        '2026-03-01 close Assets:Old ; closed with a comment\n  why: "moved"\n',
        1,
    )
    .replace(
        "2026-01-01 open Expenses:Home\n",
        "2026-01-01 open Expenses:Home\n"
        "2026-01-01 open Expenses:Gone\n"
        "2026-01-01 open Expenses:Unused\n"
        "2026-01-01 open Assets:Unused EUR\n"
        "2026-02-01 close Assets:Unused\n"
        "2026-02-01 close Expenses:Unused\n",
        1,
    )
    .replace(
        "* Operations\n",
        "2026-03-01 close Expenses:Gone\n* Operations\n",
        1,
    )
    + """
2026-01-06 * "Opening balance"
  Assets:Old  50.00 EUR
  Equity:Opening-Balances  -50.00 EUR

2026-02-10 * "Shop" "Old purchase"
  Expenses:Food  5.00 EUR
  Assets:Old  -5.00 EUR

2026-02-12 * "Shop" "Gone purchase"
  Expenses:Gone  3.00 EUR
  Assets:Cash  -3.00 EUR

2026-03-01 * "Shop" "Last day"
  Expenses:Gone  1.00 EUR
  Assets:Old  -1.00 EUR
"""
)


def close_lines(source: str) -> list[str]:
    return [line for line in source.splitlines(keepends=True) if " close " in line]


CLOSE_LINES = close_lines(CLOSED_JOURNAL)

CLOSED_OTHER_ENTRIES: list[tuple[str, Step]] = [
    ("add expense", lambda j: j.add_expense("Assets:Bank", "Expenses:Home", "3", "", "2026-04-20")),
    ("edit another transaction", edit("Lunch", "Assets:Bank", "Expenses:Home", "2")),
    (
        "edit a budget",
        lambda j: j.save_budget(
            "Expenses:Food",
            date(2026, 1, 1),
            "weekly",
            "30",
            "EUR",
            j.source,
            identifier=j.ledger.budgets[0].id,
        ),
    ),
    ("rename an account", account("Assets:Cash", "Wallet", "500.00")),
    (
        "link a refund",
        lambda j: j.add_incoming(
            "Assets:Bank",
            "Expenses:Home",
            "2",
            "",
            "2026-04-20",
            "reimbursement",
            "Refund",
            "2026-04-20T10:00:00",
            named(j, "Lunch"),
            j.source,
        ),
    ),
    ("deactivate an account", account("Assets:Bank", "Bank", None, False)),
    ("delete another transaction", lambda j: j.delete_transaction(named(j, "Lunch"), j.source)),
]


@NEW_ENGINE
def test_a_journal_with_closed_items_opens_unchanged_and_balances_like_beancount(
    tmp_path: Path,
) -> None:
    valid(CLOSED_JOURNAL)

    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        assert journal.ready and stored(tmp_path) == CLOSED_JOURNAL
        assert not (tmp_path / "backups").exists()
        closed = {
            item.id: item.closed
            for item in (*journal.ledger.accounts, *journal.ledger.categories)
            if item.closed
        }
        assert closed == {
            "Assets:Old": date(2026, 3, 1),
            "Expenses:Gone": date(2026, 3, 1),
            "Assets:Unused": date(2026, 2, 1),
            "Expenses:Unused": date(2026, 2, 1),
        }
        # 50 opening, 5 and 1 spent.
        assert flat_balances(journal.ledger.balances(today=TODAY))["Assets:Old"] == Decimal("44.00")

    asyncio.run(scenario())


@NEW_ENGINE
def test_saving_other_entries_leaves_every_close_line_as_written(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        for label, step in CLOSED_OTHER_ENTRIES:
            before = stored(tmp_path)
            await step(journal)
            after = stored(tmp_path)
            assert after != before, label
            valid(after)
            assert close_lines(after) == CLOSE_LINES, label
            assert 'why: "moved"' in after, label
            assert journal.ready, label

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_another_branch_leaves_close_lines_alone(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        plan = await journal.plan_category_migration(
            "Expenses:Spare", "Expenses:Home:Spare", journal.source
        )
        await journal.migrate_category(plan)
        valid(stored(tmp_path))
        assert close_lines(stored(tmp_path)) == CLOSE_LINES

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_a_closed_category_renames_its_open_and_close_lines(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        plan = await journal.plan_category_migration(
            "Expenses:Gone", "Expenses:Home:Gone", journal.source
        )
        await journal.migrate_category(plan)
        after = stored(tmp_path)
        valid(after)
        assert "2026-01-01 open Expenses:Home:Gone\n" in after
        assert "2026-03-01 close Expenses:Home:Gone\n" in after
        assert "Expenses:Gone" not in after
        assert journal.ready

    asyncio.run(scenario())


@NEW_ENGINE
def test_an_old_transaction_on_a_closed_account_still_saves(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        original = journal.transaction_for_edit(named(journal, "Old purchase"))
        await journal.edit_transaction(
            original.id,
            "Assets:Old",
            "Expenses:Food",
            "6",
            "Shop",
            "2026-03-01",
            original.timestamp,
            "Old purchase",
            journal.source,
        )
        valid(stored(tmp_path))
        assert close_lines(stored(tmp_path)) == CLOSE_LINES
        assert flat_balances(journal.ledger.balances(today=TODAY))["Assets:Old"] == Decimal("43.00")

    asyncio.run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize(
    ("account_id", "category"),
    [("Assets:Old", "Expenses:Food"), ("Assets:Cash", "Expenses:Gone")],
)
def test_a_transaction_cannot_move_after_the_closing_of_what_it_uses(
    tmp_path: Path, account_id: str, category: str
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        before = stored(tmp_path)
        step = edit("Old purchase", account_id, category, "5", occurred="2026-03-02")
        with pytest.raises(LedgerError) as raised:
            await step(journal)
        assert str(raised.value) == CLOSED_REASON
        assert stored(tmp_path) == before and journal.ready

    asyncio.run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize(
    "step",
    [
        lambda j: j.add_expense("Assets:Old", "Expenses:Food", "1", "", "2026-03-02"),
        lambda j: j.add_expense("Assets:Cash", "Expenses:Gone", "1", "", "2026-03-02"),
        lambda j: j.add_incoming("Assets:Old", "Income:Pay", "1", "", "2026-04-01", "income"),
        lambda j: j.save_transfer(
            "Assets:Cash",
            "Assets:Old",
            "1",
            "0",
            BANK_FEES,
            "added",
            "2026-04-01",
            "2026-04-01T10:00:00",
            "",
            "",
            j.source,
        ),
    ],
    ids=["expense account", "expense category", "income", "transfer"],
)
def test_a_new_transaction_after_a_closing_is_refused_and_writes_nothing(
    tmp_path: Path, step: Step
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        before = stored(tmp_path)
        with pytest.raises(LedgerError) as raised:
            await step(journal)
        assert str(raised.value) == CLOSED_REASON
        assert stored(tmp_path) == before and journal.ready
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_new_transaction_on_the_closing_day_is_saved(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        await journal.add_expense("Assets:Old", "Expenses:Gone", "1", "", "2026-03-01")
        valid(stored(tmp_path))
        assert close_lines(stored(tmp_path)) == CLOSE_LINES

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_opening_balance_of_a_closed_account_cannot_move_after_its_closing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        before = stored(tmp_path)
        with pytest.raises(LedgerError) as raised:
            await account("Assets:Old", "Old", "50.00", on=date(2026, 4, 1))(journal)
        assert str(raised.value) == CLOSED_REASON
        # A new opening balance on a closed account without one, too.
        with pytest.raises(LedgerError) as raised:
            await account("Assets:Unused", "Unused", "9", on=date(2026, 4, 1))(journal)
        assert str(raised.value) == CLOSED_REASON
        assert stored(tmp_path) == before
        # The amount alone still saves, on the day it already has.
        await account("Assets:Old", "Old", "60.00")(journal)
        valid(stored(tmp_path))
        assert close_lines(stored(tmp_path)) == CLOSE_LINES

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_category_cannot_become_available_after_its_closing(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        before = stored(tmp_path)
        with pytest.raises(LedgerError) as raised:
            await journal.edit_category(
                "Expenses:Gone", "Gone", True, journal.source, opened=date(2026, 3, 2)
            )
        assert str(raised.value) == "crud_opened_after_close"
        assert stored(tmp_path) == before
        await journal.edit_category("Expenses:Gone", "Gone", True, journal.source)
        assert close_lines(stored(tmp_path)) == CLOSE_LINES

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_closed_item_cannot_be_deleted_while_its_close_line_names_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, CLOSED_JOURNAL, True)
        before = stored(tmp_path)
        for step, reason in (
            (lambda: journal.delete_account("Assets:Old", journal.source), "crud_has_history"),
            (lambda: journal.delete_category("Expenses:Gone", journal.source), "crud_has_history"),
            (lambda: journal.delete_account("Assets:Unused", journal.source), "crud_referenced"),
            (lambda: journal.delete_category("Expenses:Unused", journal.source), "crud_referenced"),
        ):
            with pytest.raises(LedgerError) as raised:
                await step()
            assert str(raised.value) == reason
        assert stored(tmp_path) == before

    asyncio.run(scenario())


# --- Balance checks ---------------------------------------------------------------------------

CHECKS_JOURNAL = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Assets:Spare EUR
2026-01-01 open Liabilities:Card EUR
  name: "Card"
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Home
2026-01-05 * "Opening"
  Assets:Cash  187.60 EUR
  Equity:Opening-Balances  -187.60 EUR
2026-01-10 * "Lunch"
  Expenses:Food  10.00 EUR
  Assets:Cash  -10.00 EUR
2026-02-01 * "Card spend"
  Expenses:Food  520.00 EUR
  Liabilities:Card  -520.00 EUR
"""
LUNCH_CHECK = "2026-01-11 balance Assets:Cash 177.60 EUR\n"


def balance_lines(source: str) -> list[str]:
    return [line for line in source.splitlines(keepends=True) if " balance " in line]


async def with_checks(directory: Path, extra: str = "", engine: bool = True) -> Journal:
    return await opened(directory, CHECKS_JOURNAL + extra, engine)


@NEW_ENGINE
def test_a_new_check_is_written_as_a_standard_balance_line_dated_the_next_day(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        before = stored(tmp_path)

        await journal.save_balance_check("Assets:Cash", date(2026, 1, 10), "177.6", journal.source)

        assert stored(tmp_path) == before + "\n" + LUNCH_CHECK
        valid(stored(tmp_path))
        (check,) = journal.ledger.balance_checks
        assert (check.account, check.date, check.amount, check.failed) == (
            "Assets:Cash",
            date(2026, 1, 11),
            Decimal("177.60"),
            False,
        )
        assert journal.new_check_failures == ()

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_check_for_today_is_written_for_tomorrow(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        await journal.save_balance_check("Assets:Cash", TODAY, "177.60", journal.source)
        assert stored(tmp_path).endswith("2026-06-02 balance Assets:Cash 177.60 EUR\n")

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_check_that_does_not_match_writes_nothing(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        before, saved = stored(tmp_path), backups(tmp_path)

        for actual in ("177.5", "177.59", "177.61", "0", "-177.60"):
            with pytest.raises(LedgerError, match="balance_check_mismatch"):
                await journal.save_balance_check(
                    "Assets:Cash", date(2026, 1, 10), actual, journal.source
                )

        assert stored(tmp_path) == before
        assert backups(tmp_path) == saved
        assert journal.ledger.balance_checks == ()

    asyncio.run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize(
    ("account", "end_of", "actual", "reason"),
    [
        ("Assets:Cash", date(2025, 12, 31), "0", "balance_check_date"),
        ("Assets:Cash", date(2026, 6, 2), "177.60", "balance_check_date"),
        ("Assets:Cash", date(2026, 1, 10), "abc", "balance_check_amount"),
        ("Assets:Cash", date(2026, 1, 10), "", "balance_check_amount"),
        ("Assets:Cash", date(2026, 1, 10), "1.234", "balance_check_amount"),
        ("Assets:Cash", date(2026, 1, 10), "1e3", "balance_check_amount"),
        ("Expenses:Food", date(2026, 1, 10), "10", "crud_missing"),
        ("Assets:Nothing", date(2026, 1, 10), "0", "crud_missing"),
    ],
)
def test_a_check_with_a_bad_day_amount_or_account_is_refused(
    tmp_path: Path, account: str, end_of: date, actual: str, reason: str
) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        before = stored(tmp_path)
        with pytest.raises(LedgerError, match=reason):
            await journal.save_balance_check(account, end_of, actual, journal.source)
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_day_an_account_opens_can_be_checked(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        await journal.save_balance_check("Assets:Spare", date(2026, 1, 1), "0", journal.source)
        assert stored(tmp_path).endswith("2026-01-02 balance Assets:Spare 0.00 EUR\n")
        valid(stored(tmp_path))

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_debt_is_written_as_a_negative_balance(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)

        await journal.save_balance_check(
            "Liabilities:Card", date(2026, 2, 1), "520", journal.source
        )

        assert stored(tmp_path).endswith("2026-02-02 balance Liabilities:Card -520.00 EUR\n")
        valid(stored(tmp_path))
        with pytest.raises(LedgerError, match="balance_check_mismatch"):
            await journal.save_balance_check(
                "Liabilities:Card", date(2026, 2, 1), "-520", journal.source
            )

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_amount_is_written_with_the_currency_s_decimal_places(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        await journal.save_balance_check("Assets:Spare", date(2026, 1, 10), "0", journal.source)
        assert stored(tmp_path).endswith(" balance Assets:Spare 0.00 EUR\n")

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_new_check_for_a_day_that_has_one_changes_that_line(tmp_path: Path) -> None:
    async def scenario() -> None:
        extra = '\n2026-01-11 balance Assets:Cash 177.61 ~ 0.05 EUR\n  note: "kept"\n; after\n'
        journal = await with_checks(tmp_path, extra)
        assert not journal.ledger.balance_checks[0].failed

        await journal.save_balance_check("Assets:Cash", date(2026, 1, 10), "177.60", journal.source)

        assert stored(tmp_path) == CHECKS_JOURNAL + (
            '\n2026-01-11 balance Assets:Cash 177.60 ~ 0.05 EUR\n  note: "kept"\n; after\n'
        )
        assert len(journal.ledger.balance_checks) == 1
        valid(stored(tmp_path))

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_check_that_already_says_it_is_not_written_again(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n" + LUNCH_CHECK)
        before = stored(tmp_path)
        await journal.save_balance_check("Assets:Cash", date(2026, 1, 10), "177.60", journal.source)
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_several_checks_on_one_day_are_not_replaced(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n" + LUNCH_CHECK + LUNCH_CHECK)
        before = stored(tmp_path)
        with pytest.raises(LedgerError, match="balance_check_taken"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "177.60", journal.source
            )
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_check_changes_its_day_and_keeps_its_notes_and_tolerance(tmp_path: Path) -> None:
    async def scenario() -> None:
        extra = '\n2026-02-01 balance Assets:Cash 177.60 ~ 0.05 EUR ; kept\n  note: "kept"\n'
        journal = await with_checks(tmp_path, extra)
        (check,) = journal.ledger.balance_checks

        await journal.save_balance_check(
            "Assets:Cash", date(2026, 1, 10), "177.60", journal.source, identifier=check.id
        )

        assert stored(tmp_path) == CHECKS_JOURNAL + (
            '\n2026-01-11 balance Assets:Cash 177.60 ~ 0.05 EUR ; kept\n  note: "kept"\n'
        )
        valid(stored(tmp_path))

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_check_cannot_change_onto_a_day_another_check_holds(tmp_path: Path) -> None:
    async def scenario() -> None:
        extra = "\n" + LUNCH_CHECK + "2026-02-01 balance Assets:Cash 177.60 EUR\n"
        journal = await with_checks(tmp_path, extra)
        later = next(c for c in journal.ledger.balance_checks if c.date == date(2026, 2, 1))
        before = stored(tmp_path)

        with pytest.raises(LedgerError, match="balance_check_taken"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "177.60", journal.source, identifier=later.id
            )
        with pytest.raises(LedgerError, match="crud_missing"):
            await journal.save_balance_check(
                "Assets:Spare", date(2026, 1, 10), "0", journal.source, identifier=later.id
            )
        with pytest.raises(LedgerError, match="crud_missing"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "177.60", journal.source, identifier="nothing"
            )
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_deleting_a_check_removes_only_its_lines(tmp_path: Path) -> None:
    async def scenario() -> None:
        extra = (
            "\n2026-01-11 balance Assets:Cash 177.60 EUR\n  note: 1\n"
            "; between\n"
            "2026-02-01 balance Assets:Cash 177.60 EUR\n"
        )
        journal = await with_checks(tmp_path, extra)
        first = next(c for c in journal.ledger.balance_checks if c.date == date(2026, 1, 11))

        await journal.delete_balance_check(first.id, journal.source)

        # Blank lines around a removed entry are as for any other directive.
        removed = {"2026-01-11 balance Assets:Cash 177.60 EUR", "  note: 1"}
        assert [line for line in stored(tmp_path).splitlines() if line.strip()] == [
            line
            for line in (CHECKS_JOURNAL + extra).splitlines()
            if line.strip() and line not in removed
        ]
        valid(stored(tmp_path))
        with pytest.raises(LedgerError, match="crud_missing"):
            await journal.delete_balance_check(first.id, journal.source)
        with pytest.raises(LedgerError, match="crud_missing"):
            await journal.delete_balance_check("balance-line-1", journal.source)

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_journal_changed_since_the_dialog_opened_is_a_conflict(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n" + LUNCH_CHECK)
        before = stored(tmp_path)
        check = journal.ledger.balance_checks[0]
        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "177.60", before + "\n; moved\n"
            )
        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.delete_balance_check(check.id, before + "\n; moved\n")
        assert stored(tmp_path) == before

    asyncio.run(scenario())


def test_the_established_reader_cannot_save_a_check(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, engine=False)
        before = stored(tmp_path)
        with pytest.raises(LedgerError, match="balance_check_engine"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "177.60", journal.source
            )
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_the_engine_has_the_last_word_on_a_new_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Agreeing:
        """A balance that always agrees with what was typed, as a divergent calculation would."""

        def __init__(self, *_: object) -> None:
            pass

        def before(self, _day: date) -> Decimal:
            return Decimal("100.00")

    async def scenario() -> None:
        journal = await with_checks(tmp_path)
        before, saved = stored(tmp_path), backups(tmp_path)
        monkeypatch.setattr("app.journal.RunningBalance", Agreeing)

        with pytest.raises(LedgerError, match="balance_check_mismatch"):
            await journal.save_balance_check(
                "Assets:Cash", date(2026, 1, 10), "100", journal.source
            )

        assert stored(tmp_path) == before
        assert backups(tmp_path) == saved
        assert journal.ledger.balance_checks == ()
        assert "100" not in caplog.text

    asyncio.run(scenario())


CHECK_ENTRIES: list[tuple[str, Step]] = [
    ("add expense", lambda j: j.add_expense("Assets:Cash", "Expenses:Home", "3", "", "2026-01-20")),
    ("edit a transaction", edit("Lunch", "Assets:Cash", "Expenses:Home", "10")),
    (
        "delete a transaction",
        lambda j: j.delete_transaction(named(j, "Card spend"), j.source),
    ),
    (
        "create an account",
        lambda j: j.create_account("Bank", "Bank", "EUR", "5"),
    ),
]


@NEW_ENGINE
@pytest.mark.parametrize(
    ("label", "step"), CHECK_ENTRIES, ids=[label for label, _ in CHECK_ENTRIES]
)
def test_other_saves_leave_the_balance_lines_as_written(
    tmp_path: Path, label: str, step: Step
) -> None:
    async def scenario() -> None:
        extra = (
            "\n2026-01-11 balance Assets:Cash 177.61 ~ 0.05 EUR ; kept\n"
            "2026-01-11   balance   Expenses:Food   10   EUR\n"
            '2026-03-01 balance Assets:Spare 0 EUR\n  note: "kept"\n'
        )
        journal = await with_checks(tmp_path, extra)
        lines = balance_lines(stored(tmp_path))
        assert len(lines) == 3

        await step(journal)

        assert balance_lines(stored(tmp_path)) == lines, label
        assert len(journal.ledger.balance_checks) == 3

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_a_category_renames_the_account_of_its_checks(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n2026-03-01 balance Expenses:Home 0 EUR\n")
        plan = await journal.plan_category_migration(
            "Expenses:Home", "Expenses:House", journal.source
        )

        await journal.migrate_category(plan)

        assert balance_lines(stored(tmp_path)) == ["2026-03-01 balance Expenses:House 0 EUR\n"]
        valid(stored(tmp_path))

    asyncio.run(scenario())


@NEW_ENGINE
def test_an_account_only_a_check_names_cannot_be_deleted(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n2026-03-01 balance Assets:Spare 0 EUR\n")
        before = stored(tmp_path)
        with pytest.raises(LedgerError, match="crud_referenced"):
            await journal.delete_account("Assets:Spare", journal.source)
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_changing_an_older_entry_saves_and_names_the_checks_it_breaks(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await with_checks(tmp_path, "\n" + LUNCH_CHECK)
        assert journal.new_check_failures == ()

        await edit("Lunch", "Assets:Cash", "Expenses:Food", "12")(journal)

        (failure,) = journal.new_check_failures
        assert (failure.account, failure.end_of, failure.shown_difference) == (
            "Assets:Cash",
            date(2026, 1, 10),
            Decimal("2.00"),
        )
        assert [c.failed for c in journal.ledger.balance_checks] == [True]
        valid_text = stored(tmp_path)
        assert LUNCH_CHECK in valid_text

        # Another save that leaves it failing does not report it as new.
        await journal.add_expense("Assets:Spare", "Expenses:Home", "1", "", "2026-01-20")
        assert journal.new_check_failures == ()

        await edit("Lunch", "Assets:Cash", "Expenses:Food", "10")(journal)
        assert journal.new_check_failures == ()
        assert [c.failed for c in journal.ledger.balance_checks] == [False]

        await edit("Lunch", "Assets:Cash", "Expenses:Food", "12")(journal)
        assert journal.new_check_failures
        await journal.load()
        assert journal.new_check_failures == ()
        assert journal.ledger.balance_checks[0].failed

    asyncio.run(scenario())


# --- Pad --------------------------------------------------------------------------------------

PAD_JOURNAL = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Misc
2026-01-01 open Income:Pay

2026-01-01 pad Assets:Cash Equity:Opening-Balances

2026-01-05 * "Lunch"
  Expenses:Food  10.00 EUR
  Assets:Cash  -10.00 EUR

2026-01-06 * "Salary"
  Assets:Cash  30.00 EUR
  Income:Pay  -30.00 EUR

2026-01-10 balance Assets:Cash 100.00 EUR

2026-02-01 * "Later"
  Expenses:Misc  2.00 EUR
  Assets:Cash  -2.00 EUR
"""
PAD_LINES = [
    "2026-01-01 pad Assets:Cash Equity:Opening-Balances",
    "2026-01-10 balance Assets:Cash 100.00 EUR",
]


def padding_of(journal: Journal) -> Any:
    (padding,) = [t for t in journal.ledger.transactions if t.kind == "padding"]
    return padding


@NEW_ENGINE
def test_saving_another_entry_before_the_check_recalculates_the_padding_and_writes_none(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, PAD_JOURNAL, True)
        assert padding_of(journal).postings[0].amount == Decimal("80.00")

        await edit("Lunch", "Assets:Cash", "Expenses:Food", "15.00")(journal)

        after = stored(tmp_path)
        valid(after)
        assert after == journal.source
        assert all(line in after.splitlines() for line in PAD_LINES)
        assert padding_of(journal).postings[0].amount == Decimal("85.00")
        assert flat_balances(journal.ledger.balances(today=TODAY))["Assets:Cash"] == Decimal(
            "98.00"
        )

        await journal.delete_transaction(named(journal, "Salary"), journal.source)

        valid(stored(tmp_path))
        assert all(line in stored(tmp_path).splitlines() for line in PAD_LINES)
        assert padding_of(journal).postings[0].amount == Decimal("115.00")
        assert "115" not in stored(tmp_path)

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_padding_cannot_be_edited_or_deleted(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, PAD_JOURNAL, True)
        before, saved = stored(tmp_path), backups(tmp_path)
        identifier = padding_of(journal).id

        for step in (
            lambda: journal.delete_transaction(identifier, journal.source),
            lambda: journal.edit_transaction(
                identifier,
                "Assets:Cash",
                "Expenses:Food",
                "5",
                "",
                "2026-01-01",
                "2026-01-01T00:00:00",
                "",
                journal.source,
            ),
        ):
            with pytest.raises(LedgerError) as raised:
                await step()
            assert str(raised.value) == "crud_transaction_readonly"
        with pytest.raises(LedgerError, match="crud_transaction_readonly"):
            journal.transaction_for_edit(identifier)

        assert stored(tmp_path) == before
        assert backups(tmp_path) == saved

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_change_that_leaves_a_pad_with_nothing_to_fill_is_refused_and_writes_nothing(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, PAD_JOURNAL, True)
        before, saved = stored(tmp_path), backups(tmp_path)
        pad_line = before.splitlines().index(PAD_LINES[0]) + 1

        # Cash held 100 on the 10th with the padding of 80; an opening balance of 80 does the same.
        with pytest.raises(JournalRefused) as raised:
            await journal.edit_account(
                "Assets:Cash", "Cash", "80", True, journal.source, opening_date=date(2026, 1, 1)
            )

        assert raised.value.line == pad_line
        assert "Pad directive" in str(raised.value)
        assert stored(tmp_path) == before
        assert backups(tmp_path) == saved
        assert journal.ready

    asyncio.run(scenario())


@NEW_ENGINE
def test_an_opening_balance_that_still_leaves_something_to_fill_shrinks_the_padding(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, PAD_JOURNAL, True)
        assert journal.opening_balance("Assets:Cash") == Decimal("0")

        await journal.edit_account(
            "Assets:Cash", "Cash", "30", True, journal.source, opening_date=date(2026, 1, 1)
        )

        valid(stored(tmp_path))
        assert padding_of(journal).postings[0].amount == Decimal("50.00")
        assert journal.opening_balance("Assets:Cash") == Decimal("30.00")

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_a_category_a_pad_names_renames_the_pad_line(tmp_path: Path) -> None:
    async def scenario() -> None:
        text = PAD_JOURNAL.replace(
            "2026-01-01 pad Assets:Cash Equity:Opening-Balances",
            "2026-01-01 pad Assets:Cash Expenses:Misc",
        )
        journal = await opened(tmp_path, text, True)
        before = stored(tmp_path)
        plan = await journal.plan_category_migration("Expenses:Misc", "Expenses:Other", before)

        await journal.migrate_category(plan)

        after = stored(tmp_path)
        valid(after)
        assert "2026-01-01 pad Assets:Cash Expenses:Other" in after.splitlines()
        assert after == before.replace("Expenses:Misc", "Expenses:Other")
        assert padding_of(journal).postings[1].account == "Expenses:Other"

    asyncio.run(scenario())


@NEW_ENGINE
def test_an_account_a_pad_names_cannot_be_deleted(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, PAD_JOURNAL, True)
        before = stored(tmp_path)

        with pytest.raises(LedgerError, match="crud_has_history"):
            await journal.delete_account("Assets:Cash", journal.source)

        assert stored(tmp_path) == before

    asyncio.run(scenario())


@NEW_ENGINE
def test_a_journal_with_a_pad_is_refused_by_the_established_engine(tmp_path: Path) -> None:
    async def scenario() -> None:
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / FILENAME).write_bytes(PAD_JOURNAL.encode())
        journal = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: TODAY,
            reader=reader_factory(False),
        )

        with pytest.raises(JournalRefused):
            await journal.load()

    asyncio.run(scenario())
