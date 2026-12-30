"""#126: a journal TextMoney refuses is shown read-only at the faulty line, with the reason.

The journal is the synthetic one followed by a thousand comment lines, a date that does not
exist and another thousand comment lines, so the fault is far beyond the first 400 lines and
there is text to reach on both sides of it.

The native file dialog cannot be driven, so its answer is replaced. Notification import is
Android only, and the offer to repair leftover comments (#131) is not covered here.
"""

import asyncio
from decimal import Decimal
from pathlib import Path

import flet as ft
import pytest

from app.domain.journals import JournalRef, decode_journals
from app.journal import FILENAME
from app.ui.finance import (
    DATA_SCREENS,
    JOURNALS_KEY,
    NEW_ENGINE_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.driver import Driver, label, money
from ui_tests.journal import (
    BAKERY,
    BAKERY_AMOUNT,
    BUDGET_LIMIT,
    CURRENCY,
    OPENING_BALANCE,
    synthetic_journal,
)

pytestmark = pytest.mark.asyncio

FILLER_LINES = 1000
FAULT = f"2026-02-30 open Assets:Test {CURRENCY}"
REASON = "Unsupported or invalid Beancount syntax. Check the directive and its indentation."
HEAD_LINES = synthetic_journal().count("\n")
FAULT_LINE = HEAD_LINES + FILLER_LINES + 1
TOTAL_LINES = FAULT_LINE + FILLER_LINES
# The window starts five lines above the fault and holds 400 lines.
FIRST_SHOWN = FAULT_LINE - 5
LAST_SHOWN = FIRST_SHOWN + 399
WALLET = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)
NEW_EXPENSE = "Synthetic coffee"


def comment(number: int) -> str:
    """The filler comment on this line of the file; each one is different."""
    return f"; synthetic filler on line {number}"


def refused_journal() -> str:
    before = range(HEAD_LINES + 1, FAULT_LINE)
    after = range(FAULT_LINE + 1, TOTAL_LINES + 1)
    lines = [*map(comment, before), FAULT, *map(comment, after)]
    return synthetic_journal() + "".join(f"{line}\n" for line in lines)


@pytest.fixture
def journal_text() -> str:
    return refused_journal()


@pytest.fixture
def journal_opens() -> bool:
    return False


# For the tests that start from a journal that opens and break it while the app runs.
STARTS_GOOD = pytest.mark.parametrize(
    ("journal_text", "journal_opens"), [(synthetic_journal(), True)], ids=["opens-first"]
)


def break_journal(app: Driver) -> bytes:
    """Replace the file from outside, as a text editor or a sync client would."""
    app.journal.write_text(refused_journal(), encoding="utf-8", newline="")
    return app.journal_bytes()


def shown_range(first: int, last: int, total: int = TOTAL_LINES) -> str:
    return label("journal_viewer_range", first=first, last=last, total=total)


def marked_reason() -> str:
    return label("refused_reason", line=FAULT_LINE, reason=REASON)


async def scroll_to_end(app: Driver) -> None:
    await app.view.body.scroll_to(offset=-1, duration=0)
    await app.pump(300)


async def tap_reaches(app: Driver, control: ft.Text, shown: str) -> bool:
    """Whether a tap on the text arrives, which it does only if the text is in the window.

    The finder also matches controls scrolled out of sight, and there are no screenshots
    on Linux, so this listens for the tap on the text itself.
    """
    tapped = asyncio.Event()
    control.on_tap = lambda _: tapped.set()
    control.update()
    await app.pump(300)
    try:
        await app.tap_text(shown)
        for _ in range(20):
            if tapped.is_set():
                break
            await app.pump(100)
    finally:
        control.on_tap = None
        control.update()
    return tapped.is_set()


async def assert_no_figures(app: Driver) -> None:
    """Nothing is shown as if the journal had loaded, and nothing can be added."""
    # The window drops the add button a moment after the view appears.
    await app.wait_for_gone(label("add_transaction"))
    for figure in (
        WALLET,
        BAKERY,
        "Wallet",
        "Groceries",
        money(f"-{BAKERY_AMOUNT}", CURRENCY),
        f"{label('budget_planned')}: {BUDGET_LIMIT} {CURRENCY}",
    ):
        assert await app.count(figure) == 0, figure
    assert (await app.tester.find_by_tooltip(f"Actions for {BAKERY}")).count == 0


@pytest.mark.parametrize(
    "extra_preferences",
    [{NEW_ENGINE_KEY: "off"}, {NEW_ENGINE_KEY: "on"}],
    ids=["established", "new-engine"],
)
async def test_opens_at_the_faulty_line_with_the_reason(app: Driver) -> None:
    before = app.journal_bytes()
    await app.wait_for_text(marked_reason())
    await app.wait_for_text(FAULT)
    assert await app.count(str(FAULT_LINE)) == 1
    # A few lines of context above, nothing earlier.
    assert await app.count(comment(FIRST_SHOWN)) == 1
    assert await app.count(comment(FIRST_SHOWN - 1)) == 0
    await app.wait_for_text(shown_range(FIRST_SHOWN, LAST_SHOWN))
    await app.wait_for_text(label("journal_viewer_read_only"))

    reason = app.view.refused_view.lines.marked_reason
    assert await tap_reaches(app, reason, marked_reason()), "the reason is not on screen"
    # The check can fail: scrolled far past the reason, a tap no longer arrives.
    await scroll_to_end(app)
    assert not await tap_reaches(app, reason, marked_reason())
    assert app.journal_bytes() == before


async def test_no_screen_shows_figures_or_offers_changes(app: Driver) -> None:
    before = app.journal_bytes()
    # Main comes last, so that the loop also returns from another screen.
    for screen in sorted(DATA_SCREENS - {"home"}) + ["home"]:
        await app.navigate(screen)

        async def arrived(screen: str = screen) -> bool:
            return app.view.current_screen == screen

        await app.wait_until(arrived, f"the {screen} screen")
        await app.wait_for_text(marked_reason())
        await assert_no_figures(app)

    # Settings stays usable.
    await app.navigate("settings")
    await app.wait_for_gone(label("refused_title"))
    await app.wait_for_text(label("new_engine_setting"))
    assert app.journal_bytes() == before


async def test_the_rest_of_a_long_file_can_be_read(app: Driver) -> None:
    before = app.journal_bytes()
    await app.wait_for_text(shown_range(FIRST_SHOWN, LAST_SHOWN))
    first = FIRST_SHOWN - 100

    await app.tap_text(label("journal_viewer_earlier"))
    await app.wait_for_text(shown_range(first, LAST_SHOWN))
    assert await app.count(comment(first)) == 1

    await scroll_to_end(app)
    await app.tap_text(label("journal_viewer_more"))
    await app.wait_for_text(shown_range(first, LAST_SHOWN + 400))
    assert await app.count(comment(LAST_SHOWN + 400)) == 1

    await scroll_to_end(app)
    await app.tap_text(label("journal_viewer_more"))
    await app.wait_for_text(shown_range(first, TOTAL_LINES))
    await app.wait_for_text(comment(TOTAL_LINES))
    await app.wait_for_gone(label("journal_viewer_more"))

    # What was loaded is still there after a visit to another screen.
    await app.navigate("reports")
    await app.navigate("home")
    await app.wait_for_text(shown_range(first, TOTAL_LINES))
    assert app.journal_bytes() == before


async def test_reload_opens_the_file_only_once_it_is_corrected(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("budgets")
    await app.wait_for_text(marked_reason())
    refusal = app.view.journal.refusal

    await app.tap_text(label("reload"))

    async def read_again() -> bool:
        current = app.view.journal.refusal
        return current is not None and current is not refusal

    await app.wait_until(read_again, "the file to be read again")
    await app.wait_for_text(marked_reason())

    async def button_enabled() -> bool:
        return not app.view.refused_view.reload_button.disabled

    # A tap on the button is lost until the window has it enabled again.
    await app.wait_until(button_enabled, "Reload data to be enabled again")
    await app.pump(500)
    assert app.journal_bytes() == before

    # Corrected outside the app.
    app.journal.write_text(synthetic_journal(), encoding="utf-8", newline="")
    corrected = app.journal_bytes()
    await app.tap_text(label("reload"))

    await app.wait_for_gone(label("refused_title"))
    # The same screen as before, with its figures and the add button.
    assert app.view.current_screen == "budgets"
    await app.wait_for_text(f"{label('budget_actual')}: {BAKERY_AMOUNT} {CURRENCY}")
    await app.wait_for_text(label("add_transaction"))
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    await app.wait_for_text(BAKERY)
    assert app.journal_bytes() == corrected


@STARTS_GOOD
async def test_a_journal_broken_while_open_is_replaced_by_the_view(app: Driver) -> None:
    await app.navigate("transactions")
    await app.wait_for_text(BAKERY)
    assert await app.count(label("add_transaction")) == 1

    broken = break_journal(app)

    # The app notices by itself, within its five-second poll.
    await app.wait_until_refused()
    await app.wait_for_text(marked_reason())
    assert app.view.current_screen == "transactions"
    await assert_no_figures(app)
    assert await tap_reaches(app, app.view.refused_view.lines.marked_reason, marked_reason())
    assert app.journal_bytes() == broken


@STARTS_GOOD
async def test_an_open_form_keeps_its_input_and_cannot_save(app: Driver) -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW_EXPENSE)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "45.50")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")

    broken = break_journal(app)

    async def refused() -> bool:
        return app.view.journal.refusal is not None

    await app.wait_until(refused, "the app to notice the broken file", timeout=20)
    assert await app.count(NEW_EXPENSE) == 1

    await app.tap_text(label("crud_save"))
    # The refusal to save is explained over the form, which stays.
    await app.wait_for_text(label("action_failed"))
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("action_failed"))

    assert app.journal_bytes() == broken
    assert await app.count(NEW_EXPENSE) == 1
    assert await app.count(label("crud_save")) == 1

    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(marked_reason())
    assert app.journal_bytes() == broken


async def test_another_journal_can_be_cancelled_or_opened_instead(
    app: Driver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = app.journal_bytes()
    other = tmp_path / "other-journal"
    other.mkdir()
    (other / FILENAME).write_text(synthetic_journal(), encoding="utf-8", newline="")

    async def pick_file() -> JournalRef:
        return JournalRef(str(other), FILENAME)

    monkeypatch.setattr(app.view, "_pick_file", pick_file)

    await app.tap_text_until(label("journal_open_another"), label("journal_open_file"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("journal_open_file"))
    await app.wait_for_text(marked_reason())
    assert app.journal_bytes() == before

    await app.tap_text_until(label("journal_open_another"), label("journal_open_file"))
    await app.tap_text(label("journal_open_file"))
    await app.wait_for_gone(label("refused_title"))
    await app.wait_for_text(WALLET)
    await app.wait_for_text(label("add_transaction"))
    remembered = decode_journals(await app.view.preferences.get(JOURNALS_KEY))
    assert remembered.journals[0].location == str(other)
    assert app.journal_bytes() == before


@pytest.mark.parametrize(
    "journal_text",
    [synthetic_journal() + '2026-01-01 custom "fava-option" "fiscal-year-end" "13-99"\n'],
    ids=["no-line"],
)
async def test_a_reason_without_a_line_is_shown_above_the_whole_file(app: Driver) -> None:
    before = app.journal_bytes()
    await app.wait_for_text(label("refused_no_line"))
    await app.wait_for_text(label("budget_settings_error"))
    total = HEAD_LINES + 1
    await app.wait_for_text(shown_range(1, total, total))
    assert app.journal_bytes() == before
