import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest

import app.infrastructure.notification_store as notification_store
import app.ui.notification_inbox as notification_inbox
from app.domain.ledger import Account, Category, Ledger, Posting, Transaction
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationApp,
    NotificationBridgeError,
)
from app.localization import format_epoch_compact
from app.ui.notification_duplicates import NotificationDuplicateSheet
from app.ui.notification_inbox import NotificationInbox, NotificationRecentPreview
from app.ui.notification_old_history import NotificationOldHistory


def _inbox(store: NotificationStore) -> tuple[NotificationInbox, MagicMock, MagicMock]:
    bridge = MagicMock(spec=AndroidNotifications)
    bridge.active = AsyncMock(
        return_value=(IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),)
    )
    review = MagicMock()
    inbox = NotificationInbox(
        lambda key, **values: key,
        bridge,
        store,
        page=MagicMock(),
        journal=lambda: None,
        on_review=review,
        on_rules=lambda item: None,
        on_recovery=lambda item: None,
        on_settings=lambda: None,
        on_changed=lambda: None,
        now=lambda: 101,
        today=lambda: date(2026, 11, 23),
    )
    return inbox, bridge, review


def _walk(control: ft.Control):
    yield control
    if isinstance(control, ft.Container | ft.SelectionArea):
        if control.content is not None:
            yield from _walk(control.content)
    elif isinstance(control, ft.Column | ft.Row):
        for child in control.controls:
            yield from _walk(child)


def _buttons(
    control: ft.Control, label: str
) -> list[ft.Button | ft.TextButton | ft.OutlinedButton]:
    return [
        child
        for child in _walk(control)
        if isinstance(child, ft.Button | ft.TextButton | ft.OutlinedButton)
        and child.content == label
    ]


def _processed_buttons(control: ft.Control) -> list[ft.Button | ft.TextButton | ft.OutlinedButton]:
    return _buttons(control, "notification_inbox_mark_processed")


def _click(control: ft.Button | ft.TextButton | ft.OutlinedButton | ft.Container) -> None:
    handler = control.on_click
    assert handler is not None
    cast(Callable[[ft.Event], object], handler)(ft.Event(name="click", control=control))


def _shown_discard_dialog(inbox: NotificationInbox) -> tuple[ft.AlertDialog, ft.TextButton]:
    """Return the last confirmation and its body button that discards without saving."""
    dialog = cast(MagicMock, inbox.page).show_dialog.call_args.args[0]
    assert isinstance(dialog, ft.AlertDialog) and isinstance(dialog.content, ft.Column)
    discard = dialog.content.controls[-1]
    assert isinstance(discard, ft.TextButton)
    assert discard.content == "notification_discard_confirm"
    return dialog, discard


def _dialog_texts(dialog: ft.AlertDialog) -> list[str]:
    assert dialog.content is not None
    return [control.value for control in _walk(dialog.content) if isinstance(control, ft.Text)]


def _needs_input(control: ft.Control) -> list[ft.Container]:
    return [
        child
        for child in _walk(control)
        if isinstance(child, ft.Container)
        and child.bgcolor == ft.Colors.ERROR_CONTAINER
        and child.on_click is not None
    ]


def test_inbox_only_checks_on_command_and_counts_pending(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule(
                "Purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount} EUR"),
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        inbox, bridge, review = _inbox(store)
        bridge.active.assert_not_awaited()
        assert inbox.pending_count() == 0
        asyncio.run(inbox._check(MagicMock()))
        assert inbox.pending_count() == 1
        assert store.last_checked() == 101
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        inbox._review(event)
        review.assert_called_once_with(event.control.data)
        assert inbox.pending_count() == 1
        asyncio.run(inbox._check(MagicMock()))
        assert inbox.pending_count() == 1
        inbox._discard(event.control.data)
        assert inbox.pending_count() == 0
        assert len(store.items(("skipped",))) == 1
    finally:
        store.close()


def test_inbox_check_surfaces_unmatched_notifications_as_unprocessed(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
        )
        inbox.tab = "processed"

        asyncio.run(inbox._check(MagicMock()))

        assert inbox.tab == "unprocessed"
        assert list(inbox.tab_items) == ["unprocessed", "processed"]
        assert inbox.tabs.length == 2
        assert inbox.tab_items["unprocessed"].label == "notification_inbox_tab_unprocessed (1)"
        assert inbox.tab_items["processed"].label == "notification_inbox_tab_processed"
        assert inbox.tabs.selected_index == 0
        assert store.count(("unmatched",)) == 1
        assert len(inbox.content.controls) == 1
        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container)
        assert card.border is not None and card.border_radius == 12
        assert card.bgcolor == ft.Colors.SURFACE
    finally:
        store.close()


def test_opening_or_checking_applies_new_rules_to_retained_notifications(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        inbox, _bridge, _review = _inbox(store)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule(
            "purchase",
            Rule(
                "Purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount} EUR"),
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        inbox.tab = "processed"

        inbox.apply_current_rules()

        assert inbox.tab == "unprocessed"
        assert store.count(("pending",)) == 1
        assert store.count(("unmatched",)) == 0
    finally:
        store.close()


def test_inbox_card_is_compact_named_and_actions_match_state(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", " UKRSIB online ", " Paid 299 UAH "),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                rule_name="Card purchase",
                draft={
                    "amount": "299.00",
                    "currency": "UAH",
                    "fee": "2.50",
                    "fee_currency": "UAH",
                    "fee_mode": "added",
                    "account": "Assets:Bank:UKRSIB:UAH",
                    "category": "Expenses:Subscriptions",
                },
            ),
        )
        inbox, _bridge, _review = _inbox(store)
        journal = MagicMock()
        journal.ready = True
        journal.ledger = Ledger(
            accounts=(
                Account(
                    "Assets:Bank:UKRSIB:UAH",
                    "Monobank UAH",
                    "UAH",
                    date(2020, 1, 1),
                ),
            ),
            categories=(Category("Expenses:Subscriptions", "Підписки", date(2020, 1, 1)),),
        )
        inbox.journal = lambda: journal
        inbox.apps = lambda: (
            NotificationApp(
                "bank.app",
                "UKRSIB online",
                b"\x89PNG\r\n\x1a\nimage",
            ),
        )
        inbox.render()

        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container)
        assert card.border is not None and card.border_radius == 12
        controls = list(_walk(card))
        app_images = [control for control in controls if isinstance(control, ft.Image)]
        assert len(app_images) == 1 and app_images[0].width == 24
        texts = [control.value for control in controls if isinstance(control, ft.Text)]
        assert " UKRSIB online " not in texts
        assert " Paid 299 UAH " not in texts
        assert "UKRSIB online" in texts and "Paid 299 UAH" in texts
        rule_row = next(
            control
            for control in controls
            if isinstance(control, ft.Row)
            and any(
                isinstance(child, ft.Text) and child.value == "notification_inbox_rule_label"
                for child in control.controls
            )
        )
        rule_name = rule_row.controls[1]
        assert isinstance(rule_name, ft.Text) and rule_name.weight == ft.FontWeight.W_600
        source_surface = next(
            control
            for control in controls
            if isinstance(control, ft.Container) and control.bgcolor == ft.Colors.SURFACE_DIM
        )
        assert isinstance(source_surface.content, ft.SelectionArea)
        assert isinstance(source_surface.content.content, ft.Column)
        assert source_surface.content.content.spacing == 0
        assert "notification_inbox_match_caught" in texts
        assert any("Monobank UAH (Assets:Bank:UKRSIB:UAH)" in value for value in texts)
        assert any("Підписки (Expenses:Subscriptions)" in value for value in texts)
        assert any("notification_rule_amount: 299.00 UAH" in value for value in texts)
        assert any("transfer_fee: 2.50 UAH" in value for value in texts)
        assert not any(isinstance(control, ft.IconButton) for control in controls)
        primary = _buttons(card, "notification_inbox_review")
        assert len(primary) == 1 and isinstance(primary[0], ft.FilledButton)
        assert len(_processed_buttons(card)) == 1

        store.apply_evaluation(
            store.items(("pending",))[0].id,
            store.items(("pending",))[0].snapshot,
            Evaluation("unmatched"),
        )
        inbox.render()
        unmatched_card = inbox.content.controls[0]
        assert isinstance(unmatched_card, ft.Container)
        assert unmatched_card.bgcolor == ft.Colors.SURFACE
        assert inbox._status_colors("unmatched") == (
            ft.Colors.ERROR_CONTAINER,
            ft.Colors.ON_ERROR_CONTAINER,
        )
        unmatched_actions = [
            control for control in _walk(unmatched_card) if isinstance(control, ft.IconButton)
        ]
        assert [action.tooltip for action in unmatched_actions] == ["notification_inbox_rule"]
        assert all(
            action.size_constraints is not None
            and action.size_constraints.min_width == 40
            and action.size_constraints.min_height == 40
            for action in unmatched_actions
        )
        ignored = ft.Container()
        inbox._style_card(ignored, "ignored")
        assert ignored.bgcolor == ft.Colors.SURFACE_DIM
    finally:
        store.close()


def test_inbox_card_drops_blank_lines_from_notification_text(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification(
                "bank.app",
                "key",
                100,
                "v1",
                "UKRSIB online\n\nPurchase done",
                "Dovidka 729\n\nSuma 299 UAH\n",
            ),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        inbox, _bridge, _review = _inbox(store)

        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container)
        texts = [control.value for control in _walk(card) if isinstance(control, ft.Text)]
        assert "UKRSIB online\nPurchase done" in texts
        assert "Dovidka 729\nSuma 299 UAH" in texts
        assert all("\n\n" not in value for value in texts if isinstance(value, str))
    finally:
        store.close()


def test_inbox_card_source_text_reserves_no_empty_lines_and_stays_selectable(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        inbox, _bridge, _review = _inbox(store)

        area = next(
            control
            for control in _walk(inbox.content.controls[0])
            if isinstance(control, ft.SelectionArea)
        )
        texts = [control for control in _walk(area) if isinstance(control, ft.Text)]

        assert [(text.value, text.max_lines) for text in texts] == [("Bank", 2), ("Paid", 4)]
        # Flet's selectable text always occupies max_lines, drawing empty lines in the card.
        assert not any(text.selectable for text in texts)


def test_caught_pending_offers_mark_processed_even_with_draft_errors(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                rule_name="Card purchase",
                draft={"amount": "5.00", "currency": "EUR", "errors": [["category", "unknown"]]},
            ),
        )
        inbox, _bridge, _review = _inbox(store)
        inbox.render()

        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container)
        texts = [control.value for control in _walk(card) if isinstance(control, ft.Text)]
        assert any("notification_rule_category" in value for value in texts)
        assert len(_processed_buttons(card)) == 1
    finally:
        store.close()


def test_inbox_has_operations_back_action(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        inbox, _bridge, _review = _inbox(store)
        operations = MagicMock()
        inbox.on_operations = operations
        handler = inbox.operations.on_click
        assert handler is not None
        cast(Callable[[ft.Event], object], handler)(
            ft.Event(name="click", control=inbox.operations)
        )
        operations.assert_called_once_with()
        assert inbox.operations.content == "nav_transactions"
    finally:
        store.close()


def test_pending_duplicate_row_opens_sheet_before_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", " Paid "),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Card purchase",
                {
                    "amount": "299.00",
                    "currency": "UAH",
                    "account": "Assets:Bank:UAH",
                    "date": "2026-11-28",
                    "time": "23:52",
                },
            ),
        )
        transaction = Transaction(
            "journal-entry",
            date(2026, 11, 28),
            "2026-11-28T00:00:00",
            "YouTube",
            "Subscription",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=False,
        )
        journal = MagicMock()
        journal.ready = True
        journal.ledger = Ledger(
            accounts=(Account("Assets:Bank:UAH", "Main account", "UAH", date(2020, 1, 1)),),
            transactions=(transaction,),
        )
        inbox, _bridge, _review = _inbox(store)
        inbox.journal = lambda: journal
        inbox.render()
        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container)
        content = list(_walk(card))
        duplicate_rows = [
            control
            for control in content
            if isinstance(control, ft.Container) and isinstance(control.data, tuple)
        ]
        assert len(duplicate_rows) == 1
        opened = MagicMock()
        monkeypatch.setattr(
            notification_inbox.NotificationDuplicateSheet,
            "open",
            opened,
        )
        _click(_buttons(card, "notification_inbox_review")[0])
        opened.assert_called_once()
        _click(_processed_buttons(card)[0])
        assert opened.call_count == 2
        _review.assert_not_called()
        cast(MagicMock, inbox.page).show_dialog.assert_not_called()
        assert store.count(("pending",)) == 1

        inbox._duplicate_changed()
        assert inbox.notice == "notification_inbox_marked_processed"
    finally:
        store.close()


def test_duplicate_sheet_marks_entered_or_continues_import(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                draft={"amount": "299.00", "currency": "UAH"},
            ),
        )
        item = store.items(("pending",))[0]
        transaction = Transaction(
            "journal-entry",
            date(2026, 11, 28),
            "2026-11-28T00:00:00",
            "YouTube",
            "",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=False,
        )
        another = Transaction(
            "other-entry",
            date(2026, 11, 28),
            "2026-11-28T23:52:00",
            "YouTube Premium",
            "",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=True,
        )
        ledger = Ledger(
            accounts=(Account("Assets:Bank:UAH", "Main account", "UAH", date(2020, 1, 1)),),
            transactions=(transaction, another),
        )
        matches = notification_inbox.notification_duplicates(
            ledger,
            {"date": "2026-11-28", "amount": "299", "currency": "UAH"},
        )
        page = MagicMock(spec=ft.Page)
        reviewed = MagicMock()
        changed = MagicMock()
        sheet = NotificationDuplicateSheet(
            page,
            lambda key, **values: key,
            store,
            item,
            matches,
            {"Assets:Bank:UAH": "Main account"},
            language=lambda: "uk",
            on_review=reviewed,
            on_changed=changed,
        )
        single = NotificationDuplicateSheet(
            page,
            lambda key, **values: key,
            store,
            item,
            matches[:1],
            {"Assets:Bank:UAH": "Main account"},
            language=lambda: "uk",
            on_review=reviewed,
            on_changed=changed,
        )
        assert (
            len(
                [
                    control
                    for control in _walk(single.sheet.content)
                    if isinstance(control, ft.Container)
                    and control.border is not None
                    and isinstance(control.content, ft.Column)
                ]
            )
            == 1
        )
        text = [
            control.value for control in _walk(sheet.sheet.content) if isinstance(control, ft.Text)
        ]
        assert any("notification_duplicate_no_time" in (value or "") for value in text)
        candidate_cards = [
            control
            for control in _walk(sheet.sheet.content)
            if isinstance(control, ft.Container)
            and control.border is not None
            and isinstance(control.content, ft.Column)
        ]
        assert len(candidate_cards) == 2
        asyncio.run(sheet._mark_entered(MagicMock()))
        assert store.count(("skipped",)) == 1
        changed.assert_called_once_with()
        page.pop_dialog.assert_called_once()

        reviewed.reset_mock()
        asyncio.run(sheet._import_separate(MagicMock()))
        reviewed.assert_called_once_with(item)
    finally:
        store.close()


def test_inbox_reports_access_failure_and_stale_skip(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid {amount} EUR")),
        )
        inbox, bridge, _review = _inbox(store)
        asyncio.run(inbox._check(MagicMock()))
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key", 100, "v2", "Bank", "Paid 6 EUR"),
        )
        asyncio.run(inbox._check(MagicMock()))
        inbox._discard(event.control.data)
        assert inbox.pending_count() == 1
        assert inbox.status.value == "notification_inbox_changed"
        bridge.active.side_effect = NotificationBridgeError("access_required")
        asyncio.run(inbox._check(MagicMock()))
        assert inbox.status.value == "notification_inbox_access_error"
        assert store.last_checked() == 101
    finally:
        store.close()


def test_caught_notification_can_be_marked_processed(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Purchase",
                draft={"amount": "5", "errors": []},
            ),
        )
        inbox, _bridge, review = _inbox(store)

        _click(_processed_buttons(inbox.content)[0])

        assert store.count(("pending",)) == 1
        dialog, discard = _shown_discard_dialog(inbox)
        texts = _dialog_texts(dialog)
        assert "notification_discard_ready" in texts
        assert "notification_discard_incomplete" not in texts
        assert "notification_discard_erase" in texts
        submit = dialog.actions[-1]
        assert isinstance(submit, ft.TextButton)
        assert submit.content == "notification_inbox_review"

        _click(discard)

        assert store.count(("pending",)) == 0
        assert store.count(("skipped",)) == 1
        assert inbox.notice == "notification_inbox_marked_processed"
        review.assert_not_called()


def _incomplete_suggestion(store: NotificationStore, version: str = "v1") -> None:
    store.intake(
        IncomingNotification("bank.app", "key", 100, version, "Bank", f"Paid 5 EUR {version}"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation(
            "pending",
            "Purchase",
            {"amount": "5.00", "currency": "EUR", "errors": [("category", "Required for import.")]},
        ),
    )


def test_incomplete_suggestion_leads_to_completing_it(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _incomplete_suggestion(store)
        inbox, _bridge, review = _inbox(store)
        item = store.items(("pending",))[0]
        card = inbox.content.controls[0]

        warnings = _needs_input(card)
        assert len(warnings) == 1
        warning = warnings[0]
        assert warning.ink and warning.border_radius == 8
        assert warning.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
        texts = [control.value for control in _walk(warning) if isinstance(control, ft.Text)]
        assert texts == [
            "notification_inbox_needs_input",
            "notification_rule_category: notification_rule_error_required",
        ]
        primary = _buttons(card, "notification_inbox_complete")
        assert len(primary) == 1 and isinstance(primary[0], ft.FilledButton)
        assert not _buttons(card, "notification_inbox_review")
        quiet = _processed_buttons(card)[0]
        assert isinstance(quiet, ft.TextButton) and quiet.icon is None

        _click(warning)
        _click(primary[0])

        assert [call.args[0].id for call in review.call_args_list] == [item.id, item.id]
        assert store.count(("pending",)) == 1


@pytest.mark.parametrize("choice", ["cancel", "review", "discard"])
def test_marking_incomplete_suggestion_processed_asks_first(tmp_path: Path, choice: str) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _incomplete_suggestion(store)
        inbox, _bridge, review = _inbox(store)
        inbox.tr = lambda key, **values: f"{key} {values}" if values else key
        inbox.render()
        page = cast(MagicMock, inbox.page)

        _click(_processed_buttons(inbox.content)[0])

        assert store.count(("pending",)) == 1
        dialog, discard = _shown_discard_dialog(inbox)
        assert dialog.modal
        texts = _dialog_texts(dialog)
        assert "notification_discard_incomplete" in texts
        assert "• notification_rule_category: notification_rule_error_required" in texts
        assert "notification_discard_amount {'amount': '5.00 EUR'}" in texts
        cancel, submit = dialog.actions
        assert isinstance(cancel, ft.TextButton) and isinstance(submit, ft.TextButton)
        assert submit.content == "notification_inbox_complete"

        _click({"cancel": cancel, "review": submit, "discard": discard}[choice])

        page.pop_dialog.assert_called_once_with()
        assert store.count(("skipped",)) == (1 if choice == "discard" else 0)
        assert store.count(("pending",)) == (0 if choice == "discard" else 1)
        assert review.call_count == (1 if choice == "review" else 0)

        # A second event for the closed dialog, such as a doubled Enter, does nothing.
        _click(discard)
        _click(submit)

        page.pop_dialog.assert_called_once_with()
        assert store.count(("skipped",)) == (1 if choice == "discard" else 0)
        assert review.call_count == (1 if choice == "review" else 0)


def test_confirming_a_changed_suggestion_keeps_it(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _incomplete_suggestion(store)
        inbox, _bridge, _review = _inbox(store)
        _click(_processed_buttons(inbox.content)[0])
        _dialog, discard = _shown_discard_dialog(inbox)
        _incomplete_suggestion(store, "v2")

        _click(discard)

        assert store.count(("pending",)) == 1
        assert store.count(("skipped",)) == 0
        assert inbox.status.value == "notification_inbox_changed"


@pytest.mark.parametrize("retained_content", [True, False])
def test_unprocessed_cards_have_a_labelled_mark_processed_button(
    tmp_path: Path, retained_content: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        suggestion = Evaluation(
            "pending", "Purchase", draft={"amount": "5", "errors": []}, journal_id="a" * 64
        )
        for key, posted, evaluation in (
            ("saving", 100, suggestion),
            ("suggested", 100, suggestion),
            ("declined", 100, Evaluation("ignored", "Declined")),
            ("other", 100, Evaluation("unmatched")),
            ("other", 101, Evaluation("unmatched")),  # reused key: possible duplicate
        ):
            store.intake(
                IncomingNotification("bank.app", key, posted, f"v{posted}", "Bank", key),
                now=101,
                source="manual",
                evaluate=lambda _, result=evaluation: result,
            )
        saving = next(item for item in store.items(("pending",)) if item.key == "saving")
        store.begin_import(saving.id, journal_id="a" * 64)
        if not retained_content:
            store.set_app_selected("bank.app", False)
            store.set_app_selected("bank.app", True)
        inbox, _bridge, review = _inbox(store)

        # Samples that lost their text have nothing left to review: already processed.
        markable = 4 if retained_content else 1
        assert len(inbox.content.controls) == markable + 1
        for remaining in range(markable, 0, -1):
            buttons = _processed_buttons(inbox.content)
            assert len(buttons) == remaining
            button = buttons[0]
            suggested = button.data.status == "pending"
            assert isinstance(button, ft.TextButton if suggested else ft.OutlinedButton)
            assert button.icon == (None if suggested else ft.Icons.TASK_ALT)
            assert button.visible and not button.disabled
            assert button.on_click == inbox._mark_processed
            cast(MagicMock, inbox.page).show_dialog.reset_mock()

            _click(button)

            # Only a suggestion has a transaction to lose, so only it asks first.
            if suggested:
                _click(_shown_discard_dialog(inbox)[1])
            else:
                cast(MagicMock, inbox.page).show_dialog.assert_not_called()
            assert inbox.tab == "unprocessed"
            assert inbox.notice == "notification_inbox_marked_processed"
        assert not _processed_buttons(inbox.content)

        assert [item.key for item in store.items(("saving",))] == ["saving"]
        assert store.count(("pending", "unmatched", "ignored", "uncertain")) == 0
        assert store.count(("skipped",)) == markable
        assert store.count(("cleared",)) == 4 - markable
        inbox.tab = "processed"
        inbox.render()
        assert len(inbox.content.controls) == 4
        assert not _processed_buttons(inbox.content)
        for card in inbox.content.controls:
            assert isinstance(card, ft.Container)
            assert card.bgcolor == ft.Colors.SURFACE_DIM
        review.assert_not_called()


def test_unprocessed_tab_lists_suggestions_above_newer_samples(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        suggestion = Evaluation("pending", "Purchase", draft={"amount": "5"})
        for key, now, evaluation in (
            ("done", 101, Evaluation("unmatched")),
            ("older suggestion", 102, suggestion),
            ("newer suggestion", 103, suggestion),
            ("older sample", 104, Evaluation("unmatched")),
            ("newer sample", 105, Evaluation("ignored", "Declined")),
        ):
            store.intake(
                IncomingNotification("bank.app", key, 100, "v1", "Bank", key),
                now=now,
                source="manual",
                evaluate=lambda _, result=evaluation: result,
            )
        store.skip(next(item for item in store.items(("unmatched",)) if item.key == "done").id)
        inbox, _bridge, _review = _inbox(store)

        def bodies() -> list[str]:
            keys = {"done", "older suggestion", "newer suggestion", "older sample", "newer sample"}
            return [
                control.value
                for card in inbox.content.controls
                for control in _walk(card)
                if isinstance(control, ft.Text) and control.value in keys
            ]

        assert bodies() == ["newer suggestion", "older suggestion", "newer sample", "older sample"]
        assert inbox.tab_items["unprocessed"].label == "notification_inbox_tab_unprocessed (4)"
        assert inbox.tab_items["processed"].label == "notification_inbox_tab_processed (1)"
        assert inbox.pending_count() == 2

        inbox._select_tab(MagicMock(control=MagicMock(selected_index=1)))

        assert inbox.tab == "processed"
        assert len(inbox.content.controls) == 1


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("manual", "notification_inbox_empty_unprocessed"),
        ("background", "notification_inbox_waiting"),
    ],
)
def test_empty_tabs_explain_themselves_and_keep_the_selection(
    tmp_path: Path, mode: notification_store.Mode, expected: str
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode(mode)
        inbox, _bridge, _review = _inbox(store)

        def message() -> object:
            control = inbox.content.controls[0]
            assert isinstance(control, ft.Text)
            return control.value

        assert message() == expected
        inbox.tab = "processed"
        inbox.focus_available()
        inbox.render()
        assert inbox.tab == "processed"
        assert message() == "notification_inbox_empty_processed"


def test_mark_processed_reports_storage_failure_without_removing_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        inbox, _bridge, _review = _inbox(store)
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        monkeypatch.setattr(
            store, "skip", MagicMock(side_effect=sqlite3.OperationalError("storage unavailable"))
        )
        inbox._discard(event.control.data)
        assert inbox.status.value == "notification_inbox_storage_error"
        assert store.count(("pending",)) == 1
    finally:
        store.close()


def test_expiry_notice_can_be_acknowledged_without_clearing_new_expiries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "first", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        store.prune(101 + 30 * notification_store.DAY)
        inbox, _bridge, _review = _inbox(store)
        row = inbox.content.controls[0]
        assert isinstance(row, ft.Row)
        button = row.controls[1]
        assert isinstance(button, ft.TextButton) and button.data == 1
        event = MagicMock()
        event.control = button
        store.intake(
            IncomingNotification(
                "bank.app", "second", 101 + 30 * notification_store.DAY, "v1", "Bank", "Paid"
            ),
            now=101 + 30 * notification_store.DAY,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        store.prune(101 + 60 * notification_store.DAY)
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 2
        assert inbox.status.value == "notification_inbox_expired_changed"
        row = inbox.content.controls[0]
        assert isinstance(row, ft.Row)
        button = row.controls[1]
        assert isinstance(button, ft.TextButton) and button.data == 2
        event.control = button
        monkeypatch.setattr(
            store,
            "acknowledge_expired",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 2
        assert inbox.status.value == "notification_inbox_storage_error"
        monkeypatch.undo()
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 0
        assert not any(isinstance(control, ft.Row) for control in inbox.content.controls)
    finally:
        store.close()


def test_inbox_shows_notification_time_mapped_fields_and_validation_errors(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", None, "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Purchase",
                {
                    "amount": "5",
                    "currency": "EUR",
                    "errors": [("account", "Required for import.")],
                },
            ),
        )
        inbox, _bridge, _review = _inbox(store)
        inbox.tr = lambda key, **values: f"{key} {values}" if values else key
        inbox.render()
        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
        text = [control.value for control in _walk(card) if isinstance(control, ft.Text)]
        assert "notification_inbox_rule_label" in text
        assert "notification_inbox_match_caught" in text
        assert "Purchase" in text
        assert format_epoch_compact(100, "en") in text
        assert "notification_inbox_title_unavailable" not in text
        assert "Paid 5 EUR" in text
        assert "notification_rule_amount: 5 EUR" in text
        assert "notification_rule_currency: EUR" not in text
        assert any(
            "notification_rule_error_required" in value for value in text if isinstance(value, str)
        )
        store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern("Paid")))
        inbox.render()
        card = inbox.content.controls[0]
        assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
        assert any(
            isinstance(control, ft.Text) and control.value == "notification_inbox_stale_rule"
            for control in card.content.controls
        )
    finally:
        store.close()


def test_recent_re_evaluation_requires_preview_and_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "recent", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.intake(
            IncomingNotification("bank.app", "pending", 100, "v1", "Bank", "Paid 6 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Old", {"amount": "6"}),
        )
        store.save_rule(
            "purchase",
            Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid {amount} EUR")),
        )
        inbox, bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        assert len(opened) == 1
        assert len(opened[0].previews) == 1
        assert any(
            isinstance(control, ft.Text) and control.value == "notification_recent_previous_rule"
            for control in opened[0].form.controls
        )
        assert store.count(("unmatched",)) == 1
        assert store.count(("pending",)) == 1
        bridge.active.assert_not_awaited()
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert store.count(("unmatched",)) == 0
        assert store.count(("pending",)) == 2
        assert next(item for item in store.items(("pending",)) if item.key == "pending").draft == {
            "amount": "6"
        }
        assert inbox.notice == "notification_recent_applied"
    finally:
        store.close()


def test_recent_re_evaluation_refuses_stale_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid")))
        inbox, bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        store.save_rule("other", Rule("Other", "bank.app", "ignore", body=Pattern("Paid")))
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_recent_failed"
        assert store.count(("unmatched",)) == 1
        bridge.active.assert_not_awaited()
    finally:
        store.close()


def test_recent_re_evaluation_reports_capacity_and_journal_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "recent", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.intake(
            IncomingNotification("bank.app", "pending", 100, "v1", "Bank", "Existing"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Old", {"amount": "6"}),
        )
        store.save_rule("new", Rule("New", "bank.app", "suggest", body=Pattern("Paid")))
        inbox, _bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_inbox_capacity"
        assert store.count(("unmatched",)) == 1
        current_journal = MagicMock(ready=True, source="changed")
        opened[0].journal = lambda: current_journal
        monkeypatch.setattr(notification_inbox, "journal_identity", lambda _: "a" * 64)
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_recent_failed"
        assert store.count(("unmatched",)) == 1
    finally:
        store.close()


def test_inbox_shows_large_queues_without_pagination(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        for index in range(21):
            store.intake(
                IncomingNotification("bank.app", str(index), 100, "v1", "Bank", "Paid"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
            )
        inbox, _bridge, _review = _inbox(store)
        assert inbox.pending_count() == 21
        assert len(inbox.content.controls) == 21
    finally:
        store.close()


def test_old_history_checks_only_on_request_and_recovers_one_selected_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.reset_history(100)
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key:0", 90, "v1", "Bank", "Paid 5 EUR"),
            IncomingNotification(
                "bank.app", "key:1", 80, "v2", "Bank\n\n", "Dovidka 729\n\nSuma 6 EUR"
            ),
        )
        opened: list[NotificationOldHistory] = []
        monkeypatch.setattr(NotificationOldHistory, "open", lambda view: opened.append(view))
        bridge.active.assert_not_awaited()
        inbox.tab = "processed"
        asyncio.run(inbox._old_history(MagicMock()))
        assert bridge.active.await_count == 1
        assert len(opened) == 1
        assert store.count(("uncertain",)) == 0
        view = opened[0]
        assert len(view.selection.options) == 2
        asyncio.run(view._confirm(MagicMock()))
        assert store.count(("uncertain",)) == 0
        view.selection.value = "0"
        view._selected(MagicMock())
        assert view.sample.value == "Bank\nPaid 5 EUR"
        view.acknowledge.value = True
        view._changed(MagicMock())
        assert not view.confirm.disabled
        asyncio.run(view._confirm(MagicMock()))
        assert store.count(("uncertain",)) == 1
        assert inbox.tab == "unprocessed"
        assert inbox.notice == "notification_old_recovered"
        asyncio.run(inbox._old_history(MagicMock()))
        assert len(opened) == 2
        remaining = opened[1]
        assert len(remaining.selection.options) == 1
        remaining.selection.value = "0"
        remaining._selected(MagicMock())
        assert remaining.sample.value == "Bank\nDovidka 729\nSuma 6 EUR"
        remaining.acknowledge.value = True
        remaining._changed(MagicMock())
        asyncio.run(remaining._confirm(MagicMock()))
        assert store.count(("uncertain",)) == 2
        asyncio.run(inbox._old_history(MagicMock()))
        assert inbox.notice == "notification_old_empty"
    finally:
        store.close()


def test_old_history_requires_fresh_source_selection_and_pages_results(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.reset_history(100)
        candidates = tuple(
            IncomingNotification("bank.app", str(i), 100, "v1", "Bank", "Paid") for i in range(21)
        )
        view = NotificationOldHistory(
            MagicMock(),
            lambda key, **values: key,
            store,
            candidates,
            now=lambda: 101,
            on_recovered=MagicMock(),
        )
        assert len(view.selection.options) == 20
        view.selection.value = "0"
        view._selected(MagicMock())
        view.acknowledge.value = True
        view._next(MagicMock())
        assert len(view.selection.options) == 1
        assert view.selection.value is None and not view.acknowledge.value
        view.selection.value = "20"
        view._selected(MagicMock())
        view.acknowledge.value = True
        store.set_app_selected("bank.app", False)
        asyncio.run(view._confirm(MagicMock()))
        assert view.status.value == "notification_old_failed"
        assert store.count(("uncertain",)) == 0
    finally:
        store.close()
