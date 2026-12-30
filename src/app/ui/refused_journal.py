"""What stands in for every data screen while the open journal is refused."""

from collections.abc import Awaitable, Callable

import flet as ft

from app.journal import FILENAME, JournalRefusal
from app.ui.journal_viewer import JournalSourceLines, refusal_reason


class RefusedJournalView(ft.Column):
    def __init__(
        self,
        *,
        translate: Callable[..., str],
        reload: Callable[[ft.Event[ft.Button]], Awaitable[None]],
        open_another: Callable[[], Awaitable[None]],
        repair: Callable[[], Awaitable[None]],
        plural: Callable[[str, str, int], str],
        update: Callable[[], None],
    ) -> None:
        self.tr = translate
        self.plural = plural
        self.repair = repair
        self.open_another = open_another
        # The open journal's main file; a refusal of an included file names that one instead.
        self.main_filename = FILENAME
        self.filename = ft.Text(FILENAME, weight=ft.FontWeight.W_600, selectable=True)
        self.refusal: JournalRefusal | None = None
        self.heading = ft.Text(size=20, weight=ft.FontWeight.W_600, expand=True)
        self.explanation = ft.Text()
        self.reload_button = ft.Button(icon=ft.Icons.REFRESH, on_click=reload)
        self.change_button = ft.TextButton(icon=ft.Icons.FOLDER_OPEN, on_click=self._open_another)
        self.read_only_text = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.unknown_line = ft.Text()
        self.unknown_reason = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.engine_setting: str | None = None
        self.engine_hint = ft.Text(color=ft.Colors.ON_SURFACE_VARIANT, visible=False)
        self.unknown = ft.Column([self.unknown_line, self.unknown_reason], spacing=4, visible=False)
        self.repair_title = ft.Text(weight=ft.FontWeight.W_600, expand=True)
        self.repair_body = ft.Text()
        self.repair_button = ft.Button(icon=ft.Icons.BUILD_OUTLINED, on_click=self._repair)
        # Not tappable itself: only its native button is, and that gives its own ripple.
        self.repair_card = ft.Container(
            visible=False,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=12,
            content=ft.Column(
                [
                    ft.Row([ft.Icon(ft.Icons.BUILD_OUTLINED), self.repair_title], spacing=8),
                    self.repair_body,
                    ft.Row([self.repair_button], alignment=ft.MainAxisAlignment.END),
                ],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )
        self.lines = JournalSourceLines(translate=translate, update=update)
        super().__init__(
            [
                ft.Row(
                    [ft.Icon(ft.Icons.WARNING_AMBER, color=ft.Colors.ERROR), self.heading],
                    spacing=8,
                ),
                self.explanation,
                ft.Row([self.reload_button, self.change_button], wrap=True, spacing=12),
                self.engine_hint,
                self.repair_card,
                ft.Row(
                    [
                        ft.Icon(ft.Icons.DESCRIPTION_OUTLINED),
                        self.filename,
                        ft.Container(
                            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                            border_radius=16,
                            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
                            content=self.read_only_text,
                        ),
                    ],
                    wrap=True,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                self.unknown,
                self.lines,
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.render_labels()

    async def _open_another(self, event: ft.Event[ft.TextButton]) -> None:
        await self.open_another()

    async def _repair(self, event: ft.Event[ft.Button]) -> None:
        await self.repair()

    def show(self, refusal: JournalRefusal) -> None:
        """Rebuild only for another refusal, so that expanded lines survive navigation."""
        if refusal is self.refusal:
            return
        self.refusal = refusal
        error = refusal.error
        self.filename.value = refusal.file or self.main_filename
        self.lines.show(refusal.source, line=error.line, reason=error.reason, values=error.values)
        self.unknown.visible = error.line is None
        self.repair_card.visible = refusal.repair is not None
        self.render_labels()

    def show_engine_hint(self, setting: str | None) -> None:
        """Name the switch that opens a journal only the new engine refuses; None hides it."""
        self.engine_setting = setting
        self.engine_hint.visible = setting is not None
        self.engine_hint.value = (
            self.tr("refused_engine_hint", setting=setting) if setting is not None else ""
        )

    def clear(self) -> None:
        if self.refusal is None:
            return
        self.refusal = None
        self.filename.value = self.main_filename
        self.lines.clear()
        self.unknown.visible = False
        self.unknown_reason.value = ""
        self.repair_card.visible = False

    def render_labels(self) -> None:
        self.heading.value = self.tr("refused_title")
        self.explanation.value = self.tr(
            "refused_body_files" if self.refusal and self.refusal.file else "refused_body"
        )
        self.reload_button.content = self.tr("reload")
        self.change_button.content = self.tr("journal_open_another")
        self.read_only_text.value = self.tr("journal_viewer_read_only")
        self.show_engine_hint(self.engine_setting)
        self.repair_title.value = self.tr("refused_repair_title")
        self.repair_button.content = self.tr("refused_repair_button")
        repair = self.refusal.repair if self.refusal else None
        self.repair_body.value = (
            self.plural("refused_repair_body", "refused_repair_body.plural", len(repair.changes))
            if repair
            else ""
        )
        self.unknown_line.value = self.tr("refused_no_line")
        error = self.refusal.error if self.refusal else None
        self.unknown_reason.value = (
            refusal_reason(self.tr, error.reason, error.values)
            if error and error.line is None
            else ""
        )
        self.lines.render_labels()
