"""#130: hand-written journals the new engine used to refuse, in a real window.

Each opening variant starts from the synthetic journal and is read by the new engine. It shows
the expected figures, leaves the file untouched while polling, and saving an expense through the
form appends only the new entry. A letter flag and a trailing decimal point are refused at their
line with their own reason.
"""

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

import pytest

from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY, TRANSACTION_DESCRIPTION_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import (
    BAKERY,
    BAKERY_AMOUNT,
    BUDGET_LIMIT,
    CURRENCY,
    OPENING_BALANCE,
    synthetic_journal,
    today,
)
from ui_tests.test_new_engine import next_line, wait_for_refused_view

pytestmark = pytest.mark.asyncio

POLL_SECONDS = 6
NEW_EXPENSE = "Synthetic coffee"
NEW_AMOUNT = "45.50"
HAND_WRITTEN = "Synthetic hand written"
HAND_WRITTEN_AMOUNT = "12.50"
BACKSLASH_NARRATION = "Synthetic \\qbakery"
SHOWN_NARRATION = "Synthetic qbakery"
LETTER_FLAG = "A letter is used as a flag. Use * or ! instead."
TRAILING_POINT = "A number ends with a decimal point. Write it as 2 or 2.00, not 2."

DAY = today()
OPENED = DAY - timedelta(days=40)
# A day 1-9 in the current month: inside the journal's last 39 days and after the opening.
SHORT_DAY = DAY if DAY.day <= 9 else DAY.replace(day=9)
assert OPENED < SHORT_DAY <= DAY

BASE = synthetic_journal(DAY)
BASE_WALLET = Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)
BASE_ACTUAL = Decimal(BAKERY_AMOUNT)


def heading_journal(heading: str) -> str:
    return f"{heading}\n{BASE}"


def short_date_journal(written: str) -> str:
    return (
        f"{BASE}\n"
        f'{written} * "{HAND_WRITTEN}"\n'
        f"  Expenses:Food {HAND_WRITTEN_AMOUNT} {CURRENCY}\n"
        f"  Assets:Wallet -{HAND_WRITTEN_AMOUNT} {CURRENCY}\n"
    )


def backslash_journal() -> str:
    quoted = f'"{BAKERY}"'
    assert BASE.count(quoted) == 1
    return BASE.replace(quoted, f'"{BACKSLASH_NARRATION}"')


def second_currency_journal(written: str = "usd") -> str:
    first, rest = BASE.split("\n", 1)
    return f'{first}\noption "operating_currency" "{written}"\n{rest}'


@dataclass(frozen=True)
class Variant:
    journal: str
    narration: str
    wallet: Decimal
    budget_actual: Decimal
    kept: tuple[str, ...]
    extra_rows: tuple[tuple[str, str], ...] = ()


SHORT_WALLET = BASE_WALLET - Decimal(HAND_WRITTEN_AMOUNT)
SHORT_ACTUAL = BASE_ACTUAL + Decimal(HAND_WRITTEN_AMOUNT)
SHORT_DASH = f"{SHORT_DAY.year}-{SHORT_DAY.month}-{SHORT_DAY.day}"
SHORT_SLASH = f"{SHORT_DAY.year}/{SHORT_DAY.month}/{SHORT_DAY.day}"
SHORT_ENTRY = (
    f'{SHORT_DASH} * "{HAND_WRITTEN}"\n'
    f"  Expenses:Food {HAND_WRITTEN_AMOUNT} {CURRENCY}\n"
    f"  Assets:Wallet -{HAND_WRITTEN_AMOUNT} {CURRENCY}\n"
)

VARIANTS = {
    "star-heading": Variant(
        heading_journal("* Accounts"),
        BAKERY,
        BASE_WALLET,
        BASE_ACTUAL,
        ("* Accounts\n",),
    ),
    "hash-heading": Variant(
        heading_journal("# Accounts"),
        BAKERY,
        BASE_WALLET,
        BASE_ACTUAL,
        ("# Accounts\n",),
    ),
    "short-dash-date": Variant(
        short_date_journal(SHORT_DASH),
        BAKERY,
        SHORT_WALLET,
        SHORT_ACTUAL,
        (SHORT_ENTRY,),
        ((HAND_WRITTEN, HAND_WRITTEN_AMOUNT),),
    ),
    "short-slash-date": Variant(
        short_date_journal(SHORT_SLASH),
        BAKERY,
        SHORT_WALLET,
        SHORT_ACTUAL,
        (SHORT_ENTRY.replace(SHORT_DASH, SHORT_SLASH),),
        ((HAND_WRITTEN, HAND_WRITTEN_AMOUNT),),
    ),
    "backslash-q": Variant(
        backslash_journal(),
        SHOWN_NARRATION,
        BASE_WALLET,
        BASE_ACTUAL,
        (f'{DAY} * "{BACKSLASH_NARRATION}"\n',),
    ),
    "second-operating-currency": Variant(
        second_currency_journal(),
        BAKERY,
        BASE_WALLET,
        BASE_ACTUAL,
        ('option "operating_currency" "EUR"\noption "operating_currency" "usd"\n',),
    ),
    "backslash-operating-currency": Variant(
        second_currency_journal("u\\sd"),
        BAKERY,
        BASE_WALLET,
        BASE_ACTUAL,
        ('option "operating_currency" "EUR"\noption "operating_currency" "u\\sd"\n',),
    ),
    "repeated-operating-currency": Variant(
        second_currency_journal("EUR"),
        BAKERY,
        BASE_WALLET,
        BASE_ACTUAL,
        ('option "operating_currency" "EUR"\noption "operating_currency" "EUR"\n',),
    ),
}


@pytest.fixture(params=list(VARIANTS.values()), ids=list(VARIANTS))
def variant(request: pytest.FixtureRequest) -> Variant:
    return request.param


@pytest.fixture
def journal_text(variant: Variant) -> str:
    return variant.journal


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


async def test_opens_with_the_expected_figures(app: Driver, variant: Variant) -> None:
    before = app.journal_bytes()
    assert app.view.new_engine_enabled

    await app.wait_for_text(money(str(variant.wallet), CURRENCY))
    await app.wait_for_text(variant.narration)
    await app.wait_for_text(money(f"-{BAKERY_AMOUNT}", CURRENCY))
    for narration, amount in variant.extra_rows:
        await app.wait_for_text(narration)
        await app.wait_for_text(money(f"-{amount}", CURRENCY))
    if BACKSLASH_NARRATION in variant.journal:
        assert await app.count(BACKSLASH_NARRATION) == 0

    await app.navigate("budgets")
    await app.wait_for_text(f"{label('budget_planned')}: {BUDGET_LIMIT} {CURRENCY}")
    await app.wait_for_text(f"{label('budget_actual')}: {variant.budget_actual} {CURRENCY}")
    remaining = Decimal(BUDGET_LIMIT) - variant.budget_actual
    await app.wait_for_text(f"{label('budget_remaining')}: {remaining} {CURRENCY}")

    # The journal poll runs every five seconds; looking must never write.
    await app.pump(POLL_SECONDS * 1000)
    assert app.journal_bytes() == before


async def test_saving_an_expense_keeps_every_hand_written_line(
    app: Driver, variant: Variant
) -> None:
    before = app.journal_text()
    assert app.view.new_engine_enabled

    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW_EXPENSE)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, NEW_AMOUNT)
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: NEW_EXPENSE in text, "the new expense")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(NEW_EXPENSE)

    assert after.startswith(before), "existing lines were changed"
    for kept in variant.kept:
        assert after.count(kept) == 1, kept
    entries = transactions(after)
    assert len(entries) == len(transactions(before)) + 1
    added = entries[-1]
    assert added.narration == NEW_EXPENSE
    assert sorted(added.postings) == sorted(
        [
            ("Expenses:Food", Decimal(NEW_AMOUNT), CURRENCY),
            ("Assets:Wallet", -Decimal(NEW_AMOUNT), CURRENCY),
        ]
    )


REFUSED = [
    pytest.param(
        BASE + '2026-01-02 P "Shop"\n  Expenses:Food 1.00 EUR\n  Assets:Wallet -1.00 EUR\n',
        next_line(BASE),
        LETTER_FLAG,
        id="letter-flag",
    ),
    pytest.param(
        BASE + '2026-01-02 * "Synthetic shop"\n  Expenses:Food 2. EUR\n  Assets:Wallet -2.00 EUR\n',
        next_line(BASE) + 1,
        TRAILING_POINT,
        id="trailing-point",
    ),
]


@pytest.mark.parametrize("journal_opens", [False], ids=["refused"])
@pytest.mark.parametrize(("journal_text", "line", "reason"), REFUSED)
async def test_a_refused_journal_names_its_line_and_reason(
    app: Driver, journal_text: str, line: int, reason: str
) -> None:
    before = app.journal_bytes()
    assert app.view.new_engine_enabled

    await wait_for_refused_view(app, line, reason)
    await app.pump(POLL_SECONDS * 1000)
    assert app.journal_bytes() == before
