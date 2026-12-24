"""The screens of a journal of several files. Synthetic data only."""

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import change, click_async, transaction_form

from app.domain.journals import JournalList, JournalRef
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.icon_files import DesktopIconFiles
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal, JournalSnapshotSession
from app.ui.finance import TRANSACTION_FILE_KEY, FinanceView
from app.ui.journal_viewer import JournalViewer
from app.ui.refused_journal import RefusedJournalView

FILES = {
    FILENAME: 'option "operating_currency" "UAH"\ninclude "accounts.beancount"\n'
    'include "january.beancount"\ninclude "february.beancount"\n',
    "accounts.beancount": "2026-01-01 open Assets:Cash UAH\n2026-01-01 open Expenses:Food\n",
    "january.beancount": '2026-01-05 * "Shop" "Bread"\n  Expenses:Food  40.00 UAH\n'
    "  Assets:Cash   -40.00 UAH\n",
    "february.beancount": '2026-02-03 * "Shop" "Milk"\n  Expenses:Food  30.00 UAH\n'
    "  Assets:Cash   -30.00 UAH\n",
}


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).write_bytes(text.encode())


async def setup(
    path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str] | None = None
) -> tuple[FinanceView, MagicMock, Journal]:
    write(path, FILES if files is None else files)
    journal = Journal(DesktopFolder(str(path), FILENAME))
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = 1366
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal, view.language = journal, "en"
    view.preferences = DesktopPreferences(path / "preferences.json")
    view.journal_ref = JournalRef(str(path), FILENAME)
    view.journals = JournalList().opened(view.journal_ref)
    view._refresh()
    return view, page, journal


def find(control: ft.Control, key: str) -> ft.Control | None:
    if control.key == key:
        return control
    for name in ("content", "controls"):
        value = getattr(control, name, None)
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ft.Control) and (found := find(child, key)) is not None:
                return found
    return None


def texts(control: ft.Control) -> list[str]:
    found = [control.value] if isinstance(control, ft.Text) and control.value else []
    for name in ("content", "controls"):
        value = getattr(control, name, None)
        for child in value if isinstance(value, list) else [value]:
            if isinstance(child, ft.Control):
                found += texts(child)
    return found


def new_form(view: FinanceView, page: MagicMock) -> ft.AlertDialog:
    view._new_transaction(MagicMock())
    return page.show_dialog.call_args.args[0]


def file_field(dialog: ft.AlertDialog) -> ft.Control | None:
    assert dialog.content is not None
    return find(dialog.content, TRANSACTION_FILE_KEY)


def remembered(view: FinanceView) -> str | None:
    assert view.journal_ref is not None
    known = view.journals.find(view.journal_ref)
    assert known is not None
    return known.destination


def fill(dialog: ft.AlertDialog) -> None:
    form = transaction_form(dialog)
    form.account.value = "Assets:Cash"
    form.category.value = "Expenses:Food"
    form.amount.value = "5"


def test_the_file_is_chosen_in_the_form_and_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog = new_form(view, page)
        target = file_field(dialog)
        assert isinstance(target, ft.Dropdown)
        assert [option.key for option in target.options] == list(FILES)
        # Before any choice: the file with the newest transaction.
        assert target.value == "february.beancount"
        fill(dialog)
        target.value = "january.beancount"
        save = dialog.actions[-1]
        assert isinstance(save, ft.Button | ft.TextButton)
        await click_async(save)
        assert journal.last_saved_file == "january.beancount"
        assert (tmp_path / "february.beancount").read_text() == FILES["february.beancount"]
        assert view.message_key == "saved_backup"
        assert remembered(view) == "january.beancount"
        again = file_field(new_form(view, page))
        assert isinstance(again, ft.Dropdown) and again.value == "january.beancount"

    asyncio.run(scenario())


def test_one_file_has_no_field(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        text = FILES["accounts.beancount"] + FILES["january.beancount"]
        view, page, _ = await setup(tmp_path, monkeypatch, {FILENAME: text})
        assert file_field(new_form(view, page)) is None

    asyncio.run(scenario())


def test_an_existing_entry_shows_its_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        bread = next(t for t in journal.ledger.transactions if t.narration == "Bread")
        view._transaction_dialog(journal, journal.transaction_for_edit(bread.id))
        dialog = page.show_dialog.call_args.args[0]
        assert file_field(dialog) is None
        assert dialog.content is not None
        assert "File: january.beancount" in texts(dialog.content)

    asyncio.run(scenario())


def test_a_new_account_names_the_file_it_went_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch)
        backup = await journal.create_account("Spare", "Spare", "UAH")
        view._saved(backup)
        assert view.message.value == (
            "Saved to accounts.beancount and verified. A backup was created."
        )

    asyncio.run(scenario())


def test_the_viewer_lists_the_files_and_opens_on_the_fault(tmp_path: Path) -> None:
    async def scenario() -> None:
        write(tmp_path, FILES | {"february.beancount": "2026-02-01 open\n"})
        session = JournalSnapshotSession()
        session.select(DesktopFolder(str(tmp_path), FILENAME))
        viewer = JournalViewer(
            translate=lambda key, **values: key,
            read=session.read,
            back=lambda: None,
            recovery=MagicMock(),
            report_error=MagicMock(),
            update=lambda: None,
        )
        await viewer.refresh()
        assert viewer.file_row.visible and viewer.file_menu.value == "february.beancount"
        assert viewer.displayed_source == "2026-02-01 open\n"
        assert viewer.lines.marked_reason.value
        viewer.file_menu.value = "january.beancount"
        change(viewer.file_menu)
        assert viewer.displayed_source == FILES["january.beancount"]
        assert not viewer.lines.marked_reason.value
        # A refresh keeps the chosen file.
        await viewer.refresh()
        assert viewer.file_menu.value == "january.beancount"
        viewer.clear()
        assert not viewer.file_row.visible and viewer.displayed_source == ""

    asyncio.run(scenario())


def test_the_refused_view_names_the_file(tmp_path: Path) -> None:
    async def scenario() -> None:
        write(tmp_path, FILES | {"february.beancount": 'include "gone.beancount"\n'})
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        with pytest.raises(Exception, match="include_missing"):
            await journal.load()
        assert journal.refusal is not None
        view = RefusedJournalView(
            translate=lambda key, **values: f"{key} {values}" if values else key,
            reload=MagicMock(),
            open_another=MagicMock(),
            repair=MagicMock(),
            plural=lambda *_: "",
            update=lambda: None,
        )
        view.show(journal.refusal)
        assert view.filename.value == "february.beancount"
        assert view.explanation.value == "refused_body_files"
        assert "gone.beancount" in view.lines.marked_reason.value
        view.clear()
        assert view.filename.value == FILENAME

    asyncio.run(scenario())


def test_no_icon_is_made_where_an_include_would_match_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        write(tmp_path, {FILENAME: 'include "*/*"\n'})
        (tmp_path / "parts").mkdir()
        (tmp_path / "parts" / "a.beancount").write_text("; a\n")
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        icons = DesktopIconFiles(
            DesktopFolder(str(tmp_path), FILENAME), journal.storage.includes_own
        )
        with pytest.raises(Exception, match="include_backups_matched"):
            await icons.create_record(f"{'a' * 64}.json", b"{}")
        assert not (tmp_path / "textmoney-icons").exists()

    asyncio.run(scenario())
