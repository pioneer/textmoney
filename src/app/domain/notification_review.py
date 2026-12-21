"""What a reviewed notification still needs before the journal would accept it."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

from app.domain.ledger import (
    BANK_FEES,
    EPOCH,
    ZERO,
    Ledger,
    LedgerError,
    cashflow_amounts,
    currency_code,
    exchange_values,
    lines_remaining,
    money,
)
from app.timekeeping import local_datetime, wall_timestamp


@dataclass(frozen=True)
class ReviewForm:
    """Current form values; ``occurred`` is None when the date is empty or unreadable.

    ``lines`` is None for a single category. Otherwise it holds the split's
    ``(category, amount text)`` pairs in form order, and ``category`` is not used.
    """

    kind: str
    currency: str
    account: str | None
    category: str | None
    amount: str
    destination: str | None
    destination_amount: str
    date_text: str
    occurred: date | None
    time: str
    fee_enabled: bool
    fee: str
    fee_mode: str
    fee_category: str | None
    fee_currency: str | None
    destination_currency: str | None = None
    lines: tuple[tuple[str | None, str], ...] | None = None


@dataclass(frozen=True)
class Gap:
    """A field the journal would refuse, with the translation key explaining why.

    A problem in the split's lines is one gap named ``"lines"``. ``line`` is the
    position of the line at fault and ``part`` its ``"category"`` or ``"amount"``;
    both are None when the lines do not add up.
    """

    name: str
    message: str
    values: Mapping[str, str] = field(default_factory=dict)
    line: int | None = None
    part: str | None = None


_AMOUNT_FIELDS = frozenset({"amount", "destination_amount", "fee"})


@dataclass(frozen=True)
class FieldChange:
    """One form value that applying a rule would replace."""

    name: str
    before: str | None
    after: str | None
    edited: bool


def field_changes(
    current: Mapping[str, str | None],
    proposed: Mapping[str, str | None],
    prefilled: Mapping[str, str | None] | None,
    *,
    names: Sequence[str],
) -> tuple[FieldChange, ...]:
    """List the fields whose proposed value differs, in the order of ``names``.

    A field is marked edited when its current value differs from the ``prefilled``
    one. Blank and missing are the same, and so are equal amounts written differently.
    """

    def same(name: str, first: str | None, second: str | None) -> bool:
        left, right = (first or "").strip(), (second or "").strip()
        if left != right and name in _AMOUNT_FIELDS and left and right:
            try:
                return money(left) == money(right)
            except LedgerError:
                return False  # An unreadable amount is compared as text.
        return left == right

    return tuple(
        FieldChange(
            name,
            current.get(name),
            proposed.get(name),
            prefilled is not None and not same(name, current.get(name), prefilled.get(name)),
        )
        for name in names
        if not same(name, current.get(name), proposed.get(name))
    )


def arrival_time(
    posted: int, occurred: date | None, extracted: str | None, zone: str
) -> str | None:
    """Estimate a missing transaction time from when its notification arrived.

    Offered only when the extracted date is the arrival date in ``zone``;
    otherwise the time stays unknown.
    """
    if extracted is not None or occurred is None:
        return None
    arrived = local_datetime(datetime.fromtimestamp(posted, UTC), zone)
    return arrived.strftime("%H:%M") if arrived.date() == occurred else None


def review_gaps(form: ReviewForm, ledger: Ledger, *, today: date) -> tuple[Gap, ...]:
    """List the first problem of each blocking field, in the order the form shows them.

    Mirrors the journal's refusals for a new transaction. Optional text, and a
    category before the transaction type is chosen, are never listed. A split
    between categories is checked line by line and reported as one ``"lines"`` gap.
    """
    gaps: list[Gap] = []

    def refuse(name: str, message: str, **values: str) -> None:
        gaps.append(Gap(name, message, values))

    day = form.occurred
    if day is not None and not EPOCH <= day <= today:
        day = None
    accounts = {item.id: item for item in ledger.accounts}
    categories = {item.id: item for item in ledger.categories}
    source = accounts.get(form.account or "")
    target = accounts.get(form.destination or "") if form.kind == "transfer" else None
    try:
        currency = currency_code(form.currency)
    except LedgerError:
        currency = None
        refuse("currency", "notification_gap_currency")
    # What the destination receives: the chosen currency, its only one, else the paid one if it
    # takes it. A different one makes the transfer an exchange.
    target_currency = (
        form.destination_currency
        or target.single_currency
        or (currency if currency is not None and target.allows(currency) else None)
        if target is not None
        else None
    )
    exchange = (
        currency is not None
        and source is not None
        and target is not None
        and source.id != target.id
        and target_currency != currency
    )
    if not form.kind:
        refuse("kind", "notification_gap_type")
    amount, problem = _positive(form.amount)
    if problem:
        refuse("amount", problem)

    if source is None or not source.active:
        refuse("account", "notification_gap_account")
    elif currency is not None and not source.allows(currency):
        refuse(
            "account",
            "notification_gap_account_currency",
            account=", ".join(ledger.account_currencies(source.id)),
            currency=currency,
        )
    elif (day is not None and day < source.opened) or source.closed_by(day or today):
        refuse("account", "notification_rule_error_account_date")

    if form.kind in {"expense", "income", "reimbursement"}:
        if form.lines is not None:
            if gap := _line_gaps(form, ledger, amount, day, currency, today):
                gaps.append(gap)
        else:
            root = "Income:" if form.kind == "income" else "Expenses:"
            category = categories.get(form.category or "")
            if (
                category is None
                or not category.id.startswith(root)
                or not ledger.category_active(category.id)
            ):
                refuse("category", "notification_gap_category")
            elif (day is not None and day < category.opened) or category.closed_by(day or today):
                refuse("category", "notification_rule_error_category_date")
            elif currency is not None and not category.allows(currency):
                refuse("category", "error_currency_mismatch")

    received: Decimal | None = None
    if form.kind == "transfer":
        if target is None or not target.active:
            refuse("destination", "notification_gap_account")
        elif source is not None and target.id == source.id:
            refuse("destination", "transfer_accounts")
        elif (day is not None and day < target.opened) or target.closed_by(day or today):
            refuse("destination", "notification_rule_error_account_date")
        elif exchange and target_currency is None:
            refuse("destination", "form_currency_required")
        elif exchange and target is not None and not target.allows(target_currency or ""):
            refuse("destination", "error_currency_mismatch")
        if exchange:
            received, problem = _positive(form.destination_amount)
            if problem:
                refuse("destination_amount", problem)

    if form.occurred is None:
        refuse(
            "date",
            "notification_gap_date_format" if form.date_text.strip() else "notification_gap_date",
        )
    elif day is None:
        refuse("date", "incoming_date")
    if not form.time.strip():
        refuse("time", "notification_gap_time")
    else:
        try:
            wall_timestamp(day or today, form.time)
        except LedgerError:
            refuse("time", "crud_time_invalid")

    if not form.fee_enabled or form.kind not in {"expense", "income", "transfer"}:
        return tuple(gaps)
    try:
        fee = money(form.fee or "0")
    except LedgerError:
        refuse("fee", "error_amount_format")
        return tuple(gaps)
    if not fee:
        return tuple(gaps)

    if amount is not None:
        try:
            if form.kind != "transfer":
                # With lines, the fee is checked by their sum against the total.
                if form.lines is None:
                    cashflow_amounts(amount, fee, form.fee_mode, form.kind)
            elif source is not None and target is not None and exchange:
                if (
                    received is not None
                    and currency is not None
                    and target_currency is not None
                    and form.fee_currency in {currency, target_currency}
                ):
                    exchange_values(
                        amount,
                        received,
                        fee,
                        currency,
                        target_currency,
                        form.fee_currency or "",
                    )
            elif form.fee_mode == "deducted" and fee >= amount:
                raise LedgerError("transfer_amount")
        except LedgerError:
            refuse("fee", "transfer_amount" if form.kind == "transfer" else "commission_amount")

    fee_category = categories.get(form.fee_category or "")
    if fee_category is None:
        # The journal creates the standard bank-fee category on first use.
        if form.fee_category != BANK_FEES:
            refuse("fee_category", "notification_gap_category")
    elif not fee_category.id.startswith("Expenses:") or not ledger.category_active(fee_category.id):
        refuse("fee_category", "notification_gap_category")
    elif (day is not None and day < fee_category.opened) or fee_category.closed_by(day or today):
        refuse("fee_category", "notification_rule_error_category_date")
    if (
        source is not None
        and target is not None
        and exchange
        and target_currency is not None
        and form.fee_currency not in {currency, target_currency}
    ):
        refuse("fee_currency", "exchange_fee_invalid")
    return tuple(gaps)


def _positive(text: str) -> tuple[Decimal | None, str | None]:
    """Parse a required amount into its value or the message refusing it."""
    if not text.strip():
        return None, "notification_gap_amount"
    try:
        value = money(text)
    except LedgerError:
        return None, "error_amount_format"
    return (value, None) if value > ZERO else (None, "notification_gap_amount")


def _line_gaps(
    form: ReviewForm,
    ledger: Ledger,
    total: Decimal | None,
    day: date | None,
    currency: str | None,
    today: date,
) -> Gap | None:
    """The first problem of a split's lines, or None when they are complete.

    A line is checked for its category, then its amount; a repeated category and
    the sum against the total come after every line. An unreadable total is the
    Total field's problem, so the sum is not checked then.
    """
    lines = form.lines or ()
    root = "Income:" if form.kind == "income" else "Expenses:"
    categories = {item.id: item for item in ledger.categories}

    def refuse(index: int | None, part: str | None, message: str, **values: str) -> Gap:
        return Gap("lines", message, values, index, part)

    amounts: list[Decimal] = []
    for index, (identifier, text) in enumerate(lines):
        category = categories.get(identifier or "")
        if (
            category is None
            or not category.id.startswith(root)
            or not ledger.category_active(category.id)
        ):
            return refuse(index, "category", "notification_gap_category")
        if (day is not None and day < category.opened) or category.closed_by(day or today):
            return refuse(index, "category", "notification_rule_error_category_date")
        if currency is not None and not category.allows(currency):
            return refuse(index, "category", "error_currency_mismatch")
        value, problem = _positive(text)
        if value is None:
            return refuse(index, "amount", problem or "notification_gap_amount")
        amounts.append(value)
    seen: set[str] = set()
    for index, (identifier, _) in enumerate(lines):
        if identifier in seen:
            return refuse(index, "category", "split_duplicate")
        seen.add(identifier or "")
    if total is None:
        return None
    fee = ZERO
    if form.fee_enabled and form.kind != "reimbursement":
        try:
            fee = money(form.fee or "0")
        except LedgerError:
            return None  # The fee field reports its own format.
    left = lines_remaining(total, fee, amounts, form.kind)
    if left > ZERO:
        return refuse(None, None, "split_left", amount=str(left))
    if left < ZERO:
        return refuse(None, None, "split_over", amount=str(-left))
    return None
