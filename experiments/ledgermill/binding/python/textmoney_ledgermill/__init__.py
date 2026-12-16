"""Experimental binding over pinned upstream Ledgermill (issue #104).

Not a TextMoney dependency: built on demand by ``uv run inv ledgermill-build``. Numbers arrive as
decimal strings and become ``Decimal``; spans are UTF-8 byte offsets into the text as given.
"""

from collections.abc import Iterable, Mapping
from datetime import date
from decimal import Decimal

from ._native import (  # pyright: ignore[reportMissingModuleSource]
    LEDGERMILL_VERSION,
    PARSER_VERSION,
    Loaded,
    load,
    parse_syntax,
)

__all__ = [
    "LEDGERMILL_VERSION",
    "PARSER_VERSION",
    "Loaded",
    "balances",
    "decode_value",
    "number",
    "errors",
    "load",
    "load_text",
    "parse_syntax",
]

Balance = dict[tuple[str, str], Decimal]


def load_text(
    text: str,
    name: str = "main.beancount",
    *,
    syntax: bool = True,
    rows: bool = False,
) -> Loaded:
    """Load one in-memory Beancount file; ``rows=True`` also builds variant E's ready rows.

    ``name`` is only reported back (in findings); the file is read as Beancount whatever it is
    called, and the engine pass and the syntax pass run one after the other.
    """
    return load([(name, text)], syntax=syntax, rows=rows)


def balances(postings: Iterable[tuple[str, str, str, str, str, int]]) -> Balance:
    """Exact per-account, per-currency sums of flat postings, zeros dropped.

    Python's default decimal context (28 digits) is the one Beancount sums with.
    """
    totals: Balance = {}
    for _, account, currency, number, _, _ in postings:
        key = (account, currency)
        totals[key] = totals.get(key, Decimal(0)) + Decimal(number)
    return {key: value for key, value in totals.items() if value}


def errors(findings: Iterable[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The findings that make a ledger invalid."""
    return [finding for finding in findings if finding["severity"] == "error"]


def number(text: str) -> Decimal:
    """A number from the syntax pass: a literal, or ``=`` and a parenthesised expression.

    Expressions are evaluated here, in the default decimal context (28 digits), which is what
    Beancount and the current TextMoney parser use. Only the binding's own output is accepted.
    """
    if not text.startswith("="):
        return Decimal(text)
    tokens = text[1:].split()
    position = 0

    def term() -> Decimal:
        nonlocal position
        token = tokens[position]
        position += 1
        if token != "(":
            return Decimal(token)
        if tokens[position] == "-":
            position += 1
            value = -term()
        else:
            left = term()
            operator = tokens[position]
            position += 1
            right = term()
            if operator == "+":
                value = left + right
            elif operator == "-":
                value = left - right
            elif operator == "*":
                value = left * right
            elif operator == "/":
                value = left / right
            else:
                raise ValueError(f"Unknown operator {operator!r}.")
        if tokens[position] != ")":
            raise ValueError("Unbalanced expression.")
        position += 1
        return value

    try:
        value = term()
    except RecursionError:
        # The parser accepts a chain far deeper than Python can recurse; refuse it like any other
        # expression that cannot be evaluated.
        raise ArithmeticError("Expression is nested too deeply.") from None
    if position != len(tokens):
        raise ValueError("Trailing expression tokens.")
    return value


def decode_value(value: tuple[str, str]) -> object:
    """A metadata or custom value from the syntax pass, as a Python value.

    ``amount`` becomes ``(Decimal, currency)``; accounts, currencies, tags and links stay strings.
    """
    kind, text = value
    if kind == "string" or kind in {"currency", "account", "tag", "link"}:
        return text
    if kind == "bool":
        return text == "TRUE"
    if kind == "null":
        return None
    if kind == "number":
        return number(text)
    if kind == "date":
        return date.fromisoformat(text)
    if kind == "amount":
        amount, currency = text.rsplit(" ", 1)
        return number(amount), currency
    raise ValueError(f"Unknown metadata value type {kind!r}.")
