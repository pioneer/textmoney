"""Bounded, deterministic notification-rule matching without platform dependencies."""

import re
import string
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from itertools import groupby, product
from typing import Literal

from app.domain.ledger import (
    Ledger,
    LedgerError,
    currency_code,
    description_text,
    display_name,
    money,
)

MAX_PATTERN_LENGTH = 512
MAX_NOTIFICATION_LENGTH = 4096
MAX_CAPTURES = 8
_CAPTURE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}\Z")


class NotificationRuleError(ValueError):
    """A rule or extracted value needs user correction."""


@dataclass(frozen=True)
class Value:
    """A fixed value or the name of a captured field."""

    text: str
    captured: bool = False

    def resolve(self, captures: dict[str, str]) -> str | None:
        return captures.get(self.text) if self.captured else self.text


@dataclass(frozen=True)
class TransactionMapping:
    kind: Value | None = None
    amount: Value | None = None
    currency: Value | None = None
    account: Value | None = None
    destination: Value | None = None
    destination_amount: Value | None = None
    fee: Value | None = None
    fee_currency: Value | None = None
    fee_mode: Value | None = None
    category: Value | None = None
    payee: Value | None = None
    description: Value | None = None
    date: Value | None = None
    time: Value | None = None
    decimal_separator: str = "."
    grouping_separator: str | None = None
    date_format: Literal["%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"] = "%Y-%m-%d"
    currency_symbols: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.date_format not in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"):
            raise NotificationRuleError("Unsupported date format.")
        if len({symbol for symbol, _ in self.currency_symbols}) != len(self.currency_symbols):
            raise NotificationRuleError("Currency symbols must be unique.")
        if any(
            not symbol or not re.fullmatch(r"[A-Z]{3}", code)
            for symbol, code in self.currency_symbols
        ):
            raise NotificationRuleError("Currency symbol mappings need explicit currency codes.")
        # Validate the configured separators even when the amount is not yet available.
        parse_amount(
            "1",
            decimal_separator=self.decimal_separator,
            grouping_separator=self.grouping_separator,
        )


@dataclass(frozen=True)
class _Capture:
    name: str


@dataclass(frozen=True)
class _Wildcard:
    pass


def _amount_capture(name: str) -> bool:
    normalized = name.casefold()
    return (
        normalized in {"amount", "balance", "total", "fee", "commission"}
        or normalized.endswith("_amount")
        or normalized.endswith("_fee")
        or normalized.endswith("_commission")
    )


def _currency_capture(name: str) -> bool:
    normalized = name.casefold()
    return normalized == "currency" or normalized.endswith("_currency")


_AtomKind = Literal[
    "literal", "space", "optional-space", "wildcard", "lazy", "date", "time", "amount", "currency"
]


@dataclass(frozen=True)
class _Atom:
    """One step of a pattern; ``name`` is set when the step is a capture."""

    kind: _AtomKind
    text: str = ""
    name: str | None = None


def _shapes(*groups: tuple[str, ...]) -> tuple[str, ...]:
    """Fixed character shapes ('d' digit, 's' period or slash), longest first."""
    return tuple(sorted(("".join(parts) for parts in product(*groups)), key=len, reverse=True))


_DIGITS = tuple("d" * count for count in (1, 2))
_DATE_SHAPES = _shapes(("dddd-",), _DIGITS, ("-",), _DIGITS) + _shapes(
    _DIGITS, ("s",), _DIGITS, ("s",), tuple("d" * count for count in (2, 3, 4))
)
_TIME_SHAPES = _shapes(_DIGITS, (":dd",), ("", ":dd"))
_DATE_NAMES = {"date", "occurred_date", "payment_date"}
_TIME_NAMES = {"time", "occurred_time", "payment_time"}
_AMOUNT_SEPARATORS = frozenset(".,\u0020\u00a0\u202f")
_ASCII_LETTERS = frozenset(string.ascii_letters)
_DATE_SEPARATORS = frozenset("./")


def _compile(tokens: tuple[str | _Capture | _Wildcard, ...]) -> tuple[_Atom, ...]:
    atoms: list[_Atom] = []
    for index, token in enumerate(tokens):
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        previous = tokens[index - 1] if index else None
        if isinstance(token, str):
            for is_space, chars in groupby(token, str.isspace):
                part = "".join(chars)
                atoms.append(_Atom("space") if is_space else _Atom("literal", part))
        elif isinstance(token, _Wildcard):
            atoms.append(_Atom("wildcard"))
        else:
            normalized = token.name.casefold()
            kind: _AtomKind
            if normalized in _DATE_NAMES:
                kind = "date"
            elif normalized in _TIME_NAMES:
                kind = "time"
            elif (
                _amount_capture(token.name)
                and isinstance(following, _Capture)
                and _currency_capture(following.name)
            ):
                kind = "amount"
            elif _currency_capture(token.name):
                kind = "currency"
            else:
                kind = "lazy"
            if (
                isinstance(previous, _Capture)
                and _amount_capture(previous.name)
                and _currency_capture(token.name)
            ):
                atoms.append(_Atom("optional-space"))
            atoms.append(_Atom(kind, name=token.name))
    return tuple(atoms)


class _TextMasks:
    """Position bitsets of a text: bit ``p`` of a mask says whether ``text[p]`` is in a class.

    Masks are built lazily, once per class, in a single C-level pass over the text.
    """

    def __init__(self, text: str) -> None:
        self.text = text
        self.size = len(text)
        self._masks: dict[str, int] = {}

    def _build(self, member: Callable[[str], bool]) -> int:
        bits = "".join(map("01".__getitem__, map(member, reversed(self.text))))
        return int(bits, 2) if bits else 0

    def char(self, char: str) -> int:
        mask = self._masks.get(char)
        if mask is None:
            mask = self._masks[char] = self._build(char.__eq__)
        return mask

    def _class(self, name: str, member: Callable[[str], bool]) -> int:
        mask = self._masks.get(name)
        if mask is None:
            mask = self._masks[name] = self._build(member)
        return mask

    @property
    def digit(self) -> int:
        return self._class("digit", str.isdecimal)

    @property
    def space(self) -> int:
        return self._class("space", str.isspace)

    @property
    def letter(self) -> int:
        return self._class("letter", _ASCII_LETTERS.__contains__)

    @property
    def amount_separator(self) -> int:
        return self._class("amount-separator", _AMOUNT_SEPARATORS.__contains__)

    @property
    def date_separator(self) -> int:
        return self._class("date-separator", _DATE_SEPARATORS.__contains__)

    @property
    def sign(self) -> int:
        return self.char("+") | self.char("-")

    @property
    def amount_run(self) -> int:
        """Digits, and separators with a digit on both sides."""
        digit = self.digit
        return digit | (self.amount_separator & (digit << 1) & (digit >> 1))

    @property
    def currency_symbol(self) -> int:
        """Characters of a symbol-style currency: not digits, whitespace, periods or commas."""
        everything = (1 << self.size) - 1
        return everything & ~(self.digit | self.space | self.char(".") | self.char(","))

    @property
    def three_letters(self) -> int:
        letter = self.letter
        return letter & (letter >> 1) & (letter >> 2)

    def occurrences(self, literal: str) -> int:
        """Positions where ``literal`` starts."""
        result = self.char(literal[0])
        for offset in range(1, len(literal)):
            if not result:
                break
            result &= self.char(literal[offset]) >> offset
        return result

    def shape(self, shape: str) -> int:
        """Positions where a date/time shape starts; 'd' is a digit, 's' a period or slash."""
        result = -1
        for offset, code in enumerate(shape):
            if code == "d":
                mask = self.digit
            elif code == "s":
                mask = self.date_separator
            else:
                mask = self.char(code)
            result &= mask >> offset
        return result


def _fill_down(seeds: int, allowed: int) -> int:
    """Positions ``p`` with ``allowed[p..q-1]`` all set for some seed ``q >= p``.

    Seeds must be a subset of ``allowed``. Doubling the covered span each step
    keeps this to a logarithmic number of big-integer operations.
    """
    step = 1
    while allowed:
        seeds |= (seeds >> step) & allowed
        allowed &= allowed >> step
        step <<= 1
    return seeds


def _run_length(mask: int, start: int) -> int:
    """Number of consecutive set bits from ``start``."""
    shifted = mask >> start
    return (shifted ^ (shifted + 1)).bit_length() - 1


def _below_highest(reach: int) -> int:
    """Positions strictly before the last reachable position."""
    return (1 << (reach.bit_length() - 1)) - 1 if reach else 0


def _reach_before(atom: _Atom, after: int, masks: _TextMasks) -> int:
    """Positions from which this atom and everything after it can match to the end.

    ``after`` holds the positions from which the rest of the pattern can do so.
    """
    match atom.kind:
        case "literal":
            return masks.occurrences(atom.text) & (after >> len(atom.text))
        case "space":
            return _fill_down(masks.space & (after >> 1), masks.space)
        case "optional-space":
            return after | _fill_down(masks.space & (after >> 1), masks.space)
        case "lazy":
            return _below_highest(after)
        case "wildcard":
            return masks.char(".") & _below_highest(after)
        case "amount":
            digit = masks.digit
            starts = _fill_down(digit & (after >> 1), masks.amount_run) & digit
            return starts | (masks.sign & (starts >> 1))
        case "currency":
            symbols = masks.currency_symbol
            return (masks.three_letters & (after >> 3)) | _fill_down(
                symbols & (after >> 1), symbols
            )
        case "date" | "time":
            shapes = _DATE_SHAPES if atom.kind == "date" else _TIME_SHAPES
            reach = 0
            for shape in shapes:
                reach |= masks.shape(shape) & (after >> len(shape))
            return reach
    raise AssertionError(atom.kind)


def _end_after(atom: _Atom, start: int, after: int, masks: _TextMasks) -> int:
    """End of the span the regex-style preference order picks for this atom.

    ``start`` is a position from which the rest can match, so a choice exists.
    """
    text = masks.text
    match atom.kind:
        case "literal":
            return start + len(atom.text)
        case "space" | "optional-space":
            run = _run_length(masks.space, start)
            ends = (after >> start) & ((1 << (run + 1)) - 1)
            if atom.kind == "space":
                ends &= ~1
            return start + ends.bit_length() - 1
        case "lazy" | "wildcard":
            ends = after >> (start + 1)
            return start + (ends & -ends).bit_length()
        case "amount":
            digits_start = start + 1 if text[start] in "+-" else start
            run = _run_length(masks.amount_run, digits_start)
            ends = (masks.digit >> digits_start) & (after >> (digits_start + 1))
            ends &= (1 << run) - 1
            return digits_start + ends.bit_length()
        case "currency":
            if (masks.three_letters >> start) & (after >> (start + 3)) & 1:
                return start + 3
            symbols = masks.currency_symbol
            run = _run_length(symbols, start)
            ends = (after >> (start + 1)) & ((1 << run) - 1)
            return start + ends.bit_length()
        case "date" | "time":
            shapes = _DATE_SHAPES if atom.kind == "date" else _TIME_SHAPES
            for shape in shapes:
                if (masks.shape(shape) >> start) & (after >> (start + len(shape))) & 1:
                    return start + len(shape)
    raise AssertionError(atom.kind)


def _match_atoms(atoms: tuple[_Atom, ...], text: str) -> dict[str, str] | None:
    """Match the whole text, giving the captures a backtracking regex would pick.

    A backward pass finds, per atom, every position from which the remaining
    atoms can reach the end; a forward pass then takes the preferred end of each
    atom that still leaves the rest matchable. Both passes use bitsets over text
    positions, so the cost stays proportional to pattern length times text length.
    """
    masks = _TextMasks(text)
    reach = [0] * len(atoms) + [1 << len(text)]
    for index in range(len(atoms) - 1, -1, -1):
        reach[index] = _reach_before(atoms[index], reach[index + 1], masks)
        if not reach[index]:
            return None
    if not reach[0] & 1:
        return None
    captures: dict[str, str] = {}
    position = 0
    for index, atom in enumerate(atoms):
        end = _end_after(atom, position, reach[index + 1], masks)
        if atom.name is not None:
            captures[atom.name] = text[position:end]
        position = end
    return captures


@dataclass(frozen=True, init=False)
class Pattern:
    """Whole-field literal pattern with named ``{capture}`` placeholders.

    Captures use a nonempty span that lets the complete pattern match. ``.*``
    matches a literal period followed by arbitrary text without capturing it,
    and double braces represent literal braces. Adjacent captures are allowed
    only for an amount/currency pair, for example ``{amount}{currency}``.

    Matching is not a backtracking search: its cost grows with pattern length
    times text length, so no supported pattern can stall. Lazy captures and
    ``.*`` take the shortest span that lets the rest match; typed captures
    (amount, currency, date, time) take the longest.
    """

    source: str
    tokens: tuple[str | _Capture | _Wildcard, ...]
    _atoms: tuple[_Atom, ...] = field(init=False, repr=False, compare=False)

    def __init__(self, source: str) -> None:
        if not source or len(source) > MAX_PATTERN_LENGTH:
            raise NotificationRuleError("Pattern must contain 1-512 characters.")
        tokens: list[str | _Capture | _Wildcard] = []
        literal: list[str] = []
        names: set[str] = set()
        pos = 0
        while pos < len(source):
            char = source[pos]
            if char in "{}" and source[pos : pos + 2] == char * 2:
                literal.append(char)
                pos += 2
            elif source[pos : pos + 2] == ".*":
                if literal:
                    tokens.append("".join(literal))
                    literal.clear()
                tokens.append(_Wildcard())
                pos += 2
            elif char == "{":
                end = source.find("}", pos + 1)
                name = source[pos + 1 : end] if end != -1 else ""
                if not _CAPTURE_NAME.fullmatch(name):
                    raise NotificationRuleError("Invalid capture name or unclosed brace.")
                if name in names:
                    raise NotificationRuleError("Capture names must be unique.")
                if len(names) >= MAX_CAPTURES:
                    raise NotificationRuleError("A pattern may contain at most 8 captures.")
                if literal:
                    tokens.append("".join(literal))
                    literal.clear()
                elif tokens and isinstance(tokens[-1], _Capture):
                    if not (_amount_capture(tokens[-1].name) and _currency_capture(name)):
                        raise NotificationRuleError("Adjacent captures need a literal separator.")
                tokens.append(_Capture(name))
                names.add(name)
                pos = end + 1
            elif char == "}":
                raise NotificationRuleError("Unescaped closing brace.")
            else:
                literal.append(char)
                pos += 1
        if literal:
            tokens.append("".join(literal))
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "tokens", tuple(tokens))
        object.__setattr__(self, "_atoms", _compile(self.tokens))

    @classmethod
    def parse(cls, source: str) -> "Pattern":
        return cls(source)

    def match(self, text: str) -> dict[str, str] | None:
        if len(text) > MAX_NOTIFICATION_LENGTH:
            raise NotificationRuleError("Notification field exceeds the supported size.")
        stripped = text.strip()
        for candidate in (text, stripped) if text != stripped else (text,):
            captures = _match_atoms(self._atoms, candidate)
            if captures is not None:
                return captures
        return None

    @property
    def capture_names(self) -> tuple[str, ...]:
        return tuple(token.name for token in self.tokens if isinstance(token, _Capture))


@dataclass(frozen=True)
class Rule:
    name: str
    app_id: str
    action: Literal["suggest", "ignore"]
    title: Pattern | None = None
    body: Pattern | None = None
    enabled: bool = True
    mapping: TransactionMapping | None = None

    def __post_init__(self) -> None:
        if (
            not self.name.strip()
            or len(self.name) > 120
            or any(ord(char) < 32 for char in self.name)
            or not self.app_id.strip()
            or len(self.app_id) > 1024
            or any(ord(char) < 32 for char in self.app_id)
        ):
            raise NotificationRuleError("Rule name and source app are required.")
        if self.action not in ("suggest", "ignore"):
            raise NotificationRuleError("Unknown rule action.")
        if self.title is None and self.body is None:
            raise NotificationRuleError("A title or body pattern is required.")
        title_names = (
            {token.name for token in self.title.tokens if isinstance(token, _Capture)}
            if (self.title is not None)
            else set()
        )
        body_names = (
            {token.name for token in self.body.tokens if isinstance(token, _Capture)}
            if (self.body is not None)
            else set()
        )
        if title_names & body_names:
            raise NotificationRuleError("Title and body captures must have distinct names.")
        if self.action == "ignore" and self.mapping is not None:
            raise NotificationRuleError("Ignore rules do not map transaction fields.")

    def missing_captures(self) -> tuple[str, ...]:
        if self.mapping is None:
            return ()
        names = {
            token.name
            for pattern in (self.title, self.body)
            if pattern is not None
            for token in pattern.tokens
            if isinstance(token, _Capture)
        }
        sources = (
            self.mapping.kind,
            self.mapping.amount,
            self.mapping.currency,
            self.mapping.account,
            self.mapping.destination,
            self.mapping.destination_amount,
            self.mapping.fee,
            self.mapping.fee_currency,
            self.mapping.fee_mode,
            self.mapping.category,
            self.mapping.payee,
            self.mapping.description,
            self.mapping.date,
            self.mapping.time,
        )
        return tuple(
            sorted({source.text for source in sources if source and source.captured} - names)
        )


@dataclass(frozen=True)
class Match:
    rule: Rule
    captures: dict[str, str]


@dataclass(frozen=True)
class Draft:
    kind: Literal["expense", "income", "transfer"] | None
    amount: Decimal | None
    currency: str | None
    account: str | None
    destination: str | None
    destination_amount: Decimal | None
    fee: Decimal | None
    fee_currency: str | None
    fee_mode: Literal["added", "deducted"] | None
    category: str | None
    payee: str | None
    description: str | None
    date: date | None
    time: str | None
    errors: tuple[tuple[str, str], ...]


def first_match(
    rules: tuple[Rule, ...], app_id: str, title: str | None, body: str | None
) -> Match | None:
    """Return the first enabled matching rule for this app, including ignore rules."""
    for rule in rules:
        if not rule.enabled or rule.app_id != app_id:
            continue
        captures: dict[str, str] = {}
        for pattern, text in ((rule.title, title), (rule.body, body)):
            if pattern is None:
                continue
            if text is None:
                break
            matched = pattern.match(text)
            if matched is None:
                break
            captures.update(matched)
        else:
            return Match(rule, captures)
    return None


def parse_amount(text: str, *, decimal_separator: str, grouping_separator: str | None) -> Decimal:
    """Parse an explicitly configured number format without guessing currency or direction."""
    if decimal_separator not in (".", ","):
        raise NotificationRuleError("Decimal separator must be a period or comma.")
    if grouping_separator not in (None, ".", ",", " ", "\u00a0", "\u202f"):
        raise NotificationRuleError("Unsupported grouping separator.")
    if grouping_separator == decimal_separator:
        raise NotificationRuleError("Decimal and grouping separators must differ.")
    value = text.strip()
    if not value or len(value) > 32:
        raise NotificationRuleError("Invalid amount.")
    sign = ""
    if value[0] in "+-":
        sign, value = value[0], value[1:]
    parts = value.split(decimal_separator)
    if len(parts) > 2 or not parts[0] or (len(parts) == 2 and not parts[1]):
        raise NotificationRuleError("Invalid decimal amount.")
    integer = parts[0]
    fraction = parts[1] if len(parts) == 2 else ""
    if grouping_separator and grouping_separator in integer:
        groups = integer.split(grouping_separator)
        if not (1 <= len(groups[0]) <= 3) or any(len(group) != 3 for group in groups[1:]):
            raise NotificationRuleError("Invalid digit grouping.")
        integer = "".join(groups)
    if not re.fullmatch(r"[0-9]+", integer) or (
        fraction and not re.fullmatch(r"[0-9]{1,2}", fraction)
    ):
        raise NotificationRuleError("Invalid amount digits or precision.")
    try:
        result = money(integer + ("." + fraction if fraction else ""))
    except LedgerError as exc:
        raise NotificationRuleError("Amount exceeds the supported range or precision.") from exc
    return -result if sign == "-" else result


def preview_transaction(match: Match, ledger: Ledger, *, today: date) -> Draft:
    """Extract a review draft without guessing missing fields or writing a journal."""
    if match.rule.action != "suggest":
        raise NotificationRuleError("An ignored notification has no transaction draft.")
    mapping = match.rule.mapping or TransactionMapping()
    errors: list[tuple[str, str]] = []

    def value(field: str, source: Value | None, *, required: bool = False) -> str | None:
        if source is None:
            if required:
                errors.append((field, "Required for import."))
            return None
        result = source.resolve(match.captures)
        if result is None or not result.strip():
            errors.append((field, "Mapped value is missing."))
            return None
        return result.strip()

    raw_kind = value("kind", mapping.kind, required=True)
    kind: Literal["expense", "income", "transfer"] | None = None
    if raw_kind in ("expense", "income", "transfer"):
        kind = raw_kind
    elif raw_kind is not None:
        errors.append(("kind", "Choose expense, income, or transfer."))

    raw_amount = value("amount", mapping.amount, required=True)
    amount: Decimal | None = None
    if raw_amount is not None:
        try:
            amount = parse_amount(
                raw_amount,
                decimal_separator=mapping.decimal_separator,
                grouping_separator=mapping.grouping_separator,
            )
            if amount <= 0:
                raise NotificationRuleError("Amount must be positive.")
        except NotificationRuleError as exc:
            errors.append(("amount", str(exc)))
            amount = None

    raw_currency = value("currency", mapping.currency, required=True)
    currency: str | None = None
    if raw_currency is not None:
        try:
            currency = currency_code(dict(mapping.currency_symbols).get(raw_currency, raw_currency))
        except LedgerError:
            errors.append(("currency", "Map the currency to a three-letter code."))

    raw_date = value("date", mapping.date, required=True)
    transaction_date: date | None = None
    if raw_date is not None:
        try:
            transaction_date = datetime.strptime(raw_date, mapping.date_format).date()
            if transaction_date < date(1970, 1, 1) or transaction_date > today:
                errors.append(("date", "Date must be between 1970-01-01 and today."))
                transaction_date = None
        except ValueError:
            errors.append(("date", "Date does not match the configured format."))

    raw_time = value("time", mapping.time)
    transaction_time: str | None = None
    if raw_time is not None:
        try:
            if not re.fullmatch(r"[0-9]{2}:[0-9]{2}(?::[0-9]{2})?", raw_time):
                raise ValueError
            time.fromisoformat(raw_time)
            transaction_time = raw_time
        except ValueError:
            errors.append(("time", "Time must be a local HH:MM or HH:MM:SS value."))

    def account_value(field: str, source: Value | None, *, required: bool) -> str | None:
        identifier = value(field, source, required=required)
        if identifier is None:
            return None
        account = next((item for item in ledger.accounts if item.id == identifier), None)
        if account is None or not account.active:
            errors.append((field, "Account is missing or inactive in the selected journal."))
        elif (
            transaction_date is not None and transaction_date < account.opened
        ) or account.closed_by(transaction_date or today):
            errors.append((field, "Account is not open on this date."))
        elif field == "account" and currency is not None and not account.allows(currency):
            errors.append((field, "Account currency does not match the extracted currency."))
        return identifier

    account = account_value("account", mapping.account, required=True)
    destination = account_value("destination", mapping.destination, required=kind == "transfer")
    if kind == "transfer" and account and destination and account == destination:
        errors.append(("destination", "Transfer accounts must be different."))

    target_account = next((item for item in ledger.accounts if item.id == destination), None)
    source_account = next((item for item in ledger.accounts if item.id == account), None)
    is_exchange = (
        kind == "transfer"
        and source_account is not None
        and target_account is not None
        and source_account.id != target_account.id
        and currency is not None
        and source_account.allows(currency)
        and not target_account.allows(currency)
    )
    if is_exchange and target_account is not None and target_account.single_currency is None:
        errors.append(
            (
                "destination",
                "The destination account takes several currencies; "
                "choose the one received when reviewing.",
            )
        )
    raw_destination_amount = value(
        "destination_amount", mapping.destination_amount, required=is_exchange
    )
    destination_amount: Decimal | None = None
    if raw_destination_amount is not None:
        try:
            destination_amount = parse_amount(
                raw_destination_amount,
                decimal_separator=mapping.decimal_separator,
                grouping_separator=mapping.grouping_separator,
            )
            if destination_amount <= 0:
                raise NotificationRuleError("Amount must be positive.")
            if (
                kind == "transfer"
                and not is_exchange
                and amount is not None
                and amount != destination_amount
            ):
                raise NotificationRuleError("Same-currency transfers must have matching amounts.")
        except NotificationRuleError as exc:
            errors.append(("destination_amount", str(exc)))
            destination_amount = None

    raw_fee = value("fee", mapping.fee)
    fee: Decimal | None = None
    if raw_fee is not None:
        try:
            fee = parse_amount(
                raw_fee,
                decimal_separator=mapping.decimal_separator,
                grouping_separator=mapping.grouping_separator,
            )
            if fee < 0:
                raise NotificationRuleError("Fee cannot be negative.")
        except NotificationRuleError as exc:
            errors.append(("fee", str(exc)))
            fee = None

    raw_fee_currency = value("fee_currency", mapping.fee_currency)
    fee_currency: str | None = None
    if raw_fee_currency is not None:
        try:
            fee_currency = currency_code(
                dict(mapping.currency_symbols).get(raw_fee_currency, raw_fee_currency)
            )
        except LedgerError:
            errors.append(("fee_currency", "Map the fee currency to a three-letter code."))
    elif fee is not None and fee > 0:
        fee_currency = currency

    raw_fee_mode = value("fee_mode", mapping.fee_mode)
    fee_mode: Literal["added", "deducted"] | None = None
    if raw_fee_mode is not None:
        if raw_fee_mode in ("added", "deducted"):
            fee_mode = raw_fee_mode
        else:
            errors.append(("fee_mode", "Fee mode must be added or deducted."))
    elif fee is not None and fee > 0:
        fee_mode = "added"

    category = value("category", mapping.category, required=kind in ("expense", "income"))
    if category is not None:
        category_entry = next((item for item in ledger.categories if item.id == category), None)
        root = "Expenses:" if kind == "expense" else "Income:" if kind == "income" else None
        if (
            category_entry is None
            or not ledger.category_active(category)
            or (root is not None and not category.startswith(root))
        ):
            errors.append(("category", "Category is unavailable for this transaction type."))
        elif (
            transaction_date is not None and transaction_date < category_entry.opened
        ) or category_entry.closed_by(transaction_date or today):
            errors.append(("category", "Category is not open on this date."))

    payee = value("payee", mapping.payee)
    if payee is not None:
        try:
            payee = display_name(payee)
        except LedgerError:
            errors.append(("payee", "Payee is invalid."))
    description = value("description", mapping.description)
    if description is not None:
        try:
            description = description_text(description)
        except LedgerError:
            errors.append(("description", "Description is invalid."))
    return Draft(
        kind,
        amount,
        currency,
        account,
        destination,
        destination_amount,
        fee,
        fee_currency,
        fee_mode,
        category,
        payee,
        description,
        transaction_date,
        transaction_time,
        tuple(errors),
    )
