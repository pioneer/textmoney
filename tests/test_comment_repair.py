"""Repairing the comments an old deletion left behind (#131). Synthetic journals only."""

import asyncio
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from beancount import loader
from test_android_recovery import SafProvider

from app.domain.ledger import JournalRefused, LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.leftover_comments import CommentRepair
from app.journal import FILENAME, Journal
from app.storage import RecoveryRequired, WriteError

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

HEAD = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Expenses:Food\n"
)
SPENT = '2026-01-02 * "Shop" "Lunch"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n'
# What #124 left behind: the entry was deleted, its comment stayed indented.
BROKEN = (
    HEAD
    + "\n  ; my private note\n"
    + SPENT
    + "\n2026-01-09 open Expenses:Later\n\n\t; second note\n"
)
FIXED = (
    HEAD + "\n; my private note\n" + SPENT + "\n2026-01-09 open Expenses:Later\n\n; second note\n"
)
OTHER_PROBLEM = "\n2026-03-01 close Expenses:Nope\n"


def official_errors(source: str) -> list[object]:
    return list(loader.load_string(source)[1])


def desktop(tmp_path: Path, text: str, *, engine: bool = True) -> tuple[Journal, Path]:
    path = tmp_path / FILENAME
    path.write_bytes(text.encode())
    return Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(engine)), path


def backups(tmp_path: Path) -> list[bytes]:
    return [
        path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file() and path.name != FILENAME and "backup" in str(path).lower()
    ]


async def refused(journal: Journal) -> None:
    with pytest.raises(JournalRefused):
        await journal.load()


def test_the_refusal_names_every_leftover_and_nothing_is_written_yet(tmp_path: Path) -> None:
    assert official_errors(BROKEN) != [], "the starting journal must be invalid"
    journal, path = desktop(tmp_path, BROKEN)
    asyncio.run(refused(journal))
    assert not journal.ready
    assert journal.refusal is not None and journal.refusal.repair is not None
    assert journal.refusal.repair.changes == ((5, "  ; my private note"), (12, "\t; second note"))
    assert journal.refusal.error.line == 5
    assert path.read_bytes() == BROKEN.encode()
    assert backups(tmp_path) == []


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_repair_writes_a_backup_and_opens_the_journal(tmp_path: Path, newline: str) -> None:
    broken, fixed = BROKEN.replace("\n", newline), FIXED.replace("\n", newline)
    journal, path = desktop(tmp_path, broken)

    async def scenario() -> str | None:
        await refused(journal)
        assert journal.refusal is not None
        return await journal.repair_leftover_comments(journal.refusal)

    backup = asyncio.run(scenario())
    assert backup is not None
    assert path.read_bytes() == fixed.encode()
    assert backups(tmp_path) == [broken.encode()]
    assert journal.ready and journal.refusal is None and journal.storage.loaded
    assert official_errors(fixed.replace("\r\n", "\n")) == []
    assert len(journal.ledger.transactions) == 1
    assert journal.source == fixed


def test_the_repaired_journal_is_the_one_written_correctly_from_the_start(tmp_path: Path) -> None:
    broken_dir, fixed_dir = tmp_path / "broken", tmp_path / "fixed"
    broken_dir.mkdir()
    fixed_dir.mkdir()
    journal, _ = desktop(broken_dir, BROKEN)
    reference, _ = desktop(fixed_dir, FIXED)

    async def scenario() -> None:
        await refused(journal)
        assert journal.refusal is not None
        await journal.repair_leftover_comments(journal.refusal)
        await reference.load()

    asyncio.run(scenario())
    assert journal.ledger == reference.ledger


def test_another_problem_is_written_anyway_and_stays_refused(tmp_path: Path) -> None:
    journal, path = desktop(tmp_path, BROKEN + OTHER_PROBLEM)

    async def scenario() -> JournalRefused:
        await refused(journal)
        assert journal.refusal is not None
        first = journal.refusal
        with pytest.raises(JournalRefused) as raised:
            await journal.repair_leftover_comments(first)
        return raised.value

    error = asyncio.run(scenario())
    assert path.read_bytes() == (FIXED + OTHER_PROBLEM).encode()
    assert len(backups(tmp_path)) == 1 and backups(tmp_path)[0] == (BROKEN + OTHER_PROBLEM).encode()
    assert not journal.ready
    assert journal.refusal is not None and journal.refusal.error is error
    assert error.line == FIXED.count("\n") + 2
    assert journal.refusal.repair is None


def test_a_file_changed_by_another_app_is_not_overwritten(tmp_path: Path) -> None:
    journal, path = desktop(tmp_path, BROKEN)
    outside = (BROKEN + "; outside edit\n").encode()

    async def scenario() -> None:
        await refused(journal)
        assert journal.refusal is not None
        refusal = journal.refusal
        path.write_bytes(outside)
        with pytest.raises(ConflictError):
            await journal.repair_leftover_comments(refusal)
        assert journal.storage.draft == BROKEN

    asyncio.run(scenario())
    assert path.read_bytes() == outside
    assert backups(tmp_path) == []
    assert not journal.ready and not journal.storage.loaded


def test_a_refusal_that_is_no_longer_current_changes_nothing(tmp_path: Path) -> None:
    journal, path = desktop(tmp_path, BROKEN)

    async def scenario() -> None:
        await refused(journal)
        assert journal.refusal is not None
        old = journal.refusal
        await refused(journal)  # reloaded meanwhile: another refusal object
        with pytest.raises(ConflictError, match="comment_repair_stale"):
            await journal.repair_leftover_comments(old)
        # Not the current text any more.
        journal.storage.draft = BROKEN + "; changed\n"
        with pytest.raises(ConflictError, match="comment_repair_stale"):
            await journal.repair_leftover_comments(journal.refusal)

    asyncio.run(scenario())
    assert path.read_bytes() == BROKEN.encode()
    assert backups(tmp_path) == []


def test_a_refusal_without_a_repair_changes_nothing(tmp_path: Path) -> None:
    journal, path = desktop(tmp_path, HEAD + OTHER_PROBLEM)

    async def scenario() -> None:
        await refused(journal)
        assert journal.refusal is not None and journal.refusal.repair is None
        with pytest.raises(ConflictError, match="comment_repair_stale"):
            await journal.repair_leftover_comments(journal.refusal)

    asyncio.run(scenario())
    assert path.read_bytes() == (HEAD + OTHER_PROBLEM).encode()


def test_a_repair_that_the_engine_would_still_refuse_is_never_written(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    journal, path = desktop(tmp_path, BROKEN)

    async def scenario() -> None:
        await refused(journal)
        assert journal.refusal is not None and journal.refusal.repair is not None
        # The scanner and the engine disagree: the "repair" leaves the leftovers where they are.
        liar = replace(
            journal.refusal, repair=CommentRepair(journal.refusal.repair.changes, BROKEN)
        )
        journal.refusal = liar
        with caplog.at_level(logging.DEBUG), pytest.raises(LedgerError) as raised:
            await journal.repair_leftover_comments(liar)
        assert str(raised.value) == "comment_repair_failed"

    asyncio.run(scenario())
    assert path.read_bytes() == BROKEN.encode()
    assert backups(tmp_path) == []
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "line 5" in messages and "private note" not in messages


def test_no_journal_text_is_logged_by_the_repair(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    journal, _ = desktop(tmp_path, BROKEN)

    async def scenario() -> None:
        with caplog.at_level(logging.DEBUG):
            await refused(journal)
            assert journal.refusal is not None
            await journal.repair_leftover_comments(journal.refusal)

    asyncio.run(scenario())
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "private note" not in logged and "second note" not in logged
    assert "Leftover comments repaired (2 lines)" in logged


def test_the_established_reader_opens_the_journal_and_has_nothing_to_repair(
    tmp_path: Path,
) -> None:
    journal, path = desktop(tmp_path, BROKEN, engine=False)
    asyncio.run(journal.load())
    assert journal.ready and journal.refusal is None
    assert path.read_bytes() == BROKEN.encode()


def android_journal(provider: SafProvider) -> Journal:
    return Journal(provider.folder(), reader=reader_factory(True))


def test_android_repair_goes_through_the_guarded_write(tmp_path: Path) -> None:
    provider = SafProvider(BROKEN.encode())
    journal = android_journal(provider)

    async def scenario() -> str | None:
        await refused(journal)
        assert journal.refusal is not None
        return await journal.repair_leftover_comments(journal.refusal)

    backup = asyncio.run(scenario())
    assert backup and "-committed." in backup
    assert provider.data == FIXED.encode()
    assert provider.backups[backup.removeprefix("backups/")] == BROKEN.encode()
    assert provider.calls.index("backup") < provider.calls.index("write")
    assert provider.calls.index("write") < provider.calls.index("finish_write")
    assert journal.ready


def test_an_interrupted_android_repair_is_recovered_as_any_save(tmp_path: Path) -> None:
    provider = SafProvider(BROKEN.encode())
    journal = android_journal(provider)

    async def scenario() -> Journal:
        await refused(journal)
        assert journal.refusal is not None
        provider.fault = "timeout"
        with pytest.raises(WriteError):
            await journal.repair_leftover_comments(journal.refusal)
        assert not journal.ready and not journal.storage.loaded
        provider.fault = ""
        fresh = android_journal(provider)
        with pytest.raises(RecoveryRequired):
            await fresh.load()
        return fresh

    fresh = asyncio.run(scenario())
    assert provider.data == FIXED.encode()
    assert fresh.recovery_valid
    asyncio.run(fresh.accept_recovery())
    assert fresh.ready
