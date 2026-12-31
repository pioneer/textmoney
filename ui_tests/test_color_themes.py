"""Color themes, and the phone's add button and More menu, in the real window."""

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

import pytest

from app.infrastructure.preferences import desktop_preferences_path
from app.ui.finance import (
    COLOR_THEME_KEY,
    DEVICE_SECTION_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
    navigation_key,
)
from app.ui.palettes import PALETTES
from ui_tests.driver import Driver, label
from ui_tests.journal import CURRENCY

pytestmark = pytest.mark.asyncio


def assert_theme(app: Driver, name: str) -> None:
    page = app.app.page
    light, dark = PALETTES[name]
    assert page.theme is not None and page.dark_theme is not None
    assert page.theme.color_scheme_seed == light.primary
    assert page.dark_theme.color_scheme_seed == dark.primary


async def wait_until_saved(app: Driver, name: str) -> None:
    async def saved() -> bool:
        stored = json.loads(desktop_preferences_path().read_text(encoding="utf-8"))
        return stored.get(COLOR_THEME_KEY) == name

    await app.wait_until(saved, f"the {name} theme to be saved")


async def test_a_chosen_theme_recolors_the_app_and_survives_a_restart(
    start_app: Callable[[], AbstractAsyncContextManager[Driver]],
) -> None:
    async with start_app() as app:
        before = app.journal_bytes()
        assert_theme(app, "mint")
        await app.navigate("settings")
        await app.reveal(DEVICE_SECTION_KEY)
        # The heading and the dropdown share the words; the dropdown comes second.
        await app.tap_text(label("color_theme"), index=1)
        await app.tap_option(label("color_theme_berry"))
        await wait_until_saved(app, "berry")
        assert_theme(app, "berry")
        # The change keeps the screen, and the choice never reaches the journal.
        await app.wait_for_text(label("color_theme"))
        assert app.journal_bytes() == before

    async with start_app() as app:
        assert_theme(app, "berry")
        await app.navigate("settings")
        await app.reveal(DEVICE_SECTION_KEY)
        await app.wait_for_text(label("color_theme_berry"))
        assert app.journal_bytes() == before


@pytest.mark.parametrize("layout", ["phone"])
async def test_more_opens_every_screen_and_the_bar_adds_from_them(app: Driver) -> None:
    before = app.journal_bytes()
    for screen in ("accounts", "categories", "settings"):
        await app.navigate(screen)
        assert app.view.current_screen == screen

    await app.navigate("accounts")
    await app.open_add_transaction()
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Never saved")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_cancel"))
    assert app.view.current_screen == "accounts"
    assert app.journal_bytes() == before

    await app.open_add_transaction()
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic coffee")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "45.50")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))
    await app.wait_for_journal(lambda text: "Synthetic coffee" in text, "the new expense")
    await app.wait_for_gone(label("crud_save"))
    # The bar is still there, with its button.
    await app.tap_key(navigation_key("home"))
    await app.wait_for_text("Synthetic coffee")
