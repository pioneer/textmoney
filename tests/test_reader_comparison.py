"""The established reader and the new one on the same journals. Synthetic journals only.

This test goes away with the established reader (#136).
"""

import random
from datetime import date
from pathlib import Path

import pytest

from app.domain.ledger import JournalRefused, Ledger
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.engines import new_engine_status
from tools import engine_check, perf_journal

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

TODAY = date(2026, 12, 15)
FIXTURES = Path(__file__).parent / "fixtures"
HEAD = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
2026-01-01 open Assets:Usd USD
2026-01-01 open Expenses:Food
"""


def entry(*lines: str, head: str = '2026-01-03 * "Shop"') -> str:
    return head + "\n" + "".join(f"  {line}\n" for line in lines)


GOOD = ("Expenses:Food 1 EUR", "Assets:Cash -1 EUR")

# Journals the established reader opens and the new one refuses, each with its reason: the table of
# differences in docs/beancount-compatibility.md, "Accounting engine in the apps". The other rows
# there are about journals the established reader refuses too.
KNOWN_DIFFERENCES = {
    "metadata key twice": (
        HEAD + entry('aa: "1"', 'aa: "2"', *GOOD),
        "Beancount refuses it too.",
    ),
    "note before its open": (
        HEAD + '2025-12-31 note Assets:Cash "early"\n',
        "Beancount reports an error the established reader does not check.",
    ),
    "total price off by a little": (
        HEAD + entry("Assets:Cash -90 EUR @@ 100 USD", "Assets:Usd 100 USD"),
        "Beancount reports an error the established reader does not check.",
    ),
    "bare asterisk": (HEAD + "*\n", "Beancount refuses it too."),
    "bare hash": (HEAD + "#\n", "Beancount refuses it too."),
    "indented comment alone": (
        HEAD + "\n  ; c\n",
        "Beancount refuses it too; TextMoney offers to repair it (#131).",
    ),
    "indented comment under a heading": (
        HEAD + "* H\n  ; c\n",
        "Beancount refuses it too.",
    ),
    "letter as a flag": (
        HEAD + entry(*GOOD, head='2026-01-03 P "Flag"'),
        "Refused on purpose, with its own message.",
    ),
    "number ending in a point": (
        HEAD + entry("Expenses:Food 2. EUR", "Assets:Cash -2 EUR"),
        "Refused on purpose, with its own message.",
    ),
    "year of five digits": (
        HEAD + entry(*GOOD, head='02026-01-03 * "Shop"'),
        "The engine does not read such a date.",
    ),
    "comment before the postings": (
        HEAD + '2026-01-03 * "x"\n; c\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        "Beancount refuses it too.",
    ),
    "line over 256 KB": (
        "; " + "x" * 300_000 + "\n" + HEAD,
        "The engine's limit on a line.",
    ),
    "number over 28 digits": (
        HEAD + "2026-01-03 price USD 1.00000000000000000000000000001 EUR\n",
        "The engine's limit on a number.",
    ),
    "calculation too large": (
        HEAD + "2026-01-03 price USD (79228162514264337593543950335 * 10) EUR\n",
        "The engine's limit on a calculation.",
    ),
    "backslash code the engine reads differently": (
        HEAD + entry(*GOOD, head='2026-01-03 * "a\\x41b"'),
        "The engine reads it as another character.",
    ),
    "backslash at the end of a line": (
        HEAD + entry(*GOOD, head='2026-01-03 * "a\\\nb"'),
        "Beancount refuses it too.",
    ),
    "title written again with another value": (
        'option "title" "a"\noption "title" "b"\n' + HEAD,
        "The engine's parser takes a single-value option once; Beancount keeps the last.",
    ),
}
# The journals in tests/fixtures that use nothing the established reader refuses.
OPENED_BY_BOTH = {
    "compatibility.beancount",
    "empty-and-minimal.beancount",
    "number-forms.beancount",
}


def synthetic() -> dict[str, str]:
    # A checkout may end the fixture's lines with CRLF, which would leave the `crlf` form
    # nothing to change.
    compatibility = (FIXTURES / "compatibility.beancount").read_bytes().decode("utf-8")
    return {
        "compatibility": compatibility.replace("\r\n", "\n"),
        # A month of January, so that the extra directives fall inside it: they add a budget, a
        # price and dates in metadata, to a category the household does not declare.
        "household": perf_journal.build("tiny", date(2026, 1, 31))[0]
        + "\n2026-01-01 open Expenses:Food\n"
        + engine_check.HAND_EXTRAS,
    }


def compare(name: str, text: str) -> bool:
    """Whether the established reader opens the journal; if it does, the new one must agree."""
    from app.infrastructure.ledgermill_journal import LedgermillReader

    try:
        expected = JournalCodec(today=lambda: TODAY).parse(text)
    except JournalRefused:
        return False
    try:
        actual: Ledger = LedgermillReader(today=lambda: TODAY).parse(text)
    except JournalRefused as refused:
        assert name in KNOWN_DIFFERENCES, f"{name}: only the new reader refuses it: {refused}"
        return True
    assert name not in KNOWN_DIFFERENCES, f"{name}: no longer a difference"
    assert actual.accounts == expected.accounts
    assert actual.categories == expected.categories
    assert actual.transactions == expected.transactions
    assert actual.budgets == expected.budgets
    assert actual.prices == expected.prices
    assert actual.balances(today=TODAY) == expected.balances(today=TODAY)
    return True


@pytest.mark.parametrize("path", sorted(FIXTURES.rglob("*.beancount")), ids=lambda path: path.name)
def test_the_fixtures_read_the_same(path: Path) -> None:
    opened = compare(path.name, path.read_bytes().decode("utf-8"))

    assert opened or path.name not in OPENED_BY_BOTH


@pytest.mark.parametrize("form", [*engine_check.FORMS, "every form"])
@pytest.mark.parametrize("name", ["compatibility", "household"])
def test_hand_written_forms_read_the_same(name: str, form: str) -> None:
    forms = list(engine_check.FORMS) if form == "every form" else [form]
    source = synthetic()[name]

    text = engine_check.rewrite(source, random.Random(f"{name}:{form}"), forms)

    assert text != source
    assert compare(f"{name} in {form}", text), "the established reader opens every form"


@pytest.mark.parametrize("name", KNOWN_DIFFERENCES)
def test_each_known_difference_still_is_one(name: str) -> None:
    text, reason = KNOWN_DIFFERENCES[name]

    assert compare(name, text), f"the established reader should open it: {reason}"
