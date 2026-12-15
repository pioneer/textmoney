"""Summarise ``ledgermill-bench/2`` results (desktop, emulator or phone) as Markdown.

``python experiments/ledgermill/tools/bench_report.py results.json [other.json ...]``

A result file is ``{"kind", "device", "journals", "smoke", "results": [...]}`` as written by
``conversion_bench.py`` (desktop) and ``device_bench.py`` (Android). Several files print side
by side, so desktop, emulator and phone numbers can be compared directly. The report also checks
equivalence: every variant of a journal must produce the same ledger and balances digests as the
other variants and as the reference digests computed at staging (official Beancount for the
balances, the current engine for the ledger).
"""

import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

VARIANTS = ("A", "C", "E")
LABELS = {
    "A": "A current engine",
    "C": "C Ledgermill, baseline binding",
    "E": "E Ledgermill, Rust rows",
}


def med(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def fmt(value: float | None, digits: int = 3) -> str:
    return "–" if value is None else f"{value:.{digits}f}"


def spread(values: list[float]) -> str:
    """``median (min–max, cv%)`` of at least one value."""
    if not values:
        return "–"
    median = statistics.median(values)
    cv = statistics.stdev(values) / median * 100 if len(values) > 1 and median else 0.0
    return f"{median:.3f} ({min(values):.3f}–{max(values):.3f}, {cv:.0f}%)"


def mib(kib: float | None) -> str:
    return "–" if kib is None else f"{kib / 1024:.0f}"


def group(results: list[dict[str, Any]]) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for result in results:
        grouped[
            (result.get("journal") or "?", result.get("variant") or "?", result["mode"])
        ].append(result)
    return grouped


def header(report: dict[str, Any]) -> list[str]:
    device = report.get("device", {})
    android = device.get("android", {})
    label = report.get("kind", "?")
    what = f"{android.get('manufacturer', '')} {android.get('model', '')}".strip() or device.get(
        "platform", "?"
    )
    memory = device.get("MemTotal_kib")
    lines = [
        f"### {label}: {what}",
        "",
        f"- Python {device.get('python', '?')} on {device.get('machine', '?')}, "
        f"{device.get('cpu_count', '?')} CPUs"
        + (f", {mib(memory)} MiB RAM" if memory else "")
        + (f", Android {android.get('android_release')}" if android.get("android_release") else ""),
        f"- {len(report['results'])} worker runs, "
        f"{'complete' if report.get('complete', True) else 'INCOMPLETE'}"
        f", recorded {report.get('created', '?')}",
    ]
    for note in report.get("notes", []):
        lines.append(f"- {note}")
    return lines


def load_table(report: dict[str, Any]) -> list[str]:
    grouped = group(report["results"])
    journals = list(report["journals"])
    lines = [
        "",
        "Load (fresh process per run; cold = first parse including nothing else; "
        "seconds: median (min–max, coefficient of variation))",
        "",
        "| journal | variant | cold s | warm s | import s | peak MiB (added) | retained MiB "
        "| runs | path | vs A (cold) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for journal in journals:
        base = med([r["cold_s"] for r in grouped.get((journal, "A", "load"), []) if "cold_s" in r])
        for variant in VARIANTS:
            runs = [r for r in grouped.get((journal, variant, "load"), []) if "cold_s" in r]
            errors = [r for r in grouped.get((journal, variant, "load"), []) if "error" in r]
            if not runs:
                if errors:
                    lines.append(
                        f"| {journal} | {variant} | ERROR {errors[0]['error'][:60]} |||||||"
                    )
                continue
            cold = [r["cold_s"] for r in runs]
            warm = [value for r in runs for value in r.get("warm_s", [])]
            peaks = [r["hwm_kib"] for r in runs if r.get("hwm_kib")]
            added = [r["hwm_kib"] - r["rss_start_kib"] for r in runs if r.get("hwm_kib")]
            retained = [r["retained_kib"] for r in runs]
            paths = sorted({r.get("path", "?") for r in runs})
            ratio = f"{base / med(cold):.1f}×" if base and variant != "A" else ""  # type: ignore[operator]
            lines.append(
                f"| {journal} | {variant} | {spread(cold)} | {spread(warm)} "
                f"| {fmt(med([r['import_s'] for r in runs]))} "
                f"| {mib(max(peaks) if peaks else None)} ({mib(med(added))}) "
                f"| {mib(med(retained))} | {len(runs)} | {', '.join(paths)} | {ratio} |"
            )
    return lines


def phase_table(report: dict[str, Any]) -> list[str]:
    grouped = group(report["results"])
    lines = [
        "",
        "Phases of one load, median over runs (s). Native = the binding call (E includes the "
        "rows' own Rust and Python-object steps); crossing = Rust to Python data; domain = "
        "Python domain objects, kinds and ordering; validation = `Ledger.balances()`.",
        "",
        "| journal | variant | native call | of it: parse / rows / materialise | engine alone / "
        "syntax alone | native call, passes one after the other | crossing (C: syntax dicts) | "
        "domain objects | validation | total | total if sequential (derived) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for journal in report["journals"]:
        for variant in ("C", "E"):
            runs = [r for r in grouped.get((journal, variant, "load"), []) if r.get("phases")]
            if not runs:
                continue

            def phase(name: str) -> float | None:
                return med([r["phases"][name] for r in runs if name in r["phases"]])  # noqa: B023 (called in this iteration)

            crossing = (
                phase("rust_to_python_s") if variant == "C" else phase("native_materialise_s")
            )
            inner = (
                f"{fmt(phase('native_parse_s'))} / {fmt(phase('native_rows_s'))} / {fmt(crossing)}"
                if variant == "E"
                else "–"
            )
            parts = [
                phase("native_call_s"),
                phase("rust_to_python_s") if variant == "C" else None,
                phase("python_domain_s"),
                phase("balances_validation_s"),
            ]
            total = sum(part for part in parts if part is not None)
            sequential = phase("native_sequential_s")
            call = phase("native_call_s")
            derived = (
                total - call + sequential if sequential is not None and call is not None else None
            )
            lines.append(
                f"| {journal} | {variant} | {fmt(phase('native_call_s'))} | {inner} "
                f"| {fmt(phase('engine_alone_s'))} / {fmt(phase('syntax_alone_s'))} "
                f"| {fmt(phase('native_sequential_s'))} "
                f"| {fmt(phase('rust_to_python_s') if variant == 'C' else None)} "
                f"| {fmt(phase('python_domain_s'))} | {fmt(phase('balances_validation_s'))} "
                f"| {fmt(total)} | {fmt(derived)} |"
            )
    return lines


def edit_table(report: dict[str, Any]) -> list[str]:
    grouped = group(report["results"])
    lines = [
        "",
        "Edit cycles (delete one transaction, then add one; seconds, median over all cycles). "
        "Validate = splice plus full candidate check before anything is written.",
        "",
        "| journal | variant | delete s | add s | validate s (delete / add) | write s "
        "| convert to Ledger s | cycles |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for journal in report["journals"]:
        for variant in VARIANTS:
            runs = [r for r in grouped.get((journal, variant, "edit"), []) if "delete_s" in r]
            if not runs:
                continue
            deletes = [v for r in runs for v in r["delete_s"]]
            adds = [v for r in runs for v in r["add_s"]]

            def step(kind: str, name: str) -> float | None:
                return med(
                    [v for r in runs for v in r.get("steps", {}).get(kind, {}).get(name, [])]  # noqa: B023
                )

            validate = (
                f"{fmt(step('delete', 'validate'))} / {fmt(step('add', 'validate'))}"
                if variant != "A"
                else "full parse"
            )
            lines.append(
                f"| {journal} | {variant} | {spread(deletes)} | {spread(adds)} | {validate} "
                f"| {fmt(med([v for k in ('delete', 'add') for v in [step(k, 'write')] if v]))} "
                f"| {fmt(med([v for k in ('delete', 'add') for v in [step(k, 'convert')] if v]))} "
                f"| {len(deletes)} |"
            )
    return lines


def equivalence(report: dict[str, Any]) -> list[str]:
    grouped = group(report["results"])
    lines = [
        "",
        "Equivalence (identical `repr` of every domain object; balances equal Beancount):",
        "",
    ]
    for journal, expected in report["journals"].items():
        ledgers, balances, rows = set(), set(), 0
        for variant in VARIANTS:
            for r in grouped.get((journal, variant, "load"), []):
                if "ledger" in r:
                    ledgers.add(r["ledger"]["sha256"])
                    balances.add(r["balances"]["sha256"])
                    rows += 1
        reference = expected.get("expected", {})
        ledger_ok = len(ledgers) == 1 and (
            not reference.get("ledger_sha256") or ledgers == {reference["ledger_sha256"]}
        )
        balance_ok = len(balances) == 1 and (
            not reference.get("balances_sha256") or balances == {reference["balances_sha256"]}
        )
        lines.append(
            f"- {journal}: {rows} runs; ledgers {'identical' if ledger_ok else 'DIFFER'}, "
            f"balances {'match Beancount' if balance_ok else 'DIFFER'}"
            + ("" if reference else " (no reference digests)")
        )
    return lines


def smoke(report: dict[str, Any]) -> list[str]:
    items = report.get("smoke") or []
    if not items:
        return []
    lines = ["", "Smoke tests:", ""]
    lines += [
        f"- {'ok' if item.get('ok') else 'FAILED'}: {item['name']} {item.get('detail', '')}"
        for item in items
    ]
    return lines


def render(report: dict[str, Any]) -> str:
    lines = header(report) + load_table(report) + phase_table(report) + edit_table(report)
    lines += equivalence(report) + smoke(report)
    return "\n".join(lines)


def main() -> None:
    for path in sys.argv[1:]:
        print(render(json.loads(Path(path).read_text(encoding="utf-8"))), "\n")


if __name__ == "__main__":
    main()
