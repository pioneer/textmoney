"""Issue #104: time Beancount engines on synthetic journals and cross-check their balances.

Run through ``uv run inv engine-bench --journals <a.beancount,b.beancount>``; the journals come
from ``uv run inv perf-journal --end 2026-12-01`` (fixed end date for comparable runs).

Variants (issue #104, experiment 6):

* A ``textmoney``: the current app path, ``Journal.load`` (autobean-refactor + domain ``Ledger``).
* B ``ledgermill-native``: Ledgermill in Rust, no Python (``ledgermill-native-bench``).
* B' ``ledgermill-py``: the binding's load, flat postings and exact balances, no domain model.
* C ``ledgermill-codec``: the binding converted to TextMoney's ``Ledger`` (``LedgermillCodec``).
* D: C plus span editing; measured as edit cycles, next to A's edit cycle.

References: official Beancount (the balance oracle), RustLedger, hledger and Ledger (the last
two read a mechanical conversion of the plain-posting journals).

Cold runs are fresh processes: wall time and peak RSS come from a wrapper's
``RUSAGE_CHILDREN``, so they include interpreter start-up and imports. Warm runs repeat the load
inside one process; retained memory is the resident size after the load and a collection.
Results are printed as Markdown and written as JSON next to the journal, never committed.
"""

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SITE = ROOT / "build/ledgermill/site"
NATIVE = ROOT / "build/ledgermill/target/release/ledgermill-native-bench"
Balances = dict[tuple[str, str], Decimal]

WRAP = r"""
import json, resource, subprocess, sys, time
started = time.perf_counter()
result = subprocess.run(sys.argv[1:], capture_output=True, text=True)
elapsed = time.perf_counter() - started
peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
print(json.dumps({"s": elapsed, "rss_kb": peak, "rc": result.returncode,
                  "out": result.stdout, "err": result.stderr[-2000:]}))
"""

PRELUDE = f"""
import sys
sys.path[:0] = [{str(ROOT / "src")!r}, {str(SITE)!r}]
from collections import defaultdict
def emit(rows):
    totals = defaultdict(int)
    for account, currency, number in rows:
        totals[(account, currency)] += number
    for (account, currency), value in sorted(totals.items()):
        if value:
            print(f"{{account}}\\t{{currency}}\\t{{value}}")
"""

TEXTMONEY = (
    PRELUDE
    + """
import asyncio
from pathlib import Path
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
async def main():
    journal = Journal(DesktopFolder(str(Path(sys.argv[1]).parent), FILENAME))
    await journal.load()
    if not journal.ready:
        sys.exit("journal not ready")
    emit((p.account, p.currency, p.amount) for t in journal.ledger.transactions for p in t.postings)
asyncio.run(main())
"""
)

LEDGERMILL_CODEC = (
    PRELUDE
    + """
from pathlib import Path
from textmoney_ledgermill.codec import LedgermillCodec
ledger = LedgermillCodec().parse(Path(sys.argv[1]).read_text(encoding="utf-8"))
emit((p.account, p.currency, p.amount) for t in ledger.transactions for p in t.postings)
"""
)

LEDGERMILL_PY = (
    PRELUDE
    + """
from pathlib import Path
import textmoney_ledgermill as lm
loaded = lm.load_text(Path(sys.argv[1]).read_text(encoding="utf-8"), syntax=False)
if lm.errors(loaded.findings()):
    sys.exit("ledgermill errors")
for (account, currency), value in sorted(lm.balances(loaded.postings()).items()):
    print(f"{account}\\t{currency}\\t{value}")
"""
)

BEANCOUNT = (
    PRELUDE
    + """
from beancount import loader
from beancount.core import data
loader.initialize(use_cache=False)
entries, errors, _ = loader.load_file(sys.argv[1])
if errors:
    sys.exit(f"{len(errors)} errors")
emit((p.account, p.units.currency, p.units.number)
     for e in entries if isinstance(e, data.Transaction) for p in e.postings)
"""
)

WARM = (
    PRELUDE
    + """
import asyncio, gc, json, os, statistics, time
from pathlib import Path
variant, path, runs = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
text = path.read_text(encoding="utf-8")
page = os.sysconf("SC_PAGE_SIZE")
def resident():
    with open("/proc/self/statm") as stream:
        return int(stream.read().split()[1]) * page
if variant == "textmoney":
    from app.infrastructure.beancount_journal import JournalCodec
    parse = JournalCodec().parse
else:
    from textmoney_ledgermill.codec import LedgermillCodec
    parse = LedgermillCodec().parse
gc.collect()
before = resident()
times = []
for _ in range(runs):
    started = time.perf_counter()
    ledger = parse(text)
    times.append(time.perf_counter() - started)
gc.collect()
retained = resident() - before
started = time.perf_counter()
for _ in range(5):
    ledger.balances()
queries = (time.perf_counter() - started) / 5
print(json.dumps({"times": times, "retained": retained, "balances_query": queries}))
"""
)

EDIT = (
    PRELUDE
    + """
import asyncio, json, shutil, statistics, tempfile, time
from pathlib import Path
variant, source, runs = sys.argv[1], Path(sys.argv[2]), int(sys.argv[3])
work = Path(tempfile.mkdtemp(prefix="engine-bench-edit-"))
shutil.copy(source, work / "textmoney.beancount")
result = {}
if variant == "textmoney":
    from app.infrastructure.desktop_storage import DesktopFolder
    from app.journal import FILENAME, Journal
    async def main():
        journal = Journal(DesktopFolder(str(work), FILENAME))
        started = time.perf_counter(); await journal.load()
        result["load"] = time.perf_counter() - started
        deletes, adds = [], []
        for index in range(runs):
            target = journal.ledger.transactions[len(journal.ledger.transactions) // 2]
            started = time.perf_counter()
            await journal.delete_transaction(target.id, journal.source)
            deletes.append(time.perf_counter() - started)
            account = journal.ledger.accounts[0]
            category = journal.ledger.categories[0]
            day = max(t.date for t in journal.ledger.transactions).isoformat()
            started = time.perf_counter()
            await journal.add_expense(account.id, category.id, "1.25", "Bench",
                                      day, f"Bench {index}")
            adds.append(time.perf_counter() - started)
        result.update(delete=deletes, add=adds)
    asyncio.run(main())
else:
    from textmoney_ledgermill.codec import LedgermillCodec
    from textmoney_ledgermill.editing import SpanEditor
    codec = LedgermillCodec()
    started = time.perf_counter()
    editor = SpanEditor.open(work, ["textmoney.beancount"])
    ledger = codec.convert(editor.loaded, editor.files["textmoney.beancount"].decode())
    result["load"] = time.perf_counter() - started
    deletes, adds = [], []
    for index in range(runs):
        started = time.perf_counter()
        refs = [r for r in editor.directives("textmoney.beancount") if r.kind == "transaction"]
        editor.commit(editor.replace(refs[len(refs) // 2], None))
        ledger = codec.convert(editor.loaded, editor.files["textmoney.beancount"].decode())
        deletes.append(time.perf_counter() - started)
        account, category = ledger.accounts[0], ledger.categories[0]
        day = max(t.date for t in ledger.transactions).isoformat()
        started = time.perf_counter()
        money = f"1.25 {account.currency}"
        text = (f'{day} * "Bench" "Bench {index}"\\n  time: "12:00"\\n'
                f"  {category.id} {money}\\n  {account.id} -{money}")
        editor.commit(editor.insert("textmoney.beancount", text))
        ledger = codec.convert(editor.loaded, editor.files["textmoney.beancount"].decode())
        adds.append(time.perf_counter() - started)
    result.update(delete=deletes, add=adds)
shutil.rmtree(work)
print(json.dumps(result))
"""
)

HEADER = re.compile(r'^(\d{4}-\d{2}-\d{2}) ([*!]) "([^"]*)"(?: "([^"]*)")?\s*$')
POSTING = re.compile(r"^\s+([A-Z][^\s]*)\s+(-?[0-9.]+)\s+([A-Z][A-Z0-9'._-]*)\s*$")
META = re.compile(r'^\s+([a-z][a-z0-9_-]*):\s*"?([^"]*)"?\s*$')


def convert(source: Path, target: Path) -> None:
    """Plain-posting Beancount to hledger/Ledger syntax (enough for the perf journals)."""
    out: list[str] = []
    in_transaction = False
    for line in source.read_text(encoding="utf-8").splitlines():
        if match := HEADER.match(line):
            day, flag, first, second = match.groups()
            out.append(f"{day} {flag} {first} | {second}" if second is not None else line)
            in_transaction = True
        elif in_transaction and (match := POSTING.match(line)):
            out.append(f"    {match[1]}  {match[2]} {match[3]}")
        elif in_transaction and (match := META.match(line)):
            out.append(f"    ; {match[1]}: {match[2]}")
        else:
            if line.strip() and not line.startswith((" ", "\t")):
                in_transaction = False
            if in_transaction and line.strip():
                raise SystemExit(f"Cannot convert line: {line!r}")
    target.write_text("\n".join(out) + "\n", encoding="utf-8")


def tsv(text: str) -> Balances:
    result: Balances = {}
    for line in text.splitlines():
        account, currency, number = line.split("\t")
        if Decimal(number):
            result[(account, currency)] = Decimal(number)
    return result


def native_rows(text: str) -> Balances:
    totals: Balances = defaultdict(Decimal)
    for line in text.splitlines():
        _, account, currency, number = line.split("\t")
        totals[(account, currency)] += Decimal(number)
    return {key: value for key, value in totals.items() if value}


def csv_balances(text: str) -> Balances:
    result: Balances = {}
    for row in text.splitlines()[1:]:
        account, currency, number = (cell.strip('"') for cell in row.split(","))
        if number and Decimal(number):
            result[(account, currency)] = Decimal(number)
    return result


def ledger_rows(text: str) -> Balances:
    totals: Balances = defaultdict(Decimal)
    for line in text.splitlines():
        account, number, currency = line.split("\t")
        totals[(account, currency)] += Decimal(number)
    return {key: value for key, value in totals.items() if value}


def hledger_tsv(text: str) -> Balances:
    totals: Balances = {}
    for line in text.splitlines()[1:]:
        cells = [cell.strip('"') for cell in line.split("\t")]
        if len(cells) >= 3:
            account, commodity, value = cells[0], cells[1], cells[2].replace(cells[1], "").strip()
            if value and Decimal(value):
                totals[(account, commodity)] = Decimal(value)
    return totals


def engines(journal: Path) -> dict[str, tuple[list[str], Callable[[str], Balances]] | None]:
    python = sys.executable
    converted = journal.with_suffix(".journal")
    if shutil.which("hledger") or shutil.which("ledger"):
        convert(journal, converted)
    query = "SELECT account, currency, sum(number) GROUP BY account, currency"
    register = "%(account)\t%(quantity(amount))\t%(commodity(amount))\n"
    site = (SITE / "textmoney_ledgermill").is_dir()

    def tool(name: str, spec: tuple[list[str], Callable[[str], Balances]]):
        return spec if shutil.which(name) else None

    return {
        "beancount": ([python, "-c", BEANCOUNT, str(journal)], tsv),
        "A textmoney": ([python, "-c", TEXTMONEY, str(journal)], tsv),
        "C ledgermill-codec": ([python, "-c", LEDGERMILL_CODEC, str(journal)], tsv)
        if site
        else None,
        "B' ledgermill-py": ([python, "-c", LEDGERMILL_PY, str(journal)], tsv) if site else None,
        "B ledgermill-native": ([str(NATIVE), str(journal)], native_rows)
        if NATIVE.is_file()
        else None,
        "rledger": tool(
            "rledger", (["rledger", "query", "-f", "csv", str(journal), query], csv_balances)
        ),
        "hledger": tool(
            "hledger",
            (
                [
                    "hledger",
                    "-f",
                    str(converted),
                    "bal",
                    "--flat",
                    "-N",
                    "--no-elide",
                    "--layout=bare",
                    "-O",
                    "tsv",
                ],
                hledger_tsv,
            ),
        ),
        "ledger": tool(
            "ledger", (["ledger", "-f", str(converted), "reg", "--format", register], ledger_rows)
        ),
    }


def measure(command: list[str], runs: int) -> list[dict]:
    results = []
    for _ in range(runs):
        completed = subprocess.run(
            [sys.executable, "-c", WRAP, *command], capture_output=True, text=True, cwd=ROOT
        )
        result = json.loads(completed.stdout)
        if result["rc"]:
            raise SystemExit(f"{command[:3]} failed ({result['rc']}): {result['err']}")
        results.append(result)
    return results


def spread(values: list[float]) -> str:
    if len(values) < 2:
        return f"{values[0]:.3f}"
    return f"{statistics.median(values):.3f} ± {statistics.stdev(values):.3f}"


def python_json(script: str, *args: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-c", script, *args], capture_output=True, text=True, cwd=ROOT
    )
    if completed.returncode:
        raise SystemExit(f"Benchmark script failed: {completed.stderr[-2000:]}")
    return json.loads(completed.stdout.splitlines()[-1])


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--engines", default="", help="comma-separated subset of engine names")
    parser.add_argument("--no-warm", action="store_true", help="skip warm and edit measurements")
    parser.add_argument("journals", nargs="+", type=Path)
    args = parser.parse_args()
    # RustLedger (and Beancount) otherwise leave ".<name>.beancount.cache" next to each journal.
    os.environ["BEANCOUNT_DISABLE_LOAD_CACHE"] = "1"
    wanted = set(filter(None, args.engines.split(",")))
    report: dict = {
        "when": datetime.now(UTC).isoformat(timespec="seconds"),
        "machine": f"{platform.platform()} {platform.processor() or platform.machine()}",
        "python": sys.version.split()[0],
        "runs": args.runs,
        "journals": {},
    }
    for journal in args.journals:
        size = journal.stat().st_size
        entry: dict = {"bytes": size, "cold": {}, "warm": {}, "edit": {}}
        report["journals"][str(journal)] = entry
        print(f"\n## {journal} ({size / 1024:.0f} KiB)\n")
        print("| engine | cold s (median ± sd) | min s | peak RSS MiB | balances vs Beancount |")
        print("|---|---|---|---|---|")
        oracle: Balances | None = None
        for name, spec in engines(journal).items():
            if wanted and not any(part in name for part in wanted):
                continue
            if spec is None:
                print(f"| {name} | not available | | | |")
                continue
            command, reader = spec
            results = measure(command, args.runs)
            balances = reader(results[0]["out"])
            if name == "beancount":
                oracle, verdict = balances, "oracle"
            elif oracle is None:
                verdict = "no oracle"
            else:
                differing = {
                    k for k in balances.keys() | oracle.keys() if balances.get(k) != oracle.get(k)
                }
                verdict = (
                    f"{len(balances)} rows identical"
                    if not differing
                    else f"{len(differing)} differ, e.g. {sorted(differing)[:2]}"
                )
            times = [result["s"] for result in results]
            peak = max(result["rss_kb"] for result in results) / 1024
            entry["cold"][name] = {"times": times, "peak_mib": peak, "balances": verdict}
            print(f"| {name} | {spread(times)} | {min(times):.3f} | {peak:.0f} | {verdict} |")
            sys.stdout.flush()
        if args.no_warm or not (SITE / "textmoney_ledgermill").is_dir():
            continue
        print(
            "\n| variant | warm load s | retained MiB | balances() s "
            "| edit: delete s | edit: add s |"
        )
        print("|---|---|---|---|---|---|")
        for variant, label in (("textmoney", "A current"), ("ledgermill", "C/D ledgermill")):
            warm = python_json(WARM, variant, str(journal), str(args.runs))
            edit = python_json(EDIT, variant, str(journal), str(max(3, args.runs // 2)))
            entry["warm"][label], entry["edit"][label] = warm, edit
            print(
                f"| {label} | {spread(warm['times'])} | {warm['retained'] / 2**20:.0f} | "
                f"{warm['balances_query']:.3f} | {spread(edit['delete'])} | {spread(edit['add'])} |"
            )
            sys.stdout.flush()
    out = ROOT / "build/ledgermill" / f"bench-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nJSON: {out}")


if __name__ == "__main__":
    main()
