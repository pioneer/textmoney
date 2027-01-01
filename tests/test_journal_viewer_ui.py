import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.controls.device_info import DeviceInfo
from form_controls import click

from app.infrastructure.preferences import DesktopPreferences
from app.journal import JournalSnapshot, JournalSnapshotState
from app.localization import translate
from app.ui import finance
from app.ui.finance import RAIL_DESTINATIONS, FinanceView
from app.ui.journal_viewer import (
    INITIAL_LINES,
    JournalSourceLines,
    JournalViewer,
    highlight_spans,
)


def make_viewer(
    read: AsyncMock | None = None,
) -> tuple[JournalViewer, AsyncMock, MagicMock, MagicMock]:
    read = read or AsyncMock()
    report = MagicMock()
    update = MagicMock()
    viewer = JournalViewer(
        translate=lambda key, **values: translate("en", key, **values),
        read=read,
        back=MagicMock(),
        recovery=AsyncMock(),
        report_error=report,
        update=update,
    )
    return viewer, read, report, update


def span_text(spans: list[ft.TextSpan]) -> str:
    return "".join(span.text or "" for span in spans)


def source_text(control: ft.Control) -> str:
    assert isinstance(control, ft.Row)
    source = control.controls[1]
    assert isinstance(source, ft.Text)
    return span_text(source.spans or [])


def test_syntax_highlighting_preserves_every_character_and_gives_tokens_styles() -> None:
    line = '  2026-01-02 open Assets:Cash "Synthetic" 12.34 TRUE ; private example'

    spans = highlight_spans(line)

    assert span_text(spans) == line
    assert any(span.style is not None for span in spans)
    assert any(
        span.style is not None and span.style.color == ft.Colors.PRIMARY
        for span in spans
        if span.text == "open"
    )
    assert any(span.style is not None and span.style.italic for span in spans)
    for text in ("2026-01-02", "Assets", "TRUE"):
        style = next(span.style for span in spans if span.text == text)
        assert style is not None and style.color == ft.Colors.ON_SURFACE_VARIANT
    plain = next(span for span in spans if span.text and "Cash" in span.text)
    assert plain.style is None


def test_metadata_names_use_the_readable_variant_color() -> None:
    spans = highlight_spans('  name: "Wallet"')

    style = next(span.style for span in spans if span.text == "name")
    assert style is not None and style.color == ft.Colors.ON_SURFACE_VARIANT


@pytest.mark.parametrize(
    ("state", "source", "status_key", "source_visible", "recovery_visible"),
    [
        (
            JournalSnapshotState.READABLE,
            "1970-01-01 open Assets:Cash USD\n",
            "journal_viewer_ready",
            True,
            False,
        ),
        (
            JournalSnapshotState.UNLOADABLE,
            'include "unsupported.beancount"\n',
            "journal_viewer_unloadable",
            True,
            False,
        ),
        (JournalSnapshotState.MISSING, "", "journal_viewer_missing", False, False),
        (JournalSnapshotState.EMPTY, "", "journal_viewer_empty", False, False),
        (
            JournalSnapshotState.ACCESS_LOST,
            "",
            "journal_viewer_access_lost",
            False,
            False,
        ),
        (
            JournalSnapshotState.INVALID_UTF8,
            "",
            "journal_viewer_invalid_utf8",
            False,
            False,
        ),
        (
            JournalSnapshotState.RECOVERY_REQUIRED,
            "",
            "journal_viewer_recovery",
            False,
            True,
        ),
    ],
)
def test_snapshot_states_are_distinct_and_only_readable_states_expose_source(
    state: JournalSnapshotState,
    source: str,
    status_key: str,
    source_visible: bool,
    recovery_visible: bool,
) -> None:
    viewer, *_ = make_viewer()

    viewer.show(JournalSnapshot(state=state, source=source))

    assert viewer.status.value == translate("en", status_key)
    assert viewer.lines.box.visible is source_visible
    assert viewer.recovery_button.visible is recovery_visible
    assert viewer.displayed_source == source
    assert [source_text(row) for row in viewer.lines.line_controls.controls] == source.splitlines()


def test_line_numbers_are_outside_selectable_source() -> None:
    viewer, *_ = make_viewer()

    viewer.show(
        JournalSnapshot(
            state=JournalSnapshotState.READABLE,
            source='option "title" "Synthetic"\n  metadata: "kept"\n',
        )
    )

    for index, row in enumerate(viewer.lines.line_controls.controls, 1):
        assert isinstance(row, ft.Row)
        gutter = row.controls[0]
        source = row.controls[1]
        assert isinstance(gutter, ft.Container)
        assert isinstance(gutter.content, ft.Text)
        assert gutter.content.value == str(index)
        assert gutter.content.selectable is False
        assert isinstance(source, ft.Text)
        assert source.selectable is True
        assert str(index) not in source_text(row)


def test_large_source_starts_bounded_and_explicitly_reaches_every_line() -> None:
    source = "\n".join(f"; synthetic line {number}" for number in range(1, 1202)) + "\n"
    viewer, *_ = make_viewer()

    viewer.show(JournalSnapshot(JournalSnapshotState.READABLE, source))

    assert len(viewer.lines.line_controls.controls) == INITIAL_LINES
    assert viewer.lines.more.visible
    while viewer.lines.more.visible:
        previous = len(viewer.lines.line_controls.controls)
        viewer.lines._show_more()
        assert len(viewer.lines.line_controls.controls) > previous
    assert len(viewer.lines.line_controls.controls) == 1201
    assert source_text(viewer.lines.line_controls.controls[-1]) == "; synthetic line 1201"
    assert viewer.displayed_source == source


def test_refresh_replaces_the_snapshot_without_polling_or_silently_reusing_old_text() -> None:
    read = AsyncMock(
        side_effect=[
            JournalSnapshot(JournalSnapshotState.READABLE, 'option "title" "First"\n'),
            JournalSnapshot(JournalSnapshotState.READABLE, 'option "title" "Second"\n'),
        ]
    )
    viewer, *_ = make_viewer(read)

    async def scenario() -> None:
        await viewer.refresh()
        assert source_text(viewer.lines.line_controls.controls[0]) == 'option "title" "First"'
        await viewer.refresh()

    asyncio.run(scenario())
    assert source_text(viewer.lines.line_controls.controls[0]) == 'option "title" "Second"'
    assert "First" not in viewer.displayed_source
    assert read.await_count == 2


def test_clear_and_stale_read_cannot_publish_or_copy_a_previous_folder() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def delayed() -> JournalSnapshot:
        started.set()
        await release.wait()
        return JournalSnapshot(JournalSnapshotState.READABLE, "old folder\n")

    viewer, *_ = make_viewer(AsyncMock(side_effect=delayed))

    async def scenario() -> None:
        pending = asyncio.create_task(viewer.refresh())
        await started.wait()
        viewer.clear()
        release.set()
        await pending

    asyncio.run(scenario())
    assert viewer.snapshot is None
    assert viewer.displayed_source == ""
    assert not viewer.lines.line_controls.controls
    assert not viewer.lines.box.visible


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> tuple[FinanceView, MagicMock]:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    page.height = 844
    page._dialogs = MagicMock(controls=[])
    page.pop_dialog.return_value = None
    page.run_task = MagicMock()
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.startup_complete = True
    view._apply_layout(page.width)
    return view, page


def test_viewer_entry_follows_the_beancount_switch(
    host: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = host
    view.show_codes = False
    view._refresh_labels()
    assert not view.journal_viewer_open.visible

    view.show_codes = True
    view._refresh_labels()
    assert view.journal_viewer_open.visible
    assert view.journal_viewer_open.disabled
    view.journal_snapshots.select(MagicMock())
    view._refresh_labels()
    assert not view.journal_viewer_open.disabled


def test_viewer_does_not_open_while_the_beancount_switch_is_off(
    host: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = host
    view.journal_snapshots.select(MagicMock())
    view._navigate("settings")
    view.show_codes = False

    view._open_journal_viewer(MagicMock())

    assert view.current_screen == "settings"
    view.show_codes = True
    view._open_journal_viewer(MagicMock())
    assert view.current_screen == "journal"


def viewer_source_empty(view: FinanceView) -> bool:
    return (
        view.journal_viewer.snapshot is None
        and view.journal_viewer.displayed_source == ""
        and not view.journal_viewer.lines.line_controls.controls
    )


@pytest.mark.parametrize("stored", ["on", "off", "broken"])
def test_retired_device_preference_is_ignored_without_error(
    host: tuple[FinanceView, MagicMock],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored: str,
) -> None:
    async def scenario() -> None:
        _view, page = host
        preferences = DesktopPreferences(tmp_path / "preferences.json")
        monkeypatch.setattr(finance, "DesktopPreferences", lambda: preferences)
        page.platform = ft.PagePlatform.LINUX
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en")])
        )
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        # The key of the retired device-local viewer switch, kept as a literal on purpose.
        await preferences.set("textmoney.journal-viewer.v1", stored)

        restarted = FinanceView()
        with pytest.raises(asyncio.CancelledError):
            await restarted._lifecycle()
        assert restarted.error_message is None
        assert restarted.show_codes is False
        assert restarted.beancount_toggle.value is False
        assert not restarted.journal_viewer_open.visible
        assert await preferences.get("textmoney.journal-viewer.v1") == stored

    asyncio.run(scenario())


def test_viewer_is_left_and_cleared_when_the_switch_turns_off_remotely(
    host: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = host
    view.show_codes = True
    view.journal_snapshots.select(MagicMock())
    view._navigate("settings")
    view._navigate("journal")
    view.journal_viewer.show(
        JournalSnapshot(JournalSnapshotState.READABLE, 'option "title" "Synthetic"\n')
    )
    visits = len(view._history)

    view.show_codes = False
    view._refresh()

    assert view.current_screen == "settings"
    # Back popped to the Settings visit before the viewer instead of adding another one.
    assert len(view._history) == visits
    assert view.history_index == visits - 2
    assert view.screen_host.content is not view.journal_viewer
    assert viewer_source_empty(view)


def test_old_viewer_visit_shows_settings_while_the_switch_is_off(
    host: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = host
    view.show_codes = True
    view.journal_snapshots.select(MagicMock())
    view._navigate("settings")
    view._navigate("journal")
    assert view._back()
    assert view.current_screen == "settings"
    view.show_codes = False

    assert view._forward()

    assert view.current_screen == "settings"
    assert view.screen_host.content is not view.journal_viewer


def test_journal_screen_uses_settings_navigation_and_back_returns_to_settings(
    host: tuple[FinanceView, MagicMock],
) -> None:
    view, page = host
    view.show_codes = True
    view.journal_snapshots.select(MagicMock())
    view.journal = None
    view._navigate("settings")
    assert not view.journal_viewer_open.disabled

    click(view.journal_viewer_open)

    assert view.current_screen == "journal"
    assert view._navigation_screen() == "settings"
    assert view.nav_rail.selected_index == RAIL_DESTINATIONS.index("settings")
    assert view.screen_host.content is view.journal_viewer
    assert view.page_title.value == translate("en", "journal_viewer_title")
    page.run_task.assert_any_call(view.journal_viewer.refresh)
    root = MagicMock(spec=ft.View)
    root.confirm_pop = AsyncMock()
    asyncio.run(view._system_back(MagicMock(control=root)))
    assert view.current_screen == "settings"
    root.confirm_pop.assert_awaited_once_with(False)


def shown_numbers(lines: JournalSourceLines) -> list[int]:
    numbers = []
    for control in lines.line_controls.controls:
        row = control
        if isinstance(control, ft.Container):
            assert isinstance(control.content, ft.Column)
            row = control.content.controls[0]
        assert isinstance(row, ft.Row)
        gutter = row.controls[0]
        assert isinstance(gutter, ft.Container) and isinstance(gutter.content, ft.Text)
        numbers.append(int(gutter.content.value or ""))
    return numbers


def make_lines() -> JournalSourceLines:
    return JournalSourceLines(
        translate=lambda key, **values: translate("en", key, **values), update=MagicMock()
    )


@pytest.mark.parametrize(
    ("line", "first", "last"),
    [(1, 1, 400), (1500, 1495, 1894), (3000, 2995, 3000), (9999, 2995, 3000), (None, 1, 400)],
)
def test_window_starts_above_the_marked_line_and_reaches_both_ends(
    line: int | None, first: int, last: int
) -> None:
    lines = make_lines()
    source = "".join(f"; synthetic {number}\n" for number in range(1, 3001))

    lines.show(source, line=line, reason="synthetic reason")

    assert shown_numbers(lines) == list(range(first, last + 1))
    assert lines.line_count.value == f"Lines {first}–{last} of 3000"
    assert lines.earlier.visible is (first > 1)
    assert lines.more.visible is (last < 3000)
    while lines.earlier.visible:
        before = shown_numbers(lines)[0]
        lines._show_earlier()
        assert shown_numbers(lines)[0] == max(1, before - 100)
    while lines.more.visible:
        lines._show_more()
    assert shown_numbers(lines) == list(range(1, 3001))


def test_line_numbers_count_newlines_only() -> None:
    lines = make_lines()

    lines.show("one\x0cstill one\r\ntwo still two\x85\r\nthree\r\n")

    assert shown_numbers(lines) == [1, 2, 3]
    assert source_text(lines.line_controls.controls[2]) == "three"
    assert not any(source_text(row).endswith("\r") for row in lines.line_controls.controls)


def test_marked_line_carries_the_reason_and_an_unknown_line_marks_nothing() -> None:
    lines = make_lines()

    lines.show("one\ntwo\n", line=2, reason="synthetic reason")

    marked = lines.line_controls.controls[1]
    assert isinstance(marked, ft.Container)
    assert marked.bgcolor == ft.Colors.ERROR_CONTAINER
    assert lines.marked_reason.value == "Line 2: synthetic reason"
    assert lines.marked_reason.selectable

    lines.show("one\ntwo\n", reason="synthetic reason")

    assert all(isinstance(row, ft.Row) for row in lines.line_controls.controls)
    assert lines.marked_reason.value == ""


def test_viewer_marks_the_line_of_an_unloadable_journal() -> None:
    viewer, *_ = make_viewer()

    viewer.show(
        JournalSnapshot(
            JournalSnapshotState.UNLOADABLE,
            "one\ntwo\n",
            line=2,
            reason="budget_settings_error",
        )
    )

    assert isinstance(viewer.lines.line_controls.controls[1], ft.Container)
    assert viewer.lines.marked_reason.value == (
        f"Line 2: {translate('en', 'budget_settings_error')}"
    )
