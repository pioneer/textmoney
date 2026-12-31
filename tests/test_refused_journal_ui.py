"""The view that stands in for every data screen while the open journal is refused."""

import asyncio
import logging
from dataclasses import fields
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.controls.device_info import DeviceInfo
from form_controls import click_async

from app.domain.journals import decode_journals
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME
from app.localization import translate
from app.ui import finance
from app.ui.finance import DATA_SCREENS, JOURNALS_KEY, FinanceView

GOOD = (
    "1970-01-01 open Assets:Zebrawood EUR\n"
    "1970-01-01 open Expenses:Quokka\n"
    '2026-01-02 * "Narwhal"\n'
    "  Assets:Zebrawood  -4321.09 EUR\n"
    "  Expenses:Quokka    4321.09 EUR\n"
)
NAMES = ("Zebrawood", "Quokka", "Narwhal", "4,321.09", "4321.09")
BROKEN = '1970-01-01 open Assets:Cash EUR\n; synthetic comment\nplugin "synthetic"\n'
REASON = "Unsupported accounting semantics; use the official engine."


class App:
    """A mounted finance view over real folders and preferences, with a mock page."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
        page = MagicMock(spec=ft.Page)
        page.width = 390
        page.platform = ft.PagePlatform.LINUX
        page.web = False
        page._dialogs = MagicMock(controls=[])
        page.locale_configuration = ft.LocaleConfiguration()
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en")])
        )
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        self.page = page
        self.good = tmp_path / "good"
        self.broken = tmp_path / "broken"
        for folder, text in ((self.good, GOOD), (self.broken, BROKEN)):
            folder.mkdir()
            (folder / FILENAME).write_text(text, encoding="utf-8")
        self.view = self.new_view()

    def new_view(self) -> FinanceView:
        view = FinanceView()
        view._sync_system_zone = AsyncMock()
        view.preferences = DesktopPreferences()
        view.startup_complete = True
        view._apply_layout(390)
        return view

    async def open(self, folder: Path) -> None:
        self.view._pick_folder = AsyncMock(return_value=str(folder))
        await self.view._open_action(self.view._new_journal)

    async def reload(self) -> None:
        await click_async(self.view.reload_button)

    def fix(self, folder: Path) -> None:
        (folder / FILENAME).write_text("1970-01-01 open Assets:Cash EUR\n", encoding="utf-8")

    def break_(self, folder: Path) -> None:
        (folder / FILENAME).write_text(BROKEN, encoding="utf-8")

    @property
    def frame(self) -> ft.Control:
        return self.view.body.controls[-1]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> App:
    return App(tmp_path, monkeypatch)


def texts(*roots: ft.Control) -> str:
    """Every string anywhere in the control trees."""
    found: list[str] = []
    stack: list[Any] = list(roots)
    seen: set[int] = set()
    while stack:
        control = stack.pop()
        if id(control) in seen:
            continue
        seen.add(id(control))
        for field in fields(control):
            if field.name.startswith("_") or field.name in {"data", "parent"}:
                continue
            value = getattr(control, field.name, None)
            items = value if isinstance(value, (list, tuple)) else [value]
            for item in items:
                if isinstance(item, str):
                    found.append(item)
                elif isinstance(item, (ft.BaseControl, ft.TextSpan)):
                    stack.append(item)
    return "\n".join(found)


def assert_refused(view: FinanceView) -> None:
    assert view.screen_host.content is view.refused_view
    assert view.page.floating_action_button is None
    assert not view.header_actions.visible
    assert not view.message_status.visible


def test_choosing_a_refused_folder_shows_the_view_on_every_data_screen(app: App) -> None:
    async def scenario() -> None:
        await app.open(app.good)
        view = app.view
        assert "Zebrawood" in texts(view)
        view._navigate("settings")
        app.page.show_dialog.reset_mock()

        await app.open(app.broken)

        assert view.current_screen == "home"
        app.page.show_dialog.assert_not_called()
        for screen in sorted(DATA_SCREENS):
            view._navigate(screen)
            assert_refused(view)
            tree = texts(view)
            assert not [name for name in NAMES if name in tree], screen
            assert translate("en", "refused_title") in tree
            assert f"Line 3: {REASON}" in tree
        saved = decode_journals(await DesktopPreferences().get(JOURNALS_KEY))
        assert saved.journals[0].location == str(app.broken)
        assert (app.broken / FILENAME).read_text(encoding="utf-8") == BROKEN

    asyncio.run(scenario())


def test_restart_shows_the_view_again(app: App, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        await app.open(app.broken)
        restarted = FinanceView()
        restarted._sync_system_zone = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        app.page.show_dialog.reset_mock()
        with pytest.raises(asyncio.CancelledError):
            await restarted._lifecycle()
        assert restarted.current_screen == "home"
        assert_refused(restarted)
        app.page.show_dialog.assert_not_called()

    asyncio.run(scenario())


def test_settings_language_and_theme_keep_working(app: App) -> None:
    async def scenario() -> None:
        await app.open(app.broken)
        view = app.view
        view._navigate("settings")
        assert view.screen_host.content is view.settings_screen
        assert view.message_status.visible
        assert REASON in (view.message.value or "")
        view.language = "de"
        view._apply_theme("dark")
        view._refresh_labels()
        view._navigate("home")
        assert view.refused_view.heading.value == translate("de", "refused_title")
        assert view.refused_view.lines.marked_reason.value == translate(
            "de", "refused_reason", line=3, reason=REASON
        )

    asyncio.run(scenario())


def test_reload_from_settings_into_a_refusal_goes_to_main_without_a_dialog(app: App) -> None:
    async def scenario() -> None:
        await app.open(app.good)
        view = app.view
        view._navigate("settings")
        app.break_(app.good)
        app.page.show_dialog.reset_mock()

        await app.reload()

        assert view.current_screen == "home"
        assert_refused(view)
        app.page.show_dialog.assert_not_called()

        # Another action, such as the batch form's reload, keeps its dialog.
        await view._action(view._require_journal().load)
        app.page.show_dialog.assert_called_once()

    asyncio.run(scenario())


def test_correcting_the_file_finishes_opening_the_folder_exactly_once(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        seeds: list[tuple[str, ...]] = []
        load_shared = view._load_shared_defaults

        async def spy_shared(*args: Any, **kwargs: Any) -> None:
            if kwargs.get("seed"):
                seeds.append(kwargs["reset"])
            await load_shared(*args, **kwargs)

        view._load_shared_defaults = spy_shared
        view._load_icons = AsyncMock()
        view._attach_notification_sharing = MagicMock()
        view._sync_notification_sharing = AsyncMock()
        await app.open(app.broken)
        view._navigate("budgets")
        view._attach_notification_sharing.assert_not_called()
        assert not seeds
        frame = app.frame

        app.fix(app.broken)
        await click_async(view.refused_view.reload_button)

        assert view.current_screen == "budgets"
        assert view.screen_host.content is view.budgets_screen
        assert app.frame is not frame
        assert view.page.floating_action_button is None and not view.bottom_add.disabled
        assert view.refused_view.refusal is None
        await app.reload()
        assert len(seeds) == 1
        view._attach_notification_sharing.assert_called_once_with()
        view._load_icons.assert_awaited()

    asyncio.run(scenario())


def test_the_setup_assistants_reload_finishes_opening_too(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        view._attach_notification_sharing = MagicMock()
        await app.open(app.broken)
        app.fix(app.broken)

        await view.setup_reload()

        view._attach_notification_sharing.assert_called_once_with()

    asyncio.run(scenario())


def test_polling_into_a_refusal_and_reloading_out_of_it_makes_fresh_frames(app: App) -> None:
    async def scenario() -> None:
        await app.open(app.good)
        view = app.view
        view._navigate("accounts")
        frame = app.frame
        app.break_(app.good)

        with pytest.raises(Exception) as raised:
            await view._poll_journal()
        view._set_error(raised.value)
        view._refresh()

        assert view.current_screen == "accounts"
        assert_refused(view)
        assert app.frame is not frame
        refused_frame = app.frame

        app.fix(app.good)
        await app.reload()

        assert view.screen_host.content is view.accounts_screen
        assert app.frame is not refused_frame

    asyncio.run(scenario())


def test_the_import_list_gives_way_and_comes_back(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        await app.open(app.broken)
        inbox = MagicMock(busy=False, working=False, control=ft.Column())
        inbox.pending_count.return_value = 0
        inbox.check_status.return_value = "synthetic"
        view.notification_supported = view.notification_opted_in = True
        view.notification_inbox = inbox
        view._navigate("transactions")
        view.notification_inbox_open = True
        view._refresh()

        assert_refused(view)
        inbox.render.assert_not_called()
        assert view.screen_header.visible

        app.fix(app.broken)
        view._sync_notification_sharing = AsyncMock()
        view._attach_notification_sharing = MagicMock()
        await app.reload()

        assert view.screen_host.content is view.transactions_screen
        assert view.transactions_screen.controls == [inbox.control]

    asyncio.run(scenario())


def test_journal_text_and_reasons_stay_out_of_the_log(
    app: App, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        with caplog.at_level(logging.DEBUG):
            await app.open(app.broken)
            await app.reload()
        assert REASON not in caplog.text
        assert "synthetic comment" not in caplog.text
        assert "Assets:Cash" not in caplog.text

    asyncio.run(scenario())


def test_a_reason_without_a_line_is_shown_above_the_text(app: App) -> None:
    async def scenario() -> None:
        (app.broken / FILENAME).write_text(
            '2026-01-01 custom "fava-option" "fiscal-year-end" "13-99"\n', encoding="utf-8"
        )
        await app.open(app.broken)
        refused = app.view.refused_view
        assert refused.unknown.visible
        assert refused.unknown_line.value == translate("en", "refused_no_line")
        assert refused.unknown_reason.value == translate("en", "budget_settings_error")
        assert refused.lines.marked_reason.value == ""
        assert refused.lines.line_count.value == "Lines 1–1 of 1"

    asyncio.run(scenario())


def test_expanded_lines_survive_changing_screens(app: App) -> None:
    async def scenario() -> None:
        text = "1970-01-01 open Assets:Cash EUR\n" + "\n" * 900 + 'plugin "synthetic"\n'
        (app.broken / FILENAME).write_text(text, encoding="utf-8")
        await app.open(app.broken)
        lines = app.view.refused_view.lines
        lines._show_earlier()
        count = len(lines.line_controls.controls)

        app.view._navigate("reports")
        app.view._navigate("home")

        assert len(lines.line_controls.controls) == count

    asyncio.run(scenario())


def engine_hint(language: str) -> str:
    place = " → ".join(
        translate(language, key)
        for key in ("nav_settings", "beancount_section", "new_engine_setting")
    )
    return translate(language, "refused_engine_hint", setting=place)


async def switch_engine(view: FinanceView, value: bool) -> None:
    view.new_engine_toggle.value = value
    await view._new_engine_changed(MagicMock(control=view.new_engine_toggle))


def test_the_view_names_the_engine_switch_only_while_the_new_engine_reads(app: App) -> None:
    async def scenario() -> None:
        view = app.view
        await app.open(app.broken)
        hint = view.refused_view.engine_hint
        # Plain text, so there is nothing to tap.
        assert isinstance(hint, ft.Text) and hint in view.refused_view.controls
        assert hint.visible and hint.value == engine_hint("en")

        view._navigate("settings")
        await switch_engine(view, False)
        view._navigate("home")
        assert_refused(view)
        assert not hint.visible and not hint.value

        view._navigate("settings")
        await switch_engine(view, True)
        view._navigate("home")
        assert hint.visible and hint.value == engine_hint("en")

        await view._apply_language("uk")
        assert_refused(view)
        assert hint.value == engine_hint("uk") != engine_hint("en")

    asyncio.run(scenario())


def test_without_the_new_engine_the_view_does_not_name_the_switch(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(finance, "new_engine_status", lambda: "missing")
        app.view = app.new_view()

        await app.open(app.broken)

        assert_refused(app.view)
        assert not app.view.refused_view.engine_hint.visible

    asyncio.run(scenario())
