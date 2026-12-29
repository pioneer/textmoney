"""#160: Add subcategory from a category's tap menu, on Android."""

import time

import pytest

from ui_tests.android import Android, Journal
from ui_tests.driver import label

# adb types printable ASCII only.
NAME = "Synthetic snacks"
PARENT = "Groceries"
# Longer than the app's five-second journal poll.
QUIET_SECONDS = 6


def open_form(android: Android) -> None:
    android.tap_until(label("nav_more"), label("categories_title"))
    row = label("item_actions", name=PARENT)
    android.tap_until(label("categories_title"), row)
    android.tap_until(row, label("add_subcategory"))
    android.tap_until(label("add_subcategory"), label("crud_cancel"))
    # The name has the focus without a tap on any field.
    android.wait_until(lambda _nodes: android.keyboard_shown(), "the on-screen keyboard")


@pytest.mark.parametrize("save", ["button", "done"])
def test_add_subcategory_saves_under_its_parent(
    android: Android, opened_journal: Journal, save: str
) -> None:
    before = opened_journal.text()

    open_form(android)
    android.type_text(NAME)
    android.wait_until(lambda nodes: any(node.text == NAME for node in nodes), "the typed name")
    if save == "done":
        android.adb.shell("input", "keyevent", "KEYCODE_ENTER")
    else:
        android.hide_keyboard()
        # The screen's own button has the same text; the form is listed after it.
        android.tap(label("create_category"), index=-1)
    after = opened_journal.wait_for(lambda text: NAME in text, "the new category")
    android.wait_for_gone(label("crud_cancel"))

    # The parent is open and shows the new row.
    android.wait_for(label("item_actions", name=NAME))
    added = [line for line in after.splitlines() if line not in before.splitlines()]
    (opened,) = [line for line in added if " open " in line]
    assert opened.split()[2].startswith("Expenses:Food:")
    assert after.count(f'name: "{NAME}"') == 1


def test_back_writes_nothing(android: Android, opened_journal: Journal) -> None:
    before = opened_journal.read_bytes()

    open_form(android)
    android.type_text(NAME)
    # The first Back closes the keyboard, the next one the form.
    android.hide_keyboard()
    android.back()
    android.wait_for_gone(label("crud_cancel"))

    android.wait_for(label("item_actions", name=PARENT))
    time.sleep(QUIET_SECONDS)
    assert opened_journal.read_bytes() == before
