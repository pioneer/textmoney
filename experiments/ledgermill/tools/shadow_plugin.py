"""Pytest plugin: run every ``JournalCodec.parse`` of the test suite through Ledgermill too.

Load with ``-p experiments.ledgermill.tools.shadow_plugin`` (``uv run inv ledgermill-shadow``). The
current codec's result is still what the tests receive; each disagreement (a different
``Ledger``, or one codec refusing what the other accepts) is appended as one JSON line to
``LEDGERMILL_SHADOW_LOG``. Journals themselves are never written to the log, only hashes.
"""

import hashlib
import json
import os
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.domain.ledger import LedgerError
from app.infrastructure.beancount_journal import JournalCodec
from experiments.ledgermill.tools.binding import import_binding

codec_module: Any = import_binding("textmoney_ledgermill.codec")
rows_module: Any = import_binding("textmoney_ledgermill.codec_rows")


def outcome(call) -> tuple[str, object]:
    try:
        return "ok", call()
    except LedgerError as exc:
        return "refused", exc


def differences(current: object, candidate: object) -> list[str]:
    """Names of the differing ``Ledger`` fields and, inside tuples, item attributes."""
    fields = getattr(current, "__dataclass_fields__", None)
    if fields is None or type(candidate) is not type(current):
        return []
    found = []
    for name in fields:
        left, right = getattr(current, name), getattr(candidate, name)
        if left == right:
            continue
        if isinstance(left, tuple) and isinstance(right, tuple) and len(left) == len(right):
            for a, b in zip(left, right, strict=True):
                if a != b:
                    found.extend(f"{name}.{inner}" for inner in differences(a, b) or ["?"])
                    break
        else:
            found.append(name)
    return found


@pytest.fixture(autouse=True)
def ledgermill_shadow(request: pytest.FixtureRequest) -> Iterator[None]:
    if codec_module is None:
        raise pytest.UsageError("Build the binding first: uv run inv ledgermill-build")
    log = Path(os.environ["LEDGERMILL_SHADOW_LOG"])
    original = JournalCodec.parse

    def parse(self: JournalCodec, text: str):
        current = outcome(lambda: original(self, text))
        candidate = outcome(lambda: codec_module.LedgermillCodec(today=self.today).parse(text))
        if current[0] != candidate[0] or (current[0] == "ok" and current[1] != candidate[1]):
            record = {
                "test": request.node.nodeid,
                "journal_sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                "current": current[0] if current[0] == "ok" else str(current[1]),
                "ledgermill": candidate[0] if candidate[0] == "ok" else str(candidate[1]),
                "fields": differences(current[1], candidate[1]),
            }
            dump = os.environ.get("LEDGERMILL_SHADOW_DUMP")
            if dump:  # synthetic test journals only, for debugging one divergence
                target = Path(dump) / f"{record['journal_sha256']}.beancount"
                target.write_text(text, encoding="utf-8", newline="")
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record) + "\n")
        # Variant E must answer exactly as the reference Ledgermill codec: same Ledger, or the
        # same refusal text. Which path it took is counted (a fast path that never runs is no
        # result).
        rows_codec = rows_module.LedgermillRowsCodec(today=self.today)
        rows = outcome(lambda: rows_codec.parse(text))
        path = "fast" if rows_codec.last_path == "fast" else "reference"
        with log.with_suffix(".paths").open("a", encoding="utf-8") as stream:
            stream.write(path + "\n")
        same = rows[0] == candidate[0] and (
            rows[1] == candidate[1] if rows[0] == "ok" else str(rows[1]) == str(candidate[1])
        )
        if not same:
            record = {
                "test": request.node.nodeid,
                "journal_sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                "current": "variant E vs reference codec",
                "ledgermill": rows[0] if rows[0] == "ok" else str(rows[1]),
                "fields": differences(candidate[1], rows[1]) or ["E"],
                "variant_e_path": rows_codec.last_path,
            }
            with log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record) + "\n")
        if isinstance(current[1], LedgerError):
            raise current[1]
        return current[1]

    JournalCodec.parse = parse  # type: ignore[method-assign]
    try:
        yield
    finally:
        JournalCodec.parse = original  # type: ignore[method-assign]


def outcome_class(text: str) -> str:
    if text == "ok":
        return "ok"
    if "rejected the journal (" in text:
        return "engine: " + text.split("rejected the journal (", 1)[1].split(":", 1)[0]
    return "refused: " + text.split(": ", 1)[-1][:70]


def pytest_terminal_summary(terminalreporter: Any) -> None:
    path = os.environ.get("LEDGERMILL_SHADOW_LOG")
    if not path or hasattr(terminalreporter.config, "workerinput"):
        return
    log = Path(path)
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    terminalreporter.section("Ledgermill shadow codec")
    terminalreporter.write_line(f"{len(rows)} disagreements; log: {log}")
    paths = log.with_suffix(".paths")
    if paths.exists():
        taken = Counter(paths.read_text().split())
        terminalreporter.write_line(f"variant E paths: {dict(taken)}")
    counts = Counter(
        (outcome_class(row["current"]), outcome_class(row["ledgermill"]), ",".join(row["fields"]))
        for row in rows
    )
    for (current, candidate, fields), count in counts.most_common():
        terminalreporter.write_line(
            f"{count:5}  current={current}  ledgermill={candidate}  {fields}".rstrip()
        )
