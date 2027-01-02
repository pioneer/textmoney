"""Explicit single-notification rule re-evaluation preview."""

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import date

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_duplicates import notification_duplicates
from app.domain.notification_review import field_changes
from app.domain.notification_rules import Draft, Rule, first_match
from app.infrastructure.notification_import import (
    RulePreview,
    decode_review_draft,
    preview_re_evaluation,
    preview_split,
)
from app.infrastructure.notification_store import (
    NotificationCapacityError,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.localization import format_date_compact, translate_plural
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.entity_labels import entity_display_name
from app.ui.notification_cards import duplicate_reason, reposted_label, rule_heading
from app.ui.notification_draft import info_line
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
    """Preview the current rules for one notification, or for a re-post split off it.

    Pass `saved_rule` after saving one from the notification: a switched-off rule
    is named as such, since the preview leaves it out.
    """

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
        split: bool = False,
        line_kinds: frozenset[str] = frozenset(),
        saved_rule: Rule | None = None,
        now: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        self.page = page
        self.tr = translate
        self.show_codes = show_codes
        self.store = store
        self.on_applied = on_applied
        self.language = language
        self.split = split
        # The transaction types whose open draft is split between categories.
        self.line_kinds = line_kinds
        self.now = now
        self.overwrite_edits = current_fields is not None
        if split and current_fields is not None:
            raise ValueError("A split has no open draft to replace.")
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
        preview = preview_split if split else preview_re_evaluation
        self.preview: RulePreview = preview(
            store, current, ledger, today=today, journal_id=journal_id
        )
        evaluation = self.preview.evaluation
        off = saved_rule if saved_rule is not None and not saved_rule.enabled else None
        # The switched-off rule fits and no other takes its place: only say it is off.
        # A suggestion is still previewed, since applying would remove it.
        self.off_only = (
            off is not None
            and current.status != "pending"
            and evaluation.outcome == "unmatched"
            and first_match(
                (replace(off, enabled=True),), current.app_id, current.title, current.body
            )
            is not None
        )
        off_text = None if off is None else self.tr("notification_rule_off_help", name=off.name)
        # Either may add a transaction the journal already holds.
        self.needs_acknowledgement = split or current.status == "uncertain"
        self.confirm_duplicate = ft.Checkbox(
            label=self.tr("notification_apply_duplicate_ack"),
            visible=self.needs_acknowledgement,
            on_change=self._changed,
        )
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.cancel = ft.TextButton(
            self.tr("notification_close" if self.off_only else "crud_cancel"),
            on_click=self._cancel,
        )
        self.apply = ft.TextButton(
            self.tr("notification_split_confirm" if split else "notification_apply_confirm"),
            disabled=self.needs_acknowledgement,
            on_click=self._apply,
        )
        rule_lines: list[ft.Control] = [
            rule_heading(self.tr, evaluation.rule_name, evaluation.outcome)
        ]
        # Name the rule being replaced; a split record is new and replaces none.
        if not split and current.rule_name and current.rule_name != evaluation.rule_name:
            rule_lines.append(
                info_line(
                    ft.Icons.HISTORY,
                    self.tr("notification_recent_previous_rule", name=current.rule_name),
                )
            )
        # A split record is new, so it has no status to change from.
        if not split and evaluation.outcome != current.status:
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
            *([] if off_text is None else [info_line(ft.Icons.TOGGLE_OFF, off_text)]),
            ft.Text(
                self.tr("notification_split_help" if split else "notification_apply_help"), size=12
            ),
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
        if self.needs_acknowledgement:
            details.append(self._duplicate_section(ledger))
        details.extend([self.confirm_duplicate, self.status])
        if self.off_only:
            assert off_text is not None
            details = [ft.Text(off_text)]
        self.form = ft.Column(details, spacing=10, tight=self.off_only)
        self.dialog: EditorDialog | None = None

    def _duplicate_section(self, ledger: Ledger | None) -> ft.Container:
        """Why this could be a duplicate, and what similar entries the journal holds."""
        reason = reposted_label if self.split else duplicate_reason
        lines: list[ft.Control] = [
            ft.Text(reason(self.tr, self.language(), self.item, self.now()), size=13)
        ]
        draft = self.preview.evaluation.draft
        # Without all three the journal was not searched, so say nothing about it.
        if (
            ledger is not None
            and draft is not None
            and all(draft.get(field) for field in ("date", "amount", "currency"))
        ):
            count = len(notification_duplicates(ledger, draft))
            lines.append(
                ft.Text(
                    translate_plural(
                        self.language(),
                        "notification_apply_journal_matches",
                        "notification_apply_journal_matches.plural",
                        count,
                    )
                    if count
                    else self.tr("notification_apply_journal_no_matches"),
                    size=13,
                    weight=ft.FontWeight.W_600 if count else None,
                )
            )
        return self._section(self.tr("notification_apply_duplicate_section"), lines)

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
            border=ft.Border.all(1, ft.Colors.ERROR) if error else None,
            border_radius=10,
            bgcolor=ft.Colors.ERROR_CONTAINER if error else ft.Colors.SURFACE_CONTAINER,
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
            edited = (
                field_changes(current, prefilled, prefilled, names=names)
                if prefilled is not None
                else ()
            )
            # Removing the suggestion also drops a split between categories.
            labels = [self.tr(_LABELS[entry.name]) for entry in edited]
            if self.line_kinds:
                labels.append(self.tr("split_categories"))
            if labels:
                lines.append(self._warning("notification_apply_edits_discarded", labels))
            return lines
        values = proposed(decode_review_draft(self.preview.evaluation.draft))
        changes = field_changes(current, values, prefilled, names=names)
        kept = (
            [self.tr("notification_apply_lines_kept")]
            if values.get("kind") in self.line_kinds
            else []
        )
        if not changes:
            return [
                ft.Text(self.tr("notification_apply_no_changes")),
                *(ft.Text(text) for text in kept),
            ]
        rows: list[ft.Control] = []
        replaced = [entry.name for entry in changes if entry.edited]
        if replaced:
            rows.append(
                self._warning(
                    "notification_apply_edits_replaced",
                    [self.tr(_LABELS[name]) for name in replaced],
                )
            )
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
        rows.extend(ft.Text(text, size=14) for text in kept)
        return [self._section(self.tr("notification_apply_changes_section"), rows)]

    def _warning(self, key: str, labels: list[str]) -> ft.Text:
        return ft.Text(self.tr(key, fields=", ".join(labels)), weight=ft.FontWeight.W_600)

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

    def open(self) -> ft.AlertDialog:
        if self.off_only:
            # Only a notice: a popup rather than the preview's full-screen editor.
            notice = ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self.tr("notification_rule_off_title"),
                content=self.form,
                actions=[self.cancel],
            )
            show_dialog(self.page, notice)
            return notice
        self.dialog = EditorDialog(
            self.tr("notification_split_title" if self.split else "notification_apply_title"),
            self.form,
            [self.cancel, self.apply],
            compact=lambda: (self.page.width or 600) <= 599,
            cancel_on_back=self._close,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _changed(self, event: ft.Event) -> None:
        self.apply.disabled = self.needs_acknowledgement and not self.confirm_duplicate.value
        if self.dialog and self.dialog.parent is not None:
            self.dialog.update()

    def _close(self) -> None:
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _apply(self, event: ft.Event) -> None:
        if self.needs_acknowledgement and not self.confirm_duplicate.value:
            return
        try:
            item_id = self._write()
        except NotificationCapacityError:
            logger.warning("Notification rule application found the queue full")
            self._refused("notification_inbox_capacity")
        except NotificationStoreError:
            logger.warning("Notification rule application was refused")
            self._refused("notification_apply_failed")
        except sqlite3.Error:
            logger.exception("Notification rule application storage failed")
            self._refused("notification_apply_failed")
        else:
            self.page.pop_dialog()
            self.on_applied(item_id, self.preview.evaluation.outcome)

    def _write(self) -> int:
        """Store the previewed evaluation and say which record now holds it."""
        confirmed = bool(self.confirm_duplicate.value)
        if not self.split:
            self.store.apply_evaluation(
                self.item.id,
                self.preview.snapshot,
                self.preview.evaluation,
                overwrite_edits=self.overwrite_edits,
                confirm_possible_duplicate=confirmed,
            )
            return self.item.id
        # The preview refused an item without a linked re-post.
        assert self.item.last_repost_millis is not None
        return self.store.split_repost(
            self.item.id,
            repost_millis=self.item.last_repost_millis,
            snapshot=self.preview.snapshot,
            evaluation=self.preview.evaluation,
            now=self.now(),
            confirm_possible_duplicate=confirmed,
        )

    def _refused(self, key: str) -> None:
        self.status.value = self.tr(key)
        if self.status.parent is not None:
            self.status.update()
