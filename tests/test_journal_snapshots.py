import asyncio
import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.ledger import LedgerError
from app.domain.recovery import SaveRecord
from app.domain.storage import digest
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import reader_factory
from app.journal import FILENAME, Journal, JournalSnapshotSession, JournalSnapshotState
from app.storage import StorageError

VALID = (
    'option "title" "Synthetic"\n'
    "1970-01-01 open Assets:Cash USD\n"
    "1970-01-01 open Equity:Opening-Balances\n"
)
EXTERNAL = (
    'option "title" "Synthetic refreshed"\n'
    "1970-01-01 open Assets:Cash USD\n"
    "1970-01-01 open Equity:Opening-Balances\n"
)


@pytest.mark.parametrize(
    ("contents", "state", "source", "diagnostic"),
    [
        (VALID.encode(), JournalSnapshotState.READABLE, VALID, ""),
        (
            b'include "unsupported.beancount"\n',
            JournalSnapshotState.UNLOADABLE,
            'include "unsupported.beancount"\n',
            "Line 1 (Include directive)",
        ),
        (None, JournalSnapshotState.MISSING, "", ""),
        (b"", JournalSnapshotState.EMPTY, "", ""),
        (b"\xff", JournalSnapshotState.INVALID_UTF8, "", "UTF-8"),
    ],
)
def test_snapshot_distinguishes_file_and_accounting_states(
    tmp_path: Path,
    contents: bytes | None,
    state: JournalSnapshotState,
    source: str,
    diagnostic: str,
) -> None:
    async def scenario() -> None:
        if contents is not None:
            (tmp_path / FILENAME).write_bytes(contents)
        folder = DesktopFolder(str(tmp_path), FILENAME)
        session = JournalSnapshotSession()
        session.select(folder)

        snapshot = await session.read()

        assert snapshot is not None
        assert snapshot.state == state
        assert snapshot.source == source
        assert diagnostic in snapshot.diagnostic
        assert session.snapshot == snapshot

    asyncio.run(scenario())


def test_snapshot_reports_lost_access_without_exposing_a_path(tmp_path: Path) -> None:
    async def scenario() -> None:
        folder = DesktopFolder(str(tmp_path), FILENAME)
        session = JournalSnapshotSession()
        session.select(folder)
        tmp_path.rmdir()

        snapshot = await session.read()

        assert snapshot is not None
        assert snapshot.state == JournalSnapshotState.ACCESS_LOST
        assert snapshot.diagnostic
        assert str(tmp_path) not in snapshot.diagnostic

    asyncio.run(scenario())


def test_refresh_updates_only_the_snapshot_and_never_advances_save_baseline(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        path = tmp_path / FILENAME
        path.write_bytes(VALID.encode())
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        original_source = journal.source
        original_draft = journal.storage.draft
        original_hash = journal.storage.last_hash
        session = JournalSnapshotSession()
        session.select(journal.storage.folder)

        first = await session.read()
        path.write_bytes(EXTERNAL.encode())
        refreshed = await session.read()

        assert first is not None and first.source == VALID
        assert refreshed is not None and refreshed.source == EXTERNAL
        assert refreshed != first
        assert journal.source == original_source
        assert journal.storage.draft == original_draft
        assert journal.storage.last_hash == original_hash
        assert journal.ready and journal.storage.loaded
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


def test_snapshot_read_cannot_enable_saves_after_a_failed_load(tmp_path: Path) -> None:
    async def scenario() -> None:
        source = b'include "unsupported.beancount"\n'
        path = tmp_path / FILENAME
        path.write_bytes(source)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        with pytest.raises(LedgerError, match="Line 1"):
            await journal.load()
        baseline = (
            journal.storage.draft,
            journal.storage.last_hash,
            journal.storage.loaded,
            journal.ready,
        )
        session = JournalSnapshotSession()
        session.select(journal.storage.folder)
        folder = journal.storage.folder
        folder.backup = AsyncMock()
        folder.write = AsyncMock()

        snapshot = await session.read()

        assert snapshot is not None
        assert snapshot.state == JournalSnapshotState.UNLOADABLE
        assert (
            journal.storage.draft,
            journal.storage.last_hash,
            journal.storage.loaded,
            journal.ready,
        ) == baseline
        with pytest.raises(LedgerError, match="Reload"):
            await journal.create_account("New", "New account", "USD")
        folder.backup.assert_not_awaited()
        folder.write.assert_not_awaited()
        assert path.read_bytes() == source
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


def test_folder_change_discards_previous_and_late_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(monkeypatch: pytest.MonkeyPatch) -> None:
        first_path = tmp_path / "first"
        second_path = tmp_path / "second"
        first_path.mkdir()
        second_path.mkdir()
        (first_path / FILENAME).write_bytes(VALID.encode())
        (second_path / FILENAME).write_bytes(EXTERNAL.encode())
        first = DesktopFolder(str(first_path), FILENAME)
        second = DesktopFolder(str(second_path), FILENAME)
        session = JournalSnapshotSession()
        session.select(first)
        previous = await session.read()
        assert previous is not None

        started = asyncio.Event()
        release = asyncio.Event()
        original_read = first.read

        async def delayed_read() -> bytes | None:
            started.set()
            await release.wait()
            return await original_read()

        monkeypatch.setattr(first, "read", delayed_read)
        pending = asyncio.create_task(session.read())
        await started.wait()
        session.select(second)
        assert session.snapshot is None
        release.set()

        assert await pending is None
        assert session.snapshot is None
        current = await session.read()
        assert current is not None and current.source == EXTERNAL
        assert session.snapshot == current

    asyncio.run(scenario(monkeypatch))


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.mark.parametrize("recovery_required", [False, True])
def test_android_snapshot_respects_save_recovery_without_writes(
    recovery_required: bool,
) -> None:
    async def scenario() -> None:
        data = VALID.encode()
        record = SaveRecord(
            None,
            digest(data) or "",
            None,
            phase="prepared" if recovery_required else "complete",
        ).encode()
        bridge = MagicMock()
        calls: list[str] = []

        async def call(method: str, **_: object) -> dict[str, object]:
            calls.append(method)
            if method == "recovery":
                return {
                    "ok": True,
                    "value": {
                        "current": _encoded(data),
                        "marker": _encoded(record),
                        "pending": [],
                        "backup": None,
                    },
                }
            if method == "read":
                return {"ok": True, "value": _encoded(data)}
            raise StorageError(f"Unexpected SAF write operation: {method}")

        bridge.call = AsyncMock(side_effect=call)
        session = JournalSnapshotSession()
        session.select(AndroidFolder(bridge, "content://synthetic/tree/test", FILENAME))

        snapshot = await session.read()

        assert snapshot is not None
        assert snapshot.state == (
            JournalSnapshotState.RECOVERY_REQUIRED
            if recovery_required
            else JournalSnapshotState.READABLE
        )
        assert snapshot.source == ("" if recovery_required else VALID)
        expected_calls = ["recovery"] if recovery_required else ["recovery", "read"]
        assert calls == expected_calls

    asyncio.run(scenario())


def test_unloadable_snapshot_names_the_line_and_reason(tmp_path: Path) -> None:
    async def scenario() -> None:
        (tmp_path / FILENAME).write_text(
            VALID + "; note\n2026-02-01 close Assets:Cash\n", encoding="utf-8"
        )
        session = JournalSnapshotSession()
        session.select(DesktopFolder(str(tmp_path), FILENAME))

        snapshot = await session.read()

        assert snapshot is not None
        assert snapshot.line == 5
        assert snapshot.reason == "Unsupported accounting semantics; use the official engine."

    asyncio.run(scenario())


def test_the_viewer_judges_the_file_with_the_chosen_engine(tmp_path: Path) -> None:
    async def scenario() -> None:
        # Today's reader opens a bare heading mark; the new engine does not, and nor does Beancount.
        (tmp_path / FILENAME).write_text(VALID + "*\n", encoding="utf-8")
        session = JournalSnapshotSession()
        session.select(DesktopFolder(str(tmp_path), FILENAME))
        first = await session.read()
        assert first is not None and first.state == JournalSnapshotState.READABLE

        session.use_reader(reader_factory(True))
        assert session.snapshot is None
        second = await session.read()

        assert second is not None and second.state == JournalSnapshotState.UNLOADABLE
        assert second.line == 4 and second.diagnostic.startswith("Line 4")

    asyncio.run(scenario())


def test_a_read_that_started_before_the_engine_changed_is_dropped(tmp_path: Path) -> None:
    async def scenario() -> None:
        (tmp_path / FILENAME).write_text(VALID, encoding="utf-8")
        session = JournalSnapshotSession()
        session.select(DesktopFolder(str(tmp_path), FILENAME))
        pending = asyncio.create_task(session.read())
        await asyncio.sleep(0)

        session.use_reader(reader_factory(True))

        assert await pending is None and session.snapshot is None

    asyncio.run(scenario())
