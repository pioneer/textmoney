"""#150: a journal whose last line holds only spaces opens with the new engine.

The journal is the synthetic one with that line added, so every figure on screen must be the
one the journal shows without it. The tail is attached to the last line, with no line break
after it: that is the case the new engine used to refuse.
"""

from decimal import Decimal

import pytest

from app.ui.finance import (
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import (
    BAKERY,
    BAKERY_AMOUNT,
    BUDGET_LIMIT,
    CURRENCY,
    OPENING_BALANCE,
    synthetic_journal,
)

pytestmark = pytest.mark.asyncio

POLL_SECONDS = 6


@pytest.fixture(params=["  ", "\t", " \t "], ids=["spaces", "tab", "mixed"])
def tail(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def journal_text(tail: str) -> str:
    text = synthetic_journal()
    assert text.endswith("\n")
    return text + tail


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


async def test_opens_with_the_same_figures(app: Driver, tail: str) -> None:
    before = app.journal_bytes()
    assert before.endswith(tail.encode())
    # The test is about the new engine: make sure it is the one that read the journal.
    assert app.view.new_engine_enabled
    assert app.view.new_engine_status == "available"

    wallet = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)
    await app.wait_for_text(wallet)
    await app.wait_for_text(BAKERY)
    await app.wait_for_text(money(f"-{BAKERY_AMOUNT}", CURRENCY))

    await app.navigate("budgets")
    await app.wait_for_text(f"{label('budget_planned')}: {BUDGET_LIMIT} {CURRENCY}")
    await app.wait_for_text(f"{label('budget_actual')}: {BAKERY_AMOUNT} {CURRENCY}")
    remaining = Decimal(BUDGET_LIMIT) - Decimal(BAKERY_AMOUNT)
    await app.wait_for_text(f"{label('budget_remaining')}: {remaining} {CURRENCY}")

    # Looking must never write, and the journal poll runs every five seconds.
    await app.pump(POLL_SECONDS * 1000)
    assert app.journal_bytes() == before


async def test_saving_another_entry_keeps_the_journal_valid(app: Driver, tail: str) -> None:
    before = app.journal_text()
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic coffee")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "45.50")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: "Synthetic coffee" in text, "the new expense")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text("Synthetic coffee")

    # Existing lines, the last one included, are as they were; official Beancount accepts the
    # whole file, so the new entry did not end up inside the line of spaces.
    assert after.startswith(before)
    entries = transactions(after)
    assert len(entries) == len(transactions(before)) + 1
    assert entries[-1].narration == "Synthetic coffee"
    assert sorted(entries[-1].postings) == sorted(
        [
            ("Expenses:Food", Decimal("45.50"), CURRENCY),
            ("Assets:Wallet", Decimal("-45.50"), CURRENCY),
        ]
    )
