"""#106: a notification is saved to a file other than the main one, and undone there.

The emulator delivers a synthetic SMS, so that its Messages app posts the notification.
"""

import time
from collections.abc import Iterator

import pytest

from app.ui.finance import (
    TRANSACTION_ACCOUNT_IDENTIFIER,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_CATEGORY_IDENTIFIER,
    TRANSACTION_DESCRIPTION_KEY,
)
from ui_tests.android import Android, Journal, Node
from ui_tests.android_app.test_multi_file_journal import (
    QUIET_SECONDS,
    choose_file,
    files,
    journal_files,
    journal_text,
    reach,
)
from ui_tests.driver import label
from ui_tests.journal import CURRENCY
from ui_tests.test_multi_file_journal import EARLIER_FILE, LATEST_FILE

# The same journal of several files as the other tests here.
__all__ = ["journal_files", "journal_text"]

MESSAGES = "com.google.android.apps.messaging"
SENDER = "5550100"
MESSAGE = "Paid 9.50 EUR at synthetic kiosk"
PATTERN = "Paid {amount} EUR at synthetic kiosk"
RULE = "Kiosk rule"
AMOUNT = "9.50"
DESCRIPTION = "Synthetic import"


@pytest.fixture
def notification_access(android: Android) -> Iterator[None]:
    """Let the app read the emulator's notifications, and take that back afterwards."""
    listener = f"{android.package}/com.pioneer.notification_bridge.NotificationReader"
    # A force stop takes away what Messages still shows.
    android.adb.shell("am", "force-stop", MESSAGES)
    # A banner would cover the buttons at the top.
    android.adb.shell("settings", "put", "global", "heads_up_notifications_enabled", "0")
    android.adb.shell("cmd", "notification", "allow_listener", listener)
    # Android 15 otherwise hides the text of an SMS from a notification listener.
    android.adb.shell(
        "cmd", "appops", "set", android.package, "RECEIVE_SENSITIVE_NOTIFICATIONS", "allow"
    )
    yield
    android.adb.shell("cmd", "notification", "disallow_listener", listener)
    android.adb.shell(
        "cmd", "appops", "set", android.package, "RECEIVE_SENSITIVE_NOTIFICATIONS", "default"
    )
    android.adb.shell("settings", "delete", "global", "heads_up_notifications_enabled")
    android.adb.shell("am", "force-stop", MESSAGES)


def containing(text: str, nodes: list[Node]) -> Node | None:
    return next((node for node in nodes if text in node.description), None)


def monitor_messages(android: Android) -> None:
    """Switch notification imports on in Settings and choose the Messages app."""
    android.tap_until(label("nav_more"), label("nav_settings"))
    android.tap(label("nav_settings"))
    switch = android.scroll_to(label("notification_experimental_enable"))
    android.tap_node(switch)
    android.scroll_to(label("notification_settings_enable"))
    android.tap_until(label("notification_settings_enable"), label("notification_settings_disable"))
    android.tap(label("notification_settings_refresh"), index=0)
    android.scroll_to(label("notification_settings_apps"))
    android.tap_until(
        label("notification_settings_apps"), label("notification_settings_apps_close")
    )
    search = next(node for node in android.screen() if node.kind.endswith("EditText"))
    android.tap_node(search)
    android.wait_until(lambda _nodes: android.keyboard_shown(), "the on-screen keyboard")
    # Part of the package name, so the search field does not read like the app's row.
    android.type_text("messaging")
    android.hide_keyboard()
    android.tap("Messages")
    android.tap(label("notification_settings_apps_close"))
    android.wait_for_gone(label("notification_settings_apps_close"))


def receive_sms(android: Android) -> None:
    android.adb.run("emu", "sms", "send", SENDER, MESSAGE)

    def posted(_nodes: list[Node]) -> bool:
        return MESSAGE in android.adb.output("shell", "dumpsys notification --noredact")

    android.wait_until(posted, "the Messages notification")


def check_notifications(android: Android) -> None:
    """From Settings to the inbox, and read what Android shows now."""
    android.scroll_to(label("notification_inbox_title"))
    android.tap_until(label("notification_inbox_title"), label("notification_inbox_check"))
    android.tap(label("notification_inbox_check"), index=0)
    android.wait_until(lambda nodes: containing(MESSAGE, nodes), "the imported notification")


def type_into(android: Android, field: Node, value: str) -> None:
    android.tap_node(field)
    android.wait_until(lambda _nodes: android.keyboard_shown(), "the on-screen keyboard")
    android.type_text(value)
    # The keyboard closes on Back; closing it before the text is in cuts the text short.
    android.wait_until(
        lambda nodes: any(node.text == value for node in nodes), f"{value!r} in the field"
    )
    android.hide_keyboard()


def field_holding(android: Android, counter: str) -> Node:
    """The text field that shows `counter` inside it; the rule editor's fields have no name."""

    def find(nodes: list[Node]) -> Node | None:
        marks = [node for node in nodes if node.matches(counter)]
        fields = [node for node in nodes if node.kind.endswith("EditText")]
        return next((field for mark in marks for field in fields if mark.inside(field)), None)

    found = android.wait_until(find, f"the field with {counter!r}")
    assert isinstance(found, Node)
    return found


def tick(android: Android, name: str) -> None:
    """Tick a box and see that it is ticked.

    Android is told the whole row is the box, but only the box and its words take the tap.
    """
    box = android.wait_for(name)
    left = box.bounds[0]
    android.adb.shell("input", "tap", str(left + 63), str(box.center[1]))

    def ticked(nodes: list[Node]) -> bool:
        return any(node.checked and node.matches(name) for node in nodes)

    android.wait_until(ticked, f"{name!r} to be ticked")


def create_rule(android: Android) -> None:
    """A rule for the message, switched on, applied to the card it was made from."""
    android.tap_until(label("notification_inbox_rule"), label("crud_save"))
    # Flutter's own words under a field limited to 120 characters: the rule's name.
    name = field_holding(android, "120 characters remaining")
    type_into(android, name, RULE)
    enabled = android.scroll_to(label("notification_rule_enabled"))
    above = [
        node
        for node in android.screen()
        if node.kind.endswith("EditText") and node.bounds[3] <= enabled.bounds[1]
    ]
    # The title pattern comes first, the text pattern right above the box.
    type_into(android, max(above, key=lambda node: node.bounds[3]), PATTERN)
    tick(android, label("notification_rule_enabled"))
    android.tap(label("crud_save"))
    android.tap(label("notification_apply_confirm"), timeout=60)
    android.wait_for_gone(label("notification_apply_confirm"))


def complete_suggestion(android: Android) -> None:
    """Open the suggestion and fill what the rule left open, as far as "Save to"."""
    android.tap_until(label("notification_inbox_complete_short"), label("crud_save"), wait=30)
    android.hide_keyboard()
    currency = field_holding(android, "Enter a currency code")
    type_into(android, currency, CURRENCY)
    android.fill(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    android.tap("−")
    android.fill(TRANSACTION_AMOUNT_KEY, AMOUNT)
    android.choose(TRANSACTION_ACCOUNT_IDENTIFIER, f"Wallet ({CURRENCY})")
    android.wait_for(label("crud_save"))
    android.hide_keyboard()
    android.choose(TRANSACTION_CATEGORY_IDENTIFIER, "Groceries")
    # Flutter's pickers open on today and now; "OK" is their own word.
    for picker in ("Choose date", "Choose time"):
        reach(android, picker)
        android.tap(picker, index=0)
        android.tap("OK")
        android.wait_for_gone("OK")


def ask_to_undo(android: Android) -> None:
    card = label("item_actions", name="Messages")
    android.tap_until(card, label("notification_processed_undo_import"))
    android.tap_until(label("notification_processed_undo_import"), label("crud_cancel"))


def test_an_import_saved_to_another_file_is_undone_only_there(
    android: Android, notification_access: None, opened_journal: Journal
) -> None:
    before = files(opened_journal)
    monitor_messages(android)
    receive_sms(android)
    check_notifications(android)
    create_rule(android)

    complete_suggestion(android)
    choose_file(android, LATEST_FILE, EARLIER_FILE)
    android.save()

    opened_journal.wait_for(
        lambda text: DESCRIPTION in text, "the imported expense", name=EARLIER_FILE
    )
    saved = files(opened_journal)
    assert {name for name in saved if saved[name] != before[name]} == {EARLIER_FILE}

    android.tap(label("notification_inbox_tab_processed"))
    ask_to_undo(android)
    android.cancel()
    time.sleep(QUIET_SECONDS)
    assert files(opened_journal) == saved

    ask_to_undo(android)
    android.tap(label("notification_inbox_undo"), index=-1)
    # Undoing reads the journal and backs it up first, which takes a while here.
    opened_journal.wait_for(
        lambda text: DESCRIPTION not in text,
        "the expense to be gone",
        timeout=60,
        name=EARLIER_FILE,
    )
    undone = files(opened_journal)
    # The removed entry leaves its blank lines behind.
    assert undone[EARLIER_FILE].rstrip() == before[EARLIER_FILE].rstrip()
    assert {name for name in undone if undone[name] != before[name]} <= {EARLIER_FILE}
    # The notification waits for review again.
    android.tap(label("notification_inbox_tab_unprocessed"))
    android.wait_for(label("notification_inbox_complete_short"), timeout=60)
