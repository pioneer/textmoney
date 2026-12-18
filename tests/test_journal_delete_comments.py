"""Deleting an entry keeps its comments, and the journal stays valid Beancount.

Regression for a delete that kept each comment's raw text, indentation included: an
indented line with nothing above it is a syntax error once a blank line precedes it.
"""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from beancount import loader

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

HEADER = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Expenses:Food\n"
)
# What follows the deleted entry; the blank line keeps it a separate directive.
AFTER = "\n2026-01-09 open Expenses:Later\n; column-0 comment after\n"

Delete = Callable[[Journal], Awaitable[object]]


async def delete_transaction(journal: Journal) -> object:
    return await journal.delete_transaction(journal.ledger.transactions[0].id, journal.source)


async def delete_account(journal: Journal) -> object:
    return await journal.delete_account("Assets:Spare", journal.source)


async def delete_category(journal: Journal) -> object:
    return await journal.delete_category("Expenses:Spare", journal.source)


async def delete_budget(journal: Journal) -> object:
    return await journal.delete_budget(journal.ledger.budgets[0].id, journal.source)


# Entry text with its comments, the comments as they must remain, and the deletion.
ENTRIES: dict[str, tuple[str, list[str], Delete]] = {
    "transaction": (
        '2026-01-02 * "Shop" "Lunch" ; header note\n'
        "  ; first note\n"
        '  time: "12:00"\n'
        "    ; deeper second note\n"
        "  Expenses:Food  2 EUR ; posting note\n"
        "\t; tab-indented third note\n"
        "  Assets:Cash  -2 EUR\n",
        [
            "; header note",
            "; first note",
            "; deeper second note",
            "; posting note",
            "; tab-indented third note",
        ],
        delete_transaction,
    ),
    "account": (
        '2026-01-02 open Assets:Spare EUR\n  ; account note\n  name: "Spare"\n  ; second note\n',
        ["; account note", "; second note"],
        delete_account,
    ),
    "category": (
        '2026-01-02 open Expenses:Spare\n  ; category note\n  name: "Spare"\n    ; second note\n',
        ["; category note", "; second note"],
        delete_category,
    ),
    "budget": (
        '2026-01-02 custom "budget" Expenses:Food "monthly" 100.00 EUR\n'
        "  ; budget note\n"
        '  description: "Plan"\n'
        "  ; second note\n",
        ["; budget note", "; second note"],
        delete_budget,
    ),
}


def official_errors(source: str) -> list[object]:
    return list(loader.load_string(source)[1])


@pytest.mark.parametrize(
    "engine",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                new_engine_status() != "available", reason="needs the new accounting engine"
            ),
        ),
    ],
    ids=["codec", "ledgermill"],
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("blank_before", [True, False], ids=["blank-before", "no-blank-before"])
@pytest.mark.parametrize("kind", list(ENTRIES))
def test_deleting_an_entry_keeps_its_comments_and_a_valid_journal(
    tmp_path: Path, kind: str, blank_before: bool, newline: str, engine: bool
) -> None:
    entry, comments, delete = ENTRIES[kind]
    before = HEADER + ("\n" if blank_before else "")
    text = before + entry + AFTER
    assert official_errors(text) == [], "the starting journal must be valid"
    path = tmp_path / FILENAME
    path.write_bytes(text.replace("\n", newline).encode())

    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(engine))
        await journal.load()
        await delete(journal)

    asyncio.run(scenario())

    result = path.read_bytes().decode()
    assert official_errors(result) == []
    # Only the entry changed: the comments are the entry's remaining text, at column 0.
    # Everything before and after it is byte for byte what it was.
    expected = before + "\n".join(comments) + "\n" + AFTER
    assert result == expected.replace("\n", newline)
