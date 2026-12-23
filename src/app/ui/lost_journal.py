"""What stands in for every data screen while the journal is not where it was."""

from collections.abc import Awaitable, Callable

import flet as ft

from app.domain.journals import JournalRef


class LostJournalView(ft.Column):
    def __init__(
        self,
        *,
        translate: Callable[..., str],
        place: Callable[[JournalRef], str],
        find: Callable[[JournalRef], Awaitable[None]],
        open_another: Callable[[], Awaitable[None]],
        retry: Callable[[], Awaitable[None]],
    ) -> None:
        self.tr = translate
        self.place = place
        self.find = find
        self.open_another = open_another
        self.retry = retry
        self.journal: JournalRef | None = None
        self.heading = ft.Text(size=20, weight=ft.FontWeight.W_600, expand=True)
        self.location = ft.Text(selectable=True, color=ft.Colors.ON_SURFACE_VARIANT)
        self.explanation = ft.Text()
        self.find_button = ft.Button(icon=ft.Icons.SEARCH, on_click=self._find)
        self.open_button = ft.TextButton(icon=ft.Icons.FOLDER_OPEN, on_click=self._open)
        self.retry_button = ft.TextButton(icon=ft.Icons.REFRESH, on_click=self._retry)
        super().__init__(
            [
                ft.Row(
                    [ft.Icon(ft.Icons.WARNING_AMBER, color=ft.Colors.ERROR), self.heading],
                    spacing=8,
                ),
                self.location,
                self.explanation,
                ft.Row(
                    [self.find_button, self.open_button, self.retry_button],
                    wrap=True,
                    spacing=12,
                ),
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.render_labels()

    async def _find(self, event: ft.Event[ft.Button]) -> None:
        if self.journal is not None:
            await self.find(self.journal)

    async def _open(self, event: ft.Event[ft.TextButton]) -> None:
        await self.open_another()

    async def _retry(self, event: ft.Event[ft.TextButton]) -> None:
        await self.retry()

    def show(self, journal: JournalRef) -> None:
        if journal == self.journal:
            return
        self.journal = journal
        self.render_labels()

    def clear(self) -> None:
        self.journal = None

    def render_labels(self) -> None:
        journal = self.journal
        self.heading.value = self.tr("journal_lost_title", name=journal.filename) if journal else ""
        self.location.value = self.place(journal) if journal else ""
        self.explanation.value = self.tr("journal_lost_body")
        self.find_button.content = self.tr("journal_find")
        self.open_button.content = self.tr("journal_open_another")
        self.retry_button.content = self.tr("journal_try_again")
