import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.controls.device_info import DeviceInfo
from form_controls import field_of

import app.ui.finance as finance
from app.infrastructure.preferences import DesktopPreferences
from app.ui.finance import COLOR_THEME_KEY, THEME_KEY, FinanceView
from app.ui.palettes import PALETTES
from app.ui.theme import dark_theme, light_theme


def setup_view(monkeypatch: pytest.MonkeyPatch) -> tuple[FinanceView, MagicMock]:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    page.platform = ft.PagePlatform.ANDROID
    page.web = False
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.startup_complete = True
    return view, page


def seed_of(theme: ft.Theme) -> object:
    return theme.color_scheme_seed


def test_settings_lists_every_theme_with_mint_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    view, _page = setup_view(monkeypatch)
    choice = view.color_theme_choice
    assert [option.key for option in choice.options] == list(PALETTES)
    assert choice.value == view.color_theme == "mint"
    assert choice.label == view.tr("color_theme")
    view.language = "uk"
    view._refresh_labels()
    assert [option.text for option in choice.options][:2] == ["М'ята", "Бірюза"]


def test_choice_recolors_both_appearances_and_is_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        preferences = DesktopPreferences(tmp_path / "preferences.json")
        view.preferences = preferences
        await preferences.set(THEME_KEY, "dark")
        screens = view.settings_screen.controls[:]
        page.theme_mode = ft.ThemeMode.DARK
        view.color_theme_choice.value = "berry"
        await view._color_theme_changed(MagicMock(control=view.color_theme_choice))
        assert view.color_theme == "berry"
        assert seed_of(page.theme) == PALETTES["berry"][0].primary
        assert seed_of(page.dark_theme) == PALETTES["berry"][1].primary
        assert await preferences.get(COLOR_THEME_KEY) == "berry"
        # Appearance is a separate setting, and no screen is rebuilt.
        assert page.theme_mode == ft.ThemeMode.DARK
        assert await preferences.get(THEME_KEY) == "dark"
        assert view.settings_screen.controls == screens
        assert view.error_message is None

    asyncio.run(scenario())


def test_unknown_choice_changes_and_saves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, _page = setup_view(monkeypatch)
        view.preferences = MagicMock(set=AsyncMock())
        await view._color_theme_changed(MagicMock(control=MagicMock(value="neon")))
        assert view.color_theme == "mint"
        view.preferences.set.assert_not_awaited()

    asyncio.run(scenario())


def test_failed_save_reports_the_error_and_keeps_the_look(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        view.preferences = MagicMock(set=AsyncMock(return_value=False))
        await view._color_theme_changed(MagicMock(control=MagicMock(value="teal")))
        assert view.color_theme == "teal"
        assert seed_of(page.theme) == PALETTES["teal"][0].primary
        assert view.message.value == view.tr("error_color_theme_save")
        assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "saved,expected", [(None, "mint"), ("neon", "mint"), ("grey", "grey"), ("violet", "violet")]
)
def test_startup_restores_the_saved_theme(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    saved: str | None,
    expected: str,
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        preferences = DesktopPreferences(tmp_path / "preferences.json")
        monkeypatch.setattr(finance, "DesktopPreferences", lambda: preferences)
        page.platform = ft.PagePlatform.LINUX
        page.theme, page.dark_theme = light_theme(), dark_theme()
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en")])
        )
        if saved:
            await preferences.set(COLOR_THEME_KEY, saved)
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        with caplog.at_level(logging.CRITICAL), pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        assert view.color_theme == view.color_theme_choice.value == expected
        assert field_of(view.color_theme_choice) is view.color_theme_choice
        assert seed_of(page.theme) == PALETTES[expected][0].primary
        assert seed_of(page.dark_theme) == PALETTES[expected][1].primary
        # Nothing was chosen, so nothing is written back.
        assert await preferences.get(COLOR_THEME_KEY) == saved

    asyncio.run(scenario())
