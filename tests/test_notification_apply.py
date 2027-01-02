import asyncio
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import flet as ft
import pytest

import app.infrastructure.notification_store as notification_store
from app.domain.ledger import Account, Category, Ledger, Posting, Transaction
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
    NotificationStoreError,
    Outcome,
    QueueItem,
)
from app.ui.dialogs import EditorDialog
from app.ui.notification_apply import _FIELDS, NotificationRuleApplication


def _walk(control: ft.Control):
    yield control
    if isinstance(control, ft.Container) and control.content is not None:
        yield from _walk(control.content)
    elif isinstance(control, ft.Column | ft.Row):
        for child in control.controls:
            yield from _walk(child)


def _recover(store: NotificationStore, item: IncomingNotification) -> int:
    return store.recover_old(
        item,
        now=201,
        confirm_possible_duplicate=True,
        evaluate=lambda _: Evaluation("unmatched"),
    )


def _pending(store: NotificationStore, key: str) -> None:
    store.intake(
        IncomingNotification("bank.app", key, 100, "v1", "Bank", "Paid 5"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
    )


def _view(
    store: NotificationStore,
    item: QueueItem,
    *,
    current_fields: dict[str, str | None] | None = None,
    ledger: Ledger | None = None,
    show_codes: bool = False,
    line_kinds: frozenset[str] = frozenset(),
    proposed: dict[str, str | None] | None = None,
    saved_rule: Rule | None = None,
) -> tuple[NotificationRuleApplication, MagicMock]:
    callback = MagicMock()
    view = NotificationRuleApplication(
        MagicMock(spec=ft.Page),
        lambda key, **values: f"{key} {values}",
        store,
        item,
        ledger=ledger,
        today=date(2026, 11, 23),
        journal_id=None,
        current_fields=current_fields,
        proposed_fields=None
        if current_fields is None
        else lambda _: current_fields | (proposed or {}),
        prefilled_fields=None if current_fields is None else {name: None for name, _ in _FIELDS},
        on_applied=callback,
        show_codes=lambda: show_codes,
        line_kinds=line_kinds,
        saved_rule=saved_rule,
    )
    return view, callback


@pytest.mark.parametrize("show_codes", [False, True])
def test_rule_application_groups_and_humanizes_detected_fields(
    tmp_path: Path, show_codes: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _pending(store, "first")
        item = store.items(("pending",))[0]
        store.save_rule(
            "purchase",
            Rule(
                "Card purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount}"),
                mapping=TransactionMapping(
                    kind=Value("expense"),
                    amount=Value("amount", captured=True),
                    account=Value("Assets:Bank:UAH"),
                    category=Value("Expenses:Subscriptions"),
                    date=Value("2026-11-23"),
                ),
            ),
        )
        ledger = Ledger(
            accounts=(Account("Assets:Bank:UAH", "Monobank UAH", ("UAH",), date(2020, 1, 1)),),
            categories=(Category("Expenses:Subscriptions", "Підписки", date(2020, 1, 1)),),
        )
        view, _callback = _view(store, item, ledger=ledger, show_codes=show_codes)
        texts = [control.value for control in _walk(view.form) if isinstance(control, ft.Text)]

        assert any((value or "").startswith("notification_apply_rule_section") for value in texts)
        assert "Card purchase" in texts
        assert any((value or "").startswith("notification_apply_fields_section") for value in texts)
        assert any("kind_expense" in (value or "") for value in texts)
        assert any("Monobank UAH" in (value or "") for value in texts)
        assert any("Підписки" in (value or "") for value in texts)
        assert any("Assets:Bank:UAH" in (value or "") for value in texts) is show_codes
        assert any("Expenses:Subscriptions" in (value or "") for value in texts) is show_codes
        assert "notification_apply_empty" not in texts
        assert (
            any((value or "").startswith("notification_apply_outcome_change") for value in texts)
            is False
        )
        assert not any(
            (value or "").startswith("notification_apply_replaces_edit") for value in texts
        )


def test_rule_application_previews_edits_and_changes_only_confirmed_item(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _pending(store, "first")
        _pending(store, "second")
        first = store.items(("pending",))[0]
        store.set_editing(first.id, True)
        first = store.items(("pending",))[0]
        store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid {x}")))
        with pytest.raises(NotificationStoreError, match="all transaction draft fields"):
            _view(store, first, current_fields={"amount": "incomplete"})
        fields: dict[str, str | None] = {name: None for name, _ in _FIELDS}
        fields["amount"] = "manually edited"
        view, callback = _view(store, first, current_fields=fields)
        texts = [control.value for control in _walk(view.form) if isinstance(control, ft.Text)]
        assert any(
            (value or "").startswith("notification_apply_removes_suggestion") for value in texts
        )
        assert any(
            (value or "").startswith("notification_apply_edits_discarded")
            and "notification_rule_amount" in (value or "")
            for value in texts
        )
        assert any((value or "").startswith("notification_apply_outcome_change") for value in texts)
        assert len(store.items(("pending",))) == 2
        asyncio.run(view._apply(MagicMock()))
        assert len(store.items(("pending",))) == 1
        assert store.items(("ignored",))[0].id == first.id
        callback.assert_called_once_with(first.id, "ignored")
    finally:
        store.close()


def test_rule_application_rejects_stale_preview_and_unconfirmed_duplicate(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _pending(store, "first")
        item = store.items(("pending",))[0]
        store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid {x}")))
        view, callback = _view(store, item)
        store.save_rule("other", Rule("Other", "bank.app", "ignore", body=Pattern("Other")))
        asyncio.run(view._apply(MagicMock()))
        assert view.status.value.startswith("notification_apply_failed")
        assert store.count(("pending",)) == 1
        callback.assert_not_called()

        store.reset_history(200)
        # Only a second recovery under one key stays a possible duplicate.
        _recover(store, IncomingNotification("bank.app", "old", 99, "v1", "Bank", "Other"))
        old = IncomingNotification("bank.app", "old", 100, "v1", "Bank", "Paid 5")
        item_id = _recover(store, old)
        uncertain = store.items(("uncertain",))[0]
        assert uncertain.id == item_id
        view, callback = _view(store, uncertain)
        asyncio.run(view._apply(MagicMock()))
        assert store.count(("uncertain",)) == 1
        view.confirm_duplicate.value = True
        asyncio.run(view._apply(MagicMock()))
        assert store.count(("uncertain",)) == 0
        callback.assert_called_once_with(item_id, "ignored")
    finally:
        store.close()


def test_rule_application_from_a_card_shows_the_transition_and_the_new_fee(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "first", 100, "v1", "Bank", "Paid 5"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        item = store.items(("unmatched",))[0]
        store.save_rule(
            "purchase",
            Rule(
                "Card purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount}"),
                mapping=TransactionMapping(
                    amount=Value("amount", captured=True),
                    fee=Value("2"),
                    fee_mode=Value("added"),
                ),
            ),
        )

        view, _callback = _view(store, item)
        texts = [
            control.value or "" for control in _walk(view.form) if isinstance(control, ft.Text)
        ]

        assert any(
            value.startswith("notification_apply_outcome_change")
            and "notification_inbox_status_unmatched" in value
            and "notification_inbox_status_pending" in value
            for value in texts
        )
        assert any(value.startswith("transfer_fee") and ": 2" in value for value in texts)
        assert not any(value.startswith("notification_apply_replaces_edit") for value in texts)
        assert not any(value.startswith("notification_apply_changes_section") for value in texts)
        assert store.count(("unmatched",)) == 1


def _suggesting_item(store: NotificationStore) -> QueueItem:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        IncomingNotification("bank.app", "first", 100, "v1", "Bank", "Paid 5"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation("unmatched"),
    )
    (item,) = store.items(("unmatched",))
    store.save_rule(
        "purchase",
        Rule(
            "Card purchase",
            "bank.app",
            "suggest",
            body=Pattern("Paid {amount}"),
            mapping=TransactionMapping(
                kind=Value("expense"), amount=Value("amount", captured=True)
            ),
        ),
    )
    return item


def _fields(**values: str) -> dict[str, str | None]:
    return {name: None for name, _ in _FIELDS} | values


@pytest.mark.parametrize("changes", [True, False], ids=["with changes", "no changes"])
def test_a_pending_draft_with_lines_says_the_split_stays(tmp_path: Path, changes: bool) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _suggesting_item(store)
        current = _fields(kind="expense", amount="5")
        view, _callback = _view(
            store,
            item,
            current_fields=current,
            line_kinds=frozenset({"expense"}),
            proposed={"amount": "7"} if changes else None,
        )
        texts = _texts(view)

        assert "notification_apply_lines_kept {}" in texts
        assert any(value.startswith("notification_apply_change") for value in texts) is changes
        assert ("notification_apply_no_changes {}" in texts) is not changes


def test_a_draft_of_a_type_without_lines_does_not_mention_the_split(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _suggesting_item(store)
        view, _callback = _view(
            store,
            item,
            current_fields=_fields(kind="expense", amount="5"),
            line_kinds=frozenset({"income"}),
        )

        assert "notification_apply_lines_kept {}" not in _texts(view)


def test_removing_the_suggestion_names_the_split_among_the_discarded_edits(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _suggesting_item(store)
        store.save_rule("purchase", Rule("Noise", "bank.app", "ignore", body=Pattern("Paid {x}")))
        view, _callback = _view(
            store,
            item,
            current_fields=_fields(kind="expense", amount="5"),
            line_kinds=frozenset({"expense"}),
        )

        warnings = [
            value
            for value in _texts(view)
            if value.startswith("notification_apply_edits_discarded")
        ]
        # No field was edited, yet the split would be lost.
        assert len(warnings) == 1 and "split_categories" in warnings[0]


def _texts(view: NotificationRuleApplication) -> list[str]:
    return [control.value or "" for control in _walk(view.form) if isinstance(control, ft.Text)]


def test_rule_application_leads_with_the_rule_and_names_the_one_it_replaces(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "promo", 100, "v1", "Bank", "Promo"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("ignored", "Old"),
        )
        store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern("Promo")))
        (item,) = store.items(("ignored",))
        view, _callback = _view(store, item)
        heading = next(
            control
            for control in _walk(view.form)
            if isinstance(control, ft.Text) and control.value == "New"
        )
        texts = _texts(view)

        assert heading.size == 16 and heading.weight == ft.FontWeight.W_600
        assert "notification_recent_previous_rule {'name': 'Old'}" in texts
        assert not any(value.startswith("notification_apply_outcome_change") for value in texts)

        # The same rule replaces nothing, so no previous rule is named.
        store.save_rule("new", Rule("Old", "bank.app", "ignore", body=Pattern("Promo")))
        view, _callback = _view(store, item)
        assert not any(
            value.startswith("notification_recent_previous_rule") for value in _texts(view)
        )


def _dated_purchase_rule(store: NotificationStore) -> None:
    store.save_rule(
        "purchase",
        Rule(
            "Card purchase",
            "bank.app",
            "suggest",
            body=Pattern("Paid {amount}"),
            mapping=TransactionMapping(
                amount=Value("amount", captured=True),
                currency=Value("EUR"),
                date=Value("2026-11-20"),
            ),
        ),
    )


def _ledger_with(count: int) -> Ledger:
    """``count`` matching entries alternating between the suggested day and the day before,
    beside one two days earlier that does not count."""
    opened = date(2020, 1, 1)
    suggested = date(2026, 11, 20)
    return Ledger(
        accounts=(Account("Assets:Bank", "Bank", ("EUR",), opened),),
        categories=(Category("Expenses:Food", "Food", opened),),
        transactions=tuple(
            Transaction(
                identifier,
                occurred,
                f"{occurred.isoformat()}T00:00:00",
                "Shop",
                "Purchase",
                (
                    Posting("Assets:Bank", Decimal("-5"), "EUR"),
                    Posting("Expenses:Food", Decimal("5"), "EUR"),
                ),
                "expense",
            )
            for identifier, occurred in (
                *(
                    (f"entry-{index}", suggested - timedelta(days=index % 2))
                    for index in range(count)
                ),
                ("too-early", suggested - timedelta(days=2)),
            )
        ),
    )


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_possible_duplicate_applies_an_existing_rule_only_after_acknowledgement(
    tmp_path: Path, matches: int
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _dated_purchase_rule(store)
        store.reset_history(200)
        _recover(store, IncomingNotification("bank.app", "key", 99, "v1", "Bank", "Other"))
        _recover(store, IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5"))
        (item,) = store.items(("uncertain",))

        view, callback = _view(store, item, ledger=_ledger_with(matches))
        texts = _texts(view)

        assert any(value.startswith("notification_apply_duplicate_section") for value in texts)
        assert any(value.startswith("notification_inbox_recovered_seen") for value in texts)
        if matches:
            noun = "transaction" if matches == 1 else "transactions"
            assert (
                f"Your journal has {matches} {noun} with this amount within a day of this date."
                in texts
            )
        else:
            assert any(value.startswith("notification_apply_journal_no_matches") for value in texts)
        assert view.confirm_duplicate.visible and view.apply.disabled
        asyncio.run(view._apply(MagicMock()))
        assert store.count(("uncertain",)) == 1
        view.confirm_duplicate.value = True
        view._changed(MagicMock())
        assert not view.apply.disabled
        asyncio.run(view._apply(MagicMock()))
        (suggestion,) = store.items(("pending",))
        assert suggestion.id == item.id and suggestion.rule_name == "Card purchase"
        callback.assert_called_once_with(item.id, "pending")


def test_journal_is_not_reported_on_when_the_draft_cannot_be_searched(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule(
                "Card purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount}"),
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        store.reset_history(200)
        _recover(store, IncomingNotification("bank.app", "key", 99, "v1", "Bank", "Other"))
        _recover(store, IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5"))
        (item,) = store.items(("uncertain",))

        view, _callback = _view(store, item, ledger=_ledger_with(1))

        assert not any("journal" in value for value in _texts(view))


def _reposted(store: NotificationStore) -> QueueItem:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    _dated_purchase_rule(store)
    for posted in (99, 100):
        store.intake(
            IncomingNotification("bank.app", "key", posted, "v1", "Bank", "Paid 5"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Card purchase", draft={"amount": "5"}),
        )
    (item,) = store.items(("pending",))
    assert item.repost_count == 1
    return item


def _split_view(
    store: NotificationStore, item: QueueItem
) -> tuple[NotificationRuleApplication, MagicMock]:
    callback = MagicMock()
    page = MagicMock(spec=ft.Page)
    page.width = 360
    view = NotificationRuleApplication(
        page,
        lambda key, **values: f"{key} {values}",
        store,
        item,
        ledger=_ledger_with(1),
        today=date(2026, 11, 23),
        journal_id=None,
        current_fields=None,
        on_applied=callback,
        split=True,
        now=lambda: 102,
    )
    return view, callback


def test_split_adds_a_separate_item_only_after_acknowledged_confirmation(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _reposted(store)
        view, callback = _split_view(store, item)
        dialog = view.open()
        texts = _texts(view)

        assert str(dialog.title).startswith("notification_split_title")
        assert any(value.startswith("notification_split_help") for value in texts)
        assert not any(value.startswith("notification_apply_help") for value in texts)
        assert not any(value.startswith("notification_apply_outcome_change") for value in texts)
        assert not any(value.startswith("notification_recent_previous_rule") for value in texts)
        assert any(value.startswith("notification_inbox_posted_again") for value in texts)
        assert "Your journal has 1 transaction with this amount within a day of this date." in texts
        assert str(view.apply.content).startswith("notification_split_confirm")
        assert view.confirm_duplicate.visible and view.apply.disabled
        asyncio.run(view._apply(MagicMock()))
        asyncio.run(view._cancel(MagicMock()))
        assert store.items(("pending",)) == (item,)
        callback.assert_not_called()

        view, callback = _split_view(store, item)
        view.confirm_duplicate.value = True
        asyncio.run(view._apply(MagicMock()))

        original, added = store.items(("pending",))
        assert original.id == item.id and original.repost_count == 0
        assert added.previous_id == item.id and added.draft is not None
        assert added.draft["amount"] == "5"
        callback.assert_called_once_with(added.id, "pending")


@pytest.mark.parametrize(
    ("change", "status"),
    [("link", "notification_apply_failed"), ("capacity", "notification_inbox_capacity")],
)
def test_split_refusals_keep_the_dialog_and_write_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str, status: str
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _reposted(store)
        view, callback = _split_view(store, item)
        view.confirm_duplicate.value = True
        if change == "link":
            store.intake(
                IncomingNotification("bank.app", "key", 101, "v1", "Bank", "Paid 5"),
                now=102,
                source="manual",
                evaluate=lambda _: Evaluation("unmatched"),
            )
        else:
            monkeypatch.setattr(notification_store, "MAX_PENDING", 1)

        asyncio.run(view._apply(MagicMock()))

        assert str(view.status.value).startswith(status)
        assert store.count(("pending",)) == 1
        callback.assert_not_called()
        cast(MagicMock, view.page).pop_dialog.assert_not_called()


def _saved(store: NotificationStore, rule_id: str, pattern: str, *, enabled: bool) -> Rule:
    rule = Rule(f"Rule {rule_id}", "bank.app", "suggest", body=Pattern(pattern), enabled=enabled)
    store.save_rule(rule_id, rule)
    return rule


def _waiting(store: NotificationStore, status: Outcome) -> QueueItem:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation(status),
    )
    return store.items((status,))[0]


def _off_note(view: NotificationRuleApplication) -> list[str]:
    return [text for text in _texts(view) if text.startswith("notification_rule_off_help")]


@pytest.mark.parametrize("status", ["unmatched", "uncertain"])
def test_a_switched_off_rule_that_fits_is_only_named_as_off(
    tmp_path: Path, status: Outcome
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        rule = _saved(store, "off", "Paid {amount}", enabled=False)
        if status == "uncertain":
            store.set_mode("manual")
            store.set_app_selected("bank.app", True)
            store.reset_history(200)
            # Only a second recovery under one key stays a possible duplicate.
            for posted in (99, 100):
                _recover(
                    store,
                    IncomingNotification("bank.app", "key", posted, "v1", "Bank", "Paid 5"),
                )
            (item,) = store.items(("uncertain",))
        else:
            item = _waiting(store, status)

        view, callback = _view(store, item, saved_rule=rule)
        dialog = view.open()

        assert not isinstance(dialog, EditorDialog)
        assert _texts(view) == ["notification_rule_off_help {'name': 'Rule off'}"]
        assert dialog.title == "notification_rule_off_title {}"
        assert view.cancel.content == "notification_close {}"
        assert view.apply not in list(_dialog_buttons(dialog))
        asyncio.run(view._cancel(MagicMock()))
        callback.assert_not_called()
        assert store.items((status,))[0].snapshot == item.snapshot


def _dialog_buttons(dialog: ft.AlertDialog):
    pending = [dialog.content, *(dialog.actions or [])]
    while pending:
        control = pending.pop()
        if isinstance(control, ft.TextButton):
            yield control
        for name in ("content", "controls"):
            child = getattr(control, name, None)
            if isinstance(child, list):
                pending.extend(child)
            elif isinstance(child, ft.Control):
                pending.append(child)


@pytest.mark.parametrize(
    ("pattern", "other"),
    [("Received {amount}", False), ("Paid {amount}", True)],
    ids=["does-not-fit", "another-rule-matches"],
)
def test_a_switched_off_rule_is_named_above_what_still_applies(
    tmp_path: Path, pattern: str, other: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _waiting(store, "unmatched")
        if other:
            _saved(store, "on", "Paid {amount}", enabled=True)
        rule = _saved(store, "off", pattern, enabled=False)

        view, _callback = _view(store, item, saved_rule=rule)
        view.page.width = 360
        dialog = view.open()

        assert _off_note(view) == ["notification_rule_off_help {'name': 'Rule off'}"]
        assert any(text.startswith("notification_apply_rule_section") for text in _texts(view))
        assert view.apply in list(_dialog_buttons(dialog))


def test_a_switched_off_rule_still_offers_to_remove_a_suggestion(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _waiting(store, "unmatched")
        store.apply_evaluation(
            item.id, item.snapshot, Evaluation("pending", "Gone", draft={"amount": "5"})
        )
        (item,) = store.items(("pending",))
        rule = _saved(store, "off", "Paid {amount}", enabled=False)

        view, callback = _view(store, item, saved_rule=rule)

        assert _off_note(view)
        assert view.cancel.content == "crud_cancel {}"
        asyncio.run(view._apply(MagicMock()))
        callback.assert_called_once_with(item.id, "unmatched")


def test_a_switched_on_rule_is_offered_without_a_note(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        item = _waiting(store, "unmatched")
        rule = _saved(store, "on", "Paid {amount}", enabled=True)

        view, callback = _view(store, item, saved_rule=rule)

        assert not _off_note(view)
        asyncio.run(view._apply(MagicMock()))
        callback.assert_called_once_with(item.id, "pending")
