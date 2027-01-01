"""#186: the desktop's header button, narrow window and neutral colors, in a real window."""

import pytest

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
from ui_tests.test_full_width_screens import resize

pytestmark = pytest.mark.asyncio

NARROW_WINDOW = 480
WIDE_WINDOW = 1280


async def cancel_the_form(app: Driver) -> None:
    # Settings has Cancel buttons of its own; the dialog's is the last one.
    await app.tap_option(label("crud_cancel"))
    await app.wait_for_gone(label("crud_description_label"))


@pytest.mark.parametrize("layout", ["desktop"])
async def test_the_header_button_stays_while_the_screen_scrolls(app: Driver) -> None:
    before = app.journal_bytes()
    scrolled: list[float] = []
    app.view.body.on_scroll = lambda event: scrolled.append(event.pixels)
    await app.navigate("settings")
    await app.view.body.scroll_to(offset=-1, duration=0)

    async def moved() -> bool:
        return bool(scrolled) and scrolled[-1] > 200

    await app.wait_until(moved, f"Settings to scroll to its end (got {scrolled[-1:]})")
    # The button would be out of the window, and the tap would miss, had it scrolled too.
    await app.open_add_transaction()
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic cancelled")
    await cancel_the_form(app)
    assert app.journal_bytes() == before

    await app.open_add_transaction()
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic tea")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "12.30")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_option(label("crud_save"))
    await app.wait_for_journal(lambda text: "Synthetic tea" in text, "the new expense")


@pytest.mark.parametrize("layout", ["desktop"])
async def test_a_narrow_desktop_window_adds_from_the_bottom_bar(app: Driver) -> None:
    before = app.journal_bytes()
    await app.wait_for_text(label("add_transaction"))

    resize(app, NARROW_WINDOW)
    await app.wait_for_gone(label("add_transaction"))
    await app.tap_key(navigation_key("add"))
    await app.wait_for_text(label("crud_description_label"))
    await cancel_the_form(app)

    resize(app, WIDE_WINDOW)
    await app.wait_for_text(label("add_transaction"))
    await app.open_add_transaction()
    await cancel_the_form(app)
    assert app.journal_bytes() == before


async def test_a_chosen_theme_is_neutral_on_desktop_and_its_own_on_a_phone(app: Driver) -> None:
    before = app.journal_bytes()
    light, _dark = PALETTES["espresso"]
    await app.navigate("settings")
    await app.reveal(DEVICE_SECTION_KEY)
    # The heading and the dropdown share the words; the dropdown comes second.
    await app.tap_text(label("color_theme"), index=1)
    await app.tap_option(label("color_theme_espresso"))

    async def chosen() -> bool:
        theme = app.app.page.theme
        return theme is not None and theme.color_scheme_seed == light.primary

    await app.wait_until(chosen, "the Espresso theme")
    theme = app.app.page.theme
    assert theme is not None and theme.color_scheme is not None
    assert theme.scaffold_bgcolor == (light.page if app.phone else "#ffffff")
    assert theme.color_scheme.secondary_fixed == (light.nav if app.phone else "#f5f5f5")
    assert theme.color_scheme.tertiary == light.add

    async def saved() -> bool:
        return await app.view.preferences.get(COLOR_THEME_KEY) == "espresso"

    await app.wait_until(saved, "the Espresso theme to be saved")
    assert app.journal_bytes() == before
