"""The Form | Beancount switch of the new-transaction editor and what it adds. Synthetic data."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from test_transaction_source_ui import (
    NEW_ENGINE,
    SOURCE,
    Harness,
    build,
    field_of,
    find,
    run,
    source_view_of,
    switch_of,
    walk,
)

from app.infrastructure.engines import reader_factory
from app.ui.finance import TRANSACTION_VIEW_SWITCH_KEY
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY

LATER = '2026-02-01 * "Shop" "Pasted one"\n  Expenses:Food  2.00 EUR\n  Assets:Cash  -2.00 EUR'
OTHER = '2026-02-02 * "Shop" "Pasted two"\n  Expenses:Food  3.00 EUR\n  Assets:Cash'
BAD = '2026-02-03 * "Shop" "Unknown"\n  Expenses:Nothing  1.00 EUR\n  Assets:Cash  -1.00 EUR'
EXISTING = '2026-01-03 * "Shop" "Second"\n  Expenses:Food  2.00 EUR\n  Assets:Cash  -2.00 EUR'


async def adding(
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    clipboard: str | None = None,
    engine: bool = True,
    show_codes: bool = True,
    engine_setting: bool = True,
) -> tuple[Harness, ft.AlertDialog]:
    harness = await build(directory, monkeypatch, engine=engine, show_codes=show_codes)
    harness.view.new_engine_enabled = engine_setting
    harness.paste = AsyncMock(return_value=clipboard)  # type: ignore[attr-defined]
    harness.view._paste_from_clipboard = harness.paste  # type: ignore[method-assign,attr-defined]
    harness.view._new_transaction(MagicMock())
    return harness, harness.dialog()


async def choose(dialog: ft.AlertDialog, name: str) -> None:
    switch = switch_of(dialog)
    switch.selected = [name]
    assert switch.on_change is not None
    handled = cast(Callable[[object], object], switch.on_change)(MagicMock())
    if handled is not None:
        await cast("asyncio.Future[None]", handled)


def submit_of(dialog: ft.AlertDialog) -> ft.TextButton:
    submit = dialog.actions[-1]
    assert isinstance(submit, ft.TextButton)
    return submit


def label_of(button: ft.TextButton) -> str:
    return str(button.content)


def error_of(dialog: ft.AlertDialog) -> str | None:
    view = source_view_of(dialog)
    return view.error.value if view.error.visible else None


async def click(button: ft.TextButton | None) -> None:
    assert button is not None and button.on_click is not None
    result = cast(Callable[[object], object], button.on_click)(MagicMock())
    if result is not None:
        await cast("asyncio.Future[None]", result)


@NEW_ENGINE
def test_the_add_editor_offers_the_text_view_with_features_and_the_new_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        _, dialog = await adding(tmp_path, monkeypatch)
        assert switch_of(dialog).selected == ["form"]
        assert not source_view_of(dialog).visible
        assert label_of(submit_of(dialog)) == "Save changes"

    run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize("case", ["features off", "engine setting off"], ids=lambda case: case)
def test_the_add_editor_is_unchanged_without_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    async def scenario() -> None:
        _, dialog = await adding(
            tmp_path,
            monkeypatch,
            show_codes=case != "features off",
            engine_setting=case != "engine setting off",
        )
        assert find(dialog, TRANSACTION_VIEW_SWITCH_KEY) is None
        assert find(dialog, TRANSACTION_SOURCE_KEY) is None
        assert not any(
            c.__class__.__name__ == "TransactionSourceView" for c in walk(dialog.content)
        )

    run(scenario())


@NEW_ENGINE
def test_editing_still_has_its_own_switch_with_the_new_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness = await build(tmp_path, monkeypatch, engine=True)
        harness.view.new_engine_enabled = True
        dialog = harness.edit("Second")
        assert switch_of(dialog).selected == ["form"]
        assert find(dialog, TRANSACTION_SOURCE_KEY) is not None
        # The edit editor keeps Copy; only the add editor pastes.
        assert source_view_of(dialog).copy_button is not None
        assert source_view_of(dialog).paste_button is None

    run(scenario())


@NEW_ENGINE
def test_switching_keeps_both_drafts_and_relabels_the_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        view = source_view_of(dialog)
        before = harness.file
        await choose(dialog, "source")
        assert view.visible and view.paste_button is not None and view.copy_button is None
        assert label_of(submit_of(dialog)) == "Add"
        assert field_of(dialog).value in (None, "")
        field_of(dialog).value = LATER
        await choose(dialog, "form")
        assert not view.visible and label_of(submit_of(dialog)) == "Save changes"
        await choose(dialog, "source")
        assert field_of(dialog).value == LATER
        assert harness.file == before and harness.files == {"textmoney.beancount"}

    run(scenario())


@NEW_ENGINE
def test_add_writes_the_text_as_written_and_says_how_many(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        await choose(dialog, "source")
        field_of(dialog).value = f"\n{LATER}\n; between\n{OTHER}\n\n"

        await harness.save(dialog)

        written = harness.file.decode()
        assert written == SOURCE + f"\n{LATER}\n; between\n{OTHER}\n"
        assert len(harness.files) == 2  # the journal and one backup
        harness.page.pop_dialog.assert_called()
        assert harness.view.message.value == (
            "Transactions added: 2. Saved and verified. A backup was created."
        )
        names = {t.narration for t in harness.journal.ledger.transactions}
        assert {"Pasted one", "Pasted two"} <= names

    run(scenario())


@NEW_ENGINE
def test_a_refusal_is_shown_under_the_field_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        before = harness.file
        await choose(dialog, "source")
        # One blank line above, then a good transaction (3 lines), a blank line, the bad one.
        field_of(dialog).value = f"\n{LATER}\n\n{BAD}"

        await harness.save(dialog)

        message = error_of(dialog)
        assert message is not None and message.startswith("Line 6 of the text: ")
        assert harness.file == before and harness.files == {"textmoney.beancount"}
        harness.page.pop_dialog.assert_not_called()
        assert submit_of(dialog).disabled is False

    run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "Paste or type at least one transaction."),
        ("; just a comment", "Paste or type at least one transaction."),
        (
            "2026-03-01 open Assets:New EUR",
            "Line 1 of the text: Only transactions and comments can be added here.",
        ),
    ],
)
def test_text_that_is_not_transactions_is_refused_under_the_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, expected: str
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        before = harness.file
        await choose(dialog, "source")
        field_of(dialog).value = text
        await harness.save(dialog)
        assert error_of(dialog) == expected
        assert harness.file == before and harness.files == {"textmoney.beancount"}

    run(scenario())


@NEW_ENGINE
def test_duplicates_are_asked_about_before_anything_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        before = harness.file
        await choose(dialog, "source")
        field_of(dialog).value = f"{LATER}\n\n{EXISTING}"

        await harness.save(dialog)

        warning = harness.dialog()
        assert warning is not dialog
        assert warning.title == "Already in the journal"
        assert isinstance(warning.content, ft.Text)
        assert warning.content.value == (
            "1 pasted transaction is already in the journal, written exactly the same way."
        )
        assert [str(cast(ft.TextButton, a).content) for a in warning.actions] == [
            "Keep editing",
            "Add anyway",
        ]
        assert harness.file == before

        # Keep editing: the warning closes, the editor and its text stay.
        await click(cast(ft.TextButton, warning.actions[0]))
        harness.page.pop_dialog.assert_called_once()
        assert harness.file == before and field_of(dialog).value == f"{LATER}\n\n{EXISTING}"

        # The same Add asks again; Add anyway writes both.
        await harness.save(dialog)
        warning = harness.dialog()
        await click(cast(ft.TextButton, warning.actions[1]))
        assert harness.file.decode() == SOURCE + f"\n{LATER}\n\n{EXISTING}\n"
        assert harness.view.message.value.startswith("Transactions added: 2.")

    run(scenario())


@NEW_ENGINE
def test_changing_the_text_after_confirming_duplicates_asks_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        await choose(dialog, "source")
        field_of(dialog).value = EXISTING
        await harness.save(dialog)
        # Confirm, but the engine refuses it for another reason; the permission is for that text.
        field_of(dialog).value = f"{EXISTING}\n\n{BAD}"
        await click(cast(ft.TextButton, harness.dialog().actions[1]))
        assert error_of(dialog) is not None  # the engine's refusal is shown, nothing written
        assert harness.file == SOURCE.encode()
        field_of(dialog).value = f"{EXISTING}\n\n{LATER}"
        await harness.save(dialog)
        assert harness.dialog().title == "Already in the journal"
        assert harness.file == SOURCE.encode()

    run(scenario())


@NEW_ENGINE
def test_cancel_after_typing_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        before = harness.file
        await choose(dialog, "source")
        field_of(dialog).value = LATER
        harness.cancel(dialog)
        harness.page.pop_dialog.assert_called_once()
        assert harness.file == before and harness.files == {"textmoney.beancount"}

    run(scenario())


@NEW_ENGINE
def test_paste_fills_an_empty_field_and_appends_to_a_typed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch, clipboard=f"{LATER}\r\n")
        await choose(dialog, "source")
        view = source_view_of(dialog)
        await click(view.paste_button)
        assert field_of(dialog).value == f"{LATER}\n"
        field_of(dialog).value = f"{OTHER}\n\n\n"
        await click(view.paste_button)
        assert field_of(dialog).value == f"{OTHER}\n\n{LATER}\n"
        assert harness.paste.await_count == 2  # type: ignore[attr-defined]

    run(scenario())


@NEW_ENGINE
@pytest.mark.parametrize("clipboard", [None, ""])
def test_an_empty_clipboard_changes_nothing_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clipboard: str | None
) -> None:
    async def scenario() -> None:
        _, dialog = await adding(tmp_path, monkeypatch, clipboard=clipboard)
        await choose(dialog, "source")
        field_of(dialog).value = OTHER
        await click(source_view_of(dialog).paste_button)
        assert field_of(dialog).value == OTHER
        assert error_of(dialog) == "The clipboard has no text."

    run(scenario())


@NEW_ENGINE
def test_the_form_still_saves_through_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        await choose(dialog, "source")
        field_of(dialog).value = LATER
        await choose(dialog, "form")
        # Nothing is filled in the form, so its own validation refuses; the text is not written.
        await harness.save(dialog)
        assert harness.file == SOURCE.encode()

    run(scenario())


@NEW_ENGINE
def test_the_engine_switched_off_meanwhile_refuses_with_its_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        harness, dialog = await adding(tmp_path, monkeypatch)
        await choose(dialog, "source")
        field_of(dialog).value = LATER
        harness.journal.use_reader(reader_factory(False))
        await harness.save(dialog)
        assert error_of(dialog) is not None and "new accounting engine" in str(error_of(dialog))
        assert harness.file == SOURCE.encode()

    run(scenario())
