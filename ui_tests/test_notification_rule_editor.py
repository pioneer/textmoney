"""#170: rule fields follow a changed pattern, driven through a real window in both layouts.

The notification flow itself is Android-only, so the editor is opened on the running app's
page with a temporary rule store.
"""

from pathlib import Path

import pytest

from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.notification_store import NotificationStore
from app.ui.notification_rules import NotificationRuleEditor
from ui_tests.driver import Driver, label

pytestmark = pytest.mark.asyncio

STORE_FILE = "notifications.sqlite"
APP_ID = "bank.app"
RULE_ID = "rule"
BODY_KEY = "rule-body-pattern"
DATE_KEY = "rule-date-value"
TIME_KEY = "rule-time-value"
PATTERN = "Paid {amount} {currency} at {timestamp}"
CHANGED = "Paid {amount} {currency} at {date} {time}"


def initial_rule() -> Rule:
    return Rule(
        "Card payments",
        APP_ID,
        "suggest",
        body=Pattern(PATTERN),
        enabled=True,
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Wallet"),
            category=Value("Expenses:Food"),
            date=Value("timestamp", captured=True),
            time=Value("timestamp", captured=True),
        ),
    )


def open_editor(app: Driver, tmp_path: Path) -> tuple[NotificationStore, NotificationRuleEditor]:
    store = NotificationStore(tmp_path / STORE_FILE)
    store.set_app_selected(APP_ID, True)
    store.save_rule(RULE_ID, initial_rule())
    editor = NotificationRuleEditor(
        page=app.view.page,
        translate=app.view.tr,
        store=store,
        app_id=APP_ID,
        rule_id=RULE_ID,
        ledger=app.view.journal.ledger,
        today=app.view._today,
        language=lambda: app.view.language,
        show_codes=lambda: app.view.show_codes,
    )
    editor.body_pattern.key = BODY_KEY
    editor.mappings["date"][1].key = DATE_KEY
    editor.mappings["time"][1].key = TIME_KEY
    editor.open()
    return store, editor


async def test_removed_capture_marks_fields_and_a_new_choice_saves(
    app: Driver, tmp_path: Path
) -> None:
    before_journal = app.journal_bytes()
    store, editor = open_editor(app, tmp_path)
    try:
        await app.pump(500)
        await app.wait_for_text(label("notification_rule_editor"))
        before = store.rule_revision(APP_ID)

        await app.enter_text(BODY_KEY, CHANGED)
        note = label("notification_rule_captures_missing", names="{timestamp}")
        await app.wait_for_text(note)
        assert await app.count(label("notification_rule_capture_missing")) == 2
        assert editor.mappings["date"][1].error_text == label("notification_rule_capture_missing")
        assert "timestamp" not in [option.key for option in editor.mappings["date"][1].options]

        await editor.form.scroll_to(offset=1600, duration=0)
        await app.pump(300)
        await app.tap_key(DATE_KEY)
        await app.tap_option("{date}")
        assert editor.mappings["date"][1].value == "date"
        assert editor.mappings["date"][1].error_text is None
        await app.tap_key(TIME_KEY)
        await app.tap_option("{time}")
        assert editor.mappings["time"][1].value == "time"
        assert editor.mappings["time"][1].error_text is None
        await app.wait_for_gone(note)

        await app.tap_text(label("crud_save"))
        await app.wait_for_gone(label("crud_save"))
        saved = store.rules(APP_ID)
        assert len(saved) == 1
        assert saved[0].rule.enabled
        mapping = saved[0].rule.mapping
        assert mapping is not None
        assert mapping.date == Value("date", captured=True)
        assert mapping.time == Value("time", captured=True)
        assert store.rule_revision(APP_ID) != before
        assert app.journal_bytes() == before_journal
    finally:
        store.close()


async def test_cancelling_a_changed_pattern_writes_nothing(app: Driver, tmp_path: Path) -> None:
    before_journal = app.journal_bytes()
    store, editor = open_editor(app, tmp_path)
    try:
        await app.pump(500)
        await app.wait_for_text(label("notification_rule_editor"))
        before_rules = store.rules(APP_ID)
        before_revision = store.rule_revision(APP_ID)

        await app.enter_text(BODY_KEY, CHANGED)
        await app.wait_for_text(label("notification_rule_captures_missing", names="{timestamp}"))
        await app.tap_text(label("crud_cancel"))
        await app.wait_for_gone(label("notification_rule_editor"))
        await app.pump(300)

        assert store.rules(APP_ID) == before_rules
        assert store.rule_revision(APP_ID) == before_revision
        assert app.journal_bytes() == before_journal
    finally:
        store.close()
