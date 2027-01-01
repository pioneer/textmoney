import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import field_of, unwrapped
from popup_keyboard import CategoryMenuConnector, MobileCategoryMenu, PopupMenuBackScope

from app.domain.ledger import Account, Category, Ledger
from app.domain.notification_rules import (
    NotificationRuleError,
    Pattern,
    Rule,
    TransactionMapping,
    Value,
)
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
    NotificationStoreError,
)
from app.localization import translate
from app.ui.dialogs import EditorDialog, _controls
from app.ui.notification_rules import NotificationRuleEditor
from app.ui.theme import light_theme
from app.ui.tree_style import CategoryConnectorRow, CategoryMenuAnchor


def _editor(
    path: Path, *, rule_id: str | None = None
) -> tuple[NotificationStore, NotificationRuleEditor]:
    store = NotificationStore(path)
    store.set_app_selected("bank.app", True)
    return store, _new_editor(store, rule_id=rule_id)


def _new_editor(store: NotificationStore, *, rule_id: str | None = None) -> NotificationRuleEditor:
    return NotificationRuleEditor(
        page=MagicMock(spec=ft.Page),
        translate=lambda key, **values: key.format(**values),
        store=store,
        app_id="bank.app",
        rule_id=rule_id,
        today=lambda: date(2026, 11, 23),
    )


def _set_mapping(editor: NotificationRuleEditor, field: str, mode: str, value: str) -> None:
    selector, entry = editor.mappings[field]
    selector.value = mode
    entry.value = value


def _fill_minimum(editor: NotificationRuleEditor) -> None:
    editor.name.value = "Card purchase"
    editor.body_pattern.value = "Paid {amount} {currency} on {date}"
    _set_mapping(editor, "kind", "fixed", "expense")
    _set_mapping(editor, "amount", "capture", "amount")
    _set_mapping(editor, "currency", "capture", "currency")
    _set_mapping(editor, "account", "fixed", "Assets:Bank")
    _set_mapping(editor, "date", "capture", "date")
    _set_mapping(editor, "category", "fixed", "Expenses:Food")


def _visible(root: ft.Control) -> list[str]:
    """Every piece of text the control tree would show."""
    texts: list[str] = []
    for control in _controls(root):
        if isinstance(control, ft.Text):
            if control.value:
                texts.append(control.value)
            if control.spans:
                texts.append("".join(span.text or "" for span in control.spans))
        elif isinstance(control, ft.TextButton) and isinstance(control.content, str):
            texts.append(control.content)
    return texts


def _part(editor: NotificationRuleEditor, tag: str) -> ft.Control:
    return next(
        control
        for control in editor.sample_result.controls
        if isinstance(control.data, tuple) and control.data[0] == tag
    )


def _parts(editor: NotificationRuleEditor) -> list[str]:
    return [cast(tuple, control.data)[0] for control in editor.sample_result.controls]


def _verdict(editor: NotificationRuleEditor) -> tuple[str, str, list[str]]:
    """The state, tone and sentences of the shown verdict."""
    shown = _part(editor, "verdict")
    _tag, state, tone = cast(tuple, shown.data)
    return state, tone, _visible(shown)


def _verdict_icon(editor: NotificationRuleEditor) -> ft.IconData:
    return next(
        cast(ft.IconData, control.icon)
        for control in _controls(_part(editor, "verdict"))
        if isinstance(control, ft.Icon)
    )


def _problems(editor: NotificationRuleEditor) -> list[tuple[str, str]]:
    return [
        cast(tuple[str, str], control.data)
        for control in _controls(_part(editor, "preview"))
        if isinstance(control, ft.Container)
        and isinstance(control.data, tuple)
        and control.data[0] in ("todo", "mistake")
    ]


def test_ai_draft_opens_separately_and_preserves_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    opened: list[NotificationRuleEditor] = []
    monkeypatch.setattr(NotificationRuleEditor, "open", lambda editor: opened.append(editor))
    proposed = Rule("AI draft", "bank.app", "ignore", body=Pattern("Declined"))

    async def start(title, body, callback) -> None:
        assert title == "Bank" and body == "Original"
        callback(proposed, "Bank", "Redacted")

    try:
        editor = NotificationRuleEditor(
            MagicMock(spec=ft.Page),
            lambda key, **values: key,
            store,
            "bank.app",
            on_ai=start,
        )
        editor.name.value = "Unsaved parent"
        editor.sample_title.value = "Bank"
        editor.sample_body.value = "Original"
        asyncio.run(editor._ai(MagicMock()))
        assert editor.name.value == "Unsaved parent"
        assert editor.sample_body.value == "Original"
        assert len(opened) == 1
        assert opened[0].name.value == "AI draft"
        assert opened[0].sample_body.value == "Redacted"
        assert opened[0].enabled.value is False
        assert store.rules("bank.app") == ()
    finally:
        store.close()


def test_saving_ai_draft_closes_parent_before_returning_to_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    opened: list[NotificationRuleEditor] = []
    monkeypatch.setattr(NotificationRuleEditor, "open", lambda editor: opened.append(editor))
    proposed = Rule("AI draft", "bank.app", "ignore", body=Pattern("Declined"), enabled=False)
    page = MagicMock(spec=ft.Page)
    saved = MagicMock()

    async def start(title, body, callback) -> None:
        callback(proposed, title, body)

    try:
        parent = NotificationRuleEditor(
            page,
            lambda key, **values: key,
            store,
            "bank.app",
            on_saved=saved,
            on_ai=start,
        )
        parent.name.value = "Unsaved parent"
        asyncio.run(parent._ai(MagicMock()))
        assert parent.name.value == "Unsaved parent"
        assert len(opened) == 1
        asyncio.run(opened[0]._cancel(MagicMock()))
        assert page.pop_dialog.call_count == 1
        assert parent.name.value == "Unsaved parent"
        saved.assert_not_called()
        page.pop_dialog.reset_mock()
        opened.clear()
        asyncio.run(parent._ai(MagicMock()))
        asyncio.run(opened[0]._save(MagicMock()))
        assert page.pop_dialog.call_count == 2
        saved.assert_called_once_with(proposed)
        assert store.rules("bank.app")[0].rule == proposed
    finally:
        store.close()


def test_editor_builds_and_round_trips_fixed_and_captured_mappings(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        _set_mapping(editor, "destination", "fixed", "Assets:Savings")
        _set_mapping(editor, "destination_amount", "capture", "received")
        _set_mapping(editor, "fee", "capture", "fee")
        _set_mapping(editor, "fee_currency", "capture", "fee_currency")
        _set_mapping(editor, "fee_mode", "fixed", "added")
        _set_mapping(editor, "payee", "fixed", "Corner shop")
        _set_mapping(editor, "description", "capture", "memo")
        _set_mapping(editor, "time", "fixed", "12:30")
        editor.title_pattern.value = "Bank"
        editor.priority.value = "1"
        editor.decimal_separator.value = ","
        editor.grouping_separator.value = "."
        editor.date_format.value = "%d/%m/%Y"
        editor.currency_symbols.value = "€=EUR\nUS$=USD"

        assert editor.enabled.value is False
        saved = editor.save_rule()
        stored = store.rules("bank.app")[0]
        assert stored.id == editor.rule_id
        assert stored.rule == saved
        mapping = stored.rule.mapping
        assert mapping is not None
        assert mapping.amount == Value("amount", captured=True)
        assert mapping.account == Value("Assets:Bank")
        assert mapping.destination_amount == Value("received", captured=True)
        assert mapping.fee == Value("fee", captured=True)
        assert mapping.fee_currency == Value("fee_currency", captured=True)
        assert mapping.fee_mode == Value("added")
        assert mapping.description == Value("memo", captured=True)
        assert mapping.decimal_separator == ","
        assert mapping.grouping_separator == "."
        assert mapping.date_format == "%d/%m/%Y"
        assert mapping.currency_symbols == (("€", "EUR"), ("US$", "USD"))
        assert stored.rule.app_id == "bank.app"
        assert stored.rule.enabled is False
    finally:
        store.close()


def test_editor_offers_template_captures_and_journal_values_as_dropdowns(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    ledger = Ledger(
        accounts=(
            Account("Assets:Cash", "Cash", ("UAH",), date(2020, 1, 1)),
            Account("Assets:Bank", "Bank", ("EUR",), date(2020, 1, 1)),
        ),
        operating_currencies=("UAH", "USD"),
    )
    editor = NotificationRuleEditor(
        page=MagicMock(spec=ft.Page),
        translate=lambda key, **values: key.format(**values),
        store=store,
        app_id="bank.app",
        ledger=ledger,
    )
    try:
        editor.body_pattern.value = "Paid {amount} {currency}"
        amount_mode, amount_value = editor.mappings["amount"]
        amount_mode.value = "capture"
        editor._mapping_mode_changed(MagicMock())
        assert not amount_value.editable
        assert [(option.key, option.text) for option in amount_value.options] == [
            ("amount", "{amount}"),
            ("currency", "{currency}"),
        ]

        account_mode, account_value = editor.mappings["account"]
        account_mode.value = "fixed"
        editor._mapping_mode_changed(MagicMock())
        assert not account_value.editable
        assert {option.key for option in account_value.options} == {
            "Assets:Bank",
            "Assets:Cash",
        }

        currency_mode, currency_value = editor.mappings["currency"]
        currency_mode.value = "fixed"
        editor._mapping_mode_changed(MagicMock())
        assert not currency_value.editable
        assert [option.key for option in currency_value.options] == ["UAH", "USD", "EUR"]
    finally:
        store.close()


def test_editor_offers_active_categories_and_follows_a_fixed_kind(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    ledger = Ledger(
        accounts=(
            Account("Assets:Cash", "Cash", ("UAH",), date(2020, 1, 1)),
            Account("Assets:Bank", "Bank", ("UAH",), date(2020, 1, 1)),
        ),
        categories=(
            Category("Expenses:Food", "Food", date(2020, 1, 1)),
            Category("Expenses:Food:Dining", "Dining out", date(2020, 1, 1)),
            Category("Expenses:Food:Groceries", "Groceries", date(2020, 1, 1)),
            Category("Expenses:Old", "Old groceries", date(2020, 1, 1), active=False),
            Category("Income:Salary", "Salary", date(2020, 1, 1)),
            Category("Income:Salary:Bonus", "Bonus", date(2020, 1, 1)),
        ),
    )
    editor = NotificationRuleEditor(
        page=MagicMock(spec=ft.Page),
        translate=lambda key, **values: key.format(**values),
        store=store,
        app_id="bank.app",
        ledger=ledger,
    )
    try:
        kind_mode, kind_value = editor.mappings["kind"]
        category_mode, category_value = editor.mappings["category"]
        kind_mode.value = "fixed"
        kind_value.value = "expense"
        category_mode.value = "fixed"
        editor._mapping_mode_changed(MagicMock())

        assert not category_value.editable
        assert [option.key for option in category_value.options] == [
            "Expenses:Food",
            "Expenses:Food:Dining",
            "Expenses:Food:Groceries",
        ]
        assert [option.text for option in category_value.options] == [
            "Food",
            "Dining out",
            "Groceries",
        ]

        kind_value.value = "income"
        event = MagicMock()
        event.control = kind_value
        editor._mapping_value_changed(event)
        assert [option.key for option in category_value.options] == [
            "Income:Salary",
            "Income:Salary:Bonus",
        ]

        category_value.value = "Expenses:Old"
        editor.render()
        assert [option.key for option in category_value.options] == [
            "Expenses:Old",
            "Income:Salary",
            "Income:Salary:Bonus",
        ]
        assert category_value.options[0].text == "Old groceries"

        kind_value.value = "transfer"
        category_value.value = None
        editor._mapping_value_changed(event)
        assert [option.key for option in category_value.options] == [
            "Expenses:Food",
            "Expenses:Food:Dining",
            "Expenses:Food:Groceries",
            "Income:Salary",
            "Income:Salary:Bonus",
        ]
    finally:
        store.close()


def test_editor_keeps_manual_category_input_without_a_journal(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        mode, value = editor.mappings["category"]
        mode.value = "fixed"
        value.value = "Expenses:Saved"
        editor._mapping_mode_changed(MagicMock())
        assert value.editable
        assert value.options == []
        assert value.value == "Expenses:Saved"
    finally:
        store.close()


def _category_tree_editor(
    tmp_path: Path,
    *,
    width: int,
    platform: ft.PagePlatform = ft.PagePlatform.LINUX,
) -> tuple[NotificationStore, NotificationRuleEditor]:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = platform, False, width
    page.theme_mode = ft.ThemeMode.LIGHT
    page.platform_brightness = ft.Brightness.LIGHT
    page.theme = light_theme()
    ledger = Ledger(
        accounts=(Account("Assets:Bank", "Bank", ("UAH",), date(2020, 1, 1)),),
        categories=(
            Category("Expenses:Food", "Food", date(2020, 1, 1)),
            Category("Expenses:Food:Dining", "Dining out", date(2020, 1, 1)),
            Category("Expenses:Food:Dining:Cafe", "Cafe", date(2020, 1, 1)),
            Category("Expenses:Food:Groceries", "Groceries", date(2020, 1, 1)),
            Category("Income:Salary", "Salary", date(2020, 1, 1)),
        ),
    )
    editor = NotificationRuleEditor(
        page=page,
        translate=lambda key, **values: key.format(**values),
        store=store,
        app_id="bank.app",
        ledger=ledger,
        today=lambda: date(2026, 11, 23),
        entity_icon=lambda identifier: (
            ft.Icon(ft.Icons.CATEGORY) if identifier == "Expenses:Food:Dining" else None
        ),
    )
    kind_mode, kind_value = editor.mappings["kind"]
    kind_mode.value, kind_value.value = "fixed", "expense"
    category_mode, _category_value = editor.mappings["category"]
    category_mode.value = "fixed"
    editor._mapping_mode_changed(MagicMock())
    return store, editor


def test_phone_category_menu_spans_screen_and_shows_tree(tmp_path: Path) -> None:
    store, editor = _category_tree_editor(tmp_path, width=390, platform=ft.PagePlatform.ANDROID)
    try:
        category = editor.mappings["category"][1]
        anchor = unwrapped(editor.category_row.controls[1])
        assert isinstance(anchor, CategoryMenuAnchor) and anchor.dropdown is category
        assert isinstance(anchor.content, MobileCategoryMenu)
        assert anchor.content.menu_height_limit == 672
        assert category.menu_height == 672
        assert category.menu_style and category.menu_style.alignment
        assert category.menu_style.alignment.y < 0
        assert [(option.key, option.text) for option in category.options] == [
            ("Expenses:Food", "Food"),
            ("Expenses:Food:Dining", "Dining out"),
            ("Expenses:Food:Dining:Cafe", "Cafe"),
            ("Expenses:Food:Groceries", "Groceries"),
        ]
        continued = [(), (True,), (True, False), (False,)]
        for option, depth, guides in zip(category.options, [0, 1, 2, 1], continued, strict=True):
            assert isinstance(option.content, CategoryMenuConnector)
            assert option.content.height == 48
            assert option.content.continued == guides
            content = option.content.content
            assert isinstance(content, ft.Container)
            assert content.padding == ft.Padding.only(left=16 * depth)
            assert option.style == ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=12))
            if option.key == "Expenses:Food:Dining":
                assert isinstance(content.content, ft.Row)
                icon, label = content.content.controls
                assert isinstance(icon, ft.Icon) and icon.icon == ft.Icons.CATEGORY
                assert isinstance(label, ft.Text) and label.value == option.text
            else:
                label = content.content
                assert isinstance(label, ft.Text) and label.value == option.text
                assert label.max_lines == 2
    finally:
        store.close()


def test_desktop_category_menu_spans_form_and_draws_connectors(tmp_path: Path) -> None:
    store, editor = _category_tree_editor(tmp_path, width=1280)
    try:
        category = editor.mappings["category"][1]
        assert field_of(editor.category_row.controls[1]) is category
        assert category.menu_width == 360
        assert category.menu_style is not None
        assert category.menu_style.bgcolor == "#ffffff"
        alignment = category.menu_style.alignment
        assert alignment is not None
        assert alignment.x == pytest.approx(-1 - 2 * 184 / 176)
        assert alignment.y == -1
        for option, depth in zip(category.options, [0, 1, 2, 1], strict=True):
            assert isinstance(option.content, CategoryConnectorRow)
            assert option.content.height == 40
            content = option.content.content
            assert isinstance(content, ft.Container)
            assert content.padding == ft.Padding.only(left=16 * depth)
            if option.key == "Expenses:Food:Dining":
                assert isinstance(content.content, ft.Row)
                icon, label = content.content.controls
                assert isinstance(icon, ft.Icon) and icon.icon == ft.Icons.CATEGORY
                assert isinstance(label, ft.Text)
            else:
                label = content.content
                assert isinstance(label, ft.Text)
                assert label.max_lines == 2
            assert label.value == option.text
        dining = category.options[1].content
        assert isinstance(dining, CategoryConnectorRow) and dining.continued == (True,)
        assert len(dining.shapes) == 2
    finally:
        store.close()


def test_rule_editor_category_menu_follows_width_changes(tmp_path: Path) -> None:
    store, editor = _category_tree_editor(tmp_path, width=390, platform=ft.PagePlatform.ANDROID)
    try:
        page = cast(MagicMock, editor.page)
        dialog = editor.open()
        assert isinstance(dialog, EditorDialog)
        category = editor.mappings["category"][1]
        assert isinstance(unwrapped(editor.category_row.controls[1]), CategoryMenuAnchor)
        page.width = 1280
        dialog._apply_layout(1280)
        assert field_of(editor.category_row.controls[1]) is category
        assert category.menu_width == 360
        assert category.menu_style and category.menu_style.alignment
        assert category.menu_style.alignment.x < -1
        page.width = 390
        dialog._apply_layout(390)
        anchor = unwrapped(editor.category_row.controls[1])
        assert isinstance(anchor, CategoryMenuAnchor) and anchor.dropdown is category
        assert isinstance(anchor.content, MobileCategoryMenu)
        assert category.menu_width is None
        assert category.menu_height == 672
    finally:
        store.close()


def test_ignore_rule_has_no_mapping_and_does_not_clear_mapping_draft(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        editor.action.value = "ignore"
        saved = editor.save_rule()
        assert saved.action == "ignore"
        assert saved.mapping is None
        assert editor.mappings["amount"][1].value == "amount"
    finally:
        store.close()


def test_pattern_editor_preserves_literal_boundary_whitespace(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        editor.name.value = "Trailing space"
        editor.action.value = "ignore"
        editor.body_pattern.value = " Paid {amount} "
        editor.sample_body.value = " Paid 5 "
        assert editor.test_sample().proposed_matched
        assert editor.save_rule().body == Pattern(" Paid {amount} ")
    finally:
        store.close()


def test_editor_accepts_a_disabled_copy_and_prefilled_sample(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        draft = Rule("Draft", "bank.app", "ignore", body=Pattern("Paid {amount}"), enabled=True)
        editor = NotificationRuleEditor(
            MagicMock(spec=ft.Page),
            lambda key, **values: key,
            store,
            "bank.app",
            draft=draft,
            sample_title="Bank",
            sample_body="Paid 5",
        )
        assert editor.enabled.value is False
        assert editor.priority.value == "1"
        assert editor.sample_title.value == "Bank"
        assert editor.sample_body.value == "Paid 5"
        assert editor.test_sample().proposed_matched
        assert editor.save_rule().enabled is False
        with pytest.raises(NotificationStoreError, match="source app"):
            NotificationRuleEditor(
                MagicMock(spec=ft.Page),
                lambda key, **values: key,
                store,
                "other.app",
                draft=draft,
            )
    finally:
        store.close()


def test_editor_uses_only_selected_app_samples_without_changing_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        for app_id in ("bank.app", "other.app"):
            store.set_app_selected(app_id, True)
            store.intake(
                IncomingNotification(app_id, "key", 100, "v1", "", "Paid 5"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("unmatched"),
            )
        editor = _new_editor(store)
        update = MagicMock()
        monkeypatch.setattr(editor, "_update_form", update)
        assert len(editor.samples) == 1
        editor.sample_choice.value = next(iter(editor.samples))
        editor._sample_selected(MagicMock())
        assert editor.sample_title.value == ""
        assert editor.sample_body.value == "Paid 5"
        update.assert_called_once()
        editor.sample_body.value = "Redacted"
        assert store.items(("unmatched",))[0].body == "Paid 5"
    finally:
        store.close()


def test_rule_mapping_changes_update_disabled_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        update = MagicMock()
        monkeypatch.setattr(editor, "_update_form", update)
        mode, value = editor.mappings["amount"]
        assert value.disabled
        mode.value = "capture"
        editor._mapping_mode_changed(MagicMock())
        assert not value.disabled
        editor.action.value = "ignore"
        editor._action_changed(MagicMock())
        assert value.disabled
        assert update.call_count == 2
    finally:
        store.close()


def test_editor_opens_through_shared_dialog_helper_and_keeps_native_controls(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    page = MagicMock(spec=ft.Page)
    page.platform = ft.PagePlatform.ANDROID
    page.web = False
    page.width = 390
    editor = NotificationRuleEditor(
        page=page,
        translate=lambda key, **values: key.format(**values),
        store=store,
        app_id="bank.app",
    )
    try:
        dialog = editor.open()
        assert isinstance(dialog, EditorDialog)
        assert isinstance(dialog.content, PopupMenuBackScope)
        assert dialog.content.content is editor.form
        assert dialog.actions == [editor.cancel_button, editor.save_button]
        assert editor.cancel_button.on_click is not None
        assert editor.save_button.on_click is not None
        assert editor.source.read_only
        assert editor.enabled.value is False
        page.show_dialog.assert_called_once_with(dialog)
    finally:
        store.close()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("body_pattern", "Paid {bad-name}", "Invalid capture"),
        ("currency_symbols", "€ EUR", "symbol=CODE"),
        ("grouping_separator", ".", "must differ"),
        ("grouping_separator", "invalid", "Unsupported grouping"),
    ],
)
def test_editor_rejects_invalid_patterns_and_number_formats(
    tmp_path: Path, field: str, value: str, message: str
) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        if field == "body_pattern":
            editor.body_pattern.value = value
        elif field == "currency_symbols":
            editor.currency_symbols.value = value
        else:
            editor.decimal_separator.value = "."
            editor.grouping_separator.value = value
        with pytest.raises(NotificationRuleError, match=message):
            editor.build_rule()
    finally:
        store.close()


def test_invalid_pattern_reports_actionable_feedback(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        editor.body_pattern.value = "Paid {bad-name}"
        asyncio.run(editor._test(MagicMock()))
        assert _verdict(editor) == ("fix", "bad", ["notification_rule_verdict_fix"])
        assert editor.body_pattern.error == "notification_rule_error_pattern"
        asyncio.run(editor._save(MagicMock()))
        assert editor.status.value == "notification_rule_error_pattern"
        assert store.rules("bank.app") == ()
    finally:
        store.close()


def test_rule_editor_reports_storage_failures_and_preserves_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        error = sqlite3.OperationalError("storage unavailable")
        monkeypatch.setattr(editor, "test_sample", MagicMock(side_effect=error))
        asyncio.run(editor._test(MagicMock()))
        assert _verdict(editor) == ("failed", "bad", ["notification_rule_test_failed"])
        monkeypatch.setattr(editor, "save_rule", MagicMock(side_effect=error))
        asyncio.run(editor._save(MagicMock()))
        assert editor.status.value == "notification_rule_save_failed"
        assert editor.name.value == "Card purchase"
        assert store.rules("bank.app") == ()
    finally:
        store.close()


def test_sample_test_reports_higher_priority_winner_and_captures_without_writing(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    try:
        store.save_rule(
            "ignore-first",
            Rule("Ignore first", "bank.app", "ignore", body=Pattern.parse("Paid {amount} EUR")),
        )
        editor = _new_editor(store)
        _fill_minimum(editor)
        editor.body_pattern.value = "Paid {amount} EUR"
        editor.priority.value = "2"
        editor.sample_body.value = "Paid 8 EUR"
        revision = store.rule_revision("bank.app")

        result = editor.test_sample()

        assert result.proposed_matched
        assert result.winning_rule_id == "ignore-first"
        assert result.evaluation.outcome == "ignored"
        assert result.captures == {"amount": "8"}
        editor._run_test()
        assert _verdict(editor)[0] == "other"
        assert store.rule_revision("bank.app") == revision
        assert [entry.id for entry in store.rules("bank.app")] == ["ignore-first"]
        assert store.items(("pending", "ignored", "unmatched")) == ()
    finally:
        store.close()


def test_sample_test_compares_existing_and_proposed_outcomes_without_saving(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_app_selected("bank.app", True)
    try:
        store.save_rule(
            "existing",
            Rule("Old", "bank.app", "ignore", body=Pattern("Paid {amount} EUR")),
        )
        editor = _new_editor(store, rule_id="existing")
        editor.tr = lambda key, **values: f"{key} {values}" if values else key
        editor.action.value = "suggest"
        _set_mapping(editor, "amount", "fixed", "9")
        editor.sample_body.value = "Paid 8 EUR"
        revision = store.rule_revision("bank.app")

        result = editor.test_sample()

        assert result.previous_evaluation.outcome == "ignored"
        assert result.evaluation.outcome == "pending"
        assert result.evaluation.draft is not None
        assert result.evaluation.draft["amount"] == "9"
        editor._run_test()
        assert (
            "notification_rule_test_now {'outcome': 'notification_rule_outcome_ignore · Old'}"
            in _visible(editor.sample_result)
        )
        assert store.rule_revision("bank.app") == revision
    finally:
        store.close()


def test_sample_test_compares_existing_and_proposed_field_values(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        editor.enabled.value = True
        editor.save_rule()
        editor = _new_editor(store, rule_id=editor.rule_id)
        editor.sample_body.value = "Paid 8 EUR on 2026-11-20"
        _set_mapping(editor, "amount", "fixed", "9")
        result = editor.test_sample()
        assert result.previous_evaluation.draft is not None
        assert result.previous_evaluation.draft["amount"] == "8"
        assert result.evaluation.draft is not None
        assert result.evaluation.draft["amount"] == "9"
        editor._run_test()
        # The preview describes the form, not what the saved rule does today.
        assert "−9.00 EUR" in _visible(_part(editor, "preview"))
    finally:
        store.close()


def test_sample_test_reports_draft_errors_without_persisting_candidate(
    tmp_path: Path,
) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        editor.name.value = "Incomplete suggestion"
        editor.body_pattern.value = "Paid {amount} EUR"
        _set_mapping(editor, "amount", "capture", "amount")
        editor.sample_body.value = "Paid 8 EUR"
        before_revision = store.rule_revision("bank.app")

        result = editor.test_sample()

        assert result.winning_rule_id == editor.rule_id
        assert result.captures == {"amount": "8"}
        assert result.evaluation.draft is not None
        errors = result.evaluation.draft["errors"]
        assert isinstance(errors, (list, tuple))
        assert ("kind", "Required for import.") in errors
        assert store.rule_revision("bank.app") == before_revision
        assert store.rules("bank.app") == ()
        assert store.items(("pending", "ignored", "unmatched")) == ()
        editor._run_test()
        assert _verdict(editor)[:2] == ("gaps", "warning")
        assert ("todo", "notification_rule_kind") in _problems(editor)
    finally:
        store.close()


def test_save_conflict_preserves_editor_draft(tmp_path: Path) -> None:
    store, editor = _editor(tmp_path / "notifications.sqlite")
    try:
        _fill_minimum(editor)
        store.save_rule(
            "concurrent",
            Rule("Concurrent", "bank.app", "ignore", body=Pattern.parse("Other")),
        )
        with pytest.raises(NotificationStoreError, match="changed"):
            editor.save_rule()
        assert editor.name.value == "Card purchase"
        assert [entry.id for entry in store.rules("bank.app")] == ["concurrent"]
    finally:
        store.close()


_LEDGER = Ledger(
    accounts=(
        Account("Assets:Bank:Main", "Everyday card", ("EUR",), date(2020, 1, 1)),
        Account("Assets:Bank:Travel", "Travel card", ("USD",), date(2020, 1, 1)),
    ),
    categories=(Category("Expenses:Food:Groceries", "Groceries", date(2020, 1, 1)),),
    operating_currencies=("EUR",),
)
_PAID = "Card payment 245.50 EUR at GREEN GROCER. Fee 0.50 EUR. Card *4821."
_PATTERN = "Card payment {amount} {currency} at {payee}. Fee {fee} {fee_currency}. Card {card}."


def _english(key: str, **values: object) -> str:
    return translate("en", key, **values)


def _store(path: Path, *bodies: str) -> NotificationStore:
    store = NotificationStore(path)
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for number, body in enumerate(bodies):
        store.intake(
            IncomingNotification("bank.app", f"key{number}", 100 + number, "v1", "Bank", body),
            now=200,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
    return store


def _synthetic(store: NotificationStore, **options) -> NotificationRuleEditor:
    options.setdefault("ledger", _LEDGER)
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    return NotificationRuleEditor(
        page,
        options.pop("translate", _english),
        store,
        "bank.app",
        today=lambda: date(2026, 11, 23),
        **options,
    )


def _complete(editor: NotificationRuleEditor) -> None:
    editor.name.value = "Card payments"
    editor.body_pattern.value = _PATTERN
    editor.sample_body.value = _PAID
    _set_mapping(editor, "kind", "fixed", "expense")
    for field in ("amount", "currency", "payee", "fee", "fee_currency"):
        _set_mapping(editor, field, "capture", field)
    _set_mapping(editor, "account", "fixed", "Assets:Bank:Main")
    _set_mapping(editor, "category", "fixed", "Expenses:Food:Groceries")
    _set_mapping(editor, "date", "fixed", "2026-11-20")
    _set_mapping(editor, "fee_mode", "fixed", "added")
    editor.render()


def _changed(editor: NotificationRuleEditor, control: ft.TextField, value: str) -> None:
    control.value = value
    editor._draft_changed(ft.Event(name="change", control=control))


def test_editor_starts_with_the_example_and_ends_with_the_test(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        controls = list(editor.form.controls)

        def position(wanted: ft.Control) -> int:
            return next(
                index
                for index, control in enumerate(controls)
                if any(child is wanted for child in _controls(control))
            )

        order = [
            editor.sample_header,
            editor.sample_choice,
            editor.sample_title,
            editor.sample_body,
            editor.ai_callout,
            editor.details_header,
            editor.name,
            editor.title_pattern,
            editor.body_pattern,
            editor.mapping_header,
            editor.currency_symbols,
            editor.test_header,
            editor.test_help,
            editor.test_button,
            editor.sample_result,
        ]
        assert [position(control) for control in order] == sorted(map(position, order))
        assert editor.sample_header.value == "Example notification"
        assert editor.test_header.value == "Test the rule"
        assert editor.test_button.icon == ft.Icons.FACT_CHECK
        assert (editor.sample_title.label, editor.sample_body.label) == ("Title", "Text")
        assert editor.sample_title.counter == editor.sample_body.counter == ""
        # Every mapped field is still there.
        assert len(editor.mappings) == 14


def test_full_width_dropdowns_stretch_with_the_form(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        for control in (
            editor.action,
            editor.sample_choice,
            editor.decimal_separator,
            editor.grouping_separator,
            editor.date_format,
        ):
            assert control.expand is True


def test_pattern_help_has_room_to_wrap(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        for pattern in (editor.title_pattern, editor.body_pattern):
            assert pattern.helper
            assert pattern.helper_max_lines is not None and pattern.helper_max_lines >= 4


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_paired_field_labels_stay_on_one_line(tmp_path: Path, language: str) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(
            store,
            translate=lambda key, **values: translate(language, key, **values),
        )
        for mode, value in editor.mappings.values():
            for control in (mode, value):
                assert isinstance(control.label, ft.Text)
                assert control.label.no_wrap and control.label.max_lines == 1


def test_editor_preselects_the_notification_it_was_started_from(tmp_path: Path) -> None:
    long = "Transfer received 1200.00 EUR from J. SMITH. Available 4380.40 EUR"
    with closing(_store(tmp_path / "n.sqlite", long, _PAID)) as store:
        editor = _synthetic(store, sample_title="Bank", sample_body=long)
        origin = editor.origin

        assert origin is not None and editor.sample_choice.value == origin
        assert editor.samples[origin].body == long
        assert editor.sample_choice.helper_text == "The notification you started from"
        snippets = [option.text or "" for option in editor.sample_choice.options]
        assert snippets[-1] == "Your own text"
        assert all(len(text.split(" · ", 1)[1]) <= 40 for text in snippets[:-1])
        assert snippets[1].endswith("Transfer received 1200.00 EUR from J. S…")

        other = next(key for key in editor.samples if key != origin)
        editor.sample_choice.value = other
        editor._sample_selected(MagicMock())
        assert (editor.sample_title.value, editor.sample_body.value) == ("Bank", _PAID)
        assert editor.sample_choice.helper_text == "Saved notification from this app"

        _changed(editor, editor.sample_body, f"{_PAID} edited")
        assert editor.sample_choice.value == ""
        assert editor.sample_choice.helper_text == ("Type or paste a notification")
        assert sorted(item.body or "" for item in store.items(("unmatched",))) == sorted(
            (long, _PAID)
        )


@pytest.mark.parametrize(("title", "body"), [(None, None), ("Bank", "Typed by hand")])
def test_editor_treats_unknown_text_as_the_users_own(
    tmp_path: Path, title: str | None, body: str | None
) -> None:
    with closing(_store(tmp_path / "n.sqlite", _PAID)) as store:
        editor = _synthetic(store, sample_title=title, sample_body=body)
        assert editor.origin is None and editor.sample_choice.value == ""
        assert editor.sample_choice.helper_text == ("Type or paste a notification")
        assert editor.sample_body.value == (body or "")


def test_ai_controls_stay_hidden_while_ai_is_not_offered(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store, on_ai_settings=AsyncMock())
        assert not editor.ai_callout.visible and not editor.ai_again.visible
        assert not editor.ai_hint.visible
        _changed(editor, editor.body_pattern, "Paid {amount}")
        assert not editor.ai_callout.visible and not editor.ai_again.visible
        assert not editor.ai_hint.visible


def test_unconfigured_ai_offers_settings_without_sending(tmp_path: Path) -> None:
    ready = False
    start = AsyncMock()

    async def configure(refresh) -> None:
        nonlocal ready
        ready = True
        refresh()

    opener = AsyncMock(side_effect=configure)
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store, on_ai=start, on_ai_settings=opener, ai_ready=lambda: ready)

        assert editor.ai_hint.visible
        assert not editor.ai_callout.visible and not editor.ai_again.visible
        assert editor.ai_hint_title.value == "Set up AI rule drafting"
        assert editor.ai_hint_text.value is not None
        assert "only after you confirm it" in editor.ai_hint_text.value
        assert editor.ai_hint_button.content == "AI settings"
        assert editor.ai_hint_button.icon == ft.Icons.SETTINGS

        _changed(editor, editor.body_pattern, "Paid {amount}")
        assert editor.ai_hint.visible and not editor.ai_again.visible
        asyncio.run(editor._open_ai_settings(MagicMock()))
        opener.assert_awaited_once()
        start.assert_not_awaited()
        assert not editor.ai_callout.visible and editor.ai_again.visible
        assert not editor.ai_hint.visible
        assert editor.body_pattern.value == "Paid {amount}"
        assert store.rules("bank.app") == ()


def test_unconfigured_ai_offers_setup_on_an_existing_rule(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _fill_minimum(editor)
        editor.save_rule()
        existing = _synthetic(
            store,
            rule_id=editor.rule_id,
            on_ai=AsyncMock(),
            on_ai_settings=AsyncMock(),
            ai_ready=lambda: False,
        )
        assert existing.ai_hint.visible
        assert not existing.ai_callout.visible and not existing.ai_again.visible


def test_configured_ai_replaces_the_setup_hint(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store, on_ai=AsyncMock(), on_ai_settings=AsyncMock())
        assert editor.ai_callout.visible and not editor.ai_hint.visible


def test_new_rule_invites_ai_until_it_has_a_pattern(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store, on_ai=AsyncMock())
        assert editor.ai_callout.visible and not editor.ai_again.visible
        assert editor.ai_button.content == "Fill in with AI"
        assert editor.ai_button.icon == ft.Icons.AUTO_AWESOME
        assert editor.ai_callout.on_click is None and not editor.ai_callout.ink

        _changed(editor, editor.title_pattern, "Bank")
        assert not editor.ai_callout.visible and editor.ai_again.visible
        assert editor.ai_again_button.content == "Fill in again with AI"
        _changed(editor, editor.title_pattern, "")
        assert editor.ai_callout.visible

        _fill_minimum(editor)
        editor.save_rule()
        existing = _synthetic(store, rule_id=editor.rule_id, on_ai=AsyncMock())
        assert not existing.ai_callout.visible and existing.ai_again.visible
        _changed(existing, existing.body_pattern, "")
        assert not existing.ai_callout.visible and existing.ai_again.visible


def test_ai_draft_opens_with_a_note_and_a_waiting_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        draft = Rule("Draft", "bank.app", "ignore", body=Pattern("Paid {amount}"))
        editor = _synthetic(
            store, draft=draft, sample_body="Paid 5", on_ai=AsyncMock(), ai_drafted=True
        )
        revision = store.rule_revision("bank.app")
        save = MagicMock()
        monkeypatch.setattr(editor, "save_rule", save)
        test = MagicMock(wraps=editor.test_sample)
        monkeypatch.setattr(editor, "test_sample", test)

        dialog = editor.open()

        assert editor.drafted_note.visible
        assert editor.drafted_text.value is not None
        assert editor.drafted_text.value.startswith("Drafted by AI.")
        assert not editor.ai_callout.visible and editor.ai_again.visible
        test.assert_called_once_with()
        save.assert_not_called()
        assert _verdict(editor)[0] == "ignore"
        assert store.rule_revision("bank.app") == revision and store.rules("bank.app") == ()
        # It stays full screen although it is stacked on the editor that asked for it.
        assert isinstance(dialog, EditorDialog) and dialog._top_level is True


def test_copied_rule_is_neither_announced_as_ai_nor_tested(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        draft = Rule("Copy", "bank.app", "ignore", body=Pattern("Paid {amount}"))
        editor = _synthetic(store, draft=draft)
        dialog = editor.open()
        assert not editor.drafted_note.visible
        assert editor.sample_result.controls == []
        assert isinstance(dialog, EditorDialog) and dialog._top_level is None


def test_result_without_a_match_says_which_pattern_differs(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        editor.title_pattern.value = "Bank"
        editor.sample_title.value = "Bank"
        editor.sample_body.value = "Transfer received"

        editor._run_test()

        state, tone, texts = _verdict(editor)
        assert (state, tone, _verdict_icon(editor)) == ("none", "bad", ft.Icons.CANCEL_OUTLINED)
        assert texts == [
            "This rule does not match the example",
            "Title pattern matches",
            "Text pattern does not match",
            "Text outside {…} must match exactly, including spaces and punctuation.",
        ]
        assert _parts(editor) == ["verdict", "now"]
        assert _visible(_part(editor, "now")) == ["Now: No matching rule"]


def test_result_for_a_winning_rule_previews_the_transaction(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)

        editor._run_test()

        state, tone, texts = _verdict(editor)
        assert (state, tone) == ("suggest", "ok")
        assert _verdict_icon(editor) == ft.Icons.CHECK_CIRCLE_OUTLINE
        assert texts == [
            "This rule will suggest a transaction",
            "It matches and is first by priority.",
        ]
        assert _parts(editor) == ["verdict", "now", "preview", "captures"]
        preview = _part(editor, "preview")
        shown = _visible(preview)
        assert shown[0] == "Suggested transaction"
        assert {"GREEN GROCER", "Everyday card → Groceries", "−245.50 EUR"} <= set(shown)
        assert "Fee: 0.50 EUR · Added on top of the amount" in shown
        spoken = [c.semantics_label for c in _controls(preview) if isinstance(c, ft.Text)]
        assert "Expense, −245.50 EUR" in spoken
        everything = " ".join(_visible(editor.sample_result))
        for forbidden in ("=", "..", "Assets:", "Expenses:", "expense", "added"):
            assert forbidden not in everything.replace("Added", ""), forbidden
        captures = _part(editor, "captures")
        assert isinstance(captures, ft.ExpansionTile) and not captures.expanded
        assert isinstance(captures.title, ft.Text)
        assert captures.title.value == "Values found in the text (6)"
        rows = {cast(tuple, row.data)[1]: _visible(row)[1:] for row in captures.controls or []}
        assert rows["amount"] == ["245.50", "Amount"]
        assert rows["payee"] == ["GREEN GROCER", "Payee"]
        assert rows["card"] == ["*4821", "not used"]
        assert store.rules("bank.app") == ()


def test_result_separates_review_questions_from_rule_mistakes(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        _set_mapping(editor, "account", "fixed", "Assets:Bank:Travel")
        _set_mapping(editor, "category", "none", "")

        editor._run_test()

        assert _verdict(editor)[:2] == ("gaps", "warning")
        assert _verdict_icon(editor) == ft.Icons.EDIT_NOTE
        assert _problems(editor) == [("mistake", "Account"), ("todo", "Category")]
        preview = _part(editor, "preview")
        shown = _visible(preview)
        assert "Account · Account currency does not match the extracted currency." in shown
        assert "Category · you will choose it when reviewing" in shown
        assert "→" in shown and "Category" in shown and ".." not in " ".join(shown)
        colors = {
            cast(tuple, row.data)[0]: next(
                c.color for c in _controls(row) if isinstance(c, ft.Text)
            )
            for row in _controls(preview)
            if isinstance(row, ft.Container)
            and isinstance(row.data, tuple)
            and row.data[0] in ("todo", "mistake")
        }
        assert colors == {"mistake": ft.Colors.ERROR, "todo": ft.Colors.ON_SURFACE}


def test_result_for_an_ignore_rule_is_neutral_without_a_preview(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        editor.action.value = "ignore"

        editor._run_test()

        state, tone, texts = _verdict(editor)
        assert (state, tone) == ("ignore", "neutral")
        assert _verdict_icon(editor) == ft.Icons.VISIBILITY_OFF_OUTLINED
        assert texts[0] == "This rule will ignore this notification"
        assert _parts(editor) == ["verdict", "now"]


@pytest.mark.parametrize("matches", [True, False])
def test_result_names_the_rule_that_comes_first(tmp_path: Path, matches: bool) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        store.save_rule(
            "first", Rule("All cards", "bank.app", "ignore", body=Pattern("Card payment{rest}"))
        )
        editor = _synthetic(store)
        _complete(editor)
        if not matches:
            editor.body_pattern.value = "Cash {amount}"
        editor.priority.value = "2"
        revision = store.rule_revision("bank.app")

        editor._run_test()

        state, tone, texts = _verdict(editor)
        assert (state, tone, _verdict_icon(editor)) == ("other", "warning", ft.Icons.LOW_PRIORITY)
        assert texts[0] == "“All cards” handles this notification"
        assert texts[1] == (
            "This rule matches too, but “All cards” comes first."
            if matches
            else "This rule does not match it."
        )
        assert _parts(editor) == ["verdict", "now"]
        assert _visible(_part(editor, "now")) == ["Now: Ignore the notification · All cards"]
        buttons = [c for c in _controls(_part(editor, "verdict")) if isinstance(c, ft.TextButton)]
        assert [button.content for button in buttons] == (["Move to priority 1"] if matches else [])
        if matches:
            before = (editor.name.value, editor.body_pattern.value, editor.enabled.value)
            assert buttons[0].on_click is not None
            cast(Callable[[ft.Event], None], buttons[0].on_click)(
                ft.Event(name="click", control=buttons[0])
            )
            assert editor.priority.value == "1"
            assert (editor.name.value, editor.body_pattern.value, editor.enabled.value) == before
            assert store.rule_revision("bank.app") == revision
            editor._run_test()
            assert _verdict(editor)[0] == "suggest"


def test_invalid_pattern_marks_only_its_field_until_it_changes(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        editor.title_pattern.value = "Bank"
        editor.body_pattern.value = "Paid {amount"

        target = editor._run_test()

        assert target == editor.body_key
        assert editor.title_pattern.error is None
        assert editor.body_pattern.error is not None
        assert editor.body_pattern.error_max_lines == 4  # the message wraps on phones
        assert str(editor.body_pattern.error).startswith("Check the patterns")
        state, tone, texts = _verdict(editor)
        assert (state, tone, _verdict_icon(editor)) == ("fix", "bad", ft.Icons.ERROR_OUTLINE)
        assert texts == ["Fix the marked fields to test the rule"]

        _changed(editor, editor.name, "Renamed")
        assert editor.body_pattern.error is not None
        _changed(editor, editor.body_pattern, "Paid {amount}")
        assert editor.body_pattern.error is None and editor.sample_result.controls == []


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", "", "Enter a rule name and at least one title or body pattern."),
        ("priority", "9", "Enter a whole-number priority within the available rule order."),
        ("currency_symbols", "€ EUR", "Enter unique symbol=CODE mappings with three-letter"),
    ],
)
def test_other_invalid_input_is_explained_without_marking_patterns(
    tmp_path: Path, field: str, value: str, message: str
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        getattr(editor, field).value = value

        target = editor._run_test()

        assert target == editor.test_key
        assert editor.title_pattern.error is None and editor.body_pattern.error is None
        state, tone, texts = _verdict(editor)
        assert (state, tone) == ("invalid", "bad")
        assert texts[0].startswith(message)


@pytest.mark.parametrize("valid", [True, False])
def test_testing_scrolls_to_the_result_or_the_first_mistake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, valid: bool
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        if not valid:
            editor.title_pattern.value = "{bad"
            editor.body_pattern.value = "{bad"
        editor.open()
        scroll = AsyncMock()
        monkeypatch.setattr(editor.form, "scroll_to", scroll)

        asyncio.run(editor._test(MagicMock()))

        target = editor.test_key if valid else editor.title_key
        scroll.assert_awaited_once_with(scroll_key=target, duration=200)
        assert target.startswith("rule-test-" if valid else "rule-title-pattern-")
        keys = [c.key for c in _controls(editor.form) if isinstance(c.key, ft.ScrollKey)]
        assert ft.ScrollKey(target) in keys
        # A rebuilt scroll target must not take a text field's focus with it.
        assert editor.title_pattern.key is None and editor.body_pattern.key is None


def test_failed_scroll_is_logged_and_keeps_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        editor.open()
        monkeypatch.setattr(editor.form, "scroll_to", AsyncMock(side_effect=TimeoutError()))

        asyncio.run(editor._test(MagicMock()))

        assert _verdict(editor)[0] == "suggest"
        assert "was not scrolled into view" in caplog.text
        assert _PAID not in caplog.text


def _capture_rule(editor: NotificationRuleEditor) -> None:
    editor.name.value = "Card purchase"
    editor.body_pattern.value = "Paid {amount} {currency} at {timestamp}"
    _set_mapping(editor, "kind", "fixed", "expense")
    _set_mapping(editor, "amount", "capture", "amount")
    _set_mapping(editor, "currency", "capture", "currency")
    _set_mapping(editor, "account", "fixed", "Assets:Bank:Main")
    _set_mapping(editor, "category", "fixed", "Expenses:Food:Groceries")
    _set_mapping(editor, "date", "capture", "timestamp")
    _set_mapping(editor, "time", "capture", "timestamp")
    editor.render()


def _choose_mapping(editor: NotificationRuleEditor, field: str, name: str) -> None:
    _mode, value = editor.mappings[field]
    value.value = name
    editor._mapping_value_changed(ft.Event(name="select", control=value))


def _blur_pattern(editor: NotificationRuleEditor, field: ft.TextField) -> None:
    assert field.on_blur is not None
    cast(Callable[[ft.Event], None], field.on_blur)(ft.Event(name="blur", control=field))


def _option_keys(editor: NotificationRuleEditor, field: str) -> list[str]:
    return [
        option.key for option in editor.mappings[field][1].options if isinstance(option.key, str)
    ]


def test_removed_capture_marks_fields_and_stops_offering_the_old_name(
    tmp_path: Path,
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)
        assert editor.mappings["date"][1].error_text is None

        _changed(editor, editor.body_pattern, "Paid {amount} {currency} at {date} {time}")

        for field in ("date", "time"):
            mode, value = editor.mappings[field]
            assert mode.value == "capture"
            assert value.value == "timestamp"
            assert "timestamp" not in _option_keys(editor, field)
            assert _option_keys(editor, field) == ["amount", "currency", "date", "time"]
            assert value.error_text == _english("notification_rule_capture_missing")
        assert editor.mappings["amount"][1].value == "amount"
        assert editor.mappings["currency"][1].value == "currency"
        assert editor.mappings["amount"][1].error_text is None
        assert editor.mapping_note.visible
        assert editor.mapping_note.value == (
            "No longer in the pattern: {timestamp}. Choose again in the marked fields."
        )


def test_typing_a_pattern_keeps_choices_of_names_still_present(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)
        before = "Paid {amount} {currency} at {timestamp}"
        prefix = "Paid {amount} {currency} at "
        suffix = "{date} {time}"
        steps = [before[:-length] for length in range(1, len("{timestamp}") + 1)]
        steps.extend(prefix + suffix[:length] for length in range(1, len(suffix) + 1))

        for pattern in steps:
            _changed(editor, editor.body_pattern, pattern)
            for field in ("amount", "currency"):
                _mode, value = editor.mappings[field]
                assert value.value == field
                assert field in _option_keys(editor, field)
                assert value.error_text is None


def test_removed_capture_returns_with_its_choice_and_a_new_choice_clears_the_mark(
    tmp_path: Path,
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)
        changed = "Paid {amount} {currency} at {date} {time}"
        _changed(editor, editor.body_pattern, changed)
        date_mode, date_value = editor.mappings["date"]
        time_mode, time_value = editor.mappings["time"]
        assert date_value.error_text is not None
        assert time_value.error_text is not None

        _changed(editor, editor.body_pattern, "Paid {amount} {currency} at {timestamp}")
        assert date_value.value == time_value.value == "timestamp"
        assert date_value.error_text is None and time_value.error_text is None
        assert "timestamp" in _option_keys(editor, "date")
        assert not editor.mapping_note.visible

        _changed(editor, editor.body_pattern, changed)
        assert date_value.error_text is not None
        _choose_mapping(editor, "date", "date")
        assert (date_mode.value, date_value.value) == ("capture", "date")
        assert date_value.error_text is None
        assert time_value.error_text == _english("notification_rule_capture_missing")
        assert editor.mapping_note.visible
        _choose_mapping(editor, "time", "time")
        assert (time_mode.value, time_value.value) == ("capture", "time")
        assert date_value.error_text is None and time_value.error_text is None
        assert not editor.mapping_note.visible


@pytest.mark.parametrize(
    "pattern",
    [
        "Paid {amount} {currency} on {date}{time}",
        "Paid {amount} {amount} {currency}",
        "Paid {a} {b} {c} {d} {e} {f} {g} {h} {i}",
    ],
    ids=["adjacent", "duplicate", "too-many"],
)
def test_invalid_pattern_is_marked_at_once_and_keeps_the_last_names(
    tmp_path: Path, pattern: str
) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)

        _changed(editor, editor.body_pattern, pattern)

        assert editor.body_pattern.error == _english("notification_rule_error_pattern")
        assert _option_keys(editor, "amount") == ["amount", "currency", "timestamp"]
        assert editor.mappings["amount"][1].error_text is None
        assert editor.mappings["date"][1].error_text is None


def test_a_half_typed_capture_is_reported_after_blur_and_save(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)
        half_typed = "Paid {amount} {currency} at {da"

        _changed(editor, editor.body_pattern, half_typed)
        assert editor.body_pattern.error is None
        assert _option_keys(editor, "amount") == ["amount", "currency", "timestamp"]

        _blur_pattern(editor, editor.body_pattern)
        assert editor.body_pattern.error == _english("notification_rule_error_pattern")

        _changed(editor, editor.body_pattern, "Paid {amount} {currency} at {timestamp}")
        assert editor.body_pattern.error is None
        _changed(editor, editor.body_pattern, half_typed)
        assert editor.body_pattern.error is None
        asyncio.run(editor._save(MagicMock()))
        assert editor.body_pattern.error == _english("notification_rule_error_pattern")
        assert editor.status.value == _english("notification_rule_error_pattern")
        assert store.rules("bank.app") == ()


def test_capture_moved_to_the_title_pattern_keeps_its_choice(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)

        _changed(editor, editor.title_pattern, "Bank {timestamp}")
        _changed(editor, editor.body_pattern, "Paid {amount} {currency} at")

        date_value = editor.mappings["date"][1]
        assert date_value.value == "timestamp"
        assert date_value.error_text is None
        assert "timestamp" in _option_keys(editor, "date")
        assert not editor.mapping_note.visible


def test_switching_fixed_to_from_text_clears_a_stale_value(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        mode, value = editor.mappings["account"]
        assert value.value == "Assets:Bank:Main"

        mode.value = "capture"
        editor._mapping_mode_changed(ft.Event(name="select", control=mode))

        assert value.value is None and value.text is None
        assert value.error_text is None
        assert "Assets:Bank:Main" not in _option_keys(editor, "account")
        assert set(_option_keys(editor, "account")) == {
            "amount",
            "currency",
            "payee",
            "fee",
            "fee_currency",
            "card",
        }
        assert not editor.mapping_note.visible


def test_fixed_missing_category_is_still_offered(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _complete(editor)
        _mode, value = editor.mappings["category"]
        value.value = "Expenses:Old"

        editor.render()

        assert "Expenses:Old" in _option_keys(editor, "category")
        assert value.error_text is None


def test_ignore_action_and_unset_fields_are_not_marked(tmp_path: Path) -> None:
    with closing(_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store)
        _capture_rule(editor)
        _changed(editor, editor.body_pattern, "Paid {amount} {currency} at {date} {time}")
        assert editor.mappings["date"][1].error_text is not None

        editor.action.value = "ignore"
        editor._action_changed(MagicMock())
        assert all(value.error_text is None for _mode, value in editor.mappings.values())
        assert not editor.mapping_note.visible

        editor.action.value = "suggest"
        editor._action_changed(MagicMock())
        assert editor.mappings["date"][1].error_text is not None
        for field in ("date", "time"):
            mode, _value = editor.mappings[field]
            mode.value = "none"
            editor._mapping_mode_changed(ft.Event(name="select", control=mode))
        assert all(value.error_text is None for _mode, value in editor.mappings.values())
        assert not editor.mapping_note.visible


def _missing_timestamp_rule() -> Rule:
    return Rule(
        "Card payments",
        "bank.app",
        "suggest",
        body=Pattern("Paid {amount} {currency} at {date} {time}"),
        enabled=False,
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Bank:Main"),
            category=Value("Expenses:Food:Groceries"),
            date=Value("timestamp", captured=True),
            time=Value("timestamp", captured=True),
        ),
    )


def test_existing_rule_with_a_missing_capture_opens_marked(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "n.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule("stale", _missing_timestamp_rule())

        editor = _synthetic(store, rule_id="stale")

        for field in ("date", "time"):
            _mode, value = editor.mappings[field]
            assert value.error_text == _english("notification_rule_capture_missing")
            assert "timestamp" not in _option_keys(editor, field)
        assert editor.mapping_note.visible


def test_rule_with_a_missing_capture_saves_while_off_and_refuses_when_on(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "n.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule("stale", _missing_timestamp_rule())
        editor = _synthetic(store, rule_id="stale")

        asyncio.run(editor._save(MagicMock()))
        assert len(store.rules("bank.app")) == 1
        reopened = _synthetic(store, rule_id="stale")
        value = reopened.mappings["date"][1]
        assert value.error_text == _english("notification_rule_capture_missing")
        assert value.value == "timestamp"

        revision = store.rule_revision("bank.app")
        reopened.enabled.value = True
        asyncio.run(reopened._save(MagicMock()))
        assert reopened.status.value == _english("notification_rule_error_mapping_config")
        assert store.rule_revision("bank.app") == revision
        assert store.rules("bank.app")[0].rule.enabled is False
