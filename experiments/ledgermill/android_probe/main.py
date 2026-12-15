"""Issue #104 device benchmark: the current engine against Ledgermill, on this phone.

Staged and built by ``uv run inv ledgermill-android-probe`` as its own app (bundle id
``dev.textmoney.ledgermillprobe``), with a copy of TextMoney's ``app`` package, the deterministic
synthetic journals, their reference digests and ``bench-config.json``. On start it runs smoke
tests, then every benchmark configuration of the staged profile, each in its own forked process
so one variant's peak memory never contaminates another's (``bench_worker.py`` is the same code
the desktop uses). Everything is printed to logcat (tag ``flet.python``) in
``LEDGERMILL_BENCH_*`` lines for ``uv run inv ledgermill-device-bench`` to collect, shown on
screen, and written as JSON to the app's data folder. Synthetic data only.
"""

import json
import os
import select
import signal
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import bench_report
import bench_worker
import flet as ft

HERE = Path(__file__).resolve().parent
CHUNK = 3000  # logcat cuts an entry near 4 KB
CONFIG_TIMEOUT_S = 3600
FORK = {"works": False}

SMOKE_JOURNAL = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Assets:Bank EUR
2026-01-01 open Expenses:Food
2026-01-01 open Equity:Opening-Balances

2026-01-02 * "Opening"
  Assets:Cash  100.00 EUR
  Equity:Opening-Balances  -100.00 EUR

; a comment that belongs to nobody
2026-01-03 * "Café" "Croissant ☕" #trip ^receipt
  time: "09:30"
  Expenses:Food  2.50 EUR
  Assets:Cash   -2.50 EUR
"""


def emit(tag: str, payload: Any, sequence: int = 0) -> None:
    """One logcat line, or numbered chunks when the JSON is longer than a log entry."""
    text = payload if isinstance(payload, str) else json.dumps(payload)
    if len(text) <= CHUNK:
        print(f"{tag} {text}", flush=True)
        return
    parts = [text[start : start + CHUNK] for start in range(0, len(text), CHUNK)]
    for index, part in enumerate(parts, 1):
        print(f"{tag} {sequence} {index}/{len(parts)} {part}", flush=True)


def fork_works() -> bool:
    """Whether a forked child can run Python here and report back (checked once, up front)."""
    if sys.platform == "win32":
        return False
    if not hasattr(os, "fork"):
        return False
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.write(writer, b"ok")
        finally:
            os._exit(0)
    os.close(writer)
    answer = os.read(reader, 2)
    os.close(reader)
    os.waitpid(pid, 0)
    return answer == b"ok"


def isolated(config: dict[str, Any]) -> dict[str, Any]:
    """Run one configuration in a forked child; a dead or hung child is a result, not a crash.

    Without a working ``fork`` the configuration runs in this process and says so
    (``isolated: false``): its peak memory then includes the earlier runs.
    """
    if sys.platform == "win32":
        return bench_worker.run(config) | {"isolated": False}
    if not FORK["works"]:
        return bench_worker.run(config) | {"isolated": False}
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:  # child: only Python and Rust threads of its own run here
        status = 1
        try:
            os.close(reader)
            data = json.dumps(bench_worker.run(config)).encode()
            with os.fdopen(writer, "wb") as stream:
                stream.write(data)
            status = 0
        finally:
            os._exit(status)
    os.close(writer)
    chunks: list[bytes] = []
    deadline = time.monotonic() + CONFIG_TIMEOUT_S
    timed_out = False
    with os.fdopen(reader, "rb") as stream:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                os.kill(pid, signal.SIGKILL)
                break
            ready, _, _ = select.select([stream], [], [], min(remaining, 5))
            if ready:
                block = os.read(stream.fileno(), 1 << 20)
                if not block:
                    break
                chunks.append(block)
    _, status = os.waitpid(pid, 0)
    if timed_out or not chunks:
        return {
            "schema": bench_worker.SCHEMA,
            "mode": config["mode"],
            "variant": config["variant"],
            "journal": config["name"],
            "error": "timed out" if timed_out else f"child ended without a result ({status})",
            "isolated": True,
        }
    return json.loads(b"".join(chunks)) | {"isolated": True}


def smoke() -> list[dict[str, Any]]:
    """Checks that must hold on this device before any number is believed."""
    import textmoney_ledgermill as lm
    from textmoney_ledgermill.codec import LedgermillCodec
    from textmoney_ledgermill.codec_rows import LedgermillRowsCodec

    from app.domain.ledger import LedgerError
    from app.infrastructure.beancount_journal import JournalCodec

    items: list[dict[str, Any]] = []

    def check(name: str, call: Any) -> None:
        try:
            ok, detail = call()
        except Exception:  # noqa: BLE001 - a failing check is a result
            ok, detail = False, traceback.format_exc()[-300:]
        items.append({"name": name, "ok": bool(ok), "detail": detail})

    def outcome(codec: Any, text: str) -> tuple[str, Any]:
        try:
            return "ok", codec.parse(text)
        except LedgerError as exc:
            return "refused", str(exc)

    check(
        "binding versions",
        lambda: (True, f"ledgermill {lm.LEDGERMILL_VERSION}, parser {lm.PARSER_VERSION}"),
    )

    def engine_panic() -> tuple[bool, str]:
        loaded = lm.load_text('option "operating_currency" "﻿EUR"\n')
        codes = [finding["code"] for finding in lm.errors(loaded.findings())]
        return codes[:1] == ["engine-panic"] and loaded.postings() == [], str(codes[:2])

    def parser_panic() -> tuple[bool, str]:
        loaded = lm.load_text(
            '2026-01-01 * "x"\n  Assets:Cash (1 / 0) EUR\n  Assets:Bank\n', rows=True
        )
        message = loaded.syntax(0)["errors"][0][0]
        return (
            not loaded.syntax(0)["ok"]
            and loaded.rows is None
            and "stopped unexpectedly" in message
            and bool(loaded.irregular),
            f"{message[:60]} / {loaded.irregular}",
        )

    def panic_refusal() -> tuple[bool, str]:
        text = 'option "operating_currency" "﻿EUR"\n'
        results = [outcome(codec, text) for codec in (LedgermillCodec(), LedgermillRowsCodec())]
        return all(kind == "refused" for kind, _ in results) and results[0] == results[1], str(
            results[1][1]
        )[:80]

    def fallback_equals_reference() -> tuple[bool, str]:
        text = (
            SMOKE_JOURNAL
            + '\n2026-01-04 * "Split"\n  Expenses:Food (10.00 / 4) EUR\n  Assets:Bank\n'
        )
        rows_codec = LedgermillRowsCodec()
        reference = outcome(LedgermillCodec(), text)
        result = outcome(rows_codec, text)
        return result == reference and rows_codec.last_path.startswith(
            "reference"
        ), rows_codec.last_path[:60]

    def three_way() -> tuple[bool, str]:
        current = outcome(JournalCodec(), SMOKE_JOURNAL)
        baseline = outcome(LedgermillCodec(), SMOKE_JOURNAL)
        rows_codec = LedgermillRowsCodec()
        rows = outcome(rows_codec, SMOKE_JOURNAL)
        return (
            current[0] == "ok" and current == baseline == rows and rows_codec.last_path == "fast",
            rows_codec.last_path,
        )

    def expression_text(terms: int) -> str:
        chain = "+".join(["1"] * terms)
        return (
            f'2026-01-01 open Assets:Cash EUR\n2026-01-02 * "c"\n'
            f"  Assets:Cash ({chain}) EUR\n  Assets:Cash\n"
        )

    def deep_expression() -> tuple[bool, str]:
        # 20,000 terms overflowed the old 2 MiB syntax-pass stack (SIGSEGV on the desktop).
        loaded = lm.load_text(expression_text(20_000), "main.beancount")
        return loaded.syntax(0)["ok"], f"syntax ok={loaded.syntax(0)['ok']}"

    def oversized_line() -> tuple[bool, str]:
        loaded = lm.load_text(expression_text(150_000), "main.beancount")
        codes = [finding["code"] for finding in lm.errors(loaded.findings())]
        return codes == ["input-refused"] and not loaded.syntax(0)["ok"], str(codes)

    check("engine panic is an error finding", engine_panic)
    check("a 20,000-term expression does not overflow the stack", deep_expression)
    check("a line over 256 KiB is refused explicitly", oversized_line)
    check("parser panic is an explicit syntax error", parser_panic)
    check("panic input is refused identically by C and E", panic_refusal)
    check("irregular journal falls back and equals the reference", fallback_equals_reference)
    check("A, C and E build the same ledger", three_way)
    return items


def run_all(progress: Any) -> dict[str, Any]:
    config = json.loads((HERE / "bench-config.json").read_text(encoding="utf-8"))
    journals = {name: str(HERE / "journals" / f"{name}.beancount") for name in config["journals"]}
    report: dict[str, Any] = {
        "schema": bench_worker.SCHEMA,
        "kind": "device",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "profile": {"name": config["profile"], **bench_worker.PROFILES[config["profile"]]},
        "device": bench_worker.device_info(),
        "journals": {name: {"expected": config["expected"][name]} for name in journals},
        "notes": ["each configuration ran in a forked child process of the app"],
        "results": [],
        "smoke": [],
        "complete": False,
    }
    FORK["works"] = fork_works()
    if not FORK["works"]:
        report["notes"] = ["fork is unavailable: configurations shared one process"]
    emit(
        "LEDGERMILL_BENCH_START",
        {
            "device": report["device"],
            "profile": report["profile"],
            "fork": FORK["works"],
            "journals": report["journals"],
        },
    )
    report["smoke"] = smoke()
    emit("LEDGERMILL_BENCH_SMOKE", report["smoke"])
    configs = bench_worker.plan(config["profile"], journals)
    emit("LEDGERMILL_BENCH_PLAN", {"configurations": len(configs)})
    for index, item in enumerate(configs, 1):
        progress(f"{index}/{len(configs)}: {item['mode']} {item['variant']} {item['name']}")
        result = isolated(item)
        result["repetition"] = item.get("repetition")
        report["results"].append(result)
        emit("LEDGERMILL_BENCH_RESULT", result, sequence=index)
    report["complete"] = True
    return report


def main(page: ft.Page) -> None:
    page.title = "Ledgermill benchmark"
    status = ft.Text("Starting…")
    output = ft.Text("", selectable=True, font_family="monospace", size=11)

    def progress(message: str) -> None:
        status.value = message
        page.update()

    def run() -> None:
        try:
            report = run_all(progress)
        except Exception:  # noqa: BLE001 - reported to logcat and the screen
            text = traceback.format_exc()
            print("LEDGERMILL_BENCH_FAILED " + json.dumps(text[-3000:]), flush=True)
            status.value, output.value = "Failed", text
        else:
            folder = Path(os.environ.get("FLET_APP_STORAGE_DATA") or HERE)
            target = folder / "ledgermill-bench.json"
            target.write_text(json.dumps(report, indent=2), encoding="utf-8")
            emit("LEDGERMILL_BENCH_DONE", {"results": len(report["results"]), "file": str(target)})
            status.value, output.value = f"Done: {target}", bench_report.render(report)
        button.disabled = False
        page.update()

    def again(_: ft.Event[ft.Button]) -> None:
        button.disabled = True
        status.value = "Running…"
        page.update()
        page.run_thread(run)

    button = ft.Button("Run again", on_click=again, disabled=True)
    page.add(ft.SafeArea(ft.Column([status, button, output], scroll=ft.ScrollMode.AUTO)))
    page.run_thread(run)


if __name__ == "__main__":
    ft.run(main)
