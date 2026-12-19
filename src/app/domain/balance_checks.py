"""Balance checks: what an account should hold at the start of a day, as Beancount's `balance`.

A check written for a day looks at the transactions dated before that day, so the user picks the
end of a day and the journal gets the next day's date. The rules follow Beancount: the account's
sub-accounts count, only the check's currency counts, and the check passes when the difference stays
within a tolerance, which is the written `~` amount or else one unit of the last written decimal
place. Whether a check passes when the journal is read is decided by the accounting engine; the
functions here serve the dialog, which must work out the same figure for any day without reading
the journal again.
"""

import datetime as dt
import re
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, localcontext
from itertools import accumulate

from app.domain.ledger import ZERO, Ledger, LedgerError, money

_DIGITS = 50
_TYPED = re.compile(r"(?P<minus>-?)(?P<unsigned>[0-9]+(?:\.(?P<fraction>[0-9]*))?)")

CheckKey = tuple[str, str, date, Decimal, Decimal | None]


@dataclass(frozen=True)
class BalanceCheck:
    """One `balance` line. `calculated` and `difference` are set only when the check fails."""

    id: str
    account: str
    date: date
    amount: Decimal
    currency: str
    tolerance: Decimal | None = None
    calculated: Decimal | None = None
    difference: Decimal | None = None

    @property
    def failed(self) -> bool:
        return self.calculated is not None

    @property
    def end_of(self) -> dt.date:
        """The day whose end is checked; the line is dated the day after."""
        return self.date - timedelta(days=1)

    @property
    def line(self) -> int:
        """The line of the directive, which the id is made from."""
        return int(self.id.rpartition("-")[2])

    @property
    def liability(self) -> bool:
        return self.account.startswith("Liabilities:")

    @property
    def key(self) -> CheckKey:
        """What identifies a check across reads, whatever its line."""
        return (self.account, self.currency, self.date, self.amount, self.tolerance)

    @property
    def shown_difference(self) -> Decimal | None:
        """How far TextMoney is from the written amount, in the terms the user sees."""
        if self.calculated is None:
            return None
        return shown_difference(self.amount, self.calculated, liability=self.liability)


def _counts(account: str, name: str) -> bool:
    return account == name or account.startswith(name + ":")


class RunningBalance:
    """What an account and its sub-accounts hold in one currency, for any day, from one pass."""

    def __init__(self, ledger: Ledger, account: str, currency: str) -> None:
        moves: dict[date, Decimal] = {}
        with localcontext() as context:
            context.prec = _DIGITS
            for transaction in ledger.transactions:
                for posting in transaction.postings:
                    if posting.currency == currency and _counts(posting.account, account):
                        moves[transaction.date] = moves.get(transaction.date, ZERO) + posting.amount
            self._days = sorted(moves)
            self._totals = list(accumulate(moves[day] for day in self._days))

    def before(self, day: date) -> Decimal:
        """The balance at the start of `day`: the same day's transactions are not counted."""
        index = bisect_left(self._days, day)
        return self._totals[index - 1] if index else ZERO


def balance_before(ledger: Ledger, account: str, currency: str, day: date) -> Decimal:
    return RunningBalance(ledger, account, currency).before(day)


def tolerance(amount: Decimal, written: Decimal | None) -> Decimal:
    """How far from `amount` Beancount lets a check be: the written `~`, else one last digit."""
    if written is not None:
        return abs(written)
    exponent = amount.as_tuple().exponent
    if isinstance(exponent, int) and exponent < 0:
        return Decimal(1).scaleb(exponent)
    return ZERO


def passes(amount: Decimal, written_tolerance: Decimal | None, calculated: Decimal) -> bool:
    return abs(calculated - amount) <= tolerance(amount, written_tolerance)


def written_amount(text: str, *, liability: bool, places: int) -> Decimal:
    """The number to write for what the user typed.

    An optional leading minus, then an amount as elsewhere (up to 12 digits and two decimals). A
    liability is typed as a debt, so it is written negated. The number keeps the decimal places the
    user typed, or the currency's (at most two) if that is more.
    """
    typed = _TYPED.fullmatch(text.strip())
    if typed is None:
        raise LedgerError("balance_check_amount")
    try:
        value = money(typed["unsigned"])
    except LedgerError:
        raise LedgerError("balance_check_amount") from None
    below_zero = bool(typed["minus"]) != liability
    value = -value if below_zero and value else value
    return value.quantize(Decimal(1).scaleb(-max(len(typed["fraction"] or ""), min(places, 2))))


def shown_difference(amount: Decimal, calculated: Decimal, *, liability: bool) -> Decimal:
    """Actual minus TextMoney's, as the field shows it: a liability is a debt, owed as positive."""
    return calculated - amount if liability else amount - calculated


def account_checks(ledger: Ledger, account: str) -> tuple[BalanceCheck, ...]:
    """Checks of exactly this account, the newest day first (later lines first within a day)."""
    return tuple(
        sorted(
            (check for check in ledger.balance_checks if check.account == account),
            key=lambda check: (check.date, check.line),
            reverse=True,
        )
    )


def caption_check(checks: tuple[BalanceCheck, ...]) -> BalanceCheck | None:
    """What an account row shows: the latest failing check, else the latest.

    `checks` come from `account_checks`, newest first.
    """
    return next((check for check in checks if check.failed), checks[0] if checks else None)


def failing_checks(ledger: Ledger) -> tuple[BalanceCheck, ...]:
    return tuple(check for check in ledger.balance_checks if check.failed)


def failing_keys(ledger: Ledger) -> set[CheckKey]:
    return {check.key for check in failing_checks(ledger)}


def on_day(
    ledger: Ledger, account: str, currency: str, written_day: date
) -> tuple[BalanceCheck, ...]:
    """The checks of this account and currency written for one day."""
    return tuple(
        check
        for check in ledger.balance_checks
        if check.account == account and check.currency == currency and check.date == written_day
    )
