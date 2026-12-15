"""Issue #104, experiment 1: before and after the Rust-side conversion, on identical journals.

``uv run inv conversion-bench --journals tiny,realistic,large --profile standard``

Runs the benchmark worker (``android_probe/bench_worker.py``) once per configuration, each in
its own subprocess, so peak memory belongs to one variant only. Variants: A the current engine,
C the baseline binding (dict tree and Python conversion), E the Rust-built rows. The reference
digests (official Beancount balances, the current engine's ledger) are computed once per journal
and cached next to it. The same worker and schema are used on Android, so the output can be
compared with ``bench_report.py``.

Results go to ``build/ledgermill/conversion-<kind>-<timestamp>.json``; nothing is committed.
"""

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = ROOT / "experiments/ledgermill"
WORKER = EXPERIMENT / "android_probe/bench_worker.py"
SITE = ROOT / "build/ledgermill/site"
JOURNALS = ROOT / "build/ledgermill/journals"

sys.path.insert(0, str(EXPERIMENT / "android_probe"))
sys.path.insert(0, str(EXPERIMENT / "tools"))

import bench_report  # noqa: E402
import bench_worker  # noqa: E402


def journal_path(name: str) -> Path:
    path = JOURNALS / name / "journal/textmoney.beancount"
    if not path.is_file():
        raise SystemExit(
            f"{path} is missing; run `uv run inv perf-journal --profile {name} "
            f"--end 2026-12-01 --target build/ledgermill/journals/{name}`."
        )
    return path


def oracle_balances(path: Path) -> dict[str, Any]:
    """Per account and currency balances from official Beancount, hashed like the worker's."""
    from beancount import loader
    from beancount.core import data

    entries, errors, _ = loader.load_file(str(path))
    if errors:
        raise SystemExit(f"Beancount rejects {path}: {errors[0]}")
    totals: dict[tuple[str, str], Decimal] = {}
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                units = posting.units
                assert units is not None and units.number is not None
                key = (posting.account, units.currency)
                totals[key] = totals.get(key, Decimal(0)) + units.number
    lines = [f"{a}\t{c}\t{v}" for (a, c), v in sorted(totals.items()) if v]
    return {
        "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
        "rows": len(lines),
    }


def reference_digests(name: str) -> dict[str, Any]:
    """Reference digests of a journal: Beancount's balances and the current engine's ledger."""
    path = journal_path(name)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    cache = path.parent.parent / "expected.json"
    if cache.is_file():
        stored = json.loads(cache.read_text())
        if stored.get("journal_sha256") == sha:
            return stored
    sys.path[:0] = [str(ROOT / "src"), str(SITE)]
    result = bench_worker.run(
        {
            "mode": "load",
            "variant": "A",
            "journal": str(path),
            "name": name,
            "warm": 0,
            "phases": False,
        }
    )
    if "error" in result:
        raise SystemExit(f"Reference load failed: {result['error']}")
    oracle = oracle_balances(path)
    if oracle["sha256"] != result["balances"]["sha256"]:
        raise SystemExit(
            f"The current engine's balances differ from Beancount's on {name}; no valid reference."
        )
    stored = {
        "journal_sha256": sha,
        "bytes": result["bytes"],
        "transactions": result["ledger"]["transactions"],
        "ledger_sha256": result["ledger"]["sha256"],
        "balances_sha256": oracle["sha256"],
        "balances_rows": oracle["rows"],
    }
    cache.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    return stored


def run_config(config: dict[str, Any]) -> dict[str, Any]:
    environment = os.environ | {
        "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(SITE), str(ROOT)]),
        "BEANCOUNT_DISABLE_LOAD_CACHE": "1",
    }
    started = time.perf_counter()
    completed = subprocess.run(
        [sys.executable, str(WORKER), json.dumps(config)],
        capture_output=True,
        text=True,
        env=environment,
        check=False,
    )
    try:
        result = json.loads(completed.stdout.splitlines()[-1])
    except (IndexError, json.JSONDecodeError):
        result = {
            "schema": bench_worker.SCHEMA,
            "mode": config["mode"],
            "variant": config["variant"],
            "journal": config["name"],
            "error": f"worker exited {completed.returncode} without a result",
            "traceback": completed.stderr[-1500:],
        }
    result["process_wall_s"] = time.perf_counter() - started
    result["repetition"] = config.get("repetition")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--journals", default="tiny,realistic,large")
    parser.add_argument("--profile", choices=sorted(bench_worker.PROFILES), default="standard")
    parser.add_argument("--kind", default="desktop", help="label stored in the result")
    parser.add_argument("--only", default="", help="comma-separated modes: load, edit")
    args = parser.parse_args()
    names = args.journals.split(",")
    journals = {name: str(journal_path(name)) for name in names}
    report: dict[str, Any] = {
        "schema": bench_worker.SCHEMA,
        "kind": args.kind,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "profile": {"name": args.profile, **bench_worker.PROFILES[args.profile]},
        "device": {
            **bench_worker.device_info(),
            "cpu_model": next(
                (
                    line.split(":", 1)[1].strip()
                    for line in Path("/proc/cpuinfo").read_text().splitlines()
                    if line.startswith("model name")
                ),
                platform.processor(),
            ),
        },
        "journals": {name: {"expected": reference_digests(name)} for name in names},
        "notes": [],
        "results": [],
        "complete": False,
    }
    configs = bench_worker.plan(args.profile, journals)
    if args.only:
        configs = [c for c in configs if c["mode"] in args.only.split(",")]
    target = ROOT / f"build/ledgermill/conversion-{args.kind}-{datetime.now():%Y%m%d-%H%M%S}.json"
    for index, config in enumerate(configs, 1):
        result = run_config(config)
        report["results"].append(result)
        label = f"{config['mode']} {config['variant']} {config['name']}"
        outcome = result.get("error") or f"{result.get('cold_s', result.get('load_s', 0)):.3f}s"
        print(f"[{index}/{len(configs)}] {label}: {outcome}", flush=True)
    report["complete"] = True
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nJSON: {target}\n")
    print(bench_report.render(report))


if __name__ == "__main__":
    main()
