# ruff: noqa: E501  (the mutation tables and generated journals are packed data lines)
"""Issue #104, experiment 5: robustness fuzzing and semantic differential testing.

    uv run inv ledgermill-fuzz --count 100000 --seed 104
    uv run inv ledgermill-fuzz --replay 104:31337         # print one input, reproducibly
    uv run inv ledgermill-fuzz --reduce 104:31337         # shrink it, same panic site or outcome

**Robustness fuzzing** (what this tool mostly does) feeds mutated and generated journals to the
binding and both Ledgermill codecs and asks only: does the host process survive, is every refusal
explicit, do the baseline codec (C) and the Rust-rows codec (E) answer identically. It proves
nothing about accounting correctness.

**Semantic differential** (``--semantic``) is the separate question: for every input Ledgermill
*accepts*, official Beancount must accept it too and produce the same balances per account and
currency. Disagreement is an accepted-but-incorrect finding. Only inputs that Ledgermill accepts
are compared, so the rate of such inputs is reported next to the result.

Input ``i`` of seed ``S`` is generated from ``random.Random(f"S:i")``: any input can be rebuilt
from ``S:i`` alone. The corpus is the probe journals, the compatibility fixture, seeded random
journals, a small perf journal and a few hand-written constructs; ``generated`` inputs
(huge or deeply nested constructs) are built from scratch.

Workers are separate processes with a memory limit; a watchdog kills one that stops making
progress (a hang), notes the culprit and carries on, so a crash or hang is a result, not a
lost run. Rust panics are caught by the binding; their source locations are read from the
workers' stderr and counted as unique panic sites.
"""

import argparse
import json
import os
import random
import re
import resource
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
TOOLS = Path(__file__).resolve().parent
SITE = ROOT / "build/ledgermill/site"
PROBES = ROOT / "experiments/ledgermill/probes"
OUT = ROOT / "build/ledgermill/fuzz"
FILENAME = "textmoney.beancount"
BATCH = 500
SMALL_STACK = (
    1 << 20
)  # Ledgermill and both codecs run on a thread this small: no input may need more
CHAIN_TERMS = (
    10_000,
    100_000,
    131_062,
)  # 131,062 terms: the longest line the binding does not refuse
HANG_SECONDS = 180  # generated 30,000-transaction journals legitimately take up to a minute
MEMORY_LIMIT = 6 * 2**30
PANIC = re.compile(r"panicked at (\S+?):(\d+):(\d+):\n(.*)")

NASTY = [
    "é", "€", "💥", "﻿", "​", " ", " ", "\u0085", "‮", "́", "\x00",
    "\x1b", "\r", "\t", '"', "\\", "{", "}", "(", ")", "@", "#", "^", ";", ":", ",", "*", "!", "&",
    "'", "`", "~", "|", "<", ">", "=", "+", "-", "/", "%", "$", "?", "ß", "İ", "ǅ", "٣", "𝟘",
]  # fmt: skip
NUMBERS = [
    "9" * 40, "9" * 400, "0." + "0" * 60 + "1", "1e999", "1E-999", "-0", "-0.00", "1,000,000.00",
    "1,00,0", "1_000", ".5", "5.", "+5", "1/0", "(1 / 0)", "(1/0)", "-(1/0)", "(0/0)",
    "((((((1))))))", "(1+(2*(3-(4/5))))", "1 / (2 - 2)", "--5", "(10/3)", "(2/3)*3", "1.0000000000000000000000000001",
    "123456789012345678901234567890.123456789012345678901234567890", "NaN", "inf", "0x10", "٣.٥",
    "１２３", "1.2.3", "1..2", "-", "(", ")", "()", "(-)", "(*)", "( 1 + )", "1 +", "+ +", "10" + "*10" * 80,
]  # fmt: skip
DATES = [
    "2026-02-30", "2026-13-01", "0000-01-01", "9999-12-31", "10000-01-01", "2026-1-1", "２０２６-01-01",
    "2026/01/01", "26-01-01", "2026-01-32", "2026-00-10", "", "2026-01-01T00:00", "1900-02-29",
]  # fmt: skip
ACCOUNTS = [
    "assets:cash", "Assets:Café", "Активи:Каса", "Assets::Cash", "Assets:", ":Cash", "1Assets:Cash",
    "Assets:Cash Box", "Assets:" + "A" * 600, "A" + ":A" * 300, "Assets:Cash:💥", "Cash", "Assets:cash",
    "Assets:Ca$h", "Expenses:Food:Dairy:Cheese:Brie:Aged:Very", "Equity:Opening-Balances:Sub",
]  # fmt: skip
CURRENCIES = [
    "eur", "EURO", "E", "É", "1EUR", "A" * 25, "USD💰", "A'B", "A.B", "A-B", "A_B", "AB_", "_AB", "€",
    "EUR﻿", "ЕUR", "", "A" * 23, "EU R", "ßß",
]  # fmt: skip
META_LINES = [
    '  time: "09:00"', '  time: "9:00"', '  time: "25:61"', '  time: "09:00:00.5"', "  time: 09:00",
    "  time: '09:00'", '  time: "٠٩:٠٠"', '  time: ""', '  time: "09:00+02:00"', "  time: 12",
    '  time: "12:00"\n  time: "13:00"', "  Key: 1", "  key:", "  key: 1 EUR", "  key: (1 / 0) EUR",
    "  key: 2026-01-01", "  key: TRUE", "  key: NULL", "  key: Assets:Cash", "  key: EUR", "  key: #tag",
    "  key: ^link", '  key: "multi\nline"', '  key: "' + "x" * 5000 + '"', "  é: 1", "  1key: 1", "  k: 1: 2",
    "  textmoney-active: 1", "  textmoney-active: FALSE", '  name: "' + "n" * 200 + '"', "  name: 5",
    "  name: Assets:Cash", '  name: "\x01"', "  precision: 3", '  precision: "x"', "  precision: -1",
]  # fmt: skip
PRAGMAS = [
    'option "foo" "bar"', 'option "booking_method" "AVERAGE"', 'option "inferred_tolerance_default" "USD:0.005"',
    'option "operating_currency" "usd"', 'option "operating_currency" "ÉUR"', 'option "title"',
    'option "title" "' + "t" * 2000 + '"', 'plugin "x.y"', 'plugin "beancount.plugins.nounused" "cfg"',
    'plugin "beancount.plugins.auto_accounts"', 'plugin "' + "p" * 500 + '"', 'include "other.beancount"',
    'include "../../etc/passwd"', 'include "' + "a/" * 200 + '"', "pushtag #t", "poptag #t", "pushtag #u",
    "pushmeta k: 1", "popmeta k:", "2026-01-05 balance Assets:Cash 0 EUR", "2026-01-05 pad Assets:Cash Equity:Opening-Balances",
    '2026-01-05 document Assets:Cash "/etc/passwd"', "2026-01-05 commodity EUR", '2026-01-05 query "q" "SELECT 1"',
    '2026-01-05 note Assets:Cash "n"', '2026-01-05 event "e" "v"', '2026-01-05 custom "budget" Expenses:Food "monthly" 300 EUR',
    '2026-01-05 custom "budget" Expenses:Food "fortnightly" 300 EUR', '2026-01-05 custom "budget" Expenses:Food "monthly" (1/0) EUR',
    '2026-01-05 custom "budget" 5', '2026-01-05 custom "fava-option" "locale" "xx_ZZ"',
    '2026-01-05 custom "fava-option" "fiscal-year-end" "13-45"', "2026-01-05 close Assets:Cash",
    "2026-01-05 open Assets:Cash EUR,USD", '2026-01-05 open Assets:Cash EUR "FIFO"', '2026-01-05 open Assets:Cash "NONE"',
    "2026-01-05 open Assets:Cash", "2026-01-05 price EUR 1.1 USD", "2026-01-05 price EUR (1/0) USD",
]  # fmt: skip


def corpus() -> list[tuple[str, str]]:
    """Deterministic seed journals."""
    seeds = [(path.name, path.read_text(encoding="utf-8")) for path in sorted(PROBES.glob("*"))]
    seeds.append(("compat", (ROOT / "tests/fixtures/compatibility.beancount").read_text()))
    sys.path.insert(0, str(TOOLS))
    import random_journals

    rng = random.Random("corpus")
    seeds += [(f"random-{n}", random_journals.journal(rng)) for n in range(40)]
    tiny = ROOT / "build/ledgermill/journals/tiny/journal/textmoney.beancount"
    if tiny.is_file():
        seeds.append(("tiny", tiny.read_text(encoding="utf-8")))
    seeds.append(
        (
            "hand",
            'option "operating_currency" "EUR"\n2026-01-01 open Assets:Cash EUR\n  name: "Cash"\n'
            "2026-01-01 open Expenses:Food\n2026-01-01 open Equity:Opening-Balances\n\n"
            '2026-01-02 * "Café" "Croissant ☕" #trip ^r1\n  time: "09:00"\n  note: 1.50 EUR\n'
            "  Expenses:Food  2.50 EUR\n    k: 1\n  Assets:Cash  -2.50 EUR\n",
        )
    )
    return seeds


def words(text: str) -> list[re.Match[str]]:
    return list(re.finditer(r"\S+", text))


def replace_token(
    rng: random.Random, text: str, pool: list[str], pattern: str | None = None
) -> str:
    matches = list(re.finditer(pattern, text)) if pattern else words(text)
    if not matches:
        return text + "\n" + rng.choice(pool)
    match = rng.choice(matches)
    return text[: match.start()] + rng.choice(pool) + text[match.end() :]


def lines_of(text: str) -> list[str]:
    return text.split("\n")


def m_truncate(rng: random.Random, text: str) -> str:
    return (
        text[: rng.randrange(len(text) + 1)]
        if rng.random() < 0.6
        else "\n".join(lines_of(text)[: rng.randrange(len(lines_of(text)) + 1)])
    )


def m_lines(rng: random.Random, text: str) -> str:
    lines = lines_of(text)
    for _ in range(rng.randint(1, 4)):
        if not lines:
            break
        index = rng.randrange(len(lines))
        match rng.randrange(4):
            case 0:
                del lines[index]
            case 1:
                lines.insert(index, lines[index])
            case 2:
                lines[index], lines[rng.randrange(len(lines))] = (
                    lines[rng.randrange(len(lines))],
                    lines[index],
                )
            case _:
                rng.shuffle(lines)
    return "\n".join(lines)


def m_chars(rng: random.Random, text: str) -> str:
    chars = list(text) or [""]
    for _ in range(rng.randint(1, 8)):
        at = rng.randrange(len(chars))
        if rng.random() < 0.5:
            chars[at] = rng.choice(NASTY)
        else:
            chars.insert(at, rng.choice(NASTY) * rng.choice((1, 1, 2, 50)))
    return "".join(chars)


def m_whitespace(rng: random.Random, text: str) -> str:
    match rng.randrange(7):
        case 0:
            return text.replace("\n", "\r\n")
        case 1:
            return text.replace("\n", "\r") if rng.random() < 0.5 else text.replace("\n", "\n\n")
        case 2:
            return text.replace("  ", "\t")
        case 3:
            return "\n".join(line + rng.choice((" ", "\t", " ", "  ")) for line in lines_of(text))
        case 4:
            return "\n".join(
                line.lstrip() if rng.random() < 0.3 else line for line in lines_of(text)
            )
        case 5:
            return "\n".join(
                "        " + line if rng.random() < 0.2 else line for line in lines_of(text)
            )
        case _:
            return text.replace("  ", "  ") if rng.random() < 0.5 else "﻿" + text


def m_number(rng: random.Random, text: str) -> str:
    return replace_token(rng, text, NUMBERS, r"-?\d[\d,.]*")


def m_date(rng: random.Random, text: str) -> str:
    return replace_token(rng, text, DATES, r"\d{4}-\d{2}-\d{2}")


def m_account(rng: random.Random, text: str) -> str:
    return replace_token(
        rng, text, ACCOUNTS, r"(?:Assets|Liabilities|Expenses|Income|Equity)(?::[\w-]+)*"
    )


def m_currency(rng: random.Random, text: str) -> str:
    return replace_token(rng, text, CURRENCIES, r"\b[A-Z]{3,4}\b")


def m_meta(rng: random.Random, text: str) -> str:
    lines = lines_of(text)
    for _ in range(rng.randint(1, 3)):
        lines.insert(rng.randrange(len(lines) + 1), rng.choice(META_LINES))
    return "\n".join(lines)


def m_pragma(rng: random.Random, text: str) -> str:
    lines = lines_of(text)
    for _ in range(rng.randint(1, 3)):
        lines.insert(rng.randrange(len(lines) + 1), rng.choice(PRAGMAS))
    return "\n".join(lines)


def m_string(rng: random.Random, text: str) -> str:
    quotes = [match.start() for match in re.finditer('"', text)]
    if not quotes:
        return text + '\n2026-01-01 event "' + "x" * rng.choice((10, 5000, 100_000))
    at = rng.choice(quotes)
    insert = rng.choice(['"', "\\", '\\"', "\n", "\x00", "x" * 50_000, "é" * 1000, "퟿"])
    return text[:at] + insert + text[at:]


def m_garbage(rng: random.Random, text: str) -> str:
    cut = rng.randrange(len(text) + 1)
    return (
        text[:cut]
        + "".join(rng.choice(NASTY + list("abcXYZ019 \n")) for _ in range(rng.randint(1, 60)))
        + text[cut:]
    )


MUTATIONS = [
    m_truncate, m_lines, m_chars, m_whitespace, m_number, m_number, m_date, m_account, m_currency,
    m_meta, m_pragma, m_pragma, m_string, m_garbage,
]  # fmt: skip


def generated(rng: random.Random) -> str:
    """Journals built to be large or deep rather than mutated."""
    head = (
        'option "operating_currency" "EUR"\n2026-01-01 open Assets:Cash EUR\n'
        "2026-01-01 open Assets:Bank EUR\n2026-01-01 open Expenses:Food\n"
    )
    match rng.randrange(9):
        case 0:  # very many postings
            count = rng.choice((1000, 20_000))
            return (
                head
                + '2026-01-02 * "big"\n'
                + "".join("  Expenses:Food 1.00 EUR\n" for _ in range(count))
                + f"  Assets:Cash -{count}.00 EUR\n"
            )
        case 1:  # deep parentheses
            depth = rng.choice((50, 500, 5000, 50_000))
            return (
                head
                + f'2026-01-02 * "deep"\n  Expenses:Food {"(" * depth}1{")" * depth} EUR\n  Assets:Cash -1 EUR\n'
            )
        case 2:  # long chain of operations
            expression = "1" + "".join(
                f" {rng.choice('+-*/')} {rng.randint(0, 9)}"
                for _ in range(rng.choice((10, 1000, 20_000)))
            )
            return (
                head
                + f'2026-01-02 * "chain"\n  Expenses:Food ({expression}) EUR\n  Assets:Cash -1 EUR\n'
            )
        case 3:  # many transactions
            return head + "".join(
                f'2026-01-{1 + n % 28:02d} * "n{n}"\n  Expenses:Food {n % 97}.{n % 100:02d} EUR\n  Assets:Cash -{n % 97}.{n % 100:02d} EUR\n'
                for n in range(rng.choice((2000, 30_000)))
            )
        case 4:  # many tags, links, metadata keys
            n = rng.choice((200, 5000))
            tags = " ".join(f"#t{i}" for i in range(n)) + " " + " ".join(f"^l{i}" for i in range(n))
            meta = "".join(f"  k{i}: {i}\n" for i in range(n))
            return (
                head
                + f'2026-01-02 * "tags" {tags}\n{meta}  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n'
            )
        case 5:  # very many accounts
            return "".join(
                f"2026-01-01 open Assets:A{n} EUR\n" for n in range(rng.choice((500, 20_000)))
            )
        case 6:  # huge numbers and precision
            digits = rng.choice((30, 500, 5000))
            number = "9" * digits + "." + "9" * digits
            return (
                head
                + f'2026-01-02 * "huge"\n  Expenses:Food {number} EUR\n  Assets:Cash -{number} EUR\n'
            )
        case 7:  # very long lines and strings
            size = rng.choice((10_000, 1_000_000))
            return (
                head
                + f'2026-01-02 * "{"x" * size}" "{"y" * size}"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n'
            )
        case _:  # unicode soup
            return "".join(
                rng.choice(NASTY + ["\n", " ", "2026-01-01 open "])
                for _ in range(rng.choice((50, 5000)))
            )


def long_chain(rng: random.Random) -> str:
    """A flat ``1+1+...`` expression up to the line limit. It once ended the process (SIGSEGV)
    from a 1 MiB thread at 10,000 terms and from an 8 MiB thread at 100,000, which the generated
    cases above never reached, as they run on a large stack."""
    terms = rng.choice(CHAIN_TERMS)
    return (
        'option "operating_currency" "EUR"\n2026-01-01 open Assets:Cash EUR\n'
        "2026-01-01 open Expenses:Food\n"
        f'2026-01-02 * "chain"\n  Expenses:Food ({"+".join(["1"] * terms)}) EUR\n'
        f"  Assets:Cash -{terms} EUR\n"
    )


def build(seed: str, index: int, seeds: list[tuple[str, str]]) -> tuple[str, str, list[str]]:
    """The input ``index`` of ``seed``: its text, the corpus entry it came from, the mutations."""
    # Its own random stream, so that every other input of a seed is the one it always was.
    chains = random.Random(f"{seed}:{index}:chain")
    if chains.random() < 0.01:
        return long_chain(chains), "generated", ["long_chain"]
    rng = random.Random(f"{seed}:{index}")
    if rng.random() < 0.06:
        return generated(rng), "generated", ["generated"]
    name, text = rng.choice(seeds)
    applied = []
    for _ in range(rng.choice((1, 1, 2, 2, 3, 4))):
        mutation = rng.choice(MUTATIONS)
        text = mutation(rng, text)
        applied.append(mutation.__name__)
    return text, name, applied


# ---------------------------------------------------------------- one input


def modules() -> dict[str, Any]:
    sys.path[:0] = [str(ROOT / "src"), str(SITE), str(ROOT)]
    import textmoney_ledgermill as lm
    from textmoney_ledgermill.codec import LedgermillCodec
    from textmoney_ledgermill.codec_rows import LedgermillRowsCodec

    from app.domain.ledger import LedgerError

    return {"lm": lm, "LedgerError": LedgerError, "C": LedgermillCodec, "E": LedgermillRowsCodec}


def on_small_stack[**P, T](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run ``function`` on a thread with a ``SMALL_STACK`` stack and return its result.

    The passes must not depend on the stack of the thread that calls them: the app calls from
    worker threads. A SIGSEGV here ends the worker process, which the batch runner records as a
    crash on this input.
    """
    box: list[tuple[bool, Any]] = []

    def target() -> None:
        try:
            box.append((True, function(*args, **kwargs)))
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller's thread
            box.append((False, exc))

    previous = threading.stack_size(SMALL_STACK)
    try:
        thread = threading.Thread(target=target)
        thread.start()
    finally:
        threading.stack_size(previous)
    thread.join()
    succeeded, value = box[0]
    if not succeeded:
        raise value
    return value


def codec_outcome(mods: dict[str, Any], codec: Any, text: str) -> tuple[str, Any]:
    try:
        return "ok", repr(codec.parse(text))
    except mods["LedgerError"] as exc:
        return "refused", str(exc)
    except BaseException as exc:  # noqa: BLE001 - an uncontained failure is the finding
        return "exception", f"{type(exc).__name__}: {str(exc)[:200]}"


def classify(mods: dict[str, Any], text: str) -> dict[str, Any]:
    """Load once through the binding and name what happened, without trusting the result."""
    lm = mods["lm"]
    started = time.perf_counter()
    try:
        loaded = lm.load_text(text, FILENAME, rows=True)
        status, errors = loaded.syntax_status(0)
        findings = lm.errors(loaded.findings())
    except BaseException as exc:  # noqa: BLE001
        return {"class": "binding-exception", "detail": f"{type(exc).__name__}: {str(exc)[:200]}"}
    elapsed = time.perf_counter() - started
    result: dict[str, Any] = {"seconds": elapsed, "rows": loaded.rows is not None}
    if not status:
        stopped = any("stopped unexpectedly" in message for message, *_ in errors)
        result["class"] = "parser-panic" if stopped else "syntax-error"
    elif findings:
        result["class"] = (
            "engine-panic" if findings[0]["code"] == "engine-panic" else "engine-error"
        )
        result["detail"] = findings[0]["code"]
    else:
        result["class"] = "accepted"
    if result["class"] == "accepted" and loaded.rows is None:
        result["irregular"] = (loaded.irregular or "")[:80]
    result["loaded"] = loaded
    return result


def beancount_view(text: str) -> tuple[str, Any]:
    from beancount import loader
    from beancount.core import data

    try:
        entries, errors, _ = loader.load_string(text)
    except BaseException as exc:  # noqa: BLE001
        return "exception", f"{type(exc).__name__}: {str(exc)[:100]}"
    if errors:
        return "rejected", type(errors[0]).__name__
    totals: dict[tuple[str, str], Any] = {}
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                units = posting.units
                if units is None or units.number is None:
                    return "incomplete", None
                key = (posting.account, units.currency)
                totals[key] = totals.get(key, 0) + units.number
    return "accepted", {key: value for key, value in totals.items() if value}


def semantic(mods: dict[str, Any], loaded: Any, text: str) -> tuple[str, str]:
    """Compare an accepted input with official Beancount: rejection, or the balances."""
    verdict, view = beancount_view(text)
    if verdict == "rejected":
        return "accepted-but-rejected-by-beancount", view
    if verdict != "accepted":
        return f"beancount-{verdict}", str(view)[:80]
    totals = mods["lm"].balances(loaded.postings())
    return ("same", "") if totals == view else ("different-balances", "")


def stderr_panics(path: Path, offset: int) -> tuple[list[tuple[str, str]], int]:
    size = path.stat().st_size
    if size == offset:
        return [], offset
    with path.open("rb") as stream:
        stream.seek(offset)
        chunk = stream.read().decode("utf-8", "replace")
    return [(f"{m[1].split('/')[-1]}:{m[2]}", m[4][:120]) for m in PANIC.finditer(chunk)], size


# ---------------------------------------------------------------- worker and watchdog


def worker(args: argparse.Namespace) -> None:
    if (
        sys.platform == "win32"
    ):  # address-space limits and rusage are POSIX; the fuzzer is Linux-only
        raise SystemExit("the fuzzer runs on Linux or macOS")
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))
    stderr_path = Path(args.stderr)
    os.dup2(os.open(stderr_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND), 2)
    mods = modules()
    seeds = corpus()
    progress = os.open(args.progress, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    counters: Counter[str] = Counter()
    events: list[dict[str, Any]] = []
    sites: dict[str, dict[str, Any]] = {}
    offset = stderr_path.stat().st_size
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    skip = {int(item) for item in args.skip.split(",") if item}
    for index in range(args.start, args.end):
        if index in skip:
            continue
        os.pwrite(progress, f"{index}".ljust(12).encode(), 0)
        text, origin, applied = build(args.seed, index, seeds)
        counters["inputs"] += 1
        result = on_small_stack(classify, mods, text)
        loaded = result.pop("loaded", None)
        counters[f"load:{result['class']}"] += 1
        panics, offset = stderr_panics(stderr_path, offset)
        for site, message in panics:
            entry = sites.setdefault(site, {"count": 0, "message": message, "first": index})
            entry["count"] += 1
        if "irregular" in result:
            counters["rows-irregular-on-accepted"] += 1
        c_outcome = on_small_stack(codec_outcome, mods, mods["C"](), text)
        e_codec = mods["E"]()
        e_outcome = on_small_stack(codec_outcome, mods, e_codec, text)
        counters[f"codec-C:{c_outcome[0]}"] += 1
        counters[f"codec-E:{e_outcome[0]}"] += 1
        counters[f"E-path:{'fast' if e_codec.last_path == 'fast' else 'reference'}"] += 1
        if c_outcome != e_outcome:
            counters["E-differs-from-C"] += 1
            events.append(
                {"kind": "E-differs-from-C", "index": index, "C": c_outcome[0], "E": e_outcome[0]}
            )
        for outcome in (c_outcome, e_outcome):
            if outcome[0] == "exception":
                events.append({"kind": "codec-exception", "index": index, "detail": outcome[1]})
        if result["class"] == "binding-exception":
            events.append({"kind": "binding-exception", "index": index, "detail": result["detail"]})
        if result.get("seconds", 0) > 2:
            events.append({"kind": "slow", "index": index, "seconds": round(result["seconds"], 2)})
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if usage > peak + 256 * 1024:
            events.append({"kind": "memory-jump", "index": index, "peak_mib": usage // 1024})
        peak = max(peak, usage)
        if args.semantic and result["class"] == "accepted" and loaded is not None:
            verdict, detail = semantic(mods, loaded, text)
            counters[f"semantic:{verdict}"] += 1
            if verdict in {"accepted-but-rejected-by-beancount", "different-balances"}:
                events.append({"kind": verdict, "index": index, "detail": detail, "origin": origin})
        if args.semantic and result["class"] in {"syntax-error", "engine-error"} and index % 7 == 0:
            verdict, detail = beancount_view(text)
            counters[f"ledgermill-refused-beancount:{verdict}"] += 1
            if verdict == "accepted":
                events.append(
                    {
                        "kind": "refused-but-accepted-by-beancount",
                        "index": index,
                        "class": result["class"],
                        "detail": str(result.get("detail", ""))[:120],
                        "origin": origin,
                    }
                )
    print(
        json.dumps(
            {"counters": counters, "events": events, "sites": sites, "peak_mib": peak // 1024}
        )
    )


def run_range(args: argparse.Namespace, start: int, end: int, directory: Path) -> dict[str, Any]:
    """One batch. A worker that crashes or hangs on an input is restarted over the same range with
    that input skipped, so every other input is still counted exactly once."""
    skipped: list[int] = []
    problems: list[dict[str, Any]] = []
    while True:
        progress = directory / f"progress-{start}"
        stderr = directory / f"stderr-{start}.log"
        command = [
            sys.executable, __file__, "--worker", "--seed", args.seed, "--start", str(start),
            "--end", str(end), "--progress", str(progress), "--stderr", str(stderr),
            "--skip", ",".join(map(str, skipped)),
        ] + (["--semantic"] if args.semantic else [])  # fmt: skip
        progress.unlink(missing_ok=True)
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        why = ""
        while process.poll() is None:
            time.sleep(1)
            if progress.exists() and time.time() - progress.stat().st_mtime > HANG_SECONDS:
                process.kill()
                why = "hang"
        output = process.stdout.read() if process.stdout else ""
        if process.returncode == 0 and output.strip():
            total = json.loads(output.strip().splitlines()[-1])
            total["events"] += problems
            total["counters"]["inputs"] = total["counters"].get("inputs", 0) + len(skipped)
            for problem in problems:
                kind = problem["kind"].split()[0]
                total["counters"][kind] = total["counters"].get(kind, 0) + 1
            return total
        culprit = int(progress.read_text().strip() or start) if progress.exists() else start
        problems.append({"kind": why or f"crash (exit {process.returncode})", "index": culprit})
        skipped.append(culprit)


def fuzz(args: argparse.Namespace) -> None:
    directory = OUT / args.seed
    directory.mkdir(parents=True, exist_ok=True)
    started = time.time()
    ranges = [(s, min(s + BATCH, args.count)) for s in range(0, args.count, BATCH)]
    with ThreadPoolExecutor(args.workers) as pool:
        batches = list(pool.map(lambda r: run_range(args, r[0], r[1], directory), ranges))
    counters: Counter[str] = Counter()
    events: list[dict[str, Any]] = []
    sites: dict[str, dict[str, Any]] = {}
    for batch in batches:
        counters.update(batch["counters"])
        events += batch["events"]
        for site, entry in batch["sites"].items():
            known = sites.setdefault(site, {**entry, "count": 0, "first": entry["first"]})
            known["count"] += entry["count"]
            known["first"] = min(known["first"], entry["first"])
    summary = {
        "seed": args.seed,
        "count": args.count,
        "semantic": args.semantic,
        "seconds": round(time.time() - started),
        "worker_peak_mib": max(batch["peak_mib"] for batch in batches),
        "counters": dict(sorted(counters.items())),
        "panic_sites": sites,
        "events": events[:500],
        "events_total": len(events),
        "reproduce": f"uv run inv ledgermill-fuzz --count {args.count} --seed {args.seed}"
        + (" --semantic" if args.semantic else ""),
    }
    (directory / f"summary-{args.count}{'-semantic' if args.semantic else ''}.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, indent=2))


def parse_reference(value: str) -> tuple[str, int]:
    seed, _, index = value.rpartition(":")
    return seed, int(index)


def signature(mods: dict[str, Any], text: str) -> str:
    """Panic site (from a captured stderr) or outcome class: what a reduction must preserve."""
    result = on_small_stack(classify, mods, text)
    result.pop("loaded", None)
    return str(result.get("class")) + ":" + str(result.get("detail", ""))


def reduce_input(seed: str, index: int) -> None:
    """Delta-debug the input (lines, then characters) while its outcome class stays the same."""
    mods = modules()
    text, origin, applied = build(seed, index, corpus())
    target = signature(mods, text)
    print(f"origin {origin}, mutations {applied}, outcome {target}, {len(text)} characters")
    pieces: list[str] = lines_of(text)
    for unit, join in (("lines", "\n"), ("characters", "")):
        if unit == "characters":
            pieces = list("\n".join(pieces))
        chunk = max(1, len(pieces) // 2)
        while chunk >= 1:
            at = 0
            while at < len(pieces):
                candidate = pieces[:at] + pieces[at + chunk :]
                if candidate != pieces and signature(mods, join.join(candidate)) == target:
                    pieces = candidate
                else:
                    at += chunk
            chunk //= 2
    reduced = "\n".join(pieces) if pieces and len(pieces[0]) != 1 else "".join(pieces)
    print(f"reduced to {len(reduced)} characters:\n{reduced!r}")
    (OUT / f"reduced-{seed}-{index}.beancount").write_text(
        reduced, encoding="utf-8", errors="replace"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--count", type=int, default=100_000)
    parser.add_argument("--seed", default="104")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--semantic", action="store_true")
    parser.add_argument("--replay", help="SEED:INDEX, print that input")
    parser.add_argument("--reduce", help="SEED:INDEX, shrink that input")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--end", type=int, default=0)
    parser.add_argument("--progress", default="")
    parser.add_argument("--stderr", default="")
    parser.add_argument("--skip", default="")
    args = parser.parse_args()
    if args.worker:
        worker(args)
    elif args.replay:
        sys.path[:0] = [str(ROOT / "src")]
        seed, index = parse_reference(args.replay)
        text, origin, applied = build(seed, index, corpus())
        sys.stderr.write(f"# origin {origin}; mutations {applied}\n")
        sys.stdout.write(text)
    elif args.reduce:
        seed, index = parse_reference(args.reduce)
        reduce_input(seed, index)
    else:
        OUT.mkdir(parents=True, exist_ok=True)
        fuzz(args)


if __name__ == "__main__":
    main()
