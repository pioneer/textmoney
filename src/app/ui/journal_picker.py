"""The dialogs for choosing which journal to open. They only ask; the view acts."""

import inspect
from collections.abc import Callable, Sequence

import flet as ft

from app.domain.journals import JournalRef
from app.ui.dialogs import show_dialog
from app.ui.theme import desktop_pointer, raised_style

_WIDTH = 400


class _Question:
    """A popup answered once: by a button, or cancelled by Cancel, Escape or Android Back."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        title: str,
        content: ft.Control,
        *,
        cancelled: Callable[[], None] | None = None,
    ) -> None:
        self.page = page
        self.cancelled = cancelled
        self.answered = False
        self.cancel = ft.TextButton(translate("crud_cancel"), on_click=self._cancel)
        self.dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=title,
            content=content,
            actions=[self.cancel],
            on_dismiss=self._dismissed,
        )

    def answer(self, action: Callable[[], object]) -> Callable[..., object]:
        async def handler(event: ft.Event | None = None) -> None:
            # A second tap while the popup is leaving must not act again.
            if self.answered:
                return
            self.answered = True
            self._close()
            result = action()
            if inspect.isawaitable(result):
                await result

        return handler

    def button(self, text: str, action: Callable[[], object]) -> ft.TextButton:
        return ft.TextButton(text, on_click=self.answer(action))

    def show(self, *, second_choice: bool = False) -> ft.AlertDialog:
        show_dialog(self.page, self.dialog, second_choice=second_choice)
        return self.dialog

    def _close(self) -> None:
        if self.dialog.open:
            self.page.pop_dialog()

    def _cancel(self, event: ft.Event) -> None:
        self._close()
        self._dismissed(event)

    def _dismissed(self, event: ft.Event) -> None:
        if not self.answered and self.cancelled is not None:
            cancelled, self.cancelled = self.cancelled, None
            cancelled()


def _column(*controls: ft.Control) -> ft.Column:
    return ft.Column(list(controls), tight=True, spacing=12, width=_WIDTH)


class JournalPicker:
    """Journals opened before, and the two ways to another one."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        *,
        journals: Sequence[JournalRef],
        current: JournalRef | None,
        place: Callable[[JournalRef], str],
        android: bool,
        on_open: Callable[[JournalRef], object],
        on_browse: Callable[[], object],
        on_new: Callable[[], object],
        on_forget: Callable[[JournalRef], object],
    ) -> None:
        self.page = page
        self.tr = translate
        self.journals = list(journals)
        self.current = current
        self.place = place
        self.on_open = on_open
        self.on_forget = on_forget
        self.question = _Question(page, translate, translate("journal_open"), ft.Column())
        self.rows: list[ft.ListTile] = []
        self.forget_buttons: list[ft.IconButton] = []
        self.browse = ft.ListTile(
            leading=ft.Icon(
                ft.Icons.FOLDER_OPEN if android else ft.Icons.INSERT_DRIVE_FILE_OUTLINED
            ),
            title=ft.Text(
                translate("journal_open_from_folder" if android else "journal_open_file")
            ),
            on_click=self.question.answer(on_browse),
        )
        self.new = ft.ListTile(
            leading=ft.Icon(ft.Icons.CREATE_NEW_FOLDER_OUTLINED),
            title=ft.Text(translate("journal_new_in_folder")),
            subtitle=ft.Text(translate("journal_new_in_folder_help"), size=12),
            on_click=self.question.answer(on_new),
        )
        self.column = _column()
        self.column.spacing = 0
        self.question.dialog.content = self.column
        self._build()

    @property
    def dialog(self) -> ft.AlertDialog:
        return self.question.dialog

    def open(self) -> ft.AlertDialog:
        return self.question.show()

    def _row(self, ref: JournalRef) -> ft.ListTile:
        current = self.current is not None and ref.place == self.current.place
        forget = None
        if not current:
            forget = ft.IconButton(
                ft.Icons.CLOSE,
                tooltip=self.tr("journal_forget"),
                on_click=lambda _: self._forget(ref),
            )
            self.forget_buttons.append(forget)
        # The open journal only closes the popup.
        action = (lambda: None) if current else (lambda: self.on_open(ref))
        return ft.ListTile(
            leading=ft.Icon(ft.Icons.CHECK if current else ft.Icons.DESCRIPTION_OUTLINED),
            title=ft.Text(ref.filename),
            subtitle=ft.Text(self.place(ref), size=12),
            trailing=forget,
            selected=current,
            on_click=self.question.answer(action),
        )

    def _build(self) -> None:
        self.forget_buttons = []
        self.rows = [self._row(ref) for ref in self.journals]
        self.column.controls = [
            *self.rows,
            *([ft.Divider()] if self.rows else []),
            self.browse,
            self.new,
        ]

    async def _forget(self, ref: JournalRef) -> None:
        if self.question.answered or ref not in self.journals:
            return
        self.journals.remove(ref)
        self._build()
        self.page.update()
        result = self.on_forget(ref)
        if inspect.isawaitable(result):
            await result


class JournalChoice:
    """Which journal of a folder that has several."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        *,
        folder: str,
        names: Sequence[str],
        copies: set[str],
        on_choose: Callable[[str], object],
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        question = _Question(
            page, translate, translate("journal_choose_title"), ft.Column(), cancelled=on_cancel
        )
        self.submit = question.button(
            translate("journal_open_action"), lambda: on_choose(self.choice.value or "")
        )
        self.submit.style = raised_style(desktop=desktop_pointer(page))
        self.submit.disabled = True
        self.choice = ft.RadioGroup(
            content=ft.Column(
                [
                    ft.Column(
                        [
                            ft.Radio(value=name, label=name),
                            *(
                                [
                                    ft.Container(
                                        ft.Text(translate("journal_choose_copy"), size=12),
                                        padding=ft.Padding.only(left=40),
                                    )
                                ]
                                if name in copies
                                else []
                            ),
                        ],
                        spacing=0,
                        tight=True,
                    )
                    for name in names
                ],
                tight=True,
                spacing=4,
            ),
            on_change=self._chosen,
        )
        question.dialog.content = _column(
            ft.Text(translate("journal_choose_body", folder=folder)), self.choice
        )
        question.dialog.actions = [question.cancel, self.submit]
        self.question = question

    def open(self) -> ft.AlertDialog:
        return self.question.show()

    def _chosen(self, event: ft.Event) -> None:
        self.submit.disabled = not self.choice.value
        self.question.page.update()


def confirm_first_open(
    page: ft.Page,
    translate: Callable[..., str],
    *,
    filename: str,
    count: int,
    on_open: Callable[[], object],
    on_cancel: Callable[[], None] | None = None,
) -> ft.AlertDialog:
    question = _Question(
        page,
        translate,
        translate("journal_first_title", name=filename),
        _column(
            ft.Text(translate("journal_first_body", count=count)),
            ft.Text(translate("journal_first_help")),
        ),
        cancelled=on_cancel,
    )
    submit = question.button(translate("journal_open_action"), on_open)
    submit.style = raised_style(desktop=desktop_pointer(page))
    question.dialog.actions = [question.cancel, submit]
    return question.show()


def confirm_same_journal(
    page: ft.Page,
    translate: Callable[..., str],
    *,
    before: str,
    now: str,
    android: bool,
    on_same: Callable[[], object],
    on_other: Callable[[], object],
) -> ft.AlertDialog:
    lines = [
        translate("journal_same_before", place=before),
        translate("journal_same_now", place=now),
        *([translate("journal_same_help")] if android else []),
    ]
    question = _Question(
        page, translate, translate("journal_same_title"), _column(*map(ft.Text, lines))
    )
    same = question.button(translate("journal_same_yes"), on_same)
    same.style = raised_style(desktop=desktop_pointer(page))
    other = question.button(translate("journal_same_no"), on_other)
    question.dialog.actions = [question.cancel, other, same]
    return question.show(second_choice=True)


def no_journal_here(
    page: ft.Page,
    translate: Callable[..., str],
    *,
    folder: str,
    on_new: Callable[[], object] | None,
) -> ft.AlertDialog:
    question = _Question(
        page,
        translate,
        translate("journal_none_title", folder=folder),
        _column(ft.Text(translate("journal_none_body"))),
    )
    if on_new is not None:
        submit = question.button(translate("journal_new_here"), on_new)
        submit.style = raised_style(desktop=desktop_pointer(page))
        question.dialog.actions = [question.cancel, submit]
    return question.show()


def journal_not_found(
    page: ft.Page,
    translate: Callable[..., str],
    *,
    filename: str,
    place: str,
    on_find: Callable[[], object],
) -> ft.AlertDialog:
    question = _Question(
        page,
        translate,
        translate("journal_lost_title", name=filename),
        _column(ft.Text(place, selectable=True), ft.Text(translate("journal_lost_body"))),
    )
    submit = question.button(translate("journal_find"), on_find)
    submit.style = raised_style(desktop=desktop_pointer(page))
    question.dialog.actions = [question.cancel, submit]
    return question.show()
