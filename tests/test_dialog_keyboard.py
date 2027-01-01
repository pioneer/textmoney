import asyncio
import logging
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import msgpack
import pytest
from flet.messaging.protocol import configure_encode_object_for_msgpack
from flet.messaging.session import Session
from form_controls import assert_deletion_title, click, field_of, transaction_form
from popup_keyboard import PopupMenuBackScope

from app.domain.ledger import EPOCH
from app.domain.operations import OperationScope
from app.domain.storage import ConflictError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_store import QueueItem
from app.journal import FILENAME, Journal
from app.localization import date_input
from app.ui.dialogs import (
    EDITOR_WIDTH,
    EditorDialog,
    NewlineTextField,
    _controls,
    show_dialog,
)
from app.ui.finance import FinanceView
from app.ui.notification_discard import NotificationDiscardDialog


def keyboard_session(platform: ft.PagePlatform = ft.PagePlatform.LINUX) -> Session:
    connection = MagicMock()
    encode = configure_encode_object_for_msgpack(ft.BaseControl)
    connection.send_message.side_effect = lambda message: msgpack.packb(message, default=encode)
    session = Session(connection)
    session.page.platform = platform
    msgpack.packb(session.get_page_patch(), default=encode)
    return session


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS]
)
def test_desktop_history_shortcuts_preserve_modal_and_history(
    monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform
) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        session.page.width = 1200
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        # This session's loop closes before a queued scroll could run.
        monkeypatch.setattr(FinanceView, "_start_visit_at_top", lambda _: None)
        view = FinanceView()
        view.startup_complete = True
        view.desktop_navigation = True
        session.page.on_keyboard_event = view._navigation_key
        view._navigate("accounts")
        view._navigate("reports")
        history = view.screen_history
        macos = platform == ft.PagePlatform.MACOS

        async def navigate(forward: bool = False, *, modified: bool = False) -> None:
            await session.dispatch_event(
                session.page._i,
                "keyboard_event",
                {
                    "key": ("]" if forward else "[")
                    if macos
                    else ("Arrow Right" if forward else "Arrow Left"),
                    "alt": not macos,
                    "meta": macos,
                    "ctrl": modified,
                    "shift": False,
                },
            )

        await navigate(modified=True)
        assert view.current_screen == "reports"
        await navigate()
        assert view.current_screen == "accounts"
        view._show_category_transactions("Expenses:Food", "Food", (), {})
        await navigate()
        assert view.current_screen == "accounts"
        assert view.screen_history == history
        session.page.pop_dialog()
        await navigate()
        assert view.current_screen == "home"
        await navigate(forward=True)
        assert view.current_screen == "accounts"
        assert view.screen_history == history

    asyncio.run(scenario())


async def press(session: Session, key: str = "Escape") -> None:
    dialog = session.page._dialogs.controls[-1]
    assert isinstance(dialog, ft.AlertDialog)
    assert isinstance(dialog.content, ft.KeyboardListener)
    await session.dispatch_event(dialog.content._i, "key_down", {"key": key})


def test_dynamic_dialog_input_uses_submit_keyboard_handler() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        form = ft.Column([ft.TextField()])
        submit = AsyncMock()
        registrations: list[Callable[[ft.Control], None]] = []
        dialog = ft.AlertDialog(
            content=form,
            actions=[
                ft.TextButton("Cancel", on_click=lambda _: None),
                ft.TextButton("Save", on_click=submit),
            ],
        )
        show_dialog(session.page, dialog, register_dynamic_inputs=registrations.append)
        field = ft.TextField(multiline=True)
        form.controls.append(field)
        registrations[0](field)
        session.page.update()
        await session.dispatch_event(field._i, "focus", None)
        await session.dispatch_event(field._i, "submit", None)
        submit.assert_awaited_once()

    asyncio.run(scenario())


def test_system_back_delegates_to_editor_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        session = keyboard_session(ft.PagePlatform.ANDROID)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        cancel = MagicMock()
        dialog = EditorDialog(
            "Editor",
            ft.Column(),
            [ft.TextButton("Cancel", on_click=lambda _: None)],
            compact=lambda: True,
            cancel_on_back=cancel,
        )
        show_dialog(session.page, dialog)
        event = MagicMock()
        event.control.confirm_pop = AsyncMock()
        await view._system_back(event)
        cancel.assert_called_once_with()
        event.control.confirm_pop.assert_awaited_once_with(False)
        assert dialog.open

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS])
@pytest.mark.parametrize("key", ["Escape", "Enter", "Numpad Enter"])
def test_daily_report_keys_close_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, key: str
) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        journal = view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        journal.ready = True
        view._daily_report(journal, date(2026, 1, 31))
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog) and dialog.open
        await press(session, key)
        assert not dialog.open
        assert list(tmp_path.iterdir()) == []

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["Escape", "Enter", "Numpad Enter"])
def test_category_transactions_dialog_keys_close_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        view._show_category_transactions("Expenses:Food", "Food", (), {})
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog) and dialog.open
        assert isinstance(dialog.content, ft.KeyboardListener)
        assert isinstance(dialog.content.content, ft.Column)
        search = field_of(dialog.content.content.controls[1])
        assert isinstance(search, ft.TextField)
        await session.dispatch_event(search._i, "focus", None)
        await press(session, key)
        assert not dialog.open
        assert list(tmp_path.iterdir()) == []

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["Escape", "Enter", "Numpad Enter"])
def test_budget_preview_keys_cancel_or_open_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        view.language = "uk"
        view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        view.journal.ready = True
        open_operations = MagicMock()
        monkeypatch.setattr(view, "_open_scoped_operations", open_operations)
        scope = OperationScope(start=date(2026, 1, 1), end=date(2026, 1, 31), currency="USD")
        view._show_category_transactions("Expenses:Food", "Food", (), {}, scope=scope)
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog)
        action = dialog.actions[1]
        assert isinstance(action, ft.KeyboardListener) and isinstance(action.content, ft.TextButton)
        assert action.content.content == "Показати в Операціях"
        assert isinstance(dialog.content, ft.KeyboardListener)
        assert isinstance(dialog.content.content, ft.Column)
        search = field_of(dialog.content.content.controls[1])
        assert isinstance(search, ft.TextField)
        await session.dispatch_event(search._i, "focus", None)
        await press(session, key)
        assert not dialog.open
        if key == "Escape":
            open_operations.assert_not_called()
        else:
            open_operations.assert_called_once_with("Expenses:Food", scope, origin="budgets")
        assert list(tmp_path.iterdir()) == []

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS]
)
@pytest.mark.parametrize("key", ["Escape", "Enter", "Numpad Enter"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_budget_history_keys_and_nested_editor_preserve_report_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: ft.PagePlatform,
    key: str,
    newline: str,
) -> None:
    async def scenario() -> None:
        source = (
            "2000-01-01 open Expenses:Food\n"
            '2026-01-01 custom "budget" Expenses:Food "monthly" 10 USD\n'
            '2026-01-15 custom "budget" Expenses:Food "monthly" 20 USD\n'
        ).replace("\n", newline)
        (tmp_path / FILENAME).write_bytes(source.encode("utf-8"))
        session = keyboard_session(platform)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        journal = view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        report = view.budgets
        report.month = date(2026, 1, 1)
        report.category_id = "Expenses:Food"
        report.currency.value = "USD"
        report.overspent.value = True
        report.filters.visible = True
        report._show_history(MagicMock())
        history = session.page._dialogs.controls[-1]
        assert isinstance(history, ft.AlertDialog) and history.open
        assert isinstance(history.content, ft.KeyboardListener)
        assert isinstance(history.content.content, ft.Column)
        assert history.content.content.controls[-1] is report.definitions
        card = report.definitions.controls[0]
        assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
        record = card.content.controls[0]
        assert isinstance(record, ft.Container) and isinstance(record.content, ft.Column)
        actions = record.content.controls[-1]
        assert isinstance(actions, ft.Row)
        edit = actions.controls[0]
        assert isinstance(edit, ft.IconButton) and edit.data == journal.ledger.budgets[0]
        await session.dispatch_event(edit._i, "click", None)
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, ft.AlertDialog) and editor is not history and editor.open
        await press(session, "Escape")
        assert not editor.open and history.open
        await session.dispatch_event(editor._i, "dismiss", None)
        await press(session, key)
        assert not history.open
        await session.dispatch_event(history._i, "dismiss", None)
        assert report.month == date(2026, 1, 1)
        assert report.scope.value == report.category_id == "Expenses:Food"
        assert report.currency.value == "USD"
        assert report.filters.visible and report.overspent.value
        assert journal.source == source
        assert (tmp_path / FILENAME).read_bytes() == source.encode("utf-8")
        report._show_history(MagicMock())
        reopened = session.page._dialogs.controls[-1]
        assert isinstance(reopened, ft.AlertDialog) and reopened.open
        assert isinstance(reopened.content, ft.KeyboardListener)
        assert isinstance(reopened.content.content, ft.Column)
        assert report.definitions.parent is reopened.content.content
        await press(session, key)
        assert not reopened.open

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS]
)
@pytest.mark.parametrize("key", ["Escape", "Enter"])
def test_budget_order_keyboard_cancel_or_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, key: str
) -> None:
    async def scenario() -> None:
        source = (
            "2000-01-01 open Expenses:Food\n"
            "2000-01-01 open Expenses:Home\n"
            '2026-01-01 custom "budget" Expenses:Food "monthly" 10 USD\n'
            '2026-01-01 custom "budget" Expenses:Home "monthly" 20 USD\n'
        )
        (tmp_path / FILENAME).write_bytes(source.encode())
        session = keyboard_session(platform)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        journal = view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        report = view.budgets
        report.month = date(2026, 1, 1)
        await report.refresh()
        await report._show_order(MagicMock())
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog)
        assert isinstance(dialog.content, ft.KeyboardListener)
        assert isinstance(dialog.content.content, ft.Column)
        listing = next(
            item
            for item in dialog.content.content.controls
            if isinstance(item, ft.ReorderableListView)
        )
        row = listing.controls[-1]
        assert isinstance(row, ft.Row)
        up = row.controls[-2]
        assert isinstance(up, ft.IconButton)
        await session.dispatch_event(up._i, "click", None)
        assert [item.data for item in listing.controls] == ["Expenses:Home", "Expenses:Food"]
        await press(session, key)
        assert not dialog.open
        if key == "Escape":
            assert report.order == ()
            assert not (tmp_path / "textmoney-budget-order").exists()
        else:
            assert report.order == ("Expenses:Home", "Expenses:Food")
        assert journal.source == source
        assert (tmp_path / FILENAME).read_bytes() == source.encode()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS]
)
@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("focus", ["content", "cancel", "save"])
def test_escape_dispatches_the_cancel_button_event(
    platform: ft.PagePlatform, asynchronous: bool, focus: str
) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        callback = AsyncMock() if asynchronous else MagicMock()
        cancel = ft.TextButton("Скасувати", on_click=callback)
        save_callback = MagicMock()
        save = ft.TextButton("Save", on_click=save_callback)
        dialog = ft.AlertDialog(modal=True, actions=[cancel, save])
        show_dialog(session.page, dialog)

        listener = (
            dialog.content if focus == "content" else dialog.actions[0 if focus == "cancel" else 1]
        )
        assert isinstance(listener, ft.KeyboardListener)
        await session.dispatch_event(listener._i, "key_down", {"key": "ESCAPE"})

        callback.assert_called_once()
        if asynchronous:
            callback.assert_awaited_once()
        event = callback.call_args.args[0]
        assert event.control is cancel
        assert event.name == "click"
        assert event.page is session.page
        save_callback.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["Tab", "a"])
def test_other_keys_do_not_cancel(key: str) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        callback = MagicMock()
        cancel = ft.TextButton("Cancel", on_click=callback)
        show_dialog(session.page, ft.AlertDialog(modal=True, actions=[cancel]))
        await press(session, key)
        callback.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.ANDROID, ft.PagePlatform.IOS])
def test_mobile_keyboard_behavior_is_unchanged(platform: ft.PagePlatform) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        callback = MagicMock()
        cancel = ft.TextButton("Cancel", on_click=callback)
        content = ft.Text("Synthetic")
        dialog = ft.AlertDialog(modal=True, content=content, actions=[cancel])
        show_dialog(session.page, dialog)
        assert dialog.content is content
        assert dialog.actions == [cancel]
        assert session.page.on_keyboard_event is None
        callback.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("web", [False, True])
def test_android_dropdown_dialog_uses_native_back_scope_only(web: bool) -> None:
    session = keyboard_session(ft.PagePlatform.ANDROID)
    session.page.web = web
    dropdown = ft.Dropdown(options=[ft.DropdownOption(key="food", text="Food")])
    content = ft.Column([ft.Row([dropdown])])
    dialog = ft.AlertDialog(content=content)
    show_dialog(session.page, dialog)
    if web:
        assert dialog.content is content
    else:
        assert isinstance(dialog.content, PopupMenuBackScope)
        assert dialog.content.content is content


def test_android_budget_month_picker_uses_dropdown_back_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = keyboard_session(ft.PagePlatform.ANDROID)
    monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
    view = FinanceView()
    view.budgets._pick_month(MagicMock())
    dialog = session.page._dialogs.controls[-1]
    assert isinstance(dialog, ft.AlertDialog)
    assert isinstance(dialog.content, PopupMenuBackScope)


def test_escape_closes_only_the_top_dialog_and_waits_for_dismissal() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        page = session.page
        draft = ft.TextField(value="Unfinished parent draft")
        parent_callback = MagicMock()
        parent_cancel = ft.TextButton("Cancel", on_click=parent_callback)
        parent = ft.AlertDialog(modal=True, content=draft, actions=[parent_cancel])
        show_dialog(page, parent)
        dismissed = MagicMock()

        def cancel(event: ft.Event[ft.TextButton]) -> None:
            assert event.control is child_cancel
            page.pop_dialog()

        child_cancel = ft.TextButton("Keep editing", on_click=cancel)
        child = ft.AlertDialog(
            modal=True,
            actions=[child_cancel],
            on_dismiss=dismissed,
        )
        show_dialog(page, child)
        await press(session)
        assert not child.open and parent.open
        assert draft.value == "Unfinished parent draft"
        parent_callback.assert_not_called()
        dismissed.assert_not_called()

        await press(session)
        parent_callback.assert_not_called()
        await session.dispatch_event(child._i, "dismiss", None)
        dismissed.assert_called_once()
        await press(session)
        parent_callback.assert_called_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("disabled_target", ["button", "dialog"])
def test_disabled_cancel_does_not_close_or_fall_through(disabled_target: str) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        parent_callback = MagicMock()
        parent_cancel = ft.TextButton("Parent cancel", on_click=parent_callback)
        show_dialog(session.page, ft.AlertDialog(modal=True, actions=[parent_cancel]))
        callback = MagicMock()
        cancel = ft.TextButton("Cancel", disabled=disabled_target == "button", on_click=callback)
        dialog = ft.AlertDialog(modal=True, disabled=disabled_target == "dialog", actions=[cancel])
        show_dialog(session.page, dialog)
        await press(session)
        callback.assert_not_called()
        parent_callback.assert_not_called()
        assert dialog.open

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["date", "time"])
def test_native_dismissal_does_not_also_cancel_the_parent(kind: str) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        callback = MagicMock()
        cancel = ft.TextButton("Parent cancel", on_click=callback)
        parent = ft.AlertDialog(modal=True, actions=[cancel])
        show_dialog(session.page, parent)
        child = ft.DatePicker() if kind == "date" else ft.TimePicker()
        session.page.show_dialog(child)
        assert session.page.on_keyboard_event is None
        callback.assert_not_called()
        assert child.open and parent.open

    asyncio.run(scenario())


def test_cancel_callback_failures_reach_the_flet_error_boundary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def scenario() -> None:
        session = keyboard_session()

        async def fail(event: ft.Event[ft.TextButton]) -> None:
            raise RuntimeError("intentional cancellation failure")

        show_dialog(
            session.page,
            ft.AlertDialog(modal=True, actions=[ft.TextButton("Cancel", on_click=fail)]),
        )
        await press(session)

    with caplog.at_level(logging.ERROR):
        asyncio.run(scenario())
    assert "intentional cancellation failure" in caplog.text
    assert "Traceback" in caplog.text


async def finance_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Session, FinanceView, Journal]:
    session = keyboard_session()
    session.connection.loop = asyncio.get_running_loop()
    monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
    view = FinanceView()
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
    await journal.load()
    await journal.create_account("Bank", "Bank", "UAH", opened=EPOCH)
    await journal.create_category("Food", "Food", opened=EPOCH)
    view.journal = journal
    view.timezone_name = "UTC"
    return session, view, journal


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.ANDROID])
@pytest.mark.parametrize("width", [599, 600])
@pytest.mark.parametrize("kind", ["transaction", "account", "category", "budget"])
def test_main_editors_adapt_to_width_not_platform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: ft.PagePlatform,
    width: int,
    kind: str,
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = platform
        session.page.width = width
        view._apply_layout(width)
        original = journal.source
        if kind == "transaction":
            view._transaction_dialog(journal)
        elif kind == "account":
            view._create_account(MagicMock())
        elif kind == "category":
            view._create_category(MagicMock())
        else:
            view.budgets._form()
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, EditorDialog) and editor.modal and not editor.scrollable
        if platform == ft.PagePlatform.ANDROID:
            assert isinstance(editor.content, PopupMenuBackScope)
        assert editor.form.scroll == ft.ScrollMode.AUTO
        assert editor.form.height == (float("inf") if width == 599 else None)
        # The transaction editor's body is taller so its Advanced summary stays in view.
        wide_height = 760 if kind == "transaction" else 560
        assert editor.form.max_height == (float("inf") if width == 599 else wide_height)
        assert editor.form.width == (width if width == 599 else EDITOR_WIDTH)
        assert editor.inset_padding == (0 if width == 599 else None)
        assert editor.shape == (ft.RoundedRectangleBorder(radius=0) if width == 599 else None)
        assert len(editor.actions) == 2
        assert journal.source == original

    asyncio.run(scenario())


@pytest.mark.parametrize("kind", ["opening", "stop_budget"])
def test_opening_balance_and_stop_budget_editors_are_wide_in_a_wide_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = 1920
        view._apply_layout(1920)
        if kind == "opening":
            await journal.create_account("Cash", "Cash", "UAH", "100", opened=EPOCH)
            opening = next(t for t in journal.ledger.transactions if t.kind == "opening")
            view._edit_opening_balance(journal, opening)
        else:
            await journal.save_budget(
                "Expenses:Food", date(2026, 1, 1), "monthly", "100", "UAH", journal.source
            )
            view.budgets._form(journal.ledger.budgets[0], new=True, stop=True)
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, EditorDialog)
        assert editor.form.width == EDITOR_WIDTH
        # Fields reach the right edge only in a stretched column.
        assert editor.form.horizontal_alignment == ft.CrossAxisAlignment.STRETCH

    asyncio.run(scenario())


def test_an_editor_dialog_keeps_the_narrow_width_unless_told_otherwise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, _view, _journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = 1920
        form = ft.Column([ft.Text("Body")])
        dialog = EditorDialog(
            "Title",
            form,
            [ft.TextButton("Cancel", on_click=lambda _: None), ft.TextButton("Save")],
            compact=lambda: False,
        )
        session.page.show_dialog(dialog)
        assert form.width == 360

    asyncio.run(scenario())


def test_create_category_is_as_wide_as_the_transaction_editor_and_its_fields_fill_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = 1920
        view._apply_layout(1920)
        view._transaction_dialog(journal)
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, EditorDialog)
        create = transaction_form(editor).category_create
        await session.dispatch_event(create._i, "click", None)
        child = session.page._dialogs.controls[-1]
        assert isinstance(child, ft.AlertDialog) and not isinstance(child, EditorDialog)
        assert child is not editor
        assert isinstance(child.content, ft.KeyboardListener)
        column = child.content.content
        assert isinstance(column, ft.Column)
        assert column.width == editor.form.width == EDITOR_WIDTH

        name = next(c for c in map(field_of, column.controls) if c.data == "quick_category_name")
        assert isinstance(name, ft.TextField)
        name.value = "Продукти"
        await session.dispatch_event(name._i, "change", None)
        row = column.controls[-1]
        assert isinstance(row, ft.Row)
        (alternatives,) = map(field_of, row.controls)
        assert isinstance(alternatives, ft.Dropdown) and alternatives.visible
        assert alternatives.expand is True and alternatives.width is None

    asyncio.run(scenario())


def open_row_category(session: Session, view: FinanceView, journal: Journal) -> ft.AlertDialog:
    """The form of Add subcategory on the Food row."""
    item = next(item for item in journal.ledger.categories if item.id == "Expenses:Food")
    (button,) = view._add_subcategory_actions(item)
    assert isinstance(button, ft.IconButton)
    click(button)
    dialog = session.page._dialogs.controls[-1]
    assert isinstance(dialog, ft.AlertDialog)
    return dialog


def category_form_fields(dialog: ft.AlertDialog) -> tuple[ft.TextField, ft.TextField]:
    """The name and code fields, inside the keyboard or Back wrapper of the form."""
    column = dialog.content
    while not isinstance(column, ft.Column):
        assert isinstance(column, (ft.KeyboardListener, PopupMenuBackScope))
        column = column.content
    fields = {c.data: c for c in map(field_of, column.controls) if isinstance(c, ft.TextField)}
    return fields["quick_category_name"], fields["quick_category_path"]


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.ANDROID])
@pytest.mark.parametrize("opener", ["row", "transaction", "budget"])
def test_category_form_starts_in_the_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, opener: str
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = platform
        session.page.width = 1920
        view._apply_layout(1920)
        if opener == "row":
            open_row_category(session, view, journal)
        else:
            if opener == "transaction":
                view._transaction_dialog(journal)
                parent = session.page._dialogs.controls[-1]
                assert isinstance(parent, ft.AlertDialog)
                button: ft.Control = transaction_form(cast(ft.AlertDialog, parent)).category_create
            else:
                view.budgets._form()
                button = next(
                    control
                    for control in _controls(session.page._dialogs.controls[-1])
                    if control.data == "budget_category_create"
                )
            await session.dispatch_event(button._i, "click", None)
        name, code = category_form_fields(cast(ft.AlertDialog, session.page._dialogs.controls[-1]))
        assert name.autofocus and not code.autofocus

    asyncio.run(scenario())


def test_android_keyboard_done_saves_the_category_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = ft.PagePlatform.ANDROID
        session.page.width = 390
        view._apply_layout(390)
        started, release = asyncio.Event(), asyncio.Event()
        create_category = journal.create_category
        calls = 0

        async def slow(*args: object, **kwargs: object) -> object:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return await create_category(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(journal, "create_category", slow)
        dialog = open_row_category(session, view, journal)
        name, _code = category_form_fields(dialog)
        name.value = "Snacks"
        await session.dispatch_event(name._i, "change", None)
        saving = asyncio.ensure_future(session.dispatch_event(name._i, "submit", None))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            await asyncio.wait_for(session.dispatch_event(name._i, "submit", None), timeout=5)
        finally:
            release.set()
            await saving
        assert calls == 1
        assert not dialog.open
        assert [item.id for item in journal.ledger.categories] == [
            "Expenses:Food",
            "Expenses:Food:Snacks",
        ]

    asyncio.run(scenario())


def test_desktop_enter_saves_the_category_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = 1920
        view._apply_layout(1920)
        dialog = open_row_category(session, view, journal)
        name, _code = category_form_fields(dialog)
        # The keyboard helper owns Enter; a second handler here would save twice.
        assert name.on_submit is None
        name.value = "Snacks"
        await session.dispatch_event(name._i, "change", None)
        await session.dispatch_event(name._i, "focus", None)
        await press(session, "Enter")
        assert not dialog.open
        assert [item.id for item in journal.ledger.categories] == [
            "Expenses:Food",
            "Expenses:Food:Snacks",
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [599, 600])
def test_category_form_of_a_row_is_a_main_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = width
        view._apply_layout(width)
        editor = open_row_category(session, view, journal)
        assert isinstance(editor, EditorDialog)
        assert editor.form.width == (width if width == 599 else EDITOR_WIDTH)
        assert editor.form.height == (float("inf") if width == 599 else None)

    asyncio.run(scenario())


def test_category_editor_other_suggestions_fill_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, _journal = await finance_session(tmp_path, monkeypatch)
        session.page.width = 1920
        view._apply_layout(1920)
        view._create_category(MagicMock())
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, EditorDialog)
        view.category_name.value = "Продукти"
        view._category_attributes_changed(MagicMock())
        alternatives = view.category_suggestion_alternatives
        assert alternatives.visible
        assert alternatives.expand is True and alternatives.width is None
        assert any(
            isinstance(row, ft.Row) and [field_of(c) for c in row.controls] == [alternatives]
            for row in editor.form.controls
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.ANDROID])
@pytest.mark.parametrize("nested", ["category", "editor", "confirmation"])
def test_resize_preserves_main_editor_and_nested_popup_drafts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    platform: ft.PagePlatform,
    nested: str,
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = platform
        session.page.on_resize = view._resized
        view._navigate("accounts")
        original = journal.source
        history = view.screen_history
        view._transaction_dialog(journal)
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, EditorDialog)
        form = transaction_form(editor)
        form.description.value = "Unfinished draft"
        form.amount.value = "17."
        form.when.clock.value = "18:"
        form.advanced.expanded = True
        if nested == "category":
            await session.dispatch_event(form.category_create._i, "click", None)
        else:
            view._edit_dialog(
                "Nested popup",
                [ft.TextField(value="Nested draft")],
                journal,
                AsyncMock(),
                deleting=nested == "confirmation",
            )
        child = session.page._dialogs.controls[-1]
        assert isinstance(child, ft.AlertDialog)
        if platform == ft.PagePlatform.ANDROID and nested == "category":
            assert isinstance(child.content, PopupMenuBackScope)
        child_content = child.content
        assert child.scrollable and child.inset_padding is None

        for width, height in ((1200, 900), (390, 800), (390, 400), (600, 400), (599, 800)):
            session.page.width, session.page.height = width, height
            await session.dispatch_event(
                session.page._i, "resize", {"width": width, "height": height}
            )
            assert session.page._dialogs.controls[-1] is child and child.open
            assert child.content is child_content and child.inset_padding is None
            assert editor.form.height == (float("inf") if width < 600 else None)
            assert editor.open and transaction_form(editor).amount is form.amount
            assert form.description.value == "Unfinished draft"
            assert form.amount.value == "17." and form.when.clock.value == "18:"
            assert form.advanced.expanded

        if platform == ft.PagePlatform.ANDROID:
            root = MagicMock(spec=ft.View)
            await view._system_back(MagicMock(control=root))
            root.confirm_pop.assert_awaited_once_with(False)
        else:
            await press(session)
        assert not child.open and editor.open
        await session.dispatch_event(child._i, "dismiss", None)
        if platform == ft.PagePlatform.ANDROID:
            await view._system_back(MagicMock(control=MagicMock(spec=ft.View)))
        else:
            await press(session)
        assert not editor.open and view.screen_history == history
        assert journal.source == original
        assert (tmp_path / FILENAME).read_text() == original

    asyncio.run(scenario())


def test_top_level_delete_remains_a_small_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        view._edit_dialog(
            "Delete", [ft.Text("Confirm deletion")], journal, AsyncMock(), deleting=True
        )
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog) and not isinstance(dialog, EditorDialog)
        assert dialog.scrollable and dialog.inset_padding is None
        assert isinstance(dialog.content, ft.KeyboardListener)
        assert isinstance(dialog.content.content, ft.Column)
        assert dialog.content.content.height is None
        assert dialog.content.content.width == 360
        await press(session)
        assert not dialog.open

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.ANDROID]
)
@pytest.mark.parametrize("editing", [False, True])
def test_transaction_creation_autofocuses_amount_without_changing_edit_focus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, editing: bool
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = platform
        if editing:
            await journal.add_expense(
                "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
            )
            view._edit_transaction(
                MagicMock(control=ft.IconButton(data=journal.ledger.transactions[-1].id))
            )
        else:
            view._new_transaction(MagicMock())
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog) and dialog.open
        form = transaction_form(dialog)
        assert form.amount.autofocus is not editing
        assert form.description.autofocus is (editing and platform != ft.PagePlatform.ANDROID)
        assert form.amount.value == ("10" if editing else "")
        assert not form.second_amount.autofocus
        assert not form.fee.autofocus
        assert not form.payee.autofocus

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("edit", [False, True])
def test_blocked_delete_escape_cancels_without_opening_or_saving_an_editor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, edit: bool
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
        )
        original = (tmp_path / FILENAME).read_bytes()
        backups = set((tmp_path / "backups").iterdir())
        view._delete_entity(
            MagicMock(
                control=ft.IconButton(
                    data=("category", "Expenses:Food") if category else ("account", "Assets:Bank")
                )
            )
        )
        blocked = session.page._dialogs.controls[-1]
        assert isinstance(blocked, ft.AlertDialog)
        assert_deletion_title(blocked, view.tr("crud_delete_blocked"))
        if edit:
            action = blocked.actions[-1]
            assert isinstance(action, ft.KeyboardListener)
            await session.dispatch_event(action.content._i, "click", None)
            editor = session.page._dialogs.controls[-1]
            assert isinstance(editor, ft.AlertDialog) and editor is not blocked
            assert not blocked.open and editor.open and editor.title == view.tr("crud_edit")
            await press(session)
            assert not editor.open
        else:
            await press(session)
            assert not blocked.open
            assert session.page._dialogs.controls[-1] is blocked
        assert (tmp_path / FILENAME).read_bytes() == original
        assert set((tmp_path / "backups").iterdir()) == backups

    asyncio.run(scenario())


@pytest.mark.parametrize("editing", [False, True])
@pytest.mark.parametrize("nested", ["category", "conflict"])
def test_real_transaction_escape_preserves_parent_draft_without_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, editing: bool, nested: str
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        if editing:
            await journal.add_expense(
                "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
            )
        original = (tmp_path / FILENAME).read_bytes()
        view._transaction_dialog(journal, journal.ledger.transactions[-1] if editing else None)
        parent = session.page._dialogs.controls[-1]
        assert isinstance(parent, ft.AlertDialog)
        form = transaction_form(parent)
        form.description.value = "Unfinished draft"
        form.amount.value = "17."
        form.when.clock.value = "18:"
        if nested == "category":
            await session.dispatch_event(form.category_create._i, "click", None)
        else:
            view._error(ConflictError("crud_stale"), notify=True)
        child = session.page._dialogs.controls[-1]
        assert child is not parent and child.open
        await press(session)
        assert not child.open and parent.open
        assert form.description.value == "Unfinished draft"
        assert form.amount.value == "17."
        assert form.when.clock.value == "18:"
        await session.dispatch_event(child._i, "dismiss", None)
        await press(session)
        assert not parent.open
        assert (tmp_path / FILENAME).read_bytes() == original

    asyncio.run(scenario())


def test_real_edit_dialog_cannot_be_cancelled_during_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        started = asyncio.Event()
        release = asyncio.Event()

        async def save() -> None:
            started.set()
            await release.wait()

        view._edit_dialog("Synthetic form", [ft.TextField()], journal, save)
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog)
        cancel_listener, submit_listener = dialog.actions
        assert isinstance(cancel_listener, ft.KeyboardListener)
        assert isinstance(submit_listener, ft.KeyboardListener)
        cancel, submit = cancel_listener.content, submit_listener.content
        saving = asyncio.ensure_future(session.dispatch_event(submit._i, "click", None))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            assert cancel.disabled
            await press(session)
            assert dialog.open
            assert not saving.done()
        finally:
            release.set()
            await saving
        assert not dialog.open
        assert not cancel.disabled

    asyncio.run(scenario())


@pytest.mark.parametrize("confirm", [False, True])
def test_category_migration_keyboard_gates_acknowledgement_and_retains_nested_drafts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, confirm: bool
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
        )
        original = (tmp_path / FILENAME).read_bytes()
        backups = set((tmp_path / "backups").iterdir())
        view._edit_entity(MagicMock(control=ft.IconButton(data=("category", "Expenses:Food"))))
        editor = session.page._dialogs.controls[-1]
        assert isinstance(editor, ft.AlertDialog)
        assert isinstance(editor.content, ft.KeyboardListener)
        assert isinstance(editor.content.content, ft.Column)
        name = next(
            c for c in map(field_of, editor.content.content.controls) if isinstance(c, ft.TextField)
        )
        name.value = "Unsaved name"
        advanced = next(
            c for c in editor.content.content.controls if isinstance(c, ft.ExpansionTile)
        )
        entry = next(c for c in advanced.controls or [] if isinstance(c, ft.TextButton))
        await session.dispatch_event(entry._i, "click", None)
        target = session.page._dialogs.controls[-1]
        assert isinstance(target, ft.AlertDialog)
        assert isinstance(target.content, ft.KeyboardListener)
        assert isinstance(target.content.content, ft.Column)
        code = next(
            c for c in map(field_of, target.content.content.controls) if isinstance(c, ft.TextField)
        )
        code.value = "Meals"
        await session.dispatch_event(code._i, "focus", None)
        await press(session, "Enter")
        review = session.page._dialogs.controls[-1]
        assert isinstance(review, ft.AlertDialog)
        assert isinstance(review.content, ft.KeyboardListener)
        assert isinstance(review.content.content, ft.Column)
        await press(session, "Enter")
        assert review.open and (tmp_path / FILENAME).read_bytes() == original
        if confirm:
            row = next(c for c in review.content.content.controls if isinstance(c, ft.Row))
            ack = next(c for c in row.controls if isinstance(c, ft.Checkbox))
            ack.value = True
            await session.dispatch_event(ack._i, "change", None)
            await press(session, "Enter")
            assert not review.open and not target.open and not editor.open
            assert "Expenses:Meals" in journal.source and "Expenses:Food" not in journal.source
            assert journal.ledger.categories[0].name == "Food"
            assert len(set((tmp_path / "backups").iterdir()) - backups) == 1
        else:
            await press(session)
            assert not review.open and target.open and editor.open
            await session.dispatch_event(review._i, "dismiss", None)
            assert code.value == "Meals"
            await press(session)
            assert not target.open and editor.open
            await session.dispatch_event(target._i, "dismiss", None)
            assert name.value == "Unsaved name"
            await press(session)
            assert not editor.open
            assert (tmp_path / FILENAME).read_bytes() == original
            assert set((tmp_path / "backups").iterdir()) == backups

    asyncio.run(scenario())


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("key", ["Enter", "Numpad Enter"])
@pytest.mark.parametrize("modal", [False, True])
def test_enter_dispatches_the_primary_button_event(
    asynchronous: bool, key: str, modal: bool
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        cancel_callback = MagicMock()
        callback = AsyncMock() if asynchronous else MagicMock()
        cancel = ft.TextButton("Cancel", on_click=cancel_callback)
        submit = ft.TextButton("Confirm", on_click=callback)
        show_dialog(session.page, ft.AlertDialog(modal=modal, actions=[cancel, submit]))
        await press(session, key)
        callback.assert_called_once()
        if asynchronous:
            callback.assert_awaited_once()
        event = callback.call_args.args[0]
        assert event.control is submit and event.name == "click"
        assert event.page is session.page
        cancel_callback.assert_not_called()

    asyncio.run(scenario())


@pytest.mark.parametrize("editing", [False, True])
def test_transaction_enter_uses_existing_validation_and_preserves_invalid_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, editing: bool
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        if editing:
            await journal.add_expense(
                "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
            )
        original = (tmp_path / FILENAME).read_bytes()
        backups = set((tmp_path / "backups").iterdir())
        view._transaction_dialog(journal, journal.ledger.transactions[-1] if editing else None)
        parent = session.page._dialogs.controls[-1]
        assert isinstance(parent, ft.AlertDialog)
        form = transaction_form(parent)
        form.description.value = "Unfinished draft"
        form.amount.value = "not an amount"
        await session.dispatch_event(form.amount._i, "focus", None)
        await press(session, "Enter")
        error = session.page._dialogs.controls[-1]
        assert error is not parent and error.open and parent.open
        assert form.description.value == "Unfinished draft"
        assert form.amount.value == "not an amount"
        assert (tmp_path / FILENAME).read_bytes() == original
        assert set((tmp_path / "backups").iterdir()) == backups

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS]
)
def test_enter_uses_the_only_close_action(platform: ft.PagePlatform) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        callback = MagicMock()
        show_dialog(
            session.page,
            ft.AlertDialog(modal=True, actions=[ft.TextButton("Keep editing", on_click=callback)]),
        )
        await press(session, "Enter")
        callback.assert_called_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("multiline", [False, True])
@pytest.mark.parametrize("disabled_target", ["button", "dialog", "input", "container", "hidden"])
def test_enter_respects_disabled_and_hidden_actions_or_inputs(
    multiline: bool, disabled_target: str
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        callback = MagicMock()
        field = ft.TextField(multiline=multiline, disabled=disabled_target == "input")
        container = ft.Column([field], disabled=disabled_target == "container")
        submit = ft.TextButton(
            "Save",
            disabled=disabled_target == "button",
            visible=disabled_target != "hidden",
            on_click=callback,
        )
        dialog = ft.AlertDialog(
            modal=True,
            disabled=disabled_target == "dialog",
            content=container,
            actions=[ft.TextButton("Cancel", on_click=MagicMock()), submit],
        )
        show_dialog(session.page, dialog)
        await session.dispatch_event(field._i, "focus", None)
        if multiline:
            await session.dispatch_event(field._i, "submit", None)
        else:
            await press(session, "Enter")
        callback.assert_not_called()
        assert dialog.open

    asyncio.run(scenario())


async def release(session: Session, key: str) -> None:
    dialog = session.page._dialogs.controls[-1]
    assert isinstance(dialog, ft.AlertDialog)
    assert isinstance(dialog.content, ft.KeyboardListener)
    await session.dispatch_event(dialog.content._i, "key_up", {"key": key})


def newline_dialog(session: Session) -> tuple[NewlineTextField, ft.TextField, MagicMock, MagicMock]:
    save, cancel = MagicMock(), MagicMock()
    text = NewlineTextField(multiline=True)
    other = ft.TextField(multiline=True)
    dialog = ft.AlertDialog(
        modal=True,
        content=ft.Column([text, other]),
        actions=[ft.TextButton("Cancel", on_click=cancel), ft.TextButton("Save", on_click=save)],
    )
    show_dialog(session.page, dialog)
    return text, other, save, cancel


def test_enter_in_a_newline_input_does_not_submit_but_escape_cancels() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        text, _other, save, cancel = newline_dialog(session)
        assert text.multiline and not text.shift_enter and text.on_submit is None
        await session.dispatch_event(text._i, "focus", None)
        await press(session, "Enter")
        save.assert_not_called()
        await press(session, "Escape")
        cancel.assert_called_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["Control Left", "Control Right", "Meta Left", "Meta Right"])
def test_a_modifier_with_enter_submits_a_newline_input_once(key: str) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        text, _other, save, _cancel = newline_dialog(session)
        await session.dispatch_event(text._i, "focus", None)
        await press(session, key)
        await press(session, "Enter")
        save.assert_called_once()
        await release(session, key)
        await press(session, "Enter")
        save.assert_called_once()

    asyncio.run(scenario())


def test_a_modifier_is_forgotten_when_the_input_loses_focus() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        text, _other, save, _cancel = newline_dialog(session)
        await session.dispatch_event(text._i, "focus", None)
        await press(session, "Control Left")
        await session.dispatch_event(text._i, "blur", None)
        await session.dispatch_event(text._i, "focus", None)
        await press(session, "Enter")
        save.assert_not_called()

    asyncio.run(scenario())


def test_ordinary_multiline_inputs_keep_enter_as_submit() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        _text, other, save, _cancel = newline_dialog(session)
        assert other.shift_enter and other.on_submit is not None
        await session.dispatch_event(other._i, "focus", None)
        await press(session, "Control Left")
        await press(session, "Enter")
        save.assert_not_called()  # a modifier changes nothing for them
        await session.dispatch_event(other._i, "submit", None)
        save.assert_called_once()

    asyncio.run(scenario())


def test_a_dropdown_chosen_for_focus_keeps_it_over_the_first_input() -> None:
    session = keyboard_session()
    first, other = ft.TextField(), ft.Dropdown(autofocus=True)
    dialog = ft.AlertDialog(
        modal=True,
        content=ft.Column([first, other]),
        actions=[
            ft.TextButton("Cancel", on_click=MagicMock()),
            ft.TextButton("Save", on_click=MagicMock()),
        ],
    )
    show_dialog(session.page, dialog)
    assert not first.autofocus and other.autofocus


@pytest.mark.parametrize("multiline", [False, True])
def test_enter_submits_once_from_nested_inputs_and_keeps_native_controls(
    multiline: bool,
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        callback = MagicMock()
        original_focus, original_blur = AsyncMock(), MagicMock()
        field = ft.TextField(multiline=multiline, on_focus=original_focus, on_blur=original_blur)
        dialog = ft.AlertDialog(
            modal=True,
            content=ft.Container(ft.Column([ft.Row([field])])),
            actions=[
                ft.TextButton("Cancel", on_click=MagicMock()),
                ft.TextButton("Save", on_click=callback),
            ],
        )
        show_dialog(session.page, dialog)
        assert field.autofocus
        assert field.shift_enter is multiline
        await session.dispatch_event(field._i, "focus", None)
        original_focus.assert_awaited_once()
        await press(session, "Enter")
        if multiline:
            callback.assert_not_called()
            await session.dispatch_event(field._i, "submit", None)
        callback.assert_called_once()
        await session.dispatch_event(field._i, "blur", None)
        original_blur.assert_called_once()
        callback.reset_mock()
        await press(session, "Enter")
        callback.assert_not_called()
        for action in dialog.actions:
            assert isinstance(action, ft.KeyboardListener)
            await session.dispatch_event(action._i, "key_down", {"key": "Enter"})
        callback.assert_not_called()

    asyncio.run(scenario())


def test_enter_does_not_submit_a_parent_or_closed_dialog() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        parent_callback = MagicMock()
        parent = ft.AlertDialog(
            modal=True,
            actions=[
                ft.TextButton("Cancel", on_click=MagicMock()),
                ft.TextButton("Save", on_click=parent_callback),
            ],
        )
        show_dialog(session.page, parent)
        child_callback = MagicMock(side_effect=lambda _: session.page.pop_dialog())
        child = ft.AlertDialog(
            modal=True, actions=[ft.TextButton("Close", on_click=child_callback)]
        )
        show_dialog(session.page, child)
        assert isinstance(parent.content, ft.KeyboardListener)
        await session.dispatch_event(parent.content._i, "key_down", {"key": "Enter"})
        parent_callback.assert_not_called()
        await press(session, "Enter")
        assert not child.open and parent.open
        child_callback.assert_called_once()
        await press(session, "Enter")
        child_callback.assert_called_once()
        parent_callback.assert_not_called()
        await session.dispatch_event(child._i, "dismiss", None)
        await press(session, "Enter")
        parent_callback.assert_called_once()

    asyncio.run(scenario())


@pytest.mark.parametrize("editing", [False, True])
@pytest.mark.parametrize("focus", ["amount", "description"])
def test_transaction_enter_saves_through_the_existing_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, editing: bool, focus: str
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        if editing:
            await journal.add_expense(
                "Assets:Bank", "Expenses:Food", "10", "", "2026-10-18", "Synthetic"
            )
        view._transaction_dialog(journal, journal.ledger.transactions[-1] if editing else None)
        parent = session.page._dialogs.controls[-1]
        assert isinstance(parent, ft.AlertDialog)
        form = transaction_form(parent)
        form.account.value, form.category.value = "Assets:Bank", "Expenses:Food"
        form.description.value = "Submitted description"
        form.amount.value = "17"
        form.when.occurred.value = date_input(date(2026, 10, 18), view.language)
        form.when.clock.value = "12:30"
        field = form.amount if focus == "amount" else form.description
        await session.dispatch_event(field._i, "focus", None)
        if focus == "description":
            await session.dispatch_event(field._i, "submit", None)
        else:
            await press(session, "Enter")
        assert not parent.open
        assert len(journal.ledger.transactions) == 1
        assert journal.ledger.transactions[0].narration == "Submitted description"
        assert journal.ledger.transactions[0].postings[0].amount == Decimal("17")

    asyncio.run(scenario())


def test_enter_and_escape_cannot_repeat_an_inflight_keyboard_submit() -> None:
    async def scenario() -> None:
        session = keyboard_session()
        started, release = asyncio.Event(), asyncio.Event()
        cancel_callback = MagicMock()
        calls = 0

        async def submit(event: ft.Event[ft.TextButton]) -> None:
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            session.page.pop_dialog()

        show_dialog(
            session.page,
            ft.AlertDialog(
                modal=True,
                actions=[
                    ft.TextButton("Cancel", on_click=cancel_callback),
                    ft.TextButton("Save", on_click=submit),
                ],
            ),
        )
        saving = asyncio.create_task(press(session, "Enter"))
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            await press(session, "Enter")
            await press(session, "Escape")
            assert calls == 1
            cancel_callback.assert_not_called()
        finally:
            release.set()
            await saving

    asyncio.run(scenario())


def test_enter_rejects_a_stale_transaction_without_rebasing_the_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        view._transaction_dialog(journal)
        parent = session.page._dialogs.controls[-1]
        assert isinstance(parent, ft.AlertDialog)
        form = transaction_form(parent)
        form.account.value, form.category.value = "Assets:Bank", "Expenses:Food"
        form.description.value, form.amount.value = "Retained draft", "17"
        external = journal.source + "; external synthetic edit\n"
        (tmp_path / FILENAME).write_text(external)
        await session.dispatch_event(form.description._i, "submit", None)
        assert parent.open
        assert session.page._dialogs.controls[-1] is not parent
        assert form.description.value == "Retained draft" and form.amount.value == "17"
        assert (tmp_path / FILENAME).read_text() == external

    asyncio.run(scenario())


def test_report_month_enter_keeps_invalid_year_and_selects_valid_year(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        refresh = AsyncMock()
        monkeypatch.setattr(view.budgets, "_refresh_filters", refresh)
        view.budgets._pick_month(MagicMock())
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, ft.AlertDialog)
        assert isinstance(dialog.content, ft.KeyboardListener)
        assert isinstance(dialog.content.content, ft.Column)
        month, year, error = map(field_of, dialog.content.content.controls)
        assert isinstance(month, ft.Dropdown)
        assert isinstance(year, ft.TextField)
        assert isinstance(error, ft.Text)
        original = (tmp_path / FILENAME).read_bytes()
        year.value = "invalid"
        await session.dispatch_event(year._i, "focus", None)
        await press(session, "Enter")
        assert dialog.open and error.visible and year.value == "invalid"
        refresh.assert_not_called()
        year.value, month.value = "2027", "2"
        await press(session, "Enter")
        assert not dialog.open
        assert view.budgets.month == date(2027, 2, 1)
        refresh.assert_awaited_once()
        assert (tmp_path / FILENAME).read_bytes() == original

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS])
@pytest.mark.parametrize("key", ["Escape", "Enter", "Numpad Enter"])
def test_notification_discard_keys_never_discard(platform: ft.PagePlatform, key: str) -> None:
    async def scenario() -> None:
        session = keyboard_session(platform)
        item = QueueItem(
            1,
            "bank.app",
            "key",
            100,
            100_000,
            101,
            "pending",
            None,
            None,
            None,
            None,
            False,
            None,
            "v1",
            "",
            "",
            False,
        )
        review, discard = MagicMock(), MagicMock()
        view = NotificationDiscardDialog(
            session.page,
            lambda name, **values: name,
            item,
            ["Category: required"],
            on_review=review,
            on_discard=discard,
        )
        dialog = view.open()
        session.page.update()

        await press(session, key)

        assert not dialog.open
        discard.assert_not_called()
        if key == "Escape":
            review.assert_not_called()
        else:
            review.assert_called_once_with(item)

    asyncio.run(scenario())


def test_ctrl_enter_adds_the_pasted_text_and_enter_only_starts_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.infrastructure.engines import new_engine_status, reader_factory
    from app.ui.transaction_source import TRANSACTION_SOURCE_KEY

    if new_engine_status() != "available":
        pytest.skip("needs the new accounting engine")
    head = (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"
        "2026-01-01 open Equity:Opening-Balances\n"
    )
    text = '2026-02-01 * "Pasted"\n  Expenses:Food  2.00 EUR\n  Assets:Cash  -2.00 EUR'

    async def scenario() -> None:
        (tmp_path / FILENAME).write_text(head, newline="")
        session = keyboard_session()
        session.connection.loop = asyncio.get_running_loop()
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        view = FinanceView()
        journal = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: date(2026, 6, 1),
            reader=reader_factory(True),
        )
        await journal.load()
        view.journal, view.timezone_name = journal, "UTC"
        view.show_codes = view.new_engine_enabled = True
        view._transaction_dialog(journal)
        dialog = session.page._dialogs.controls[-1]
        assert isinstance(dialog, EditorDialog)
        controls: list[ft.Control] = []

        def collect(control: ft.Control) -> None:
            controls.append(control)
            for name in ("content", "controls"):
                inner = getattr(control, name, None)
                for child in inner if isinstance(inner, list) else [inner] if inner else []:
                    if isinstance(child, ft.Control):
                        collect(child)

        collect(dialog.form)
        switch = next(c for c in controls if isinstance(c, ft.SegmentedButton))
        field = next(c for c in controls if c.key == TRANSACTION_SOURCE_KEY)
        assert isinstance(field, NewlineTextField)
        switch.selected = {"source"}
        assert switch.on_change is not None
        cast(Callable[[object], object], switch.on_change)(MagicMock())
        field.value = text
        await session.dispatch_event(field._i, "focus", None)

        await press(session, "Enter")
        assert journal.source == head

        await press(session, "Control Left")
        await press(session, "Enter")
        assert journal.source == head + "\n" + text + "\n"
        assert (tmp_path / FILENAME).read_text() == journal.source

    asyncio.run(scenario())
