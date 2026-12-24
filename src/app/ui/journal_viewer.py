"""Read-only, line-numbered journal snapshots."""

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Final

import flet as ft

from app.journal import FILENAME, JournalSnapshot, JournalSnapshotState
from app.localization import catalog_keys

INITIAL_LINES = 400
NEXT_LINES = 400
EARLIER_LINES = 100
# Lines shown above the marked one, so that it is on screen without scrolling.
CONTEXT_LINES = 5
VIEWER_FILE_KEY = "journal-viewer-file"
_TOKEN = re.compile(
    r"(?P<comment>[;#].*$)|"
    r'(?P<string>"(?:\\.|[^"\\])*")|'
    r"(?P<keyword>\b(?:open|close|commodity|option|plugin|include|"
    r"custom|event|note|document|query|balance|pad|price|pushtag|poptag)\b)|"
    r"(?P<date>\b\d{4}-\d{2}-\d{2}\b)|"
    r"(?P<number>[+-]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)\b)|"
    r"(?P<literal>\b(?:TRUE|FALSE|NULL)\b)|"
    r"(?P<metadata>\b[A-Za-z_][\w-]*(?=:))",
)
_KEYWORDS: Final = frozenset(
    {
        "open",
        "close",
        "commodity",
        "option",
        "plugin",
        "include",
        "custom",
        "event",
        "note",
        "document",
        "query",
        "balance",
        "pad",
        "price",
        "pushtag",
        "poptag",
    }
)


def highlight_spans(line: str) -> list[ft.TextSpan]:
    """Highlight conservative Beancount tokens without changing their text."""
    spans: list[ft.TextSpan] = []
    offset = 0
    for match in _TOKEN.finditer(line):
        if match.start() > offset:
            spans.append(ft.TextSpan(line[offset : match.start()]))
        text = match.group()
        kind = match.lastgroup
        if kind == "comment":
            style = ft.TextStyle(color=ft.Colors.OUTLINE, italic=True)
        elif kind == "string":
            style = ft.TextStyle(color=ft.Colors.SECONDARY)
        elif kind == "keyword" and text in _KEYWORDS:
            style = ft.TextStyle(color=ft.Colors.PRIMARY, weight=ft.FontWeight.W_600)
        elif kind in {"date", "literal", "metadata"}:
            style = ft.TextStyle(color=ft.Colors.TERTIARY)
        elif kind == "number":
            style = ft.TextStyle(color=ft.Colors.ON_SURFACE_VARIANT)
        else:
            style = None
        spans.append(ft.TextSpan(text, style=style))
        offset = match.end()
    if offset < len(line):
        spans.append(ft.TextSpan(line[offset:]))
    return spans


def source_lines(source: str) -> list[str]:
    """Lines as the parser counts them: by "\\n" only, unlike `str.splitlines`."""
    lines = source.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def refusal_reason(
    translate: Callable[..., str], reason: str, values: Mapping[str, object] | None = None
) -> str:
    """The parser's English text, or its translation when it is a catalog key."""
    return translate(reason, **(values or {})) if reason in catalog_keys()["en"] else reason


class JournalSourceLines(ft.Column):
    """A window of numbered journal lines, optionally marking the faulty one."""

    def __init__(self, *, translate: Callable[..., str], update: Callable[[], None]) -> None:
        self.tr = translate
        self.request_update = update
        self._lines: list[str] = []
        self._line_number: int | None = None
        self._start = 0
        self._end = 0
        self._marked: int | None = None
        self._reason = ""
        self._reason_values: Mapping[str, object] = {}
        self.marked_reason = ft.Text(color=ft.Colors.ON_ERROR_CONTAINER, size=13, selectable=True)
        self.line_controls = ft.Column(spacing=0, tight=True)
        self.earlier = ft.TextButton(on_click=self._show_earlier, visible=False)
        self.more = ft.TextButton(on_click=self._show_more, visible=False)
        self.box = ft.Container(
            visible=False,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=ft.Column(
                [self.earlier, self.line_controls, self.more],
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )
        self.line_count = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        super().__init__(
            [self.box, self.line_count],
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.render_labels()

    def show(
        self,
        source: str,
        *,
        line: int | None = None,
        reason: str = "",
        values: Mapping[str, object] | None = None,
    ) -> None:
        self._reason_values = values or {}
        self._lines = source_lines(source)
        total = len(self._lines)
        self._marked = min(line, total) if line is not None and total else None
        # The reason keeps the reported number even when the marked line is the last one.
        self._line_number = line
        self._reason = reason
        self._start = max(0, self._marked - 1 - CONTEXT_LINES) if self._marked else 0
        self._end = min(total, self._start + INITIAL_LINES)
        self.line_controls.controls = self._rows(self._start, self._end)
        self.box.visible = bool(total)
        self.render_labels()

    def clear(self) -> None:
        self.show("")

    def render_labels(self) -> None:
        self.earlier.content = self.tr("journal_viewer_earlier")
        self.more.content = self.tr("journal_viewer_more")
        self.marked_reason.value = (
            self.tr(
                "refused_reason",
                line=self._line_number,
                reason=refusal_reason(self.tr, self._reason, self._reason_values),
            )
            if self._marked
            else ""
        )
        self._render_range()

    def _render_range(self) -> None:
        self.earlier.visible = self._start > 0
        self.more.visible = self._end < len(self._lines)
        self.line_count.value = (
            self.tr(
                "journal_viewer_range",
                first=self._start + 1,
                last=self._end,
                total=len(self._lines),
            )
            if self._lines
            else ""
        )

    def _rows(self, start: int, end: int) -> list[ft.Control]:
        gutter_width = max(42, 9 * len(str(len(self._lines))) + 12)
        return [
            self._line(number, self._lines[number - 1], gutter_width)
            for number in range(start + 1, end + 1)
        ]

    def _line(self, number: int, text: str, gutter_width: int) -> ft.Control:
        row = ft.Row(
            [
                ft.Container(
                    width=gutter_width,
                    padding=ft.Padding.only(right=10),
                    alignment=ft.Alignment.TOP_RIGHT,
                    content=ft.Text(
                        str(number),
                        font_family="monospace",
                        size=13,
                        color=ft.Colors.OUTLINE,
                        selectable=False,
                        text_align=ft.TextAlign.RIGHT,
                    ),
                ),
                ft.Text(
                    spans=highlight_spans(text),
                    font_family="monospace",
                    size=13,
                    selectable=True,
                    enable_interactive_selection=True,
                    show_selection_cursor=False,
                    expand=True,
                ),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        if number != self._marked:
            return row
        return ft.Container(
            bgcolor=ft.Colors.ERROR_CONTAINER,
            border=ft.Border.only(left=ft.BorderSide(3, ft.Colors.ERROR)),
            content=ft.Column(
                [
                    row,
                    ft.Container(
                        padding=ft.Padding.only(left=gutter_width, bottom=4),
                        content=self.marked_reason,
                    ),
                ],
                spacing=2,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
        )

    def _show_more(self, event: ft.Event[ft.TextButton] | None = None) -> None:
        end = min(len(self._lines), self._end + NEXT_LINES)
        self.line_controls.controls.extend(self._rows(self._end, end))
        self._end = end
        self._render_range()
        if event is not None:
            self.request_update()

    def _show_earlier(self, event: ft.Event[ft.TextButton] | None = None) -> None:
        start = max(0, self._start - EARLIER_LINES)
        self.line_controls.controls[0:0] = self._rows(start, self._start)
        self._start = start
        self._render_range()
        if event is not None:
            self.request_update()


class JournalViewer(ft.Column):
    """A snapshot view with bounded control construction and native text selection."""

    def __init__(
        self,
        *,
        translate: Callable[..., str],
        read: Callable[[], Awaitable[JournalSnapshot | None]],
        back: Callable[[], None],
        recovery: Callable[[ft.Event[ft.TextButton]], Awaitable[None]],
        report_error: Callable[[Exception], None],
        update: Callable[[], None],
    ) -> None:
        self.tr = translate
        self.read = read
        self.back = back
        self.recovery = recovery
        self.report_error = report_error
        self.request_update = update
        self.snapshot: JournalSnapshot | None = None
        self._generation = 0
        self.filename = ft.Text(
            FILENAME,
            selectable=True,
            weight=ft.FontWeight.W_600,
        )
        self.read_only_text = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.read_only = ft.Container(
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=16,
            padding=ft.Padding.symmetric(horizontal=10, vertical=5),
            content=self.read_only_text,
        )
        self.back_button = ft.TextButton(icon=ft.Icons.ARROW_BACK, on_click=self._back)
        self.refresh_button = ft.Button(icon=ft.Icons.REFRESH, on_click=self.refresh_clicked)
        self.status = ft.Text(color=ft.Colors.ON_SURFACE_VARIANT, selectable=True)
        self.selection_help = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.lines = JournalSourceLines(translate=translate, update=update)
        self.recovery_button = ft.TextButton(icon=ft.Icons.HEALING, on_click=self._recovery)
        self.recovery_button.visible = False
        # Which file of a journal of several is shown; the choice outlives a refresh.
        self._chosen: str | None = None
        self._shown = ""
        self.file_menu = ft.Dropdown(
            key=VIEWER_FILE_KEY, expand=True, on_select=self._file_selected
        )
        self.file_row = ft.Row([self.file_menu], visible=False)
        super().__init__(
            [
                ft.Row([self.back_button], alignment=ft.MainAxisAlignment.START),
                ft.Row(
                    [ft.Icon(ft.Icons.DESCRIPTION_OUTLINED), self.filename, self.read_only],
                    wrap=True,
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                ft.Row(
                    [self.refresh_button],
                    alignment=ft.MainAxisAlignment.END,
                ),
                self.status,
                self.recovery_button,
                self.selection_help,
                self.file_row,
                self.lines,
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self.render_labels()

    @property
    def displayed_source(self) -> str:
        return self._shown

    def render_labels(self) -> None:
        self.back_button.content = self.tr("journal_viewer_back")
        self.read_only_text.value = self.tr("journal_viewer_read_only")
        self.refresh_button.content = self.tr("journal_viewer_refresh")
        self.selection_help.value = self.tr("journal_viewer_selection_help")
        self.recovery_button.content = self.tr("recovery_review")
        self.file_menu.label = self.tr("journal_viewer_file")
        self.lines.render_labels()
        if self.snapshot is not None:
            self._render_status()

    def clear(self) -> None:
        self._generation += 1
        self.snapshot = None
        self._chosen = None
        self._shown = ""
        self.file_menu.options = []
        self.file_menu.value = None
        self.file_row.visible = False
        self.lines.clear()
        self.recovery_button.visible = False
        self.status.value = ""
        self.selection_help.visible = False
        self.refresh_button.disabled = False

    async def refresh(self) -> None:
        self._generation += 1
        generation = self._generation
        self.refresh_button.disabled = True
        self.status.value = self.tr("journal_viewer_loading")
        self.status.color = ft.Colors.ON_SURFACE_VARIANT
        self.request_update()
        try:
            snapshot = await self.read()
        except Exception as exc:
            self.report_error(exc)
            if generation == self._generation:
                self.status.value = self.tr("journal_viewer_refresh_failed")
                self.status.color = ft.Colors.ERROR
        else:
            if generation == self._generation and snapshot is not None:
                self.show(snapshot)
        finally:
            if generation == self._generation:
                self.refresh_button.disabled = False
                self.request_update()

    async def refresh_clicked(self, event: ft.Event[ft.Button]) -> None:
        await self.refresh()

    def show(self, snapshot: JournalSnapshot) -> None:
        self.snapshot = snapshot
        self._show_file()
        self.selection_help.visible = snapshot.state in {
            JournalSnapshotState.READABLE,
            JournalSnapshotState.UNLOADABLE,
        }
        self.recovery_button.visible = snapshot.state == JournalSnapshotState.RECOVERY_REQUIRED
        self._render_status()

    def _show_file(self) -> None:
        """Show the chosen file, else the one at fault, else the main file."""
        snapshot = self.snapshot
        assert snapshot is not None
        texts = {part.name: part.text for part in snapshot.files}
        several = len(texts) > 1
        self.file_row.visible = several
        self.file_menu.options = (
            [ft.DropdownOption(key=name, text=name) for name in texts] if several else []
        )
        name = None
        if several:
            name = self._chosen if self._chosen in texts else snapshot.file or next(iter(texts))
        self.file_menu.value = name
        self._shown = texts[name] if name is not None else snapshot.source
        # The fault is marked in its own file only.
        marked = name is None or name == snapshot.file
        self.lines.show(
            self._shown,
            line=snapshot.line if marked else None,
            reason=snapshot.reason,
            values=snapshot.values,
        )

    def _file_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        self._chosen = self.file_menu.value
        self._show_file()
        self.request_update()

    def _render_status(self) -> None:
        if self.snapshot is None:
            return
        state = self.snapshot.state
        key = {
            JournalSnapshotState.READABLE: "journal_viewer_ready",
            JournalSnapshotState.UNLOADABLE: "journal_viewer_unloadable",
            JournalSnapshotState.MISSING: "journal_viewer_missing",
            JournalSnapshotState.EMPTY: "journal_viewer_empty",
            JournalSnapshotState.ACCESS_LOST: "journal_viewer_access_lost",
            JournalSnapshotState.INVALID_UTF8: "journal_viewer_invalid_utf8",
            JournalSnapshotState.RECOVERY_REQUIRED: "journal_viewer_recovery",
        }[state]
        self.status.value = self.tr(key)
        self.status.color = (
            ft.Colors.ON_SURFACE_VARIANT
            if state == JournalSnapshotState.READABLE
            else ft.Colors.ERROR
        )

    def _back(self, event: ft.Event[ft.TextButton]) -> None:
        self.back()

    async def _recovery(self, event: ft.Event[ft.TextButton]) -> None:
        await self.recovery(event)
