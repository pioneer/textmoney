import asyncio
import json
from datetime import date
from pathlib import Path

import pytest

from app.icons import IconStore
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.icon_files import DesktopIconFiles
from app.journal import FILENAME, Journal
from app.ui.finance import FOLDER_KEY
from tools import perf_journal

END = date(2026, 12, 1)


def test_tiny_journal_is_deterministic_and_loads(tmp_path: Path) -> None:
    first = perf_journal.write(tmp_path / "first", "tiny", end=END)
    second = perf_journal.write(tmp_path / "second", "tiny", end=END)
    source = (tmp_path / "first/journal" / FILENAME).read_bytes()
    assert source == (tmp_path / "second/journal" / FILENAME).read_bytes()
    assert first == second

    async def load() -> Journal:
        journal = Journal(DesktopFolder(str(tmp_path / "first/journal"), FILENAME))
        await journal.load()
        return journal

    journal = asyncio.run(load())
    assert journal.ready
    assert len(journal.ledger.transactions) == first["transactions"]
    preferences = json.loads(
        (tmp_path / "first/config/textmoney/preferences.json").read_text(encoding="utf-8")
    )
    assert preferences[FOLDER_KEY] == str((tmp_path / "first/journal").resolve())


def test_refuses_a_directory_that_is_not_empty(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("unrelated", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        perf_journal.write(tmp_path, "tiny", end=END)
    assert [path.name for path in tmp_path.iterdir()] == ["keep.txt"]


def test_catalogue_icons_cover_every_account_and_category(tmp_path: Path) -> None:
    statistics = perf_journal.write(tmp_path, "tiny", end=END, icons="catalogue")
    assert statistics["icon_bytes"] > 0

    async def assets() -> set[str]:
        folder = DesktopFolder(str(tmp_path / "journal"), FILENAME)
        store = IconStore(DesktopIconFiles(folder))
        await store.load()
        return set(store.assets)

    expected = {account for account, _, _ in perf_journal.ACCOUNTS} | {
        f"Income:{name}" for name in perf_journal.INCOME
    }
    expected |= {f"Expenses:{name}" for name in perf_journal.CATEGORIES}
    assert asyncio.run(assets()) == expected
