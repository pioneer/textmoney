"""A save into a hand-written journal adds its entry and touches nothing else (#130).

Synthetic journals only. Each journal is rebuilt from its seed, so a failure replays.
"""

import asyncio
import random
from datetime import date
from pathlib import Path

import pytest
from beancount import loader

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal
from tools import engine_check, perf_journal

TODAY = date(2026, 12, 15)
NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
ENGINES = pytest.mark.parametrize(
    "engine", [False, pytest.param(True, marks=NEW_ENGINE)], ids=["codec", "ledgermill"]
)
SEEDS = range(8)


def hand_written(seed: int) -> tuple[str, list[str]]:
    """A journal and the forms it is written in; the seeds together use every form."""
    rng = random.Random(f"saves:{seed}")
    names = list(engine_check.FORMS)
    forms = [name for name in names if name == names[seed % len(names)] or rng.random() < 0.5]
    source = perf_journal.build("tiny", date(2026, 12, 1), seed=seed)[0]
    return engine_check.rewrite(source, rng, forms), forms


@ENGINES
@pytest.mark.parametrize("seed", SEEDS)
def test_adding_an_expense_keeps_every_byte_before_it(
    tmp_path: Path, engine: bool, seed: int
) -> None:
    text, forms = hand_written(seed)
    path = tmp_path / FILENAME
    path.write_bytes(text.encode("utf-8"))

    async def scenario() -> None:
        journal = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: TODAY,
            reader=reader_factory(engine),
        )
        await journal.load()
        assert journal.ready, f"{forms}: {journal.refusal}"
        count = len(journal.ledger.transactions)

        await journal.add_expense(
            "Assets:Cash",
            "Expenses:Cafes",
            "12.34",
            "Round trip",
            "2026-12-02",
            "Added by the test",
            "2026-12-02T12:00:00",
        )

        written = path.read_bytes()
        assert written.startswith(text.encode("utf-8")), forms
        added = written[len(text.encode("utf-8")) :].decode("utf-8")
        assert '2026-12-02 * "Round trip" "Added by the test"' in added, forms
        assert "Expenses:Cafes 12.34 EUR" in added and "Assets:Cash -12.34 EUR" in added, forms
        assert len(journal.ledger.transactions) == count + 1
        assert [error.message for error in loader.load_string(written.decode("utf-8"))[1]] == []

    asyncio.run(scenario())
