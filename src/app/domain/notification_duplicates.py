"""Find journal transactions that may already represent a notification."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from app.domain.ledger import ZERO, Ledger, LedgerError, Transaction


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


@dataclass(frozen=True)
class _Side:
    """Money moving in or out of one account, with the amounts it is compared with."""

    account: str
    currency: str
    amounts: tuple[Decimal, ...]
    incoming: bool


@dataclass(frozen=True)
class _Target:
    """What the suggestion says moved; ``incoming`` is None when its direction is unknown."""

    account: str | None
    currency: str
    amount: Decimal
    incoming: bool | None


def _sides(ledger: Ledger, transaction: Transaction) -> tuple[_Side, ...]:
    """Account sides an amount is compared with, as positive values.

    A transfer's sending side matches what left the account with or without a fee
    taken from that account, as either can be the amount the transfer was entered
    with. No other side counts a fee. A purchase split across categories has its total
    as the one side. Entries of any other shape, including refunds, have no sides.
    """
    try:
        if transaction.kind == "transfer":
            transfer = ledger.transfer_details(transaction)
            source, target = transfer.source, transfer.target
            fee = transfer.fee if transfer.fee_currency == source.currency else ZERO
            with localcontext() as context:
                context.prec = 50
                sent = (transfer.debited - fee, transfer.debited) if fee else (transfer.debited,)
            return (
                _Side(source.account, source.currency, sent, incoming=False),
                _Side(target.account, target.currency, (target.amount,), incoming=True),
            )
        cashflow = ledger.cashflow_details(transaction)
    except LedgerError:
        return ()
    if cashflow.kind == "reimbursement":
        return ()
    account = cashflow.account
    return (
        _Side(
            account.account,
            account.currency,
            (cashflow.amount,),
            incoming=cashflow.kind == "income",
        ),
    )


def _targets(
    ledger: Ledger,
    draft: dict[str, object],
    account: str | None,
    amount: Decimal,
    currency: str,
) -> tuple[_Target, ...]:
    """Money leaves the account for an expense or transfer and arrives for income.

    A transfer also arrives in its destination, so either notice of one transfer
    finds the other's entry.
    """
    kind = draft.get("kind")
    incoming = {"expense": False, "income": True, "transfer": False}.get(
        kind if isinstance(kind, str) else ""
    )
    targets = [_Target(account, currency, amount, incoming)]
    destination = draft.get("destination")
    if kind != "transfer" or not isinstance(destination, str):
        return tuple(targets)
    received = next((item for item in ledger.accounts if item.id == destination), None)
    if received is None:
        return tuple(targets)
    raw_received = draft.get("destination_amount")
    if isinstance(raw_received, str) and raw_received:
        received_amount = _decimal(raw_received)
        if received_amount is not None and received.single_currency is not None:
            targets.append(_Target(destination, received.single_currency, received_amount, True))
    elif received.allows(currency):
        targets.append(_Target(destination, currency, amount, True))
    return tuple(targets)


def _decimal(text: str) -> Decimal | None:
    """An amount the suggestion states, or None when it cannot be read and so is not compared."""
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _minutes(day: date, clock: time) -> int:
    return day.toordinal() * 24 * 60 + clock.hour * 60 + clock.minute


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
    targets = _targets(ledger, draft, target_account, target_amount, currency)
    # Compared as dates, not differences, as every journal entry passes through here.
    try:
        earliest = target_date - timedelta(days=1)
    except OverflowError:
        earliest = date.min
    try:
        latest = target_date + timedelta(days=1)
    except OverflowError:
        latest = date.max

    matches: list[DuplicateMatch] = []
    for transaction in ledger.transactions:
        # A padding is calculated for a balance check, not a movement a bank reported.
        if transaction.kind == "padding" or not earliest <= transaction.date <= latest:
            continue
        sides = _sides(ledger, transaction)
        pairs = [
            (side, target)
            for side in sides
            for target in targets
            if side.currency == target.currency
            and target.amount in side.amounts
            and target.incoming in (None, side.incoming)
        ]
        if not pairs:
            continue
        # Both sides of a transfer can match; the suggested account decides which is shown.
        side, target = next(
            (pair for pair in pairs if pair[0].account == pair[1].account), pairs[0]
        )
        days_apart = (transaction.date - target_date).days
        transaction_time = None
        if transaction.has_time:
            try:
                transaction_time = datetime.fromisoformat(transaction.timestamp).time()
            except ValueError:
                transaction_time = None
        account_matches = side.account == target.account if target.account is not None else None
        time_difference = None
        time_matches = None
        # Measured across midnight, so 23:58 and 00:03 the next day are five minutes apart.
        if target_time is not None and transaction_time is not None:
            time_difference = abs(
                _minutes(transaction.date, transaction_time) - _minutes(target_date, target_time)
            )
            time_matches = time_difference == 0
        matches.append(
            DuplicateMatch(
                transaction,
                next(amount for amount in side.amounts if amount == target.amount),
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
