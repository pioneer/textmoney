"""Compare the accounting engine that ships in the apps with official Beancount.

Seeded random journals, small random edits of them and the hand-written journals in
``tests/fixtures/engine_check`` are loaded by official Beancount (the oracle), by the packaged
``textmoney_engine`` and by the app's own reader on top of it. Each journal ends in one outcome:

* ``same``: the same verdict, the same postings, the same failing balance checks;
* ``known``: a difference listed in ``KNOWN`` below, each with its reason;
* ``new``: a difference nobody has looked at yet, to be fixed or added to ``KNOWN``;
* ``failure``: a crash, or balances that differ from Beancount without any error.

A journal Beancount itself cannot read (it raises) is ``skipped``: there is nothing to compare.

A second pass rewrites each generated journal the way people write one by hand (``FORMS``), with
the same meaning, and checks it again. It is reported apart, under ``hand-written``. A rewrite that
Beancount reads differently from the original is a ``failure`` of the rewrite itself.

Journals are synthetic. Usage and the checklist are in docs/testing.md; run it with
``uv run inv engine-check``. It exits with 1 on any ``new`` or ``failure``.
"""

import argparse
import json
import logging
import random
import re
import shutil
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CURATED = ROOT / "tests/fixtures/engine_check"
FIXTURE = ROOT / "tests/fixtures/compatibility.beancount"
OUTPUT = ROOT / "build/engine-check"
# Generated dates span 2026, so about half the journals hold transactions after today.
TODAY = date(2026, 7, 1)
CURRENCIES = ("EUR", "USD", "UAH", "BRK.B")
BOOKINGS = ("FIFO", "LIFO", "HIFO", "STRICT")
# Options TextMoney opens, besides `operating_currency`. `documents` is left out: Beancount reports
# a folder that does not exist, and the engine opens no files.
OPTIONS = (
    'option "render_commas" "TRUE"',
    'option "booking_method" "FIFO"',
    'option "conversion_currency" "NOTHING"',
    'option "account_rounding" "Equity:Rounding"',
)
Key = tuple[str, str]
Row = tuple[str, str, str, Decimal, Decimal | None, str | None]


@dataclass(frozen=True)
class Known:
    """A difference that is understood and accepted. ``where`` is ``engine`` or ``app``."""

    where: str
    signature: str
    reason: str


KNOWN = (
    Known(
        "engine",
        "lot-order",
        "Lots bought on the same day are sold in a different order from Beancount's. "
        "TextMoney refuses cost lots, so this cannot reach a user.",
    ),
    Known(
        "engine",
        "unsupported-syntax:number-too-large",
        "A number over 28 digits is refused; Beancount reads any length.",
    ),
    Known(
        "engine",
        "accepts-invalid-DocumentError",
        "Beancount reports a `document` whose file does not exist; the engine opens no files.",
    ),
    Known(
        "app",
        "accepts-invalid-DocumentError",
        "Beancount reports a `document` whose file does not exist; TextMoney opens no files.",
    ),
    Known(
        "app",
        "cost-lots",
        "TextMoney refuses shares or currency bought at a recorded cost, with either engine.",
    ),
    Known("app", "fewer-than-two-postings", "TextMoney wants two explicit postings in an entry."),
    Known("app", "time-value", "TextMoney reads `time` only as a quoted local HH:MM or HH:MM:SS."),
    Known(
        "app",
        "posting-structure",
        "TextMoney refuses a posting layout it cannot show as one money movement.",
    ),
    Known(
        "app",
        "multicurrency-entry",
        "TextMoney refuses an entry in several currencies without an exchange price (#148).",
    ),
    Known(
        "app",
        "amount-limits",
        "TextMoney keeps amounts to 12 integer digits, and to two decimals with the established "
        "reader.",
    ),
)


@dataclass
class Result:
    """What one reader made of a journal."""

    errors: set[int] = field(default_factory=set)
    kinds: set[str] = field(default_factory=set)
    failed: set[int] = field(default_factory=set)
    rows: Counter[Row] = field(default_factory=Counter)
    refusal: str = ""
    crash: str = ""
    lots_same_day: bool = False

    @property
    def balances(self) -> dict[Key, Decimal]:
        totals: dict[Key, Decimal] = defaultdict(Decimal)
        for _, account, currency, number, _, _ in self.rows.elements():
            totals[account, currency] += number
        return {key: value for key, value in totals.items() if value}


@dataclass(frozen=True)
class Outcome:
    kind: str  # same, known, new, failure
    signature: str = ""
    detail: str = ""

    @property
    def label(self) -> str:
        return self.kind if not self.signature else f"{self.kind}: {self.signature}"


def official(text: str) -> Result:
    from beancount import loader
    from beancount.core import data
    from beancount.core.interpolate import BalanceError

    loader.initialize(use_cache=False)
    entries, errors, _ = loader.load_string(text)
    result = Result()
    for error in errors:
        line = int((getattr(error, "source", None) or {}).get("lineno") or 0)
        # A failed check names the difference; the other balance errors are refusals.
        if isinstance(error, BalanceError) and error.message.startswith("Balance failed"):
            result.failed.add(line)
        else:
            result.errors.add(line)
            result.kinds.add(type(error).__name__)
    bought: dict[tuple[str, str, date], set[object]] = defaultdict(set)
    for entry in entries:
        if not isinstance(entry, data.Transaction):
            continue
        posting: Any
        for posting in entry.postings:
            cost, units = posting.cost, posting.units
            result.rows[
                (
                    entry.date.isoformat(),
                    posting.account,
                    units.currency,
                    units.number,
                    cost.number if cost is not None else None,
                    cost.currency if cost is not None else None,
                )
            ] += 1
            if cost is not None and units.number > 0:
                bought[posting.account, units.currency, entry.date].add((cost.number, cost.label))
    result.lots_same_day = any(len(lots) > 1 for lots in bought.values())
    return result


def engine(text: str) -> Result:
    """The packaged engine on the copy of the journal the app gives it."""
    import textmoney_engine

    from app.infrastructure.engine_text import engine_text

    result = Result()
    try:
        # What the app hands the engine: the same lines, a few tokens written the engine's way.
        loaded = textmoney_engine.load_text(engine_text(text).text)
        for finding in loaded.findings():
            if finding["severity"] != "error":
                continue
            line = int(finding["line"] or 0)
            if finding["code"] == "assertion-failed":
                result.failed.add(line)
                continue
            result.errors.add(line)
            code = str(finding["code"])
            if code == "engine-panic":
                result.crash = code
            if code == "unsupported-syntax":
                code += ":" + str(json.loads(finding["details"]).get("construct"))
            result.refusal = result.refusal or code
        for transaction in loaded.transactions():
            for posting in transaction["postings"]:
                for amount in posting["amounts"]:
                    lot = amount["lot"]
                    cost = lot[0] if lot is not None and lot[0] is not None else None
                    result.rows[
                        (
                            transaction["date"],
                            posting["account"],
                            amount["currency"],
                            Decimal(amount["number"]),
                            Decimal(cost[0]) if cost else None,
                            cost[1] if cost else None,
                        )
                    ] += 1
    except Exception as exc:
        result.crash = type(exc).__name__
    return result


def app(text: str) -> Result:
    """The reader the app opens journals with, on top of the packaged engine."""
    from app.domain.ledger import JournalRefused
    from app.infrastructure.ledgermill_journal import LedgermillReader

    result = Result()
    try:
        ledger = LedgermillReader(today=lambda: TODAY).parse(text)
    except JournalRefused as refusal:
        result.errors.add(refusal.line or 0)
        result.refusal = refusal_signature(str(refusal))
        return result
    except Exception as exc:
        result.crash = type(exc).__name__
        return result
    for check in ledger.balance_checks:
        if check.failed:
            result.failed.add(check.line)
    for transaction in ledger.transactions:
        for posting in transaction.postings:
            result.rows[
                (
                    transaction.date.isoformat(),
                    posting.account,
                    posting.currency,
                    posting.amount,
                    None,
                    None,
                )
            ] += 1
    return result


def refusal_signature(message: str) -> str:
    """The kind of a refusal, from its wording and not from its line, names or numbers."""
    reason = message.split(": ", 1)[-1].lower().split(".")[0]
    for needle, name in (
        ("lot", "cost-lots"),
        ("2 decimals", "amount-limits"),
        ("12 integer digits", "amount-limits"),
        ("at least two explicit postings", "fewer-than-two-postings"),
        ("time must be", "time-value"),
        ("posting structure", "posting-structure"),
        ("multicurrency", "multicurrency-entry"),
    ):
        if needle in reason:
            return name
    return re.sub(r"[^a-z ]+", "", reason)[:48].strip()


def without_cost(rows: Counter[Row]) -> Counter[Row]:
    return Counter({(*row[:4], None, None): count for row, count in rows.items()})


def classify_engine(oracle: Result, found: Result) -> Outcome:
    if found.crash:
        return Outcome("failure", "crash", found.crash)
    if found.errors and oracle.errors:
        return Outcome("same")
    if found.errors:
        signature = found.refusal or "refused"
        if any(k.where == "engine" and k.signature == signature for k in KNOWN):
            return Outcome("known", signature)
        return Outcome("new", f"refuses-valid-{signature}")
    if oracle.errors:
        signature = "accepts-invalid-" + "-".join(sorted(oracle.kinds))
        if any(k.where == "engine" and k.signature == signature for k in KNOWN):
            return Outcome("known", signature)
        return Outcome("new", signature)
    return compare_postings(oracle, found, "engine")


def classify_app(oracle: Result, found: Result, hand_written: bool) -> Outcome:
    if found.crash:
        return Outcome("failure", "crash", found.crash)
    if found.errors:
        if oracle.errors:
            return Outcome("same")
        if any(k.where == "app" and k.signature == found.refusal for k in KNOWN) and (
            not hand_written
        ):
            return Outcome("known", found.refusal)
        return Outcome("new", f"refuses-valid-{found.refusal}")
    if oracle.errors:
        signature = "accepts-invalid-" + "-".join(sorted(oracle.kinds))
        if any(k.where == "app" and k.signature == signature for k in KNOWN):
            return Outcome("known", signature)
        return Outcome("new", signature)
    return compare_postings(oracle, found, "app")


def compare_postings(oracle: Result, found: Result, where: str) -> Outcome:
    rows = without_cost(oracle.rows) if where == "app" else oracle.rows
    if found.failed != oracle.failed:
        return Outcome(
            "failure",
            "balance-checks-differ",
            f"Beancount fails checks at lines {sorted(oracle.failed)}, "
            f"the engine at {sorted(found.failed)}.",
        )
    if found.rows == rows:
        return Outcome("same")
    if oracle.lots_same_day:
        return Outcome("known", "lot-order")
    if found.balances != Result(rows=rows).balances:
        return Outcome("failure", "balances-differ", balance_difference(rows, found))
    return Outcome("new", "postings-differ")


def balance_difference(rows: Counter[Row], found: Result) -> str:
    expected, actual = Result(rows=rows).balances, found.balances
    for key in sorted(set(expected) | set(actual)):
        if expected.get(key) != actual.get(key):
            return (
                f"{key[0]} {key[1]}: Beancount {expected.get(key, 0)}, engine {actual.get(key, 0)}"
            )
    return ""


def check(text: str, hand_written: bool = False) -> list[tuple[str, Outcome]]:
    try:
        oracle = official(text)
    except Exception as exc:
        # Beancount itself fails on some hostile text; nothing can be compared then.
        skipped = Outcome("skipped", "beancount-" + type(exc).__name__)
        return [("engine", skipped), ("app", skipped)]
    return [
        ("engine", classify_engine(oracle, engine(text))),
        ("app", classify_app(oracle, app(text), hand_written)),
    ]


def worst(outcomes: list[tuple[str, Outcome]]) -> Outcome:
    order = {"failure": 4, "new": 3, "known": 2, "skipped": 1, "same": 0}
    return max((o for _, o in outcomes), key=lambda o: order[o.kind])


# --- generated journals -------------------------------------------------------------------


def amount(rng: random.Random, places: int | None = None, wide: bool = False) -> Decimal:
    """A positive amount; two decimals at most, and more only in a ``wide`` journal."""
    places = (
        rng.choice((0, 1, 2, 2, 2, 3) if wide else (0, 1, 2, 2, 2)) if places is None else places
    )
    return Decimal(rng.randint(1, 50_000)).scaleb(-places)


def generate(rng: random.Random) -> str:
    """A journal mixing what TextMoney writes with what other Beancount users write."""
    # TextMoney refuses lots, so most journals keep to what it opens and the engine alone is
    # compared on the rest. Amounts beyond two decimals open with the new engine, as in any journal.
    with_lots, wide = rng.random() < 0.25, rng.random() < 0.15
    lines = ['option "operating_currency" "EUR"']
    if rng.random() < 0.15:
        lines.append(rng.choice(OPTIONS))
    # An account name has no dot: `BRK.B` is held in `Assets:Cash:BRK-B`.
    cash = {currency: f"Assets:Cash:{currency.replace('.', '-')}" for currency in CURRENCIES}
    code_of = {account: currency for currency, account in cash.items()}
    brokers = {booking: f"Assets:Broker:{booking.title()}" for booking in BOOKINGS}
    lines += [f"2025-01-01 open {account} {currency}" for currency, account in cash.items()]
    if with_lots:
        lines += [
            f'2025-01-01 open {account} SYNA "{booking}"' for booking, account in brokers.items()
        ]
    lines += [
        "2025-01-01 open Expenses:Food",
        "2025-01-01 open Expenses:Fees",
        "2025-01-01 open Income:Salary",
        "2025-01-01 open Income:Gains",
        "2025-01-01 open Equity:Opening-Balances",
        "2025-01-01 open Equity:Transfers",
        "2025-01-01 commodity SYNA",
    ]
    totals: dict[str, Decimal] = defaultdict(Decimal)
    lots: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    day = 1
    pads = 0
    for index in range(rng.randint(5, 40)):
        day += rng.choice((0, 0, 1, 2))
        date_ = f"2026-{1 + (day // 28) % 12:02d}-{1 + day % 28:02d}"
        header = f'{date_} * "Payee {index}" "Entry {index}"'
        if rng.random() < 0.2:
            header += f" #tag{rng.randint(1, 3)}"
        if rng.random() < 0.15:
            header += f" ^link-{rng.randint(1, 3)}"
        body = []
        if rng.random() < 0.3:
            body.append(f'  time: "{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}"')
        kind = rng.random()
        currency = rng.choice(CURRENCIES)
        account = cash[currency]
        if kind < 0.25:
            value = amount(rng, wide=wide)
            body.append(f"  Expenses:Food {value} {currency}")
            body.append(
                f"  {account}" if rng.random() < 0.5 else f"  {account} -{value} {currency}"
            )
            totals[account] -= value
        elif kind < 0.4:
            value = amount(rng)
            # Money arrives from an income category or from an equity account TextMoney only reads.
            source = rng.choice(("Income:Salary", "Equity:Transfers"))
            body += [f"  {account} {value} {currency}", f"  {source} -{value} {currency}"]
            totals[account] += value
        elif kind < 0.5:
            # A calculation, and a posting that leaves out its currency or its whole amount.
            numerator = rng.randint(1, 999)
            divisor = rng.choice((3, 7, 8, 9) if wide else (2, 4, 5, 10, 20, 25))
            value = Decimal(numerator) / Decimal(divisor)
            body += [f"  Expenses:Fees ({numerator}/{divisor}) {currency}", f"  {account}"]
            totals[account] -= value
        elif kind < 0.62:
            target = rng.choice([c for c in CURRENCIES if c != currency])
            units = amount(rng, 2 if wide else 0)
            rate = amount(rng, rng.choice((2, 4)) if wide else 2)
            if rng.random() < 0.5:
                price, weight = f"@ {rate} {target}", units * rate
            else:
                weight = amount(rng, 2)
                price = f"@@ {weight} {target}"
            body += [f"  {account} -{units} {currency} {price}", f"  {cash[target]}"]
            totals[account] -= units
            totals[cash[target]] += weight
        elif kind < 0.72:
            # Three postings: a split with one amount left out.
            first, second = amount(rng, 2), amount(rng, 2)
            body += [
                f"  Expenses:Food {first} {currency}",
                f"  Expenses:Fees {second} {currency}",
                f"  {account}",
            ]
            totals[account] -= first + second
        elif not with_lots:
            value = amount(rng)
            body += [f"  Expenses:Fees {value} {currency}", f"  {account}"]
            totals[account] -= value
        elif kind < 0.86 or not any(lots.values()):
            booking = rng.choice(BOOKINGS)
            units, cost = Decimal(rng.randint(1, 20)), amount(rng, 2)
            label = f', "lot{index}"' if booking == "STRICT" else ""
            body += [
                f"  {brokers[booking]} {units} SYNA {{{cost} EUR{label}}}",
                "  Assets:Cash:EUR",
            ]
            lots[booking].append((f"lot{index}", units))
            totals["Assets:Cash:EUR"] -= units * cost
        else:
            booking = rng.choice([name for name, held in lots.items() if held])
            label, available = rng.choice(lots[booking])
            held = sum((units for _, units in lots[booking]), Decimal(0))
            # One sale in ten asks for more than is held: an error both engines must report.
            limit = available if booking == "STRICT" else held
            units = limit + 1 if rng.random() < 0.1 else Decimal(rng.randint(1, int(limit)))
            spec = f'{{"{label}"}}' if booking == "STRICT" else "{}"
            sale = amount(rng, 2)
            body += [
                f"  {brokers[booking]} -{units} SYNA {spec} @ {sale} EUR",
                f"  Assets:Cash:EUR {units * sale} EUR",
                "  Income:Gains",
            ]
            if units <= limit:
                if booking == "STRICT":
                    lots[booking] = [
                        (name, held - units if name == label else held)
                        for name, held in lots[booking]
                        if name != label or held > units
                    ]
                else:
                    remaining = held - units
                    lots[booking] = [("rest", remaining)] if remaining else []
                totals["Assets:Cash:EUR"] += units * sale
        lines += ["", header, *body]
        if rng.random() < 0.12:
            target = rng.choice(list(cash.values()))
            right = totals[target] if rng.random() < 0.85 else totals[target] + Decimal("0.01")
            # A balance checks the start of its day, so it is dated the day after.
            after = f"2026-{1 + ((day + 1) // 28) % 12:02d}-{1 + (day + 1) % 28:02d}"
            # Calculations leave long fractions; a written balance is rounded, so give it room.
            number = f"{right:.2f}"
            tolerance = " ~ 0.01" if rng.random() < 0.5 else ""
            lines += [
                "",
                f"{after} balance {target} {number}{tolerance} {code_of[target]}",
            ]
        if rng.random() < 0.04 and pads < 2:
            pads += 1
            target = rng.choice(list(cash.values()))
            before = f"2026-{1 + (day // 28) % 12:02d}-{1 + day % 28:02d}"
            after = f"2026-{1 + ((day + 1) // 28) % 12:02d}-{1 + (day + 1) % 28:02d}"
            source = rng.choice(("Equity:Opening-Balances", "Equity:Transfers"))
            lines += [
                "",
                f"{before} pad {target} {source}",
                f"{after} balance {target} {amount(rng, 2)} {code_of[target]}",
            ]
        if rng.random() < 0.05:
            lines += ["", f"{date_} price SYNA {amount(rng, 2)} EUR"]
        if rng.random() < 0.03:
            lines += ["", f"{date_} close {rng.choice(list(cash.values()))}"]
        if rng.random() < 0.03:
            lines += ["", f'{date_} query "saved-{index}" "SELECT account, sum(position)"']
    return "\n".join(lines) + "\n"


def mutate(rng: random.Random, text: str) -> str:
    """One small edit that often leaves a journal Beancount still reads, with other balances."""
    lines = text.split("\n")
    if len(lines) < 4:
        return text
    at = rng.randrange(len(lines))
    choice = rng.randrange(8)
    if choice == 0:
        del lines[at]
    elif choice == 1:
        lines.insert(at, lines[at])
    elif choice == 2 and at + 1 < len(lines):
        lines[at], lines[at + 1] = lines[at + 1], lines[at]
    elif choice == 3:
        lines[at] = re.sub(r"\d+", lambda m: str(int(m.group()) + 1), lines[at], count=1)
    elif choice == 4:
        lines[at] = re.sub(r"-?\d+(\.\d+)?", lambda m: f"({m.group()} * 2)", lines[at], count=1)
    elif choice == 5:
        lines[at] = re.sub(r"\b[A-Z]{3}\b", rng.choice(CURRENCIES), lines[at], count=1)
    elif choice == 6:
        lines[at] = lines[at].replace("Assets:Cash:", "Assets:Cash:", 1).rstrip() + "  ; note"
    else:
        lines[at] = lines[at].lstrip() if lines[at].startswith("  ") else "  " + lines[at]
    return "\n".join(lines)


def journal_at(seed: int, index: int) -> str:
    """Journal ``index`` of ``seed``, rebuilt from the two numbers alone."""
    rng = random.Random(f"{seed}:{index}")
    text = generate(rng)
    for _ in range(rng.choice((0, 0, 1, 2))):
        text = mutate(rng, text)
    return text


# --- hand-written forms -------------------------------------------------------------------

HAND = "hand-written "
# Directives the random journals do not hold, so that the forms reach them too.
HAND_EXTRAS = (
    '2026-01-02 custom "budget" Expenses:Food "monthly" 100.00 EUR\n  since: 2026-01-02\n'
    "2026-01-03 price USD 0.90 EUR\n  seen: 2026-01-03\n"
    '2026-01-04 note Expenses:Food "Statement"\n  filed: 2026-01-04\n'
    '2026-01-05 custom "reviewed" 2026-01-05 "by hand"\n'
)
HEADINGS = ("* Accounts", "# Accounts", "#+STARTUP: showall")
# Quoted text and dates. Comments and heading lines are taken whole, so that neither a quote nor a
# date inside one counts.
_TOKEN = re.compile(
    r"""(?P<quoted>"(?:[^"\\]|\\[\s\S])*")|;[^\n]*|^[*:#!&%?][^\n]*"""
    r"|(?P<date>(?<![^ \t\n])[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}(?![^ \t\r\n]))",
    re.MULTILINE,
)
_CHARACTER = re.compile(r"\\[\s\S]|[\s\S]")
_OPERATING_CURRENCY = re.compile(
    r'^(option[ \t]+"operating_currency"[ \t]+)("[^"\n]*")', re.MULTILINE
)


def rewrite_tokens(text: str, kind: str, change: Callable[[str], str]) -> str:
    """``text`` with ``change`` applied to every token of ``kind``: ``quoted`` or ``date``."""
    return _TOKEN.sub(lambda m: change(m[0]) if m.lastgroup == kind else m[0], text)


def with_heading(text: str, rng: random.Random) -> str:
    # Beancount refuses a heading followed by an indented line.
    return text if text.startswith((" ", "\t")) else f"{rng.choice(HEADINGS)}\n{text}"


def short_dates(text: str, rng: random.Random) -> str:
    return rewrite_tokens(text, "date", lambda date_: re.sub(r"([-/])0", r"\1", date_))


def slash_dates(text: str, rng: random.Random) -> str:
    return rewrite_tokens(text, "date", lambda date_: date_.replace("-", "/"))


def backslashes(text: str, rng: random.Random) -> str:
    """One backslash before an ordinary character of each quoted text that has one.

    ``\\q`` is read as ``q``. Left out: the codes Beancount reads as other characters
    (``b f n r t``) and those the app refuses on purpose (``0``-``7``, ``u v x``).
    """

    def escape(quoted: str) -> str:
        places = [
            m.start()
            for m in _CHARACTER.finditer(quoted, 1, len(quoted) - 1)
            if m[0] in ("8", "9", " ") or (m[0].isalpha() and m[0] not in "bfnrtuvx")
        ]
        if not places:
            return quoted
        at = rng.choice(places)
        return quoted[:at] + "\\" + quoted[at:]

    return rewrite_tokens(text, "quoted", escape)


def lowercase_currency(text: str, rng: random.Random) -> str:
    return _OPERATING_CURRENCY.sub(lambda m: m[1] + m[2].lower(), text)


def crlf(text: str, rng: random.Random) -> str:
    return text.replace("\r\n", "\n").replace("\n", "\r\n")


# In the order they are applied: the currency is found before a backslash enters its option line.
FORMS: dict[str, Callable[[str, random.Random], str]] = {
    "short-dates": short_dates,
    "slash-dates": slash_dates,
    "lowercase-currency": lowercase_currency,
    "backslashes": backslashes,
    "heading": with_heading,
    "crlf": crlf,
}


def rewrite(text: str, rng: random.Random, forms: Iterable[str] = ()) -> str:
    """``text`` in the named ``forms``, or in a random choice of them; the meaning is kept."""
    chosen = set(forms) or {name for name in FORMS if rng.random() < 0.5}
    chosen = chosen or {rng.choice(list(FORMS))}
    for name, apply in FORMS.items():
        if name in chosen:
            text = apply(text, rng)
    return text


def hand_journal_at(seed: int, index: int) -> tuple[str, str]:
    """Journal ``index`` of ``seed`` with ``HAND_EXTRAS``, and the same written by hand."""
    base = journal_at(seed, index) + "\n" + HAND_EXTRAS
    return base, rewrite(base, random.Random(f"{seed}:{index}:hand"))


def classify_rewrite(before: Result, after: Result, added: int) -> Outcome:
    """Whether Beancount reads the rewritten journal as it reads the original.

    ``added`` is the number of lines the rewrite put above the original's first line.
    """
    changed = [
        name
        for name, differs in (
            ("verdict", before.kinds != after.kinds or bool(before.errors) != bool(after.errors)),
            ("postings", before.rows != after.rows),
            ("balance checks", {line + added for line in before.failed} != after.failed),
        )
        if differs
    ]
    if changed:
        return Outcome("failure", "meaning-changed", ", ".join(changed))
    return Outcome("same")


def check_rewrite(base: str, rewritten: str) -> list[tuple[str, Outcome]]:
    try:
        before = official(base)
    except Exception as exc:
        skipped = Outcome("skipped", "beancount-" + type(exc).__name__)
        return [(HAND + where, skipped) for where in ("rewrite", "engine", "app")]
    try:
        after = official(rewritten)
    except Exception as exc:
        # It reads the original, so the rewrite changed what it says.
        detail = f"Beancount raises {type(exc).__name__}"
        return [(HAND + "rewrite", Outcome("failure", "meaning-changed", detail))]
    return [
        (
            HAND + "rewrite",
            classify_rewrite(before, after, rewritten.count("\n") - base.count("\n")),
        ),
        (HAND + "engine", classify_engine(after, engine(rewritten))),
        (HAND + "app", classify_app(after, app(rewritten), hand_written=False)),
    ]


def journal_named(source: str) -> str:
    """The generated journal ``SEED:INDEX``, or its hand-written form ``SEED:INDEX:hand``."""
    seed, index, *form = source.split(":")
    if not form:
        return journal_at(int(seed), int(index))
    if form != ["hand"]:
        raise ValueError("A journal is named SEED:INDEX or SEED:INDEX:hand.")
    return hand_journal_at(int(seed), int(index))[1]


def curated() -> Iterator[tuple[str, str]]:
    for path in sorted(CURATED.glob("*.beancount")):
        # Read as bytes: a journal with Windows line endings must reach the readers as written.
        yield path.name, path.read_bytes().decode("utf-8")
    yield FIXTURE.name, FIXTURE.read_bytes().decode("utf-8")


# --- running ------------------------------------------------------------------------------


Checked = list[tuple[str, list[tuple[str, Outcome]]]]  # each journal's name and outcomes


def run_chunk(seed: int, indexes: list[int]) -> Checked:
    logging.disable(logging.CRITICAL)
    checked: Checked = []
    for index in indexes:
        checked.append((f"{seed}:{index}", check(journal_at(seed, index))))
        checked.append((f"{seed}:{index}:hand", check_rewrite(*hand_journal_at(seed, index))))
    return checked


def run_chunks(seed: int, chunks: list[list[int]], workers: int) -> Iterator[Checked]:
    """The results of each chunk, in order; one process, or ``workers`` of them."""
    if workers <= 1:
        yield from (run_chunk(seed, chunk) for chunk in chunks)
        return
    with ProcessPoolExecutor(max_workers=workers) as pool:
        yield from pool.map(run_chunk, [seed] * len(chunks), chunks)


def reduce(text: str, still: Callable[[str], bool], limit: int = 400) -> str:
    """Remove lines while ``still`` holds, to leave a short journal that shows the difference."""
    # Cut on the journal's own line break: half of one is another difference.
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.split(newline)
    size = max(len(lines) // 2, 1)
    steps = 0
    while size >= 1 and steps < limit:
        at = 0
        changed = False
        while at < len(lines) and steps < limit:
            steps += 1
            candidate = lines[:at] + lines[at + size :]
            if candidate and still(newline.join(candidate)):
                lines, changed = candidate, True
            else:
                at += size
        if not changed:
            size //= 2
    return newline.join(lines)


def matching(where: str, outcome: Outcome) -> Callable[[str], bool]:
    def still(text: str) -> bool:
        found = dict(check(text))[where.removeprefix(HAND)]
        return found.kind == outcome.kind and found.signature == outcome.signature

    return still


@dataclass
class Report:
    counts: Counter[tuple[str, str]] = field(default_factory=Counter)
    examples: dict[tuple[str, str, str], tuple[str, str, str]] = field(default_factory=dict)

    def add(self, source: str, text: str, outcomes: list[tuple[str, Outcome]]) -> None:
        for where, outcome in outcomes:
            self.counts[where, outcome.label] += 1
            if outcome.kind in {"new", "failure"}:
                key = (where, outcome.kind, outcome.signature)
                self.examples.setdefault(key, (source, outcome.detail, text))

    @property
    def failing(self) -> bool:
        return bool(self.examples)


def versions() -> str:
    import textmoney_engine
    from beancount import __version__ as beancount_version

    return (
        f"textmoney-engine {metadata.version('textmoney-engine')} "
        f"(Ledgermill {textmoney_engine.LEDGERMILL_VERSION}), Beancount {beancount_version}"
    )


def print_report(report: Report, seed: int, seconds: float, out: Path) -> None:
    print(f"\nChecked with {versions()} in {seconds:.0f} s.\n")
    for where in ("engine", "app", HAND + "rewrite", HAND + "engine", HAND + "app"):
        print(f"{where}:")
        for (name, label), count in sorted(report.counts.items(), key=lambda i: (-i[1], i[0])):
            if name == where:
                print(f"  {count:6d}  {label}")
    reasons = {k.signature: k.reason for k in KNOWN}
    print("\nKnown differences seen:")
    seen = {label.split(": ", 1)[1] for _, label in report.counts if label.startswith("known: ")}
    for signature in sorted(seen):
        print(f"  {signature}: {reasons.get(signature, '')}")
    if not report.examples:
        print("\nPASS: no crash, no silent difference in balances, nothing new.")
        return
    out.mkdir(parents=True, exist_ok=True)
    print("\nFAIL. Each difference below is new or a failure, with its smallest example journal:")
    for (where, kind, signature), (source, detail, text) in sorted(report.examples.items()):
        outcome = Outcome(kind, signature, detail)
        # A rewrite is compared with its original, which shortening would lose.
        rewriting = where == HAND + "rewrite"
        short = text if rewriting else reduce(text, matching(where, outcome))
        name = re.sub(r"[^a-z0-9]+", "-", f"{kind}-{where}-{signature}".lower()).strip("-")
        path = out / f"{name}.beancount"
        # As bytes: Windows line endings must stay as they are.
        newline = "\r\n" if "\r\n" in short else "\n"
        path.write_bytes((short.rstrip("\r\n") + newline).encode("utf-8"))
        print(f"  [{kind}] {where}: {signature} (first seen in {source})")
        if detail:
            print(f"      {detail}")
        shown = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
        print(f"      example: {shown} ({len(short.splitlines())} lines)")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--count", type=int, default=3000, help="generated journals")
    parser.add_argument("--seed", type=int, default=134)
    parser.add_argument("--workers", type=int, default=4, help="processes; 1 runs in this one")
    parser.add_argument(
        "--replay",
        metavar="SEED:INDEX[:hand]",
        help="print one generated journal, or its hand-written form",
    )
    args = parser.parse_args()
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    if args.replay:
        sys.stdout.flush()
        sys.stdout.buffer.write(journal_named(args.replay).encode("utf-8"))
        return 0
    logging.disable(logging.CRITICAL)
    shutil.rmtree(OUTPUT, ignore_errors=True)
    started = time.monotonic()
    report = Report()
    for name, text in curated():
        report.add(name, text, check(text, hand_written=True))
    chunks = [list(range(i, min(i + 50, args.count))) for i in range(0, args.count, 50)]
    try:
        for done in run_chunks(args.seed, chunks, args.workers):
            for source, outcomes in done:
                text = journal_named(source) if worst(outcomes).kind != "same" else ""
                report.add(source, text, outcomes)
    except BrokenProcessPool:
        print("FAIL: the process died while checking journals; replay with --replay SEED:INDEX.")
        return 1
    print_report(report, args.seed, time.monotonic() - started, OUTPUT)
    return 1 if report.failing else 0


if __name__ == "__main__":
    raise SystemExit(main())
