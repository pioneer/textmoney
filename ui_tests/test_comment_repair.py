"""#131: repairing the comments an old deletion left behind, from the read-only view.

The journal is the synthetic one with two such comments: an indented one under the `option` line
and a tab-indented one after a blank line at the end. Only the new engine refuses it, so it starts
switched on unless a test says otherwise. Tap feedback and Android (shared folders, Back) are not
checked here.
"""

import os
import shutil
import subprocess

import pytest

from app.localization import translate_plural
from app.ui.finance import NEW_ENGINE_KEY, REPAIR_PREVIEW_LINES
from ui_tests.driver import Driver, label, transactions
from ui_tests.journal import BAKERY, CURRENCY, synthetic_journal, today
from ui_tests.test_new_engine import (
    SYNTAX_REASON,
    WALLET,
    set_new_engine,
    wait_for_refused_view,
)

pytestmark = pytest.mark.asyncio

TOP_NOTE = "synthetic note under the option"
END_NOTE = "synthetic note at the end"
TOP_LINE = 2


def with_leftovers(journal: str) -> str:
    """`journal` with one leftover comment under its first line and one at its end."""
    first, rest = journal.split("\n", 1)
    return f"{first}\n  ; {TOP_NOTE}\n{rest}\n\t; {END_NOTE}\n"


def repaired(journal: str) -> str:
    """What the repair must write: the two comments at the start of their lines, nothing else."""
    return journal.replace(f"  ; {TOP_NOTE}", f"; {TOP_NOTE}").replace(
        f"\t; {END_NOTE}", f"; {END_NOTE}"
    )


@pytest.fixture
def journal_text() -> str:
    return with_leftovers(synthetic_journal())


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


@pytest.fixture
def journal_opens() -> bool:
    return False


def backups(app: Driver) -> list[bytes]:
    return [path.read_bytes() for path in (app.folder / "backups").glob("*")]


def assert_nothing_written(app: Driver, expected: bytes) -> None:
    assert app.journal_bytes() == expected
    assert backups(app) == []


def card_body(lines: int) -> str:
    return translate_plural("en", "refused_repair_body", "refused_repair_body.plural", lines)


async def wait_for_offer(app: Driver, *, line: int = TOP_LINE, lines: int = 2) -> None:
    """The read-only view at the first leftover comment, with the card that offers the repair."""
    await wait_for_refused_view(app, line, SYNTAX_REASON)
    await app.wait_for_text(label("refused_repair_title"))
    await app.wait_for_text(card_body(lines))
    await app.wait_for_text(label("refused_repair_button"))


async def open_repair_dialog(app: Driver) -> None:
    await app.tap_text_until(label("refused_repair_button"), label("comment_repair_title"))
    await app.wait_for_text(label("comment_repair_body"))
    # A dialog that is still opening does not take taps.
    await app.pump(500)


async def assert_journal_is_open(app: Driver) -> None:
    await app.wait_for_gone(label("refused_title"))
    assert await app.count(label("refused_repair_title")) == 0
    await app.navigate("home")
    await app.wait_for_text(WALLET)
    await app.wait_for_text(BAKERY)


async def test_the_repair_shows_the_lines_then_opens_the_journal_with_a_backup(
    app: Driver,
) -> None:
    before = app.journal_bytes()
    expected = repaired(app.journal_text())
    await wait_for_offer(app)
    assert_nothing_written(app, before)

    await open_repair_dialog(app)
    # Each line as it is and as it will be; the tab shows as spaces.
    await app.wait_for_text(f"−   ; {TOP_NOTE}")
    await app.wait_for_text(f"+ ; {TOP_NOTE}")
    await app.wait_for_text(f"−     ; {END_NOTE}")
    await app.wait_for_text(f"+ ; {END_NOTE}")
    assert_nothing_written(app, before)

    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_journal(lambda text: text == expected, "the repaired journal")
    await app.wait_for_gone(label("comment_repair_title"))
    await app.wait_for_text(label("comment_repair_done"))
    await assert_journal_is_open(app)
    assert backups(app) == [before]
    # Official Beancount reads it without an error, with both transactions.
    assert len(transactions(app.journal_text())) == 2


async def test_cancelling_the_repair_writes_nothing(app: Driver) -> None:
    before = app.journal_bytes()
    await wait_for_offer(app)
    await open_repair_dialog(app)

    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("comment_repair_title"))
    await app.pump(1000)
    assert_nothing_written(app, before)
    await wait_for_offer(app)

    # The offer still works after a cancel.
    await open_repair_dialog(app)
    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_journal(lambda text: text == repaired(before.decode()), "the repair")


async def test_escape_cancels_the_repair_and_enter_confirms_it(app: Driver) -> None:
    """Flet's tester cannot press keys, so a real key is sent to the window with `xdotool`."""
    if app.phone:
        pytest.skip("a keyboard shortcut of the desktop layout")
    if shutil.which("xdotool") is None:
        pytest.skip("needs xdotool to press keys in the hidden window")

    def press(key: str) -> None:
        subprocess.run(["xdotool", "key", key], check=True, env=os.environ)

    before = app.journal_bytes()
    await wait_for_offer(app)
    await open_repair_dialog(app)
    press("Escape")
    await app.wait_for_gone(label("comment_repair_title"))
    await app.pump(1000)
    assert_nothing_written(app, before)

    await open_repair_dialog(app)
    press("Return")
    await app.wait_for_journal(lambda text: text == repaired(before.decode()), "the repair")
    await app.wait_for_text(label("comment_repair_done"))
    assert backups(app) == [before]


async def test_a_file_changed_behind_the_dialog_is_not_overwritten(app: Driver) -> None:
    await wait_for_offer(app)
    await open_repair_dialog(app)
    # Another program saves the journal while the dialog is open.
    outside = app.journal_text() + "; synthetic line from another program\n"
    app.journal.write_text(outside, encoding="utf-8", newline="")

    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_text(label("conflict_title"))
    assert_nothing_written(app, outside.encode())

    # After a reload the repair is offered for the file as it is now.
    await app.pump(500)
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("conflict_title"))
    await app.tap_text_until(label("reload"), label("refused_repair_button"))
    await app.pump(1000)
    await open_repair_dialog(app)
    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_journal(lambda text: text == repaired(outside), "the repair")
    await assert_journal_is_open(app)
    assert backups(app) == [outside.encode()]


# An account that was never opened is closed: a second problem, which the repair cannot touch.
ANOTHER_PROBLEM = f"\n{today()} close Expenses:Nope\n"


@pytest.mark.parametrize(
    "journal_text",
    [with_leftovers(synthetic_journal()) + ANOTHER_PROBLEM],
    ids=["closes-an-unopened-account"],
)
async def test_another_problem_is_shown_after_the_repair(app: Driver) -> None:
    before = app.journal_bytes()
    text = app.journal_text()
    other_line = text.count("\n")
    await wait_for_offer(app)

    await open_repair_dialog(app)
    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_journal(lambda current: current == repaired(text), "the repair")
    await app.wait_for_text(label("comment_repair_still_refused"))
    await app.wait_for_gone(label("refused_repair_title"))

    error = app.view.journal.refusal.error
    assert error.line == other_line
    await app.wait_for_text(label("refused_reason", line=other_line, reason=error.reason))
    assert await app.count(label("refused_repair_button")) == 0
    assert await app.count(WALLET) == 0
    assert backups(app) == [before]


# The engine reports the impossible date first, although a leftover comment is further down.
ANOTHER_FAULT_FIRST = f"{synthetic_journal()}\n2026-02-30 open Expenses:Bad\n\n  ; {TOP_NOTE}\n"


@pytest.mark.parametrize("journal_text", [ANOTHER_FAULT_FIRST], ids=["impossible-date"])
async def test_a_journal_refused_for_another_reason_offers_no_repair(app: Driver) -> None:
    before = app.journal_bytes()
    error = app.view.journal.refusal.error
    assert error.line == synthetic_journal().count("\n") + 2
    await app.wait_for_text(label("refused_reason", line=error.line, reason=error.reason))
    assert await app.count(label("refused_repair_title")) == 0
    assert await app.count(label("refused_repair_button")) == 0
    assert_nothing_written(app, before)


@pytest.mark.parametrize(
    ("extra_preferences", "journal_opens"),
    [({NEW_ENGINE_KEY: "off"}, True)],
    ids=["established-engine"],
)
async def test_the_offer_appears_when_the_new_engine_is_turned_on(app: Driver) -> None:
    before = app.journal_bytes()
    # The established engine opens this journal: there is nothing to offer.
    await app.wait_for_text(WALLET)
    assert await app.count(label("refused_repair_title")) == 0

    await set_new_engine(app, True)
    await wait_for_offer(app)
    assert_nothing_written(app, before)

    await open_repair_dialog(app)
    await app.tap_text(label("comment_repair_confirm"))
    await app.wait_for_journal(lambda text: text == repaired(before.decode()), "the repair")
    await assert_journal_is_open(app)
    assert backups(app) == [before]


MANY = REPAIR_PREVIEW_LINES + 10
MANY_HEAD = f"2026-01-01 open Assets:Wallet {CURRENCY}\n2026-01-01 open Expenses:Food\n"
MANY_LEFTOVERS = MANY_HEAD + "".join(f"\n  ; note {n}\n" for n in range(MANY))


@pytest.mark.parametrize("journal_text", [MANY_LEFTOVERS], ids=["sixty-comments"])
async def test_a_long_list_is_cut_short_and_every_comment_is_repaired(app: Driver) -> None:
    before = app.journal_bytes()
    # The first comment is under the two accounts and a blank line.
    await wait_for_offer(app, line=4, lines=MANY)
    await open_repair_dialog(app)
    await app.wait_for_text(f"+ ; note {REPAIR_PREVIEW_LINES - 1}")
    assert await app.count(f"+ ; note {REPAIR_PREVIEW_LINES}") == 0
    await app.wait_for_text(
        translate_plural("en", "comment_repair_more", "comment_repair_more.plural", 10)
    )
    assert_nothing_written(app, before)

    # The buttons stay on screen below a list longer than the window.
    await app.tap_text(label("comment_repair_confirm"))
    after = await app.wait_for_journal(lambda text: text != before.decode(), "the repair")
    assert after == before.decode().replace("\n  ; note ", "\n; note ")
    await app.wait_for_text(label("comment_repair_done"))
    assert backups(app) == [before]
