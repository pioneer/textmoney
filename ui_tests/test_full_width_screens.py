"""#155: Accounts and Categories fill a wide desktop window, as Reports does, in a real window.

Widths are the ones the Flutter side reports after layout, not the values set in Python.
"""

import pytest

from ui_tests.driver import Driver

pytestmark = pytest.mark.asyncio

# The virtual display is 1600 pixels wide, so the window cannot be made wider here.
WIDE_WINDOW = 1600
NARROWER_WINDOW = 1200
# The window minus the wide rail (236) and the screen gutters (40).
NARROWER_PANEL = NARROWER_WINDOW - 276
PHONE_PANEL = 390 - 40


def watch_widths(app: Driver) -> dict[str, float]:
    """Record the rendered width of each screen's content whenever the layout changes it."""
    widths: dict[str, float] = {}
    for name, control in (
        ("reports", app.view.reports_screen),
        ("accounts", app.view.accounts_panel),
        ("categories", app.view.categories_panel),
    ):
        control.on_size_change = lambda event, name=name: widths.update({name: event.width})
    app.app.page.update()
    return widths


async def wait_for_width(app: Driver, widths: dict[str, float], name: str, width: float) -> None:
    async def reached() -> bool:
        # The rail draws one pixel narrower than the width reserved for it.
        return name in widths and abs(widths[name] - width) <= 1

    await app.wait_until(reached, f"{name} to be {width:g} pixels wide (got {widths})")


def resize(app: Driver, width: int) -> None:
    window = app.app.page.window
    window.width = width
    window.update()


@pytest.mark.parametrize("layout", ["desktop"])
async def test_accounts_and_categories_reach_the_same_right_edge_as_reports(app: Driver) -> None:
    before = app.journal_bytes()
    resize(app, WIDE_WINDOW)
    widths = watch_widths(app)

    await app.navigate("reports")

    async def wide() -> bool:
        return widths.get("reports", 0) > WIDE_WINDOW - 300

    await app.wait_until(wide, f"Reports to fill the wide window (got {widths})")

    for screen in ("accounts", "categories"):
        await app.navigate(screen)
        await wait_for_width(app, widths, screen, widths["reports"])

    # Categories stays open: resizing alone updates it, and Accounts when opened next.
    resize(app, NARROWER_WINDOW)
    await wait_for_width(app, widths, "categories", NARROWER_PANEL)
    await app.navigate("accounts")
    await wait_for_width(app, widths, "accounts", NARROWER_PANEL)
    assert app.journal_bytes() == before


@pytest.mark.parametrize("layout", ["phone"])
async def test_accounts_and_categories_keep_their_phone_width(app: Driver) -> None:
    before = app.journal_bytes()
    widths = watch_widths(app)

    for screen in ("accounts", "categories"):
        await app.navigate(screen)
        await wait_for_width(app, widths, screen, PHONE_PANEL)
    assert app.journal_bytes() == before
