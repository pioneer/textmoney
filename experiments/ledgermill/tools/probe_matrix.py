"""Issue #104, experiment 2: classify Beancount constructs across engines.

Every journal in ``experiments/ledgermill/probes`` (plus TextMoney's compatibility fixture) is
loaded by official Beancount (the oracle), RustLedger, Ledgermill (through the binding) and the
current TextMoney codec. For Ledgermill and RustLedger each probe is classified against the
oracle on booked postings (date, account, units, cost) and on error lines:

* ``same``: same verdict, same postings, errors on the same lines;
* ``rejected``: the engine refuses the construct explicitly (Ledgermill ``unsupported-syntax``);
* ``missed-error``: the oracle reports an error the engine does not (silently ignored);
* ``different``: accepted with different postings, or errors on other lines (potential blocker);
* ``stricter``: the engine reports an error the oracle does not.

Run through ``uv run inv check-compat --probes``. Probe journals are synthetic; results are
printed as Markdown and, with ``--json``, written to a file.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
PROBES = ROOT / "experiments/ledgermill/probes"
FIXTURE = ROOT / "tests/fixtures/compatibility.beancount"
INCLUDED = {"include-part.beancount"}
INCLUDE = re.compile(rb'^include\s+"([^"]+)"[^\n]*', re.MULTILINE)
Row = tuple[str, str, str, Decimal, Decimal | None, str | None]


@dataclass
class Result:
    rows: Counter[Row] = field(default_factory=Counter)
    errors: set[int] = field(default_factory=set)
    refused: list[str] = field(default_factory=list)
    note: str = ""


def decimal(text: str | None) -> Decimal | None:
    return Decimal(text) if text not in (None, "") else None


def official(path: Path) -> Result:
    from beancount import loader
    from beancount.core import data

    loader.initialize(use_cache=False)
    entries, errors, _ = loader.load_file(str(path))
    result = Result()
    for error in errors:
        source = getattr(error, "source", None) or {}
        result.errors.add(int(source.get("lineno") or 0))
    for entry in entries:
        if isinstance(entry, data.Transaction):
            posting: Any
            for posting in entry.postings:
                cost = posting.cost
                result.rows[
                    (
                        entry.date.isoformat(),
                        posting.account,
                        posting.units.currency,
                        posting.units.number,
                        cost.number if cost is not None else None,
                        cost.currency if cost is not None else None,
                    )
                ] += 1
    if errors:
        result.note = "; ".join(error.message.splitlines()[0][:70] for error in errors[:2])
    return result


def rustledger(path: Path) -> Result | None:
    executable = shutil.which("rledger")
    if executable is None:
        return None
    result = Result()
    check = subprocess.run(
        [executable, "check", "--format", "json", str(path)], capture_output=True, text=True
    )
    try:
        report = json.loads(check.stdout)
    except json.JSONDecodeError:
        result.errors.add(0)
        result.note = (check.stdout + check.stderr).strip().splitlines()[0][:70]
        return result
    for item in report.get("diagnostics", []):
        if item.get("severity") == "error":
            result.errors.add(int(item.get("line") or 0))
            result.note = result.note or item.get("message", "")[:70]
    query = subprocess.run(
        [
            executable,
            "query",
            "-f",
            "csv",
            str(path),
            "SELECT date, account, currency, number, cost_number, cost_currency",
        ],
        capture_output=True,
        text=True,
    )
    for line in query.stdout.splitlines()[1:]:
        day, account, currency, number, cost, cost_currency = line.split(",")
        result.rows[
            (day, account, currency, Decimal(number), decimal(cost), cost_currency or None)
        ] += 1
    return result


def ledgermill_files(path: Path, resolve_includes: bool) -> list[tuple[str, str]]:
    """The file set for Ledgermill. With ``resolve_includes`` the caller plays the source
    provider: each ``include`` line becomes a comment of the same length (lines stay put) and the
    included file follows, which is Ledgermill's own several-files semantics."""
    data = path.read_bytes()
    if not resolve_includes:
        return [(path.name, data.decode("utf-8"))]
    included = [match.group(1).decode() for match in INCLUDE.finditer(data)]
    neutral = INCLUDE.sub(lambda match: b";" + match.group(0)[1:], data)
    return [(path.name, neutral.decode("utf-8"))] + [
        (name, (path.parent / name).read_text(encoding="utf-8")) for name in included
    ]


def ledgermill(binding: Any, path: Path, resolve_includes: bool = False) -> Result:
    loaded = binding.load(ledgermill_files(path, resolve_includes), syntax=False)
    result = Result()
    for finding in loaded.findings():
        if finding["code"] == "unsupported-syntax":
            details = json.loads(finding["details"])
            result.refused.append(str(details.get("construct") or details))
        if finding["severity"] == "error":
            result.errors.add(int(finding["line"]))
            result.note = result.note or f"{finding['code']}: {finding['message']}"[:70]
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
    return result


def current(path: Path) -> str:
    from datetime import date

    from app.domain.ledger import LedgerError
    from app.infrastructure.beancount_journal import JournalCodec

    try:
        JournalCodec(today=lambda: date(2026, 12, 15)).parse(path.read_text(encoding="utf-8"))
    except LedgerError as exc:
        return "refused: " + str(exc).split(": ", 1)[-1][:60]
    return "accepted"


def classify(oracle: Result, engine: Result | None) -> str:
    if engine is None:
        return "n/a"
    if engine.refused:
        return "rejected (" + ", ".join(sorted(set(engine.refused))) + ")"
    if oracle.errors and not engine.errors:
        return "missed-error"
    if engine.errors and not oracle.errors:
        return "stricter"
    if oracle.errors:
        return "same" if engine.errors == oracle.errors else "different (error lines)"
    if engine.rows != oracle.rows:
        return "different (postings)"
    return "same"


def run(binding: Any) -> list[dict[str, str]]:
    paths = [FIXTURE] + sorted(p for p in PROBES.glob("*.beancount") if p.name not in INCLUDED)
    rows = []
    with tempfile.TemporaryDirectory(prefix="probe-matrix-"):
        for path in paths:
            oracle = official(path)
            engines: dict[str, Callable[[], Result | None]] = {
                "rustledger": lambda path=path: rustledger(path),
            }
            if binding is not None:
                engines["ledgermill"] = lambda path=path: ledgermill(binding, path)
                if INCLUDE.search(path.read_bytes()):
                    engines["ledgermill+provider"] = lambda path=path: ledgermill(
                        binding, path, resolve_includes=True
                    )
            row = {
                "probe": path.stem,
                "beancount": "errors at " + ",".join(map(str, sorted(oracle.errors)))
                if oracle.errors
                else "ok",
                "textmoney": current(path),
            }
            for name, engine in engines.items():
                outcome = engine()
                row[name] = classify(oracle, outcome)
                if outcome is not None and row[name] not in {"same", "n/a"}:
                    row[name] += f" — {outcome.note}" if outcome.note else ""
            row["oracle_note"] = oracle.note
            rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--json", type=Path, help="also write the matrix to this file")
    args = parser.parse_args()
    # RustLedger (and Beancount) otherwise leave ".<name>.beancount.cache" next to each journal.
    os.environ["BEANCOUNT_DISABLE_LOAD_CACHE"] = "1"
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    from experiments.ledgermill.tools.binding import import_binding

    binding = import_binding()
    if binding is None:
        print("SKIPPED Ledgermill: run `uv run inv ledgermill-build` to build the binding")
    rows = run(binding)
    columns = ["probe", "beancount", "ledgermill", "ledgermill+provider", "rustledger", "textmoney"]
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for row in rows:
        print("| " + " | ".join(row.get(column, "") for column in columns) + " |")
    summary = Counter(row.get("ledgermill", "n/a").split(" ")[0] for row in rows)
    print("\nLedgermill against Beancount: " + ", ".join(f"{k} {v}" for k, v in summary.items()))
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
