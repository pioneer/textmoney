"""Explicit, editable single-sample consent for notification rule drafting."""

import asyncio
import logging
from collections.abc import Callable

import flet as ft

from app.domain.notification_rules import MAX_NOTIFICATION_LENGTH, Rule
from app.infrastructure.ai import AIError, AIService, Model
from app.infrastructure.notification_ai import (
    draft_notification_rule,
    language_label,
    rule_instructions,
    sendable_currencies,
)
from app.infrastructure.notification_store import IncomingNotification, QueueItem
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.notification_samples import (
    sample_option_text,
    sample_origin,
    sample_source_key,
)

logger = logging.getLogger(__name__)

_ERRORS = {
    "ai_unconfigured": "ai_unconfigured",
    "ai_model_unavailable": "ai_model_unavailable",
    "ai_model_changed": "notification_ai_model_changed",
    "ai_key_missing": "ai_key_missing",
    "ai_settings_error": "ai_settings_error",
    "invalid_notification": "notification_ai_sample_required",
    "invalid_credentials": "icon_ai_credentials_error",
    "provider_access_denied": "icon_ai_credentials_error",
    "provider_rate_limit": "icon_ai_rate_error",
    "provider_timeout": "icon_ai_network_error",
    "provider_network_error": "icon_ai_network_error",
    "provider_refusal": "notification_ai_refused",
    "invalid_structured_output": "notification_ai_invalid",
    "notification_ai_invalid_json": "notification_ai_invalid_json",
    "notification_ai_invalid_structure": "notification_ai_invalid_structure",
    "notification_ai_invalid_rule": "notification_ai_invalid_rule",
    "notification_ai_invalid_mapping": "notification_ai_invalid_mapping",
    "notification_ai_sample_mismatch": "notification_ai_sample_mismatch",
}


class NotificationAIConsent:
    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        service: AIService,
        model: Model,
        app_id: str,
        *,
        title: str | None,
        body: str | None,
        on_draft: Callable[[Rule, str | None, str | None], None],
        samples: tuple[IncomingNotification | QueueItem, ...] = (),
        sample_notice: str | None = None,
        currencies: tuple[str, ...] = (),
        language: Callable[[], str] = lambda: "en",
    ) -> None:
        self.page = page
        self.tr = translate
        self.service = service
        self.model = model
        self.app_id = app_id
        self.on_draft = on_draft
        # Fixed at opening, so the request carries exactly what the dialog lists.
        self.currencies = sendable_currencies(currencies)
        self.language = language()
        self.request: asyncio.Task[object] | None = None
        self.samples = {str(index): item for index, item in enumerate(samples)}
        # The saved notification that the given example was taken from, if any.
        self.origin = sample_origin(self.samples, title, body)
        self.sample_choice = ft.Dropdown(
            label=self.tr("notification_rule_sample_choice"),
            value=self.origin or "",
            options=[
                *(
                    ft.DropdownOption(
                        key=key,
                        text=sample_option_text(item, self.language),
                    )
                    for key, item in self.samples.items()
                ),
                ft.DropdownOption(key="", text=self.tr("notification_rule_sample_manual")),
            ],
            helper_text=self.tr(sample_source_key(self.origin or "", self.origin)),
            on_select=self._sample_selected,
            visible=bool(samples),
        )
        self.title = ft.TextField(
            label=self.tr("notification_rule_sample_title"),
            value=title or "",
            max_length=MAX_NOTIFICATION_LENGTH,
            on_change=self._sample_edited,
        )
        self.body = ft.TextField(
            label=self.tr("notification_rule_sample_body"),
            value=body or "",
            multiline=True,
            min_lines=2,
            max_lines=6,
            max_length=MAX_NOTIFICATION_LENGTH,
            on_change=self._sample_edited,
        )
        self.send_currencies = ft.Checkbox(
            value=bool(self.currencies), on_change=self._context_changed
        )
        self.currencies_row, self.currencies_tile = self._context_row(
            self.send_currencies,
            self.tr("notification_ai_currencies", currencies=", ".join(self.currencies)),
        )
        self.currencies_row.visible = bool(self.currencies)
        self.send_language = ft.Checkbox(value=True, on_change=self._context_changed)
        self.language_row, self.language_tile = self._context_row(
            self.send_language,
            self.tr("notification_ai_language", name=language_label(self.language)),
        )
        self.instructions = ft.Text(size=12, selectable=True)
        self.instructions_section = ft.ExpansionTile(
            title=ft.Text(self.tr("notification_ai_instructions"), size=14),
            controls=[self.instructions],
            tile_padding=0,
            expanded_cross_axis_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._render_context()
        self.status = ft.Text(
            value=self.tr(sample_notice) if sample_notice else "",
            color=ft.Colors.ERROR,
            selectable=True,
        )
        self.progress = ft.ProgressRing(width=20, height=20, visible=False)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.send = ft.TextButton(self.tr("notification_ai_send"), on_click=self._send)
        self.form = ft.Column(
            [
                ft.Text(self.tr("notification_ai_consent", model=model.label), selectable=True),
                self.sample_choice,
                self.title,
                self.body,
                ft.Text(self.tr("notification_ai_context"), weight=ft.FontWeight.BOLD),
                self.currencies_row,
                self.language_row,
                self.instructions_section,
                self.progress,
                self.status,
            ],
            spacing=12,
        )
        self.dialog: EditorDialog | None = None

    def open(self) -> EditorDialog:
        self.dialog = EditorDialog(
            self.tr("notification_ai_title"),
            self.form,
            [self.cancel, self.send],
            compact=lambda: (self.page.width or 600) <= 599,
            cancel_on_back=self._close,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> None:
        if self.request is not None and not self.request.done():
            self.request.cancel()
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _send(self, event: ft.Event) -> None:
        if self.request is not None:
            return
        title = (self.title.value or "").strip() or None
        body = (self.body.value or "").strip() or None
        self.request = asyncio.current_task()
        self.send.disabled = True
        self.sample_choice.disabled = True
        self.title.disabled = True
        self.body.disabled = True
        self._disable_context(True)
        self.progress.visible = True
        self.status.value = ""
        if self.dialog and self.dialog.parent is not None:
            self.dialog.update()
        try:
            rule = await draft_notification_rule(
                self.service,
                app_id=self.app_id,
                title=title,
                body=body,
                confirmed=True,
                expected_model_id=self.model.id,
                currencies=self._included_currencies(),
                language=self._included_language(),
            )
        except AIError as exc:
            logger.warning(
                "Notification rule draft failed (code=%s, provider=%s)", exc.code, exc.provider
            )
            self.status.value = (
                f"{self.tr(_ERRORS.get(exc.code, 'notification_ai_failed'))}\n"
                f"{self.tr('notification_ai_error_code', code=exc.code)}"
            )
        else:
            self.request = None
            self.page.pop_dialog()
            self.on_draft(rule, title, body)
        finally:
            self.request = None
            self.send.disabled = False
            self.sample_choice.disabled = False
            self.title.disabled = False
            self.body.disabled = False
            self._disable_context(False)
            self.progress.visible = False
            if self.dialog and self.dialog.parent is not None:
                self.dialog.update()

    def _context_row(
        self, checkbox: ft.Checkbox, text: str
    ) -> tuple[ft.MergeSemantics, ft.ListTile]:
        # The whole row toggles, with the tile's own ripple and one accessible name.
        tile = ft.ListTile(
            title=ft.Text(text, size=14),
            leading=checkbox,
            toggle_inputs=True,
            content_padding=0,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        return ft.MergeSemantics(content=tile), tile

    def _included_currencies(self) -> tuple[str, ...]:
        return self.currencies if self.send_currencies.value else ()

    def _included_language(self) -> str | None:
        return self.language if self.send_language.value else None

    def _disable_context(self, disabled: bool) -> None:
        for control in (
            self.currencies_tile,
            self.send_currencies,
            self.language_tile,
            self.send_language,
        ):
            control.disabled = disabled

    def _render_context(self) -> None:
        self.language_tile.subtitle = (
            None
            if self.send_language.value
            else ft.Text(self.tr("notification_ai_language_omitted"), size=12)
        )
        self.instructions.value = rule_instructions(
            self._included_currencies(), self._included_language()
        )

    def _context_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        self._render_context()
        if self.form.parent is not None:
            self.form.update()

    def _sample_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        item = self.samples.get(self.sample_choice.value or "")
        if item is not None:
            self.title.value = item.title or ""
            self.body.value = item.body or ""
        self.status.value = ""
        self._render_source()
        if self.form.parent is not None:
            self.form.update()

    def _sample_edited(self, event: ft.Event) -> None:
        item = self.samples.get(self.sample_choice.value or "")
        if item is not None and (
            (self.title.value or "") != (item.title or "")
            or (self.body.value or "") != (item.body or "")
        ):
            # Edited text is the user's own; the saved notification stays as it was.
            self.sample_choice.value = ""
            self._render_source()
            if self.form.parent is not None:
                self.form.update()

    def _render_source(self) -> None:
        self.sample_choice.helper_text = self.tr(
            sample_source_key(self.sample_choice.value or "", self.origin)
        )
