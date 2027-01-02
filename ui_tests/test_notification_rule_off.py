"""#168: saving a switched-off rule from a notification says it is off, in both layouts.

The inbox is Android-only, so the card's **Create rule** action is called on the running
app with a temporary notification store.
"""

from collections.abc import Iterator
from pathlib import Path

import flet as ft
import pytest

from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
)
from app.ui import finance
from app.ui.notification_rules import NotificationRuleEditor
from ui_tests.driver import Driver, label

pytestmark = pytest.mark.asyncio

APP_ID = "bank.app"
MESSAGE = "Paid 9.50 EUR at synthetic kiosk"
PATTERN = "Paid {amount} EUR at synthetic kiosk"
RULE = "Kiosk rule"
NAME_KEY = "rule-name"
BODY_KEY = "rule-body-pattern"
ENABLED_KEY = "rule-enabled"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NotificationStore]:
    """One notification that no rule matches yet."""
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_mode("manual")
    store.set_app_selected(APP_ID, True)
    store.intake(
        IncomingNotification(APP_ID, "key", 100, "v1", "Synthetic bank", MESSAGE),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation("unmatched"),
    )
    yield store
    store.close()


async def create_rule(
    app: Driver, store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> NotificationRuleEditor:
    """Open what **Create rule** on the card opens, and key the fields typed into."""
    editors: list[NotificationRuleEditor] = []
    show = NotificationRuleEditor.open

    def keyed(editor: NotificationRuleEditor) -> object:
        editor.name.key = NAME_KEY
        editor.body_pattern.key = BODY_KEY
        editor.enabled.key = ft.ScrollKey(ENABLED_KEY)
        editors.append(editor)
        return show(editor)

    monkeypatch.setattr(NotificationRuleEditor, "open", keyed)
    # Only an Android folder has an identity; the preview asks for one.
    monkeypatch.setattr(finance, "journal_identity", lambda _: "a" * 64)
    app.view.notification_store = store
    (item,) = store.items(("unmatched",))
    app.view._notification_rule_editor(item)
    app.view.page.update()
    await app.wait_for_text(label("notification_rule_editor"))
    await app.pump(500)
    return editors[0]


async def fill_rule(app: Driver) -> None:
    await app.enter_text(NAME_KEY, RULE)
    await app.enter_text(BODY_KEY, PATTERN)


async def test_saving_a_switched_off_rule_says_how_to_turn_it_on(
    app: Driver, store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    before_journal = app.journal_bytes()
    (before,) = store.items(("unmatched",))
    await create_rule(app, store, monkeypatch)
    await fill_rule(app)

    await app.tap_text(label("crud_save"))

    await app.wait_for_text(label("notification_rule_off_title"))
    await app.wait_for_text(label("notification_rule_off_help", name=RULE))
    assert await app.count(label("notification_no_rule")) == 0
    assert await app.count(label("notification_apply_confirm")) == 0
    await app.tap_text(label("notification_close"))
    await app.wait_for_gone(label("notification_rule_off_title"))

    (entry,) = store.rules(APP_ID)
    assert not entry.rule.enabled
    (after,) = store.items(("unmatched",))
    assert after.review_snapshot == before.review_snapshot
    assert app.journal_bytes() == before_journal


async def test_saving_a_switched_on_rule_still_offers_to_apply_it(
    app: Driver, store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    before_journal = app.journal_bytes()
    editor = await create_rule(app, store, monkeypatch)
    await fill_rule(app)
    await editor.form.scroll_to(scroll_key=ENABLED_KEY, duration=0)
    await app.pump(300)
    await app.tap_text(label("notification_rule_enabled"))
    assert editor.enabled.value

    await app.tap_text(label("crud_save"))

    await app.wait_for_text(label("notification_apply_title"))
    assert await app.count(label("notification_rule_off_help", name=RULE)) == 0
    await app.tap_text(label("notification_apply_confirm"))
    await app.wait_for_gone(label("notification_apply_title"))

    assert store.count(("pending",)) == 1
    assert app.journal_bytes() == before_journal


async def test_cancelling_the_new_rule_writes_nothing(
    app: Driver, store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    before_journal = app.journal_bytes()
    (before,) = store.items(("unmatched",))
    await create_rule(app, store, monkeypatch)
    await fill_rule(app)

    await app.tap_text(label("crud_cancel"))

    await app.wait_for_gone(label("notification_rule_editor"))
    await app.pump(300)
    assert not store.rules(APP_ID)
    (after,) = store.items(("unmatched",))
    assert after.review_snapshot == before.review_snapshot
    assert app.journal_bytes() == before_journal
