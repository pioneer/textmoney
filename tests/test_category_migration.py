import asyncio
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beancount import loader
from journal_fixtures import whole_document_migration
from test_journal_saves import SOURCES

from app.domain.category_migration import CategoryMigration
from app.domain.ledger import LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.journal_files import JournalText
from app.journal import FILENAME, Journal
from app.storage import StorageError, StorageSession, WriteError
from tools import perf_journal

NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
ENGINES = pytest.mark.parametrize(
    "engine", [False, pytest.param(True, marks=NEW_ENGINE)], ids=["codec", "ledgermill"]
)


def source(root: str) -> str:
    amount, movement = ("10", "-10") if root == "Expenses" else ("-10", "10")
    return f'''; {root}:Food stays in comments
option "operating_currency" "USD"
2000-01-01 open Assets:Cash USD
2000-01-01 open {root}:Food
    name: "Original display name"
    other: "{root}:Food"
2000-01-01 open {root}:Food:Shops
    name: "Shops"
2000-01-01 open {root}:Food:Hidden
    name: "Hidden"
    textmoney-active: FALSE
2000-01-01 open {root}:Food-Other
2000-01-01 open {root}:Home
2000-01-02 * "Synthetic" "{root}:Food" #synthetic ^shared
    time: "12:01"
    category-ref: {root}:Food:Shops
    keep: "{root}:Food"
    {root}:Food:Shops  {amount} USD ; keep posting
    Assets:Cash  {movement} USD
2000-01-03 * "Synthetic"
    {root}:Food  {amount} USD
    Assets:Cash  {movement} USD
2000-01-04 custom "budget" {root}:Food "monthly" 50 USD ; budget note
2000-01-04 custom "budget" "{root}:Food:Shops" "monthly" 20 USD
2000-01-04 note {root}:Food "{root}:Food"
2000-01-04 document {root}:Food:Hidden "synthetic.pdf"
2000-01-04 custom "synthetic" {root}:Food "{root}:Food"
'''


async def setup(path: Path, text: str, engine: bool = False) -> Journal:
    (path / FILENAME).write_text(text, encoding="utf-8", newline="")
    journal = Journal(DesktopFolder(str(path), FILENAME), reader=reader_factory(engine))
    await journal.load()
    return journal


@pytest.mark.parametrize("root", ["Expenses", "Income"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@ENGINES
def test_subtree_migration_is_lossless_and_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: str, newline: str, engine: bool
) -> None:
    async def scenario() -> None:
        monkeypatch.chdir(tmp_path)
        (tmp_path / "synthetic.pdf").write_bytes(b"synthetic")
        original = source(root).replace("\n", newline)
        journal = await setup(tmp_path, original, engine)
        before = journal.ledger.period_totals(date(2000, 1, 1), date(2000, 1, 31))
        old, new = f"{root}:Food", f"{root}:Home:Meals"
        plan = await journal.plan_category_migration(old, new, original)
        assert (plan.categories, plan.transactions, plan.budgets) == (3, 2, 2)
        assert plan.references == 11
        assert journal.source == original
        assert not (tmp_path / "backups").exists()
        assert not loader.load_string(plan.candidate)[1]
        replace_file = os.replace
        replacements = []

        def verify_replace(staged: Path, target: Path) -> None:
            assert target.read_bytes() == original.encode()
            assert staged.read_bytes() == plan.candidate.encode()
            assert staged.parent == target.parent == tmp_path
            replacements.append(target)
            replace_file(staged, target)

        monkeypatch.setattr("app.infrastructure.desktop_storage.os.replace", verify_replace)
        journal.default_fee_category = old + ":Shops"
        backup = await journal.migrate_category(plan)
        assert backup and (tmp_path / backup).read_bytes() == original.encode()
        assert replacements == [tmp_path / FILENAME]
        assert (tmp_path / FILENAME).read_bytes() == plan.candidate.encode()
        assert journal.ledger.period_totals(date(2000, 1, 1), date(2000, 1, 31)) == before
        assert journal.default_fee_category == new + ":Shops"
        assert {b.account for b in journal.ledger.budgets} == {new, new + ":Shops"}
        expected = original
        for token_before, token_after in [
            (f"open {old}", f"open {new}"),
            (f"    {old} ", f"    {new} "),
            (f"    {old}:", f"    {new}:"),
            (f"category-ref: {old}:", f"category-ref: {new}:"),
            (f'custom "budget" {old}', f'custom "budget" {new}'),
            (f'custom "budget" "{old}', f'custom "budget" "{new}'),
            (f"note {old} ", f"note {new} "),
            (f"document {old}:", f"document {new}:"),
            (f'custom "synthetic" {old} ', f'custom "synthetic" {new} '),
        ]:
            expected = expected.replace(token_before, token_after)
        # A similarly named sibling is never part of the migrated subtree.
        expected = expected.replace(f"open {new}-Other", f"open {old}-Other")
        assert journal.source == expected

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "target",
    [
        "Expenses:Food",
        "Expenses:Food:Nested",
        "Income:Meals",
        "Expenses:Home",
        "Expenses:Food-Other",
        "Expenses:Missing:Meals",
        "Expenses:bad",
    ],
)
@ENGINES
def test_invalid_or_colliding_targets_do_not_write(
    tmp_path: Path, target: str, engine: bool
) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await setup(tmp_path, original, engine)
        with pytest.raises(LedgerError):
            await journal.plan_category_migration("Expenses:Food", target, original)
        assert (tmp_path / FILENAME).read_bytes() == original.encode()
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


@ENGINES
def test_undeclared_destination_descendants_and_quoted_budget_collisions_are_rejected(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        original = source("Expenses") + (
            '2000-01-05 custom "budget" "Expenses:New:Other" "monthly" 10 USD\n'
        )
        journal = await setup(tmp_path, original, engine)
        with pytest.raises(LedgerError, match="category_migration_collision"):
            await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)

    asyncio.run(scenario())


@ENGINES
def test_review_counts_transactions_with_only_typed_metadata_references(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        original = (
            source("Expenses")
            + """2000-01-05 * "Synthetic"
    reference: Expenses:Food
    Expenses:Food-Other 1 USD
    Assets:Cash -1 USD
"""
        )
        journal = await setup(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        assert plan.transactions == 3
        assert "reference: Expenses:New" in plan.candidate
        assert "Expenses:Food-Other 1 USD" in plan.candidate

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["stale", "tampered", "conflict", "backup", "staging"])
@ENGINES
def test_migration_failures_preserve_original_and_do_not_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str, engine: bool
) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await setup(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        disk = original
        error = ConflictError
        if failure == "stale":
            journal.files = JournalText.single(journal.source + "\n; new baseline\n")
        elif failure == "tampered":
            plan = replace(plan, candidate=plan.candidate + "\n")
        elif failure == "conflict":
            disk += "\n; external\n"
            (tmp_path / FILENAME).write_text(disk, newline="")
        elif failure == "backup":
            error = StorageError
            monkeypatch.setattr(
                journal.storage.folder, "backup", AsyncMock(side_effect=StorageError("Synthetic"))
            )
        else:
            error = WriteError
            monkeypatch.setattr(
                "app.infrastructure.desktop_storage.os.fsync",
                MagicMock(side_effect=[None, OSError("Synthetic")]),
            )
        with pytest.raises(error):
            await journal.migrate_category(plan)
        assert (tmp_path / FILENAME).read_bytes() == disk.encode()
        assert not list(tmp_path.glob(".*.tmp"))

    asyncio.run(scenario())


@ENGINES
def test_android_and_unknown_adapters_cannot_migrate_even_when_called_directly(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await setup(tmp_path, source("Expenses"), engine)
        plan = await journal.plan_category_migration(
            "Expenses:Food", "Expenses:New", journal.source
        )
        bridge = MagicMock()
        android = AndroidFolder(bridge, "content://synthetic", FILENAME)
        journal.storage.folder = android
        assert not journal.category_migration_available
        with pytest.raises(StorageError, match="category_migration_atomic_required"):
            await journal.migrate_category(plan)
        session = StorageSession(android)
        with pytest.raises(StorageError, match="category_migration_atomic_required"):
            await session.write(require_atomic=True)
        bridge.call.assert_not_called()
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["backup", "staging"])
@ENGINES
def test_external_writer_during_migration_prevents_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, engine: bool
) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await setup(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        external = original + "; external synthetic edit\n"
        if phase == "backup":
            backup = journal.storage.folder.backup

            async def modified_backup(data: bytes) -> str:
                result = await backup(data)
                (tmp_path / FILENAME).write_text(external, newline="")
                return result

            monkeypatch.setattr(journal.storage.folder, "backup", modified_backup)
        else:
            fsync = os.fsync
            calls = 0

            def modified_fsync(fd: int) -> None:
                nonlocal calls
                calls += 1
                if calls == 2:
                    (tmp_path / FILENAME).write_text(external, newline="")
                fsync(fd)

            monkeypatch.setattr("app.infrastructure.desktop_storage.os.fsync", modified_fsync)
        with pytest.raises(ConflictError):
            await journal.migrate_category(plan)
        assert (tmp_path / FILENAME).read_bytes() == external.encode()
        backups = list((tmp_path / "backups").glob("*-pending.beancount"))
        assert len(backups) == 1 and backups[0].read_bytes() == original.encode()
        assert not list(tmp_path.glob(".*.tmp"))
        assert not journal.ready

    asyncio.run(scenario())


@pytest.mark.parametrize("phase", ["replace", "directory-sync"])
@ENGINES
def test_atomic_migration_explicitly_reports_uncertain_and_committed_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, engine: bool
) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await setup(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        operation = "os.replace" if phase == "replace" else "_sync_directory"
        monkeypatch.setattr(
            f"app.infrastructure.desktop_storage.{operation}",
            MagicMock(side_effect=OSError("Synthetic")),
        )
        with pytest.raises(WriteError) as failure:
            await journal.migrate_category(plan)
        assert failure.value.committed is (None if phase == "replace" else True)
        assert (tmp_path / FILENAME).read_bytes() == (
            original if phase == "replace" else plan.candidate
        ).encode()
        backups = list((tmp_path / "backups").glob("*-pending.beancount"))
        assert len(backups) == 1 and backups[0].read_bytes() == original.encode()
        assert not journal.ready and journal.source == original

    asyncio.run(scenario())


TODAY = date(2026, 6, 1)


async def reviewed_like_before(
    journal: Journal, text: str, original: str, target: str
) -> tuple[object, object]:
    """What the whole-document move gives for a branch, and what the review gives."""
    codec = JournalCodec(today=lambda: TODAY)
    try:
        expected: object = whole_document_migration(codec.document(text), original, target)
    except LedgerError as exc:
        expected = str(exc)
    try:
        actual: object = await journal.plan_category_migration(original, target, text)
    except LedgerError as exc:
        actual = str(exc)
    return expected, actual


async def opened(directory: Path, text: str, engine: bool) -> Journal:
    (directory / FILENAME).write_bytes(text.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME), today=lambda: TODAY, reader=reader_factory(engine)
    )
    await journal.load()
    return journal


def moves_of(journal: Journal) -> Iterator[tuple[str, str]]:
    """Every category renamed, and moved under another top-level category of its root."""
    names = [c.id for c in journal.ledger.categories if c.id.startswith(("Expenses:", "Income:"))]
    for original in names:
        yield original, original + "X"
        root = original.split(":")[0]
        for top in names:
            if top.count(":") == 1 and top.startswith(root + ":") and top != original:
                yield original, f"{top}:{original.rsplit(':', 1)[-1]}"
                break


def parity_sources() -> dict[str, str]:
    return {
        "expenses": source("Expenses"),
        "income": source("Income"),
        **{name: build() for name, build in SOURCES.items()},
        "tiny": perf_journal.build("tiny", TODAY)[0],
    }


@ENGINES
@pytest.mark.parametrize(
    ("name", "newline"),
    [
        pytest.param(name, newline, id=f"{name}-{'lf' if newline == chr(10) else 'crlf'}")
        for name in parity_sources()
        for newline in ("\n", "\r\n")
        # The larger journal is checked with one line ending only, to keep the suite quick.
        if name != "tiny" or newline == "\n"
    ],
)
def test_every_category_moves_as_the_whole_document_move_did(
    tmp_path: Path, engine: bool, newline: str, name: str
) -> None:
    async def scenario() -> None:
        text = parity_sources()[name].replace("\n", newline)
        journal = await opened(tmp_path, text, engine)
        compared = 0
        for original, target in moves_of(journal):
            expected, actual = await reviewed_like_before(journal, text, original, target)
            assert actual == expected, (original, target)
            compared += isinstance(expected, CategoryMigration)
        assert compared
        assert journal.source == text
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


HAND_WRITTEN = """* Expenses:Food heading on the first line
option "operating_currency" "usd"
; Expenses:Food in a comment above an entry
2026-1-1 open Assets:Cash USD
2026-1-1 open Expenses:Food
  ; Expenses:Food inside an entry
2026-1-1 open Expenses:Food:Shops
2026-1-1 open Expenses:Foodie
2026-1-1 open Expenses:Food-Other
2026-1-1 open Expenses:Home
; Expenses:Food between entries

2026-1-2 * "Pay\\qee" "A narration that names
Expenses:Food on its second line" #tag ; Expenses:Food in a header comment
  ; Expenses:Food inside a transaction
  Expenses:Food  1 USD
  Assets:Cash  -1 USD
  ; Expenses:Food after the postings
2026-01-03 * "Siblings"
  Expenses:Foodie  1 USD
  Expenses:Food-Other  1 USD
  Assets:Cash  -2 USD
2026-01-04 note Expenses:Food "Expenses:Food"
2026-01-04 custom "synthetic" "Expenses:Food"
2026-01-04 custom "budget" "Expenses:F\\ood" "monthly" 5 USD
2026-01-04 custom "budget" Expenses:Food:Shops "monthly" 5 USD
option "title" "Expenses:Food"
2026-01-05 custom "budget" Expenses:Home "monthly" 1 USD"""
HAND_WRITTEN_CASES = {
    "as written": HAND_WRITTEN,
    "first line is a comment": HAND_WRITTEN.replace(
        "* Expenses:Food heading on the first line", "; Expenses:Food on the first line"
    ),
    "final newline": HAND_WRITTEN + "\n",
    "windows line endings": HAND_WRITTEN.replace("\n", "\r\n") + "\r\n",
}


@ENGINES
@pytest.mark.parametrize("case", list(HAND_WRITTEN_CASES))
def test_hand_written_forms_move_as_the_whole_document_move_did(
    tmp_path: Path, engine: bool, case: str
) -> None:
    async def scenario() -> None:
        text = HAND_WRITTEN_CASES[case]
        journal = await opened(tmp_path, text, engine)
        moves = [
            ("Expenses:Food", "Expenses:Meals"),
            ("Expenses:Food", "Expenses:Home:Food"),
            ("Expenses:Food:Shops", "Expenses:Home:Shops"),
            ("Expenses:Home", "Expenses:Food:Home"),
            ("Expenses:Food", "Expenses:Foodie"),
            ("Expenses:Food:Shops", "Expenses:Food-Other"),
            ("Expenses:Foodie", "Expenses:Food:Foodie"),
            ("Expenses:Home", "Expenses:Food:Shops"),
            ("Expenses:Missing", "Expenses:Other"),
        ]
        for original, target in moves:
            expected, actual = await reviewed_like_before(journal, text, original, target)
            assert actual == expected, (original, target)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:Meals", text)
        # The name in comments, a narration, a title, a note's text and a longer sibling stays.
        for kept in (
            'option "title" "Expenses:Food"',
            "Expenses:Food on its second line",
            "; Expenses:Food in a header comment",
            "; Expenses:Food after the postings",
            'custom "synthetic" "Expenses:Food"',
            "Expenses:Foodie  1 USD",
            "Expenses:Food-Other  1 USD",
        ):
            assert kept in plan.candidate
        assert plan.references == 6
        assert (plan.categories, plan.transactions, plan.budgets) == (2, 1, 2)

    asyncio.run(scenario())


@ENGINES
def test_a_branch_entry_that_cannot_be_cut_out_alone_refuses_the_move(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        # A column-0 `;` line inside a quoted string, directly above the next entry.
        original = (
            source("Expenses")
            + '2000-01-06 open Expenses:Odd\n  about: "x\n; y"\n2000-01-06 open Expenses:Next\n'
        )
        journal = await opened(tmp_path, original, engine)
        with pytest.raises(LedgerError, match="crud_lossless"):
            await journal.plan_category_migration("Expenses:Odd", "Expenses:Other", original)
        # The branch that does not touch it moves as before.
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        assert plan.categories == 3
        assert (tmp_path / FILENAME).read_bytes() == original.encode()
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


@ENGINES
def test_a_refused_candidate_is_never_written(
    tmp_path: Path, engine: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await opened(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        refusal = LedgerError("synthetic refusal")

        def refuse(text: str) -> Any:
            raise refusal

        monkeypatch.setattr(journal, "_read", refuse)
        with pytest.raises(LedgerError, match="synthetic refusal"):
            await journal.migrate_category(plan)
        assert (tmp_path / FILENAME).read_bytes() == original.encode()
        assert not (tmp_path / "backups").exists()

    asyncio.run(scenario())


@ENGINES
def test_a_move_makes_one_backup(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        original = source("Expenses")
        journal = await opened(tmp_path, original, engine)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        assert not (tmp_path / "backups").exists()
        backup = await journal.migrate_category(plan)
        assert backup is not None
        assert len(list((tmp_path / "backups").iterdir())) == 1
        assert (tmp_path / backup).read_bytes() == original.encode()
        assert journal.source == plan.candidate

    asyncio.run(scenario())


@NEW_ENGINE
def test_moving_with_the_new_engine_never_reads_the_whole_journal_with_the_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import textmoney_engine

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the whole journal was read by the established reader")

    loads: list[str] = []
    load_text = textmoney_engine.load_text

    def counted(text: str, **options: Any) -> textmoney_engine.Loaded:
        loads.append(text)
        return load_text(text, **options)

    async def scenario() -> None:
        original = source("Expenses")
        journal = await opened(tmp_path, original, True)
        for name in ("parse", "_parse", "read", "document"):
            monkeypatch.setattr(JournalCodec, name, forbidden)
        monkeypatch.setattr(textmoney_engine, "load_text", counted)
        plan = await journal.plan_category_migration("Expenses:Food", "Expenses:New", original)
        assert loads == [plan.candidate]
        loads.clear()
        await journal.migrate_category(plan)
        assert loads == [plan.candidate]
        assert journal.source == plan.candidate

    asyncio.run(scenario())
