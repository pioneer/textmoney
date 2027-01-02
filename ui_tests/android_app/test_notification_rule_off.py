"""#168: a rule saved switched off from a notification is said to be off, on Android.

The emulator delivers a synthetic SMS, so that its Messages app posts the notification.
"""

import pytest

from app.ui.notification_rules import RULE_BODY_PATTERN_IDENTIFIER, RULE_NAME_IDENTIFIER
from ui_tests.android import Android, Journal
from ui_tests.android_app.test_multi_file_notification import (
    PATTERN,
    RULE,
    check_notifications,
    monitor_messages,
    notification_access,
    receive_sms,
)
from ui_tests.android_app.test_notification_rule_fields import EDITOR, to_field
from ui_tests.driver import label

__all__ = ["notification_access"]


@pytest.mark.parametrize("leave", ["close", "back"])
def test_a_rule_saved_switched_off_is_said_to_be_off(
    android: Android, notification_access: None, opened_journal: Journal, leave: str
) -> None:
    before = opened_journal.read_bytes()
    monitor_messages(android)
    receive_sms(android)
    check_notifications(android)
    android.tap_until(label("notification_inbox_rule"), EDITOR)
    to_field(android, RULE_NAME_IDENTIFIER)
    android.fill(RULE_NAME_IDENTIFIER, RULE)
    to_field(android, RULE_BODY_PATTERN_IDENTIFIER)
    android.fill(RULE_BODY_PATTERN_IDENTIFIER, PATTERN)
    android.hide_keyboard()

    android.tap(label("crud_save"))

    android.wait_for(label("notification_rule_off_help", name=RULE), timeout=60)
    android.wait_for(label("notification_rule_off_title"))
    assert not any(
        node.matches(label("notification_apply_confirm"))
        or node.matches(label("notification_no_rule"))
        for node in android.screen()
    )
    if leave == "back":
        android.back()
    else:
        android.tap(label("notification_close"))
    android.wait_for_gone(label("notification_rule_off_title"))
    # The card is still in the inbox, unmatched.
    android.wait_for(label("notification_inbox_rule"))
    assert opened_journal.read_bytes() == before
