"""Leftover comments: an indented comment with no entry above it (#131). Synthetic journals only."""

import itertools
import time

import pytest
from beancount import loader

from app.domain.ledger import JournalRefused
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.engines import new_engine_status
from app.infrastructure.leftover_comments import comment_repair, leftover_lines, repaired

HEAD = "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"
TRANSACTION = '2026-01-02 * "Shop" "Lunch"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n'
needs_engine = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)


def official_errors(source: str) -> list[object]:
    return list(loader.load_string(source)[1])


def engine_refusal_line(source: str) -> int | None:
    """The line the new engine refuses at, or `None` when it opens the journal."""
    from app.infrastructure.ledgermill_journal import LedgermillReader

    try:
        LedgermillReader().parse(source)
    except JournalRefused as exc:
        return exc.line
    return None


def without_indent(source: str, lines: tuple[int, ...]) -> str:
    parts = source.split("\n")
    for number in lines:
        parts[number - 1] = parts[number - 1].lstrip(" \t")
    return "\n".join(parts)


# (text, leftover lines, the line the new engine refuses at; `None` when it opens the journal)
SHAPES = {
    "blank line, end of file": (HEAD + "\n  ; note\n", (4,), 4),
    "blank line, then a transaction": (HEAD + "\n  ; note\n" + TRANSACTION, (4,), 4),
    "first line": ("  ; note\n" + HEAD, (1,), 1),
    "option": (HEAD + 'option "operating_currency" "EUR"\n  ; note\n', (4,), 4),
    "heading": (HEAD + "* Heading\n  ; note\n", (4,), 4),
    "column-0 comment": (HEAD + "; plain\n  ; note\n", (4,), 4),
    "pushtag": (HEAD + "pushtag #trip\n  ; note\n", (4,), 3),
    "two comments": (HEAD + "\n  ; one\n  ; two\n", (4, 5), 4),
    "tab": (HEAD + "\n\t; note\n", (4,), 4),
    "whitespace-only line above": (HEAD + " \t\n  ; note\n", (4,), 4),
    "crlf": ((HEAD + "\n  ; note\n").replace("\n", "\r\n"), (4,), 4),
    "no final newline": (HEAD + "\n  ; note", (4,), 4),
    "under a transaction": (HEAD + TRANSACTION + "  ; note\n", (), None),
    "under an open": (HEAD + "  ; note\n", (), None),
    "under a budget": (
        HEAD + '2026-01-02 custom "budget" Expenses:Food "monthly" 100.00 EUR\n  ; note\n',
        (),
        None,
    ),
    "between postings": (
        HEAD + '2026-01-02 * "Shop" "Lunch"\n  ; note\n  Expenses:Food  2 EUR\n  ; again\n'
        "  Assets:Cash  -2 EUR\n",
        (),
        None,
    ),
    "heading words": (HEAD + "Heading words\n  ; note\n", (4,), 3),
    "comment cuts a transaction": (
        HEAD
        + '2026-01-02 * "Shop" "Lunch"\n  Expenses:Food  2 EUR\n\n  ; x\n  Assets:Cash  -2 EUR\n',
        (6,),
        6,
    ),
    "column-0 comment inside a transaction": (
        HEAD + '2026-01-02 * "Shop" "Lunch"\n; c\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n',
        (),
        5,
    ),
    "multi-line description": (
        HEAD + '2026-01-02 * "Shop" "Lunch\n\n  ; not a comment\nend"\n'
        "  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n",
        (),
        None,
    ),
}


@pytest.mark.parametrize("name", list(SHAPES))
def test_leftover_lines_of_each_shape(name: str) -> None:
    text, expected, _ = SHAPES[name]
    assert leftover_lines(text) == expected


@pytest.mark.parametrize("name", list(SHAPES))
def test_the_repair_is_offered_only_when_the_refused_line_is_a_leftover(name: str) -> None:
    text, expected, line = SHAPES[name]
    if line is None:
        return
    repair = comment_repair(text, line)
    if line not in expected:
        assert repair is None
        return
    assert repair is not None
    assert tuple(number for number, _ in repair.changes) == expected
    assert repair.text == without_indent(text, expected)


@needs_engine
@pytest.mark.parametrize("name", list(SHAPES))
def test_the_new_engine_refuses_each_shape_where_the_table_says(name: str) -> None:
    text, _, line = SHAPES[name]
    assert engine_refusal_line(text) == line


def test_no_line_means_no_repair() -> None:
    text = HEAD + "\n  ; note\n"
    assert comment_repair(text, None) is None
    assert comment_repair(text, 0) is None
    assert comment_repair(text, 99) is None
    # A leftover exists, but the refused line is not one.
    assert comment_repair(text, 1) is None


def test_the_changes_show_each_line_as_it_is_without_its_line_ending() -> None:
    text = (HEAD + '\n  ; note "quoted"\n\t;; second\n').replace("\n", "\r\n")
    repair = comment_repair(text, 4)
    assert repair is not None
    assert repair.changes == ((4, '  ; note "quoted"'), (5, "\t;; second"))
    assert repair.text == (HEAD + '\n; note "quoted"\n;; second\n').replace("\n", "\r\n")


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("final_newline", [True, False], ids=["final", "no-final"])
def test_repair_changes_only_the_indentation_of_the_listed_lines(
    newline: str, final_newline: bool
) -> None:
    text = (
        HEAD
        + '\n  ; one "with a quote\n\t ; two\n   ;; three ; ;\n'
        + TRANSACTION
        + "  ; stays\n"
        + "\n \t;  last  "
    )
    if final_newline:
        text += "\n"
    text = text.replace("\n", newline)
    lines = leftover_lines(text)
    assert len(lines) == 4
    result = repaired(text, lines)
    assert result == without_indent(text, lines)
    assert result.count("\n") == text.count("\n")
    assert repaired(text, ()) is text


def test_a_quote_in_a_comment_or_heading_opens_no_string() -> None:
    text = (
        HEAD
        + '; a "quote in a comment\n'
        + '* A "heading\n'
        + "\n  ; one\n"
        + '2026-01-02 * "Shop" "Lunch" ; note "\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n'
        + "\n  ; two\n"
    )
    assert leftover_lines(text) == (6, 11)


def test_an_escaped_quote_does_not_close_a_string() -> None:
    text = HEAD + '2026-01-02 * "Shop" "a \\" quote\n\n  ; inside\nend"\n  Expenses:Food  2 EUR\n'
    assert leftover_lines(text) == ()


def test_comments_under_an_indented_line_without_an_entry_are_not_touched() -> None:
    # The indented posting is a fault of its own; the user may still join it to an entry.
    text = HEAD + "\n  Assets:Cash  -2 EUR\n  ; note\n"
    assert leftover_lines(text) == ()


def test_a_bom_or_form_feed_is_not_indentation() -> None:
    assert leftover_lines(HEAD + "\n\f; note\n") == ()
    assert leftover_lines("﻿" + HEAD + "\n; note\n") == ()


FRAGMENTS = [
    "transaction",
    "open",
    "blank",
    "option",
    "heading",
    "comment",
    "leftover",
    "leftover-tab",
]


def build(sequence: tuple[str, ...]) -> str:
    parts = [HEAD]
    for index, kind in enumerate(sequence, 3):
        parts.append(
            {
                "transaction": TRANSACTION,
                "open": f"2026-01-{index:02d} open Expenses:Extra{index}\n",
                "blank": "\n",
                "option": f'option "operating_currency" "{chr(64 + index) * 3}"\n',
                "heading": "* Heading\n",
                "comment": "; plain comment\n",
                "leftover": "  ; left behind\n",
                "leftover-tab": "\t; left behind\n",
            }[kind]
        )
    return "".join(parts)


SEQUENCES = [
    sequence for size in (1, 2, 3) for sequence in itertools.product(FRAGMENTS, repeat=size)
]


def test_the_scanner_agrees_with_beancount_on_every_short_journal() -> None:
    codec = JournalCodec()  # one reader: making it is the slow part
    for sequence in SEQUENCES:
        text = build(sequence)
        lines = leftover_lines(text)
        assert bool(lines) == bool(official_errors(text)), sequence
        assert official_errors(repaired(text, lines)) == [], sequence
        assert codec.parse(repaired(text, lines)) is not None


@needs_engine
def test_the_engine_refuses_at_the_first_leftover_and_opens_the_repair() -> None:
    from app.infrastructure.ledgermill_journal import LedgermillReader

    for sequence in SEQUENCES:
        text = build(sequence)
        lines = leftover_lines(text)
        if lines:
            assert engine_refusal_line(text) == lines[0], sequence
            repair = comment_repair(text, lines[0])
            assert repair is not None, sequence
            assert LedgermillReader().parse(repair.text) is not None, sequence
        else:
            assert engine_refusal_line(text) is None, sequence


def test_a_large_journal_is_scanned_quickly() -> None:
    entry = '2026-02-01 * "Shop" "Lunch" ; note\n  ; first\n  Expenses:Food  2 EUR\n'
    entry += "  Assets:Cash  -2 EUR\n\n"
    text = HEAD + entry * 20_000 + "\n  ; one\n" + entry * 2_000 + "\n  ; two\n"
    started = time.perf_counter()
    lines = leftover_lines(text)
    elapsed = time.perf_counter() - started
    assert len(lines) == 2
    assert text.count("\n") > 100_000
    assert elapsed < 5, f"scanned in {elapsed:.2f} s"
