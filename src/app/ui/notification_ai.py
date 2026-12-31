"""Explicit, editable single-sample consent for notification rule drafting."""

import asyncio
import logging
from collections.abc import Callable

import flet as ft

from app.domain.notification_rules import MAX_NOTIFICATION_LENGTH, Rule
from app.infrastructure.ai import AIError, AIService, Model
from app.infrastructure.notification_ai import (
    draft_notification_rule,
    sendable_currencies,
)
from app.infrastructure.notification_store import IncomingNotification, QueueItem
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.fields import FieldSurface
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
        # Fixed at opening, so the request stays stable while the dialog is open.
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
                FieldSurface(self.sample_choice),
                FieldSurface(self.title),
                self.body,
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
                currencies=self.currencies,
                language=self.language,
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
            self.progress.visible = False
            if self.dialog and self.dialog.parent is not None:
                self.dialog.update()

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
