"""Find journal transactions that may already represent a notification."""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from app.domain.ledger import Ledger, LedgerError, Transaction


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
        if transaction.date != target_date:
            continue
        try:
            cashflow = ledger.cashflow_details(transaction)
        except LedgerError:
            continue
        if cashflow.amount != target_amount or cashflow.account.currency != currency:
            continue
        transaction_time = None
        if transaction.has_time:
            try:
                transaction_time = datetime.fromisoformat(transaction.timestamp).time()
            except ValueError:
                transaction_time = None
        account_matches = (
            cashflow.account.account == target_account if target_account is not None else None
        )
        time_difference = None
        time_matches = None
        if target_time is not None and transaction_time is not None:
            time_difference = abs(
                (transaction_time.hour * 60 + transaction_time.minute)
                - (target_time.hour * 60 + target_time.minute)
            )
            time_matches = time_difference == 0
        matches.append(
            DuplicateMatch(
                transaction,
                cashflow.amount,
                cashflow.account.currency,
                cashflow.account.account,
                transaction_time,
                account_matches,
                time_matches,
                time_difference,
            )
        )

    return tuple(
        sorted(
            matches,
            key=lambda match: (
                match.account_matches is not True,
                match.time_difference_minutes is None,
                match.time_difference_minutes or 0,
                match.transaction.timestamp,
                match.transaction.id,
            ),
        )
    )
