"""Reusable, local-only editor for named notification import rules."""

import asyncio
import logging
import sqlite3
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date
from typing import Literal, cast
from uuid import uuid4

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_rules import (
    NotificationRuleError,
    Pattern,
    Rule,
    TransactionMapping,
    Value,
)
from app.infrastructure.notification_import import RuleTest, test_rule
from app.infrastructure.notification_store import NotificationStore, NotificationStoreError
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.entity_labels import (
    category_choices,
    choice_suffixes,
    entity_display_name,
    ledger_names,
)
from app.ui.fields import FieldSurface, pinned_field_height
from app.ui.notification_draft import DraftProblem
from app.ui.notification_rule_test import TestedForm, result_view, verdict
from app.ui.notification_samples import (
    sample_option_text,
    sample_origin,
    sample_source_key,
)
from app.ui.operation_summary import EntityIcon, no_entity_icon
from app.ui.tree_style import (
    TREE_MENU_ROW_HEIGHT,
    TREE_MOBILE_MENU_ROW_HEIGHT,
    CategoryMenuAnchor,
    category_menu_base_style,
    category_menu_options,
)

logger = logging.getLogger(__name__)

Translate = Callable[..., str]
DraftCallback = Callable[[Rule, str | None, str | None], None]
AIStarter = Callable[[str | None, str | None, DraftCallback], Awaitable[None]]
AISettingsOpener = Callable[[Callable[[], None]], Awaitable[None]]

_MAPPING_FIELDS = (
    ("kind", "notification_rule_kind"),
    ("amount", "notification_rule_amount"),
    ("currency", "notification_rule_currency"),
    ("account", "notification_rule_account"),
    ("destination", "notification_rule_destination"),
    ("destination_amount", "notification_rule_destination_amount"),
    ("fee", "transfer_fee"),
    ("fee_currency", "exchange_fee_currency"),
    ("fee_mode", "notification_rule_fee_mode"),
    ("category", "notification_rule_category"),
    ("payee", "notification_rule_payee"),
    ("description", "notification_rule_description"),
    ("date", "notification_rule_date"),
    ("time", "notification_rule_time"),
)
_MAPPING_MODES = ("none", "fixed", "capture")
# Android gives UI tests no label of a text field or menu, so these carry an identifier
# (their `resource-id`), which is neither shown nor announced.
RULE_NAME_IDENTIFIER = "rule-name"
RULE_BODY_PATTERN_IDENTIFIER = "rule-body-pattern"
_GROUPING_SEPARATORS: dict[str, str | None] = {
    "none": None,
    ".": ".",
    ",": ",",
    "space": " ",
    "nbsp": "\u00a0",
    "narrow": "\u202f",
}
# Paired mode/value fields share a fixed-width desktop editor; the category
# menu spans that full form width with the same 8-pixel gap between fields.
_DESKTOP_FORM_WIDTH = 360
_MAPPING_ROW_SPACING = 8
_COMPACT_MAX_WIDTH = 599
_CATEGORY_MENU_HEIGHT = 672
# A phone-width outlined field needs several lines for its pattern help.
_PATTERN_HELP_LINES = 8
# Flet scrolls without waiting for the layout that a new result still needs.
_LAYOUT_SECONDS = 0.15
_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y")
_DRAFT_ERROR_KEYS = {
    "Required for import.": "notification_rule_error_required",
    "Mapped value is missing.": "notification_rule_error_missing",
    "Choose expense, income, or transfer.": "notification_rule_error_kind",
    "Amount must be positive.": "notification_rule_error_positive",
    "Map the currency to a three-letter code.": "notification_rule_error_currency",
    "Fee cannot be negative.": "notification_rule_error_fee",
    "Map the fee currency to a three-letter code.": "notification_rule_error_currency",
    "Fee mode must be added or deducted.": "notification_rule_error_fee_mode",
    "Date must be between 1970-01-01 and today.": "notification_rule_error_date_range",
    "Date does not match the configured format.": "notification_rule_error_date_format",
    "Time must be a local HH:MM or HH:MM:SS value.": "notification_rule_error_time",
    "Account is missing or inactive in the selected journal.": "notification_rule_error_account",
    "Account currency does not match the extracted currency.": (
        "notification_rule_error_account_currency"
    ),
    "Account is not open on this date.": "notification_rule_error_account_date",
    "Transfer accounts must be different.": "notification_rule_error_transfer",
    "Same-currency transfers must have matching amounts.": (
        "notification_rule_error_transfer_amount"
    ),
    "Category is unavailable for this transaction type.": "notification_rule_error_category",
    "Category is not open on this date.": "notification_rule_error_category_date",
    "Payee is invalid.": "notification_rule_error_payee",
    "Description is invalid.": "notification_rule_error_description",
}
_RULE_ERROR_KEYS = {
    "Pattern must contain 1-512 characters.": "notification_rule_error_pattern",
    "Invalid capture name or unclosed brace.": "notification_rule_error_pattern",
    "Capture names must be unique.": "notification_rule_error_pattern",
    "A pattern may contain at most 8 captures.": "notification_rule_error_pattern",
    "Adjacent captures need a literal separator.": "notification_rule_error_pattern",
    "Unescaped closing brace.": "notification_rule_error_pattern",
    "Title and body captures must have distinct names.": "notification_rule_error_pattern",
    "Rule name and source app are required.": "notification_rule_error_name_pattern",
    "A title or body pattern is required.": "notification_rule_error_name_pattern",
    "Enter a value for every mapped field.": "notification_rule_error_mapping_config",
    "An enabled rule refers to an undefined capture.": "notification_rule_error_mapping_config",
    "Priority must be a positive whole number.": "notification_rule_error_priority",
    "Priority is outside the available rule order.": "notification_rule_error_priority",
    "Decimal and grouping separators must differ.": "notification_rule_error_number_format",
    "Unsupported grouping separator.": "notification_rule_error_number_format",
    "Use one symbol=CODE mapping per line.": "notification_rule_error_currency_config",
    "Currency symbols must be unique.": "notification_rule_error_currency_config",
    "Currency symbol mappings need explicit currency codes.": (
        "notification_rule_error_currency_config"
    ),
}


def draft_problems(
    translate: Translate, draft: dict[str, object] | None
) -> tuple[DraftProblem, ...]:
    errors = draft.get("errors") if draft else None
    if not isinstance(errors, (list, tuple)):
        return ()
    labels = dict(_MAPPING_FIELDS)
    return tuple(
        DraftProblem(
            translate(labels.get(pair[0], "notification_rule_mapping")),
            translate(_DRAFT_ERROR_KEYS.get(message, "notification_rule_error_other")),
            asked_at_review=message == "Required for import.",
        )
        for pair in errors
        if isinstance(pair, (list, tuple))
        and len(pair) == 2
        and isinstance(pair[0], str)
        and isinstance((message := pair[1]), str)
    )


def describe_draft_errors(translate: Translate, draft: dict[str, object] | None) -> list[str]:
    return [f"{problem.field}: {problem.message}" for problem in draft_problems(translate, draft)]


def _anchored(key: str, control: ft.Control) -> ft.Column:
    """Put a scroll target above a control.

    A scroll key rebuilds the widget it marks, so it marks an empty box, never an input.
    The gap keeps an outlined field's floating label in view after scrolling there.
    """
    return ft.Column(
        [ft.Container(key=ft.ScrollKey(key), height=0), control],
        spacing=8,
        tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )


def mapping_mode_identifier(field: str) -> str:
    return f"rule-{field}-mode"


def mapping_value_identifier(field: str) -> str:
    return f"rule-{field}-value"


def _field_label(text: str) -> ft.Text:
    """Keep a paired field's outlined label on one line inside its half width."""
    return ft.Text(text, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, no_wrap=True)


def _strip_unfinished_capture(source: str) -> str:
    """Remove a capture whose opening brace has no closing brace, ignoring doubled braces."""
    pos = 0
    while pos < len(source):
        char = source[pos]
        if char in "{}" and source[pos : pos + 2] == char * 2:
            pos += 2
            continue
        if char == "{":
            end = pos + 1
            while end < len(source) and source[end] not in "{}":
                end += 1
            if end < len(source) and source[end] == "}":
                pos = end + 1
                continue
            return source[:pos] + _strip_unfinished_capture(source[end:])
        pos += 1
    return source


def _only_unfinished_capture(source: str) -> bool:
    """Whether a pattern fails only because a capture name is still being typed."""
    stripped = _strip_unfinished_capture(source)
    if stripped == source:
        return False
    if not stripped:
        return True
    try:
        Pattern.parse(stripped)
    except NotificationRuleError:
        return False
    return True


class NotificationRuleEditor:
    """Build and test a rule draft, then save it with a revision check.

    Construct with a selected source app. New rules start disabled. The editor
    owns only the rule form; testing never changes the store or journal.
    Pass `on_ai` where drafting is available and `ai_ready` to check configuration.
    While unconfigured, `on_ai_settings` opens setup and refreshes this editor.
    Mark a draft that AI has just proposed with `ai_drafted`.
    """

    def __init__(
        self,
        page: ft.Page,
        translate: Translate,
        store: NotificationStore,
        app_id: str,
        *,
        rule_id: str | None = None,
        draft: Rule | None = None,
        sample_title: str | None = None,
        sample_body: str | None = None,
        ledger: Ledger | None = None,
        today: Callable[[], date] = date.today,
        on_saved: Callable[[Rule], None] | None = None,
        on_ai: AIStarter | None = None,
        on_ai_settings: AISettingsOpener | None = None,
        ai_ready: Callable[[], bool] = lambda: True,
        ai_drafted: bool = False,
        language: Callable[[], str] = lambda: "en",
        entity_icon: EntityIcon = no_entity_icon,
        show_codes: Callable[[], bool] = lambda: False,
        mobile: Callable[[], bool] | None = None,
    ) -> None:
        self.page = page
        self.tr = translate
        self.show_codes = show_codes
        self._mobile = mobile or self._platform_is_mobile
        self.store = store
        self.app_id = app_id
        self.ledger = ledger
        self.today = today
        self.on_saved = on_saved
        self.on_ai = on_ai
        self.on_ai_settings = on_ai_settings
        self.ai_ready = ai_ready
        self.ai_drafted = ai_drafted
        self.language = language
        self.entity_icon = entity_icon
        self.entries = store.rules(app_id)
        if draft is not None and (rule_id is not None or draft.app_id != app_id):
            raise NotificationStoreError("Rule draft must use the selected source app.")
        self.rule_id = rule_id or str(uuid4())
        self.current = next((entry for entry in self.entries if entry.id == self.rule_id), None)
        if rule_id is not None and self.current is None:
            raise NotificationStoreError("Rule does not exist for this source app.")
        initial = (
            self.current.rule if self.current else replace(draft, enabled=False) if draft else None
        )
        self.expected_revision = store.rule_revision(app_id)
        self.saved_rule: Rule | None = None

        self.name = ft.TextField(max_length=120, on_change=self._draft_changed)
        self.source = ft.TextField(value=app_id, read_only=True)
        self.action = ft.Dropdown(
            value="suggest",
            options=[],
            expand=True,
            on_select=self._action_changed,
        )
        self.title_pattern = ft.TextField(
            max_length=512,
            helper_max_lines=_PATTERN_HELP_LINES,
            error_max_lines=4,
            on_change=self._draft_changed,
            on_blur=self._pattern_blur,
        )
        self.body_pattern = ft.TextField(
            max_length=512,
            helper_max_lines=_PATTERN_HELP_LINES,
            error_max_lines=4,
            on_change=self._draft_changed,
            on_blur=self._pattern_blur,
        )
        self._pattern_capture_names: dict[str, tuple[str, ...]] = {"title": (), "body": ()}
        self.enabled = ft.Checkbox(value=False, on_change=self._draft_changed)
        self.priority = ft.TextField(on_change=self._draft_changed)
        self.decimal_separator = ft.Dropdown(
            value=".", options=[], expand=True, on_select=self._draft_changed
        )
        self.grouping_separator = ft.Dropdown(
            value="none", options=[], expand=True, on_select=self._draft_changed
        )
        self.date_format = ft.Dropdown(
            value="%Y-%m-%d", options=[], expand=True, on_select=self._draft_changed
        )
        self.currency_symbols = ft.TextField(
            multiline=True, min_lines=2, max_lines=4, on_change=self._draft_changed
        )
        self.samples = {
            str(item.id): item
            for item in store.items(
                ("pending", "unmatched", "ignored", "uncertain"),
                app_id=app_id,
                with_content=True,
                newest_first=True,
            )
        }
        # The saved notification that the given example was taken from, if any.
        self.origin = sample_origin(self.samples, sample_title, sample_body)
        self.sample_choice = ft.Dropdown(
            value=self.origin or "", expand=True, on_select=self._sample_selected
        )
        self.sample_title = ft.TextField(
            value=sample_title or "", max_length=4096, counter="", on_change=self._draft_changed
        )
        self.sample_body = ft.TextField(
            value=sample_body or "",
            multiline=True,
            min_lines=2,
            max_lines=4,
            max_length=4096,
            counter="",
            on_change=self._draft_changed,
        )
        self.sample_result = ft.Column(
            spacing=10, tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.status = ft.Text()
        self.sample_header, self.details_header, self.mapping_header, self.test_header = (
            ft.Text(size=16, weight=ft.FontWeight.W_600) for _ in range(4)
        )
        self.test_help = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.mapping_note = ft.Text(size=12, color=ft.Colors.ERROR, visible=False)
        self.test_button = ft.OutlinedButton(icon=ft.Icons.FACT_CHECK, on_click=self._test)
        # Scroll targets are looked up page-wide, and editors can be stacked.
        suffix = uuid4().hex[:8]
        self.test_key = f"rule-test-{suffix}"
        self.title_key = f"rule-title-pattern-{suffix}"
        self.body_key = f"rule-body-pattern-{suffix}"
        self._build_ai_controls()
        self.cancel_button = ft.TextButton(on_click=self._cancel)
        self.save_button = ft.TextButton(on_click=self._save)
        self.mappings: dict[str, tuple[ft.Dropdown, ft.Dropdown]] = {}
        self._category_compact = self._is_compact()
        self.category_row = ft.Row(
            spacing=_MAPPING_ROW_SPACING,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.form = ft.Column(
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.dialog: EditorDialog | None = None

        for field, _label in _MAPPING_FIELDS:
            source = getattr(initial.mapping, field) if initial and initial.mapping else None
            mode = "none" if source is None else "capture" if source.captured else "fixed"
            self.mappings[field] = (
                ft.Dropdown(
                    value=mode,
                    options=[],
                    data=field,
                    expand=True,
                    on_select=self._mapping_mode_changed,
                ),
                ft.Dropdown(
                    value=source.text if source is not None else None,
                    text=source.text if source is not None else "",
                    options=[],
                    expand=True,
                    editable=True,
                    on_select=self._mapping_value_changed,
                    on_text_change=self._mapping_value_changed,
                ),
            )

        if initial is not None:
            self.name.value = initial.name
            self.action.value = initial.action
            self.title_pattern.value = initial.title.source if initial.title else ""
            self.body_pattern.value = initial.body.source if initial.body else ""
            self.enabled.value = initial.enabled
            self.priority.value = str(
                self.entries.index(self.current) + 1 if self.current else len(self.entries) + 1
            )
            if initial.mapping:
                self.decimal_separator.value = initial.mapping.decimal_separator
                self.grouping_separator.value = next(
                    (
                        key
                        for key, value in _GROUPING_SEPARATORS.items()
                        if value == initial.mapping.grouping_separator
                    ),
                    "none",
                )
                self.date_format.value = initial.mapping.date_format
                self.currency_symbols.value = "\n".join(
                    f"{symbol}={code}" for symbol, code in initial.mapping.currency_symbols
                )
        else:
            self.priority.value = str(len(self.entries) + 1)

        self._build_form()
        self.render()

    def _build_ai_controls(self) -> None:
        color = ft.Colors.ON_PRIMARY_CONTAINER
        self.ai_title = ft.Text(size=15, weight=ft.FontWeight.W_600, color=color)
        self.ai_text = ft.Text(size=13, color=color)
        self.ai_button = ft.FilledButton(icon=ft.Icons.AUTO_AWESOME, on_click=self._ai)
        self.ai_callout = ft.Container(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(ft.Icons.AUTO_AWESOME, size=24, color=color),
                            ft.Column(
                                [self.ai_title, self.ai_text], spacing=2, tight=True, expand=True
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    ft.Row([self.ai_button], alignment=ft.MainAxisAlignment.END, wrap=True),
                ],
                spacing=10,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=14,
            border_radius=16,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
        )
        self.ai_again_button = ft.OutlinedButton(icon=ft.Icons.AUTO_AWESOME, on_click=self._ai)
        self.ai_again = ft.Row([self.ai_again_button], wrap=True)
        self.ai_hint_title = ft.Text(size=14, weight=ft.FontWeight.W_600)
        self.ai_hint_text = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.ai_hint_button = ft.TextButton(icon=ft.Icons.SETTINGS, on_click=self._open_ai_settings)
        self.ai_hint = ft.Container(
            ft.Column(
                [
                    ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.LIGHTBULB_OUTLINE,
                                size=20,
                                color=ft.Colors.ON_SURFACE_VARIANT,
                            ),
                            ft.Column(
                                [self.ai_hint_title, self.ai_hint_text],
                                spacing=2,
                                tight=True,
                                expand=True,
                            ),
                        ],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    ),
                    ft.Row([self.ai_hint_button], alignment=ft.MainAxisAlignment.END, wrap=True),
                ],
                spacing=8,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            padding=14,
            border_radius=16,
            bgcolor=ft.Colors.SURFACE_CONTAINER,
            visible=False,
        )
        note_color = ft.Colors.ON_SECONDARY_CONTAINER
        self.drafted_text = ft.Text(size=13, color=note_color, expand=True)
        self.drafted_note = ft.Container(
            ft.Row(
                [ft.Icon(ft.Icons.AUTO_AWESOME, size=20, color=note_color), self.drafted_text],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            border_radius=12,
            bgcolor=ft.Colors.SECONDARY_CONTAINER,
            visible=self.ai_drafted,
        )

    def _build_form(self) -> None:
        rows: list[ft.Control] = [
            self.drafted_note,
            self.sample_header,
            FieldSurface(self.sample_choice),
            FieldSurface(self.sample_title),
            self.sample_body,
            self.ai_callout,
            self.ai_hint,
            self.ai_again,
            self.details_header,
            ft.Semantics(content=FieldSurface(self.name), identifier=RULE_NAME_IDENTIFIER),
            FieldSurface(self.source),
            FieldSurface(self.action),
            _anchored(self.title_key, FieldSurface(self.title_pattern)),
            _anchored(
                self.body_key,
                ft.Semantics(
                    content=FieldSurface(self.body_pattern),
                    identifier=RULE_BODY_PATTERN_IDENTIFIER,
                ),
            ),
            self.enabled,
            FieldSurface(self.priority),
            self.mapping_header,
            self.mapping_note,
        ]
        for field, _label in _MAPPING_FIELDS:
            mode, value = self.mappings[field]
            if field == "category":
                self.category_row.controls = [
                    FieldSurface(mode),
                    FieldSurface(self._category_menu_anchor(value)),
                ]
                rows.append(self.category_row)
            else:
                rows.append(
                    ft.Row(
                        [
                            ft.Semantics(
                                content=FieldSurface(mode),
                                identifier=mapping_mode_identifier(field),
                                expand=True,
                            ),
                            ft.Semantics(
                                content=FieldSurface(value),
                                identifier=mapping_value_identifier(field),
                                expand=True,
                            ),
                        ],
                        spacing=_MAPPING_ROW_SPACING,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                    )
                )
        rows.extend(
            [
                FieldSurface(self.decimal_separator),
                FieldSurface(self.grouping_separator),
                FieldSurface(self.date_format),
                self.currency_symbols,
                _anchored(self.test_key, self.test_header),
                self.test_help,
                self.test_button,
                self.sample_result,
                self.status,
            ]
        )
        self.form.controls = rows

    def render(self) -> None:
        """Apply localized labels without replacing any user-entered values."""
        self.details_header.value = self.tr("notification_rule_details")
        self.mapping_header.value = self.tr("notification_rule_mapping")
        self.sample_header.value = self.tr("notification_rule_sample")
        self.test_header.value = self.tr("notification_rule_test_title")
        self.test_help.value = self.tr("notification_rule_test_help")
        self.name.label = self.tr("notification_rule_name")
        self.source.label = self.tr("notification_rule_source")
        self.action.label = self.tr("notification_rule_action")
        self.action.options = [
            ft.DropdownOption(key="suggest", text=self.tr("notification_rule_suggest")),
            ft.DropdownOption(key="ignore", text=self.tr("notification_rule_ignore")),
        ]
        self.title_pattern.label = self.tr("notification_rule_title_pattern")
        self.title_pattern.helper = self.tr("notification_rule_pattern_help")
        self.body_pattern.label = self.tr("notification_rule_body_pattern")
        self.body_pattern.helper = self.tr("notification_rule_pattern_help")
        self.enabled.label = self.tr("notification_rule_enabled")
        self.priority.label = self.tr("notification_rule_priority")
        for field, label_key in _MAPPING_FIELDS:
            mode, value = self.mappings[field]
            mode.label = _field_label(self.tr(label_key))
            mode.options = [
                ft.DropdownOption(
                    key=choice,
                    text=self.tr(
                        {
                            "none": "notification_rule_unmapped",
                            "fixed": "notification_rule_fixed",
                            "capture": "notification_rule_capture",
                        }[choice]
                    ),
                )
                for choice in _MAPPING_MODES
            ]
            value.label = _field_label(self.tr("notification_rule_mapping_value"))
            value.disabled = mode.value == "none" or self.action.value == "ignore"
            self._mapping_options(field, mode, value)
        self._mark_missing_captures()
        self.decimal_separator.label = self.tr("notification_rule_decimal_separator")
        self.decimal_separator.options = [
            ft.DropdownOption(key=".", text="."),
            ft.DropdownOption(key=",", text=","),
        ]
        self.grouping_separator.label = self.tr("notification_rule_grouping_separator")
        self.grouping_separator.options = [
            ft.DropdownOption(key=key, text=self.tr(f"notification_rule_group_{key}"))
            for key in _GROUPING_SEPARATORS
        ]
        self.date_format.label = self.tr("notification_rule_date_format")
        self.date_format.options = [
            ft.DropdownOption(key=value, text=self.tr(f"notification_rule_date_{index}"))
            for index, value in enumerate(_DATE_FORMATS)
        ]
        self.currency_symbols.label = self.tr("notification_rule_currency_symbols")
        self.sample_choice.label = self.tr("notification_rule_sample_choice")
        self.sample_choice.options = [
            *(
                ft.DropdownOption(
                    key=key,
                    text=sample_option_text(item, self.language()),
                )
                for key, item in self.samples.items()
            ),
            ft.DropdownOption(key="", text=self.tr("notification_rule_sample_manual")),
        ]
        choice = self.sample_choice.value or ""
        self.sample_choice.helper_text = self.tr(sample_source_key(choice, self.origin))
        self.sample_title.label = self.tr("notification_rule_sample_title")
        self.sample_body.label = self.tr("notification_rule_sample_body")
        self.ai_title.value = self.tr("notification_rule_ai_title")
        self.ai_text.value = self.tr("notification_rule_ai_text")
        self.ai_button.content = self.tr("notification_rule_ai_button")
        self.ai_again_button.content = self.tr("notification_rule_ai_again")
        self.drafted_text.value = self.tr("notification_rule_ai_drafted")
        self.ai_hint_title.value = self.tr("notification_rule_ai_setup_title")
        self.ai_hint_text.value = self.tr("notification_rule_ai_setup_text")
        self.ai_hint_button.content = self.tr("notification_rule_ai_setup_button")
        self._render_ai_controls()
        self.test_button.content = self.tr("notification_rule_test")
        self.cancel_button.content = self.tr("crud_cancel")
        self.save_button.content = self.tr("crud_save")

    def _render_ai_controls(self) -> None:
        starting = (
            self.current is None and not self.title_pattern.value and not self.body_pattern.value
        )
        offered = self.on_ai is not None
        ready = offered and self.ai_ready()
        self.ai_callout.visible = ready and starting
        self.ai_hint.visible = offered and not ready and self.on_ai_settings is not None
        self.ai_again.visible = ready and not starting

    def _action_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        self._clear_feedback()
        self.render()
        self._update_form()

    def _mapping_mode_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        self._clear_feedback()
        changed = event.control if isinstance(event.control, ft.Dropdown) else None
        fields = (
            [field for field, (mode, _value) in self.mappings.items() if mode is changed]
            if changed is not None
            else [
                field for field, (mode, _value) in self.mappings.items() if mode.value == "capture"
            ]
        )
        names = self._capture_names()
        for field in fields:
            mode, value = self.mappings[field]
            if mode.value == "capture" and value.value and value.value not in names:
                value.value = None
                value.text = None
        self.render()
        self._update_form()

    def _mapping_value_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if event.control.editable:
            event.control.value = event.control.text
        self._clear_feedback()
        if event.control is self.mappings["kind"][1]:
            self.render()
        else:
            self._mark_missing_captures()
        self._update_form()

    def _capture_names(self) -> tuple[str, ...]:
        names: list[str] = []
        for key, source in (
            ("title", self.title_pattern.value),
            ("body", self.body_pattern.value),
        ):
            if not source:
                self._pattern_capture_names[key] = ()
                continue
            try:
                parsed = Pattern.parse(source)
            except NotificationRuleError:
                pass
            else:
                self._pattern_capture_names[key] = parsed.capture_names
            names.extend(self._pattern_capture_names[key])
        return tuple(dict.fromkeys(names))

    def _mark_missing_captures(self) -> None:
        """Mark fields whose capture left the pattern, and summarise them above the rows."""
        names = set(self._capture_names())
        missing: list[str] = []
        suggest = self.action.value == "suggest"
        for mode, value in self.mappings.values():
            chosen = value.value or ""
            absent = (
                suggest
                and mode.value == "capture"
                and isinstance(chosen, str)
                and bool(chosen)
                and chosen not in names
            )
            value.error_text = self.tr("notification_rule_capture_missing") if absent else None
            if absent and chosen not in missing:
                missing.append(chosen)
        self.mapping_note.visible = bool(missing)
        self.mapping_note.value = (
            self.tr(
                "notification_rule_captures_missing",
                names=", ".join(f"{{{name}}}" for name in missing),
            )
            if missing
            else ""
        )

    def _suffixes(self, labels: dict[str, str], ambiguous: set[str]) -> dict[str, str]:
        names = ledger_names(self.ledger) if self.ledger is not None else {}
        return choice_suffixes(
            labels, labels, names, self.tr, show_codes=self.show_codes(), ambiguous=ambiguous
        )

    def _platform_is_mobile(self) -> bool:
        return self.page.platform in {ft.PagePlatform.ANDROID, ft.PagePlatform.IOS}

    def _is_compact(self) -> bool:
        width = self.page.width
        return not isinstance(width, (int, float)) or width <= _COMPACT_MAX_WIDTH

    def _entity_label(self, identifier: str, label: ft.Control) -> ft.Control:
        image = self.entity_icon(identifier)
        if image is None:
            return label
        expand = label.expand
        label.expand = True
        return ft.Row([image, label], spacing=8, expand=expand)

    @staticmethod
    def _selector_text(label: str, suffix: str | None) -> ft.Text:
        return ft.Text(
            label,
            max_lines=2,
            spans=(
                [
                    ft.TextSpan(label),
                    ft.TextSpan(
                        f" ({suffix})",
                        style=ft.TextStyle(size=12, color=ft.Colors.OUTLINE),
                    ),
                ]
                if suffix
                else None
            ),
        )

    def _category_option(
        self, identifier: str, label: str, *, suffix: str | None = None
    ) -> ft.DropdownOption:
        return ft.DropdownOption(
            key=identifier,
            text=f"{label} ({suffix})" if suffix else label,
            content=ft.Container(
                self._entity_label(identifier, self._selector_text(label, suffix)),
                padding=ft.Padding.only(left=16 * max(0, identifier.count(":") - 1)),
            ),
        )

    def _wide_category_menu(self, dropdown: ft.Dropdown) -> ft.Dropdown:
        field_width = (_DESKTOP_FORM_WIDTH - _MAPPING_ROW_SPACING) / 2
        field_left = field_width + _MAPPING_ROW_SPACING
        base = category_menu_base_style(self.page) or ft.MenuStyle()
        dropdown.menu_width = _DESKTOP_FORM_WIDTH
        dropdown.menu_style = replace(
            base,
            alignment=ft.Alignment(-1 - 2 * field_left / field_width, -1),
        )
        return dropdown

    def _category_menu_anchor(self, dropdown: ft.Dropdown) -> ft.Dropdown | CategoryMenuAnchor:
        if not self._category_compact:
            return self._wide_category_menu(dropdown)
        dropdown.menu_width = None
        dropdown.menu_style = None
        return CategoryMenuAnchor(
            dropdown,
            menu_style_provider=lambda: category_menu_base_style(self.page),
            mobile=True,
            menu_height=_CATEGORY_MENU_HEIGHT,
            field_height=pinned_field_height(self.page.platform),
        )

    def _apply_compact(self, compact: bool) -> None:
        if compact == self._category_compact or len(self.category_row.controls) < 2:
            return
        self._category_compact = compact
        dropdown = self.mappings["category"][1]
        current = self.category_row.controls[1]
        content = current.wrapped if isinstance(current, FieldSurface) else current
        if isinstance(content, CategoryMenuAnchor):
            content.restore()
        self.category_row.controls[1] = FieldSurface(self._category_menu_anchor(dropdown))

    def _mapping_options(self, field: str, mode: ft.Dropdown, value: ft.Dropdown) -> None:
        selected_mode = cast(str, mode.value or "none")
        selected_value = value.value
        options: list[ft.DropdownOption] = []
        editable = False
        if selected_mode == "capture":
            options = [
                ft.DropdownOption(key=name, text=f"{{{name}}}") for name in self._capture_names()
            ]
        elif selected_mode == "fixed":
            if field == "kind":
                options = [
                    ft.DropdownOption(key=kind, text=self.tr(f"kind_{kind}"))
                    for kind in ("expense", "income", "transfer")
                ]
            elif field == "fee_mode":
                options = [
                    ft.DropdownOption(key=mode, text=self.tr(f"transfer_{mode}"))
                    for mode in ("added", "deducted")
                ]
            elif field in ("account", "destination") and self.ledger is not None:
                accounts = sorted(
                    (account for account in self.ledger.accounts if account.usable(self.today())),
                    key=lambda account: account.id.split(":"),
                )
                labels = {
                    account.id: entity_display_name(account.id, account.name)
                    for account in accounts
                }
                counts = Counter(labels.values())
                suffixes = self._suffixes(
                    labels, {key for key, label in labels.items() if counts[label] > 1}
                )
                options = [
                    ft.DropdownOption(
                        key=identifier,
                        text=f"{label} ({suffixes[identifier]})"
                        if identifier in suffixes
                        else label,
                    )
                    for identifier, label in labels.items()
                ]
            elif field in ("currency", "fee_currency") and self.ledger is not None:
                currencies = dict.fromkeys(self.ledger.known_currencies())
                options = [
                    ft.DropdownOption(key=currency, text=currency) for currency in currencies
                ]
            elif field == "category" and self.ledger is not None:
                kind_mode, kind_value = self.mappings["kind"]
                fixed_kind = kind_value.value if kind_mode.value == "fixed" else None
                root = {"expense": "Expenses:", "income": "Income:"}.get(str(fixed_kind or ""))
                choices = category_choices(
                    self.ledger, root=root, selected=selected_value, today=self.today()
                )
                labels = {identifier: label for identifier, label, _ in choices}
                suffixes = self._suffixes(
                    labels, {identifier for identifier, _, ambiguous in choices if ambiguous}
                )
                options = [
                    self._category_option(identifier, label, suffix=suffixes.get(identifier))
                    for identifier, label in labels.items()
                ]
                if selected_value and selected_value not in {option.key for option in options}:
                    options.append(
                        self._category_option(
                            str(selected_value),
                            entity_display_name(str(selected_value), ""),
                        )
                    )
                mobile = self._mobile()
                options = category_menu_options(
                    options,
                    mobile=mobile,
                    row_height=(TREE_MOBILE_MENU_ROW_HEIGHT if mobile else TREE_MENU_ROW_HEIGHT),
                    entity_label=self._entity_label,
                )
            else:
                editable = True
        value.editable = editable
        if (
            selected_value
            and selected_mode != "capture"
            and selected_value not in {option.key for option in options}
            and options
        ):
            label = str(selected_value)
            if field in ("account", "destination", "category"):
                label = entity_display_name(str(selected_value), "")
            options.append(ft.DropdownOption(key=str(selected_value), text=label))
        value.options = options
        if editable:
            value.text = selected_value or value.text or ""
        elif selected_value:
            value.value = selected_value

    def _sample_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        item = self.samples.get(self.sample_choice.value or "")
        if item is not None:
            self.sample_title.value = item.title or ""
            self.sample_body.value = item.body or ""
        self._clear_feedback()
        self.render()
        self._update_form()

    def _pattern_error(self, field: ft.TextField, *, allow_unfinished: bool) -> str | None:
        source = field.value or ""
        if not source:
            return None
        try:
            Pattern.parse(source)
        except NotificationRuleError as exc:
            if allow_unfinished and _only_unfinished_capture(source):
                return None
            return self.tr(_RULE_ERROR_KEYS.get(str(exc), "notification_rule_invalid"))
        return None

    def _pattern_blur(self, event: ft.Event[ft.TextField]) -> None:
        field = event.control
        if field is self.title_pattern or field is self.body_pattern:
            field.error = self._pattern_error(cast(ft.TextField, field), allow_unfinished=False)
        else:
            self._mark_patterns()
        self._update_form()

    def _draft_changed(self, event: ft.Event) -> None:
        self._clear_feedback()
        if event.control is self.title_pattern or event.control is self.body_pattern:
            field = cast(ft.TextField, event.control)
            field.error = self._pattern_error(field, allow_unfinished=True)
            self.render()
        elif event.control is self.sample_title or event.control is self.sample_body:
            item = self.samples.get(self.sample_choice.value or "")
            if item is not None and (
                (self.sample_title.value or "") != (item.title or "")
                or (self.sample_body.value or "") != (item.body or "")
            ):
                # Edited text is the user's own; the saved notification stays as it was.
                self.sample_choice.value = ""
                self.render()
        self._update_form()

    def _clear_feedback(self) -> None:
        self.sample_result.controls = []
        self.status.value = ""

    def _update_form(self) -> None:
        if self.form.parent is not None:
            self.form.update()

    def _priority(self) -> int:
        try:
            position = int(self.priority.value or "")
        except ValueError as exc:
            raise NotificationRuleError("Priority must be a positive whole number.") from exc
        entries = self.store.rules(self.app_id)
        current = any(entry.id == self.rule_id for entry in entries)
        remaining = len(entries) - int(current)
        if not 1 <= position <= remaining + 1:
            raise NotificationRuleError("Priority is outside the available rule order.")
        return position - 1

    def _currency_mappings(self) -> tuple[tuple[str, str], ...]:
        mappings: list[tuple[str, str]] = []
        for line in (self.currency_symbols.value or "").splitlines():
            item = line.strip()
            if not item:
                continue
            symbol, separator, code = item.partition("=")
            if not separator:
                raise NotificationRuleError("Use one symbol=CODE mapping per line.")
            mappings.append((symbol.strip(), code.strip().upper()))
        return tuple(mappings)

    def build_rule(self) -> Rule:
        """Build the current form as a validated domain rule."""
        title_text = self.title_pattern.value or ""
        body_text = self.body_pattern.value or ""
        title = Pattern.parse(title_text) if title_text else None
        body = Pattern.parse(body_text) if body_text else None
        action = cast(str, self.action.value)
        mapping: TransactionMapping | None = None
        if action == "suggest":
            values: dict[str, Value | None] = {}
            for field, (mode, entry) in self.mappings.items():
                selected_mode = cast(str, mode.value)
                text = (
                    (entry.value or entry.text or "").strip()
                    if entry.editable
                    else (entry.value or "").strip()
                )
                if selected_mode == "none":
                    values[field] = None
                elif selected_mode in ("fixed", "capture") and text:
                    values[field] = Value(text, captured=selected_mode == "capture")
                else:
                    raise NotificationRuleError("Enter a value for every mapped field.")
            grouping_key = self.grouping_separator.value
            if not isinstance(grouping_key, str) or grouping_key not in _GROUPING_SEPARATORS:
                raise NotificationRuleError("Unsupported grouping separator.")
            grouping = _GROUPING_SEPARATORS[grouping_key]
            mapping = TransactionMapping(
                kind=values["kind"],
                amount=values["amount"],
                currency=values["currency"],
                account=values["account"],
                destination=values["destination"],
                destination_amount=values["destination_amount"],
                fee=values["fee"],
                fee_currency=values["fee_currency"],
                fee_mode=values["fee_mode"],
                category=values["category"],
                payee=values["payee"],
                description=values["description"],
                date=values["date"],
                time=values["time"],
                decimal_separator=cast(str, self.decimal_separator.value),
                grouping_separator=grouping,
                date_format=cast(
                    Literal["%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"],
                    self.date_format.value,
                ),
                currency_symbols=self._currency_mappings(),
            )
        rule = Rule(
            name=(self.name.value or "").strip(),
            app_id=self.app_id,
            action=cast(Literal["suggest", "ignore"], action),
            title=title,
            body=body,
            enabled=bool(self.enabled.value),
            mapping=mapping,
        )
        if rule.enabled and rule.missing_captures():
            raise NotificationRuleError("An enabled rule refers to an undefined capture.")
        return rule

    def test_sample(self) -> RuleTest:
        """Run explicit, non-persisting priority/match preview for the current form."""
        before_revision = self.store.rule_revision(self.app_id)
        result = test_rule(
            self.store,
            self.rule_id,
            self.build_rule(),
            self._priority(),
            title=(self.sample_title.value or "") or None,
            body=(self.sample_body.value or "") or None,
            ledger=self.ledger,
            today=self.today(),
        )
        after_revision = self.store.rule_revision(self.app_id)
        if before_revision != after_revision:
            raise NotificationStoreError("Rules changed; test the rule again.")
        self.expected_revision = after_revision
        self.entries = self.store.rules(self.app_id)
        self.current = next((entry for entry in self.entries if entry.id == self.rule_id), None)
        return result

    def save_rule(self) -> Rule:
        """Persist the rule draft only if the source app's order is unchanged."""
        rule = self.build_rule()
        self.store.save_rule(
            self.rule_id,
            rule,
            position=self._priority(),
            expected_revision=self.expected_revision,
        )
        self.saved_rule = rule
        return rule

    def _result(self, result: RuleTest) -> list[ft.Control]:
        others = [entry for entry in self.entries if entry.id != self.rule_id]
        winner = next(
            (
                (priority, entry.rule.name)
                for priority, entry in enumerate(others, start=1)
                if entry.id == result.winning_rule_id
            ),
            None,
        )
        item = self.samples.get(self.sample_choice.value or "")
        return result_view(
            self.tr,
            self.language(),
            result,
            TestedForm(
                rule_id=self.rule_id,
                rule=self.build_rule(),
                title=self.sample_title.value or "",
                body=self.sample_body.value or "",
                posted=item.posted if item is not None else None,
                ledger=self.ledger,
                winner_name=winner[1] if winner else None,
                winner_priority=winner[0] if winner else None,
                problems=draft_problems(self.tr, result.evaluation.draft),
                field_labels=_MAPPING_FIELDS,
                entity_icon=self.entity_icon,
            ),
            on_move=self._move_priority,
        )

    def _mark_patterns(self) -> str | None:
        """Put each unreadable pattern's reason on its field; return the first one's anchor."""
        first: str | None = None
        for field, key in (
            (self.title_pattern, self.title_key),
            (self.body_pattern, self.body_key),
        ):
            field.error = self._pattern_error(field, allow_unfinished=False)
            if field.error is not None:
                first = first or key
        return first

    def _show_failure(self, title: str, state: str = "failed") -> None:
        self.sample_result.controls = [verdict(state, "bad", ft.Icons.ERROR_OUTLINE, title)]

    def _run_test(self) -> str:
        """Show what the form would do with the example; return what to bring into view."""
        self.title_pattern.error = self.body_pattern.error = None
        try:
            self.sample_result.controls = self._result(self.test_sample())
        except NotificationRuleError as exc:
            marked = self._mark_patterns()
            if marked is not None:
                self._show_failure(self.tr("notification_rule_verdict_fix"), "fix")
                return marked
            self._show_failure(
                self.tr(_RULE_ERROR_KEYS.get(str(exc), "notification_rule_test_failed")), "invalid"
            )
        except (NotificationStoreError, ValueError):
            self._show_failure(self.tr("notification_rule_test_failed"))
        except sqlite3.Error:
            logger.exception("Notification rule test storage failed")
            self._show_failure(self.tr("notification_rule_test_failed"))
        return self.test_key

    def _move_priority(self, event: ft.Event) -> None:
        """Only edit the form; nothing is saved until the user saves."""
        self.priority.value = str(event.control.data)
        self._clear_feedback()
        self._update_form()

    def open(self) -> EditorDialog:
        """Show the editor with the shared adaptive and keyboard-safe dialog."""
        self.render()
        if self.ai_drafted:
            # The test is local and read-only, so the verdict can already be waiting.
            self._run_test()
        self.dialog = EditorDialog(
            self.tr("notification_rule_editor"),
            self.form,
            [self.cancel_button, self.save_button],
            compact=lambda: (self.page.width or 600) <= _COMPACT_MAX_WIDTH,
            cancel_on_back=self._close,
            full_screen=self.ai_drafted,
            on_layout=self._apply_compact,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> None:
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _open_ai_settings(self, event: ft.Event) -> None:
        """Point to the settings that enable drafting; send nothing from here."""

        def refresh() -> None:
            self._render_ai_controls()
            self._update_form()

        if self.on_ai_settings is not None:
            await self.on_ai_settings(refresh)

    async def _ai(self, event: ft.Event) -> None:
        if self.on_ai is None or not self.ai_ready():
            return

        def open_draft(rule: Rule, title: str | None, body: str | None) -> None:
            def saved(rule: Rule) -> None:
                self._close()
                if self.on_saved is not None:
                    self.on_saved(rule)

            NotificationRuleEditor(
                self.page,
                self.tr,
                self.store,
                self.app_id,
                draft=rule,
                sample_title=title,
                sample_body=body,
                ledger=self.ledger,
                today=self.today,
                on_saved=saved,
                on_ai=self.on_ai,
                on_ai_settings=self.on_ai_settings,
                ai_ready=self.ai_ready,
                ai_drafted=True,
                language=self.language,
                show_codes=self.show_codes,
                mobile=self._mobile,
            ).open()

        await self.on_ai(
            self.sample_title.value or None, self.sample_body.value or None, open_draft
        )

    async def _test(self, event: ft.Event) -> None:
        target = self._run_test()
        self._update_form()
        if self.dialog is None:
            return
        await asyncio.sleep(_LAYOUT_SECONDS)
        try:
            await self.form.scroll_to(scroll_key=target, duration=200)
        except (RuntimeError, TimeoutError):
            logger.warning("Rule test result was not scrolled into view", exc_info=True)

    async def _save(self, event: ft.Event) -> None:
        try:
            rule = self.save_rule()
        except NotificationRuleError as exc:
            self._mark_patterns()
            self.status.value = self.tr(_RULE_ERROR_KEYS.get(str(exc), "notification_rule_invalid"))
            self._update_form()
        except NotificationStoreError as exc:
            key = (
                "notification_rule_conflict"
                if "changed" in str(exc).casefold()
                else "notification_rule_save_failed"
            )
            self.status.value = self.tr(key)
        except sqlite3.Error:
            logger.exception("Notification rule save storage failed")
            self.status.value = self.tr("notification_rule_save_failed")
        else:
            self._close()
            if self.on_saved is not None:
                self.on_saved(rule)
        if self.status.parent is not None:
            self.status.update()
