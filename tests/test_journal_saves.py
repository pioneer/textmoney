"""Saving through the entries' own text, with either engine. Synthetic journals only."""

import asyncio
import itertools
from collections.abc import Awaitable, Callable
from datetime import date, datetime, tzinfo
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from autobean_refactor import models
from beancount import loader
from journal_fixtures import source_transaction

from app.domain.ledger import ADJUSTMENTS, BANK_FEES, JournalRefused, LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.beancount_journal import (
    JournalCodec,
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

        async def counted(**options: bool) -> str | None:
            nonlocal writes
            writes += 1
            return await write(**options)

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
