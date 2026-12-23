"""The reader on the new engine against `JournalCodec`. Synthetic journals only."""

import logging
import subprocess
import sys
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import textmoney_engine
from beancount import loader
from beancount.core import data
from journal_fixtures import flat_balances

from app.domain.balance_checks import balance_before, passes
from app.domain.ledger import (
    AMOUNT_DIGITS_REASON,
    CURRENCY_NOT_ALLOWED,
    UNUSED_PAD_REASON,
    JournalRefused,
    Ledger,
    Padding,
)
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.engine_text import engine_text
from app.infrastructure.ledgermill_journal import LedgermillReader, _original_column
from tools import perf_journal

TODAY = date(2026, 12, 15)
KEPT = "Original bytes preserved; saving blocked."
FIXTURE = Path(__file__).parent / "fixtures" / "compatibility.beancount"
HEAD = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Гаманець"
2026-01-01 open Assets:Usd USD
2026-01-01 open Expenses:Food
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
"""
ENTRY = """2026-01-02 * "Café" "Croissant ☕" #trip ^receipt
  time: "09:30"
  Expenses:Food  2.50 EUR ; comment
  Assets:Cash  -2.50 EUR
"""


def today() -> date:
    return TODAY


def transaction(*lines: str, head: str = '2026-01-03 * "Shop"') -> str:
    return head + "\n" + "".join(f"  {line}\n" for line in lines)


GOOD = ("Expenses:Food 1 EUR", "Assets:Cash -1 EUR")
COST = ("Expenses:Food 1 EUR {2 USD}", "Assets:Cash -1 EUR")


def current(text: str) -> Ledger:
    return JournalCodec(today=today).parse(text)


def candidate(text: str) -> Ledger:
    return LedgermillReader(today=today).parse(text)


def refusal(reader: Any, text: str) -> JournalRefused:
    with pytest.raises(JournalRefused) as raised:
        reader(text)
    return raised.value


def assert_same_ledger(text: str) -> Ledger:
    expected, actual = current(text), candidate(text)
    assert actual == expected
    assert repr(actual) == repr(expected)
    return actual


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("source", ["compatibility", "tiny", "realistic", "written"])
def test_bundled_and_generated_journals_read_the_same(source: str, newline: str) -> None:
    text = {
        "compatibility": lambda: FIXTURE.read_text(encoding="utf-8"),
        "tiny": lambda: perf_journal.build("tiny", date(2026, 12, 1))[0],
        "realistic": lambda: perf_journal.build("realistic", date(2026, 12, 1))[0],
        "written": lambda: HEAD + "\n; a comment block\n" + ENTRY,
    }[source]()

    assert assert_same_ledger(text.replace("\n", newline)).accounts


@pytest.mark.parametrize(
    "addition",
    [
        transaction("Expenses:Food (10/4) EUR", "Assets:Cash -(10/4) EUR"),
        transaction("Expenses:Food (1/4)*4 EUR", "Assets:Cash -((1/4)*4) EUR"),
        transaction("Expenses:Food 2 - 2 EUR", "Assets:Cash -0.00 EUR"),
        transaction("Expenses:Food -0.00 EUR", "Assets:Cash -(0.00) EUR"),
        transaction("Expenses:Food 1,000.50 + 007 EUR", "Assets:Cash -1007.50 EUR"),
        transaction("Assets:Usd 2 USD @ (1/4) EUR", "Assets:Cash -(2 * (1/4)) EUR"),
        "2026-01-03 price USD (10/3) EUR\n",
        "2026-01-03 price USD -(1/8) EUR\n",
        '2026-01-03 note Assets:Cash "n"\n  worth: (10/8) CHF\n',
        '2026-01-03 custom "x" (1/4) GBP 2 + 2\n',
        '2026-01-03 custom "budget" Expenses:Food "monthly" (100/3) EUR\n',
        # Calculations in metadata, and a currency first seen in one of them.
        transaction("aa: (1/3) CHF", *GOOD, "  bb: (2/3) GBP") + "2026-01-04 price GBP 1.25 CHF\n",
        # The first sight of a currency decides the order of the decimal places.
        "2026-01-03 price GBP 1.2 SEK\n"
        + transaction("aa: (1/3) NOK", "Expenses:Food 1 EUR", "Assets:Cash -1 EUR")
        + "2026-01-04 price GBP 1.20 NOK\n",
        "2026-01-03 commodity EUR\n  precision: 4\n",
        '2026-01-03 commodity CHF\n  precision: "3"\n',
        '2026-01-03 custom "fava-option" "locale" "de_DE"\n'
        '2026-01-03 custom "fava-option" "fiscal-year-end" "03-31"\n'
        '2026-01-03 custom "fava-option" "invert-income-liabilities-equity" "true"\n',
        'option "title" "a \\"quoted\\" \\\\ title"\noption "operating_currency""USD"\n',
        transaction(*GOOD, head='2026-01-03 * "line one\ninclude \\"x\\"\npushtag #a\n  : b"'),
        '; option "booking_method" "FIFO"\n* include "heading"\n',
        "** Sub\n# heading\n\n* January\n",
        transaction('time: "23:59:59"', *GOOD),
        transaction(
            "Assets:Cash 1 EUR", "Expenses:Food -1 EUR", head='2026-01-03 * "Back" ^receipt'
        ),
        # Written by hand: short dates, backslash codes the established reader reads as the
        # character itself, and a lowercase operating currency.
        transaction(*GOOD, head='2026-1-3 * "Short date"'),
        transaction(*GOOD, head='2026/1/3 * "Short date"'),
        transaction(*GOOD, head='2026-01/3 * "Short date"'),
        transaction(*GOOD, head='2026-01-3 * "Short date"'),
        "2026-1-4 price USD 1.10 EUR\n",
        "2026/01/04 price USD 1.10 EUR\n",
        '2026-01/04 custom "budget" Expenses:Food "monthly" 10.00 EUR\n',
        '2026/1/4 custom "budget" Expenses:Food "monthly" 10.00 EUR\n',
        "2026-1-3 open Assets:B EUR\n  dd: 2026-1-2\n",
        transaction(*GOOD, head='2026-01-03 * "a\\qb"'),
        transaction(*GOOD, head='2026-01-03 * "a\\éb" "\\ c"'),
        transaction(*GOOD, head='2026-1-3 * "a\\qb" "c\\\\qd"'),
        '2026-1-3 open Assets:B EUR\n  name: "F\\qood"\n',
        'option "title" "My \\q book"\n',
        'option "operating_currency" "usd"\n',
        # An option written again as it was; HEAD already has the first currency line.
        'option "operating_currency" "EUR"\n',
        'option "operating_currency" "eur"  ; again\n',
        'option "title" "Book"\noption "title" "Book"\n',
        # A needless backslash in a lowercase currency, or in the option's name.
        'option "operating_currency" "u\\sd"\n',
        'option "op\\erating_currency" "usd"\n',
        'option "operating_currency" " Usd "\n2026-1-3 open Assets:B EUR\n',
        # A line that starts like a heading or a directive inside a description is text.
        transaction(*GOOD, head='2026-01-03 * "a\n* b\n2026-1-4 open Z\n\\q"'),
    ],
)
def test_constructs_read_the_same(addition: str) -> None:
    assert_same_ledger(HEAD + ENTRY + addition)


# Every journal here is refused by both readers, with the same message.
REFUSED = [
    transaction("Expenses:Food 1 EUR {2 USD}", "Assets:Cash -1 EUR"),
    transaction(*GOOD, head='0000-01-01 * "Year zero"'),
    "0000-01-01 open Assets:B EUR\n",
    transaction("dd: 0000-01-01", *GOOD),
    transaction("aa: ^link", *GOOD),
    transaction("Expenses:Food 1 EUR", "  aa: ^link", "Assets:Cash -1 EUR"),
    "2026-01-03 open Assets:B EUR\n  aa: ^link\n",
    '2026-01-03 custom "x" ^link\n',
    '2026-01-03 custom "x" EUR\n',
    '2026-01-03 custom "x" NULL\n',
    "2026-01-03 open Assets:B EUR #tag\n",
    "2026-01-03 commodity EUR ^link\n",
    transaction("Expenses:Food (1/0) EUR", "Assets:Cash -1 EUR"),
    transaction("; c", "Expenses:Food 1 EUR", "Assets:Cash (1/0) EUR"),
    'include "other.beancount"\n',
    'plugin "beancount.plugins.auto_accounts"\n',
    "pushtag #a\npoptag #a\n",
    "pushtag #a\n" + transaction(*GOOD) + "poptag #a\n",
    "poptag #a\n",
    "pushtag #a\n",
    'pushmeta aa: "b"\npopmeta aa:\n',
    '2026-01-02 nonsense\ninclude "x"\n',
    'include "x"\n2026-01-02 nonsense\n',
    transaction(*GOOD, head='2026-13-45 * "No such day"'),
    "2026-02-30 open Assets:B EUR\n",
    '2026-01-03 * "cut off',
    "2026-01-03 open",
    "2026-01-03 open Assets:Cash EUR\n",
    '2026-01-03 open Assets:B EUR "STRICT"\n',
    "2026-01-03 open Assets:B EUR\n  name: 12\n",
    '2026-01-03 open Assets:B EUR\n  name: " "\n',
    '2026-01-03 open Assets:B EUR\n  textmoney-active: "no"\n',
    "2026-01-03 commodity EUR\n  precision: 2.5\n",
    '2026-01-03 custom "budget" Expenses:Food "hourly" 1 EUR\n',
    '2026-01-03 custom "budget" Expenses:Food "monthly"\n',
    '2026-01-03 custom "fava-option" "fiscal-year-end" "13-45"\n',
    transaction("time: 12", *GOOD),
    transaction("time: TRUE", *GOOD),
    transaction("time:", *GOOD),
    transaction('time: "9:00"', *GOOD),
    transaction('time: "25:00"', *GOOD),
    transaction('time: "10:00+01"', *GOOD),
    transaction("Expenses:Food 2 EUR", "Assets:Cash -1 EUR"),
    transaction("Expenses:Other 1 EUR", "Assets:Cash -1 EUR"),
    transaction(*GOOD, head='2025-12-31 * "Too early"'),
    transaction("Expenses:Food 1 USD", "Assets:Cash -1 USD"),
    transaction("Expenses:Food 1 EUR"),
    transaction("Assets:Usd 2 USD @@ (1.5 * 2) EUR", "Assets:Cash -3 EUR"),
    transaction("; c", "Expenses:Food 1 EUR") + "* heading\n" + "  ; c\nAssets:Cash\n",
    # Lines the engine would skip or join to another entry.
    "  : stray\n",
    "  ^link\n",
    transaction(*GOOD) + "  #tag\n",
    transaction("aa : 1", *GOOD),
    "& ignored\n  aa: 1\n",
    transaction("Expenses:Food 1 EUR") + "* heading\n  Assets:Cash -1 EUR\n",
    '\n  id: "orphan"\n',
    # Characters today's reader takes as line breaks inside a comment.
    *(f"; a {character} b\n" for character in "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"),
]


@pytest.mark.parametrize("before", ["", "; note\n", "; note\n\n", ENTRY], ids=repr)
@pytest.mark.parametrize("fault", REFUSED)
def test_both_readers_refuse_with_the_same_message(fault: str, before: str) -> None:
    text = HEAD + before + fault

    expected, actual = refusal(current, text), refusal(candidate, text)

    assert actual.line == expected.line
    assert actual.reason == expected.reason
    # The two parsers may point at different columns of a line they cannot read.
    if expected.column is None:
        assert str(actual) == str(expected)


@pytest.mark.parametrize("fault", REFUSED)
def test_faults_after_a_first_line_heading_name_the_same_line(fault: str) -> None:
    text = "* Book\n" + HEAD + fault

    expected, actual = refusal(current, text), refusal(candidate, text)

    assert actual.line == expected.line
    assert actual.reason == expected.reason
    if expected.column is None:
        assert str(actual) == str(expected)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("tail", ["  ", "\t", " \t ", "\n  ", "* H\n  "])
def test_a_last_line_of_spaces_with_no_line_break_is_read_as_without_it(
    tail: str, newline: str
) -> None:
    text = (HEAD + ENTRY + tail).replace("\n", newline)

    ledger = assert_same_ledger(text)

    assert ledger == candidate((HEAD + ENTRY).replace("\n", newline))


def test_a_last_line_of_spaces_after_a_left_out_amount_is_read_as_without_it() -> None:
    entry = transaction("Expenses:Food 5 EUR", "Assets:Cash")

    assert candidate(HEAD + entry + "  ") == candidate(HEAD + entry)


@pytest.mark.parametrize(
    "text",
    [
        "﻿" + HEAD,
        HEAD + "2026-02-01 open\n  ",
        HEAD + 'option "title"\n  ',
        HEAD + '2026-01-03 * "cut off\n  ',
        HEAD + '2026-01-03 * "cut off',
        HEAD + "2026-13-45 open Assets:B EUR\n",
        HEAD + 'include "x"\n',
        HEAD + transaction(*GOOD, head='0000-01-01 * "Year zero"'),
    ],
)
def test_positions_are_the_same_down_to_the_column(text: str) -> None:
    assert str(refusal(candidate, text)) == str(refusal(current, text))


@pytest.mark.parametrize(
    "faults",
    [
        (transaction('time: "25:00"', *GOOD), "2026-01-03 open Assets:Cash EUR\n"),
        (transaction('time: "25:00"', *GOOD), transaction(*COST)),
        ('include "x"\n', transaction('time: "25:00"', *GOOD)),
        # Within one transaction all postings come before `time`.
        (transaction('time: "25:00"', *COST), ""),
    ],
)
def test_the_earliest_problem_in_the_file_wins(faults: tuple[str, str]) -> None:
    text = HEAD + faults[0] + faults[1]

    assert str(refusal(candidate, text)) == str(refusal(current, text))


# Journals only the new engine opens: the established reader refuses each at the line that holds it.
OPENED_BY_THE_ENGINE = [
    transaction(*GOOD, head='2027-01-01 * "Future"'),
    transaction("Expenses:Food 0.001 EUR", "Assets:Cash -0.001 EUR"),
    transaction("Expenses:Food (1/3) EUR", "Assets:Cash -(1/3) EUR"),
    transaction("Expenses:Food (10/3) EUR", "Assets:Cash -(10/3) EUR"),
    transaction("Assets:Usd 2 USD @ (1/3) EUR", "Assets:Cash -(2 * (1/3)) EUR"),
    "2026-01-03 open Assets:Any\n" + transaction("Assets:Any 1 HOOL", "Income:Pay -1 HOOL"),
    "2026-01-03 open Assets:Any\n2026-01-03 open Assets:Other\n"
    + transaction("Assets:Any 1 EUR @ 2 HOOL", "Assets:Other -2 HOOL"),
    'option "operating_currency" "euro"\n',
    'option "operating_currency" "VT"\n',
    "2026-01-03 open Assets:B VT\n",
    "2026-01-03 open Assets:B EUR,BRK.B\n",
    "2026-01-03 open Assets:Any\n" + transaction("Assets:Any 1 VT", "Income:Pay -1 VT"),
    'option "booking_method" "FIFO"\n',
    '2026-01-03 query "q" "SELECT 1"\n',
]


@pytest.mark.parametrize("fault", OPENED_BY_THE_ENGINE)
def test_the_established_reader_refuses_what_the_engine_now_opens(fault: str) -> None:
    text = HEAD + fault

    error = refusal(current, text)

    assert error.line is not None and error.line > HEAD.count("\n")
    assert candidate(text).accounts
    ledger = candidate(text)
    expected = beancount_by_currency(text)
    # Beancount counts every transaction, whatever its date.
    held = {
        (account, currency): amount
        for account, by_currency in ledger.balances(today=date(2099, 1, 1)).items()
        for currency, amount in by_currency.items()
    }
    assert held == {key: expected.get(key, Decimal(0)) for key in held}


SUPPORTED_OPTIONS = (
    'option "title" "A book"\n'
    'option "operating_currency" "EUR"\n'
    'option "render_commas" "TRUE"\n'
    'option "documents" "docs"\n'
    'option "booking_method" "FIFO"\n'
    'option "long_string_maxlines" "64"\n'
    'option "conversion_currency" "NOTHING"\n'
    'option "account_previous_balances" "Equity:Opening-Balances"\n'
    'option "account_previous_earnings" "Equity:Earnings:Previous"\n'
    'option "account_previous_conversions" "Equity:Conversions:Previous"\n'
    'option "account_current_earnings" "Equity:Earnings:Current"\n'
    'option "account_current_conversions" "Equity:Conversions:Current"\n'
    'option "account_unrealized_gains" "Income:Unrealized"\n'
    'option "account_rounding" "Equity:Rounding"\n'
)


def test_every_supported_option_and_a_query_open_and_keep_their_lines() -> None:
    text = (
        SUPPORTED_OPTIONS + HEAD.split("\n", 1)[1] + '2026-01-04 query "cash" "SELECT 1"\n' + ENTRY
    )

    ledger, index = LedgermillReader(today=today).read(text)

    assert ledger.operating_currencies == ("EUR",)
    assert [key for key, _ in index.options] == [
        line.split('"')[1] for line in SUPPORTED_OPTIONS.splitlines()
    ]
    assert beancount_by_currency(text)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_an_option_written_again_on_a_last_line_with_no_line_break_opens(newline: str) -> None:
    line = 'option "operating_currency" "EUR"'
    text = (HEAD + ENTRY + line).replace("\n", newline)

    assert assert_same_ledger(text) == candidate((HEAD + ENTRY).replace("\n", newline))


@pytest.mark.parametrize(
    "junk",
    [
        # A stray backslash makes the first pass skip the rest of its line, quote and all.
        '" \\ "\noption "title" "a\\qb"\n',
        'option\\ option "title" "a""""\\\r\noption "title" "a\\qb"',
        '"\r\noption "title" "a\\qb"\\ \noption "title" "a\\qb""* Hoption "title" "a\\qb"',
    ],
)
def test_a_broken_journal_with_option_lines_is_refused_not_a_crash(junk: str) -> None:
    refusal(candidate, junk)


def test_every_supported_option_may_be_written_again_as_it_was() -> None:
    text = SUPPORTED_OPTIONS + SUPPORTED_OPTIONS + HEAD.split("\n", 1)[1] + ENTRY

    ledger, index = LedgermillReader(today=today).read(text)

    assert ledger.operating_currencies == ("EUR",)
    # Saves still find both lines of each.
    assert len(index.options) == 2 * SUPPORTED_OPTIONS.count("\n")
    assert beancount_by_currency(text)


@pytest.mark.parametrize(
    ("fault", "line"),
    [
        ('option "title" "a"\noption "title" "b"\n', 2),
        ('option "nonsense" "x"\noption "nonsense" "x"\n', 1),
        (
            'option "title" "a"\n2026-01-03 * "x"\n  Expenses:Food 1 EUR\n'
            'option "title" "a"\n  Assets:Cash -1 EUR\n',
            5,
        ),
    ],
    ids=["another value", "not supported", "between postings"],
)
def test_a_repeated_option_line_that_stays_refused(fault: str, line: int) -> None:
    error = refusal(candidate, HEAD + fault)

    assert error.line == HEAD.count("\n") + line


@pytest.mark.parametrize(
    "option",
    [
        "name_assets",
        "name_liabilities",
        "inferred_tolerance_default",
        "infer_tolerance_from_cost",
        "inferred_tolerance_multiplier",
        "insert_pythonpath",
        "plugin_processing_mode",
        "display_precision",
        "tolerance_multiplier",
        "use_precise_interpolation",
        "nonsense",
    ],
)
@pytest.mark.parametrize("before", ["", "; note\n"])
@pytest.mark.parametrize("after", ["", ENTRY])
def test_an_option_that_is_not_supported_is_refused_naming_the_line_and_the_option(
    option: str, before: str, after: str
) -> None:
    values = {
        "name_assets": "Actifs",
        "name_liabilities": "Dettes",
        "inferred_tolerance_default": "*:0.001",
        "infer_tolerance_from_cost": "TRUE",
        "inferred_tolerance_multiplier": "0.6",
        "insert_pythonpath": "TRUE",
        "plugin_processing_mode": "raw",
        "display_precision": "EUR:0.01",
        "tolerance_multiplier": "0.6",
        "use_precise_interpolation": "TRUE",
        "nonsense": "x",
    }
    text = before + f'option "{option}" "{values[option]}"\n' + HEAD + after

    error = refusal(candidate, text)

    assert error.line == before.count("\n") + 1
    assert str(error) == (
        f'Line {error.line} (Option directive): The option "{option}" is not supported. {KEPT}'
    )


def test_the_earliest_problem_wins_between_an_option_and_a_fault_after_it() -> None:
    text = HEAD + 'option "nonsense" "x"\n' + transaction(*COST)

    error = refusal(candidate, text)

    assert error.line == BASE_LINES + 1


BASE_LINES = HEAD.count("\n")
LETTER_FLAG = "A letter is used as a flag. Use * or ! instead."
TRAILING_POINT = "A number ends with a decimal point. Write it as 2 or 2.00, not 2."


@pytest.mark.parametrize(
    ("addition", "line", "reason"),
    [
        (transaction('aa: "1"', 'aa: "2"', *GOOD), 3, "The same metadata key is given twice."),
        (
            transaction("Expenses:Food 1 EUR", '  aa: "1"', '  aa: "2"', "Assets:Cash -1 EUR"),
            4,
            "The same metadata key is given twice.",
        ),
        (
            '2026-01-03 open Assets:B EUR\n  aa: "1"\n  aa: "2"\n',
            3,
            "The same metadata key is given twice.",
        ),
        # A short id: Windows limits the environment variable that pytest puts it in.
        pytest.param(
            "; " + "x" * 300_000 + "\n",
            1,
            "This line is too long (over 256 KB).",
            id="line-over-256-KB",
        ),
        # A letter used as a flag, and a number that ends with a point, are refused with their own
        # reason. The other reader opens them.
        (transaction(*GOOD, head='2026-01-03 P "Flag"'), 1, LETTER_FLAG),
        (transaction(*GOOD, head='2026-1-3 S "Flag"'), 1, LETTER_FLAG),
        (transaction(*GOOD, head="2026/1/3 P"), 1, LETTER_FLAG),
        (transaction("Expenses:Food 1 EUR", "P Assets:Cash -1 EUR"), 3, LETTER_FLAG),
        (transaction("Expenses:Food 1 EUR", "\tZ Assets:Cash -1 EUR"), 3, LETTER_FLAG),
        (transaction("Expenses:Food 2. EUR", "Assets:Cash -2 EUR"), 2, TRAILING_POINT),
        (transaction("Expenses:Food 1,000. EUR", "Assets:Cash -1000 EUR"), 2, TRAILING_POINT),
        (transaction("Expenses:Food 1 EUR", "Assets:Cash -1. EUR"), 3, TRAILING_POINT),
        (transaction("Expenses:Food 1 EUR", "Assets:Cash -(1.) EUR"), 3, TRAILING_POINT),
        (transaction("Assets:Usd 2 USD @ 1. EUR", "Assets:Cash -2 EUR"), 2, TRAILING_POINT),
        (transaction("Assets:Usd -2 USD @@ 3. EUR", "Assets:Cash 3 EUR"), 2, TRAILING_POINT),
        (transaction("Assets:Usd -2. USD @@ 3 EUR", "Assets:Cash 3 EUR"), 2, TRAILING_POINT),
        ("2026-01-03 price USD 1. EUR\n", 1, TRAILING_POINT),
        ('2026-01-03 custom "budget" Expenses:Food "monthly" 10. EUR\n', 1, TRAILING_POINT),
        (transaction("aa: 2. EUR", *GOOD), 2, TRAILING_POINT),
        # A bare heading mark is refused by Beancount too, and so are some comments (#131).
        ("*\n", 1, "Unsupported or invalid"),
        ("#\n", 1, "Unsupported or invalid"),
        (transaction(*GOOD, head='2026-01-03 * "a\\\nb"'), 1, "Unsupported or invalid"),
        (
            '2026-01-03 * "x"\n; c\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
            3,
            "Unsupported or invalid",
        ),
        ("2026-01-03 open Assets:B EUR\n; c\n  aa: 1\n", 3, "Unsupported or invalid"),
        (transaction(*GOOD) + "\n  ; indented\n", 5, "Unsupported or invalid"),
        # Numbers beyond the engine's 28 digits.
        (
            "2026-01-03 price USD 1.00000000000000000000000000001 EUR\n",
            1,
            "This number is too large to handle (unsupported-syntax).",
        ),
        # Escapes the engine would read as other characters, or not at all.
        (transaction(*GOOD, head='2026-01-03 * "a\\0b"'), 1, "Unsupported or invalid"),
        (transaction(*GOOD, head='2026-01-03 * "a\\x41b"'), 1, "Unsupported or invalid"),
        (
            "2026-01-03 price USD (79228162514264337593543950335 * 10) EUR\n",
            1,
            "Invalid monetary expression.",
        ),
    ],
)
def test_known_differences_are_refused_with_their_line(
    addition: str, line: int, reason: str
) -> None:
    text = HEAD + addition
    current(text)  # Today's reader opens every one of these.

    error = refusal(candidate, text)

    assert error.line == BASE_LINES + line
    assert str(error).startswith(f"Line {BASE_LINES + line}")
    assert error.reason.startswith(reason)
    assert str(error).endswith(KEPT)


@pytest.mark.parametrize(
    ("fault", "line", "reason"),
    [
        ('2026-1-3 P "Flag"\n', 1, LETTER_FLAG),
        ('2026/1/3 * "a\\qb"\n  P Assets:Cash 1 EUR\n  Expenses:Food -1 EUR\n', 2, LETTER_FLAG),
        ("2026-1-3 price USD 1. EUR\n", 1, TRAILING_POINT),
        ('2026-1-3 * "a\\qb"\n  Expenses:Food 2. EUR\n  Assets:Cash -2 EUR\n', 2, TRAILING_POINT),
    ],
)
@pytest.mark.parametrize("heading", ["", "* Book\n"])
def test_a_letter_flag_and_a_trailing_point_are_named_through_the_copy(
    heading: str, fault: str, line: int, reason: str
) -> None:
    text = heading + HEAD + fault

    error = refusal(candidate, text)

    assert error.line == heading.count("\n") + BASE_LINES + line
    assert error.reason == reason


@pytest.mark.parametrize(
    "fault",
    [
        "2026-1-3 open Assets:B EUR $\n",
        '2026-1-3 * "a\\qb" 5\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        '2026/1/3 * "a\\qb" "c\\éd" "e" "f"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        '2026-1-3 * "a" "b" %\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        '2026-1-3 * "multi\nline\\q" 5\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
    ],
)
@pytest.mark.parametrize("heading", ["", "* Book\n"])
def test_columns_are_the_files_after_a_widened_date_or_a_dropped_backslash(
    heading: str, fault: str
) -> None:
    text = heading + HEAD + fault

    assert str(refusal(candidate, text)) == str(refusal(current, text))


def test_a_column_the_engine_gives_is_mapped_back_to_the_file() -> None:
    text = '2026-1-3 * "a\\qb" x\n'
    prepared = engine_text(text)

    # `x` is at column 20 of the copy, `2026-01-03 * "aqb" x`, and at column 19 of the file.
    assert _original_column(prepared, text.encode(), 1, 20) == 19
    assert _original_column(prepared, text.encode(), 1, 1) == 1
    assert _original_column(engine_text("abc\n"), b"abc\n", 1, 3) == 3


def test_an_unsupported_line_is_named_before_an_earlier_accounting_fault() -> None:
    # The engine builds no rows for such a file, so no accounting rule is checked.
    fault = transaction("Expenses:Food 1 HOOL", "Assets:Cash -1 HOOL")
    text = HEAD + fault + 'include "x"\n'

    assert refusal(current, text).line == BASE_LINES + 1
    assert refusal(candidate, text).line == BASE_LINES + 4


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("shape", ["plain", "directly", "after comments"])
@pytest.mark.parametrize(
    "heading",
    [
        "* Accounts",
        "# Accounts",
        "#+STARTUP: overview",
        "! x",
        "& x",
        "? x",
        "% x",
        "** Рахунки ☕",
    ],
)
def test_a_heading_on_the_first_line_reads_the_same(heading: str, shape: str, newline: str) -> None:
    body = {
        "plain": HEAD + ENTRY,
        # The transaction follows the heading, so a comment above it would change its id.
        "directly": ENTRY + HEAD,
        "after comments": "; one\n; two\n" + ENTRY + HEAD,
    }[shape]

    ledger = assert_same_ledger((heading + "\n" + body).replace("\n", newline))

    assert ledger.transactions


@pytest.mark.parametrize("heading", ["*", "#", "!", "#tag", "*\r"])
def test_a_first_line_that_is_only_a_mark_or_a_tag_is_refused(heading: str) -> None:
    # Beancount refuses these on any line.
    error = refusal(candidate, heading + "\n" + HEAD)

    assert error.line == 1
    assert str(error).startswith("Line 1, column 1: ")


def test_a_heading_followed_by_an_indented_comment_is_refused_where_the_comment_is() -> None:
    # Beancount refuses it too, wherever the heading is.
    assert refusal(candidate, "* H\n  ; c\n" + HEAD).line == 2
    assert refusal(candidate, HEAD + "* H\n  ; c\n").line == BASE_LINES + 2


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("2026-01-03 open Foo:Bar EUR\n", "column 17: unsupported or invalid"),
        ("2026-01-03 price USD (1/0) EUR\n", "(Price directive): Invalid monetary expression."),
    ],
)
def test_faults_that_name_another_reason_than_today(fault: str, message: str) -> None:
    refusal(current, HEAD + fault)

    assert message in str(refusal(candidate, HEAD + fault))


def test_midnight_written_as_24_answers_like_the_running_python() -> None:
    text = HEAD + transaction('time: "24:00"', *GOOD)
    try:
        expected = current(text)
    except JournalRefused as error:
        assert str(refusal(candidate, text)) == str(error)
    else:
        assert candidate(text) == expected


DEEP = """
import sys, threading
sys.path[:0] = {paths!r}
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.ledgermill_journal import LedgermillReader

chain = "+".join(["1"] * {terms})
text = ("2026-01-01 open Assets:Cash EUR\\n2026-01-01 open Assets:Bank EUR\\n"
        '2026-01-02 * "c"\\n  Assets:Cash (' + chain + ') EUR\\n  Assets:Bank -{terms} EUR\\n')
expected = JournalCodec().parse(text)
threading.stack_size(1 << 20)
results = []
thread = threading.Thread(target=lambda: results.append(LedgermillReader().parse(text)))
thread.start()
thread.join()
print(results == [expected])
"""


@pytest.mark.parametrize("terms", [10_000, 100_000])
def test_a_deep_calculation_reads_the_same_from_a_one_mebibyte_thread(terms: int) -> None:
    script = DEEP.format(paths=[path for path in sys.path if path], terms=terms)

    done = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert done.returncode == 0, (done.returncode, done.stderr[-500:])
    assert done.stdout.strip() == "True"


@pytest.fixture
def no_other_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise AssertionError("the established reader must not be used")

    monkeypatch.setattr(JournalCodec, "parse", fail)
    monkeypatch.setattr(JournalCodec, "_parse", fail)


def test_reading_never_uses_the_other_reader(no_other_reader: None) -> None:
    assert candidate(HEAD + ENTRY).transactions
    refusal(candidate, HEAD + "2026-01-03 pad Assets:Cash Equity:Opening-Balances\n")
    refusal(candidate, HEAD + "nonsense\n")


def test_an_engine_that_fails_raises_instead_of_reading_another_way(
    monkeypatch: pytest.MonkeyPatch, no_other_reader: None
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise RuntimeError("synthetic engine failure")

    monkeypatch.setattr(textmoney_engine, "load_text", broken)

    with pytest.raises(RuntimeError, match="synthetic engine failure"):
        candidate(HEAD)


def test_an_engine_panic_is_a_refusal_without_journal_text_in_the_log(
    caplog: pytest.LogCaptureFixture, no_other_reader: None
) -> None:
    # The parser panics on a byte order mark inside an operating currency.
    text = HEAD + 'option "operating_currency" "﻿EUR"\n'

    with caplog.at_level(logging.DEBUG):
        error = refusal(candidate, text)

    assert error.line is None or str(error).startswith(f"Line {error.line}")
    assert "Гаманець" not in caplog.text and "operating_currency" not in caplog.text


class _RowsFailed:
    """A load whose row builder panicked."""

    def __init__(self, loaded: textmoney_engine.Loaded) -> None:
        self.loaded = loaded
        self.rows = {
            "transactions": [],
            "places": [],
            "expressions": [],
            "times": [],
            "refusal": (0, 0, "internal", ""),
            "filled": [],
            "others": [],
        }

    def __getattr__(self, name: str) -> Any:
        return getattr(self.loaded, name)


def test_a_failed_row_builder_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    no_other_reader: None,
) -> None:
    load = textmoney_engine.load_text
    monkeypatch.setattr(
        textmoney_engine, "load_text", lambda text, **kwargs: _RowsFailed(load(text, **kwargs))
    )

    error = refusal(candidate, HEAD + ENTRY)

    assert str(error) == (
        f"Unsupported journal: the accounting engine stopped unexpectedly. {KEPT}"
    )
    assert error.line is None
    assert "internal" in caplog.text


def test_a_wrong_large_journal_names_the_first_bad_transaction() -> None:
    good = "".join(transaction(*GOOD) for _ in range(300))
    bad = transaction("Expenses:Food 2 EUR", "Assets:Cash -1 EUR")
    text = HEAD + good + bad + good + bad

    expected, actual = refusal(current, text), refusal(candidate, text)

    assert str(actual) == str(expected)
    assert actual.line == BASE_LINES + 300 * 3 + 1


def test_those_characters_are_fine_outside_comments() -> None:
    odd = "a\x0cb\x85c\u2028d"

    ledger = assert_same_ledger(
        HEAD
        + f"* {odd}\n; last character {chr(12)}\n"
        + transaction(*GOOD, head=f'2026-01-03 * "{odd}" ; {odd}')
    )

    assert odd in (ledger.transactions[0].payee, ledger.transactions[0].narration)


def test_calculations_keep_their_exact_value() -> None:
    ledger = candidate(HEAD + "2026-01-03 price USD (10/3) EUR\n")

    assert ledger.prices[0].amount == Decimal("3.333333333333333333333333333")


@pytest.mark.parametrize(
    ("addition", "code"),
    [
        # Reported by Beancount itself; today's reader does not check them.
        (
            '2026-01-01 open Assets:Late EUR\n2025-12-31 note Assets:Late "early"\n',
            "account-not-open",
        ),
        (
            transaction("Assets:Cash -90 EUR @@ 100 USD", "Assets:Usd 100 USD"),
            "unbalanced-transaction",
        ),
    ],
)
def test_what_beancount_reports_as_an_error_is_refused(addition: str, code: str) -> None:
    text = HEAD + addition
    current(text)

    error = refusal(candidate, text)

    assert error.line and error.line > BASE_LINES
    assert error.reason.endswith(f"({code}).")


# Journals that leave an amount out for Beancount to work out, each beside the same transaction
# with the amounts written where they were left out.
LEFT_OUT = [
    (
        ("Expenses:Food 12.30 EUR", "Assets:Cash"),
        ("Expenses:Food 12.30 EUR", "Assets:Cash -12.30 EUR"),
    ),
    (
        ("Assets:Cash", "Expenses:Food 12.30 EUR"),
        ("Assets:Cash -12.30 EUR", "Expenses:Food 12.30 EUR"),
    ),
    (
        ("Expenses:Food", "Assets:Cash -1.00 EUR"),
        ("Expenses:Food 1.00 EUR", "Assets:Cash -1.00 EUR"),
    ),
    (("Expenses:Food 1", "Assets:Cash -1 EUR"), ("Expenses:Food 1 EUR", "Assets:Cash -1 EUR")),
    (("Expenses:Food 1 EUR", "Assets:Cash EUR"), ("Expenses:Food 1 EUR", "Assets:Cash -1 EUR")),
    (
        ("Assets:Usd -10.00 USD @ EUR", "Assets:Cash 9.20 EUR"),
        ("Assets:Usd -10.00 USD @ 0.92 EUR", "Assets:Cash 9.20 EUR"),
    ),
    (
        ("Assets:Usd -10 USD @@ EUR", "Assets:Cash 9 EUR"),
        ("Assets:Usd -10 USD @ 0.9 EUR", "Assets:Cash 9 EUR"),
    ),
    (
        ("Assets:Usd -10.00 USD @ 0.92", "Assets:Cash 9.20 EUR"),
        ("Assets:Usd -10.00 USD @ 0.92 EUR", "Assets:Cash 9.20 EUR"),
    ),
    (
        ("Assets:Usd USD @ 0.92 EUR", "Assets:Cash -9.20 EUR"),
        ("Assets:Usd 10.00 USD @ 0.92 EUR", "Assets:Cash -9.20 EUR"),
    ),
    (
        ("Assets:Usd -10.00 USD @ 0.92 EUR", "Assets:Cash"),
        ("Assets:Usd -10.00 USD @ 0.92 EUR", "Assets:Cash 9.20 EUR"),
    ),
    (
        ("Expenses:Food (10/4) EUR", "Assets:Cash"),
        ("Expenses:Food (10/4) EUR", "Assets:Cash -(10/4) EUR"),
    ),
    # Worked out as exactly zero: Beancount drops the line.
    (
        ("Expenses:Food 1.00 EUR", "Expenses:Food -1.00 EUR", "Assets:Cash"),
        ("Expenses:Food 1.00 EUR", "Expenses:Food -1.00 EUR"),
    ),
]


def beancount_totals(text: str) -> dict[str, Decimal]:
    entries, errors, _ = loader.load_string(text)
    assert [error.message for error in errors] == []
    totals: dict[str, Decimal] = {}
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                assert posting.units is not None and posting.units.number is not None
                totals[posting.account] = totals.get(posting.account, Decimal(0)) + (
                    posting.units.number
                )
    return totals


@pytest.mark.parametrize(("left_out", "written"), LEFT_OUT)
def test_left_out_amounts_read_like_the_same_amounts_written_out(
    left_out: tuple[str, ...], written: tuple[str, ...]
) -> None:
    text = HEAD + ENTRY + transaction(*left_out)
    full = HEAD + ENTRY + transaction(*written)

    actual, expected = candidate(text), candidate(full)

    # What is written counts for a currency's display places; what is worked out does not.
    assert replace(actual, currency_precisions=()) == replace(expected, currency_precisions=())
    assert replace(current(full), currency_precisions=()) == replace(
        expected, currency_precisions=()
    )
    totals = beancount_totals(text)
    assert flat_balances(actual.balances(today=TODAY)) == {
        account: totals.get(account, Decimal(0))
        for account in flat_balances(actual.balances(today=TODAY))
    }
    # The old reader still refuses the journal as written.
    with pytest.raises(JournalRefused):
        current(text)


def test_a_line_worked_out_as_zero_is_no_posting() -> None:
    text = HEAD + transaction("Expenses:Food 1.00 EUR", "Expenses:Food -1.00 EUR", "Assets:Cash")

    assert [p.account for p in candidate(text).transactions[0].postings] == ["Expenses:Food"] * 2


def test_worked_out_amounts_do_not_count_for_display_places() -> None:
    left_out = candidate(HEAD + transaction("Assets:Usd -8 USD @@ EUR", "Assets:Cash 1.00 EUR"))
    written = candidate(HEAD + transaction("Assets:Usd -8 USD @ 0.125 EUR", "Assets:Cash 1.00 EUR"))

    # The unit price 0.125 is worked out in one and written in the other.
    assert left_out.transactions == written.transactions
    assert dict(left_out.currency_precisions)["EUR"] == 2
    assert dict(written.currency_precisions)["EUR"] == 3


def test_the_index_says_which_written_posting_each_posting_comes_from() -> None:
    zero = transaction("Expenses:Food 1.00 EUR", "Expenses:Food -1.00 EUR", "Assets:Cash")
    last = transaction("Expenses:Food 2.00 EUR", "Assets:Cash")
    first = transaction("Assets:Cash", "Expenses:Food 3.00 EUR")

    _, index = LedgermillReader(today=today).read(HEAD + zero + last + first)
    _, plain = LedgermillReader(today=today).read(HEAD + ENTRY + transaction(*GOOD))

    assert dict(index.filled) == {0: (0, 1), 1: (0, 1), 2: (0, 1)}
    assert dict(plain.filled) == {}


def test_the_index_skips_a_line_worked_out_as_zero_and_lists_every_other_one() -> None:
    text = HEAD + transaction("Expenses:Food 1.00 EUR", "Assets:Cash -1.00 EUR", "Expenses:Food")

    _, index = LedgermillReader(today=today).read(text)

    assert dict(index.filled) == {0: (0, 1)}


MISSING = "A left-out amount cannot be worked out from the other postings."


@pytest.mark.parametrize(
    "lines",
    [
        ("Expenses:Food", "Assets:Cash"),
        ("Assets:Usd 10 USD @ EUR", "Assets:Cash"),
        ("Expenses:Food", "Assets:Cash", "Assets:Usd -1 USD"),
    ],
)
def test_what_cannot_be_worked_out_is_refused_at_the_transaction(
    lines: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    text = HEAD + ENTRY + transaction(*lines)

    with caplog.at_level(logging.DEBUG):
        error = refusal(candidate, text)

    assert str(error) == f"Line {BASE_LINES + 5} (Transaction directive): {MISSING} {KEPT}"
    assert error.line == BASE_LINES + 5
    assert error.reason == MISSING
    assert "missing-amount" in caplog.text and str(BASE_LINES + 5) in caplog.text
    assert "Гаманець" not in caplog.text and "Assets:Usd" not in caplog.text


@pytest.mark.parametrize(
    "lines",
    [
        ("Expenses:Food 1 EUR {}", "Assets:Cash"),
        ("Expenses:Food 1 EUR {2 USD}", "Assets:Cash"),
        ("Expenses:Food 1 EUR {2 USD}", "Assets:Cash -1 EUR"),
    ],
)
def test_costs_stay_refused_with_or_without_left_out_amounts(lines: tuple[str, ...]) -> None:
    text = HEAD + ENTRY + transaction(*lines)

    error = refusal(candidate, text)

    assert str(error) == (
        f"Line {BASE_LINES + 5} (Transaction directive): "
        f"Posting inference and cost lots require the official engine. {KEPT}"
    )


def test_a_line_that_stands_for_several_currencies_is_refused_like_the_written_form() -> None:
    left_out = HEAD + transaction("Expenses:Food", "Assets:Cash -1.00 EUR", "Assets:Usd -2.00 USD")
    written = HEAD + transaction(
        "Expenses:Food 1.00 EUR",
        "Expenses:Food 2.00 USD",
        "Assets:Cash -1.00 EUR",
        "Assets:Usd -2.00 USD",
    )

    expected = refusal(candidate, written)
    actual = refusal(candidate, left_out)

    assert actual.reason == expected.reason
    assert str(actual).startswith(f"Line {BASE_LINES + 1} (Transaction directive): Unbalanced")


def test_a_balance_within_the_tolerance_is_refused_like_the_written_form() -> None:
    left_out = HEAD + transaction("Expenses:Food 1.5 EUR", "Expenses:Food 2.25 EUR", "Assets:Cash")
    written = HEAD + transaction(
        "Expenses:Food 1.5 EUR", "Expenses:Food 2.25 EUR", "Assets:Cash -3.8 EUR"
    )

    assert str(refusal(candidate, left_out)) == str(refusal(candidate, written))
    assert str(refusal(candidate, left_out)).startswith(
        f"Line {BASE_LINES + 1} (Transaction directive): Unbalanced"
    )


@pytest.mark.parametrize("text", ["Expenses:Food 1 EUR @ USD", "Expenses:Food 1 EUR @ 2"])
def test_a_price_that_cannot_be_worked_out_is_refused_with_its_line(text: str) -> None:
    journal = HEAD + transaction(text, "Assets:Cash -1 EUR")

    assert refusal(candidate, journal).line == BASE_LINES + 1
    assert refusal(current, journal).line == BASE_LINES + 1


def test_the_old_reader_still_refuses_left_out_amounts_with_its_own_message() -> None:
    error = refusal(current, HEAD + transaction("Expenses:Food", "Assets:Cash -1 EUR"))

    assert error.reason == "Posting inference and cost lots require the official engine."


def test_lines_that_work_out_to_nothing_leave_a_transaction_the_domain_refuses() -> None:
    # Beancount accepts it, with no postings; the domain wants two.
    text = HEAD + transaction("Assets:Cash EUR", "Expenses:Food USD")

    error = refusal(candidate, text)

    assert error.line == BASE_LINES + 1
    assert error.reason == "Transaction needs at least two explicit postings."


CLOSED = (
    "2026-01-01 open Assets:Old EUR\n"
    "2026-01-01 open Expenses:Gone\n"
    "2026-01-01 open Income:Gone\n"
    + transaction("Assets:Old 100 EUR", "Income:Gone -100 EUR", head='2026-01-05 * "Pay"')
    + transaction("Expenses:Gone 10 EUR", "Assets:Old -10 EUR", head='2026-03-01 * "Last day"')
    # A balance may stay on the account; notes and budgets may follow the closing.
    + "2026-03-01 close Assets:Old\n"
    + "2026-03-01 close Expenses:Gone\n"
    + "2026-03-01 close Income:Gone\n  note: 1.234 EUR\n"
    + '2026-04-01 note Assets:Old "Statement"\n'
    + '2026-04-01 custom "budget" Expenses:Gone "monthly" 5 EUR\n'
)


def test_closed_accounts_and_categories_open_with_the_balances_beancount_gives() -> None:
    text = HEAD + CLOSED
    assert loader.load_string(text)[1] == []

    ledger = candidate(text)

    assert {item.id: item.closed for item in [*ledger.accounts, *ledger.categories]} == {
        "Assets:Cash": None,
        "Assets:Usd": None,
        "Assets:Old": date(2026, 3, 1),
        "Expenses:Food": None,
        "Income:Pay": None,
        "Expenses:Gone": date(2026, 3, 1),
        "Income:Gone": date(2026, 3, 1),
    }
    beancount = sum(
        posting.units.number
        for entry in loader.load_string(text)[0]
        if isinstance(entry, data.Transaction)
        for posting in entry.postings
        if posting.account == "Assets:Old" and posting.units and posting.units.number
    )
    assert flat_balances(ledger.balances(today=TODAY))["Assets:Old"] == beancount == Decimal("90")


@pytest.mark.parametrize(
    "text",
    [
        # `close` before `open` in the file, the dates in order.
        "2026-01-02 close Assets:B\n2026-01-01 open Assets:B EUR\n",
        # The same day.
        "2026-01-01 open Assets:B EUR\n2026-01-01 close Assets:B\n",
        '2026-01-01 open Assets:B EUR\n2026-02-01 close Assets:B\n  why: "moved"\n',
    ],
)
def test_a_close_may_come_anywhere_in_the_file(text: str) -> None:
    journal = HEAD + text
    assert loader.load_string(journal)[1] == []

    ledger = candidate(journal)

    assert next(item for item in ledger.accounts if item.id == "Assets:B").closed is not None


def test_a_close_counts_for_display_precision_like_an_open() -> None:
    closed = HEAD + "2026-01-01 open Assets:B EUR\n2026-01-02 close Assets:B\n  note: 1.234 EUR\n"
    opened = HEAD + "2026-01-01 open Assets:B EUR\n  note: 1.234 EUR\n2026-01-02 close Assets:B\n"

    assert candidate(closed).currency_precisions == candidate(opened).currency_precisions


def test_a_transaction_after_the_closing_day_is_refused_at_its_line() -> None:
    text = HEAD + "2026-01-02 close Assets:Cash\n" + transaction(*GOOD, head='2026-01-03 * "Shop"')
    assert [e.message for e in loader.load_string(text)[1]] != []

    error = refusal(candidate, text)

    assert str(error) == (
        f"Line {BASE_LINES + 2} (Transaction directive): Transaction is dated after its "
        f"account/category was closed. {KEPT}"
    )
    assert error.line == BASE_LINES + 2


@pytest.mark.parametrize(
    ("addition", "code"),
    [
        ("2026-01-02 close Assets:Missing\n", "close-without-open"),
        ("2026-01-01 close Assets:B\n2026-01-02 open Assets:B EUR\n", "close-without-open"),
        (
            "2026-01-01 open Assets:B EUR\n2026-01-02 close Assets:B\n2026-01-03 close Assets:B\n",
            "duplicate-close",
        ),
    ],
)
def test_a_close_that_does_not_follow_its_open_is_left_to_the_engine(
    addition: str, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    text = HEAD + addition

    with caplog.at_level(logging.DEBUG):
        error = refusal(candidate, text)

    assert f"({code})" in str(error)
    assert error.line is not None and text.splitlines()[error.line - 1].split()[1] == "close"
    assert code in caplog.text and "Гаманець" not in caplog.text


def test_opening_a_closed_account_again_is_refused() -> None:
    text = HEAD + "2026-01-02 close Assets:Cash\n2026-01-03 open Assets:Cash EUR\n"

    error = refusal(candidate, text)

    assert error.reason == "Duplicate account declaration."
    assert error.line == BASE_LINES + 2


@pytest.mark.parametrize("account", ["Equity:Opening-Balances", "Equity:Balance-Adjustments"])
def test_the_equity_accounts_textmoney_writes_to_cannot_be_closed(account: str) -> None:
    text = HEAD + "2026-01-01 open Equity:Balance-Adjustments\n" + f"2026-02-01 close {account}\n"

    error = refusal(candidate, text)

    assert error.line == BASE_LINES + 2
    assert error.reason == (
        "TextMoney records opening balances and balance adjustments in this account, "
        "so it must stay open."
    )
    # The earliest fault in the file still wins.
    earlier = HEAD + f"2026-02-01 close {account}\n" + transaction(*COST)
    assert refusal(candidate, earlier).line == BASE_LINES + 1


def test_close_lines_are_in_the_source_index() -> None:
    text = HEAD + CLOSED

    index = LedgermillReader(today=today).read(text)[1]

    closes = [n for n, line in enumerate(text.splitlines(), 1) if " close " in line]
    assert set(closes) <= set(index.headers)


def test_the_established_reader_still_refuses_close() -> None:
    error = refusal(current, HEAD + "2026-01-03 close Assets:Cash\n")

    assert error.line == BASE_LINES + 1


# --- Balance checks ---------------------------------------------------------------------------

COINS = "2026-01-01 open Assets:Cash:Coins EUR\n2026-01-01 open Assets:Card USD\n"
CHECKED = (
    HEAD
    + COINS
    + transaction("Assets:Cash 100 EUR", "Income:Pay -100 EUR", head='2026-01-05 * "Pay"')
    + transaction("Assets:Cash:Coins 5.50 EUR", "Income:Pay -5.50 EUR", head='2026-01-06 * "Coins"')
    + transaction("Expenses:Food 12 EUR", "Assets:Cash -12 EUR", head='2026-01-08 * "Lunch"')
    + transaction("Assets:Card 40 USD", "Income:Pay -40 USD", head='2026-01-05 * "Dollars"')
)


def failing_lines(text: str) -> list[int]:
    """The lines official Beancount reports as failed checks."""
    entries, errors, _ = loader.load_string(text)
    assert not [e for e in errors if "Balance failed" not in e.message], errors
    return sorted(e.source["lineno"] for e in errors)


PARITY = [
    "2026-01-05 balance Assets:Cash 0 EUR",
    "2026-01-05 balance Assets:Cash 100 EUR",
    "2026-01-06 balance Assets:Cash 100 EUR",
    "2026-01-06 balance Assets:Cash 99 EUR",
    "2026-01-07 balance Assets:Cash 105.50 EUR",
    "2026-01-07 balance Assets:Cash 105.49 EUR",
    "2026-01-07 balance Assets:Cash 105.48 EUR",
    "2026-01-07 balance Assets:Cash 105.51 EUR",
    "2026-01-07 balance Assets:Cash 105.52 EUR",
    "2026-01-07 balance Assets:Cash 105 EUR",
    "2026-01-07 balance Assets:Cash 105.5 EUR",
    "2026-01-07 balance Assets:Cash 105.4 ~ 0.2 EUR",
    "2026-01-07 balance Assets:Cash 105.0 ~ 0.2 EUR",
    "2026-01-07 balance Assets:Cash 105.50 ~ 0 EUR",
    "2026-01-07 balance Assets:Cash:Coins 5.50 EUR",
    "2026-01-07 balance Assets:Cash:Coins 105.50 EUR",
    "2026-01-07 balance Assets:Cash (100 + 5.5) EUR",
    "2026-01-07 balance Assets:Cash (100 + 6) EUR",
    "2026-01-07 balance Assets:Cash 88 EUR\n  note: 3.000 EUR",
    "2026-01-09 balance Assets:Cash 93.50 EUR",
    "2026-01-09 balance Assets:Cash 100 EUR",
    "2026-01-09 balance Assets:Card 40 USD",
    "2026-01-06 balance Assets:Card 40 USD",
    "2026-01-06 balance Assets:Card 0 USD",
    "2026-01-09 balance Expenses:Food 12 EUR",
    "2026-01-09 balance Expenses:Food 0 EUR",
    "2026-01-09 balance Income:Pay -105.50 EUR",
    "2026-01-09 balance Equity:Opening-Balances 0 EUR",
    "2027-06-01 balance Assets:Cash 1 EUR",
    "2026-01-09 balance Assets:Cash 93.50 EUR\n2026-01-09 balance Assets:Cash 93.50 EUR",
    "2026-01-01 balance Assets:Cash 0 EUR",
]


@pytest.mark.parametrize("check", PARITY)
def test_balance_checks_fail_where_official_beancount_says_they_fail(check: str) -> None:
    text = CHECKED + check + "\n"
    ledger = candidate(text)

    assert [item.line for item in ledger.balance_checks if item.failed] == failing_lines(text)
    # The dialog's own arithmetic agrees with the engine on every check.
    for item in ledger.balance_checks:
        before = balance_before(ledger, item.account, item.currency, item.date)
        assert passes(item.amount, item.tolerance, before) is not item.failed, item
        if item.failed:
            assert item.calculated == before
            assert item.difference == before - item.amount


def test_a_check_is_read_with_its_amount_tolerance_and_line() -> None:
    text = CHECKED + (
        "2026-01-07 balance Assets:Cash 105.50 EUR\n"
        "2026-01-08 balance Assets:Cash 105.4 ~ 0.2 EUR\n"
        "2026-01-07 balance Assets:Cash (100 + 5.5) EUR\n"
        "2026-01-09 balance Assets:Cash 93.50 EUR\n"
        '  note: "kept"\n'
    )
    first = CHECKED.count("\n") + 1

    ledger = candidate(text)

    assert [
        (c.id, c.account, c.date, c.amount, c.currency, c.tolerance) for c in ledger.balance_checks
    ] == [
        (f"balance-line-{first}", "Assets:Cash", date(2026, 1, 7), Decimal("105.50"), "EUR", None),
        (
            f"balance-line-{first + 1}",
            "Assets:Cash",
            date(2026, 1, 8),
            Decimal("105.4"),
            "EUR",
            Decimal("0.2"),
        ),
        (
            f"balance-line-{first + 2}",
            "Assets:Cash",
            date(2026, 1, 7),
            Decimal("105.5"),
            "EUR",
            None,
        ),
        (
            f"balance-line-{first + 3}",
            "Assets:Cash",
            date(2026, 1, 9),
            Decimal("93.50"),
            "EUR",
            None,
        ),
    ]
    assert not any(item.failed for item in ledger.balance_checks)
    index = LedgermillReader(today=today).read(text)[1]
    assert index.balances == frozenset({first, first + 1, first + 2, first + 3})
    assert all(line in index.headers for line in index.balances)


def test_a_failing_check_opens_with_the_balance_the_engine_worked_out() -> None:
    text = CHECKED + "2026-01-07 balance Assets:Cash 90 EUR\n"

    (check,) = candidate(text).balance_checks

    assert check.failed
    assert (check.calculated, check.difference) == (Decimal("105.50"), Decimal("15.50"))
    assert check.shown_difference == Decimal("-15.50")


def test_a_check_on_a_category_or_equity_account_opens_and_can_fail() -> None:
    text = CHECKED + (
        "2026-01-09 balance Expenses:Food 0 EUR\n"
        "2026-01-09 balance Equity:Opening-Balances 0 EUR\n"
        "2026-01-10 balance Expenses:Food 12 EUR\n"
    )

    checks = candidate(text).balance_checks

    assert [(c.account, c.failed) for c in checks] == [
        ("Expenses:Food", True),
        ("Equity:Opening-Balances", False),
        ("Expenses:Food", False),
    ]


@pytest.mark.parametrize(
    ("check", "code"),
    [
        ("2025-12-31 balance Assets:Cash 0 EUR", "account-not-open"),
        ("2026-01-07 balance Assets:Missing 0 EUR", "account-not-open"),
        (
            "2026-01-07 balance Assets:Cash 1 EUR\n2026-01-07 balance Assets:Cash 2 EUR",
            "duplicate-assertion",
        ),
    ],
)
def test_a_check_beancount_calls_an_error_refuses_the_journal_at_its_line(
    check: str, code: str
) -> None:
    text = CHECKED + check + "\n"

    error = refusal(candidate, text)

    assert f"({code})" in str(error)
    assert error.line is not None
    assert error.line >= CHECKED.count("\n") + 1


def test_a_check_in_a_currency_the_account_does_not_take_is_refused_at_its_line() -> None:
    error = refusal(candidate, CHECKED + "2026-01-07 balance Assets:Cash 0 USD\n")

    assert error.line == CHECKED.count("\n") + 1
    assert str(error).startswith(f"Line {error.line} (Balance directive): {CURRENCY_NOT_ALLOWED}")


def test_a_check_on_the_day_its_account_opens_is_fine() -> None:
    text = CHECKED + "2026-01-01 balance Assets:Cash 0 EUR\n"

    assert candidate(text).balance_checks[0].failed is False


def test_a_negative_tolerance_is_refused_as_a_syntax_error() -> None:
    error = refusal(candidate, CHECKED + "2026-01-07 balance Assets:Cash 1 ~ -0.5 EUR\n")

    assert error.line == CHECKED.count("\n") + 1
    assert "invalid Beancount syntax" in str(error)


def test_a_check_in_an_invalid_currency_code_is_refused_at_its_line() -> None:
    error = refusal(candidate, CHECKED + "2026-01-07 balance Assets:Cash 1 eur\n")

    assert error.line == CHECKED.count("\n") + 1


def test_the_established_reader_still_refuses_a_balance() -> None:
    error = refusal(current, CHECKED + "2026-01-07 balance Assets:Cash 105.50 EUR\n")

    assert error.line == CHECKED.count("\n") + 1
    assert error.reason == "Unsupported accounting semantics; use the official engine."


def test_a_failure_that_names_no_check_refuses_instead_of_being_ignored(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = textmoney_engine.load_text

    class Stray:
        def __init__(self, loaded: Any) -> None:
            self.loaded = loaded

        def __getattr__(self, name: str) -> Any:
            return getattr(self.loaded, name)

        def findings(self) -> list[dict[str, Any]]:
            stray = {
                "code": "assertion-failed",
                "severity": "error",
                "line": 1,
                "column": None,
                "message": "x",
                "details": '{"accumulated":"123456.78","difference":"1","expected":"1"}',
            }
            return [*self.loaded.findings(), stray]

    monkeypatch.setattr(textmoney_engine, "load_text", lambda *a, **k: Stray(real(*a, **k)))
    caplog.set_level(logging.INFO)

    error = refusal(candidate, CHECKED + "2026-01-07 balance Assets:Cash 105.50 EUR\n")

    assert error.reason == "Unsupported journal: the accounting engine stopped unexpectedly."
    assert "123456.78" not in caplog.text
    assert "assertion-unmatched" in caplog.text


def test_failing_checks_are_logged_by_count_and_line_only(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)

    candidate(CHECKED + "2026-01-07 balance Assets:Cash 90.12 EUR\n")

    assert "1 balance checks fail" in caplog.text
    assert "90.12" not in caplog.text
    assert "Assets:Cash" not in caplog.text


def test_balance_amounts_count_for_a_currency_s_decimal_places() -> None:
    text = HEAD + "2026-01-01 open Assets:Gold GLD\n2026-01-02 balance Assets:Gold 1.250 GLD\n"

    assert dict(candidate(text).currency_precisions)["GLD"] == 3


# --- Pad ----------------------------------------------------------------------------------------

PAD_HEAD = """2026-01-01 open Assets:Cash EUR
2026-01-01 open Assets:Bank EUR
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Equity:Balance-Adjustments
2026-01-01 open Expenses:Misc
2026-01-01 open Income:Pay
"""
PAD = "2026-01-01 pad Assets:Cash Equity:Opening-Balances\n"
SPEND = transaction("Expenses:Misc 4.50 EUR", "Assets:Cash -4.50 EUR", head='2026-01-05 * "Shop"')
CHECK = "2026-01-10 balance Assets:Cash 100.12 EUR\n"
PADDED = PAD_HEAD + PAD + "\n" + SPEND + "\n" + CHECK


PADS_THAT_OPEN = {
    "fills the gap to the check": PADDED,
    "a negative padding": PAD_HEAD
    + PAD
    + transaction("Assets:Cash 50 EUR", "Income:Pay -50 EUR", head='2026-01-02 * "Pay"')
    + "2026-01-10 balance Assets:Cash 20 EUR\n",
    "a category as the source": PAD_HEAD + "2026-01-01 pad Assets:Cash Expenses:Misc\n" + CHECK,
    "the adjustment account as the source": PAD_HEAD
    + "2026-01-01 pad Assets:Cash Equity:Balance-Adjustments\n"
    + CHECK,
    "each pad fills its own check": PAD_HEAD
    + PAD
    + "2026-01-10 balance Assets:Cash 100.12 EUR\n"
    + "2026-01-11 pad Assets:Cash Equity:Opening-Balances\n"
    + transaction("Assets:Cash 20 EUR", "Income:Pay -20 EUR", head='2026-01-12 * "Pay"')
    + "2026-01-20 balance Assets:Cash 90 EUR\n",
    "two accounts": PADDED
    + "2026-01-01 pad Assets:Bank Equity:Opening-Balances\n"
    + "2026-01-10 balance Assets:Bank -12.30 EUR\n",
}


@pytest.mark.parametrize("text", PADS_THAT_OPEN.values(), ids=PADS_THAT_OPEN)
def test_a_pad_opens_with_the_balances_beancount_gives(text: str) -> None:
    ledger = candidate(text)

    expected = beancount_totals(text)
    actual = flat_balances(ledger.balances(today=TODAY))
    assert actual
    for account, total in actual.items():
        assert total == expected.get(account, Decimal(0)), account
    assert any(t.kind == "padding" for t in ledger.transactions)
    assert not any(check.failed for check in ledger.balance_checks)


def test_a_padding_is_a_read_only_transaction_after_the_written_ones() -> None:
    ledger = candidate(PADDED)

    written, padding = ledger.transactions
    assert written.id == f"source-0-line-{PADDED.splitlines().index('2026-01-05 * "Shop"') + 1}"
    pad_line = PADDED.splitlines().index(PAD.strip()) + 1
    check_line = PADDED.splitlines().index(CHECK.strip()) + 1
    assert padding.id == f"pad-line-{pad_line}-EUR"
    assert padding.kind == "padding"
    assert padding.date == date(2026, 1, 1)
    assert padding.timestamp == "2026-01-01T00:00:00"
    assert (padding.payee, padding.narration, padding.has_time) == ("", "", False)
    assert [(p.account, p.amount, p.currency) for p in padding.postings] == [
        ("Assets:Cash", Decimal("104.62"), "EUR"),
        ("Equity:Opening-Balances", Decimal("-104.62"), "EUR"),
    ]
    assert padding.padding == Padding(pad_line, check_line, date(2026, 1, 10), Decimal("100.12"))


def test_paddings_come_in_date_order_after_every_written_transaction() -> None:
    text = PADDED + "2026-01-11 pad Assets:Bank Equity:Opening-Balances\n"
    text += "2026-01-20 balance Assets:Bank 7 EUR\n"
    text += transaction("Assets:Bank 1 EUR", "Income:Pay -1 EUR", head='2026-01-30 * "Late"')

    kinds = [t.kind for t in candidate(text).transactions]

    assert kinds[-2:] == ["padding", "padding"] and "padding" not in kinds[:-2]
    assert [t.date for t in candidate(text).transactions[-2:]] == [
        date(2026, 1, 1),
        date(2026, 1, 11),
    ]


def pad_error(text: str) -> JournalRefused:
    return refusal(candidate, text)


PAD_LINE = PAD_HEAD.count("\n") + 1


@pytest.mark.parametrize(
    "text",
    [
        # No check follows.
        PAD_HEAD + PAD,
        # The check already holds.
        PAD_HEAD
        + PAD
        + transaction("Assets:Cash 20 EUR", "Income:Pay -20 EUR", head='2026-01-02 * "Pay"')
        + "2026-01-10 balance Assets:Cash 20 EUR\n",
        # A second pad before the check: the first one adds nothing.
        PAD_HEAD + PAD + "2026-01-02 pad Assets:Cash Equity:Opening-Balances\n" + CHECK,
        # A check made at the start of the pad's own day.
        PAD_HEAD + PAD + "2026-01-01 balance Assets:Cash 5 EUR\n",
        # Only another account is checked.
        PAD_HEAD + PAD + "2026-01-10 balance Assets:Bank 5 EUR\n",
    ],
    ids=["no check", "check holds", "second pad", "same day", "other account"],
)
def test_a_pad_that_adds_nothing_is_refused_at_its_line(text: str) -> None:
    error = pad_error(text)

    assert error.line == PAD_LINE
    assert error.reason == UNUSED_PAD_REASON
    assert str(error) == (f"Line {PAD_LINE} (Pad directive): {UNUSED_PAD_REASON} {KEPT}")


def test_a_pad_after_today_opens_and_is_upcoming_like_a_transaction() -> None:
    text = (
        PAD_HEAD
        + "2027-01-01 pad Assets:Cash Equity:Opening-Balances\n"
        + "2027-01-10 balance Assets:Cash 5 EUR\n"
    )

    ledger = candidate(text)

    assert ledger.balances(today=TODAY)["Assets:Cash"]["EUR"] == 0
    assert ledger.balances(today=date(2027, 2, 1))["Assets:Cash"]["EUR"] == 5
    assert [t.date for t in ledger.transactions if t.padding is not None] == [date(2027, 1, 1)]


def test_a_pad_before_its_account_opens_is_refused_at_its_line() -> None:
    text = PAD_HEAD + "2025-12-01 pad Assets:Cash Equity:Opening-Balances\n" + CHECK

    error = pad_error(text)

    assert error.line == PAD_LINE
    assert error.reason == "Transaction predates its account/category declaration."


def test_a_pad_after_its_account_closes_is_refused_at_its_line() -> None:
    text = (
        PAD_HEAD
        + "2026-02-01 close Assets:Cash\n"
        + "2026-03-01 pad Assets:Cash Equity:Opening-Balances\n"
        + "2026-03-10 balance Assets:Cash 5 EUR\n"
    )

    error = pad_error(text)

    assert error.line == PAD_LINE + 1
    assert error.reason == "Transaction is dated after its account/category was closed."


def test_a_padding_with_more_than_two_decimals_opens_with_the_balances_beancount_gives() -> None:
    text = PAD_HEAD + PAD + "2026-01-10 balance Assets:Cash 100.123 EUR\n"

    ledger = candidate(text)

    assert ledger.balances(today=TODAY)["Assets:Cash"]["EUR"] == Decimal("100.123")
    assert [check.failed for check in ledger.balance_checks] == [False]


def test_a_pad_with_a_currency_the_account_does_not_allow_is_refused_at_its_line() -> None:
    text = PAD_HEAD + PAD + "2026-01-10 balance Assets:Cash 5 USD\n"

    error = pad_error(text)

    assert error.line == PAD_LINE
    assert str(error).startswith(f"Line {PAD_LINE} (Pad directive): ")


def test_padding_amounts_do_not_change_the_display_places() -> None:
    plain = PAD_HEAD + SPEND + CHECK
    with_pad = PADDED

    assert candidate(with_pad).currency_precisions == candidate(plain).currency_precisions


def test_a_pad_counts_the_amounts_of_its_metadata_like_an_open() -> None:
    padded = PAD_HEAD + PAD.rstrip() + "\n  note: 1.234 EUR\n" + CHECK
    opened = (
        PAD_HEAD.replace(
            "2026-01-01 open Assets:Bank EUR", "2026-01-01 open Assets:Bank EUR\n  note: 1.234 EUR"
        )
        + PAD
        + CHECK
    )

    assert candidate(padded).currency_precisions == candidate(opened).currency_precisions


def test_the_source_index_has_the_pad_line_as_a_header_and_not_a_transaction() -> None:
    _, index = LedgermillReader(today=today).read(PADDED)

    pad_line = PADDED.splitlines().index(PAD.strip()) + 1
    assert pad_line in index.headers
    assert pad_line not in index.transactions
    assert len(index.transactions) == 1


def test_the_established_reader_still_refuses_pad() -> None:
    error = refusal(current, PADDED)

    assert error.line == PAD_LINE


def test_the_earliest_problem_wins_over_a_pad_that_adds_nothing() -> None:
    pad = "2026-01-03 pad Assets:Cash Equity:Opening-Balances\n"
    cost = refusal(current, HEAD + transaction(*COST)).reason

    first = refusal(candidate, HEAD + pad + transaction(*COST))
    second = refusal(candidate, HEAD + transaction(*COST) + pad)

    assert (first.line, first.reason) == (BASE_LINES + 1, UNUSED_PAD_REASON)
    assert (second.line, second.reason) == (BASE_LINES + 1, cost)


# Accounts that declare no currency or several, and categories limited to some.
CURRENCIES = """option "operating_currency" "EUR"
2026-01-01 open Assets:Bank EUR,USD
  name: "Bank"
2026-01-01 open Assets:Wallet
2026-01-01 open Assets:Spare
2026-01-01 open Assets:Card EUR
2026-01-01 open Expenses:Food EUR
2026-01-01 open Expenses:Gift
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances
"""
CURRENCY_ENTRIES = (
    transaction("Assets:Bank 1250.00 EUR", "Equity:Opening-Balances", head="2026-01-02 *")
    + transaction("Assets:Bank 300.00 USD", "Equity:Opening-Balances -300.00 USD")
    + transaction("Assets:Wallet 20.00 GBP", "Equity:Opening-Balances -20.00 GBP")
    + transaction("Assets:Wallet 5.00 CHF", "Income:Pay -5.00 CHF")
    + transaction("Assets:Card 80.00 EUR", "Income:Pay -80.00 EUR")
    + transaction("Expenses:Food 12.50 EUR", "Assets:Bank -12.50 EUR")
    + transaction("Expenses:Gift 7.00 USD", "Assets:Bank -7.00 USD")
    + "2026-01-05 pad Assets:Bank Equity:Opening-Balances\n"
    + "2026-01-06 balance Assets:Bank 1300.00 EUR\n"
)


def beancount_by_currency(text: str) -> dict[tuple[str, str], Decimal]:
    entries, errors, _ = loader.load_string(text)
    assert [error.message for error in errors] == []
    totals: dict[tuple[str, str], Decimal] = {}
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                assert posting.units is not None and posting.units.number is not None
                key = (posting.account, posting.units.currency)
                totals[key] = totals.get(key, Decimal(0)) + posting.units.number
    return totals


def test_accounts_with_no_currency_or_several_open_with_the_balances_beancount_gives() -> None:
    text = CURRENCIES + CURRENCY_ENTRIES

    ledger = candidate(text)

    accounts = {account.id: account for account in ledger.accounts}
    assert accounts["Assets:Bank"].currencies == ("EUR", "USD")
    assert accounts["Assets:Wallet"].currencies == accounts["Assets:Spare"].currencies == ()
    assert accounts["Assets:Card"].currencies == ("EUR",)
    assert {item.id: item.currencies for item in ledger.categories}["Expenses:Food"] == ("EUR",)
    assert ledger.account_currencies("Assets:Wallet") == ("GBP", "CHF")
    assert ledger.account_currencies("Assets:Spare") == ()
    held = {
        (account, currency): amount
        for account, by_currency in ledger.balances(today=TODAY).items()
        for currency, amount in by_currency.items()
    }
    expected = beancount_by_currency(text)
    assert held == {key: expected.get(key, Decimal(0)) for key in held}
    assert {key for key in expected if key[0] in accounts} <= set(held)
    assert held["Assets:Bank", "EUR"] == Decimal("1300.00") and held["Assets:Bank", "USD"] == 293
    # The pad adds the one currency its check names.
    assert [
        t.padding is not None and {p.currency for p in t.postings} for t in ledger.transactions
    ][-1] == {"EUR"}


def test_the_established_reader_still_refuses_what_the_new_engine_opens() -> None:
    for fault in ("2026-01-03 open Assets:B\n", "2026-01-03 open Assets:B EUR,USD\n"):
        text = HEAD + fault
        assert str(refusal(current, text)).startswith(f"Line {text.count(chr(10))} ")
        assert candidate(text).accounts[-1].id == "Assets:B"
    text = HEAD + "2026-01-03 open Expenses:B EUR\n"
    assert str(refusal(current, text)).startswith(f"Line {text.count(chr(10))} ")
    assert candidate(text).categories[-1].currencies == ("EUR",)
    for fault in (
        "2026-01-03 open Equity:Balance-Adjustments EUR\n",
        "2026-01-03 open Equity:Other\n",
    ):
        text = HEAD + fault
        assert str(refusal(current, text)).startswith(f"Line {text.count(chr(10))} ")
    assert (
        candidate(HEAD + "2026-01-03 open Equity:Other\n").equity_accounts[-1].id == "Equity:Other"
    )
    reserved = candidate(HEAD + "2026-01-03 open Equity:Balance-Adjustments EUR\n")
    assert reserved.reserved_currencies == (("Equity:Balance-Adjustments", ("EUR",)),)


@pytest.mark.parametrize(
    "written",
    [
        "USD,EUR,GBP",
        "GBP, USD ,EUR",
        "EUR,USD ; GBP",
        "CHF,EUR",
        "BRK.B,/ABC,VT",
        "VT, BRK.B",
        "VT,V",
    ],
)
def test_currencies_keep_the_order_the_open_line_writes_them(written: str) -> None:
    # The engine hands them over in an order that changes from one run to the next.
    expected = tuple(code.strip() for code in written.partition(";")[0].split(",") if code.strip())

    ledger = candidate(
        HEAD + f"2026-01-03 open Assets:B {written}\n2026-01-03 open Expenses:B {written}\n"
    )

    assert ledger.accounts[-1].currencies == ledger.categories[-1].currencies == expected


@pytest.mark.parametrize("code", ["eur", "AB-", "EUR."])
def test_a_declaration_with_a_currency_code_that_is_not_accepted_is_refused_at_the_open(
    code: str,
) -> None:
    text = HEAD + f"2026-01-03 open Assets:B EUR,{code}\n"

    error = refusal(candidate, text)

    assert error.line == text.count("\n")


CODES = ["VT", "BRK.B", "VANGUARD", "/ABC", "A'B", "X1"]


@pytest.mark.parametrize("code", CODES)
def test_beancount_currency_codes_open_with_the_balances_beancount_gives(code: str) -> None:
    text = (
        'option "operating_currency" "EUR"\n'
        f'option "operating_currency" "{code}"\n'
        f"2026-01-01 open Assets:Broker {code}\n"
        "2026-01-01 open Assets:Cash EUR,USD\n"
        "2026-01-01 open Expenses:Fees\n"
        "2026-01-01 open Income:Pay\n"
        "2026-01-01 open Equity:Opening-Balances\n"
        f"2026-01-02 commodity {code}\n"
        + transaction(f"Assets:Broker 10 {code}", "Equity:Opening-Balances", head="2026-01-02 *")
        + transaction(f"Assets:Broker 2 {code} @ 100 USD", "Assets:Cash -200 USD")
        + transaction(f"Expenses:Fees 1 {code}", f"Assets:Broker -1 {code}")
        + f"2026-01-04 price {code} 101.50 USD\n"
        + "2026-01-04 pad Assets:Broker Equity:Opening-Balances\n"
        + f"2026-01-05 balance Assets:Broker 15 {code}\n"
    )

    ledger = candidate(text)

    assert ledger.operating_currencies == ("EUR", code)
    assert ledger.accounts[0].currencies == (code,)
    expected = beancount_by_currency(text)
    held = {
        (account, currency): amount
        for account, by_currency in ledger.balances(today=TODAY).items()
        for currency, amount in by_currency.items()
    }
    assert held == {key: expected.get(key, Decimal(0)) for key in held}
    assert held["Assets:Broker", code] == 15
    assert [check.failed for check in ledger.balance_checks] == [False]


@pytest.mark.parametrize(
    "lines",
    [
        ("Expenses:Food 1.00 USD", "Assets:Bank -1.00 USD"),  # category takes only EUR
        ("Expenses:Gift 1.00 GBP", "Assets:Bank -1.00 GBP"),  # account takes EUR and USD
        ("Assets:Bank 1.00 GBP", "Income:Pay -1.00 GBP"),
    ],
)
def test_a_posting_in_a_currency_its_account_or_category_does_not_take_is_refused(
    lines: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    text = CURRENCIES + CURRENCY_ENTRIES + transaction(*lines, head='2026-01-07 * "Late"')
    line = text.count("\n") - len(lines)

    with caplog.at_level(logging.DEBUG):
        error = refusal(candidate, text)

    assert error.line == line
    assert str(error) == f"Line {line} (Transaction directive): {CURRENCY_NOT_ALLOWED} {KEPT}"
    assert "GBP" not in caplog.text and "Bank" not in caplog.text


def test_a_check_in_a_currency_a_several_currency_account_does_not_take_is_refused() -> None:
    text = CURRENCIES + CURRENCY_ENTRIES + "2026-01-07 balance Assets:Bank 0 GBP\n"

    error = refusal(candidate, text)

    assert error.line == text.count("\n")
    assert CURRENCY_NOT_ALLOWED in str(error)


def test_mixed_currencies_without_a_price_stay_refused_on_a_flexible_account() -> None:
    text = (
        CURRENCIES
        + CURRENCY_ENTRIES
        + transaction("Assets:Bank 1.00 EUR", "Assets:Bank 1.00 USD", "Equity:Opening-Balances")
    )

    with pytest.raises(JournalRefused):
        candidate(text)


EQUITY_HEAD = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
2026-01-01 open Expenses:Food
2026-01-01 open Income:Salary
2026-01-01 open Equity:Opening-Balances EUR
2026-01-01 open Equity:Retained
  name: "Retained earnings"
  note: "kept"
2026-01-01 open Equity:Transfers EUR
2026-01-01 open Equity:2024
2026-01-01 open Equity:Résultat
"""
EQUITY_ENTRIES = (
    transaction(
        "Assets:Cash 500.00 EUR", "Equity:Opening-Balances -500.00 EUR", head="2026-01-02 *"
    )
    + transaction(
        "Assets:Cash 100.00 EUR", "Equity:Transfers -100.00 EUR", head='2026-01-03 * "In"'
    )
    + transaction("Assets:Cash -40.00 EUR", "Equity:2024 40.00 EUR", head='2026-01-04 * "Out"')
    + transaction(
        "Assets:Cash -100.00 EUR",
        "Expenses:Food 60.00 EUR",
        "Equity:Résultat 40.00 EUR",
        head='2026-01-05 * "Split"',
    )
    + transaction(
        "Income:Salary 100.00 EUR", "Equity:Retained -100.00 EUR", head='2026-01-31 * "Closing"'
    )
    + "2026-02-01 pad Assets:Cash Equity:Transfers\n"
    + "2026-02-02 balance Assets:Cash 600.00 EUR\n"
    + "2026-02-03 balance Equity:Retained -100.00 EUR\n"
    + "2026-02-04 close Equity:Retained\n"
)


def test_other_equity_accounts_open_with_the_balances_beancount_gives() -> None:
    text = EQUITY_HEAD + EQUITY_ENTRIES

    ledger = candidate(text)

    expected = beancount_by_currency(text)
    held = {
        (t_posting.account, t_posting.currency): Decimal(0)
        for t in ledger.transactions
        for t_posting in t.postings
    }
    for transaction_ in ledger.transactions:
        for posting in transaction_.postings:
            held[posting.account, posting.currency] += posting.amount
    assert held == {key: expected.get(key, Decimal(0)) for key in held}
    balances = ledger.balances(today=TODAY)
    # The padding adds the 140.00 the check needs; equity never enters the balances.
    assert balances["Assets:Cash"]["EUR"] == Decimal("600.00")
    assert set(balances) == {"Assets:Cash"}
    assert all(check.calculated is None for check in ledger.balance_checks)


def test_a_failing_check_on_another_equity_account_opens_the_journal() -> None:
    text = (EQUITY_HEAD + EQUITY_ENTRIES).replace(
        "balance Equity:Retained -100.00 EUR", "balance Equity:Retained -99.00 EUR"
    )

    ledger = candidate(text)

    failing = [check for check in ledger.balance_checks if check.calculated is not None]
    assert [check.account for check in failing] == ["Equity:Retained"]


def test_other_equity_accounts_keep_name_currencies_and_closing_day() -> None:
    ledger = candidate(EQUITY_HEAD + EQUITY_ENTRIES)

    by_id = {item.id: item for item in ledger.equity_accounts}

    assert list(by_id) == ["Equity:Retained", "Equity:Transfers", "Equity:2024", "Equity:Résultat"]
    assert by_id["Equity:Retained"].name == "Retained earnings"
    assert by_id["Equity:Retained"].closed == date(2026, 2, 4)
    assert by_id["Equity:Transfers"].currencies == ("EUR",)
    assert by_id["Equity:2024"].closed is None
    assert ledger.reserved_currencies == (("Equity:Opening-Balances", ("EUR",)),)
    assert ledger.equity_opened == date(2026, 1, 1)


def test_a_transaction_with_another_equity_account_is_external() -> None:
    ledger = candidate(EQUITY_HEAD + EQUITY_ENTRIES)

    kinds = {t.narration: t.kind for t in ledger.transactions}

    assert kinds["In"] == kinds["Out"] == kinds["Closing"] == "external"
    assert kinds["Split"] == "external"
    assert [t.kind for t in ledger.transactions][0] == "opening"


@pytest.mark.parametrize(
    "lines",
    [
        ("Assets:Cash 1.00 USD", "Equity:Transfers -1.00 USD"),
        ("Assets:Cash 1.00 USD", "Equity:Opening-Balances -1.00 USD"),
    ],
)
def test_a_posting_in_a_currency_an_equity_account_does_not_take_is_refused(
    lines: tuple[str, ...],
) -> None:
    head = EQUITY_HEAD.replace("open Assets:Cash EUR", "open Assets:Cash")
    text = head + transaction(*lines, head='2026-01-07 * "Late"')
    line = text.count("\n") - len(lines)

    error = refusal(candidate, text)

    assert error.line == line
    assert str(error) == f"Line {line} (Transaction directive): {CURRENCY_NOT_ALLOWED} {KEPT}"


def test_a_transaction_after_an_equity_account_closes_is_refused_at_its_line() -> None:
    text = (
        EQUITY_HEAD
        + "2026-02-04 close Equity:Retained\n"
        + transaction("Income:Salary 1.00 EUR", "Equity:Retained -1.00 EUR", head="2026-02-05 *")
    )
    line = text.count("\n") - 2

    error = refusal(candidate, text)

    assert error.line == line


DECIMALS = (
    "2026-01-01 open Assets:Wallet BTC,EUR\n"
    "2026-01-01 open Assets:Bank EUR\n"
    "2026-01-01 open Expenses:Food\n"
    "2026-01-01 open Income:Pay\n"
    "2026-01-01 open Equity:Opening-Balances\n"
)


def balances_of(text: str, *, today: date = TODAY) -> dict[tuple[str, str], Decimal]:
    return {
        (account, currency): amount
        for account, by_currency in candidate_on(text, today).balances(today=today).items()
        for currency, amount in by_currency.items()
    }


def candidate_on(text: str, day: date) -> Ledger:
    return LedgermillReader(today=lambda: day).parse(text)


def test_amounts_with_many_decimals_open_with_the_balances_beancount_gives() -> None:
    text = (
        DECIMALS
        + transaction("Assets:Wallet 0.00012345 BTC", "Income:Pay", head='2026-01-02 * "Mine"')
        + transaction("Assets:Bank 1.125 EUR", "Income:Pay -1.125 EUR")
        + transaction("Assets:Bank 1.500 EUR", "Income:Pay -1.500 EUR")
        + "2026-01-05 balance Assets:Wallet 0.00012345 BTC\n"
    )

    held = balances_of(text)

    expected = beancount_by_currency(text)
    assert held == {key: expected.get(key, Decimal(0)) for key in held}
    assert held["Assets:Wallet", "BTC"] == Decimal("0.00012345")
    assert held["Assets:Bank", "EUR"] == Decimal("2.625")


def test_a_posting_over_twelve_integer_digits_is_refused_at_its_line() -> None:
    text = DECIMALS + transaction(
        "Assets:Bank 1000000000000 EUR", "Income:Pay -1000000000000 EUR", head='2026-01-02 * "Big"'
    )

    error = refusal(candidate, text)

    assert (error.line, error.reason) == (DECIMALS.count("\n") + 1, AMOUNT_DIGITS_REASON)


def test_the_established_reader_refuses_amounts_beyond_cents_and_future_dates() -> None:
    for fault in (
        transaction("Expenses:Food 1.125 EUR", "Assets:Cash -1.125 EUR"),
        transaction(*GOOD, head='2099-01-01 * "Later"'),
    ):
        text = HEAD + fault
        assert refusal(current, text).line == HEAD.count("\n") + 1
        assert candidate(text).transactions


FUTURE = (
    HEAD
    + transaction(
        "Expenses:Food 4 EUR", "Assets:Cash -4 EUR", head='2026-12-01 * "Today or before"'
    )
    + transaction("Expenses:Food 5 EUR", "Assets:Cash -5 EUR", head='2027-02-01 * "Next year"')
)


def test_a_transaction_after_today_opens_and_counts_from_its_day() -> None:
    before = balances_of(FUTURE)
    after = balances_of(FUTURE, today=date(2027, 2, 1))

    assert before["Assets:Cash", "EUR"] == -4
    assert after["Assets:Cash", "EUR"] == -9
    assert after == {key: beancount_by_currency(FUTURE).get(key, Decimal(0)) for key in after}


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        (
            transaction("Expenses:Nope 1 EUR", "Assets:Cash -1 EUR", head='2099-01-01 * "x"'),
            "Posting references an undeclared account. Create accounts explicitly.",
        ),
        (
            "2098-01-01 close Assets:Cash\n"
            + transaction(*GOOD, head='2099-01-01 * "After the close"'),
            "Transaction is dated after its account/category was closed.",
        ),
        (
            transaction("Expenses:Food 1 EUR", "Assets:Cash -2 EUR", head='2099-01-01 * "x"'),
            "Unbalanced or multi-currency transaction. No journal changes allowed.",
        ),
    ],
)
def test_a_transaction_after_today_is_still_checked_in_full(fault: str, reason: str) -> None:
    error = refusal(candidate, HEAD + fault)

    assert error.reason == reason
