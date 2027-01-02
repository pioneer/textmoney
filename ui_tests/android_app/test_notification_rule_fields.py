"""#170: the fields of a notification rule follow a changed pattern, on Android.

The editor is reached from Settings with "Add rule", so no notification has to arrive.
The rules are kept inside the app, so a saved rule is checked by opening it again.
"""

from app.ui.notification_rules import (
    RULE_BODY_PATTERN_IDENTIFIER,
    RULE_NAME_IDENTIFIER,
    mapping_mode_identifier,
    mapping_value_identifier,
)
from ui_tests.android import Android, Journal, Node
from ui_tests.android_app.test_multi_file_notification import (
    monitor_messages,
    notification_access,
)
from ui_tests.driver import label

__all__ = ["notification_access"]

RULE = "Card payments"
PATTERN = "Paid {amount} {currency} at {timestamp}"
CHANGED = "Paid {amount} {currency} at {date} {time}"
ADJACENT = "Paid {amount} {currency} at {date}{time}"
MISSING = "notification_rule_capture_missing"
# Settings has "Save changes" buttons of its own, which may peek in behind the editor,
# so its title tells whether the editor is open.
EDITOR = label("notification_rule_editor")


def to_field(android: Android, identifier: str, *, up: bool = False) -> None:
    """Scroll the rule editor to a field and bring it into the upper part of the screen.

    With animations off, as on the test emulator, a field low on the screen stays behind
    the keyboard until something is typed, so `fill` would not see it take the focus.
    The keyboard also comes back when a menu closes, and a swipe across it types into
    a field.
    """
    android.wait_for(EDITOR)
    android.hide_keyboard()
    android.scroll_to_field(identifier, up=up)
    height = android.size()[1]
    target = height // 3
    previous = None
    for _ in range(6):
        center = android.wait_for_field(identifier).center[1]
        offset = center - target
        # Near enough, or the form cannot scroll any further.
        if abs(offset) < height // 8 or center == previous:
            return
        previous = center
        move = max(-height // 4, min(height // 4, offset))
        # A slow drag, so the form does not fling past the field.
        start, end = height // 2, height // 2 - move
        android.adb.shell("input", "swipe", "540", str(start), "540", str(end), "1500")


def wait_for_value(android: Android, identifier: str, value: str) -> None:
    """Wait until the field with this identifier shows `value`."""

    def shows(nodes: list[Node]) -> bool:
        field = next((node for node in nodes if node.identifier == identifier), None)
        return field is not None and any(
            node.inside(field) and value in (node.text, node.description) for node in nodes
        )

    android.wait_until(shows, f"{value!r} in {identifier!r}")


def map_from_text(android: Android, field: str, capture: str) -> None:
    to_field(android, mapping_mode_identifier(field))
    android.choose(mapping_mode_identifier(field), label("notification_rule_capture"))
    android.hide_keyboard()
    android.choose(mapping_value_identifier(field), capture)
    wait_for_value(android, mapping_value_identifier(field), capture)


def save(android: Android) -> None:
    android.tap(label("crud_save"))
    android.wait_for_gone(EDITOR)


def open_rules(android: Android) -> None:
    """From Home to the rules of the monitored app in Settings."""
    android.tap_until(label("nav_more"), label("nav_settings"))
    android.tap(label("nav_settings"))
    android.scroll_to(label("notification_settings_add_rule"))


def edit_rule(android: Android) -> None:
    card = label("item_actions", name=RULE)
    android.scroll_to(card)
    android.tap_until(card, label("notification_settings_edit"))
    android.tap_until(label("notification_settings_edit"), EDITOR)


def create_rule(android: Android) -> None:
    """A saved rule whose date and time both come from `{timestamp}`."""
    monitor_messages(android)
    android.scroll_to(label("notification_settings_add_rule"))
    android.tap_until(label("notification_settings_add_rule"), EDITOR)
    to_field(android, RULE_NAME_IDENTIFIER)
    android.fill(RULE_NAME_IDENTIFIER, RULE)
    to_field(android, RULE_BODY_PATTERN_IDENTIFIER)
    android.fill(RULE_BODY_PATTERN_IDENTIFIER, PATTERN)
    map_from_text(android, "amount", "{amount}")
    map_from_text(android, "date", "{timestamp}")
    map_from_text(android, "time", "{timestamp}")
    save(android)


def replace_pattern(android: Android, old: str, new: str) -> None:
    to_field(android, RULE_BODY_PATTERN_IDENTIFIER)
    android.fill(RULE_BODY_PATTERN_IDENTIFIER, new, replacing=old)


def check_both_marked(android: Android) -> None:
    """The summary above the fields, then a mark at Date and at Time and nowhere else."""
    android.scroll_to(label("notification_rule_captures_missing", names="{timestamp}"))
    to_field(android, mapping_value_identifier("time"))
    android.wait_for(label(MISSING), index=1)
    marks = [node for node in android.screen() if node.matches(label(MISSING))]
    assert len(marks) == 2, "only Date and Time lost their name"


def test_a_removed_name_is_marked_and_a_new_choice_is_saved(
    android: Android, notification_access: None, opened_journal: Journal
) -> None:
    before = opened_journal.read_bytes()
    create_rule(android)

    edit_rule(android)
    replace_pattern(android, PATTERN, CHANGED)
    # Neither "Test rule" nor "Save changes" was pressed.
    check_both_marked(android)

    android.choose(mapping_value_identifier("date"), "{date}")
    wait_for_value(android, mapping_value_identifier("date"), "{date}")
    to_field(android, mapping_value_identifier("time"))
    android.choose(mapping_value_identifier("time"), "{time}")
    wait_for_value(android, mapping_value_identifier("time"), "{time}")
    android.wait_for_gone(label(MISSING))

    # With no field left on the old name, it must be gone from the menu too.
    to_field(android, mapping_value_identifier("date"), up=True)
    android.tap_node(android.wait_for_field(mapping_value_identifier("date")))
    android.wait_for("{time}", index=-1)
    assert not any(node.matches("{timestamp}") for node in android.screen())
    android.tap("{date}", index=-1)
    save(android)

    android.restart()
    open_rules(android)
    edit_rule(android)
    to_field(android, RULE_BODY_PATTERN_IDENTIFIER)
    wait_for_value(android, RULE_BODY_PATTERN_IDENTIFIER, CHANGED)
    for field in ("amount", "date", "time"):
        to_field(android, mapping_value_identifier(field))
        wait_for_value(android, mapping_value_identifier(field), f"{{{field}}}")
    assert not any(node.matches(label(MISSING)) for node in android.screen())
    assert opened_journal.read_bytes() == before


def test_back_after_a_changed_pattern_keeps_the_saved_rule(
    android: Android, notification_access: None, opened_journal: Journal
) -> None:
    before = opened_journal.read_bytes()
    create_rule(android)

    edit_rule(android)
    replace_pattern(android, PATTERN, ADJACENT)
    android.wait_for(label("notification_rule_error_pattern"))
    android.fill(RULE_BODY_PATTERN_IDENTIFIER, CHANGED, replacing=ADJACENT)
    android.wait_for_gone(label("notification_rule_error_pattern"))
    check_both_marked(android)
    android.hide_keyboard()
    android.back()
    android.wait_for_gone(EDITOR)

    edit_rule(android)
    to_field(android, RULE_BODY_PATTERN_IDENTIFIER)
    wait_for_value(android, RULE_BODY_PATTERN_IDENTIFIER, PATTERN)
    to_field(android, mapping_value_identifier("time"))
    wait_for_value(android, mapping_value_identifier("time"), "{timestamp}")
    assert not any(node.matches(label(MISSING)) for node in android.screen())
    assert opened_journal.read_bytes() == before
