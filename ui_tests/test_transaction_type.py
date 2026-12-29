"""#103: choosing −, + or ↔ in a new transaction sets the type and its fields."""

import pytest

from app.ui.finance import TRANSACTION_AMOUNT_KEY, TRANSACTION_DESCRIPTION_KEY
from ui_tests.driver import Driver, label, transactions
from ui_tests.journal import BAKERY, CURRENCY

pytestmark = pytest.mark.asyncio

NEW = "Synthetic entry"
AMOUNT = "45.50"

# What the form shows for each type: the hint under the amount and the fields that differ.
SHOWN = {
    "−": ("amount_debit_hint", "source_account", "expense_category"),
    "+": ("amount_credit_hint", "destination_account", "income_category"),
    "↔": ("amount_transfer_hint", "source_account", "destination_account"),
}
EVERY_FIELD = {key for keys in SHOWN.values() for key in keys}


async def choose(app: Driver, sign: str) -> None:
    await app.tap_option(sign)
    for key in SHOWN[sign]:
        await app.wait_for_text(label(key))
    for key in EVERY_FIELD - set(SHOWN[sign]):
        await app.wait_for_gone(label(key))


async def fill_after_switching(app: Driver, final: str) -> None:
    """Open a new transaction and go through every type before settling on `final`."""
    await app.wait_for_text(BAKERY)
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, AMOUNT)
    await app.wait_for_text(label("amount_debit_hint"))
    for sign in ("+", "↔", "−", final):
        await choose(app, sign)


@pytest.mark.parametrize(
    ("final", "account", "other", "choice", "postings"),
    [
        pytest.param(
            "−",
            "source_account",
            "expense_category",
            "Groceries",
            {("Expenses:Food", AMOUNT), ("Assets:Wallet", f"-{AMOUNT}")},
            id="expense",
        ),
        pytest.param(
            "+",
            "destination_account",
            "income_category",
            "Salary",
            {("Assets:Wallet", AMOUNT), ("Income:Salary", f"-{AMOUNT}")},
            id="income",
        ),
        pytest.param(
            "↔",
            "source_account",
            "destination_account",
            f"Card ({CURRENCY})",
            {("Assets:Card", AMOUNT), ("Assets:Wallet", f"-{AMOUNT}")},
            id="transfer",
        ),
    ],
)
async def test_the_chosen_type_is_saved(
    app: Driver,
    final: str,
    account: str,
    other: str,
    choice: str,
    postings: set[tuple[str, str]],
) -> None:
    before = app.journal_text()
    await fill_after_switching(app, final)
    await app.tap_text(label(account))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label(other))
    await app.tap_option(choice)
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the new transaction")
    saved = transactions(after)[-1]
    assert saved.narration == NEW
    assert {(account, str(number)) for account, number, _currency in saved.postings} == postings


async def test_cancelling_after_switching_types_writes_nothing(app: Driver) -> None:
    before = app.journal_bytes()
    await fill_after_switching(app, "↔")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before
