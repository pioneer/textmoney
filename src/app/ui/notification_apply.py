"""Explicit single-notification rule re-evaluation preview."""

import logging
import sqlite3
from collections.abc import Callable, Mapping
from datetime import date

import flet as ft

from app.domain.ledger import Ledger
from app.infrastructure.notification_import import RulePreview, preview_re_evaluation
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
_PRESERVED_FIELDS = frozenset(
    {"fee_enabled", "fee", "fee_mode", "fee_category", "fee_currency", "reference"}
)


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
        if current_fields is not None and (
            set(current_fields) != {field for field, _ in _FIELDS}
            or any(
                value is not None and not isinstance(value, str)
                for value in current_fields.values()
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
        before: Mapping[str, object] = (
            current_fields if current_fields is not None else item.draft or {}
        )
        after = self.preview.evaluation.draft or {}
        details: list[ft.Control] = [ft.Text(self.tr("notification_apply_help"), size=12)]
        if self.overwrite_edits:
            details.append(ft.Text(self.tr("notification_apply_overwrite")))
        details.append(
            self._section(
                self.tr("notification_apply_rule_section"),
                [
                    ft.Row(
                        [
                            ft.Text(
                                self.tr("notification_inbox_rule_caught"),
                                color=ft.Colors.ON_SURFACE_VARIANT,
                                size=12,
                            ),
                            ft.Text(
                                self.preview.evaluation.rule_name
                                or self.tr("notification_no_rule"),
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
                            }[self.preview.evaluation.outcome]
                        ),
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
            )
        )

        fields = self._field_rows(before, after, ledger)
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

    def _field_rows(
        self,
        before: Mapping[str, object],
        after: Mapping[str, object],
        ledger: Ledger | None,
    ) -> list[str]:
        values: dict[str, str | None] = {}
        for field, _label in _FIELDS:
            value = before.get(field) if field in _PRESERVED_FIELDS else after.get(field)
            if value is not None and str(value):
                values[field] = str(value)
        account_names = (
            {account.id: account.name for account in ledger.accounts} if ledger is not None else {}
        )
        category_names = (
            {category.id: category.name for category in ledger.categories}
            if ledger is not None
            else {}
        )

        def entity(field: str, names: dict[str, str]) -> str | None:
            identifier = values.get(field)
            if not identifier:
                return None
            display = entity_display_name(identifier, names.get(identifier, ""))
            return f"{display} ({identifier})" if self.show_codes() else display

        rows: list[str] = []
        kind = values.get("kind")
        if kind:
            rows.append(
                f"{self.tr('notification_rule_kind')}: "
                f"{self.tr(f'kind_{kind}') if kind in {'expense', 'income', 'transfer'} else kind}"
            )
        amount = values.get("amount")
        currency = values.get("currency")
        if amount:
            rows.append(f"{self.tr('notification_rule_amount')}: {amount} {currency}".strip())
        for field, label, names in (
            ("account", "notification_rule_account", account_names),
            ("destination", "notification_rule_destination", account_names),
            ("category", "notification_rule_category", category_names),
        ):
            value = entity(field, names)
            if value:
                rows.append(f"{self.tr(label)}: {value}")
        destination_amount = values.get("destination_amount")
        if destination_amount:
            rows.append(f"{self.tr('notification_rule_destination_amount')}: {destination_amount}")
        fee = values.get("fee")
        fee_currency = values.get("fee_currency")
        if fee and fee != "0":
            rows.append(f"{self.tr('transfer_fee')}: {fee} {fee_currency}".strip())
        fee_mode = values.get("fee_mode")
        if fee and fee_mode in ("added", "deducted"):
            rows.append(f"{self.tr('transfer_mode')}: {self.tr(f'transfer_{fee_mode}')}")
        occurred = values.get("date")
        clock = values.get("time")
        if occurred:
            try:
                occurred = format_date_compact(date.fromisoformat(occurred), self.language())
            except ValueError:
                occurred = values.get("date")
        if occurred or clock:
            rows.append(
                f"{self.tr('notification_rule_date')}: "
                f"{occurred or ''}{' · ' if occurred and clock else ''}{clock or ''}".strip()
            )
        for field, label in (
            ("payee", "notification_rule_payee"),
            ("description", "notification_rule_description"),
            ("reference", "incoming_reference_label"),
        ):
            value = values.get(field)
            if value:
                rows.append(f"{self.tr(label)}: {value}")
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
