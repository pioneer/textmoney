"""Issue #104 benchmark worker: one engine variant on one journal, in the calling process.

The same file runs on the desktop (``python bench_worker.py '<json config>'``, one subprocess
per configuration) and inside the Android probe app (one ``os.fork`` child per configuration).
Either way a configuration owns its process, so peak resident memory is never contaminated by
another variant. The result is one JSON-serialisable dict, schema ``ledgermill-bench/2``.

Variants (all end in TextMoney's domain ``Ledger``):

* ``A``: the current engine, ``JournalCodec.parse``.
* ``C``: Ledgermill through the baseline binding path, ``LedgermillCodec`` (dict tree).
* ``E``: Ledgermill with Rust-built rows, ``LedgermillRowsCodec``.

Modes: ``load`` (cold parse, warm parses, phases, memory, equivalence digests) and ``edit``
(delete and add cycles with validation latency).
"""

import gc
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

SCHEMA = "ledgermill-bench/2"
FILENAME = "textmoney.beancount"
TODAY = date(2026, 12, 15)


def memory() -> dict[str, int]:
    """Resident set (``VmRSS``) and its peak (``VmHWM``) of this process, in KiB."""
    values: dict[str, int] = {}
    try:
        with open("/proc/self/status", encoding="ascii") as status:
            for line in status:
                key, _, rest = line.partition(":")
                if key in {"VmRSS", "VmHWM"}:
                    values[key] = int(rest.split()[0])
    except OSError:
        pass
    return values


def summary(times: list[float]) -> dict[str, float | int]:
    if not times:
        return {"runs": 0}
    spread = statistics.stdev(times) if len(times) > 1 else 0.0
    median = statistics.median(times)
    return {
        "runs": len(times),
        "median": median,
        "min": min(times),
        "max": max(times),
        "stdev": spread,
        "cv": spread / median if median else 0.0,
    }


def getprop(name: str) -> str:
    try:
        completed = subprocess.run(
            ["getprop", name], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return completed.stdout.strip()


def device_info() -> dict[str, Any]:
    """What the result needs to be comparable: hardware, OS, Python and memory."""
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
    }
    try:
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                key, _, rest = line.partition(":")
                if key in {"MemTotal", "MemAvailable"}:
                    info[f"{key}_kib"] = int(rest.split()[0])
    except OSError:
        pass
    android = {
        name: getprop(prop)
        for name, prop in {
            "model": "ro.product.model",
            "manufacturer": "ro.product.manufacturer",
            "android_release": "ro.build.version.release",
            "android_sdk": "ro.build.version.sdk",
            "abis": "ro.product.cpu.abilist",
            "soc": "ro.soc.model",
            "hardware": "ro.hardware",
        }.items()
    }
    if any(android.values()):
        info["android"] = android
    frequencies = []
    for index in range(os.cpu_count() or 0):
        path = Path(f"/sys/devices/system/cpu/cpu{index}/cpufreq/cpuinfo_max_freq")
        try:
            frequencies.append(int(path.read_text().strip()) // 1000)
        except (OSError, ValueError):
            frequencies.append(None)
    if any(frequencies):
        info["cpu_max_mhz"] = frequencies
    return info


def ledger_digest(ledger: Any) -> dict[str, Any]:
    """A hash of everything the domain ``Ledger`` holds, via the dataclass ``repr``.

    ``repr`` keeps each ``Decimal``'s exact digits and exponent, so two ledgers share a digest only
    when they are identical, not merely equal. Transactions are hashed one by one.
    """
    digest = hashlib.sha256()
    for name in ledger.__dataclass_fields__:
        value = getattr(ledger, name)
        if name == "transactions":
            for transaction in value:
                digest.update(repr(transaction).encode())
        else:
            digest.update(f"{name}={value!r}".encode())
    return {"sha256": digest.hexdigest(), "transactions": len(ledger.transactions)}


def balances_digest(ledger: Any) -> dict[str, Any]:
    """Per account and currency sums, as Beancount would report them, hashed and counted."""
    totals: dict[tuple[str, str], Decimal] = {}
    for transaction in ledger.transactions:
        for posting in transaction.postings:
            key = (posting.account, posting.currency)
            totals[key] = totals.get(key, Decimal(0)) + posting.amount
    lines = [f"{a}\t{c}\t{v}" for (a, c), v in sorted(totals.items()) if v]
    return {
        "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
        "rows": len(lines),
    }


def factory(variant: str) -> Any:
    """The codec class of ``variant``; imports are part of the cold cost and timed by the caller."""
    if variant == "A":
        from app.infrastructure.beancount_journal import JournalCodec

        return JournalCodec
    if variant == "C":
        from textmoney_ledgermill.codec import LedgermillCodec

        return LedgermillCodec
    if variant == "E":
        from textmoney_ledgermill.codec_rows import LedgermillRowsCodec

        return LedgermillRowsCodec
    raise ValueError(f"unknown variant {variant!r}")


def phases(variant: str, codec: Any, text: str) -> dict[str, float]:
    """Where one load spends its time. Measured after the timed runs, on an extra load."""
    import textmoney_ledgermill as lm

    if variant == "A":
        return {}
    result: dict[str, float] = {}
    started = time.perf_counter()
    loaded = lm.load_text(text, FILENAME, rows=variant == "E")
    result["native_call_s"] = time.perf_counter() - started
    # The two native passes alone: which of them the call waits for, and how much running them
    # side by side costs on this device (the emulator showed far more than the desktop does).
    started = time.perf_counter()
    lm.load([(FILENAME, text)], syntax=False)
    result["engine_alone_s"] = time.perf_counter() - started
    started = time.perf_counter()
    lm.parse_syntax(text)
    result["syntax_alone_s"] = time.perf_counter() - started
    started = time.perf_counter()
    lm.load_text(text, FILENAME, rows=variant == "E", parallel=False)
    result["native_sequential_s"] = time.perf_counter() - started
    if variant == "E":
        for name, millis in loaded.timings():
            result[f"native_{name}_s"] = millis / 1000
        crossing = result.get("native_materialise_s", 0.0) + result.get("native_rows_s", 0.0)
    else:
        started = time.perf_counter()
        loaded.syntax(0)
        crossing = time.perf_counter() - started
        result["rust_to_python_s"] = crossing
    started = time.perf_counter()
    ledger = codec.convert(loaded, text)
    convert = time.perf_counter() - started
    result["convert_s"] = convert
    # The reference convert builds the syntax tree itself, so it contains one more crossing.
    result["python_domain_s"] = convert - (crossing if variant == "C" else 0.0)
    started = time.perf_counter()
    ledger.balances(today=TODAY)
    result["balances_validation_s"] = time.perf_counter() - started
    result["python_domain_s"] -= result["balances_validation_s"]
    return result


def run_load(config: dict[str, Any]) -> dict[str, Any]:
    variant = config["variant"]
    path = Path(config["journal"])
    text = path.read_text(encoding="utf-8")
    result: dict[str, Any] = {
        "mode": "load",
        "variant": variant,
        "journal": config.get("name", path.stem),
        "bytes": len(text.encode()),
        "journal_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "rss_start_kib": memory().get("VmRSS"),
    }
    started = time.perf_counter()
    cls = factory(variant)
    if variant != "A":
        import textmoney_ledgermill  # noqa: F401  # the binding's import is part of start-up
    result["import_s"] = time.perf_counter() - started
    codec = cls(today=lambda: TODAY)
    gc.collect()
    before = memory().get("VmRSS", 0)
    started, cpu = time.perf_counter(), time.process_time()
    ledger = codec.parse(text)
    result["cold_s"] = time.perf_counter() - started
    result["cold_cpu_s"] = time.process_time() - cpu
    result["rss_after_cold_kib"] = memory().get("VmRSS")
    result["hwm_after_cold_kib"] = memory().get("VmHWM")
    warm, warm_cpu = [], []
    for _ in range(config.get("warm", 2)):
        ledger = None  # the old ledger is released first: one ledger plus one parse in flight
        gc.collect()
        started, cpu = time.perf_counter(), time.process_time()
        ledger = codec.parse(text)
        warm.append(time.perf_counter() - started)
        warm_cpu.append(time.process_time() - cpu)
    gc.collect()
    result["warm_s"] = warm
    result["warm_cpu_s"] = warm_cpu
    result["retained_kib"] = memory().get("VmRSS", 0) - before
    result["hwm_kib"] = memory().get("VmHWM")
    result["path"] = getattr(
        codec, "last_path", "reference-codec" if variant == "C" else "current-engine"
    )
    result["ledger"] = ledger_digest(ledger)
    result["balances"] = balances_digest(ledger)
    started = time.perf_counter()
    for _ in range(3):
        ledger.balances(today=TODAY)
    result["balances_query_s"] = (time.perf_counter() - started) / 3
    result["phases"] = phases(variant, codec, text) if config.get("phases", True) else {}
    return result


def run_edit(config: dict[str, Any]) -> dict[str, Any]:
    """Delete-then-add cycles on a copy of the journal, with validation latency."""
    import asyncio
    import shutil

    variant = config["variant"]
    cycles = config.get("cycles", 5)
    source = Path(config["journal"])
    work = Path(tempfile.mkdtemp(prefix="ledgermill-edit-"))
    shutil.copy(source, work / FILENAME)
    result: dict[str, Any] = {
        "mode": "edit",
        "variant": variant,
        "journal": config.get("name", source.stem),
        "cycles": cycles,
        "rss_start_kib": memory().get("VmRSS"),
    }
    try:
        if variant == "A":
            from app.infrastructure.desktop_storage import DesktopFolder
            from app.journal import Journal

            async def main() -> None:
                journal = Journal(DesktopFolder(str(work), FILENAME))
                started = time.perf_counter()
                await journal.load()
                result["load_s"] = time.perf_counter() - started
                deletes, adds = [], []
                for index in range(cycles):
                    transactions = journal.ledger.transactions
                    target = transactions[len(transactions) // 2]
                    started = time.perf_counter()
                    await journal.delete_transaction(target.id, journal.source)
                    deletes.append(time.perf_counter() - started)
                    account, category = journal.ledger.accounts[0], journal.ledger.categories[0]
                    day = max(t.date for t in journal.ledger.transactions).isoformat()
                    started = time.perf_counter()
                    await journal.add_expense(
                        account.id, category.id, "1.25", "Bench", day, f"Bench {index}"
                    )
                    adds.append(time.perf_counter() - started)
                result["delete_s"], result["add_s"] = deletes, adds

            asyncio.run(main())
            # The current engine validates by parsing the whole candidate again.
            result["validation_note"] = "A validates by a full parse: its edit time contains it"
        else:
            result.update(edit_with_spans(variant, work, cycles))
        result["hwm_kib"] = memory().get("VmHWM")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return result


def edit_with_spans(variant: str, work: Path, cycles: int) -> dict[str, Any]:
    from textmoney_ledgermill.editing import SpanEditor

    cls = factory(variant)
    codec = cls(today=lambda: TODAY)
    fast = variant == "E"
    started = time.perf_counter()
    editor = SpanEditor.open(work, [FILENAME], light=fast, rows=fast)
    ledger = codec.convert(editor.loaded, editor.files[FILENAME].decode())
    result: dict[str, Any] = {"load_s": time.perf_counter() - started}
    steps: dict[str, dict[str, list[float]]] = {
        kind: {name: [] for name in ("locate", "validate", "write", "convert", "total")}
        for kind in ("delete", "add")
    }
    for index in range(cycles):
        started = time.perf_counter()
        refs = [r for r in editor.directives(FILENAME) if r.kind == "transaction"]
        located = time.perf_counter()
        validated_start = time.perf_counter()
        outcome = editor.replace(refs[len(refs) // 2], None)
        validated = time.perf_counter()
        editor.commit(outcome)
        written = time.perf_counter()
        ledger = codec.convert(editor.loaded, editor.files[FILENAME].decode())
        done = time.perf_counter()
        record = steps["delete"]
        record["locate"].append(located - started)
        record["validate"].append(validated - validated_start)
        record["write"].append(written - validated)
        record["convert"].append(done - written)
        record["total"].append(done - started)
        account, category = ledger.accounts[0], ledger.categories[0]
        day = max(t.date for t in ledger.transactions).isoformat()
        money = f"1.25 {account.currency}"
        text = (
            f'{day} * "Bench" "Bench {index}"\n  time: "12:00"\n'
            f"  {category.id} {money}\n  {account.id} -{money}"
        )
        started = time.perf_counter()
        outcome = editor.insert(FILENAME, text)
        validated = time.perf_counter()
        editor.commit(outcome)
        written = time.perf_counter()
        ledger = codec.convert(editor.loaded, editor.files[FILENAME].decode())
        done = time.perf_counter()
        record = steps["add"]
        record["locate"].append(0.0)
        record["validate"].append(validated - started)
        record["write"].append(written - validated)
        record["convert"].append(done - written)
        record["total"].append(done - started)
    result["steps"] = steps
    result["delete_s"] = steps["delete"]["total"]
    result["add_s"] = steps["add"]["total"]
    result["final_ledger"] = ledger_digest(ledger)
    return result


PROFILES: dict[str, dict[str, int]] = {
    # Every configuration runs in its own process: `procs` fresh processes, each doing one cold
    # parse then `warm` more; one edit process per variant and journal with `edit_cycles` cycles.
    # The current engine's large-journal edit cycles cost minutes each, so they are fewer.
    "standard": {"procs": 5, "warm": 2, "edit_cycles": 5, "slow_a_warm": 1, "slow_a_cycles": 3},
    "quick": {"procs": 3, "warm": 1, "edit_cycles": 2, "slow_a_warm": 0, "slow_a_cycles": 1},
}
ORDER = ("E", "C", "A")


def plan(profile: str, journals: dict[str, str]) -> list[dict[str, Any]]:
    """The configurations of a run, journal by journal, variants interleaved per repetition so
    that thermal drift on a phone does not favour whichever variant ran first."""
    settings = PROFILES[profile]
    configs: list[dict[str, Any]] = []
    for name, path in journals.items():
        slow = name == "large"
        for repetition in range(settings["procs"]):
            for variant in ORDER:
                warm = settings["slow_a_warm"] if slow and variant == "A" else settings["warm"]
                configs.append(
                    {
                        "mode": "load",
                        "variant": variant,
                        "journal": path,
                        "name": name,
                        "warm": warm,
                        "repetition": repetition,
                    }
                )
        for variant in ORDER:
            cycles = (
                settings["slow_a_cycles"] if slow and variant == "A" else settings["edit_cycles"]
            )
            configs.append(
                {
                    "mode": "edit",
                    "variant": variant,
                    "journal": path,
                    "name": name,
                    "cycles": cycles,
                }
            )
    return configs


def run(config: dict[str, Any]) -> dict[str, Any]:
    """Run one configuration; an exception becomes an ``error`` result, never a lost run."""
    for extra in config.get("paths", []):
        if extra not in sys.path:
            sys.path.insert(0, extra)
    try:
        result = run_edit(config) if config.get("mode") == "edit" else run_load(config)
    except Exception as exc:  # noqa: BLE001 - reported in the result, with its traceback
        import traceback

        result = {
            "mode": config.get("mode", "load"),
            "variant": config.get("variant"),
            "journal": config.get("name"),
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc()[-1500:],
        }
    result["schema"] = SCHEMA
    return result


if __name__ == "__main__":
    print(json.dumps(run(json.loads(sys.argv[1]))))
