"""Includes through the Android folder adapter, against an in-memory model of the bridge."""

import asyncio
import base64
import posixpath
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.domain.journals import document_hash
from app.domain.ledger import JournalRefused
from app.domain.recovery import SaveRecord
from app.domain.storage import digest
from app.infrastructure.android_storage import AndroidFolder
from app.journal import FILENAME, Journal
from app.storage import RecoveryRequired

URI = "content://synthetic/tree/test"
MAIN = 'include "accounts.beancount"\ninclude "2026/*.beancount"\n'
ACCOUNTS = """2026-01-01 open Assets:Cash UAH
2026-01-01 open Expenses:Food
"""
JANUARY = """2026-01-05 * "Shop" "Bread"
  Expenses:Food  40.00 UAH
  Assets:Cash   -40.00 UAH
"""


def encoded(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def decoded(value: object) -> bytes:
    assert isinstance(value, str)
    return base64.b64decode(value)


def record(data: bytes, phase: str = "complete") -> bytes:
    """The save record of a file that holds `data`."""
    hashed = digest(data)
    assert hashed is not None
    return SaveRecord(None, hashed, None, phase).encode()


class Tree:
    """The granted folder: files by their path, folders wherever a path has one."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = {name: text.encode() for name, text in files.items()}
        self.times = dict.fromkeys(self.files, 1)
        self.calls: list[tuple[str, dict]] = []
        self.bridge = MagicMock()
        self.bridge.call = AsyncMock(side_effect=self.call)

    def put(self, name: str, data: bytes) -> None:
        self.times[name] = self.times.get(name, 0) + 1
        self.files[name] = data

    def entries(self, folder: str) -> list[dict] | None:
        found: dict[str, dict] = {}
        prefix = f"{folder}/" if folder else ""
        for name, data in self.files.items():
            if not name.startswith(prefix):
                continue
            child, _, below = name.removeprefix(prefix).partition("/")
            found[child] = {
                "name": child,
                "isDir": bool(below),
                "length": 0 if below else len(data),
                "lastModified": 1 if below else self.times[name],
            }
        return list(found.values()) if found or not folder else None

    def pending(self, folder: str) -> list[str]:
        return sorted(
            item["name"]
            for item in self.entries(posixpath.join(folder, "backups")) or ()
            if item["name"].endswith("-pending.beancount")
        )

    async def call(self, method: str, **args: object) -> dict[str, object]:
        self.calls.append((method, args))
        return {"ok": True, "value": self.execute(method, args)}

    def execute(self, method: str, args: dict) -> object:
        folder = "/".join(args.get("directory", ()))
        name = posixpath.join(folder, str(args["filename"]))
        record = posixpath.join(folder, f".{args['filename']}.recovery.json")
        backups = posixpath.join(folder, "backups")
        if method == "status":
            return True
        if method == "read":
            return encoded(self.files.get(name))
        if method == "list_directory":
            return self.entries(folder)
        if method == "list_siblings":
            return [item["name"] for item in self.entries(folder) or () if not item["isDir"]]
        if method == "read_files":
            assert len(args["files"]) <= 20
            answers = []
            for item in args["files"]:
                below = "/".join(item["directory"])
                path = posixpath.join(below, item["name"])
                if path not in self.files:
                    answers.append({"state": "missing"})
                    continue
                marker = posixpath.join(below, f".{item['name']}.recovery.json")
                answers.append(
                    {
                        "state": "ok",
                        "data": encoded(self.files[path]),
                        "marker": encoded(self.files.get(marker)),
                        "pending": self.pending(below),
                    }
                )
            return answers
        if method == "recovery":
            return {
                "current": encoded(self.files.get(name)),
                "marker": encoded(self.files.get(record)),
                "pending": self.pending(folder),
                "backup": None,
            }
        if method == "backup":
            self.put(posixpath.join(backups, args["name"]), decoded(args["data"]))
            return f"backups/{args['name']}"
        if method == "write":
            self.put(record, decoded(args["record"]))
            self.put(name, decoded(args["data"]))
            return None
        if method == "finish_write":
            self.put(record, decoded(args["completed"]))
            return None
        if method == "commit_backup":
            done = args["name"].replace("-pending.", "-committed.")
            old = posixpath.join(backups, args["name"])
            self.put(posixpath.join(backups, done), self.files.pop(old))
            return f"backups/{done}"
        if method == "list_backups":
            return []
        raise AssertionError(method)


def books(**files: str) -> Tree:
    """A journal whose main file has been saved here before, so that it needs no review."""
    tree = Tree(
        {FILENAME: MAIN, "accounts.beancount": ACCOUNTS, "2026/01.beancount": JANUARY} | files
    )
    main = tree.files[FILENAME]
    tree.put(f".{FILENAME}.recovery.json", record(main))
    return tree


def journal(tree: Tree) -> Journal:
    return Journal(AndroidFolder(tree.bridge, URI, FILENAME), today=lambda: date(2026, 3, 1))


def test_included_files_are_opened_without_a_review_and_saved_in_their_folders() -> None:
    async def scenario() -> None:
        tree = books()
        opened = journal(tree)
        await opened.load()
        assert opened.ready
        assert opened.files.names == (FILENAME, "accounts.beancount", "2026/01.beancount")
        main = tree.files[FILENAME]
        await opened.add_expense(
            "Assets:Cash",
            "Expenses:Food",
            "5",
            "Cafe",
            "2026-02-01",
            "Coffee",
            into="2026/01.beancount",
        )
        assert b'"Coffee"' in tree.files["2026/01.beancount"] and tree.files[FILENAME] == main
        assert "2026/.01.beancount.recovery.json" in tree.files
        assert any(name.startswith("2026/backups/01-") for name in tree.files)
        writes = [args for method, args in tree.calls if method == "write"]
        assert [args["directory"] for args in writes] == [["2026"]]
        assert writes[0]["included"] is True and writes[0]["filename"] == "01.beancount"
        # Saved once, it is still opened without a review.
        again = journal(tree)
        await again.load()
        assert again.ready

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "pattern",
    ["/books/a.beancount", "../a.beancount", "2026/../../a.beancount", "*/../a.beancount"],
)
def test_an_include_leaving_the_folder_is_refused(pattern: str) -> None:
    async def scenario() -> None:
        tree = books()
        tree.put(FILENAME, f'include "{pattern}"\n'.encode())
        tree.put(f".{FILENAME}.recovery.json", record(tree.files[FILENAME]))
        opened = journal(tree)
        with pytest.raises(JournalRefused, match="include_outside"):
            await opened.load()
        assert not opened.ready

    asyncio.run(scenario())


def test_a_step_up_inside_the_folder_is_followed() -> None:
    async def scenario() -> None:
        tree = books(**{"2026/01.beancount": 'include "../extra.beancount"\n' + JANUARY})
        tree.put("extra.beancount", b"; extra\n")
        opened = journal(tree)
        await opened.load()
        assert "extra.beancount" in opened.files.names

    asyncio.run(scenario())


def test_an_interrupted_save_of_an_included_file_is_reviewed() -> None:
    async def scenario() -> None:
        tree = books()
        text = tree.files["2026/01.beancount"]
        tree.put("2026/.01.beancount.recovery.json", record(text, "prepared"))
        opened = journal(tree)
        with pytest.raises(RecoveryRequired):
            await opened.load()
        assert opened.storage.recovery_file == "2026/01.beancount" and opened.recovery_valid
        reviewed = opened.storage.recovery_folder
        assert isinstance(reviewed, AndroidFolder) and reviewed.directory == ("2026",)
        assert not opened.ready

    asyncio.run(scenario())


def test_a_poll_reads_again_only_after_a_listing_changed() -> None:
    async def scenario() -> None:
        tree = books()
        opened = journal(tree)
        await opened.load()

        async def reads() -> int:
            before = len(tree.calls)
            await opened.poll()
            return sum(method == "read_files" for method, _ in tree.calls[before:])

        assert await reads()  # The first poll has nothing to compare with.
        for _ in range(8):
            assert not await reads()
        tree.put("2026/02.beancount", b"; new\n")
        assert await reads()
        assert "2026/02.beancount" in opened.files.names

    asyncio.run(scenario())


def test_every_twelfth_poll_reads_everything() -> None:
    async def scenario() -> None:
        tree = books()
        opened = journal(tree)
        await opened.load()
        full = []
        for number in range(1, 25):
            before = len(tree.calls)
            await opened.poll()
            if any(method == "read_files" for method, _ in tree.calls[before:]):
                full.append(number)
        assert full == [1, 12, 24]

    asyncio.run(scenario())


def test_the_main_file_keeps_its_identity() -> None:
    folder = AndroidFolder(MagicMock(), URI, FILENAME)
    assert folder.identity == document_hash(URI, FILENAME)
    assert folder.included("2026/01.beancount").backup_prefix == "01"
    assert folder.included("2026").backup_prefix == "2026.beancount"
