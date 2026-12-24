"""Explicit monetary movements and bounded price exchanges, not a booking engine."""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from app.domain.balance_checks import BalanceCheck
    from app.domain.budgets import Budget, Price

EPOCH = date(1970, 1, 1)
EQUITY = "Equity:Opening-Balances"
ADJUSTMENTS = "Equity:Balance-Adjustments"
BANK_FEES = "Expenses:Bank-Fees"
ZERO = Decimal("0")
MAX_AMOUNT = Decimal("999999999999.99")
AMOUNT_DIGITS_REASON = "Amounts must be within 12 integer digits."
CLOSED_REASON = "Transaction is dated after its account/category was closed."
UNUSED_PAD_REASON = "This pad adds nothing: no later balance check of its account needs it."
CURRENCY_NOT_ALLOWED = "This account or category does not take this currency."
CURRENCY_REQUIRED = "form_currency_required"
# `beancount.core.amount.CURRENCY_RE`, written for a full match: no length limit.
CURRENCY_SYNTAX = re.compile(
    r"[A-Z](?:[A-Z0-9'._-]*[A-Z0-9])?|/[A-Z0-9'._-]*[A-Z](?:[A-Z0-9'._-]*[A-Z0-9])?"
)
CURRENCY_REASON = "Currency must be a Beancount currency code, such as EUR, VT or BRK.B."


class LedgerError(Exception):
    """Actionable validation message for the user, never for journal-content logging."""


class JournalRefused(LedgerError):
    """The journal's text cannot be opened; `line` counts from 1, or is None when unknown.

    In a journal of several files `file` names the one at fault and `line` is that file's line.
    `values` fill in the message of a `reason` that is a message key.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        line: int | None = None,
        column: int | None = None,
        file: str | None = None,
        values: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.line = line
        self.column = column
        self.file = file
        self.values = dict(values or {})


class KeyedError(LedgerError):
    """A refusal shown from its message key; `values` may name files, so they are never logged."""

    def __init__(self, key: str, **values: object) -> None:
        super().__init__(key)
        self.key = key
        self.values = values


def money(text: str) -> Decimal:
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", text.strip()):
        raise LedgerError("Amount must be a nonnegative decimal with at most 2 fractional digits.")
    try:
        return checked_amount(Decimal(text.strip()))
    except InvalidOperation as exc:
        raise LedgerError("Invalid monetary amount.") from exc


def checked_amount(value: Decimal) -> Decimal:
    if not value.is_finite() or abs(value) > MAX_AMOUNT or value != value.quantize(Decimal(".01")):
        raise LedgerError(
            "Amounts must be finite, within 12 integer digits, and have at most 2 decimals."
        )
    return value


def journal_amount(value: Decimal) -> Decimal:
    """An amount read from a journal: finite, below 10**12, with any number of decimals.

    Forms keep `checked_amount`, which also holds an amount to whole cents.
    """
    if not value.is_finite() or abs(value) >= Decimal(10) ** 12:
        raise LedgerError(AMOUNT_DIGITS_REASON)
    return value


def beyond_cents(value: Decimal) -> bool:
    """Whether an amount is written with more than two decimals, such as `0.125` or `1.500`.

    Such an amount is shown in full and never rewritten, so what holds one has no editor.
    """
    exponent = value.as_tuple().exponent
    return isinstance(exponent, int) and exponent < -2


def same_exchange_value(stated: Decimal, left_out: Decimal) -> bool:
    """Whether two sides of an exchange agree, allowing for Beancount's own rounding.

    Beancount works a left-out amount out in 28 significant digits, so `-39151 USD @@ 490.56 UAH`
    with the UAH posting left out gives `490.5599999999999999999999998`. The two agree when they
    differ by no more than the last few of those digits, which is far below any amount a person
    writes; a real difference stays a refusal.
    """
    if stated == left_out:
        return True
    if not (stated.is_finite() and left_out.is_finite()):
        return False
    return only_rounding(stated - left_out, max(abs(stated), abs(left_out)))


def only_rounding(difference: Decimal, size: Decimal) -> bool:
    """Whether a difference is only the rounding of the last few of 28 digits at that size."""
    if not difference:
        return True
    if not (difference.is_finite() and size.is_finite()) or not size:
        return False
    return abs(difference) <= Decimal(10) ** (size.adjusted() - 25)


def account_path(identifier: str, root: str) -> str:
    identifier = identifier.strip()
    if identifier.startswith(f"{root}:"):
        identifier = identifier[len(root) + 1 :]
    if not re.fullmatch(r"[A-Z][A-Za-z0-9-]*(?::[A-Z][A-Za-z0-9-]*)*", identifier):
        raise LedgerError(
            "Technical ID needs colon-separated segments starting with A-Z, "
            "e.g. Cash or Food:Groceries."
        )
    return f"{root}:{identifier}"


def display_name(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 120 or any(ord(c) < 32 for c in value):
        raise LedgerError("Display name/payee must be 1-120 characters without control characters.")
    return value


def description_text(value: str) -> str:
    value = value.replace("\r\n", "\n")
    if len(value) > 500 or any(ord(char) < 32 and char != "\n" for char in value):
        raise LedgerError("crud_description")
    return value


def currency_code(value: str) -> str:
    """A three-letter code: the rule of notifications, first-run setup and the established reader.

    The engine reader, the forms and the domain use `journal_currency` instead.
    """
    value = value.strip().upper()
    if not re.fullmatch("[A-Z]{3}", value):
        raise LedgerError("Currency must be a three-letter uppercase code, e.g. UAH, USD or EUR.")
    return value


def journal_currency(value: str) -> str:
    """A currency code as Beancount and the engine read it, such as `EUR`, `VT` or `BRK.B`.

    Forms and the engine reader use this rule; `currency_code` stays the three-letter rule of
    notifications, first-run setup and the established reader.
    """
    value = value.strip().upper()
    if not CURRENCY_SYNTAX.fullmatch(value):
        raise LedgerError(CURRENCY_REASON)
    return value


def posting_currency(account: "Account", currency: str | None) -> str:
    """The currency a builder posts to ``account``: the one asked for, else its only one."""
    if currency is not None:
        return journal_currency(currency)
    single = account.single_currency
    if single is None:
        raise LedgerError(CURRENCY_REQUIRED)
    return single


def exchange_values(
    debited: Decimal,
    credited: Decimal,
    fee: Decimal,
    source_currency: str,
    target_currency: str,
    fee_currency: str,
) -> tuple[Decimal, Decimal, Decimal]:
    for value in (debited, credited, fee):
        checked_amount(value)
    if source_currency == target_currency or fee_currency not in {source_currency, target_currency}:
        raise LedgerError("exchange_fee_invalid")
    with localcontext() as context:
        context.prec = 50
        principal = debited - (fee if fee_currency == source_currency else ZERO)
        gross = credited + (fee if fee_currency == target_currency else ZERO)
        if debited <= ZERO or credited <= ZERO or fee < ZERO or principal <= ZERO:
            raise LedgerError("transfer_amount")
        checked_amount(principal)
        checked_amount(gross)
        return principal, gross, gross / principal


@dataclass(frozen=True)
class Account:
    """``currencies`` is what the `open` line declares; empty means any currency."""

    id: str
    name: str
    currencies: tuple[str, ...]
    opened: date
    active: bool = True
    closed: date | None = None

    @property
    def liability(self) -> bool:
        return self.id.startswith("Liabilities:")

    @property
    def single_currency(self) -> str | None:
        """The one declared currency; ``None`` when it declares none or several."""
        return self.currencies[0] if len(self.currencies) == 1 else None

    def allows(self, currency: str) -> bool:
        return not self.currencies or currency in self.currencies

    def closed_by(self, day: date) -> bool:
        """Whether a `close` bars this account on `day`; the closing day itself is still open."""
        return self.closed is not None and day > self.closed

    def usable(self, day: date) -> bool:
        return self.active and not self.closed_by(day)


@dataclass(frozen=True)
class Category:
    """``currencies`` limits what may be posted to it; empty means any currency."""

    id: str
    name: str
    opened: date
    active: bool = True
    closed: date | None = None
    currencies: tuple[str, ...] = ()

    def closed_by(self, day: date) -> bool:
        return self.closed is not None and day > self.closed

    def allows(self, currency: str) -> bool:
        return not self.currencies or currency in self.currencies


@dataclass(frozen=True)
class EquityAccount:
    """An `Equity:` account other than the two TextMoney writes to; read-only in the app."""

    id: str
    name: str
    opened: date
    currencies: tuple[str, ...] = ()
    closed: date | None = None

    def allows(self, currency: str) -> bool:
        return not self.currencies or currency in self.currencies

    def closed_by(self, day: date) -> bool:
        return self.closed is not None and day > self.closed


@dataclass(frozen=True)
class Posting:
    account: str
    amount: Decimal
    currency: str
    total_price: Decimal | None = None
    price_currency: str | None = None
    unit_price: Decimal | None = None

    @property
    def has_price(self) -> bool:
        return self.total_price is not None or self.unit_price is not None


def fee_category_in_branches(identifier: str, branches: tuple[str, ...]) -> bool:
    return any(identifier == branch or identifier.startswith(branch + ":") for branch in branches)


@dataclass(frozen=True)
class FeeRule:
    """Which expense category counts as a fee when reading a purchase back.

    While the fee branches are not narrowed, every expense category is eligible, so
    only the default fee category counts; without a default no posting is a fee.
    """

    branches: tuple[str, ...] = ("Expenses",)
    default: str | None = BANK_FEES

    def is_fee(self, category: str) -> bool:
        if "Expenses" in self.branches:
            return self.default is not None and category == self.default
        return fee_category_in_branches(category, self.branches)


DEFAULT_FEE_RULE = FeeRule()


@dataclass(frozen=True)
class ExpenseLine:
    """One category line of a split entry, as an unsigned amount; also income and refunds."""

    category: str
    amount: Decimal


@dataclass(frozen=True)
class CashflowDetails:
    account: Posting
    lines: tuple[Posting, ...]
    commission: Posting | None
    kind: str

    @property
    def category(self) -> Posting:
        """First category line with a value; zero lines only retain annotations."""
        return next((line for line in self.lines if line.amount != ZERO), self.lines[0])

    @property
    def visible_lines(self) -> tuple[Posting, ...]:
        return tuple(line for line in self.lines if line.amount != ZERO)

    @property
    def amount(self) -> Decimal:
        if self.kind != "expense":
            return self.account.amount
        with localcontext() as context:
            context.prec = 50
            return sum((line.amount for line in self.lines), ZERO)

    @property
    def fee(self) -> Decimal:
        return self.commission.amount if self.commission else ZERO

    @property
    def fee_category(self) -> str:
        return self.commission.account if self.commission else BANK_FEES

    @property
    def fee_currency(self) -> str:
        return self.account.currency


def lines_remaining(
    total: Decimal, fee: Decimal, amounts: Iterable[Decimal], kind: str = "expense"
) -> Decimal:
    """Part of what the category lines must cover that none covers yet.

    An expense total includes its fee, so the lines add up to ``total - fee``. An income
    total is what arrives after the fee was taken off, so they add up to ``total + fee``.
    A refund has no fee: its lines add up to the total that arrives.
    """
    with localcontext() as context:
        context.prec = 50
        return (total + fee if kind == "income" else total - fee) - sum(amounts, ZERO)


@dataclass(frozen=True)
class LinePlan:
    """How form lines map to the category lines already in a journal entry.

    ``reuse[i]`` is the index of the old line the i-th form line takes over, or
    ``None`` for a new posting. ``removed`` lists the old lines nothing took over.
    """

    reuse: tuple[int | None, ...]
    removed: tuple[int, ...]


def reconcile_lines(old: Sequence[str], new: Sequence[str]) -> LinePlan:
    """Pair old and new category lines, same category first, then by position."""
    reuse: list[int | None] = [None] * len(new)
    free = list(range(len(old)))
    for position, category in enumerate(new):
        match = next((index for index in free if old[index] == category), None)
        if match is not None:
            reuse[position] = match
            free.remove(match)
    for position, taken in enumerate(reuse):
        if taken is None and free:
            reuse[position] = free.pop(0)
    return LinePlan(tuple(reuse), tuple(free))


def cashflow_amounts(
    amount: Decimal, fee: Decimal, mode: str, kind: str
) -> tuple[Decimal, Decimal]:
    """Return category principal and absolute account movement, excluding/including fees."""
    checked_amount(amount)
    checked_amount(fee)
    if kind not in {"expense", "income"} or mode not in {"added", "deducted"} or fee < ZERO:
        raise LedgerError("commission_amount")
    with localcontext() as context:
        context.prec = 50
        if kind == "expense":
            principal = amount - fee if mode == "deducted" else amount
            movement = principal + fee
        else:
            principal = amount + fee if mode == "added" else amount
            movement = principal - fee
    if principal <= ZERO or movement <= ZERO:
        raise LedgerError("commission_amount")
    return checked_amount(principal), checked_amount(movement)


def draft_movements(
    kind: str,
    source: str,
    amount: Decimal,
    *,
    fee: Decimal = ZERO,
    fee_mode: str = "added",
    destination: str | None = None,
    destination_amount: Decimal | None = None,
    currencies: tuple[str, str, str] | None = None,
) -> dict[str, Decimal]:
    """Account balance changes a form draft would post, mirroring the Ledger builders.

    ``currencies`` is ``(source, destination, fee)`` and marks an exchange transfer.
    """
    checked_amount(amount)
    checked_amount(fee)
    if amount <= ZERO or fee < ZERO:
        raise LedgerError("transfer_amount")
    if kind == "expense":
        return {source: -cashflow_amounts(amount, fee, fee_mode, kind)[1]}
    if kind == "income":
        return {source: cashflow_amounts(amount, fee, fee_mode, kind)[1]}
    if kind in {"reimbursement", "adjustment"}:
        if fee:
            raise LedgerError("commission_amount")
        return {source: amount}
    if kind != "transfer" or destination is None or destination == source:
        raise LedgerError("transfer_accounts")
    if currencies is not None:
        if destination_amount is None:
            raise LedgerError("transfer_amount")
        exchange_values(amount, destination_amount, fee, *currencies)
        return {source: -amount, destination: destination_amount}
    if fee_mode not in {"added", "deducted"} or (fee_mode == "deducted" and fee >= amount):
        raise LedgerError("transfer_amount")
    debit = amount + fee if fee_mode == "added" else amount
    credit = amount - fee if fee_mode == "deducted" else amount
    return {source: -checked_amount(debit), destination: checked_amount(credit)}


@dataclass(frozen=True)
class TransferDetails:
    source: Posting
    target: Posting
    fee: Decimal
    fee_category: str
    fee_currency: str
    mode: str
    debited: Decimal

    @property
    def exchange(self) -> bool:
        return self.source.currency != self.target.currency

    @property
    def converted(self) -> Decimal:
        return -self.source.amount

    @property
    def received_principal(self) -> Decimal:
        if self.source.total_price is not None:
            return self.source.total_price
        if self.source.unit_price is not None:
            with localcontext() as context:
                context.prec = 50
                return -self.source.amount * self.source.unit_price
        return self.target.amount

    @property
    def rate(self) -> Decimal:
        with localcontext() as context:
            context.prec = 50
            return self.received_principal / self.converted


@dataclass(frozen=True)
class Padding:
    """Where a calculated `pad` transaction comes from; lines count from 1."""

    pad_line: int
    balance_line: int
    balance_date: date
    expected: Decimal


@dataclass(frozen=True)
class Transaction:
    id: str
    date: date
    timestamp: str
    payee: str
    narration: str
    postings: tuple[Posting, ...]
    kind: str
    related_expense: str | None = None
    fee_mode: str = "added"
    links: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    has_time: bool = False
    padding: Padding | None = None


@dataclass(frozen=True)
class OrdinaryTransactionDraft:
    kind: Literal["expense", "income"]
    account: str
    category: str
    amount: str
    occurred: str
    timestamp: str
    payee: str = ""
    description: str = ""


@dataclass(frozen=True)
class OrdinaryBatchRowError:
    row: int
    message: str


class OrdinaryBatchValidationError(LedgerError):
    def __init__(self, errors: tuple[OrdinaryBatchRowError, ...]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"Row {error.row}: {error.message}" for error in errors))


@dataclass(frozen=True)
class Ledger:
    accounts: tuple[Account, ...] = ()
    categories: tuple[Category, ...] = ()
    transactions: tuple[Transaction, ...] = ()
    equity_opened: date | None = None
    operating_currencies: tuple[str, ...] = ()
    adjustments_opened: date | None = None
    default_fee_category: str = BANK_FEES
    budgets: tuple["Budget", ...] = ()
    prices: tuple["Price", ...] = ()
    currency_precisions: tuple[tuple[str, int], ...] = ()
    budget_locale: str | None = None
    fiscal_year_end: str = "12-31"
    invert_income: bool = False
    balance_checks: tuple["BalanceCheck", ...] = ()
    equity_accounts: tuple[EquityAccount, ...] = ()
    reserved_currencies: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # Set only by the established reader. It keeps that reader refusing amounts beyond cents and
    # transactions after today in `balances`, in today's order and wording. It goes away with that
    # reader (#136). It is a way of reading, not content: it is left out of comparing and printing.
    mvp_limits: bool = field(default=False, compare=False, repr=False)

    def equity_allows(self, identifier: str, currency: str) -> bool:
        """Whether an equity account takes `currency`; only a declared list can refuse one."""
        if identifier in (EQUITY, ADJUSTMENTS):
            declared = dict(self.reserved_currencies).get(identifier, ())
            return not declared or currency in declared
        other = next((a for a in self.equity_accounts if a.id == identifier), None)
        return other is None or other.allows(currency)

    @cached_property
    def transactions_by_id(self) -> Mapping[str, Transaction]:
        """Built once per ledger; every change produces a new ledger."""
        index: dict[str, Transaction] = {}
        for transaction in self.transactions:
            index.setdefault(transaction.id, transaction)
        return MappingProxyType(index)

    def period_totals(
        self,
        start: date,
        end: date,
        *,
        transactions: Iterable[Transaction] | None = None,
        postings: Callable[[Posting], bool] | None = None,
    ) -> dict[str, dict[str, Decimal]]:
        """Inclusive accounting-date totals; income positive, reimbursements net expenses.

        `postings` keeps only the postings it accepts, so a filtered list totals the
        parts it shows rather than whole payments.
        """
        if end < start:
            raise LedgerError("incoming_period")
        result: dict[str, dict[str, Decimal]] = {"income": {}, "expenses": {}}
        with localcontext() as context:
            context.prec = 50
            for transaction in self.transactions if transactions is None else transactions:
                if start <= transaction.date <= end:
                    for posting in transaction.postings:
                        if postings is not None and not postings(posting):
                            continue
                        group = (
                            "income"
                            if posting.account.startswith("Income:")
                            else "expenses"
                            if posting.account.startswith("Expenses:")
                            else None
                        )
                        if group:
                            values = result[group]
                            value = -posting.amount if group == "income" else posting.amount
                            values[posting.currency] = values.get(posting.currency, ZERO) + value
        return result

    def category_active(self, identifier: str) -> bool:
        return any(c.id == identifier for c in self.categories) and all(
            c.active
            for c in self.categories
            if identifier == c.id or identifier.startswith(c.id + ":")
        )

    def category_usable(self, identifier: str, day: date) -> bool:
        """Active, and not itself closed before `day`; a parent's `close` is not inherited."""
        return self.category_active(identifier) and not any(
            c.closed_by(day) for c in self.categories if c.id == identifier
        )

    @cached_property
    def _posted_currencies(self) -> Mapping[str, tuple[str, ...]]:
        """Currencies of each account's postings, in the order the transactions first use them."""
        seen: dict[str, dict[str, None]] = {}
        for transaction in self.transactions:
            for posting in transaction.postings:
                seen.setdefault(posting.account, {})[posting.currency] = None
        return MappingProxyType({account: tuple(found) for account, found in seen.items()})

    def account_currencies(self, identifier: str) -> tuple[str, ...]:
        """What an account holds: its declared currencies, else those its postings use."""
        account = next((a for a in self.accounts if a.id == identifier), None)
        if account is not None and account.currencies:
            return account.currencies
        return self._posted_currencies.get(identifier, ())

    def known_currencies(self) -> tuple[str, ...]:
        """Operating currencies first, then every other one the journal names, alphabetically."""
        found = {currency for account in self.accounts for currency in account.currencies}
        found.update(currency for category in self.categories for currency in category.currencies)
        found.update(currency for held in self._posted_currencies.values() for currency in held)
        return tuple(
            dict.fromkeys(
                (*self.operating_currencies, *sorted(found - set(self.operating_currencies)))
            )
        )

    def currency_choices(
        self, account: str, categories: Iterable[str] = ()
    ) -> tuple[str, ...] | None:
        """Currencies the account and the categories all take; ``None`` when none limits them."""
        declared = {item.id: item.currencies for item in (*self.accounts, *self.categories)}
        declared.update(self.reserved_currencies)
        lists = [
            declared[identifier]
            for identifier in (account, *categories)
            if declared.get(identifier)
        ]
        if not lists:
            return None
        return tuple(c for c in lists[0] if all(c in other for other in lists[1:]))

    def balances(
        self, *, today: date | None = None, negative_assets: set[str] | None = None
    ) -> dict[str, dict[str, Decimal]]:
        """Each account's balance per currency, which are never added together, on `today`.

        A transaction dated later is checked like any other but not counted.
        """
        balances: dict[str, dict[str, Decimal]] = {
            account.id: {currency: ZERO for currency in self.account_currencies(account.id)}
            for account in self.accounts
        }
        accounts = {account.id: account for account in self.accounts}
        categories = {category.id: category for category in self.categories}
        equity = {item.id: item for item in self.equity_accounts}
        declared = set(accounts) | set(categories) | set(equity)
        if self.equity_opened is not None:
            declared.add(EQUITY)
        if self.adjustments_opened is not None:
            declared.add(ADJUSTMENTS)
        ids: set[str] = set()
        day = today or date.today()
        with localcontext() as context:
            context.prec = 50
            for transaction in sorted(
                self.transactions,
                key=lambda t: (t.date, datetime.fromisoformat(t.timestamp).time()),
            ):
                if self.mvp_limits and transaction.date > day:
                    raise LedgerError("Future-dated transactions are not supported in MVP 0.1.")
                counted = transaction.date <= day
                if transaction.id in ids:
                    raise LedgerError(
                        "Duplicate transaction ID. Journal unchanged; "
                        "resolve duplicates externally."
                    )
                ids.add(transaction.id)
                if len(transaction.postings) < 2:
                    raise LedgerError("Transaction needs at least two explicit postings.")
                totals: dict[str, Decimal] = {}
                sizes: dict[str, Decimal] = {}
                for posting in transaction.postings:
                    if self.mvp_limits:
                        checked_amount(posting.amount)
                    else:
                        journal_amount(posting.amount)
                    if posting.account not in declared:
                        raise LedgerError(
                            "Posting references an undeclared account. Create accounts explicitly."
                        )
                    item = (
                        accounts.get(posting.account)
                        or categories.get(posting.account)
                        or equity.get(posting.account)
                    )
                    opened = (
                        item.opened
                        if item is not None
                        else self.adjustments_opened
                        if posting.account == ADJUSTMENTS
                        else self.equity_opened
                    )
                    if opened is None or transaction.date < opened:
                        raise LedgerError("Transaction predates its account/category declaration.")
                    if item is not None and item.closed_by(transaction.date):
                        raise LedgerError(CLOSED_REASON)
                    if item is not None and not item.allows(posting.currency):
                        raise LedgerError(CURRENCY_NOT_ALLOWED)
                    if item is None and not self.equity_allows(posting.account, posting.currency):
                        raise LedgerError(CURRENCY_NOT_ALLOWED)
                    weight, currency = posting.amount, posting.currency
                    if posting.total_price is not None or posting.unit_price is not None:
                        if posting.total_price is not None and posting.unit_price is not None:
                            raise LedgerError("exchange_invalid")
                        price = (
                            posting.total_price
                            if posting.total_price is not None
                            else posting.unit_price
                        )
                        assert price is not None
                        if not price.is_finite() or price <= ZERO or price > MAX_AMOUNT:
                            raise LedgerError("exchange_invalid")
                        if (
                            posting.amount == ZERO
                            or posting.price_currency is None
                            or posting.price_currency == posting.currency
                        ):
                            raise LedgerError("exchange_invalid")
                        currency = journal_currency(posting.price_currency)
                        if posting.total_price is not None:
                            weight = (
                                posting.total_price
                                if posting.amount > ZERO
                                else -posting.total_price
                            )
                        else:
                            with localcontext() as context:
                                context.prec = 50
                                weight = posting.amount * price
                    elif posting.price_currency is not None:
                        raise LedgerError("exchange_invalid")
                    totals[currency] = totals.get(currency, ZERO) + weight
                    sizes[currency] = max(sizes.get(currency, ZERO), abs(weight))
                    if counted and posting.account in accounts:
                        held = balances[posting.account]
                        held[posting.currency] = held.get(posting.currency, ZERO) + posting.amount
                exchanged = any(p.has_price for p in transaction.postings)
                if exchanged:
                    self.transfer_details(transaction)
                if any(
                    total != ZERO and not (exchanged and only_rounding(total, sizes[currency]))
                    for currency, total in totals.items()
                ) or (len(totals) != 1 and not exchanged):
                    raise LedgerError(
                        "Unbalanced or multi-currency transaction. No journal changes allowed."
                    )
                if counted and negative_assets is not None:
                    negative_assets.update(
                        identifier
                        for identifier, held in balances.items()
                        if any(value < ZERO for value in held.values())
                        and not accounts[identifier].liability
                    )
        return balances

    def balance_warnings(self, *, today: date | None = None) -> set[str]:
        negative: set[str] = set()
        self.balances(today=today, negative_assets=negative)
        return negative

    def cashflow_details(
        self, transaction: Transaction, fees: FeeRule = DEFAULT_FEE_RULE
    ) -> CashflowDetails:
        postings = transaction.postings
        accounts = {a.id for a in self.accounts}
        ordinary = [p for p in postings if p.account in accounts]
        with localcontext() as context:
            context.prec = 50
            total = sum((p.amount for p in postings), ZERO)
        if (
            len(postings) < 2
            or len(ordinary) != 1
            or ordinary[0].amount == ZERO
            or any(p.has_price for p in postings)
            or len({p.currency for p in postings}) != 1
            or total != ZERO
        ):
            raise LedgerError("crud_transaction_readonly")
        account = ordinary[0]
        others = [p for p in postings if p is not account]
        if account.amount < ZERO:
            return self._expense_details(account, others, fees)
        if all(p.account.startswith("Expenses:") for p in others):
            return self._reimbursement_details(account, others)
        return self._income_details(account, others)

    @staticmethod
    def _income_details(account: Posting, others: list[Posting]) -> CashflowDetails:
        """Income lines are the ``Income:`` postings; the one ``Expenses:`` posting is the fee.

        Zero lines only retain annotations. Anything else, such as a negative expense
        next to income lines, is not an income.
        """
        fees = [p for p in others if p.account.startswith("Expenses:")]
        lines = [p for p in others if p.account.startswith("Income:")]
        if (
            len(fees) > 1
            or any(p.amount < ZERO for p in fees)
            or len(fees) + len(lines) != len(others)
            or any(p.amount > ZERO for p in lines)
            or not any(p.amount < ZERO for p in lines)
        ):
            raise LedgerError("crud_transaction_readonly")
        return CashflowDetails(account, tuple(lines), fees[0] if fees else None, "income")

    @staticmethod
    def _reimbursement_details(account: Posting, others: list[Posting]) -> CashflowDetails:
        """A refund: only ``Expenses:`` postings, each zero or negative, at least one negative.

        Zero lines only retain annotations. A positive expense posting would be a fee, and
        refunds take none, so such an entry stays read-only.
        """
        if any(p.amount > ZERO for p in others) or not any(p.amount < ZERO for p in others):
            raise LedgerError("crud_transaction_readonly")
        return CashflowDetails(account, tuple(others), None, "reimbursement")

    @staticmethod
    def _expense_details(account: Posting, others: list[Posting], fees: FeeRule) -> CashflowDetails:
        """The last expense posting is the fee when it is a fee category and another line pays."""
        if any(not p.account.startswith("Expenses:") or p.amount < ZERO for p in others):
            raise LedgerError("crud_transaction_readonly")
        fee = others[-1] if fees.is_fee(others[-1].account) else None
        lines = [p for p in others if p is not fee]
        if fee is not None and not any(p.amount > ZERO for p in lines):
            fee, lines = None, others
        if not any(p.amount > ZERO for p in lines):
            raise LedgerError("crud_transaction_readonly")
        return CashflowDetails(account, tuple(lines), fee, "expense")

    def transfer_details(self, transaction: Transaction) -> TransferDetails:
        accounts = {a.id for a in self.accounts}
        prices = [p for p in transaction.postings if p.has_price]
        sources = [
            p
            for p in transaction.postings
            if p.account in accounts
            and p.amount < ZERO
            and (not prices or prices[0].amount > ZERO or p in prices)
        ]
        targets = [p for p in transaction.postings if p.account in accounts and p.amount > ZERO]
        fees = [
            p
            for p in transaction.postings
            if p.account.startswith("Expenses:") and p.amount >= ZERO
        ]
        if len(sources) != 1 or len(targets) != 1 or len(fees) > 1:
            raise LedgerError("crud_transaction_readonly")
        source, target = sources[0], targets[0]
        fee = fees[0].amount if fees else ZERO
        fee_currency = fees[0].currency if fees else source.currency
        extra = [p for p in transaction.postings if p not in (source, target, *fees)]
        if source.account == target.account:
            raise LedgerError("crud_transaction_readonly")
        if prices:
            if len(prices) != 1:
                raise LedgerError("exchange_invalid")
            if prices[0] == source:
                if (
                    source.currency == target.currency
                    or source.price_currency != target.currency
                    or fee_currency not in {source.currency, target.currency}
                    or (fees and fees[0].has_price)
                    or len(extra) > 1
                ):
                    raise LedgerError("exchange_invalid")
                source_fee = fee if fee_currency == source.currency else ZERO
                if extra:
                    debit = extra[0]
                    if (
                        debit.account != source.account
                        or debit.currency != source.currency
                        or debit.amount != -source_fee
                        or debit.has_price
                    ):
                        raise LedgerError("exchange_invalid")
                elif source_fee:
                    raise LedgerError("exchange_invalid")
                if source.total_price is not None:
                    exchange_value = source.total_price
                elif source.unit_price is not None:
                    with localcontext() as context:
                        context.prec = 50
                        exchange_value = -source.amount * source.unit_price
                else:
                    exchange_value = ZERO
                if not same_exchange_value(
                    exchange_value,
                    target.amount + (fee if fee_currency == target.currency else ZERO),
                ):
                    raise LedgerError("exchange_invalid")
            elif prices[0] == target and target.unit_price is not None:
                if (
                    target.price_currency != source.currency
                    or source.currency == target.currency
                    or fees
                    or extra
                ):
                    raise LedgerError("exchange_invalid")
                with localcontext() as context:
                    context.prec = 50
                    exchange_value = target.amount * target.unit_price
                if not same_exchange_value(exchange_value, -source.amount):
                    raise LedgerError("exchange_invalid")
            else:
                raise LedgerError("exchange_invalid")
        elif (
            len(extra) > 1
            or any(
                p.account != source.account
                or p.amount != ZERO
                or p.currency != source.currency
                or p.has_price
                for p in extra
            )
            or source.currency != target.currency
            or fee_currency != source.currency
        ):
            raise LedgerError("crud_transaction_readonly")
        return TransferDetails(
            source,
            target,
            fee,
            fees[0].account if fees else BANK_FEES,
            fee_currency,
            "added",
            -source.amount + (fee if prices and fee_currency == source.currency else ZERO),
        )

    def transfer(
        self,
        source: str,
        destination: str,
        amount: Decimal,
        fee: Decimal,
        fee_category: str,
        fee_mode: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        *,
        today: date | None = None,
        destination_amount: Decimal | None = None,
        fee_currency: str | None = None,
        currency: str | None = None,
        destination_currency: str | None = None,
    ) -> Transaction:
        """A transfer; each side takes the account's only currency unless one is given.

        Without ``destination_currency`` the destination receives the source currency when it
        takes it, else its own only currency.
        """
        accounts = {a.id: a for a in self.accounts}
        if source == destination or source not in accounts or destination not in accounts:
            raise LedgerError("transfer_accounts")
        if not accounts[source].active or not accounts[destination].active:
            raise LedgerError("crud_inactive")
        currency = posting_currency(accounts[source], currency)
        target_currency = (
            currency
            if destination_currency is None and accounts[destination].allows(currency)
            else posting_currency(accounts[destination], destination_currency)
        )
        exchange = currency != target_currency
        if exchange != (destination_amount is not None):
            raise LedgerError("transfer_currency")
        checked_amount(amount)
        checked_amount(fee)
        if amount <= ZERO or fee < ZERO or (not exchange and fee_mode not in {"added", "deducted"}):
            raise LedgerError("transfer_amount")
        if not exchange and fee_mode == "deducted" and fee >= amount:
            raise LedgerError("transfer_amount")
        if fee and (
            not fee_category.startswith("Expenses:") or not self.category_active(fee_category)
        ):
            raise LedgerError("incoming_category")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("incoming_date")
        if exchange:
            assert destination_amount is not None
            if fee_currency is None and not fee:
                fee_currency = currency
            if fee_currency is None:
                raise LedgerError("exchange_fee_invalid")
            principal, gross, _ = exchange_values(
                amount,
                destination_amount,
                fee,
                currency,
                target_currency,
                fee_currency,
            )
            postings = (
                Posting(
                    source,
                    -checked_amount(principal),
                    currency,
                    checked_amount(gross),
                    target_currency,
                ),
                Posting(destination, destination_amount, target_currency),
                *((Posting(fee_category, fee, fee_currency),) if fee else ()),
                *((Posting(source, -fee, currency),) if fee and fee_currency == currency else ()),
            )
        else:
            if fee_currency is not None and fee_currency != currency:
                raise LedgerError("exchange_fee_invalid")
            debit = amount + fee if fee_mode == "added" else amount
            credit = amount - fee if fee_mode == "deducted" else amount
            postings = (
                Posting(source, -checked_amount(debit), currency),
                Posting(destination, checked_amount(credit), currency),
                *((Posting(fee_category, fee, currency),) if fee else ()),
            )
        transaction = Transaction(
            transaction_id,
            occurred,
            datetime.combine(
                occurred, timestamp.time().replace(tzinfo=None, microsecond=0)
            ).isoformat(),
            "",
            "",
            postings,
            "transfer",
        )
        replace(self, transactions=(*self.transactions, transaction)).balances(today=today)
        return transaction

    def expense(
        self,
        account_id: str,
        category_id: str,
        amount: Decimal,
        payee: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        *,
        today: date | None = None,
        fee: Decimal = ZERO,
        fee_category: str = BANK_FEES,
        fee_mode: str = "added",
        currency: str | None = None,
    ) -> Transaction:
        accounts = {account.id: account for account in self.accounts}
        if account_id not in accounts or category_id not in {
            c.id for c in self.categories if c.id.startswith("Expenses:")
        }:
            raise LedgerError("Choose an explicitly created account and category.")
        if not accounts[account_id].active or not self.category_active(category_id):
            raise LedgerError("crud_inactive")
        checked_amount(amount)
        if amount <= ZERO:
            raise LedgerError("Expense amount must be greater than zero.")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("Expense date must be between 1970-01-01 and today.")
        principal, _ = cashflow_amounts(amount, fee, fee_mode, "expense")
        return self.expense_lines(
            account_id,
            (ExpenseLine(category_id, principal),),
            payee,
            occurred,
            timestamp,
            transaction_id,
            today=today,
            fee=fee,
            fee_category=fee_category,
            currency=currency,
        )

    def expense_lines(
        self,
        account_id: str,
        lines: Sequence[ExpenseLine],
        payee: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        *,
        today: date | None = None,
        fee: Decimal = ZERO,
        fee_category: str = BANK_FEES,
        currency: str | None = None,
    ) -> Transaction:
        """One purchase paid from one account, split into explicit category lines.

        Postings are written as the category lines in the given order, the account,
        then the fee. The account is debited the lines plus the fee.
        """
        accounts = {account.id: account for account in self.accounts}
        expense_categories = {c.id for c in self.categories if c.id.startswith("Expenses:")}
        if account_id not in accounts or any(
            line.category not in expense_categories for line in lines
        ):
            raise LedgerError("Choose an explicitly created account and category.")
        if not accounts[account_id].active or any(
            not self.category_active(line.category) for line in lines
        ):
            raise LedgerError("crud_inactive")
        if not lines:
            raise LedgerError("Expense amount must be greater than zero.")
        for line in lines:
            checked_amount(line.amount)
            if line.amount <= ZERO:
                raise LedgerError("Expense amount must be greater than zero.")
        if len({line.category for line in lines}) != len(lines):
            raise LedgerError("split_duplicate")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("Expense date must be between 1970-01-01 and today.")
        checked_amount(fee)
        if fee < ZERO:
            raise LedgerError("commission_amount")
        with localcontext() as context:
            context.prec = 50
            debit = checked_amount(sum((line.amount for line in lines), ZERO) + fee)
        if fee and (
            not fee_category.startswith("Expenses:") or not self.category_active(fee_category)
        ):
            raise LedgerError("incoming_category")
        currency = posting_currency(accounts[account_id], currency)
        transaction = Transaction(
            transaction_id,
            occurred,
            datetime.combine(
                occurred, timestamp.time().replace(tzinfo=None, microsecond=0)
            ).isoformat(),
            display_name(payee) if payee.strip() else "",
            "Expense",
            (
                *(Posting(line.category, line.amount, currency) for line in lines),
                Posting(account_id, -debit, currency),
                *((Posting(fee_category, fee, currency),) if fee else ()),
            ),
            "expense",
        )
        replace(self, transactions=(*self.transactions, transaction)).balances(today=today)
        return transaction

    def incoming(
        self,
        account_id: str,
        category_id: str,
        amount: Decimal,
        payee: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        kind: str,
        *,
        today: date | None = None,
        fee: Decimal = ZERO,
        fee_category: str = BANK_FEES,
        fee_mode: str = "added",
        currency: str | None = None,
    ) -> Transaction:
        account = next((a for a in self.accounts if a.id == account_id), None)
        if account is None:
            raise LedgerError("incoming_choose_account")
        if not account.active:
            raise LedgerError("crud_inactive")
        currency = posting_currency(account, currency)
        root = {"income": "Income:", "reimbursement": "Expenses:", "adjustment": "Equity:"}.get(
            kind
        )
        if root is None or not category_id.startswith(root):
            raise LedgerError("incoming_category")
        if kind == "adjustment":
            if category_id != ADJUSTMENTS or self.adjustments_opened is None:
                raise LedgerError("incoming_category")
            if not self.equity_allows(ADJUSTMENTS, currency):
                raise LedgerError(CURRENCY_NOT_ALLOWED)
        elif not self.category_active(category_id):
            raise LedgerError("incoming_category")
        checked_amount(amount)
        if amount <= ZERO:
            raise LedgerError("incoming_amount")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("incoming_date")
        principal = credit = amount
        if kind == "income":
            principal, credit = cashflow_amounts(amount, fee, fee_mode, kind)
        elif fee:
            raise LedgerError("commission_amount")
        if fee and (
            not fee_category.startswith("Expenses:") or not self.category_active(fee_category)
        ):
            raise LedgerError("incoming_category")
        if kind == "income":
            return self.income_lines(
                account_id,
                (ExpenseLine(category_id, principal),),
                payee,
                occurred,
                timestamp,
                transaction_id,
                today=today,
                fee=fee,
                fee_category=fee_category,
                currency=currency,
            )
        if kind == "reimbursement":
            return self.reimbursement_lines(
                account_id,
                (ExpenseLine(category_id, principal),),
                payee,
                occurred,
                timestamp,
                transaction_id,
                today=today,
                currency=currency,
            )
        transaction = Transaction(
            transaction_id,
            occurred,
            datetime.combine(
                occurred, timestamp.time().replace(tzinfo=None, microsecond=0)
            ).isoformat(),
            display_name(payee) if payee.strip() else "",
            "",
            (
                Posting(account_id, credit, currency),
                Posting(category_id, -principal, currency),
            ),
            kind,
        )
        replace(self, transactions=(*self.transactions, transaction)).balances(today=today)
        return transaction

    def reimbursement_lines(
        self,
        account_id: str,
        lines: Sequence[ExpenseLine],
        payee: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        *,
        today: date | None = None,
        currency: str | None = None,
    ) -> Transaction:
        """One refund into one account, split into explicit expense category lines.

        Postings are the account, then the lines in the given order. The account receives
        exactly the lines' sum; a refund takes no fee.
        """
        account = next((a for a in self.accounts if a.id == account_id), None)
        if account is None:
            raise LedgerError("incoming_choose_account")
        if not account.active:
            raise LedgerError("crud_inactive")
        currency = posting_currency(account, currency)
        if not lines or any(
            not line.category.startswith("Expenses:") or not self.category_active(line.category)
            for line in lines
        ):
            raise LedgerError("incoming_category")
        for line in lines:
            checked_amount(line.amount)
            if line.amount <= ZERO:
                raise LedgerError("incoming_amount")
        if len({line.category for line in lines}) != len(lines):
            raise LedgerError("split_duplicate")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("incoming_date")
        with localcontext() as context:
            context.prec = 50
            credit = sum((line.amount for line in lines), ZERO)
        checked_amount(credit)
        transaction = Transaction(
            transaction_id,
            occurred,
            datetime.combine(
                occurred, timestamp.time().replace(tzinfo=None, microsecond=0)
            ).isoformat(),
            display_name(payee) if payee.strip() else "",
            "",
            (
                Posting(account_id, credit, currency),
                *(Posting(line.category, -line.amount, currency) for line in lines),
            ),
            "reimbursement",
        )
        replace(self, transactions=(*self.transactions, transaction)).balances(today=today)
        return transaction

    def income_lines(
        self,
        account_id: str,
        lines: Sequence[ExpenseLine],
        payee: str,
        occurred: date,
        timestamp: datetime,
        transaction_id: str,
        *,
        today: date | None = None,
        fee: Decimal = ZERO,
        fee_category: str = BANK_FEES,
        currency: str | None = None,
    ) -> Transaction:
        """One payment into one account, split into explicit income category lines.

        Postings are the account, the income lines in the given order, then the fee. The
        account receives the lines minus the fee, which is taken off before it arrives.
        """
        account = next((a for a in self.accounts if a.id == account_id), None)
        if account is None:
            raise LedgerError("incoming_choose_account")
        if not account.active:
            raise LedgerError("crud_inactive")
        currency = posting_currency(account, currency)
        if not lines or any(
            not line.category.startswith("Income:") or not self.category_active(line.category)
            for line in lines
        ):
            raise LedgerError("incoming_category")
        for line in lines:
            checked_amount(line.amount)
            if line.amount <= ZERO:
                raise LedgerError("incoming_amount")
        if len({line.category for line in lines}) != len(lines):
            raise LedgerError("split_duplicate")
        if not EPOCH <= occurred <= (today or date.today()):
            raise LedgerError("incoming_date")
        checked_amount(fee)
        if fee < ZERO:
            raise LedgerError("commission_amount")
        with localcontext() as context:
            context.prec = 50
            credit = sum((line.amount for line in lines), ZERO) - fee
        if credit <= ZERO:
            raise LedgerError("commission_amount")
        checked_amount(credit)
        if fee and (
            not fee_category.startswith("Expenses:") or not self.category_active(fee_category)
        ):
            raise LedgerError("incoming_category")
        transaction = Transaction(
            transaction_id,
            occurred,
            datetime.combine(
                occurred, timestamp.time().replace(tzinfo=None, microsecond=0)
            ).isoformat(),
            display_name(payee) if payee.strip() else "",
            "",
            (
                Posting(account_id, credit, currency),
                *(Posting(line.category, -line.amount, currency) for line in lines),
                *((Posting(fee_category, fee, currency),) if fee else ()),
            ),
            "income",
        )
        replace(self, transactions=(*self.transactions, transaction)).balances(today=today)
        return transaction
