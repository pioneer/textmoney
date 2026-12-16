"""Issue #104 benchmark tooling: the plan, the report and the adb driver, without a device.

Pure Python; these run whether or not the experiment's binding is built. Synthetic data only.
"""

import argparse
import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from experiments.ledgermill.android_probe import bench_worker
from experiments.ledgermill.tools import android_probe, bench_report, device_bench

JOURNALS = {"tiny": "/j/tiny", "realistic": "/j/realistic", "large": "/j/large"}


def test_plan_runs_every_variant_in_its_own_process_and_interleaves_them() -> None:
    plan = bench_worker.plan("standard", JOURNALS)
    loads = [c for c in plan if c["mode"] == "load"]
    edits = [c for c in plan if c["mode"] == "edit"]
    assert len(loads) == 3 * 5 * 3 and len(edits) == 3 * 3  # five processes per variant and journal
    assert all(len({c["variant"]}) == 1 for c in plan)  # one variant per configuration
    first = [c["variant"] for c in loads[:6]]
    assert first == ["E", "C", "A", "E", "C", "A"]  # interleaved against thermal drift
    slow = {(c["variant"], c["name"]): c for c in edits}
    assert slow[("A", "large")]["cycles"] == 3 and slow[("E", "large")]["cycles"] == 5
    assert all(c["cycles"] >= 5 for c in edits if (c["variant"], c["name"]) != ("A", "large"))
    assert len(bench_worker.plan("quick", JOURNALS)) < len(plan)


def test_summary_statistics_report_median_range_and_variability() -> None:
    summary = bench_worker.summary([1.0, 2.0, 4.0, 3.0, 2.0])
    assert summary["runs"] == 5 and summary["median"] == 2.0
    assert (summary["min"], summary["max"]) == (1.0, 4.0)
    assert 0 < summary["cv"] < 1
    assert bench_worker.summary([])["runs"] == 0


def result(
    variant: str, journal: str, cold: float, ledger: str = "L", balances: str = "B"
) -> dict[str, Any]:
    return {
        "mode": "load",
        "variant": variant,
        "journal": journal,
        "cold_s": cold,
        "warm_s": [cold, cold],
        "import_s": 0.1,
        "rss_start_kib": 1000,
        "hwm_kib": 9000,
        "retained_kib": 4000,
        "path": "fast",
        "ledger": {"sha256": ledger, "transactions": 3},
        "balances": {"sha256": balances, "rows": 2},
        "phases": {},
    }


def report(*results: dict[str, Any], expected: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "kind": "device",
        "device": {
            "python": "3.14",
            "machine": "aarch64",
            "cpu_count": 8,
            "android": {"model": "Synthetic"},
        },
        "journals": {"tiny": {"expected": expected or {}}},
        "results": list(results),
        "complete": True,
    }


def test_report_checks_equivalence_across_variants_and_against_the_reference() -> None:
    good = report(
        result("A", "tiny", 2.0), result("E", "tiny", 0.5),
        expected={"ledger_sha256": "L", "balances_sha256": "B"},
    )  # fmt: skip
    text = bench_report.render(good)
    assert "ledgers identical" in text and "balances match Beancount" in text and "4.0×" in text
    bad = report(result("A", "tiny", 2.0), result("E", "tiny", 0.5, ledger="DIFFERENT"))
    assert "ledgers DIFFER" in bench_report.render(bad)
    wrong_reference = report(result("A", "tiny", 2.0), expected={"balances_sha256": "OTHER"})
    assert "balances DIFFER" in bench_report.render(wrong_reference)


def line(tag: str, payload: Any, sequence: int = 0, chunk: int = 40) -> list[str]:
    """What the app prints: one line, or numbered chunks when the JSON is long."""
    text = json.dumps(payload)
    if len(text) <= chunk:
        return [f"{device_bench.TAG}{tag} {text}"]
    parts = [text[start : start + chunk] for start in range(0, len(text), chunk)]
    return [
        f"{device_bench.TAG}{tag} {sequence} {index}/{len(parts)} {part}"
        for index, part in enumerate(parts, 1)
    ]


def test_collector_reassembles_chunked_logcat_lines_in_any_noise() -> None:
    collector = device_bench.Collector()
    big = {"mode": "load", "variant": "E", "journal": "tiny", "cold_s": 0.5, "note": "x" * 200}
    lines = ["I something unrelated\n"]
    lines += line(
        "START", {"device": {"machine": "aarch64"}, "profile": {"name": "quick"}, "journals": {}}
    )
    lines += line("PLAN", {"configurations": 1})
    lines += line("RESULT", big, sequence=1)
    lines += line("DONE", {"results": 1})
    for entry in lines:
        collector.feed(entry + "\n")
    assert collector.results == [big] and collector.done == {"results": 1}
    assert collector.start["device"]["machine"] == "aarch64" and collector.planned == 1


def test_no_device_is_a_pending_step_not_a_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(device_bench.shutil, "which", lambda _: "/usr/bin/adb")
    monkeypatch.setattr(device_bench.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(device_bench, "connected", lambda: [("ABC", "unauthorized")])
    arguments = argparse.Namespace(serial=None, apk=None, timeout=1, allow_emulator=False)
    assert device_bench.run(arguments) == 0
    output = capsys.readouterr().out
    assert "ABC: unauthorized" in output and "PENDING EXTERNAL STEP" in output
    assert "uv run inv ledgermill-device-bench" in output


def test_an_emulator_is_refused_so_it_cannot_pass_for_a_phone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setattr(device_bench.shutil, "which", lambda _: "/usr/bin/adb")
    monkeypatch.setattr(device_bench.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(device_bench, "connected", lambda: [("emulator-5554", "device")])
    monkeypatch.setattr(
        device_bench,
        "describe",
        lambda serial: {
            "serial_is_emulator": True,
            "model": "sdk_gphone64_x86_64",
            "abis": "x86_64",
        },
    )
    arguments = argparse.Namespace(serial=None, apk=None, timeout=1, allow_emulator=False)
    assert device_bench.run(arguments) == 0
    assert "is an emulator" in capsys.readouterr().out


def test_the_apk_for_the_device_abi_is_chosen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("ledgermill-probe-arm64-v8a+armeabi-v7a.apk", "ledgermill-probe-x86_64.apk"):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setattr(device_bench, "APKS", tmp_path)
    assert device_bench.choose_apk("arm64-v8a,armeabi-v7a,armeabi", None).name.startswith(
        "ledgermill-probe-arm64"
    )
    assert device_bench.choose_apk("x86_64,arm64-v8a", None).name == "ledgermill-probe-x86_64.apk"
    assert device_bench.choose_apk("x86_64", "/custom.apk") == Path("/custom.apk")


def test_the_staged_app_names_the_requested_profile_not_a_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a loop variable once overwrote the profile, so the APK asked for ``large``."""
    # `stage` imports the module by its plain name (the tools folder is on `sys.path`), which is
    # not the module object of `experiments.ledgermill.tools.conversion_bench`; patching that one
    # left the real function, which needs the generated journals, in place.
    conversion_bench = importlib.import_module("conversion_bench")

    journals = tmp_path / "journals"
    journals.mkdir()
    for name in JOURNALS:
        (journals / f"{name}.beancount").write_text(
            "2026-01-01 open Assets:Cash\n", encoding="utf-8"
        )
    monkeypatch.setattr(android_probe, "STAGE", tmp_path / "stage")
    monkeypatch.setattr(android_probe, "journal", lambda name: journals / f"{name}.beancount")
    monkeypatch.setattr(conversion_bench, "reference_digests", lambda name: {"ledger": name})
    android_probe.stage(list(JOURNALS), "quick")
    config = json.loads((tmp_path / "stage/src/bench-config.json").read_text(encoding="utf-8"))
    assert config["profile"] == "quick" and config["profile"] in bench_worker.PROFILES
    assert config["journals"] == list(JOURNALS)
