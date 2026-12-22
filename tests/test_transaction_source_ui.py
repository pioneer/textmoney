"""The Form | Beancount view of the transaction editor. Synthetic data."""

import asyncio
from collections.abc import Callable, Coroutine, Iterator
from datetime import date
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import transaction_form

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal, TransactionTextRefused
from app.ui.dialogs import EDITOR_WIDTH, EditorDialog
from app.ui.finance import TRANSACTION_VIEW_SWITCH_KEY, FinanceView
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY, TransactionSourceView

TODAY = date(2026, 6, 1)
CAFE = (
    '2026-01-02 * "Cafe" "Synthetic coffee" #trip\n'
    '  time: "08:15"\n'
    "  Expenses:Food  4.50 EUR\n"
    "  Assets:Cash  -4.50 EUR"
)
SHOP = '2026-01-03 * "Shop" "Second"\n  Expenses:Food  2.00 EUR\n  Assets:Cash  -2.00 EUR'
FUTURE = '2026-09-01 * "Later" "Not yet"\n  Expenses:Food  3.00 EUR\n  Assets:Cash  -3.00 EUR'
HEAD = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Assets:Bank EUR\n"
    "2026-01-01 open Expenses:Food\n"
    "2026-01-01 open Income:Pay\n"
    "2026-01-01 open Equity:Opening-Balances\n"
    '2026-01-01 * "Opening"\n  Assets:Cash  100.00 EUR\n  Equity:Opening-Balances  -100.00 EUR\n\n'
)
SOURCE = f"{HEAD}; above\n{CAFE}\n\n{SHOP}\n"
NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)


class Harness:
    def __init__(self, view: FinanceView, page: MagicMock, directory: Path) -> None:
        self.view, self.page, self.directory = view, page, directory
        self.copy = AsyncMock()
        view._copy_to_clipboard = self.copy  # type: ignore[method-assign]

    @property
    def journal(self) -> Journal:
        assert self.view.journal is not None
        return self.view.journal

    @property
    def file(self) -> bytes:
        return (self.directory / FILENAME).read_bytes()

    @property
    def files(self) -> set[str]:
        return {path.name for path in self.directory.iterdir()}

    def dialog(self) -> ft.AlertDialog:
        return self.page.show_dialog.call_args.args[0]

    def identifier(self, narration: str) -> str:
        return next(t.id for t in self.journal.ledger.transactions if t.narration == narration)

    def edit(self, narration: str) -> ft.AlertDialog:
        event = MagicMock()
        event.control.data = self.identifier(narration)
        self.view._edit_transaction(event)
        return self.dialog()

    async def save(self, dialog: ft.AlertDialog | None = None) -> None:
        submit = (dialog or self.dialog()).actions[-1]
        assert isinstance(submit, ft.TextButton) and submit.on_click is not None
        await cast(AsyncMock, submit.on_click)(MagicMock())

    def cancel(self, dialog: ft.AlertDialog | None = None) -> None:
        cancel = (dialog or self.dialog()).actions[0]
        assert isinstance(cancel, ft.TextButton) and cancel.on_click is not None
        cast(Callable[[object], object], cancel.on_click)(MagicMock())


def walk(control: ft.Control | None) -> Iterator[ft.Control]:
    if control is None:
        return
    yield control
    for attribute in ("content", "title"):
        child = getattr(control, attribute, None)
        if isinstance(child, ft.Control):
            yield from walk(child)
    for child in getattr(control, "controls", None) or ():
        yield from walk(child)


def find(dialog: ft.AlertDialog, key: str) -> ft.Control | None:
    return next((c for c in walk(dialog.content) if c.key == key), None)


def switch_of(dialog: ft.AlertDialog) -> ft.SegmentedButton:
    found = find(dialog, TRANSACTION_VIEW_SWITCH_KEY)
    assert isinstance(found, ft.SegmentedButton)
    return found


def field_of(dialog: ft.AlertDialog) -> ft.TextField:
    found = find(dialog, TRANSACTION_SOURCE_KEY)
    assert isinstance(found, ft.TextField)
    return found


def source_view_of(dialog: ft.AlertDialog) -> TransactionSourceView:
    found = next(c for c in walk(dialog.content) if isinstance(c, TransactionSourceView))
    return found


async def choose(dialog: ft.AlertDialog, name: str) -> None:
    switch = switch_of(dialog)
    switch.selected = [name]
    assert switch.on_change is not None
    await cast(AsyncMock, switch.on_change)(MagicMock())


async def build(
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    show_codes: bool = True,
    engine: bool = False,
    source: str = SOURCE,
) -> Harness:
    (directory / FILENAME).write_bytes(source.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME), today=lambda: TODAY, reader=reader_factory(engine)
    )
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = 1200
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal, view.show_codes = journal, show_codes
    view._refresh()
    return Harness(view, page, directory)


def run(coroutine: Coroutine[Any, Any, None]) -> None:
    asyncio.run(coroutine)


def test_the_editor_has_no_source_view_while_the_setting_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch, show_codes=False)
        dialog = harness.edit("Synthetic coffee")
        assert find(dialog, TRANSACTION_VIEW_SWITCH_KEY) is None
        assert find(dialog, TRANSACTION_SOURCE_KEY) is None
        assert not any(isinstance(c, TransactionSourceView) for c in walk(dialog.content))

    run(scenario())


def test_a_new_transaction_has_no_source_view_with_the_established_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the new engine the new transaction has its own Beancount view: see #144's tests."""

    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        harness.view.new_engine_enabled = False
        dialog = harness.edit("Synthetic coffee")
        assert switch_of(dialog).selected == ["form"]
        assert not source_view_of(dialog).visible
        harness.view._transaction_dialog(harness.journal)
        assert find(harness.dialog(), TRANSACTION_VIEW_SWITCH_KEY) is None

    run(scenario())


def test_the_beancount_view_shows_the_transactions_own_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        before = harness.file
        dialog = harness.edit("Synthetic coffee")
        await choose(dialog, "source")
        assert field_of(dialog).value == CAFE
        assert source_view_of(dialog).visible
        assert harness.file == before and harness.files == {FILENAME}
        # Back to the form without a change: the same form, nothing rebuilt.
        shown = harness.page.show_dialog.call_count
        await choose(dialog, "form")
        assert harness.page.show_dialog.call_count == shown
        assert not source_view_of(dialog).visible

    run(scenario())


def test_form_changes_are_carried_into_the_text_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        before = harness.file
        dialog = harness.edit("Synthetic coffee")
        amount = transaction_form(dialog).amount
        amount.value = "9.99"
        await choose(dialog, "source")
        assert field_of(dialog).value == CAFE.replace("4.50", "9.99")
        assert harness.file == before and harness.files == {FILENAME}
        harness.cancel(dialog)
        assert harness.file == before and harness.files == {FILENAME}

    run(scenario())


def test_an_invalid_form_stays_on_the_form_with_the_usual_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Synthetic coffee")
        transaction_form(dialog).amount.value = ""
        await choose(dialog, "source")
        assert switch_of(dialog).selected == ["form"]
        assert not source_view_of(dialog).visible
        assert harness.dialog() is not dialog  # the alert over the editor

    run(scenario())


def test_text_edits_come_back_to_the_form_and_keep_what_it_does_not_show(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Synthetic coffee")
        await choose(dialog, "source")
        field_of(dialog).value = CAFE.replace("Synthetic coffee", "Renamed").replace(
            "#trip", "#trip #added"
        )
        await choose(dialog, "form")

        harness.page.pop_dialog.assert_called_once()
        refilled = harness.dialog()
        assert refilled is not dialog
        form = transaction_form(refilled)
        assert form.description.value == "Renamed"
        assert harness.file == SOURCE.encode()
        form.amount.value = "6.00"
        await harness.save(refilled)

        written = harness.file.decode()
        assert written == SOURCE.replace(
            CAFE,
            CAFE.replace("Synthetic coffee", "Renamed")
            .replace("#trip", "#trip #added")
            .replace("4.50", "6.00"),
        )

    run(scenario())


def test_a_refilled_form_saves_the_text_as_it_was_typed_when_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Synthetic coffee")
        await choose(dialog, "source")
        typed = CAFE.replace("Synthetic coffee", "Renamed").replace(
            '  time: "08:15"\n', '  time: "08:15"\n    ; odd\n'
        )
        field_of(dialog).value = typed
        await choose(dialog, "form")
        refilled = harness.dialog()
        # Showing the text again gives the typed text exactly, then a save writes it.
        await choose(refilled, "source")
        assert field_of(refilled).value == typed
        await harness.save(refilled)
        assert harness.file.decode() == SOURCE.replace(CAFE, typed)

    run(scenario())


def test_a_kind_change_in_the_text_is_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Synthetic coffee")
        await choose(dialog, "source")
        typed = CAFE.replace("Expenses:Food  4.50", "Assets:Bank  4.50")
        field_of(dialog).value = typed
        await choose(dialog, "form")

        warning = harness.dialog()
        assert warning is not dialog
        assert warning.title == harness.view.tr("source_form_warning_title")
        assert isinstance(warning.content, ft.Text)
        assert warning.content.value == harness.view.tr("source_form_kind_changed")
        # Keep editing: still the text, with what was typed.
        assert switch_of(dialog).selected == ["source"]
        keep, discard = warning.actions
        assert isinstance(keep, ft.TextButton) and isinstance(discard, ft.TextButton)
        assert keep.content == harness.view.tr("keep_editing")
        assert discard.content == harness.view.tr("source_discard")
        cast(AsyncMock, keep.on_click)(MagicMock())
        assert field_of(dialog).value == typed and source_view_of(dialog).visible
        # Discard: back to the form as it was.
        await choose(dialog, "form")
        cast(AsyncMock, cast(ft.TextButton, harness.dialog().actions[-1]).on_click)(MagicMock())
        assert switch_of(dialog).selected == ["form"]
        assert not source_view_of(dialog).visible
        assert transaction_form(dialog).amount.value == "4.50"
        assert harness.file == SOURCE.encode()

    run(scenario())


@NEW_ENGINE
def test_text_the_form_cannot_show_is_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch, engine=True)
        dialog = harness.edit("Synthetic coffee")
        await choose(dialog, "source")
        field_of(dialog).value = CAFE.replace("4.50", "4.125")
        await choose(dialog, "form")
        warning = harness.dialog()
        assert isinstance(warning.content, ft.Text)
        assert warning.content.value == harness.view.tr("source_form_warning_body")
        assert harness.file == SOURCE.encode()

    run(scenario())


def test_saving_in_the_beancount_view_writes_only_that_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        typed = SHOP.replace("2.00", "2.75")
        field_of(dialog).value = typed
        await harness.save(dialog)

        assert harness.file.decode() == SOURCE.replace(SHOP, typed)
        harness.page.pop_dialog.assert_called_once()
        assert len(harness.files) == 2  # the journal and its backup

    run(scenario())


def test_a_refused_text_is_shown_under_the_field_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        shown = harness.page.show_dialog.call_count
        field_of(dialog).value = SHOP.replace("-2.00 EUR", "oops")
        await harness.save(dialog)

        view = source_view_of(dialog)
        assert view.error.visible
        assert (view.error.value or "").startswith("Line 3 of this transaction")
        assert harness.page.show_dialog.call_count == shown  # no alert
        harness.page.pop_dialog.assert_not_called()
        assert harness.file == SOURCE.encode() and harness.files == {FILENAME}
        # The editor keeps the draft and can be used again.
        assert field_of(dialog).value.endswith("oops")  # type: ignore[union-attr]
        assert not field_of(dialog).disabled

        # A refusal of the whole journal (an undeclared account) is shown the same way.
        field_of(dialog).value = SHOP.replace("Assets:Cash", "Assets:Nowhere")
        await harness.save(dialog)
        assert view.error.visible
        assert "Line 1 of this transaction" in (view.error.value or "")
        assert harness.file == SOURCE.encode() and harness.files == {FILENAME}

    run(scenario())


def test_identical_text_closes_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        field_of(dialog).value = "\n" + SHOP + "\n\n"
        message = harness.view.message.value
        await harness.save(dialog)

        harness.page.pop_dialog.assert_called_once()
        assert harness.file == SOURCE.encode() and harness.files == {FILENAME}
        assert harness.view.message.value == message

    run(scenario())


def test_cancelling_after_edits_in_either_view_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        field_of(dialog).value = SHOP.replace("2.00", "8.00")
        harness.cancel(dialog)
        harness.page.pop_dialog.assert_called_once()
        refilled_from = harness.edit("Second")
        transaction_form(refilled_from).amount.value = "7.00"
        harness.cancel(refilled_from)
        assert harness.file == SOURCE.encode() and harness.files == {FILENAME}

    run(scenario())


def test_a_changed_journal_is_a_conflict_that_keeps_the_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        field_of(dialog).value = SHOP.replace("2.00", "8.00")
        changed = SOURCE + "\n; external edit\n"
        (tmp_path / FILENAME).write_text(changed, newline="")
        assert await harness.journal.poll()
        await harness.save(dialog)
        assert harness.file.decode() == changed
        assert field_of(dialog).value == SHOP.replace("2.00", "8.00")
        assert "Data changed" in harness.view.message.value

    run(scenario())


def test_copy_puts_the_field_text_on_the_clipboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        await choose(dialog, "source")
        view = source_view_of(dialog)
        field_of(dialog).value = SHOP.replace("2.00", "3.00")
        assert not view.copied.visible
        await view._copy_text(MagicMock())
        harness.copy.assert_awaited_once_with(SHOP.replace("2.00", "3.00"))
        assert view.copied.visible

    run(scenario())


def test_the_switch_turned_off_meanwhile_leaves_an_open_editor_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch)
        dialog = harness.edit("Second")
        harness.view.show_codes = False
        await choose(dialog, "source")
        assert field_of(dialog).value == SHOP
        field_of(dialog).value = SHOP.replace("2.00", "2.25")
        await harness.save(dialog)
        assert harness.file.decode() == SOURCE.replace(SHOP, SHOP.replace("2.00", "2.25"))
        # The next editor follows the new value.
        assert find(harness.edit("Synthetic coffee"), TRANSACTION_VIEW_SWITCH_KEY) is None

    run(scenario())


def make_source_view(
    check: AsyncMock, delay: float = 0.0
) -> TransactionSourceView:  # a stand-alone view
    return TransactionSourceView(
        translate=lambda key, **values: f"{key}{values}",
        localize_error=str,
        update=MagicMock(),
        check=check,
        copy=AsyncMock(),
        delay=delay,
    )


@pytest.mark.parametrize("action", ["copy", "paste"])
def test_the_text_field_fills_the_width_of_its_form(action: str) -> None:
    view = TransactionSourceView(
        translate=lambda key, **values: key,
        localize_error=str,
        update=MagicMock(),
        check=AsyncMock(),
        copy=AsyncMock() if action == "copy" else None,
        paste=AsyncMock() if action == "paste" else None,
    )
    assert view.horizontal_alignment == ft.CrossAxisAlignment.STRETCH


def test_typing_checks_the_text_after_a_pause_and_shows_the_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(TransactionSourceView, "_mounted", lambda self: True)

    async def scenario() -> None:
        check = AsyncMock(
            side_effect=[TransactionTextRefused("bad", reason="bad syntax", entry_line=3), None]
        )
        view = make_source_view(check)
        view.field.value = "oops"
        await view._changed(MagicMock())
        check.assert_awaited_once_with("oops")
        assert view.error.visible and "3" in (view.error.value or "")
        view.field.value = "fine"
        await view._changed(MagicMock())
        assert not view.error.visible

    run(scenario())


def test_a_check_that_is_out_of_date_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(TransactionSourceView, "_mounted", lambda self: True)

    async def scenario() -> None:
        release = asyncio.Event()

        async def slow(text: str) -> None:
            await release.wait()
            raise TransactionTextRefused("late", reason="late", entry_line=1)

        view = make_source_view(AsyncMock(side_effect=slow))
        view.field.value = "first"
        first = asyncio.create_task(view._changed(MagicMock()))
        await asyncio.sleep(0.01)
        # More typing while the first check runs: its late answer must not show.
        view._check = AsyncMock()
        view.field.value = "second"
        await view._changed(MagicMock())
        release.set()
        await first
        assert not view.error.visible

    run(scenario())


def test_a_view_that_left_the_page_does_nothing_after_the_pause() -> None:
    async def scenario() -> None:
        check = AsyncMock()
        view = make_source_view(check)
        view.field.value = "text"
        await view._changed(MagicMock())
        check.assert_not_awaited()

    run(scenario())


@NEW_ENGINE
def test_details_of_a_transaction_the_form_cannot_open_can_edit_it_as_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(
            tmp_path, monkeypatch, engine=True, source=SOURCE + "\n" + FUTURE + "\n"
        )
        harness.page.width = 1920
        harness.view._apply_layout(1920)
        details = harness.edit("Not yet")
        assert [a.content for a in cast(list[ft.TextButton], details.actions)] == [
            harness.view.tr("crud_cancel"),
            harness.view.tr("source_edit"),
        ]
        harness.page.pop_dialog.reset_mock()
        await harness.save(details)  # the second action
        harness.page.pop_dialog.assert_called_once()

        editor = harness.dialog()
        assert editor is not details
        # The text-only editor is as wide as the other editors.
        assert isinstance(editor, EditorDialog) and editor.form.width == EDITOR_WIDTH
        switch = switch_of(editor)
        assert switch.selected == ["source"] and switch.segments[0].disabled
        assert field_of(editor).value == FUTURE and source_view_of(editor).visible
        field_of(editor).value = FUTURE.replace("3.00", "3.25")
        await harness.save(editor)
        assert harness.file.decode() == (SOURCE + "\n" + FUTURE + "\n").replace("3.00", "3.25")

    run(scenario())


@NEW_ENGINE
def test_details_only_offer_the_action_while_the_setting_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(
            tmp_path,
            monkeypatch,
            show_codes=False,
            engine=True,
            source=SOURCE + "\n" + FUTURE + "\n",
        )
        details = harness.edit("Not yet")
        assert len(details.actions or []) == 1

    run(scenario())


@NEW_ENGINE
def test_a_calculated_pad_has_no_source_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(
            tmp_path,
            monkeypatch,
            engine=True,
            source=SOURCE
            + "\n2026-01-05 pad Assets:Cash Equity:Opening-Balances\n"
            + "2026-01-06 balance Assets:Cash 150.00 EUR\n",
        )
        padding = next(t for t in harness.journal.ledger.transactions if t.kind == "padding")
        event = MagicMock()
        event.control.data = padding.id
        harness.view._edit_transaction(event)
        dialog = harness.dialog()
        assert not any(
            isinstance(c, ft.TextButton) and c.content == harness.view.tr("source_edit")
            for c in walk(dialog.content)
        )
        assert all(
            getattr(action, "content", None) != harness.view.tr("source_edit")
            for action in dialog.actions or []
        )

    run(scenario())
