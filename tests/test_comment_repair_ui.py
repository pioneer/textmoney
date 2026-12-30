"""The offer to repair leftover comments in the refused view (#131). Synthetic journals only."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import click_async
from test_new_engine_ui import switch
from test_refused_journal_ui import App, assert_refused, texts

from app.infrastructure.engines import new_engine_status
from app.journal import FILENAME
from app.localization import translate
from app.ui.finance import REPAIR_PREVIEW_LINES, FinanceView

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

HEAD = "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"
LEFTOVERS = HEAD + "\n  ; first note\n" + "2026-01-09 open Expenses:Later\n\n\t; second note\n"
REPAIRED = HEAD + "\n; first note\n" + "2026-01-09 open Expenses:Later\n\n; second note\n"


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> App:
    return App(tmp_path, monkeypatch)


def folder(app: App, name: str, text: str) -> Path:
    path = app.good.parent / name
    path.mkdir(exist_ok=True)
    (path / FILENAME).write_text(text, encoding="utf-8", newline="")
    return path


def backups(path: Path) -> list[str]:
    return [item.read_text(encoding="utf-8") for item in (path / "backups").glob("*")]


def shown(view: FinanceView) -> ft.AlertDialog:
    page: Any = view.page
    dialog = page.show_dialog.call_args.args[0]
    assert isinstance(dialog, ft.AlertDialog)
    return dialog


def action(dialog: ft.AlertDialog, index: int) -> ft.TextButton:
    button = dialog.actions[index]
    if isinstance(button, ft.KeyboardListener):  # `show_dialog` wraps them on desktop
        button = button.content
    assert isinstance(button, ft.TextButton)
    return button


async def offer(app: App, path: Path) -> ft.AlertDialog:
    """Open the folder with the new engine on, and press Repair… in the refused view."""
    await switch(app.view, True)
    await app.open(path)
    assert_refused(app.view)
    await click_async(app.view.refused_view.repair_button)
    return shown(app.view)


def test_a_leftover_comment_shows_the_card_with_the_number_of_lines(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        await switch(app.view, True)
        await app.open(path)
        card = app.view.refused_view
        assert card.repair_card.visible
        assert card.repair_title.value == translate("en", "refused_repair_title")
        assert "moves 2 lines" in (card.repair_body.value or "")
        assert card.repair_button.content == translate("en", "refused_repair_button")
        assert "Line 4:" in texts(app.view)

    asyncio.run(scenario())


def test_another_reason_shows_no_card(app: App) -> None:
    async def scenario() -> None:
        # A leftover further down does not matter: the engine refuses at the other line first.
        path = folder(app, "other", HEAD + "\n2026-02-30 open Expenses:Bad\n\n  ; later note\n")
        await switch(app.view, True)
        await app.open(path)
        assert_refused(app.view)
        assert "Line 4:" in texts(app.view.refused_view)
        assert not app.view.refused_view.repair_card.visible

    asyncio.run(scenario())


def test_the_established_reader_opens_the_journal_so_there_is_no_card(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        await switch(app.view, False)
        await app.open(path)
        assert app.view.screen_host.content is not app.view.refused_view
        assert not app.view.refused_view.repair_card.visible

    asyncio.run(scenario())


def test_the_dialog_lists_each_line_as_it_is_and_as_it_will_be(app: App) -> None:
    async def scenario() -> None:
        dialog = await offer(app, folder(app, "left", LEFTOVERS))
        tree = texts(dialog)
        assert dialog.title == translate("en", "comment_repair_title")
        assert translate("en", "comment_repair_body") in tree
        assert "−   ; first note" in tree and "+ ; first note" in tree
        # A tab shows as spaces, so that the indentation is visible.
        assert "−     ; second note" in tree and "+ ; second note" in tree
        assert [action(dialog, index).content for index in (0, 1)] == [
            translate("en", "crud_cancel"),
            translate("en", "comment_repair_confirm"),
        ]
        assert (app.broken.parent / "left" / FILENAME).read_text(encoding="utf-8") == LEFTOVERS

    asyncio.run(scenario())


def test_only_the_first_fifty_lines_are_listed(app: App) -> None:
    async def scenario() -> None:
        text = HEAD + "".join(f"\n  ; note {n}\n" for n in range(60))
        dialog = await offer(app, folder(app, "many", text))
        tree = texts(dialog)
        assert REPAIR_PREVIEW_LINES == 50
        assert "; note 49" in tree and "; note 50" not in tree
        assert "…and 10 more lines" in tree

    asyncio.run(scenario())


def test_cancel_changes_nothing(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        dialog = await offer(app, path)
        page: Any = app.view.page
        page.pop_dialog.reset_mock()
        cancel = action(dialog, 0)
        handler: Any = cancel.on_click  # the dialogs' plain `_dismiss`, not a coroutine
        handler(MagicMock())
        page.pop_dialog.assert_called_once()
        assert (path / FILENAME).read_text(encoding="utf-8") == LEFTOVERS
        assert backups(path) == []
        assert_refused(app.view)

    asyncio.run(scenario())


def test_repairing_opens_the_journal_on_the_same_screen(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        view = app.view
        view._attach_notification_sharing = MagicMock()
        view._sync_notification_sharing = AsyncMock()
        dialog = await offer(app, path)
        page: Any = view.page
        page.pop_dialog.reset_mock()
        screen = view.current_screen

        await click_async(action(dialog, 1))

        page.pop_dialog.assert_called_once()
        assert (path / FILENAME).read_text(encoding="utf-8") == REPAIRED
        assert backups(path) == [LEFTOVERS]
        assert view.current_screen == screen
        assert view.screen_host.content is not view.refused_view
        assert not view.refused_view.repair_card.visible
        assert view.message_key == "comment_repair_done"
        assert view.message_icon.icon == ft.Icons.CHECK_CIRCLE_OUTLINE
        assert view.refused_view.repair_button.disabled is not True
        # The folder was opened refused: what opening still owed runs once.
        view._attach_notification_sharing.assert_called_once_with()

    asyncio.run(scenario())


def test_another_problem_stays_refused_and_says_so(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS + "\n2026-03-01 close Expenses:Nope\n")
        view = app.view
        dialog = await offer(app, path)

        await click_async(action(dialog, 1))

        assert (path / FILENAME).read_text(encoding="utf-8") == REPAIRED + (
            "\n2026-03-01 close Expenses:Nope\n"
        )
        assert backups(path) == [LEFTOVERS + "\n2026-03-01 close Expenses:Nope\n"]
        assert view.screen_host.content is view.refused_view
        assert not view.refused_view.repair_card.visible
        assert view.message_key == "comment_repair_still_refused"
        assert view.refused_view.refusal is not None
        assert view.refused_view.refusal.error.line == 9
        assert "Line 9:" in texts(view.refused_view)

    asyncio.run(scenario())


def test_a_file_changed_meanwhile_is_not_overwritten(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        view = app.view
        dialog = await offer(app, path)
        outside = LEFTOVERS + "; edited elsewhere\n"
        (path / FILENAME).write_text(outside, encoding="utf-8", newline="")
        page: Any = view.page
        page.show_dialog.reset_mock()

        await click_async(action(dialog, 1))

        assert (path / FILENAME).read_text(encoding="utf-8") == outside
        assert backups(path) == []
        page.show_dialog.assert_called_once()
        assert view.screen_host.content is view.refused_view

    asyncio.run(scenario())


def test_a_refusal_that_was_replaced_meanwhile_changes_nothing(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        view = app.view
        dialog = await offer(app, path)
        await app.reload()  # another refusal object for the same text
        page: Any = view.page
        page.show_dialog.reset_mock()

        await click_async(action(dialog, 1))

        assert (path / FILENAME).read_text(encoding="utf-8") == LEFTOVERS
        assert backups(path) == []
        page.show_dialog.assert_called_once()
        assert translate("en", "comment_repair_stale") in texts(shown(view))

    asyncio.run(scenario())


def test_the_button_is_disabled_while_the_repair_runs(app: App) -> None:
    async def scenario() -> None:
        path = folder(app, "left", LEFTOVERS)
        view = app.view
        dialog = await offer(app, path)
        journal = view._require_journal()
        original = journal.repair_leftover_comments
        seen: list[bool | None] = []

        async def spy(refusal: Any) -> str | None:
            seen.append(view.refused_view.repair_button.disabled)
            return await original(refusal)

        journal.repair_leftover_comments = spy  # type: ignore[method-assign]
        await click_async(action(dialog, 1))
        assert seen == [True]
        assert not view.refused_view.repair_button.disabled

    asyncio.run(scenario())
