"""One transaction's Beancount text: the editable field, its error line and Copy."""

import asyncio
from collections.abc import Awaitable, Callable

import flet as ft

from app.domain.ledger import LedgerError
from app.journal import TransactionTextRefused
from app.ui.dialogs import NewlineTextField
from app.ui.journal_viewer import refusal_reason

TRANSACTION_SOURCE_KEY = "transaction-source"
# How long typing must pause before the text is checked.
CHECK_DELAY = 0.3


class TransactionSourceView(ft.Column):
    """The text field, the error under it and Copy. It holds no journal logic.

    `check` refuses a text that is not one transaction in valid syntax; `copy` puts text on the
    clipboard. Neither the text nor an error is ever logged here.
    """

    def __init__(
        self,
        *,
        translate: Callable[..., str],
        localize_error: Callable[[Exception], str],
        update: Callable[[], None],
        check: Callable[[str], Awaitable[None]],
        copy: Callable[[str], Awaitable[None]],
        delay: float = CHECK_DELAY,
    ) -> None:
        self.tr = translate
        self._localize_error = localize_error
        self._request_update = update
        self._check = check
        self._copy = copy
        self._delay = delay
        self._generation = 0
        self.field = NewlineTextField(
            key=TRANSACTION_SOURCE_KEY,
            label=translate("source_text_label"),
            multiline=True,
            min_lines=8,
            text_style=ft.TextStyle(font_family="monospace", size=13),
            autocorrect=False,
            enable_suggestions=False,
            capitalization=ft.TextCapitalization.NONE,
            on_change=self._changed,
        )
        self.error = ft.Text(color=ft.Colors.ERROR, selectable=True, visible=False, size=13)
        self.copied = ft.Text(translate("source_copied"), size=12, visible=False)
        self.copy_button = ft.TextButton(
            translate("source_copy"), icon=ft.Icons.CONTENT_COPY, on_click=self._copy_text
        )
        super().__init__(
            [self.field, self.error, ft.Row([self.copy_button, self.copied])],
            spacing=8,
            tight=True,
            visible=False,
        )

    @property
    def text(self) -> str:
        return self.field.value or ""

    def set_text(self, text: str) -> None:
        """Show `text` as the starting point; whatever was shown or typed before is dropped."""
        self._generation += 1
        self.field.value = text
        self.clear_error()
        self.copied.visible = False

    def show_refusal(self, error: LedgerError) -> None:
        """Say why the text was refused: at its line when the error names one."""
        if isinstance(error, TransactionTextRefused) and error.entry_line is not None:
            message = self.tr(
                "source_error_line",
                line=error.entry_line,
                reason=refusal_reason(self.tr, error.reason),
            )
        else:
            message = self._localize_error(error)
        self.error.value = message
        self.error.visible = True

    def clear_error(self) -> None:
        self.error.value = ""
        self.error.visible = False

    async def _changed(self, event: ft.Event[ft.TextField]) -> None:
        self._generation += 1
        generation = self._generation
        self.copied.visible = False
        await asyncio.sleep(self._delay)
        if generation != self._generation or not self._mounted():
            return
        try:
            await self._check(self.text)
        except TransactionTextRefused as exc:
            if generation != self._generation or not self._mounted():
                return
            self.show_refusal(exc)
        else:
            if generation != self._generation or not self._mounted():
                return
            self.clear_error()
        self._request_update()

    def _mounted(self) -> bool:
        """Whether this view is still on the page; the editor may have closed meanwhile."""
        try:
            _ = self.page
        except RuntimeError:
            return False
        return True

    async def _copy_text(self, event: ft.Event[ft.TextButton]) -> None:
        await self._copy(self.text)
        self.copied.visible = True
        self._request_update()
