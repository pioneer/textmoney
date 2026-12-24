"""`option`, `include`, `plugin` and `pushtag`-like statements, read from the text itself.

It imports no accounting engine, so journals of several files open in builds without one.
`blankable` says which statements of such a journal may be hidden from the reader, because
Beancount accepts them and does nothing with them.
"""

import re
import unicodedata
from dataclasses import dataclass

from app.domain.ledger import CURRENCY_SYNTAX

_PRAGMA_WORDS = rb"(?:option|include|plugin|pushtag|poptag|pushmeta|popmeta)(?![\w-])"
_PRAGMA_LINE = re.compile(rb"^" + _PRAGMA_WORDS, re.MULTILINE)
# Strings, comments and ignored heading lines are matched so that a word inside them is not.
_PRAGMA = re.compile(
    rb'"(?:[^"\\]|\\.)*"|;[^\n]*|^[*#:!&%?][^\n]*|^(?P<pragma>' + _PRAGMA_WORDS + rb")",
    re.MULTILINE | re.DOTALL,
)
_OPTION = re.compile(rb'option\s*"((?:[^"\\]|\\.)*)"\s*"((?:[^"\\]|\\.)*)"')
_ARGUMENT = re.compile(rb'[ \t]*"((?:[^"\\]|\\.)*)"', re.DOTALL)
# What may follow the last argument: spaces and a comment, then the end of the line.
_TAIL = re.compile(rb"[ \t]*(?:;[^\r\n]*)?(?=\r?\n|\r?\Z)")
_ARGUMENTS = {"include": (1,), "plugin": (1, 2), "option": (2,)}

# What an included file may set: Beancount takes these there and ignores them.
_ANY_VALUE = frozenset(
    {
        "title",
        "conversion_currency",
        "documents",
        "render_commas",
        "long_string_maxlines",
        "infer_tolerance_from_cost",
        "use_precise_interpolation",
        "insert_pythonpath",
    }
)
_ACCOUNT_VALUE = frozenset(
    {
        "account_previous_balances",
        "account_previous_earnings",
        "account_previous_conversions",
        "account_current_earnings",
        "account_current_conversions",
        "account_unrealized_gains",
        "account_rounding",
    }
)
_CHOICES = {
    "booking_method": frozenset(
        {"STRICT", "STRICT_WITH_SIZE", "NONE", "AVERAGE", "FIFO", "LIFO", "HIFO"}
    ),
    "plugin_processing_mode": frozenset({"raw", "default"}),
}
_NUMBER = r"[0-9]+(?:\.[0-9]+)?"


@dataclass(frozen=True)
class Pragma:
    """One such statement. `start` and `end` are byte offsets; `line` counts from 1."""

    kind: str
    line: int
    start: int
    option: tuple[str, str] | None = None
    # The quoted name of a well formed `include`.
    include: str | None = None
    # Where the statement ends, without its line break; quoted text may span lines.
    end: int = 0
    # The arguments the directive takes, and after them only spaces, tabs and a comment.
    well_formed: bool = False


def pragmas(data: bytes) -> list[Pragma]:
    last = -1
    for candidate in _PRAGMA_LINE.finditer(data):
        last = candidate.start()
    found: list[Pragma] = []
    line, counted = 1, 0
    for match in _PRAGMA.finditer(data):
        start = match.start()
        if start > last:
            break
        if match["pragma"] is None:
            continue
        line, counted = line + data.count(b"\n", counted, start), start
        kind = match["pragma"].decode()
        option = None
        if kind == "option" and (values := _OPTION.match(data, start)):
            option = (_unescaped(values[1]), _unescaped(values[2]))
        arguments: list[bytes] = []
        position = match.end()
        while argument := _ARGUMENT.match(data, position):
            arguments.append(argument[1])
            position = argument.end()
        tail = _TAIL.match(data, position)
        well_formed = tail is not None and len(arguments) in _ARGUMENTS.get(kind, ())
        if tail is not None:
            end = tail.end()
        else:
            newline = data.find(b"\n", position)
            end = len(data) if newline < 0 else newline
        include = _unescaped(arguments[0]) if well_formed and kind == "include" else None
        found.append(Pragma(kind, line, start, option, include, end, well_formed))
    return found


def _unescaped(value: bytes) -> str:
    return re.sub(r"\\(.)", r"\1", value.decode("utf-8"), flags=re.DOTALL)


def _leaf_account(value: str) -> bool:
    """A valid account name without its root, by Beancount's syntax."""
    return all(
        part
        and unicodedata.category(part[0]) in ("Lu", "Nd")
        and all(
            char == "-"
            or unicodedata.category(char) == "Nd"
            or unicodedata.category(char)[0] == "L"
            for char in part[1:]
        )
        for part in value.split(":")
    )


def _accepted_option(key: str, value: str) -> bool:
    """Whether Beancount takes this option in an included file without any error."""
    if key in _ANY_VALUE:
        return True
    if key in _ACCOUNT_VALUE:
        return _leaf_account(value)
    if key in _CHOICES:
        return value in _CHOICES[key]
    if key == "tolerance_multiplier":
        return re.fullmatch(_NUMBER, value) is not None
    if key == "inferred_tolerance_default":
        currency, separator, number = value.rpartition(":")
        return (
            bool(separator)
            and (currency == "*" or CURRENCY_SYNTAX.fullmatch(currency) is not None)
            and re.fullmatch(_NUMBER, number) is not None
        )
    return False


def blankable(pragma: Pragma, *, main: bool) -> bool:
    """Whether the reader may be given spaces in place of this statement.

    Only what Beancount accepts and ignores: anything else stays, so that the reader refuses it
    at its own line. In an included file `operating_currency` stays too, as it counts.
    """
    if not pragma.well_formed:
        return False
    if pragma.kind == "include":
        return True
    if main:
        return False
    if pragma.kind == "plugin":
        return True
    return pragma.option is not None and _accepted_option(*pragma.option)
