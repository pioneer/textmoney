"""Explicit single-notification rule re-evaluation preview."""

import logging
import sqlite3
from collections.abc import Callable, Mapping
from datetime import date

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_review import field_changes
from app.domain.notification_rules import Draft
from app.infrastructure.notification_import import (
    RulePreview,
    decode_review_draft,
    preview_re_evaluation,
)
from app.infrastructure.notification_store import (
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.localization import format_date_compact
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.entity_labels import entity_display_name
from app.ui.notification_rules import describe_draft_errors

logger = logging.getLogger(__name__)

_FIELDS = (
    ("kind", "notification_rule_kind"),
    ("amount", "notification_rule_amount"),
    ("currency", "notification_rule_currency"),
    ("account", "notification_rule_account"),
    ("destination", "notification_rule_destination"),
    ("destination_amount", "notification_rule_destination_amount"),
    ("category", "notification_rule_category"),
    ("payee", "notification_rule_payee"),
    ("description", "notification_rule_description"),
    ("date", "notification_rule_date"),
    ("time", "notification_rule_time"),
    ("fee_enabled", "transfer_fee_enabled"),
    ("fee", "transfer_fee"),
    ("fee_mode", "transfer_mode"),
    ("fee_category", "transfer_fee_category"),
    ("fee_currency", "exchange_fee_currency"),
    ("reference", "incoming_reference_label"),
)
_LABELS = dict(_FIELDS)
_KINDS = frozenset({"expense", "income", "transfer", "reimbursement", "adjustment"})


class NotificationRuleApplication:
    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        store: NotificationStore,
        item: QueueItem,
        *,
        ledger: Ledger | None,
        today: date,
        journal_id: str | None,
        current_fields: Mapping[str, str | None] | None,
        proposed_fields: Callable[[Draft], Mapping[str, str | None]] | None = None,
        prefilled_fields: Mapping[str, str | None] | None = None,
        on_applied: Callable[[int, str], None],
        language: Callable[[], str] = lambda: "en",
        show_codes: Callable[[], bool] = lambda: False,
    ) -> None:
        self.page = page
        self.tr = translate
        self.show_codes = show_codes
        self.store = store
        self.on_applied = on_applied
        self.language = language
        self.overwrite_edits = current_fields is not None
        if (current_fields is None) != (proposed_fields is None):
            raise ValueError("An open draft needs its current and its proposed values.")
        for fields in (current_fields, prefilled_fields):
            if fields is not None and (
                set(fields) != set(_LABELS)
                or any(
                    value is not None and not isinstance(value, str) for value in fields.values()
                )
            ):
                raise NotificationStoreError("Review all transaction draft fields before applying.")
        current = next(
            (
                candidate
                for candidate in store.items(
                    ("pending", "unmatched", "ignored", "uncertain"),
                    app_id=item.app_id,
                    with_content=True,
                )
                if candidate.id == item.id
            ),
            None,
        )
        if current is None or current.review_snapshot != item.review_snapshot:
            raise NotificationStoreError("Notification changed; review it again.")
        self.item = current
        self.preview: RulePreview = preview_re_evaluation(
            store, current, ledger, today=today, journal_id=journal_id
        )
        self.confirm_duplicate = ft.Checkbox(
            label=self.tr("notification_apply_duplicate_ack"),
            visible=current.status == "uncertain",
            on_change=self._changed,
        )
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.apply = ft.TextButton(
            self.tr("notification_apply_confirm"),
            disabled=current.status == "uncertain",
            on_click=self._apply,
        )
        evaluation = self.preview.evaluation
        rule_lines: list[ft.Control] = [
            ft.Row(
                [
                    ft.Text(
                        self.tr("notification_inbox_rule_caught"),
                        color=ft.Colors.ON_SURFACE_VARIANT,
                        size=12,
                    ),
                    ft.Text(
                        evaluation.rule_name or self.tr("notification_no_rule"),
                        weight=ft.FontWeight.W_600,
                    ),
                ],
                wrap=True,
                spacing=4,
            ),
            ft.Text(
                self.tr(
                    {
                        "pending": "notification_rule_outcome_suggest",
                        "ignored": "notification_rule_outcome_ignore",
                        "unmatched": "notification_rule_outcome_unmatched",
                    }[evaluation.outcome]
                ),
                size=12,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
        ]
        if evaluation.outcome != current.status:
            rule_lines.append(
                ft.Text(
                    self.tr(
                        "notification_apply_outcome_change",
                        before=self.tr(f"notification_inbox_status_{current.status}"),
                        after=self.tr(f"notification_inbox_status_{evaluation.outcome}"),
                    )
                )
            )
        details: list[ft.Control] = [
            ft.Text(self.tr("notification_apply_help"), size=12),
            self._section(self.tr("notification_apply_rule_section"), rule_lines),
        ]
        if current_fields is not None and proposed_fields is not None:
            details.extend(
                self._draft_changes(current_fields, proposed_fields, prefilled_fields, ledger)
            )
        else:
            fields = self._field_rows(evaluation.draft or {}, ledger)
            if fields:
                details.append(
                    self._section(
                        self.tr("notification_apply_fields_section"),
                        [ft.Text(value, selectable=True, size=14) for value in fields],
                    )
                )
        errors = describe_draft_errors(self.tr, self.preview.evaluation.draft)
        if errors:
            details.append(
                self._section(
                    self.tr("notification_apply_actions_required"),
                    [
                        ft.Text(f"• {error}", size=13, color=ft.Colors.ERROR, selectable=True)
                        for error in errors
                    ],
                    error=True,
                )
            )
        details.extend([self.confirm_duplicate, self.status])
        self.form = ft.Column(details, spacing=10)
        self.dialog: EditorDialog | None = None

    @staticmethod
    def _section(title: str, controls: list[ft.Control], *, error: bool = False) -> ft.Container:
        return ft.Container(
            content=ft.Column(
                [
                    ft.Text(
                        title,
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.ERROR if error else ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    *controls,
                ],
                spacing=6,
                tight=True,
            ),
            padding=12,
            border=ft.Border.all(
                1,
                ft.Colors.ERROR if error else ft.Colors.OUTLINE_VARIANT,
            ),
            border_radius=10,
            bgcolor=ft.Colors.ERROR_CONTAINER if error else ft.Colors.SURFACE_CONTAINER_LOW,
        )

    def _draft_changes(
        self,
        current: Mapping[str, str | None],
        proposed: Callable[[Draft], Mapping[str, str | None]],
        prefilled: Mapping[str, str | None] | None,
        ledger: Ledger | None,
    ) -> list[ft.Control]:
        """Say what happens to the open draft, naming the edits that would be lost."""
        names = tuple(_LABELS)
        if self.preview.evaluation.outcome != "pending":
            lines: list[ft.Control] = [ft.Text(self.tr("notification_apply_removes_suggestion"))]
            if prefilled is not None:
                edited = field_changes(current, prefilled, prefilled, names=names)
                if edited:
                    lines.append(
                        self._warning(
                            "notification_apply_edits_discarded", [entry.name for entry in edited]
                        )
                    )
            return lines
        changes = field_changes(
            current,
            proposed(decode_review_draft(self.preview.evaluation.draft)),
            prefilled,
            names=names,
        )
        if not changes:
            return [ft.Text(self.tr("notification_apply_no_changes"))]
        rows: list[ft.Control] = []
        replaced = [entry.name for entry in changes if entry.edited]
        if replaced:
            rows.append(self._warning("notification_apply_edits_replaced", replaced))
        for entry in changes:
            text = ft.Text(
                self.tr(
                    "notification_apply_change",
                    field=self.tr(_LABELS[entry.name]),
                    before=self._display(entry.name, entry.before, ledger),
                    after=self._display(entry.name, entry.after, ledger),
                ),
                selectable=True,
                size=14,
            )
            if not entry.edited:
                rows.append(text)
                continue
            marker = ft.Row(
                [
                    ft.Icon(ft.Icons.EDIT_NOTE, size=16, color=ft.Colors.TERTIARY),
                    ft.Text(
                        self.tr("notification_apply_replaces_edit"),
                        size=12,
                        color=ft.Colors.TERTIARY,
                        expand=True,
                    ),
                ],
                spacing=4,
            )
            rows.append(ft.Column([text, marker], spacing=2, tight=True))
        return [self._section(self.tr("notification_apply_changes_section"), rows)]

    def _warning(self, key: str, names: list[str]) -> ft.Text:
        fields = ", ".join(self.tr(_LABELS[name]) for name in names)
        return ft.Text(self.tr(key, fields=fields), weight=ft.FontWeight.W_600)

    def _display(self, field: str, value: str | None, ledger: Ledger | None) -> str:
        """One form or draft value in the words the user knows it by."""
        if value is None or not value.strip():
            return self.tr("notification_apply_empty")
        if field in {"account", "destination", "category", "fee_category"}:
            entries = (
                ()
                if ledger is None
                else ledger.accounts
                if field in {"account", "destination"}
                else ledger.categories
            )
            name = next((entry.name for entry in entries if entry.id == value), "")
            display = entity_display_name(value, name)
            return f"{display} ({value})" if self.show_codes() else display
        if field == "kind" and value in _KINDS:
            return self.tr(f"kind_{value}")
        if field == "fee_mode" and value in {"added", "deducted"}:
            return self.tr(f"transfer_{value}")
        if field == "fee_enabled":
            return self.tr(
                "notification_apply_yes" if value == str(True) else "notification_apply_no"
            )
        if field == "date":
            try:
                return format_date_compact(date.fromisoformat(value), self.language())
            except ValueError:
                return value  # The open form already holds it in the interface's format.
        return value

    def _field_rows(self, draft: Mapping[str, object], ledger: Ledger | None) -> list[str]:
        """Summarize a new draft where there is no open one to compare it with."""
        values = {
            field: str(value)
            for field in _LABELS
            if (value := draft.get(field)) is not None and str(value)
        }

        def shown(field: str) -> str:
            return self._display(field, values[field], ledger)

        def line(label: str, value: str) -> str:
            return f"{self.tr(label)}: {value}"

        rows: list[str] = []
        if "kind" in values:
            rows.append(line("notification_rule_kind", shown("kind")))
        if "amount" in values:
            amount = f"{values['amount']} {values.get('currency', '')}".strip()
            rows.append(line("notification_rule_amount", amount))
        rows.extend(
            line(_LABELS[field], shown(field))
            for field in ("account", "destination", "category")
            if field in values
        )
        if "destination_amount" in values:
            rows.append(line("notification_rule_destination_amount", values["destination_amount"]))
        if values.get("fee", "0") != "0":
            fee = f"{values['fee']} {values.get('fee_currency', '')}".strip()
            rows.append(line("transfer_fee", fee))
            if "fee_mode" in values:
                rows.append(line("transfer_mode", shown("fee_mode")))
        when = [shown("date")] if "date" in values else []
        when += [values["time"]] if "time" in values else []
        if when:
            rows.append(line("notification_rule_date", " · ".join(when)))
        rows.extend(
            line(_LABELS[field], values[field])
            for field in ("payee", "description")
            if field in values
        )
        return rows

    def open(self) -> EditorDialog:
        self.dialog = EditorDialog(
            self.tr("notification_apply_title"),
            self.form,
            [self.cancel, self.apply],
            compact=lambda: (self.page.width or 600) <= 599,
            cancel_on_back=self._close,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _changed(self, event: ft.Event) -> None:
        self.apply.disabled = self.item.status == "uncertain" and not self.confirm_duplicate.value
        if self.dialog and self.dialog.parent is not None:
            self.dialog.update()

    def _close(self) -> None:
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _apply(self, event: ft.Event) -> None:
        if self.item.status == "uncertain" and not self.confirm_duplicate.value:
            return
        try:
            self.store.apply_evaluation(
                self.item.id,
                self.preview.snapshot,
                self.preview.evaluation,
                overwrite_edits=self.overwrite_edits,
                confirm_possible_duplicate=bool(self.confirm_duplicate.value),
            )
        except NotificationStoreError:
            logger.warning("Notification rule application was refused")
            self.status.value = self.tr("notification_apply_failed")
            if self.status.parent is not None:
                self.status.update()
        except sqlite3.Error:
            logger.exception("Notification rule application storage failed")
            self.status.value = self.tr("notification_apply_failed")
            if self.status.parent is not None:
                self.status.update()
        else:
            self.page.pop_dialog()
            self.on_applied(self.item.id, self.preview.evaluation.outcome)
