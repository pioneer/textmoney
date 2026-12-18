"""The reader on the new engine against `JournalCodec`. Synthetic journals only."""

import logging
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import textmoney_engine

from app.domain.ledger import JournalRefused, Ledger
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.ledgermill_journal import LedgermillReader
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
    ],
)
def test_constructs_read_the_same(addition: str) -> None:
    assert_same_ledger(HEAD + ENTRY + addition)


# Every journal here is refused by both readers, with the same message.
REFUSED = [
    transaction("Expenses:Food", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1 EUR {2 USD}", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1 HOOL", "Assets:Cash -1 HOOL"),
    transaction("Expenses:Food 1 EUR @ 2 HOOL", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1 EUR @", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1 EUR @ USD", "Assets:Cash -1 EUR"),
    transaction("Expenses:Food 1 EUR @ 2", "Assets:Cash -1 EUR"),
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
    'option "booking_method" "FIFO"\n',
    'option "nonsense" "x"\n',
    'option "operating_currency" "euro"\n',
    '2026-01-02 nonsense\ninclude "x"\n',
    'include "x"\n2026-01-02 nonsense\n',
    transaction(*GOOD, head='2026-13-45 * "No such day"'),
    "2026-02-30 open Assets:B EUR\n",
    '2026-01-03 * "cut off',
    "2026-01-03 open",
    "2026-01-03 close Assets:Cash\n",
    "2026-01-03 balance Assets:Cash 0 EUR\n",
    "2026-01-03 pad Assets:Cash Equity:Opening-Balances\n",
    '2026-01-03 query "q" "SELECT 1"\n',
    "2026-01-03 open Assets:Cash EUR\n",
    '2026-01-03 open Assets:B EUR "STRICT"\n',
    "2026-01-03 open Assets:B EUR\n  name: 12\n",
    '2026-01-03 open Assets:B EUR\n  name: " "\n',
    '2026-01-03 open Assets:B EUR\n  textmoney-active: "no"\n',
    "2026-01-03 open Assets:B\n",
    "2026-01-03 open Expenses:B EUR\n",
    "2026-01-03 open Equity:Balance-Adjustments EUR\n",
    "2026-01-03 open Equity:Other\n",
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
    transaction(*GOOD, head='2027-01-01 * "Future"'),
    transaction("Expenses:Food 1 USD", "Assets:Cash -1 USD"),
    transaction("Expenses:Food 1 EUR"),
    transaction("Expenses:Food 0.001 EUR", "Assets:Cash -0.001 EUR"),
    transaction("Expenses:Food (1/3) EUR", "Assets:Cash -(1/3) EUR"),
    transaction("Expenses:Food (10/3) EUR", "Assets:Cash -(10/3) EUR"),
    transaction("Assets:Usd 2 USD @ (1/3) EUR", "Assets:Cash -(2 * (1/3)) EUR"),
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


@pytest.mark.parametrize(
    "text",
    [
        "﻿" + HEAD,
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
        ("2026-01-03 close Assets:Cash\n", transaction("Expenses:Food", "Assets:Cash -1 EUR")),
        (transaction("Expenses:Food", "Assets:Cash -1 EUR"), "2026-01-03 close Assets:Cash\n"),
        (transaction('time: "25:00"', *GOOD), "2026-01-03 open Assets:Cash EUR\n"),
        (transaction('time: "25:00"', *GOOD), transaction("Expenses:Food", "Assets:Cash -1 EUR")),
        ('include "x"\n', transaction('time: "25:00"', *GOOD)),
        # Within one transaction all postings come before `time`.
        (transaction('time: "25:00"', "Expenses:Food", "Assets:Cash -1 EUR"), ""),
    ],
)
def test_the_earliest_problem_in_the_file_wins(faults: tuple[str, str]) -> None:
    text = HEAD + faults[0] + faults[1]

    assert str(refusal(candidate, text)) == str(refusal(current, text))


BASE_LINES = HEAD.count("\n")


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
        (transaction(*GOOD, head='2026-1-3 * "Short date"'), 1, "Unsupported or invalid"),
        (transaction(*GOOD, head='2026-01-03 P "Flag"'), 1, "Unsupported or invalid"),
        (transaction("Expenses:Food 2. EUR", "Assets:Cash -2 EUR"), 2, "Unsupported or invalid"),
        # A bare heading mark (#130) and some comments (#131).
        ("*\n", 1, "Unsupported or invalid"),
        ("#\n", 1, "Unsupported or invalid"),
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
        (transaction(*GOOD, head='2026-01-03 * "a\\qb"'), 1, "Unsupported or invalid"),
        ('option "operating_currency" "usd"\n', 1, "Unsupported or invalid"),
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


def test_an_unsupported_line_is_named_before_an_earlier_accounting_fault() -> None:
    # The engine builds no rows for such a file, so no accounting rule is checked.
    fault = transaction("Expenses:Food 1 HOOL", "Assets:Cash -1 HOOL")
    text = HEAD + fault + 'include "x"\n'

    assert refusal(current, text).line == BASE_LINES + 1
    assert refusal(candidate, text).line == BASE_LINES + 4


def test_a_title_line_first_in_the_file_is_refused() -> None:
    current("* Title\n" + HEAD)

    assert str(refusal(candidate, "* Title\n" + HEAD)).startswith("Line 1, column 1: ")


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
    refusal(candidate, HEAD + "2026-01-03 close Assets:Cash\n")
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
