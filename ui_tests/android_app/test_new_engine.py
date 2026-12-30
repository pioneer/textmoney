"""#135: the new engine is used from the start, and the Settings switch goes back.

The update from a version where the switch was off cannot be set up without an older APK;
the unit and Linux tests cover it.
"""

from decimal import Decimal

from app.journal import FILENAME
from ui_tests.android import Android, Journal, Node
from ui_tests.android_app.test_example import AMOUNT, DESCRIPTION, fill_expense
from ui_tests.driver import label, money
from ui_tests.journal import BAKERY_AMOUNT, CURRENCY, OPENING_BALANCE


def engine_hint() -> str:
    keys = ("nav_settings", "beancount_section", "new_engine_setting")
    return label("refused_engine_hint", setting=" → ".join(label(key) for key in keys))


def switch(android: Android, *, on: bool) -> Node:
    """Wait for the engine switch in Settings to be in this state."""

    def found(nodes: list[Node]) -> Node | None:
        return next(
            (
                node
                for node in nodes
                if node.matches(label("new_engine_setting")) and node.checked == on
            ),
            None,
        )

    node = android.wait_until(found, f"the engine switch to be {'on' if on else 'off'}")
    assert isinstance(node, Node)
    return node


def test_a_new_install_uses_the_new_engine_and_can_go_back(
    android: Android, opened_journal: Journal
) -> None:
    fill_expense(android)
    android.save()
    saved = opened_journal.wait_for(lambda text: DESCRIPTION in text, "the new expense")
    row = label("item_actions", name=DESCRIPTION)
    balance = money(
        str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT) - Decimal(AMOUNT)), CURRENCY
    )
    android.wait_for(balance)

    # Only the new engine refuses a line holding only a star.
    refused = saved.rstrip("\n") + "\n*\n"
    android.push_text(f"{opened_journal.folder}/{FILENAME}", refused)

    # The app notices by itself, within its five-second poll.
    android.wait_for(label("refused_title"))
    android.wait_for(engine_hint())

    android.tap_until(label("nav_more"), label("nav_settings"))
    android.tap(label("nav_settings"))
    android.scroll_to(label("new_engine_setting"))
    android.tap_node(switch(android, on=True))
    switch(android, on=False)

    android.tap(label("nav_home"))
    android.wait_for(row)
    android.wait_for(balance)
    assert opened_journal.text() == refused

    # The choice is remembered: the same journal opens after a restart.
    android.restart()
    android.wait_for(row)
    assert opened_journal.text() == refused
