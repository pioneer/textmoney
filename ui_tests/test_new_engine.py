"""#129: the Settings switch that opens journals with the new engine, in a real window.

Each test starts with the switch off, the default, unless it says otherwise. Opening speed,
also part of #129, is measured on a phone and is not checked here.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.infrastructure.ledgermill_journal import LedgermillReader
from app.ui.finance import BEANCOUNT_SECTION_KEY, NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY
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
from ui_tests.test_main_flows import open_bakery_editor

pytestmark = pytest.mark.asyncio

ROOT = Path(__file__).resolve().parent.parent
COMPATIBILITY = (ROOT / "tests/fixtures/compatibility.beancount").read_text(encoding="utf-8")
SYNTAX_REASON = "Unsupported or invalid Beancount syntax. Check the directive and its indentation."
UNBALANCED_REASON = "Unbalanced or multi-currency transaction. No journal changes allowed."
OPENING_EQUITY = "Equity:Opening-Balances"
WALLET = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)


def next_line(journal: str) -> int:
    """The number of the first line that would be appended to `journal`."""
    return journal.count("\n") + 1


def reads_with_new_engine(app: Driver) -> bool:
    return isinstance(app.view.journal._reader, LedgermillReader)


async def set_new_engine(app: Driver, on: bool) -> None:
    """Tap the switch in Settings and wait until the journal is read the chosen way."""
    await app.navigate("settings")
    await app.wait_for_text(label("new_engine_setting"))
    await app.reveal(BEANCOUNT_SECTION_KEY)
    await app.tap_text(label("new_engine_setting"))

    async def switched() -> bool:
        return (
            await app.view.preferences.get(NEW_ENGINE_KEY) == ("on" if on else "off")
            and reads_with_new_engine(app) == on
            # Disabled while the journal is being read again.
            and not app.view.new_engine_toggle.disabled
        )

    await app.wait_until(switched, f"the new engine to be turned {'on' if on else 'off'}")
    assert app.view.new_engine_toggle.value == on


async def assert_synthetic_figures(app: Driver) -> None:
    """Accounts, transactions, budgets and balances of the synthetic journal, screen by screen."""
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    await app.wait_for_text(BAKERY)
    await app.wait_for_text(money(f"-{BAKERY_AMOUNT}", CURRENCY))

    await app.navigate("accounts")
    await app.wait_for_text("Wallet")
    await app.wait_for_text("Card")
    await app.wait_for_text(WALLET)

    await app.navigate("transactions")
    await app.wait_for_text(BAKERY)
    # An opening balance is titled by the account it opens, not by its description.
    await app.wait_for_text(f"{label('kind_opening')} → Wallet")

    await app.navigate("budgets")
    await app.wait_for_text(f"{label('budget_planned')}: {BUDGET_LIMIT} {CURRENCY}")
    await app.wait_for_text(f"{label('budget_actual')}: {BAKERY_AMOUNT} {CURRENCY}")
    remaining = Decimal(BUDGET_LIMIT) - Decimal(BAKERY_AMOUNT)
    await app.wait_for_text(f"{label('budget_remaining')}: {remaining} {CURRENCY}")


def assert_refusal(app: Driver, line: int, reason: str) -> None:
    error = app.view.journal.refusal.error
    assert (error.line, error.reason) == (line, reason)


async def wait_for_refused_view(app: Driver, line: int, reason: str) -> None:
    """Home names the faulty line and shows no figures."""
    await app.navigate("home")
    await app.wait_for_text(label("refused_title"), timeout=20)
    await app.wait_for_text(label("refused_reason", line=line, reason=reason))
    assert_refusal(app, line, reason)
    # The window drops the add button a moment after the view appears.
    await app.wait_for_gone(label("add_transaction"))
    assert await app.count(WALLET) == 0


async def test_the_switch_turns_the_new_engine_on_and_off_with_the_same_figures(
    app: Driver,
) -> None:
    before = app.journal_bytes()
    assert not app.view.new_engine_enabled and not reads_with_new_engine(app)
    await assert_synthetic_figures(app)

    await set_new_engine(app, True)
    await assert_synthetic_figures(app)

    await set_new_engine(app, False)
    await assert_synthetic_figures(app)
    assert app.journal_bytes() == before


@pytest.mark.parametrize("journal_text", [COMPATIBILITY], ids=["compatibility"])
@pytest.mark.parametrize("new_engine", [False, True], ids=["established", "new"])
async def test_the_compatibility_journal_shows_beancounts_figures(
    app: Driver, new_engine: bool
) -> None:
    from beancount import loader
    from beancount.core import data, realization

    before = app.journal_bytes()
    if new_engine:
        await set_new_engine(app, True)
    # Official Beancount is the oracle, so both engines are held to the same figures.
    entries, errors, _options = loader.load_string(app.journal_text())
    assert not errors
    balances = [
        money(str(position.units.number), position.units.currency)
        for account in realization.iter_children(realization.realize(entries))
        if account.account.startswith("Assets:")
        for position in account.balance
    ]
    assert len(balances) == 3
    # Opening balances are titled by their account instead.
    narrations = [
        entry.narration or ""
        for entry in entries
        if isinstance(entry, data.Transaction)
        and not any(posting.account == OPENING_EQUITY for posting in entry.postings)
    ]
    assert len(narrations) > 10

    await app.navigate("accounts")
    for balance in balances:
        await app.wait_for_text(balance)

    await app.navigate("transactions")
    for narration in narrations:
        await app.wait_for_text(narration)
    assert app.journal_bytes() == before


@pytest.mark.parametrize(
    "journal_text", [synthetic_journal() + "*\n"], ids=["a-line-holding-only-a-star"]
)
async def test_a_journal_only_the_new_engine_refuses_stays_closed_and_unchanged(
    app: Driver,
) -> None:
    before = app.journal_bytes()
    line = next_line(synthetic_journal())
    await app.wait_for_text(WALLET)

    await set_new_engine(app, True)
    # The switch keeps the user in Settings, where it can be turned off again.
    assert app.view.current_screen == "settings"
    # Settings says it too, in the longer wording of the status message.
    await app.wait_for_text_containing(f"Line {line}, column 1")
    await wait_for_refused_view(app, line, SYNTAX_REASON)
    assert app.journal_bytes() == before

    await set_new_engine(app, False)
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    assert await app.count(label("refused_title")) == 0
    assert app.journal_bytes() == before


async def test_a_journal_both_engines_refuse_shows_the_same_line_and_reason(app: Driver) -> None:
    text = app.journal_text()
    line = next_line(text) + 1  # The blank line, then the transaction's own line.
    broken = (
        f'{text}\n{date.isoformat(today())} * "Synthetic unbalanced"\n'
        f"  Expenses:Food 1.00 {CURRENCY}\n  Assets:Wallet -2.00 {CURRENCY}\n"
    )
    # Broken from outside: the app notices by itself.
    app.journal.write_text(broken, encoding="utf-8", newline="")
    before = app.journal_bytes()

    await wait_for_refused_view(app, line, UNBALANCED_REASON)
    await set_new_engine(app, True)
    await wait_for_refused_view(app, line, UNBALANCED_REASON)
    await set_new_engine(app, False)
    await wait_for_refused_view(app, line, UNBALANCED_REASON)
    assert app.journal_bytes() == before


async def test_the_switch_can_be_turned_back_without_leaving_settings(app: Driver) -> None:
    before = app.journal_bytes()
    for on in (True, False, True):
        await set_new_engine(app, on)
    assert app.journal_bytes() == before


async def test_an_expense_is_saved_after_turning_the_new_engine_on(app: Driver) -> None:
    before = app.journal_text()
    await set_new_engine(app, True)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    await open_bakery_editor(app)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(money("-130.00", CURRENCY))
    assert after == before.replace(BAKERY_AMOUNT, "130.00")
    assert len(transactions(after)) == len(transactions(before))
