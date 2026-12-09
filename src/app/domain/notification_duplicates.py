"""Find journal transactions that may already represent a notification."""

from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from app.domain.ledger import Ledger, LedgerError, Posting, Transaction


@dataclass(frozen=True)
class DuplicateMatch:
    transaction: Transaction
    amount: Decimal
    currency: str
    account: str
    transaction_time: time | None
    account_matches: bool | None
    time_matches: bool | None
    time_difference_minutes: int | None
    # Entry date minus suggested date.
    days_apart: int = 0
    # Source and destination accounts when the entry is a transfer.
    transfer_accounts: tuple[str, str] | None = None


def _sides(ledger: Ledger, transaction: Transaction) -> tuple[Posting, ...]:
    """Account postings an amount is compared with, outflow as a positive value.

    Fee postings are never added to a side. Entries of any other shape, such as
    those split across categories, have no sides.
    """
    try:
        if transaction.kind == "transfer":
            transfer = ledger.transfer_details(transaction)
            source = replace(transfer.source, amount=-transfer.source.amount)
            return (source, transfer.target)
        cashflow = ledger.cashflow_details(transaction)
    except LedgerError:
        return ()
    return (replace(cashflow.account, amount=cashflow.amount),)


def notification_duplicates(
    ledger: Ledger, draft: dict[str, object] | None
) -> tuple[DuplicateMatch, ...]:
    if draft is None:
        return ()
    raw_date = draft.get("date")
    raw_amount = draft.get("amount")
    raw_currency = draft.get("currency")
    if (
        not isinstance(raw_date, str)
        or not isinstance(raw_amount, str)
        or not isinstance(raw_currency, str)
    ):
        return ()
    try:
        target_date = date.fromisoformat(raw_date)
        target_amount = Decimal(raw_amount)
    except (ValueError, InvalidOperation):
        return ()
    currency = raw_currency.strip().upper()
    if not currency:
        return ()
    account = draft.get("account")
    target_account = account if isinstance(account, str) and account else None
    raw_time = draft.get("time")
    try:
        target_time = (
            time.fromisoformat(raw_time) if isinstance(raw_time, str) and raw_time else None
        )
    except ValueError:
        target_time = None

    matches: list[DuplicateMatch] = []
    for transaction in ledger.transactions:
        days_apart = (transaction.date - target_date).days
        if abs(days_apart) > 1:
            continue
        sides = _sides(ledger, transaction)
        matching = [
            side for side in sides if side.amount == target_amount and side.currency == currency
        ]
        if not matching:
            continue
        # Both sides of a transfer can match; the suggested account decides which is shown.
        side = next((side for side in matching if side.account == target_account), matching[0])
        transaction_time = None
        if transaction.has_time:
            try:
                transaction_time = datetime.fromisoformat(transaction.timestamp).time()
            except ValueError:
                transaction_time = None
        account_matches = side.account == target_account if target_account is not None else None
        time_difference = None
        time_matches = None
        # Clock times on different dates are not comparable.
        if days_apart == 0 and target_time is not None and transaction_time is not None:
            time_difference = abs(
                (transaction_time.hour * 60 + transaction_time.minute)
                - (target_time.hour * 60 + target_time.minute)
            )
            time_matches = time_difference == 0
        matches.append(
            DuplicateMatch(
                transaction,
                side.amount,
                side.currency,
                side.account,
                transaction_time,
                account_matches,
                time_matches,
                time_difference,
                days_apart,
                (sides[0].account, sides[1].account) if len(sides) == 2 else None,
            )
        )

    return tuple(
        sorted(
            matches,
            key=lambda match: (
                match.days_apart != 0,
                match.account_matches is not True,
                match.time_difference_minutes is None,
                match.time_difference_minutes or 0,
                match.transaction.timestamp,
                match.transaction.id,
            ),
        )
    )
