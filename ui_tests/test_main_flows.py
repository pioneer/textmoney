"""The main flows, driven through a real Flutter window in both layouts.

Each test checks what the screen shows and what reached the journal folder.
"""

import os
import re
import shutil
import subprocess
from decimal import Decimal

import pytest

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.record_files import DesktopRecordFiles
from app.journal import FILENAME
from app.shared_defaults import POLICY, SharedDefaults
from app.ui.finance import (
    BEANCOUNT_SECTION_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import (
    BAKERY,
    BAKERY_AMOUNT,
    BUDGET_LIMIT,
    CURRENCY,
    OPENING_BALANCE,
    today,
)

pytestmark = pytest.mark.asyncio

POLL_SECONDS = 6
TIME = re.compile(r"\d\d:\d\d(:\d\d)?")


def balance_after(spent: str) -> str:
    return money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT) - Decimal(spent)), CURRENCY)


async def test_opens_the_synthetic_journal(app: Driver) -> None:
    before = app.journal_bytes()
    wallet = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)
    await app.wait_for_text(wallet)
    await app.wait_for_text(BAKERY)
    await app.wait_for_text(money(f"-{BAKERY_AMOUNT}", CURRENCY))
    # The journal poll runs every five seconds; looking must never write.
    await app.pump(POLL_SECONDS * 1000)
    assert app.journal_bytes() == before


async def test_add_expense(app: Driver) -> None:
    before = app.journal_text()
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, "Synthetic coffee")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "45.50")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: "Synthetic coffee" in text, "the new expense")
    # The form closes and Home shows the new row and the lower balance.
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text("Synthetic coffee")
    await app.wait_for_text(money("-45.50", CURRENCY))
    await app.wait_for_text(balance_after("45.50"))

    assert after.startswith(before.rstrip("\n")), "existing lines were changed"
    entries = transactions(after)
    assert len(entries) == len(transactions(before)) + 1
    added = entries[-1]
    # Flaky only across UTC midnight; see `today()` in ui_tests/journal.py.
    assert (added.date, added.narration) == (today().isoformat(), "Synthetic coffee")
    assert added.time is not None and TIME.fullmatch(added.time)
    assert sorted(added.postings) == sorted(
        [
            ("Expenses:Food", Decimal("45.50"), CURRENCY),
            ("Assets:Wallet", Decimal("-45.50"), CURRENCY),
        ]
    )


async def open_bakery_editor(app: Driver) -> None:
    """Open the seeded expense for editing, the way each layout offers it."""
    if app.phone:
        # A tap on the row opens its menu.
        await app.tap_text(BAKERY)
    else:
        await app.tap_tooltip(f"Actions for {BAKERY}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("crud_save"))


async def test_edit_expense(app: Driver) -> None:
    before = app.journal_text()
    await open_bakery_editor(app)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited expense")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(money("-130.00", CURRENCY))
    await app.wait_for_gone(money(f"-{BAKERY_AMOUNT}", CURRENCY))

    # Only the two posting amounts changed: date, description and time are kept.
    assert after == before.replace(BAKERY_AMOUNT, "130.00")
    entries = transactions(after)
    assert len(entries) == len(transactions(before))
    edited = entries[-1]
    assert (edited.narration, edited.time) == (BAKERY, "09:30")
    assert sorted(edited.postings) == sorted(
        [
            ("Expenses:Food", Decimal("130.00"), CURRENCY),
            ("Assets:Wallet", Decimal("-130.00"), CURRENCY),
        ]
    )


async def test_budgets(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("budgets")
    # Budget figures are plain numbers, not grouped money.
    await app.wait_for_text(f"{label('budget_planned')}: {BUDGET_LIMIT} {CURRENCY}")
    await app.wait_for_text(f"{label('budget_actual')}: {BAKERY_AMOUNT} {CURRENCY}")
    remaining = Decimal(BUDGET_LIMIT) - Decimal(BAKERY_AMOUNT)
    await app.wait_for_text(f"{label('budget_remaining')}: {remaining} {CURRENCY}")
    assert app.journal_bytes() == before


async def turn_on_beancount_features(app: Driver) -> None:
    """Turn the Settings switch on and wait until the data folder holds the choice."""
    await app.navigate("settings")
    await app.wait_for_text(label("beancount_setting"))
    await app.reveal(BEANCOUNT_SECTION_KEY)
    # Off by default: the journal file cannot be opened from Settings.
    assert await app.count(label("journal_viewer_open")) == 0
    await app.tap_text(label("beancount_setting"))

    # The choice belongs to the journal folder, not to the journal.
    shared = SharedDefaults(DesktopRecordFiles(DesktopFolder(str(app.folder), FILENAME), POLICY))

    async def saved() -> bool:
        await shared.load()
        return shared.values.get("show_codes") is True

    await app.wait_until(saved, "the setting to be saved in the data folder", timeout=10)


async def test_settings_show_beancount_features(app: Driver) -> None:
    before = app.journal_bytes()
    await turn_on_beancount_features(app)
    assert app.journal_bytes() == before

    # Settings shows the journal viewer once it is opened again (see the next test).
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    await app.navigate("settings")
    await app.reveal(BEANCOUNT_SECTION_KEY)
    await app.wait_for_text(label("journal_viewer_open"))
    await app.tap_text(label("journal_viewer_open"))
    await app.wait_for_text(label("journal_viewer_title"), timeout=15)
    await app.wait_for_text_containing(BAKERY)
    assert app.journal_bytes() == before


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Found by this pilot: after the switch is turned on, View journal file stays hidden "
        "until Settings is opened again. The button's visibility is changed in Python but "
        "never sent to the window."
    ),
)
async def test_view_journal_file_appears_at_once(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.wait_for_text(label("journal_viewer_open"), timeout=5)


def bakery_text(journal: str) -> str:
    """The seeded expense as written: its date line and the indented lines under it."""
    lines = journal.split("\n")
    first = next(number for number, line in enumerate(lines) if f'"{BAKERY}"' in line)
    last = first
    while last + 1 < len(lines) and lines[last + 1].startswith(" "):
        last += 1
    return "\n".join(lines[first : last + 1])


async def test_edit_expense_as_beancount_text(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    original = bakery_text(before)
    await open_bakery_editor(app)
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))

    await app.enter_text(TRANSACTION_SOURCE_KEY, original.replace(BAKERY_AMOUNT, "130.00"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited text")
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(money("-130.00", CURRENCY))
    assert after == before.replace(original, original.replace(BAKERY_AMOUNT, "130.00"))
    assert len(transactions(after)) == len(transactions(before))


async def test_text_changes_carry_over_to_the_form(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    original = bakery_text(before)
    header, rest = original.split("\n", 1)
    await open_bakery_editor(app)
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))

    # A tag is not on the form, so only the text can add it and the form must keep it.
    await app.enter_text(TRANSACTION_SOURCE_KEY, f"{header} #added\n{rest}")
    await app.tap_text(label("source_view_form"))
    await app.wait_for_text(label("crud_save"))

    async def form_open() -> bool:
        return (await app.tester.find_by_key(TRANSACTION_AMOUNT_KEY)).count == 1

    await app.wait_until(form_open, "the form to open again")
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "130.00")
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited form")
    await app.wait_for_gone(label("crud_save"))
    assert after == before.replace(
        original, f"{header} #added\n{rest}".replace(BAKERY_AMOUNT, "130.00")
    )
    assert len(transactions(after)) == len(transactions(before))


async def test_enter_adds_a_line_and_ctrl_enter_saves_the_text(app: Driver) -> None:
    """Flet's tester cannot press keys, so a real key is sent to the window with `xdotool`."""
    if app.phone:
        pytest.skip("a keyboard shortcut of the desktop layout")
    if shutil.which("xdotool") is None:
        pytest.skip("needs xdotool to press keys in the hidden window")
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    original = bakery_text(before)
    await open_bakery_editor(app)
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))
    # Typing focuses the field; keys then go to it.
    await app.enter_text(TRANSACTION_SOURCE_KEY, original.replace(BAKERY_AMOUNT, "131.00"))

    def press(key: str) -> None:
        subprocess.run(["xdotool", "key", key], check=True, env=os.environ)

    press("Return")
    await app.pump(1500)
    assert app.journal_text() == before, "Enter saved instead of adding a line"
    press("ctrl+Return")
    after = await app.wait_for_journal(lambda text: text != before, "Ctrl+Enter to save")
    # The line Enter added is blank lines after the text, which are never written.
    assert after == before.replace(original, original.replace(BAKERY_AMOUNT, "131.00"))


async def test_the_new_transaction_has_no_beancount_view_with_the_established_engine(
    app: Driver,
) -> None:
    before = app.journal_bytes()
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    # Adding text needs the new engine, which is off here.
    assert await app.count(label("source_view_beancount")) == 0
    assert await app.count(label("source_view_form")) == 0
    assert app.journal_bytes() == before
