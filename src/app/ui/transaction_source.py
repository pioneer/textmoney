"""Beancount text in a field: its error line and Copy, or Paste when adding transactions."""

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

    `check` refuses a text that is not valid; `copy` puts text on the clipboard. Given `paste`
    (which reads the clipboard) instead of `copy`, the row holds Paste: it fills an empty field
    with the clipboard text, or adds it after one blank line. `line_key` is the message for an
    error at a line, and `help_text` is shown above the field. Neither the text nor an error is
    ever logged here.
    """

    def __init__(
        self,
        *,
        translate: Callable[..., str],
        localize_error: Callable[[Exception], str],
        update: Callable[[], None],
        check: Callable[[str], Awaitable[None]],
        copy: Callable[[str], Awaitable[None]] | None = None,
        paste: Callable[[], Awaitable[str | None]] | None = None,
        line_key: str = "source_error_line",
        help_text: str | None = None,
        delay: float = CHECK_DELAY,
    ) -> None:
        assert (copy is None) != (paste is None), "a source view copies or pastes"
        self.tr = translate
        self._localize_error = localize_error
        self._request_update = update
        self._check = check
        self._copy = copy
        self._paste = paste
        self._line_key = line_key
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
        self.copy_button: ft.TextButton | None = None
        self.paste_button: ft.TextButton | None = None
        if paste is None:
            self.copy_button = ft.TextButton(
                translate("source_copy"), icon=ft.Icons.CONTENT_COPY, on_click=self._copy_text
            )
            actions: list[ft.Control] = [self.copy_button, self.copied]
        else:
            self.paste_button = ft.TextButton(
                translate("paste_button"), icon=ft.Icons.CONTENT_PASTE, on_click=self._paste_text
            )
            actions = [self.paste_button]
        controls: list[ft.Control] = []
        if help_text is not None:
            controls.append(ft.Text(help_text, size=12))
        super().__init__(
            [*controls, self.field, self.error, ft.Row(actions)],
            spacing=8,
            tight=True,
            visible=False,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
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
                self._line_key,
                line=error.entry_line,
                reason=refusal_reason(self.tr, error.reason),
            )
        else:
            message = self._localize_error(error)
        self.error.value = message
        self.error.visible = True

    def show_message(self, message: str) -> None:
        """Say `message` under the field, in place of any error."""
        self.error.value = message
        self.error.visible = True

    def clear_error(self) -> None:
        self.error.value = ""
        self.error.visible = False

    async def _changed(self, event: ft.Event[ft.TextField]) -> None:
        await self._check_soon()

    async def _check_soon(self) -> None:
        """Check the text once typing has paused; a newer change makes this one stale."""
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
        assert self._copy is not None
        await self._copy(self.text)
        self.copied.visible = True
        self._request_update()

    async def _paste_text(self, event: ft.Event[ft.TextButton]) -> None:
        assert self._paste is not None
        clipboard = await self._paste()
        if not clipboard:
            self._generation += 1
            self.show_message(self.tr("paste_clipboard_empty"))
            self._request_update()
            return
        clipboard = clipboard.replace("\r\n", "\n")
        # Trailing blank lines are dropped when the text is added, so joining loses nothing.
        self.field.value = (
            clipboard if not self.text.strip() else f"{self.text.rstrip()}\n\n{clipboard}"
        )
        self._request_update()
        await self._check_soon()
