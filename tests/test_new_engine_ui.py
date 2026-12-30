"""The new accounting engine, used by default, and the Settings → Beancount switch back."""

import asyncio
import importlib
import logging
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from test_refused_journal_ui import App, assert_refused, texts

from app.infrastructure.engines import new_engine_status
from app.infrastructure.ledgermill_journal import LedgermillReader
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.localization import translate
from app.ui import finance
from app.ui.finance import NEW_ENGINE_KEY, FinanceView


@pytest.fixture
def app(tmp_path, monkeypatch: pytest.MonkeyPatch) -> App:
    return App(tmp_path, monkeypatch)


async def switch(view: FinanceView, value: bool) -> None:
    view.new_engine_toggle.value = value
    await view._new_engine_changed(MagicMock(control=view.new_engine_toggle))


async def restart(app: App, monkeypatch: pytest.MonkeyPatch) -> FinanceView:
    view = FinanceView()
    view._sync_system_zone = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
    return view


def reader(view: FinanceView) -> object:
    journal: Journal = view._require_journal()
    return journal._reader


def test_the_new_engine_is_used_until_turned_off_and_the_choice_is_remembered(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view = app.view
        await app.open(app.good)
        assert view.new_engine_toggle.value
        assert isinstance(reader(view), LedgermillReader)
        ledger = view._require_journal().ledger
        view._navigate("settings")
        tree = texts(view)
        assert translate("en", "new_engine_setting") in tree
        assert translate("en", "new_engine_help") in tree

        await switch(view, False)

        assert not isinstance(reader(view), LedgermillReader)
        # The same ledger, so whatever refers to a transaction still does.
        assert view._require_journal().ledger == ledger
        assert view.current_screen == "settings"
        assert await DesktopPreferences().get(NEW_ENGINE_KEY) == "off"

        restarted = await restart(app, monkeypatch)
        assert not restarted.new_engine_toggle.value
        assert not restarted.new_engine_toggle.disabled
        assert not isinstance(reader(restarted), LedgermillReader)
        assert restarted._require_journal().ledger == ledger

        await switch(restarted, True)
        assert isinstance(reader(restarted), LedgermillReader)
        assert await DesktopPreferences().get(NEW_ENGINE_KEY) == "on"

        again = await restart(app, monkeypatch)
        assert again.new_engine_toggle.value
        assert isinstance(reader(again), LedgermillReader)

    asyncio.run(scenario())


def test_the_choice_saved_while_the_engine_was_optional_is_left_alone(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        old_key = "textmoney.new-engine.v1"
        await DesktopPreferences().set(old_key, "off")
        await DesktopPreferences().set(finance.FOLDER_KEY, str(app.good))

        view = await restart(app, monkeypatch)

        assert view.new_engine_toggle.value
        assert isinstance(reader(view), LedgermillReader)
        assert await DesktopPreferences().get(old_key) == "off"
        assert await DesktopPreferences().get(NEW_ENGINE_KEY) is None

    asyncio.run(scenario())


@pytest.mark.parametrize("show_beancount_features", [False, True])
def test_the_switch_stays_visible_whatever_the_beancount_switch_says(
    app: App, show_beancount_features: bool
) -> None:
    async def scenario() -> None:
        view = app.view
        await app.open(app.good)
        view.show_codes = show_beancount_features
        view._refresh_labels()

        sections = [
            control.content
            for control in view.settings_screen.controls
            if isinstance(control, ft.Container) and isinstance(control.content, ft.Column)
        ]
        beancount = next(
            column
            for column in sections
            if any(
                isinstance(item, ft.MergeSemantics) and item.content is view.new_engine_toggle_tile
                for item in column.controls
            )
        )
        heading = beancount.controls[0]
        assert isinstance(heading, ft.Text) and heading.value == view.tr("beancount_section")
        assert not view.new_engine_toggle_tile.disabled
        assert not view.new_engine_toggle.disabled

    asyncio.run(scenario())


def test_the_switch_works_before_a_folder_is_chosen(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        await switch(view, False)
        assert view.journal is None

        await app.open(app.good)

        assert not isinstance(reader(view), LedgermillReader)

    asyncio.run(scenario())


def test_a_setting_that_cannot_be_saved_changes_nothing(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        await app.open(app.good)
        assert view.preferences is not None
        view.preferences.set = AsyncMock(return_value=False)

        await switch(view, False)

        assert view.new_engine_toggle.value and view.new_engine_enabled
        assert isinstance(reader(view), LedgermillReader)
        assert translate("en", "new_engine_setting_failed") in (view.message.value or "")

    asyncio.run(scenario())


def test_a_journal_only_the_new_engine_refuses_stays_closed_and_unchanged(
    app: App, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        path = app.good / FILENAME
        path.write_text(path.read_text(encoding="utf-8") + "*\n", encoding="utf-8")
        before = path.read_bytes()
        view = app.view

        with caplog.at_level(logging.DEBUG):
            await app.open(app.good)

        assert view.new_engine_toggle.value and not view.new_engine_toggle.disabled
        assert "Line 6, column 1" in (view.message.value or "")
        view._navigate("home")
        assert_refused(view)
        assert path.read_bytes() == before
        assert "Zebrawood" not in caplog.text and "Narwhal" not in caplog.text

        view._navigate("settings")
        app.page.show_dialog.reset_mock()
        await switch(view, False)
        assert view.current_screen == "settings"
        app.page.show_dialog.assert_not_called()
        view._navigate("home")
        assert view.screen_host.content is not view.refused_view
        assert "Zebrawood" in texts(view)
        assert path.read_bytes() == before

    asyncio.run(scenario())


def test_an_invalid_saved_setting_is_reported(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        await DesktopPreferences().set(NEW_ENGINE_KEY, "maybe")

        view = await restart(app, monkeypatch)

        assert translate("en", "new_engine_setting_invalid") in (view.message.value or "")
        assert view.new_engine_toggle.value

    asyncio.run(scenario())


def test_an_earlier_invalid_setting_leaves_one_reader_for_everything(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        await DesktopPreferences().set(finance.HOME_BUDGETS_KEY, "maybe")

        app.view = await restart(app, monkeypatch)
        await app.open(app.good)

        assert isinstance(reader(app.view), LedgermillReader)
        snapshot_reader = app.view.journal_snapshots._reader_factory(app.view._today)
        assert isinstance(snapshot_reader, LedgermillReader)

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["missing", "broken"])
def test_without_a_working_engine_the_switch_is_off_and_cannot_be_used(
    app: App, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    async def scenario() -> None:
        await DesktopPreferences().set(NEW_ENGINE_KEY, "on")
        await DesktopPreferences().set(finance.FOLDER_KEY, str(app.good))
        monkeypatch.setattr(finance, "new_engine_status", lambda: status)

        view = await restart(app, monkeypatch)

        assert not isinstance(reader(view), LedgermillReader)
        assert view._require_journal().ready
        assert not view.new_engine_toggle.value
        assert view.new_engine_toggle.disabled and view.new_engine_toggle_tile.disabled
        assert view.new_engine_help.value == translate("en", f"new_engine_{status}")
        # Another action does not enable it.
        await view._action(view._require_journal().load)
        assert view.new_engine_toggle.disabled
        # The saved choice waits for a build where the engine works.
        assert await DesktopPreferences().get(NEW_ENGINE_KEY) == "on"

    asyncio.run(scenario())


def test_a_view_that_read_no_setting_does_not_use_a_missing_engine(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(finance, "new_engine_status", lambda: "missing")

        app.view = app.new_view()
        await app.open(app.good)

        assert not isinstance(reader(app.view), LedgermillReader)
        assert app.view._require_journal().ready
        assert not app.view.new_engine_toggle.value

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ModuleNotFoundError("absent", name="textmoney_engine"), "missing"),
        (ModuleNotFoundError("absent", name="textmoney_engine._native"), "broken"),
        (ImportError("synthetic load failure"), "broken"),
        (None, "available"),
    ],
)
def test_the_engine_status_tells_a_missing_engine_from_a_broken_one(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None, status: str
) -> None:
    def load(name: str) -> None:
        if error is not None:
            raise error

    monkeypatch.setattr(importlib, "import_module", load)

    assert new_engine_status.__wrapped__() == status
