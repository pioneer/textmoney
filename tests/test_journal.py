import asyncio
import contextlib
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from beancount import loader
from beancount.core import data
from beancount.ops import summarize
from form_controls import transaction_form
from journal_fixtures import flat_balances

from app.domain.category_migration import CategoryMigration
from app.domain.ledger import EPOCH, JournalRefused, LedgerError, OrdinaryTransactionDraft
from app.domain.recovery import RecoveryState
from app.domain.storage import ConflictError
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import reader_factory
from app.infrastructure.journal_files import JournalText
from app.infrastructure.ledgermill_journal import LedgermillReader
from app.journal import FILENAME, Journal
from app.storage import JournalMissing, StorageError, WriteError
from app.ui.finance import FinanceView


async def seeded(tmp_path: Path) -> Journal:
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
    await journal.load()
    await journal.create_account(
        "Cash", "Готівка", "UAH", "100.00", opened=EPOCH, opening_date=EPOCH
    )
    await journal.create_category("Food:Groceries", "Продукти", opened=EPOCH)
    return journal


def test_end_to_end_accounts_categories_expense_reload_and_official_engine(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        await journal.create_account("Dollar", "Dollar wallet", "USD", "25")
        await journal.create_account("Empty", "No opening balance", "EUR")
        before = (tmp_path / FILENAME).read_bytes()
        backup = await journal.add_expense(
            "Assets:Cash",
            "Expenses:Food:Groceries",
            "12.34",
            'Магазин "Shop"',
            "2026-10-01",
        )
        assert backup is not None
        assert (tmp_path / backup).read_bytes() == before
        assert (tmp_path / FILENAME).read_bytes().startswith(before)
        assert flat_balances(journal.ledger.balances())["Assets:Cash"] == Decimal("87.66")
        assert flat_balances(journal.ledger.balances())["Assets:Dollar"] == Decimal("25")
        assert flat_balances(journal.ledger.balances())["Assets:Empty"] == Decimal("0")
        assert {c.id for c in journal.ledger.categories} == {
            "Expenses:Food",
            "Expenses:Food:Groceries",
        }
        for transaction in journal.ledger.transactions:
            assert transaction.id.startswith("source-")
            assert datetime.fromisoformat(transaction.timestamp).utcoffset() is None
        assert not any(line.lstrip().startswith("id:") for line in journal.source.splitlines())
        assert "timestamp:" not in journal.source
        assert 'name: "Готівка"' in journal.source and "time:" in journal.source
        reloaded = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await reloaded.load()
        assert reloaded.ledger == journal.ledger
        assert reloaded.ledger.accounts[0].name == "Готівка"
        entries, errors, _ = loader.load_file(str(tmp_path / FILENAME))
        assert not errors, [e.message for e in errors]
        accounts, _ = summarize.balance_by_account(entries)
        assert next(iter(accounts["Assets:Cash"])).units.number == Decimal("87.66")
        assert any(
            isinstance(e, data.Transaction) and "textmoney-kind" not in e.meta for e in entries
        )
        assert any(transaction.kind == "expense" for transaction in reloaded.ledger.transactions)
        assert not (tmp_path / "storage-test.beancount").exists()

    asyncio.run(scenario())


def test_invalid_expense_and_duplicates_do_not_write(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        original = (tmp_path / FILENAME).read_bytes()
        backups = set((tmp_path / "backups").iterdir())
        for amount in ("-1", "NaN", "0", "1.001"):
            with pytest.raises(LedgerError):
                await journal.add_expense(
                    "Assets:Cash", "Expenses:Food", amount, "Shop", "2026-10-01"
                )
        with pytest.raises(LedgerError):
            await journal.create_account("Cash", "Duplicate", "UAH")
        with pytest.raises(LedgerError):
            await journal.create_category("Food", "Duplicate")
        with pytest.raises(LedgerError):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "bad-date")
        assert original == (tmp_path / FILENAME).read_bytes()
        assert backups == set((tmp_path / "backups").iterdir())

    asyncio.run(scenario())


@pytest.mark.parametrize("after_replacement", [False, True])
def test_atomic_write_failure_invalidates_journal_until_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_replacement: bool
) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        original = (tmp_path / FILENAME).read_bytes()
        source = journal.source
        ledger = journal.ledger
        operation = "_sync_directory" if after_replacement else "_preserve_permissions"
        with monkeypatch.context() as patch:
            from app.infrastructure.desktop_storage import _sync_directory

            replace_file = os.replace
            committed = False

            def replace(source: Path, destination: Path) -> None:
                nonlocal committed
                replace_file(source, destination)
                committed = destination == tmp_path / FILENAME

            def sync(directory: Path) -> None:
                if committed and directory == tmp_path:
                    raise OSError("synthetic write failure")
                _sync_directory(directory)

            patch.setattr("app.infrastructure.desktop_storage.os.replace", replace)
            patch.setattr(
                f"app.infrastructure.desktop_storage.{operation}",
                sync
                if after_replacement
                else MagicMock(side_effect=OSError("synthetic write failure")),
            )
            with pytest.raises(WriteError) as error:
                await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        assert error.value.committed is after_replacement
        assert not journal.ready and not journal.storage.loaded
        assert journal.source == source and journal.ledger == ledger
        assert journal.storage.recovery_backup is not None
        assert (tmp_path / journal.storage.recovery_backup).read_bytes() == original
        assert ((tmp_path / FILENAME).read_bytes() != original) is after_replacement
        with pytest.raises(LedgerError, match="Reload"):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        await journal.load()
        assert journal.ready
        assert len(journal.ledger.transactions) == len(ledger.transactions) + int(after_replacement)

    asyncio.run(scenario())


def test_append_preserves_comments_metadata_custom_directives_and_other_files(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        original = (tmp_path / FILENAME).read_text()
        suffix = (
            '\n; an unrelated comment\n2026-01-01 custom "unknown-to-app" "leave this alone"\n'
            '  opaque: "metadata untouched"\n'
        )
        original = (original + suffix).replace("\n", "\r\n")
        (tmp_path / FILENAME).write_bytes(original.encode())
        other = tmp_path / "unrelated.beancount"
        other.write_bytes(b"unsupported and private; do not modify")
        await journal.load()
        await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        result = (tmp_path / FILENAME).read_bytes()
        assert result.startswith(original.encode())
        assert b"\r\n" in result[len(original.encode()) :]
        assert other.read_bytes() == b"unsupported and private; do not modify"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "suffix",
    [
        "\npushtag #unsupported\n",
        '\nplugin "beancount.plugins.auto_accounts"\n',
        "\n2026-01-01 pad Assets:Cash Equity:Opening-Balances\n",
        '\n2026-01-01 quantum "unsupported"\n',
        "\n2026-01-01 balance Assets:Cash 50 UAH\n",
    ],
)
def test_unsupported_content_blocks_writes_and_preserves_original(
    tmp_path: Path, suffix: str
) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        with (tmp_path / FILENAME).open("ab") as stream:
            stream.write(suffix.encode())
        original = (tmp_path / FILENAME).read_bytes()
        with pytest.raises(LedgerError, match="Line"):
            await journal.load()
        assert not journal.ready
        with pytest.raises(LedgerError, match="Reload"):
            await journal.create_account("New", "New", "USD")
        assert (tmp_path / FILENAME).read_bytes() == original

    asyncio.run(scenario())


def test_conflict_blocks_save_then_reload_updates_balances_and_retains_external_entries(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        external = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await external.load()
        await external.add_expense("Assets:Cash", "Expenses:Food", "90", "External", "2026-10-01")
        original = (tmp_path / FILENAME).read_bytes()
        with pytest.raises(ConflictError):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "20", "Draft", "2026-10-01")
        assert not journal.ready
        assert (tmp_path / FILENAME).read_bytes() == original
        await journal.load()
        assert flat_balances(journal.ledger.balances())["Assets:Cash"] == Decimal("10")
        await journal.add_expense("Assets:Cash", "Expenses:Food", "20", "Draft", "2026-10-01")
        assert journal.ledger.balance_warnings() == {"Assets:Cash"}

    asyncio.run(scenario())


def test_external_poll_recalculates_and_deleted_journal_never_becomes_empty(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        external = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await external.load()
        await external.add_expense("Assets:Cash", "Expenses:Food", "5", "External", "2026-10-01")
        assert await journal.poll()
        assert flat_balances(journal.ledger.balances())["Assets:Cash"] == Decimal("95")
        assert not await journal.poll()
        (tmp_path / FILENAME).unlink()
        with pytest.raises(StorageError, match="disappeared"):
            await journal.poll()
        assert not journal.ready
        with pytest.raises(LedgerError):
            await journal.create_account("New", "New", "USD")
        assert not (tmp_path / FILENAME).exists()

    asyncio.run(scenario())


def test_backup_failure_prevents_write_and_uncertain_write_requires_reload(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        folder = journal.storage.folder
        original = (tmp_path / FILENAME).read_bytes()
        folder.backup = AsyncMock(side_effect=StorageError("Synthetic backup failure"))
        with pytest.raises(StorageError):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        assert (tmp_path / FILENAME).read_bytes() == original
        assert not journal.ready
        await journal.load()
        folder.backup = AsyncMock(return_value="backups/synthetic")
        folder.write = AsyncMock(side_effect=StorageError("Synthetic write failure"))
        with pytest.raises(StorageError, match="uncertain"):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        assert not journal.ready
        assert flat_balances(journal.ledger.balances())["Assets:Cash"] == Decimal("100")

    asyncio.run(scenario())


def test_android_adapter_allowlisted_filename_and_backup_namespace() -> None:
    async def scenario() -> None:
        bridge = MagicMock()
        bridge.call = AsyncMock(return_value={"ok": True, "value": "backups/textmoney-synthetic"})
        folder = AndroidFolder(bridge, "content://synthetic/tree/test", FILENAME)
        await folder.backup(b"journal")
        arguments = bridge.call.call_args.kwargs
        assert arguments["filename"] == FILENAME
        assert arguments["name"].startswith("textmoney-")
        with pytest.raises(StorageError):
            AndroidFolder(bridge, "content://synthetic/tree/test", "../other")
        with pytest.raises(StorageError):
            DesktopFolder("/synthetic", "private.txt")

    asyncio.run(scenario())


def test_ui_success_conflict_reload_and_validation_retain_form_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        view = FinanceView()
        view.update = MagicMock()
        page = MagicMock(spec=ft.Page)
        page.width = 390
        monkeypatch.setattr(FinanceView, "page", property(lambda self: page))
        view.journal = await seeded(tmp_path)
        view._refresh()
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        account, category, amount, when, payee = (
            form.account,
            form.category,
            form.amount,
            form.when,
            form.payee,
        )
        account.value = "Assets:Cash"
        category.value = "Expenses:Food"
        amount.value = "1"
        payee.value = "Draft payee"
        when.occurred.value = "10/01/2026"
        external = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await external.load()
        await external.add_expense("Assets:Cash", "Expenses:Food", "90", "External", "2026-10-01")
        await dialog.actions[-1].on_click(MagicMock())
        assert "outside TextMoney" in (view.message.value or "")
        assert amount.value == "1" and payee.value == "Draft payee"
        assert page.show_dialog.call_count == 2
        assert view.fab.disabled
        await view._reload(MagicMock())
        assert amount.value == "1" and payee.value == "Draft payee"
        # A reloaded journal must not silently rebase the old dialog.
        await dialog.actions[-1].on_click(MagicMock())
        assert view.error_message == "crud_stale"
        view._transaction_dialog(view.journal)
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        account, category, amount, when, payee = (
            form.account,
            form.category,
            form.amount,
            form.when,
            form.payee,
        )
        account.value = "Assets:Cash"
        category.value = "Expenses:Food"
        amount.value = "1"
        payee.value = "Draft payee"
        when.occurred.value = "10/01/2026"
        await dialog.actions[-1].on_click(MagicMock())
        page.pop_dialog.assert_called_once()
        assert flat_balances(view.journal.ledger.balances())["Assets:Cash"] == Decimal("9")
        view._transaction_dialog(view.journal)
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        account, category, amount, payee = form.account, form.category, form.amount, form.payee
        account.value = "Assets:Cash"
        category.value = "Expenses:Food"
        amount.value = "10"
        payee.value = "Still here"
        await dialog.actions[-1].on_click(MagicMock())
        assert amount.value == "10" and payee.value == "Still here"
        assert view.balance_warning.visible
        assert flat_balances(view.journal.ledger.balances())["Assets:Cash"] == -1
        view._navigate("transactions")
        assert view.screen_host.content is view.transactions_screen
        assert (
            sum(
                isinstance(control, ft.Container)
                and control.data != "transaction-date"
                and isinstance(control.content, ft.Row)
                for control in view.history.controls
            )
            == 4
        )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "transaction",
    [
        '2026-01-01 * "Unbalanced"\n  Assets:Cash -1 UAH\n  Expenses:Food 2 UAH\n',
        '2026-01-01 * "Implicit"\n  Assets:Cash -1 UAH\n  Expenses:Food\n',
        '2026-01-01 * "Cost"\n  Assets:Cash -1 UAH {1 USD}\n  Expenses:Food 1 USD\n',
        '2026-01-01 * "Price"\n  Assets:Cash -1 UAH @ 1 UAH\n  Expenses:Food 1 UAH\n',
        '2026-01-01 * "Unknown"\n  Assets:Missing -1 UAH\n  Expenses:Food 1 UAH\n',
        '2026-01-01 * "Currency"\n  Assets:Cash -1 USD\n  Expenses:Food 1 USD\n',
        '2026-01-01 * "Expression"\n  Assets:Cash (1 / 0) UAH\n  Expenses:Food 1 UAH\n',
        '2026-01-01 * "Timezone"\n  time: "12:00:00+02:00"\n'
        "  Assets:Cash -1 UAH\n  Expenses:Food 1 UAH\n",
        '9999-01-01 * "Future"\n  Assets:Cash -1 UAH\n  Expenses:Food 1 UAH\n',
    ],
)
def test_external_accounting_errors_are_explicitly_rejected(transaction: str) -> None:
    prefix = (
        "1970-01-01 open Assets:Cash UAH\n1970-01-01 open Expenses:Food\n"
        "1970-01-01 open Equity:Opening-Balances\n"
        '1970-01-01 * "Opening"\n  Assets:Cash 10 UAH\n  Equity:Opening-Balances -10 UAH\n'
    )
    with pytest.raises(LedgerError):
        JournalCodec().parse(prefix + transaction)


def test_change_during_backup_refuses_journal_save(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        target = tmp_path / FILENAME
        changed = target.read_bytes() + b"\n; external edit during backup\n"
        original_backup = journal.storage.folder.backup

        async def racing_backup(data: bytes) -> str:
            name = await original_backup(data)
            target.write_bytes(changed)
            return name

        journal.storage.folder.backup = racing_backup
        with pytest.raises(ConflictError):
            await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        assert target.read_bytes() == changed
        assert not journal.ready

    asyncio.run(scenario())


POSITION_SOURCE = """option "operating_currency" "EUR"
; A comment before any directive
2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Expenses:Food
2026-01-01 open Equity:Opening-Balances

2026-01-02 * "Shop" "Groceries"  ; inline comment
  time: "09:00"
  note: "a note that
spans two lines"
  Expenses:Food 5.00 EUR
  Assets:Cash -5.00 EUR
option "title" "Synthetic"
; another comment
  ; indented comment

2026-01-03 * "Bakery"
  Expenses:Food 2.50 EUR ; posting comment
  Assets:Cash -2.50 EUR
2026-01-04 * "Shop" "Groceries"
  Expenses:Food 5.00 EUR
  Assets:Cash -5.00 EUR
"""


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_transaction_identities_match_token_positions(newline: str) -> None:
    from autobean_refactor import models

    source = POSITION_SOURCE.replace("\n", newline)
    codec = JournalCodec()
    ledger = codec.parse(source)
    document = codec.parser.parse(source, models.File)
    entries = [entry for entry in document.raw_directives if isinstance(entry, models.Transaction)]
    expected = [
        f"source-{index}-line-{entry.token_store.get_position(entry.first_token).line + 1}"
        for index, entry in enumerate(entries)
    ]
    assert [transaction.id for transaction in ledger.transactions] == expected
    assert expected[0].endswith("line-8")
    found = codec.fingerprints(source).values()
    assert sorted(identity for identities in found for identity in identities) == sorted(expected)


def test_parsing_does_not_recount_positions_per_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from autobean_refactor.token_store import TokenStore

    def recount(*_: object) -> None:
        raise AssertionError("get_position walks every earlier token")

    monkeypatch.setattr(TokenStore, "get_position", recount)
    codec = JournalCodec()
    assert len(codec.parse(POSITION_SOURCE).transactions) == 3
    assert len(codec.fingerprints(POSITION_SOURCE)) == 3


REFUSED = "1970-01-01 open Assets:Cash EUR\n2026-02-01 close Assets:Cash\n"


def test_load_remembers_a_refused_journal_until_it_loads(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / FILENAME
        # Bytes, so that Windows does not change the line endings.
        path.write_bytes(REFUSED.encode())
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        with pytest.raises(JournalRefused) as raised:
            await journal.load()
        assert journal.refusal is not None
        assert journal.refusal.error is raised.value
        assert journal.refusal.source == REFUSED
        assert journal.refusal.error.line == 2
        assert not journal.ready and not journal.storage.loaded
        assert path.read_text(encoding="utf-8") == REFUSED
        # Never loaded, so nothing changed outside the app.
        assert journal.external_changes == ""

        path.write_text("1970-01-01 open Assets:Cash EUR\n", encoding="utf-8")
        await journal.load()
        assert journal.refusal is None and journal.ready

    asyncio.run(scenario())


@pytest.mark.parametrize("contents", [None, b"\xff"])
def test_a_missing_or_undecodable_journal_is_not_a_refusal(
    tmp_path: Path, contents: bytes | None
) -> None:
    async def scenario() -> None:
        if contents is not None:
            (tmp_path / FILENAME).write_bytes(contents)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        with contextlib.suppress(StorageError):
            await journal.load()
        assert journal.refusal is None

    asyncio.run(scenario())


def test_a_refused_save_does_not_refuse_the_open_journal(tmp_path: Path) -> None:
    async def refused_save() -> None:
        journal = await seeded(tmp_path)
        with pytest.raises(JournalRefused):
            await journal._commit(
                JournalText.single(journal.source + "2026-02-01 close Assets:Cash\n")
            )
        assert journal.refusal is None and journal.ready

    asyncio.run(refused_save())


def test_every_saving_method_is_blocked_while_the_journal_is_refused(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / FILENAME
        path.write_text(REFUSED, encoding="utf-8")
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        with pytest.raises(JournalRefused):
            await journal.load()
        cash, food, day, stamp = "Assets:Cash", "Expenses:Food", "2026-01-02", "2026-01-02T00:00:00"
        row = OrdinaryTransactionDraft("expense", cash, food, "1", day, stamp)
        saves = (
            lambda: journal.delete_fingerprinted("synthetic", ""),
            lambda: journal.save_budget(food, date(2026, 1, 1), "monthly", "1", "EUR", ""),
            lambda: journal.delete_budget("budget-line-1", ""),
            lambda: journal.edit_expense("source-0", cash, food, "1", "", day, stamp, "", ""),
            lambda: journal.edit_transaction("source-0", cash, food, "1", "", day, stamp, "", ""),
            lambda: journal.delete_expense("source-0", ""),
            lambda: journal.delete_transaction("source-0", ""),
            lambda: journal.set_operating_currencies("EUR", ""),
            lambda: journal.edit_account(cash, "Cash", None, True, ""),
            lambda: journal.edit_category(food, "Food", True, ""),
            lambda: journal.plan_category_migration(food, "Expenses:Other", ""),
            lambda: journal.migrate_category(
                CategoryMigration(food, "Expenses:Other", "", "", 0, 0, 0, 0)
            ),
            lambda: journal.delete_account(cash, ""),
            lambda: journal.set_default_fee_category(None, ""),
            lambda: journal.delete_category(food, ""),
            lambda: journal.create_account("Other", "Other", "EUR"),
            lambda: journal.create_category("Other", "Other"),
            lambda: journal.create_setup("", ""),
            lambda: journal.add_incoming(cash, "Income:Pay", "1", "", day, "income"),
            lambda: journal.save_transfer(
                cash, "Assets:Card", "1", "0", food, "added", day, stamp, "", "", ""
            ),
            lambda: journal.add_expense(cash, food, "1", "", day),
            lambda: journal.save_ordinary_batch([row], ""),
        )
        for save in saves:
            with pytest.raises((LedgerError, ConflictError)):
                await save()
        assert path.read_text(encoding="utf-8") == REFUSED
        assert list(tmp_path.iterdir()) == [path]

    asyncio.run(scenario())


OPEN = "1970-01-01 open Assets:Cash EUR\n"


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("source", "line", "column"),
    [
        # An entry with a comment block directly above it is named by its own line.
        (OPEN + "; one\n; two\n2026-02-01 close Assets:Cash\n", 4, None),
        (OPEN + '; one\noption "unsupported" "x"\n', 3, None),
        (OPEN + "; one\n2026-01-01 open Equity:Other\n", 3, None),
        (OPEN + '; one\ninclude "other.beancount"\n', 3, None),
        (OPEN + '; one\n2026-02-01 * "x"\n  Assets:Cash  -1 EUR\n  Expenses:Food\n', 3, None),
        # Impossible dates, ignoring the ones in comments, headings and strings.
        (OPEN + "2026-02-30 open Assets:Test EUR\n", 2, 1),
        (
            '; 2026-02-30\n* 2026-02-30\n2026-01-01 note Assets:Cash "2026-02-30\n2026-02-31"\n'
            "2026/4/31 open Assets:Test EUR\n",
            5,
            1,
        ),
        (OPEN + "2026-02-01 open Assets:B EUR\n  opened: 2026-13-01\n", 3, 11),
        # A file that ends in the middle of an entry.
        (OPEN + "2026-02-01 open", 2, 16),
        (OPEN + 'option "title"', 2, 15),
        # An unusual control character in a comment leaves the line unknown.
        (OPEN + "; a \x0c b\n", None, None),
        (OPEN + "; a \x1c b\n", None, None),
        (OPEN + "; a \x85 b\n", None, None),
    ],
)
def test_refusals_name_the_faulty_line(
    source: str, line: int | None, column: int | None, newline: str
) -> None:
    with pytest.raises(JournalRefused) as raised:
        JournalCodec().parse(source.replace("\n", newline))
    error = raised.value
    assert (error.line, error.column) == (line, column)
    assert str(error).startswith(f"Line {line}" if line else "Unsupported or invalid")
    assert error.reason and "Original bytes" not in error.reason
    assert not error.reason.startswith("Line ")


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (
            OPEN + '2026-01-01 custom "fava-option" "fiscal-year-end" "13-99"\n',
            "budget_settings_error",
        ),
        (
            OPEN + "2026-01-01 price EUR 1/0 USD\n",
            "Invalid monetary expression. Saving blocked; journal preserved.",
        ),
    ],
)
def test_refusals_without_a_line_keep_their_message(source: str, message: str) -> None:
    with pytest.raises(JournalRefused) as raised:
        JournalCodec().parse(source)
    assert str(raised.value) == message
    assert raised.value.line is None


def test_a_comment_above_an_entry_still_counts_for_its_identity() -> None:
    ledger = JournalCodec().parse(
        "1970-01-01 open Assets:Cash EUR\n1970-01-01 open Expenses:Food\n\n"
        '; note\n2026-02-01 * "x"\n  Assets:Cash  -1 EUR\n  Expenses:Food  1 EUR\n'
    )
    assert [transaction.id for transaction in ledger.transactions] == ["source-0-line-4"]


def test_the_new_engine_loads_saves_and_polls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        await seeded(tmp_path)
        expected = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await expected.load()

        def unused(*_: object) -> None:
            raise AssertionError("the established reader must not be used")

        monkeypatch.setattr(JournalCodec, "parse", unused)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        await journal.load()
        assert journal.ledger == expected.ledger
        before = journal.source

        await journal.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")

        assert journal.appended_transaction(before) is not None
        assert flat_balances(journal.ledger.balances())["Assets:Cash"] == Decimal("99.00")
        assert isinstance(journal._reader, LedgermillReader)
        path = tmp_path / FILENAME
        path.write_text(journal.source + "2026-10-02 price USD 40 UAH\n", encoding="utf-8")
        assert await journal.poll()
        assert journal.ledger.prices

    asyncio.run(scenario())


def test_the_appended_transaction_is_known_right_after_loading_with_the_new_engine(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        earlier = (await seeded(tmp_path)).source
        saved = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await saved.load()
        await saved.add_expense("Assets:Cash", "Expenses:Food", "1", "Shop", "2026-10-01")
        before = saved.source
        await saved.add_expense("Assets:Cash", "Expenses:Food", "2", "Shop", "2026-10-02")
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        await journal.load()

        appended = journal.appended_transaction(before)

        assert appended == saved.appended_transaction(before) and appended is not None
        assert journal.appended_transaction(earlier) is None

    asyncio.run(scenario())


def test_the_new_engine_refuses_a_save_and_a_load_without_changing_the_file(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        await seeded(tmp_path)
        path = tmp_path / FILENAME
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        await journal.load()
        before = path.read_bytes()
        with pytest.raises(JournalRefused):
            await journal._commit(
                JournalText.single(journal.source + "2026-10-01 balance Assets:Cash 0 EUR\n")
            )
        assert path.read_bytes() == before and journal.ready

        # Today's reader opens a bare heading mark; this one does not, and nor does Beancount.
        path.write_bytes(before + b"*\n")
        with pytest.raises(JournalRefused) as raised:
            await journal.load()
        assert journal.refusal is not None and journal.refusal.error is raised.value
        assert raised.value.line == before.count(b"\n") + 1
        assert not journal.ready and not journal.storage.loaded
        assert path.read_bytes() == before + b"*\n"

        journal.use_reader(reader_factory(False))
        await journal.load()
        assert journal.ready and journal.refusal is None

    asyncio.run(scenario())


def test_the_new_engine_opens_a_journal_that_ends_with_a_line_of_spaces(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / FILENAME
        expected = (await seeded(tmp_path)).ledger
        path.write_bytes(path.read_bytes() + b"  ")
        written = path.read_bytes()

        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        await journal.load()

        assert journal.ready and journal.refusal is None
        assert journal.ledger == expected
        assert journal.source.endswith("  ")
        assert path.read_bytes() == written

        await journal.add_expense(
            "Assets:Cash", "Expenses:Food:Groceries", "1", "Shop", "2026-10-01"
        )
        reloaded = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        await reloaded.load()

        assert reloaded.ready and reloaded.ledger == journal.ledger
        assert path.read_bytes().startswith(written)

    asyncio.run(scenario())


def test_recovery_copies_are_judged_by_the_chosen_engine(tmp_path: Path) -> None:
    async def scenario() -> None:
        source = (await seeded(tmp_path)).source.encode()
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(True))
        stand_in = SimpleNamespace(current=source, backup=source + b"*\n", backup_verified=True)
        journal.storage.recovery = cast(RecoveryState, stand_in)

        await journal._validate_recovery()

        assert journal.recovery_valid and not journal.recovery_backup_valid

    asyncio.run(scenario())


def test_a_journal_that_must_exist_is_never_created_in_its_place(tmp_path: Path) -> None:
    async def scenario() -> None:
        folder = DesktopFolder(str(tmp_path), "books.beancount")
        with pytest.raises(JournalMissing):
            await Journal(folder, must_exist=True).load()
        assert not list(tmp_path.glob("*.beancount"))
        # A folder chosen for a new journal still opens as an empty one.
        journal = Journal(folder)
        await journal.load()
        assert journal.ready and not journal.existed

    asyncio.run(scenario())
