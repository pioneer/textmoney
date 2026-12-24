"""A journal of several files: opening, saving and noticing changes. Synthetic data only."""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest
from beancount import loader
from beancount.core import data as beancount_data

from app.domain.ledger import JournalRefused, KeyedError
from app.domain.storage import ConflictError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import reader_factory
from app.journal import FILENAME, Journal, JournalSnapshotSession, JournalSnapshotState
from app.localization import localized_error
from app.storage import PartialSave, StorageError

TODAY = date(2026, 3, 10)
MAIN = """option "operating_currency" "UAH"
include "accounts.beancount"
include "2026/*.beancount"
"""
ACCOUNTS = """2026-01-01 open Assets:Cash UAH
2026-01-01 open Assets:Bank UAH
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Travel
2026-01-01 open Income:Salary
"""
JANUARY = """; January, typed by hand
2026-01-05 * "Shop" "Bread"
  Expenses:Food  40.00 UAH
  Assets:Cash   -40.00 UAH
"""
FEBRUARY = """2026-02-03 * "Shop" "Milk"
  Expenses:Food  30.00 UAH
  Assets:Cash   -30.00 UAH
"""
FILES = {
    FILENAME: MAIN,
    "accounts.beancount": ACCOUNTS,
    "2026/01.beancount": JANUARY,
    "2026/02.beancount": FEBRUARY,
}
ENGINES = pytest.mark.parametrize("new_engine", [False, True], ids=["old", "new"])


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())


def stored(root: Path) -> dict[str, bytes]:
    """Every file of the folder except backups."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "backups" not in path.parts
    }


def changed(before: dict[str, bytes], root: Path) -> set[str]:
    after = stored(root)
    return {name for name in before | after if before.get(name) != after.get(name)}


def journal_for(root: Path, new_engine: bool = False) -> Journal:
    return Journal(
        DesktopFolder(str(root), FILENAME),
        today=lambda: TODAY,
        reader=reader_factory(new_engine),
    )


async def opened(root: Path, new_engine: bool = False, files: dict[str, str] | None = None):
    write(root, FILES if files is None else files)
    journal = journal_for(root, new_engine)
    await journal.load()
    return journal


def official_movements(root: Path) -> Counter:
    entries, errors, _ = loader.load_file(str(root / FILENAME))
    assert errors == []
    return Counter(
        (
            entry.date,
            tuple(sorted((p.account, p.units.number) for p in entry.postings if p.units)),
        )
        for entry in entries
        if isinstance(entry, beancount_data.Transaction)
    )


def movements(journal: Journal) -> Counter:
    return Counter(
        (item.date, tuple(sorted((p.account, p.amount) for p in item.postings)))
        for item in journal.ledger.transactions
    )


def identifier(journal: Journal, narration: str) -> str:
    return next(t.id for t in journal.ledger.transactions if t.narration == narration)


async def add(journal: Journal, into: str | None, amount: str = "5") -> None:
    await journal.add_expense(
        "Assets:Cash", "Expenses:Food", amount, "Cafe", "2026-03-01", "Coffee", into=into
    )


@ENGINES
def test_every_included_file_counts(tmp_path: Path, new_engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, new_engine)
        assert journal.ready and journal.files.names == tuple(FILES)
        assert movements(journal) == official_movements(tmp_path)

    asyncio.run(scenario())


@ENGINES
@pytest.mark.parametrize("into", [None, "accounts.beancount", "2026/01.beancount"])
def test_a_new_transaction_changes_only_the_chosen_file(
    tmp_path: Path, new_engine: bool, into: str | None
) -> None:
    async def scenario() -> None:
        files = FILES | {"2026/01.beancount": JANUARY.replace("\n", "\r\n")}
        journal = await opened(tmp_path, new_engine, files)
        before = stored(tmp_path)
        await add(journal, into)
        name = into or FILENAME
        assert changed(before, tmp_path) == {name}
        added = stored(tmp_path)[name]
        assert added.startswith(before[name]) and b'"Coffee"' in added
        if name == "2026/01.beancount":
            assert added.count(b"\r\n") == added.count(b"\n")
        assert list((tmp_path / name).parent.glob("backups/*-committed.beancount"))
        assert journal.last_saved_file == name and journal.ready
        assert movements(journal) == official_movements(tmp_path)

    asyncio.run(scenario())


def test_an_unknown_destination_is_stale(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = stored(tmp_path)
        with pytest.raises(ConflictError, match="crud_stale"):
            await add(journal, "2026/03.beancount")
        assert stored(tmp_path) == before

    asyncio.run(scenario())


@ENGINES
def test_edit_and_delete_stay_in_the_entry_file(tmp_path: Path, new_engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, new_engine)
        before = stored(tmp_path)
        milk = identifier(journal, "Milk")
        assert journal.file_of(milk) == "2026/02.beancount"
        await journal.edit_transaction(
            milk,
            "Assets:Cash",
            "Expenses:Food",
            "31",
            "Shop",
            "2026-02-03",
            journal.transaction_for_edit(milk).timestamp,
            "Milk",
            journal.source,
            fee="1",
        )
        assert changed(before, tmp_path) == {"2026/02.beancount"}
        # The fee category it needed went to the same file.
        assert b"open Expenses:" in stored(tmp_path)["2026/02.beancount"]
        before = stored(tmp_path)
        await journal.delete_transaction(identifier(journal, "Bread"), journal.source)
        assert changed(before, tmp_path) == {"2026/01.beancount"}
        assert stored(tmp_path)["2026/01.beancount"].startswith(b"; January, typed by hand\n")
        assert movements(journal) == official_movements(tmp_path)

    asyncio.run(scenario())


@ENGINES
def test_new_records_go_next_to_their_kind(tmp_path: Path, new_engine: bool) -> None:
    async def scenario() -> None:
        budget = '2026-01-01 custom "budget" Expenses:Food "monthly" 100 UAH\n'
        files = FILES | {
            "2026/01.beancount": JANUARY + budget,
        }
        # The old reader reads no balance assertions.
        if new_engine:
            files["2026/02.beancount"] = FEBRUARY + "2026-03-01 balance Assets:Bank 0 UAH\n"
        journal = await opened(tmp_path, new_engine, files)

        async def only(name: str, operation: Callable) -> None:
            before = stored(tmp_path)
            await operation()
            assert changed(before, tmp_path) == {name}
            assert journal.placed_file == name

        await only(
            "accounts.beancount",
            lambda: journal.create_account("Spare", "Spare", "UAH", "10"),
        )
        await only("accounts.beancount", lambda: journal.create_category("Fun", "Fun"))
        await only(
            "2026/01.beancount",
            lambda: journal.save_budget(
                "Expenses:Travel", date(2026, 1, 1), "monthly", "50", "UAH", journal.source
            ),
        )
        if new_engine:
            await only(
                "2026/02.beancount",
                lambda: journal.save_balance_check(
                    "Assets:Bank", date(2026, 3, 2), "0", journal.source
                ),
            )
        before = stored(tmp_path)
        await journal.set_operating_currencies("UAH USD", journal.source)
        assert changed(before, tmp_path) == {FILENAME}
        # A transaction is not placed by its kind.
        await add(journal, "2026/02.beancount")
        assert journal.placed_file is None

    asyncio.run(scenario())


@ENGINES
def test_a_refund_writes_the_expense_link_first(
    tmp_path: Path, new_engine: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, new_engine)
        order: list[str] = []
        write_atomic = DesktopFolder.write

        async def record(self: DesktopFolder, data: bytes, **options) -> None:
            order.append(self.filename)
            await write_atomic(self, data, **options)

        monkeypatch.setattr(DesktopFolder, "write", record)
        before = stored(tmp_path)
        await journal.add_incoming(
            "Assets:Cash",
            "Expenses:Food",
            "10",
            "Shop",
            "2026-03-01",
            "reimbursement",
            related_expense=identifier(journal, "Bread"),
            expected_source=journal.source,
            into="2026/02.beancount",
        )
        assert order == ["01.beancount", "02.beancount"]
        assert changed(before, tmp_path) == {"2026/01.beancount", "2026/02.beancount"}

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [StorageError("Synthetic"), asyncio.CancelledError()])
def test_a_save_stopped_halfway_keeps_the_balances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        balances = journal.ledger.balances()
        write_file = DesktopFolder.write

        async def fail_second(self: DesktopFolder, data: bytes, **options) -> None:
            if self.filename == "02.beancount":
                raise failure
            await write_file(self, data, **options)

        monkeypatch.setattr(DesktopFolder, "write", fail_second)
        refund = journal.add_incoming(
            "Assets:Cash",
            "Expenses:Food",
            "10",
            "Shop",
            "2026-03-01",
            "reimbursement",
            related_expense=identifier(journal, "Bread"),
            expected_source=journal.source,
            into="2026/02.beancount",
        )
        if isinstance(failure, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await refund
        else:
            with pytest.raises(PartialSave) as stopped:
                await refund
            assert stopped.value.saved == ("2026/01.beancount",)
            assert stopped.value.unsaved == ("2026/02.beancount",)
            shown = localized_error("en", stopped.value)
            assert "2026/01.beancount" in shown and "2026/02.beancount" in shown
        assert not journal.ready
        monkeypatch.setattr(DesktopFolder, "write", write_file)
        await journal.load()
        assert journal.ledger.balances() == balances

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["edited", "added", "removed"])
def test_an_outside_change_in_any_file_stops_a_save(tmp_path: Path, change: str) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        if change == "edited":
            write(tmp_path, {"accounts.beancount": ACCOUNTS + "; outside\n"})
        elif change == "added":
            write(tmp_path, {"2026/03.beancount": "; new\n"})
        else:
            (tmp_path / "2026/01.beancount").unlink()
        before = stored(tmp_path)
        with pytest.raises(ConflictError):
            await add(journal, "2026/02.beancount")
        assert stored(tmp_path) == before
        assert not (tmp_path / "2026/backups").exists()

    asyncio.run(scenario())


def test_poll_reloads_a_new_match_and_refuses_a_missing_file(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        assert not await journal.poll()
        write(tmp_path, {"2026/03.beancount": FEBRUARY.replace("02-03", "03-03")})
        assert await journal.poll()
        assert "2026/03.beancount" in journal.files.names
        assert "2026/03.beancount" in journal.external_changes
        (tmp_path / "accounts.beancount").unlink()
        with pytest.raises(JournalRefused) as refused:
            await journal.poll()
        assert (refused.value.file, refused.value.line) == (FILENAME, 2)
        assert not journal.ready and journal.refusal is not None
        assert journal.refusal.source == MAIN
        # Files that could not be read are not reported as removed.
        assert "-2026-02-03" not in journal.external_changes

    asyncio.run(scenario())


REFUSED: list[tuple[str, dict[str, str], str, str, int]] = [
    ("missing", {FILENAME: 'include "none.beancount"\n'}, "include_missing", FILENAME, 1),
    ("no match", {FILENAME: '; x\ninclude "none/*.beancount"\n'}, "include_missing", FILENAME, 2),
    (
        "twice",
        {FILENAME: 'include "a.beancount"\ninclude "a.beancount"\n', "a.beancount": ""},
        "include_twice",
        FILENAME,
        2,
    ),
    (
        "cycle",
        {FILENAME: 'include "a.beancount"\n', "a.beancount": f'include "{FILENAME}"\n'},
        "include_twice",
        "a.beancount",
        1,
    ),
    ("itself", {FILENAME: 'include "*.beancount"\n'}, "include_twice", FILENAME, 1),
    ("folder", {FILENAME: 'include "sub"\n', "sub/a": ""}, "include_unreadable", FILENAME, 1),
    (
        "encrypted",
        {FILENAME: 'include "a.gpg"\n', "a.gpg": ""},
        "include_encrypted",
        FILENAME,
        1,
    ),
    (
        "backup",
        {
            FILENAME: 'include "old/*"\n',
            f"old/x-20260101T000000000000Z-{'a' * 32}-committed.beancount": "",
        },
        "include_backup",
        FILENAME,
        1,
    ),
    (
        "open quote",
        {FILENAME: 'include "a.beancount"\ninclude "b.beancount"\n'}
        | {"a.beancount": '; a\n2026-01-01 event "x" "y\n', "b.beancount": '"\n'},
        "include_open_quote",
        "a.beancount",
        2,
    ),
]


@pytest.mark.parametrize(
    ("files", "reason", "file", "line"),
    [case[1:] for case in REFUSED],
    ids=[case[0] for case in REFUSED],
)
def test_an_include_that_cannot_be_followed(
    tmp_path: Path, files: dict[str, str], reason: str, file: str, line: int
) -> None:
    async def scenario() -> None:
        write(tmp_path, files)
        journal = journal_for(tmp_path)
        with pytest.raises(JournalRefused) as refused:
            await journal.load()
        error = refused.value
        assert (error.reason, error.file, error.line) == (reason, file, line)
        assert not journal.ready
        shown = localized_error("en", error)
        assert shown.startswith(f"{file}, line {line}: ") and "{" not in shown

    asyncio.run(scenario())


def test_a_symlink_and_a_file_that_is_not_text_are_refused(tmp_path: Path) -> None:
    async def scenario() -> None:
        write(tmp_path, {FILENAME: 'include "a.beancount"\n', "real.beancount": ""})
        journal = journal_for(tmp_path)
        (tmp_path / "a.beancount").symlink_to(tmp_path / "real.beancount")
        with pytest.raises(JournalRefused, match="include_unreadable"):
            await journal.load()
        (tmp_path / "a.beancount").unlink()
        (tmp_path / "a.beancount").write_bytes(b"\xff\n")
        with pytest.raises(JournalRefused, match="include_not_utf8"):
            await journal.load()

    asyncio.run(scenario())


@ENGINES
@pytest.mark.parametrize(
    "line",
    [
        "2026-01-01 open\n",
        'option "name_assets" "Vermoegen"\n',
        'option "no_such_option" "1"\n',
        'include "unquoted\n',
        " include x\n",
    ],
)
def test_a_fault_in_an_included_file_is_named(tmp_path: Path, new_engine: bool, line: str) -> None:
    async def scenario() -> None:
        files = FILES | {"2026/01.beancount": JANUARY + line}
        write(tmp_path, files)
        journal = journal_for(tmp_path, new_engine)
        with pytest.raises(JournalRefused) as refused:
            await journal.load()
        assert (refused.value.file, refused.value.line) == ("2026/01.beancount", 5)
        assert not journal.ready and journal.refusal is not None
        assert journal.refusal.source == files["2026/01.beancount"]
        assert journal.refusal.file == "2026/01.beancount"

    asyncio.run(scenario())


def test_the_read_only_view_has_every_file(tmp_path: Path) -> None:
    async def scenario() -> None:
        write(tmp_path, FILES | {"2026/02.beancount": "2026-02-01 open\n"})
        session = JournalSnapshotSession(today=lambda: TODAY)
        session.select(DesktopFolder(str(tmp_path), FILENAME))
        snapshot = await session.read()
        assert snapshot is not None and snapshot.state == JournalSnapshotState.UNLOADABLE
        assert tuple(part.name for part in snapshot.files) == tuple(FILES)
        assert (snapshot.file, snapshot.line) == ("2026/02.beancount", 1)
        assert snapshot.source == "2026-02-01 open\n"

    asyncio.run(scenario())


@pytest.mark.parametrize("pattern", ["2026/*", "*/*.beancount"])
def test_a_backup_an_include_would_match_is_never_made(tmp_path: Path, pattern: str) -> None:
    async def scenario() -> None:
        files = {
            FILENAME: f'include "accounts.beancount"\ninclude "{pattern}"\n',
            "accounts.beancount": ACCOUNTS,
            "2026/01.beancount": JANUARY,
        }
        journal = await opened(tmp_path, files=files)
        before = stored(tmp_path)
        # A backup of the main file goes to `backups`, which `*/*.beancount` matches too.
        into = "2026/01.beancount" if pattern == "2026/*" else None
        with pytest.raises(KeyedError, match="include_backups_matched"):
            await add(journal, into)
        assert stored(tmp_path) == before
        assert not (tmp_path / "2026/backups").exists() and not (tmp_path / "backups").exists()
        assert journal.ready and journal.storage.draft == journal.source

    asyncio.run(scenario())


def test_an_edit_that_changes_nothing(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        milk = next(t for t in journal.ledger.transactions if t.narration == "Milk")
        text = (await journal.transaction_source(milk.id)).text
        before = stored(tmp_path)
        assert await journal.save_transaction_text(milk.id, text, journal.source) is None
        assert stored(tmp_path) == before and not (tmp_path / "2026/backups").exists()
        assert journal.last_saved_file is None
        write(tmp_path, {"accounts.beancount": ACCOUNTS + "; outside\n"})
        with pytest.raises(ConflictError):
            await journal.save_transaction_text(milk.id, text, journal.source)

    asyncio.run(scenario())


def test_a_category_used_in_several_files_cannot_be_moved(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = stored(tmp_path)
        with pytest.raises(KeyedError, match="category_move_files"):
            await journal.plan_category_migration(
                "Expenses:Food", "Expenses:Groceries", journal.source
            )
        assert stored(tmp_path) == before and journal.ready

    asyncio.run(scenario())


def test_a_change_of_two_balances_is_not_written_file_by_file(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        before = stored(tmp_path)
        candidate = journal.files.with_texts(
            {
                "2026/01.beancount": JANUARY.replace("40.00", "41.00"),
                "2026/02.beancount": FEBRUARY.replace("30.00", "31.00"),
            }
        )
        with pytest.raises(KeyedError, match="multi_file_unsafe"):
            await journal._commit(candidate)
        assert stored(tmp_path) == before
        assert journal.ready and journal.storage.draft == journal.source

    asyncio.run(scenario())


def test_no_file_name_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path)
        write(tmp_path, {"2026/01.beancount": JANUARY + "; outside\n"})
        with pytest.raises(ConflictError):
            await add(journal, "2026/02.beancount")
        (tmp_path / "accounts.beancount").unlink()
        with pytest.raises(JournalRefused):
            await journal.load()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())
    text = "\n".join(record.getMessage() + (record.exc_text or "") for record in caplog.records)
    for private in ("accounts", "01.beancount", "02.beancount", "2026/", str(tmp_path)):
        assert private not in text


def test_a_journal_in_one_file_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        write(tmp_path, {FILENAME: ACCOUNTS + JANUARY})
        reads: list[str] = []
        read = DesktopFolder.read

        async def counted(self: DesktopFolder) -> bytes | None:
            reads.append(self.filename)
            return await read(self)

        monkeypatch.setattr(DesktopFolder, "read", counted)
        journal = journal_for(tmp_path)
        await journal.load()
        assert len(reads) == 1 and journal.files.names == (FILENAME,)
        assert not await journal.poll() and len(reads) == 2
        assert journal.file_of(identifier(journal, "Bread")) is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("main", "copies"),
    [
        ('include "2026.beancount"\ninclude "2026-10.beancount"\n', []),
        ('include "./2026-10.beancount"\ninclude "2026.beancount"\n', []),
        ('include "20*.beancount"\n', ["2026-10.beancount"]),
        ('include "2026.beancount"\n', ["2026-10.beancount"]),
    ],
)
def test_files_named_on_purpose_are_no_conflict_copies(
    tmp_path: Path, main: str, copies: list[str]
) -> None:
    async def scenario() -> None:
        journal = await opened(
            tmp_path, files={FILENAME: main, "2026.beancount": "", "2026-10.beancount": ""}
        )
        siblings = await journal.storage.siblings()
        assert [name for name in siblings[""] if name != "2026.beancount"] == copies

    asyncio.run(scenario())


@ENGINES
def test_deleting_the_last_entry_of_a_file_takes_nothing_else(
    tmp_path: Path, new_engine: bool
) -> None:
    async def scenario() -> None:
        files = FILES | {
            # An include between two entries, and comments that open the next file.
            "2026/01.beancount": JANUARY + 'include "../extra.beancount"\n\n' + FEBRUARY,
            "2026/02.beancount": "; February notes\n\n" + FEBRUARY.replace("Milk", "Eggs"),
            "extra.beancount": "; extra\n",
        }
        journal = await opened(tmp_path, new_engine, files)
        before = stored(tmp_path)
        await journal.delete_transaction(identifier(journal, "Bread"), journal.source)
        assert changed(before, tmp_path) == {"2026/01.beancount"}
        assert b'include "../extra.beancount"\n' in stored(tmp_path)["2026/01.beancount"]
        before = stored(tmp_path)
        await journal.delete_transaction(identifier(journal, "Milk"), journal.source)
        assert changed(before, tmp_path) == {"2026/01.beancount"}
        assert stored(tmp_path)["2026/02.beancount"].startswith(b"; February notes\n")

    asyncio.run(scenario())


def test_each_file_keeps_its_own_backups(tmp_path: Path) -> None:
    async def scenario() -> None:
        files = {
            FILENAME: 'include "accounts.beancount"\ninclude "2026"\ninclude "2026.beancount"\n',
            "accounts.beancount": ACCOUNTS,
            "2026": JANUARY,
            "2026.beancount": FEBRUARY,
        }
        journal = await opened(tmp_path, files=files)
        await add(journal, "2026")
        await add(journal, "2026.beancount", "6")
        backups = sorted(path.name for path in (tmp_path / "backups").iterdir())
        assert [name.split("-")[0] for name in backups] == ["2026", "2026.beancount"]
        assert await journal.storage.cleanup_backups() == 0

    asyncio.run(scenario())


def test_a_file_outside_the_folder_is_opened_and_saved_on_the_desktop(tmp_path: Path) -> None:
    async def scenario() -> None:
        books = tmp_path / "books"
        files = {
            FILENAME: 'include "../shared/accounts.beancount"\n' + JANUARY,
        }
        write(tmp_path / "shared", {"accounts.beancount": ACCOUNTS})
        journal = await opened(books, files=files)
        assert journal.files.names == (FILENAME, "../shared/accounts.beancount")
        await add(journal, "../shared/accounts.beancount")
        assert b'"Coffee"' in (tmp_path / "shared" / "accounts.beancount").read_bytes()
        assert list((tmp_path / "shared" / "backups").iterdir())

    asyncio.run(scenario())
