"""The synthetic journal every UI test starts from."""

from datetime import UTC, date, datetime, timedelta

BAKERY = "Synthetic bakery"
BAKERY_AMOUNT = "120.00"
OPENING_BALANCE = "1500.00"
BUDGET_LIMIT = "1000.00"
CURRENCY = "EUR"


def today() -> date:
    """The date the app sees: its time zone is pinned to UTC for the tests.

    Known limit: a test that runs across UTC midnight sees two different days (the journal
    is built for one, the app stamps new entries with the next). The chance is about one
    run in 700 of the whole suite, at 00:00 UTC. If a date assertion fails then, rerun
    first; the fix is to read the day before and after the test and accept either.
    """
    return datetime.now(UTC).date()


def synthetic_journal(day: date | None = None) -> str:
    """A small journal whose figures all fall in the month of `day` (default: today)."""
    day = day or today()
    opened = day - timedelta(days=40)
    month = day.replace(day=1)
    return "\n".join(
        [
            f'option "operating_currency" "{CURRENCY}"',
            "",
            f"{opened} open Assets:Wallet {CURRENCY}",
            '  name: "Wallet"',
            f"{opened} open Assets:Card {CURRENCY}",
            '  name: "Card"',
            f"{opened} open Equity:Opening-Balances",
            f"{opened} open Expenses:Food",
            '  name: "Groceries"',
            f"{opened} open Expenses:Transport",
            '  name: "Transport"',
            f"{opened} open Income:Salary",
            '  name: "Salary"',
            "",
            f'{month} custom "budget" Expenses:Food "monthly" {BUDGET_LIMIT} {CURRENCY}',
            "",
            f'{opened} * "Opening balances"',
            f"  Assets:Wallet {OPENING_BALANCE} {CURRENCY}",
            f"  Equity:Opening-Balances -{OPENING_BALANCE} {CURRENCY}",
            "",
            f'{day} * "{BAKERY}"',
            '  time: "09:30"',
            f"  Expenses:Food {BAKERY_AMOUNT} {CURRENCY}",
            f"  Assets:Wallet -{BAKERY_AMOUNT} {CURRENCY}",
            "",
        ]
    )
