"""Lossless reading, directive splicing and generation with the phone-tested parser."""

import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time
from decimal import Decimal

from autobean_refactor import models, printer
from autobean_refactor.parser import Parser
from babel.core import Locale, UnknownLocaleError
from lark.exceptions import UnexpectedInput

from app.domain.budgets import Budget, Price, interval_name
from app.domain.category_migration import CategoryMigration, migrated_category
from app.domain.ledger import (
    ADJUSTMENTS,
    EQUITY,
    Account,
    Category,
    JournalRefused,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    account_path,
    currency_code,
    display_name,
)


def render(model: models.RawModel) -> str:
    return printer.print_model(model, io.StringIO()).getvalue()


def append(source: str, addition: str) -> str:
    newline = "\r\n" if "\r\n" in source else "\n"
    return (
        source
        + (newline if source.endswith(("\n", "\r")) else newline * 2)
        + addition.replace("\r\n", "\n").replace("\n", newline).rstrip("\r\n")
        + newline
    )


# Tokens that only lay a directive out. Reformatting changes these and nothing else.
_LAYOUT = (models.Whitespace, models.Newline, models.Indent, models.DedentMark, models.Eol)
_COMMENTS = (models.BlockComment, models.InlineComment)
# Strings, comments and ignored heading lines are matched so that a date inside them is not.
_DATE_OUTSIDE_TEXT = re.compile(
    r'"(?:[^"\\]|\\.)*"'
    r"|;[^\n]*"
    r"|^[*#:!&%?][^\n]*"
    r"|(?P<date>(?P<year>\d{4})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2}))",
    re.MULTILINE | re.DOTALL,
)
_PRESERVED = "Original bytes preserved; saving blocked."


def _impossible_date(text: str) -> tuple[int, int] | None:
    """Line and column of the first date that no calendar has; the parser names neither."""
    for match in _DATE_OUTSIDE_TEXT.finditer(text):
        if match["date"] is None:
            continue
        try:
            date(int(match["year"]), int(match["month"]), int(match["day"]))
        except ValueError:
            start = match.start()
            return text.count("\n", 0, start) + 1, start - text.rfind("\n", 0, start)
    return None


def _syntax_refusal(text: str, error: Exception) -> JournalRefused:
    line = getattr(error, "line", None)
    column = getattr(error, "column", None)
    if not isinstance(line, int) or not isinstance(column, int):
        line = column = None
        if isinstance(error, UnexpectedInput):
            # No position means the text ended inside an entry.
            lines = text.split("\n")
            for number in range(len(lines), 0, -1):
                if lines[number - 1].strip():
                    line, column = number, len(lines[number - 1].rstrip("\r")) + 1
                    break
        elif position := _impossible_date(text):
            line, column = position
    reason = "Unsupported or invalid Beancount syntax. Check the directive and its indentation."
    message = (
        f"{reason} {_PRESERVED}"
        if line is None
        else f"Line {line}, column {column}: {reason[0].lower()}{reason[1:]} {_PRESERVED}"
    )
    return JournalRefused(message, reason=reason, line=line, column=column)


def transaction_fingerprint(entry: models.Transaction) -> str:
    """A transaction's content, unchanged by whitespace but by any edit to it.

    Comments inside the directive count. The comment block above it, and one
    that is not indented, belong to the surrounding file and do not.
    """
    content: list[str] = []
    started = False
    for token in entry.tokens:
        started = started or isinstance(token, models.Date)
        if not started or isinstance(token, _LAYOUT) or not token.raw_text.strip():
            continue
        if isinstance(token, models.BlockComment):
            content.extend(
                line.strip() for line in token.raw_text.splitlines() if line[:1] in (" ", "\t")
            )
            continue
        content.append(token.raw_text.rstrip())
    encoded = json.dumps(content, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class JournalCodec:
    def __init__(self, *, today: Callable[[], date] = date.today) -> None:
        self.parser = Parser()
        self.today = today

    def appended_transaction(self, before: str, after: str) -> tuple[str, date] | None:
        """Identify the one transaction a save appended, or nothing when unsure."""
        if not before or after == before or not after.startswith(before):
            return None
        addition = self.parser.parse(after[len(before) :], models.File)
        entries = [
            entry for entry in addition.raw_directives if isinstance(entry, models.Transaction)
        ]
        if len(entries) != 1:
            return None
        return transaction_fingerprint(entries[0]), entries[0].date

    def fingerprints(self, source: str) -> dict[str, tuple[str, ...]]:
        """Source identifiers of an already validated journal's transactions."""
        found: dict[str, tuple[str, ...]] = {}
        document = self.parser.parse(source, models.File)
        entries = (
            entry for entry in document.raw_directives if isinstance(entry, models.Transaction)
        )
        lines = transaction_lines(document)
        for index, entry in enumerate(entries):
            fingerprint = transaction_fingerprint(entry)
            found[fingerprint] = (
                *found.get(fingerprint, ()),
                transaction_identity(entry, index, lines[id(entry.first_token)]),
            )
        return found

    def parse(self, text: str) -> Ledger:
        try:
            return self._parse(text)
        except ArithmeticError:
            reason = "Invalid monetary expression."
            raise JournalRefused(
                f"{reason} Saving blocked; journal preserved.", reason=reason
            ) from None

    def _parse(self, text: str) -> Ledger:
        try:
            file = self.parser.parse(text, models.File)
        except (UnexpectedInput, ValueError) as exc:
            raise _syntax_refusal(text, exc) from None
        accounts: list[Account] = []
        categories: list[Category] = []
        transactions: list[Transaction] = []
        budgets: list[Budget] = []
        prices: list[Price] = []
        fractional: dict[str, Counter[int]] = defaultdict(Counter)
        precisions: dict[str, int] = {}
        budget_options: list[tuple[date, str, str]] = []
        transaction_entries: list[models.Transaction] = []
        equity_opened = None
        adjustments_opened = None
        operating_currencies: list[str] = []
        names: set[str] = set()
        safe = (
            models.Note,
            models.Event,
            models.Price,
            models.Commodity,
            models.Custom,
            models.Document,
            models.IgnoredLine,
        )
        lines = transaction_lines(file)
        for entry in file.raw_directives:
            try:
                self._validate_entry(entry)
            except LedgerError as exc:
                raise self._entry_error(entry, str(exc)) from None
            except ArithmeticError:
                raise self._entry_error(entry, "Invalid monetary expression.") from None
            if isinstance(entry, models.Custom) and entry.type == "budget":
                try:
                    budgets.append(parse_budget(entry))
                except LedgerError as exc:
                    raise self._entry_error(entry, str(exc)) from None
            if isinstance(entry, models.Custom) and entry.type == "fava-option":
                values = list(entry.values)
                if len(values) >= 2 and isinstance(values[0], str) and isinstance(values[1], str):
                    budget_options.append((entry.date, values[0].replace("-", "_"), values[1]))
            if isinstance(entry, models.Price):
                prices.append(
                    Price(entry.date, entry.currency, entry.amount.number, entry.amount.currency)
                )
            if isinstance(entry, models.Commodity) and "precision" in entry.meta:
                try:
                    precisions[entry.currency] = int(str(entry.meta["precision"]))
                except ValueError:
                    raise self._entry_error(entry, "Invalid commodity display precision.") from None
            amounts: list[tuple[str, Decimal]] = []
            if isinstance(
                entry,
                (
                    models.Open,
                    models.Transaction,
                    models.Note,
                    models.Event,
                    models.Price,
                    models.Commodity,
                    models.Custom,
                    models.Document,
                ),
            ):
                amounts.extend(
                    (value.currency, value.number)
                    for value in entry.meta.values()
                    if isinstance(value, models.Amount)
                )
            if isinstance(entry, models.Custom):
                amounts.extend(
                    (value.currency, value.number)
                    for value in entry.values
                    if isinstance(value, models.Amount)
                )
            elif isinstance(entry, models.Price):
                amounts.append((entry.amount.currency, entry.amount.number))
            elif isinstance(entry, models.Transaction):
                for posting in entry.postings:
                    if isinstance(posting, models.Posting):
                        amounts.extend(
                            (value.currency, value.number)
                            for value in posting.meta.values()
                            if isinstance(value, models.Amount)
                        )
                        if posting.currency is not None and posting.number is not None:
                            amounts.append((posting.currency, posting.number))
                        if posting.price is not None and (
                            posting.price.currency is not None and posting.price.number is not None
                        ):
                            amounts.append((posting.price.currency, posting.price.number))
            for currency, number in amounts:
                fractional[currency][max(0, -int(number.as_tuple().exponent))] += 1
            if isinstance(entry, safe):
                continue
            if isinstance(entry, models.Option):
                if entry.key not in {"title", "operating_currency"}:
                    raise self._entry_error(entry, "Unsupported accounting option.")
                if entry.key == "operating_currency":
                    operating_currencies.append(currency_code(entry.value))
            elif isinstance(entry, models.Open):
                if entry.account in names:
                    raise self._entry_error(entry, "Duplicate account declaration.")
                names.add(entry.account)
                if entry.booking is not None:
                    raise self._entry_error(entry, "Lot booking requires the official engine.")
                name = entry.meta.get("name", entry.account)
                if not isinstance(name, str):
                    raise self._entry_error(entry, "Account name metadata must be a string.")
                name = display_name(name)
                active = entry.meta.get("textmoney-active", True)
                if not isinstance(active, bool):
                    raise self._entry_error(entry, "textmoney-active metadata must be boolean.")
                currencies = list(entry.currencies)
                if entry.account.startswith(("Assets:", "Liabilities:")):
                    account_path(entry.account, entry.account.split(":")[0])
                    if len(currencies) != 1:
                        raise self._entry_error(
                            entry, "Each ordinary account needs exactly one declared currency."
                        )
                    accounts.append(
                        Account(
                            entry.account, name, currency_code(currencies[0]), entry.date, active
                        )
                    )
                elif entry.account.startswith(("Expenses:", "Income:")):
                    account_path(entry.account, entry.account.split(":")[0])
                    if currencies:
                        raise self._entry_error(
                            entry, "Expense category declarations must not restrict currencies."
                        )
                    categories.append(Category(entry.account, name, entry.date, active))
                elif entry.account in {EQUITY, ADJUSTMENTS}:
                    if currencies:
                        raise self._entry_error(
                            entry, "Opening-balance equity must not restrict currencies."
                        )
                    if entry.account == EQUITY:
                        equity_opened = entry.date
                    else:
                        adjustments_opened = entry.date
                else:
                    raise self._entry_error(
                        entry, "This account type requires unsupported accounting semantics."
                    )
            elif isinstance(entry, models.Transaction):
                postings: list[Posting] = []
                for posting in entry.postings:
                    if isinstance(posting, models.BlockComment):
                        continue
                    posting_currency = posting.currency
                    if (
                        posting.number is None
                        or posting_currency is None
                        or posting.cost is not None
                        or (
                            posting.price is not None
                            and not isinstance(posting.price, (models.TotalPrice, models.UnitPrice))
                        )
                    ):
                        raise self._entry_error(
                            entry, "Posting inference and costs require the official engine."
                        )
                    price = posting.price
                    price_currency = price.currency if price else None
                    if price is not None and (price.number is None or price_currency is None):
                        raise self._entry_error(
                            entry, "Exchange prices need explicit amounts and currencies."
                        )
                    total_price = (
                        price.number if isinstance(price, models.TotalPrice) and price else None
                    )
                    unit_price = (
                        price.number if isinstance(price, models.UnitPrice) and price else None
                    )
                    postings.append(
                        Posting(
                            posting.account,
                            posting.number,
                            currency_code(posting_currency),
                            total_price,
                            currency_code(price_currency) if price_currency else None,
                            unit_price,
                        )
                    )
                clock = entry.meta.get("time", "00:00")
                if (
                    not isinstance(clock, str)
                    or len(clock) not in {5, 8}
                    or clock[2] != ":"
                    or (len(clock) == 8 and clock[5] != ":")
                ):
                    raise self._entry_error(
                        entry, 'Transaction time must be a quoted "HH:MM" or "HH:MM:SS".'
                    )
                try:
                    parsed = time.fromisoformat(clock)
                    if parsed.tzinfo is not None:
                        raise ValueError("offset not allowed")
                except ValueError:
                    raise self._entry_error(
                        entry, 'Transaction time must be a valid local "HH:MM" or "HH:MM:SS".'
                    ) from None
                transactions.append(
                    Transaction(
                        transaction_identity(
                            entry, len(transactions), lines[id(entry.first_token)]
                        ),
                        entry.date,
                        datetime.combine(entry.date, parsed).isoformat(),
                        entry.payee or "",
                        entry.narration or "",
                        tuple(postings),
                        "external",
                        links=tuple(entry.links),
                        tags=tuple(entry.tags),
                        has_time="time" in entry.meta,
                    )
                )
                transaction_entries.append(entry)
            else:
                raise self._entry_error(
                    entry, "This directive requires unsupported accounting semantics."
                )
        options = {key: value for _, key, value in sorted(budget_options, key=lambda item: item[0])}
        locale = options.get("locale")
        fiscal_year_end = options.get("fiscal_year_end", "12-31")
        try:
            if locale is not None:
                Locale.parse(locale)
            month, day = map(int, fiscal_year_end.split("-"))
            if not re.fullmatch(r"\d{2}-\d{2}", fiscal_year_end):
                raise ValueError("Invalid fiscal year end")
            date(2001, (month - 1) % 12 + 1, day)
        except (ValueError, UnknownLocaleError) as exc:
            raise JournalRefused("budget_settings_error", reason="budget_settings_error") from exc
        ledger = Ledger(
            tuple(accounts),
            tuple(categories),
            tuple(transactions),
            equity_opened,
            tuple(dict.fromkeys(operating_currencies)),
            adjustments_opened,
            budgets=tuple(budgets),
            prices=tuple(prices),
            currency_precisions=tuple(
                (currency, precisions.get(currency, max(counts, key=lambda n: (counts[n], n))))
                for currency, counts in fractional.items()
            )
            + tuple(
                (currency, value)
                for currency, value in precisions.items()
                if currency not in fractional
            ),
            budget_locale=locale,
            fiscal_year_end=fiscal_year_end,
            invert_income=options.get("invert_income_liabilities_equity", "false").lower()
            == "true",
        )
        inferred = tuple(
            replace(transaction, kind=_infer_transaction_kind(transaction, ledger))
            for transaction in ledger.transactions
        )
        linked_expenses: dict[str, list[Transaction]] = {}
        for transaction in inferred:
            if transaction.kind == "expense":
                for link in transaction.links:
                    linked_expenses.setdefault(link, []).append(transaction)
        resolved = []
        for transaction in inferred:
            if transaction.kind == "reimbursement":
                candidates = {
                    expense.id
                    for link in transaction.links
                    for expense in linked_expenses.get(link, [])
                    if expense.date <= transaction.date
                    and any(
                        debit.account == credit.account and debit.currency == credit.currency
                        for debit in ledger.cashflow_details(expense).visible_lines
                        for credit in transaction.postings
                    )
                }
                if len(candidates) == 1:
                    transaction = replace(transaction, related_expense=candidates.pop())
            resolved.append(transaction)
        ledger = replace(ledger, transactions=tuple(resolved))
        try:
            ledger.balances(today=self.today())
        except LedgerError as exc:
            # Validate prefixes to locate the first unsupported economic movement.
            for index, entry in enumerate(transaction_entries):
                try:
                    replace(ledger, transactions=ledger.transactions[: index + 1]).balances(
                        today=self.today()
                    )
                except LedgerError:
                    raise self._entry_error(entry, str(exc)) from None
            raise
        return ledger

    @staticmethod
    def _entry_error(entry: models.RawTreeModel, reason: str) -> LedgerError:
        reason = {
            "budget_interval_error": (
                "Budget interval must be daily, weekly, monthly, quarterly or yearly."
            ),
            "budget_directive_error": (
                "Budget needs an account, interval string and amount with currency."
            ),
            "budget_amount_error": "Budget amount must be a finite decimal.",
            "exchange_invalid": (
                "Invalid exchange postings. Use one explicit positive conversion price "
                "and matching source, destination and optional fee amounts."
            ),
            "crud_transaction_readonly": (
                "Unsupported posting structure. Use explicit balanced movements between "
                "declared accounts; complex booking requires the official engine."
            ),
        }.get(reason, reason)
        # The entry's own line: the model also starts at the comment block above it.
        first = next(
            (token for token in entry.tokens if not isinstance(token, (*_LAYOUT, *_COMMENTS))),
            entry.first_token,
        )
        line = entry.token_store.get_position(first).line + 1
        return JournalRefused(
            f"Line {line} ({type(entry).__name__} directive): {reason} {_PRESERVED}",
            reason=reason,
            line=line,
        )

    @staticmethod
    def _validate_entry(entry: models.RawTreeModel) -> None:
        if isinstance(entry, models.Option):
            if entry.key not in {"title", "operating_currency"}:
                raise LedgerError("Unsupported accounting option; use the official engine.")
            if entry.key == "operating_currency":
                currency_code(entry.value)
        if isinstance(entry, models.Open):
            if entry.booking is not None:
                raise LedgerError("Lot booking requires the official engine.")
            name = entry.meta.get("name", entry.account)
            if not isinstance(name, str):
                raise LedgerError("Account name metadata must be a string.")
            display_name(name)
            for currency in entry.currencies:
                currency_code(currency)
            if entry.account.startswith(("Assets:", "Liabilities:", "Expenses:", "Income:")):
                account_path(entry.account, entry.account.split(":")[0])
        if isinstance(entry, models.Transaction):
            for posting in entry.postings:
                if isinstance(posting, models.BlockComment):
                    continue
                if posting.number is None or posting.currency is None or posting.cost is not None:
                    raise LedgerError(
                        "Posting inference and cost lots require the official engine."
                    )
                currency_code(posting.currency)
                if posting.price is not None:
                    if posting.price.number is None or posting.price.currency is None:
                        raise LedgerError("Exchange prices need explicit amounts and currencies.")
                    currency_code(posting.price.currency)
        if isinstance(
            entry, (models.Include, models.Close, models.Balance, models.Pad, models.Plugin)
        ):
            raise LedgerError("Unsupported accounting semantics; use the official engine.")

    def document(self, source: str) -> models.File:
        self.parse(source)
        document = self.parser.parse(source, models.File)
        if render(document) != source:
            raise LedgerError("crud_lossless")
        return document


def parse_budget(entry: models.Custom) -> Budget:
    values = list(entry.values)
    if (
        len(values) < 3
        or not isinstance(values[0], (models.Account, str))
        or not isinstance(values[1], str)
        or not isinstance(values[2], models.Amount)
    ):
        raise LedgerError("budget_directive_error")
    account, interval, amount = values[:3]
    assert isinstance(account, (models.Account, str))
    assert isinstance(interval, str)
    assert isinstance(amount, models.Amount)
    interval = interval_name(interval)
    if not amount.number.is_finite():
        raise LedgerError("budget_amount_error")
    line = entry.token_store.get_position(entry.raw_date.first_token).line + 1
    return Budget(
        f"budget-line-{line}",
        account.value if isinstance(account, models.Account) else account,
        entry.date,
        interval,
        amount.number,
        amount.currency,
    )


def category_migration(document: models.File, original: str, target: str) -> CategoryMigration:
    source = render(document)
    root = original.split(":")[0]
    declarations = {
        entry.account: entry for entry in document.raw_directives if isinstance(entry, models.Open)
    }
    if root not in {"Expenses", "Income"} or original not in declarations:
        raise LedgerError("crud_missing")
    if (
        account_path(target, root) != target
        or target.split(":")[0] != root
        or target == original
        or target.startswith(original + ":")
    ):
        raise LedgerError("category_migration_target_invalid")
    parent = target.rsplit(":", 1)[0]
    if parent != root and (
        parent not in declarations or declarations[parent].meta.get("textmoney-active") is False
    ):
        raise LedgerError("category_migration_target_invalid")
    account_tokens = [token for token in document.tokens if isinstance(token, models.Account)]
    quoted_budgets = [
        value
        for entry in document.raw_directives
        if isinstance(entry, models.Custom) and entry.type == "budget"
        for value in entry.raw_values[:1]
        if isinstance(value, models.EscapedString)
    ]
    identifiers = {token.value for token in (*account_tokens, *quoted_budgets)}
    if any(
        (identifier == target or identifier.startswith(target + ":"))
        and migrated_category(identifier, original, target) == identifier
        for identifier in identifiers
    ):
        raise LedgerError("category_migration_collision")
    counts = {"categories": 0, "transactions": 0, "budgets": 0}
    for entry in document.raw_directives:
        if isinstance(entry, models.Open):
            counts["categories"] += (
                migrated_category(entry.account, original, target) != entry.account
            )
        elif isinstance(entry, models.Transaction):
            counts["transactions"] += any(
                migrated_category(token.value, original, target) != token.value
                for token in entry.tokens
                if isinstance(token, models.Account)
            )
        elif isinstance(entry, models.Custom) and entry.type == "budget":
            account = parse_budget(entry).account
            counts["budgets"] += migrated_category(account, original, target) != account
    references = 0
    for token in (*account_tokens, *quoted_budgets):
        updated = migrated_category(token.value, original, target)
        if updated != token.value:
            token.value = updated
            references += 1
    return CategoryMigration(
        original,
        target,
        source,
        render(document),
        counts["categories"],
        counts["transactions"],
        counts["budgets"],
        references,
    )


def budget_text(budget: Budget) -> str:
    return render(
        models.Custom.from_value(
            budget.date,
            "budget",
            [
                models.Account.from_value(budget.account),
                budget.interval,
                models.Amount.from_value(budget.amount, budget.currency),
            ],
        )
    )


def replace_directive(
    source: str,
    entry: models.RawTreeModel,
    change: Callable[[], None] | None,
) -> str:
    """Splice only the selected directive; all other bytes remain untouched."""
    before = render(entry)
    position = entry.token_store.get_position(entry.first_token)
    lines = source.splitlines(keepends=True)
    start = sum(len(line) for line in lines[: position.line]) + position.column
    if source[start : start + len(before)] != before:
        raise LedgerError("crud_lossless")
    if change is None:
        # Comments outlive the entry. Their raw text keeps the entry's indentation, and an
        # indented line with no directive above it is a syntax error in Beancount.
        newline = "\r\n" if "\r\n" in source else "\n"
        after = newline.join(
            token.raw_text.lstrip()
            for token in entry.tokens
            if isinstance(token, (models.BlockComment, models.InlineComment))
        )
    else:
        change()
        after = render(entry)
    return source[:start] + after + source[start + len(before) :]


def transaction_identity(entry: models.Transaction, index: int, line: int) -> str:
    """Source position, meaningful only with the unchanged draft baseline.

    `line` is the entry's zero-based first line, from `transaction_lines`.
    """
    return f"source-{index}-line-{line + 1}"


def transaction_lines(file: models.File) -> dict[int, int]:
    """Zero-based first lines of all transactions, keyed by `id()` of their first token.

    One walk over the tokens: `TokenStore.get_position` sums every earlier token,
    so calling it per transaction makes loading quadratic in the journal size.
    """
    wanted = {
        id(entry.first_token)
        for entry in file.raw_directives
        if isinstance(entry, models.Transaction)
    }
    lines: dict[int, int] = {}
    line = 0
    for token in file.token_store:
        if id(token) in wanted:
            lines[id(token)] = line
        line += token.size.line
    return lines


def transaction_time(timestamp: str) -> str:
    clock = datetime.fromisoformat(timestamp).time()
    return clock.isoformat(timespec="seconds" if clock.second else "minutes")


def open_account(account: Account) -> str:
    return render(
        models.Open.from_value(
            account.opened,
            account.id,
            [account.currency],
            meta={"name": account.name},
        )
    )


def open_category(category: Category) -> str:
    return render(
        models.Open.from_value(
            category.opened,
            category.id,
            [],
            meta={"name": category.name},
        )
    )


def transaction_text(transaction: Transaction) -> str:
    exchange = any(p.total_price is not None for p in transaction.postings)
    return render(
        models.Transaction.from_value(
            transaction.date,
            transaction.payee or None,
            transaction.narration,
            [
                models.Posting.from_value(
                    p.account,
                    p.amount.quantize(Decimal(".01")) if exchange else p.amount,
                    p.currency,
                    price=models.TotalPrice.from_value(
                        p.total_price.quantize(Decimal(".01")), p.price_currency
                    )
                    if p.total_price is not None
                    else None,
                )
                for p in transaction.postings
            ],
            meta={"time": transaction_time(transaction.timestamp)},
            links=transaction.links,
            tags=transaction.tags,
        )
    )


def _infer_transaction_kind(transaction: Transaction, ledger: Ledger) -> str:
    if len(transaction.postings) == 2:
        postings = transaction.postings
        accounts = {account.id for account in ledger.accounts}
        ordinary = [posting for posting in postings if posting.account in accounts]
        for equity, kind in ((EQUITY, "opening"), (ADJUSTMENTS, "adjustment")):
            if (
                len(ordinary) == 1
                and {posting.account for posting in postings} == {ordinary[0].account, equity}
                and sum((posting.amount for posting in postings), Decimal(0)) == 0
            ):
                return kind
        if len(ordinary) == 1:
            account = ordinary[0]
            category = next(posting for posting in postings if posting is not account)
            if category.account.startswith("Expenses:"):
                if account.amount < 0 < category.amount:
                    return "expense"
                if category.amount < 0 < account.amount:
                    return "reimbursement"
            if category.account.startswith("Income:") and category.amount < 0 < account.amount:
                return "income"
    try:
        return ledger.cashflow_details(transaction).kind
    except LedgerError:
        try:
            ledger.transfer_details(transaction)
        except LedgerError:
            return "external"
        return "transfer"


def equity_declaration(opened: date) -> str:
    return render(models.Open.from_value(opened, EQUITY, []))
