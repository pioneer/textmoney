"""Settings → About controls, notice, dialog and announcement of a newer app version."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime

import flet as ft

from app.domain.updates import (
    Platform,
    Release,
    UpdateState,
    check_due,
    newest_update,
    parse_release_version,
)
from app.infrastructure.preferences import DesktopPreferences, PreferencesError
from app.infrastructure.updates import UpdateCheckError, fetch_releases
from app.localization import format_date
from app.timekeeping import local_datetime
from app.ui.dialogs import show_dialog
from app.ui.layout import action_toolbar

UPDATE_CHECK_KEY = "textmoney.update-check.v1"
NOTES_SCROLL_HEIGHT = 240
SHORT_NOTES_LINES = 6
SHORT_NOTES_CHARACTERS = 400
logger = logging.getLogger(__name__)
Fetch = Callable[[str], Awaitable[Sequence[Release]]]


def utc_now() -> datetime:
    return datetime.now(UTC)


class UpdatePanel:
    """Owns the update controls; the host supplies the page, texts and what to redraw."""

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        preferences: ft.SharedPreferences | DesktopPreferences,
        *,
        platform: Platform,
        abis: Sequence[str],
        installed: str,
        language: Callable[[], str],
        timezone: Callable[[], str],
        on_changed: Callable[[], None],
        report_error: Callable[[Exception], None],
        fetch: Fetch = fetch_releases,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.page = page
        self.tr = translate
        self.preferences = preferences
        self.platform: Platform = platform
        self.abis = tuple(abis)
        self.installed_text = installed
        self.installed = parse_release_version(installed)
        self.language = language
        self.timezone = timezone
        self.on_changed = on_changed
        self.report_error = report_error
        self.fetch = fetch
        self.clock = clock
        self.state = UpdateState()
        self.checking = False
        self.launcher = ft.UrlLauncher()
        self._lock = asyncio.Lock()
        self.notice_title = ft.Text(weight=ft.FontWeight.W_600)
        self.notice_date = ft.Text()
        self.download_button = ft.Button(icon=ft.Icons.DOWNLOAD, on_click=self._download_clicked)
        self.whats_new_button = ft.TextButton(on_click=self._whats_new_clicked)
        self.notice = ft.Container(
            content=ft.Column(
                [
                    self.notice_title,
                    self.notice_date,
                    ft.Row([self.download_button, self.whats_new_button], wrap=True, spacing=8),
                ],
                spacing=8,
            ),
            bgcolor=ft.Colors.SECONDARY_CONTAINER,
            padding=12,
            border_radius=12,
            visible=False,
        )
        self.switch_label = ft.Text()
        self.switch = ft.Switch(label=self.switch_label, on_change=self._enabled_changed)
        self.switch_help = ft.Text(size=12)
        self.test_label = ft.Text()
        self.test_switch = ft.Switch(label=self.test_label, on_change=self._test_changed)
        self.test_help = ft.Text(size=12)
        self.test_options = ft.Column([self.test_switch, self.test_help], spacing=12, visible=False)
        self.status = ft.Text(visible=False)
        self.ring = ft.ProgressRing(width=20, height=20, stroke_width=2)
        self.check_button = ft.OutlinedButton(icon=ft.Icons.SYNC, on_click=self._check_clicked)
        self.skip_button = ft.TextButton(on_click=self._skip_clicked, visible=False)
        self.control = ft.Column(
            [
                self.notice,
                self.switch,
                self.switch_help,
                self.test_options,
                self.status,
                action_toolbar(self.skip_button, self.check_button),
            ],
            spacing=12,
        )

    async def load(self) -> None:
        """Read the stored state; an unreadable one is logged and replaced by the default."""
        try:
            text = await self.preferences.get(UPDATE_CHECK_KEY)
            if text is not None and not isinstance(text, str):
                raise ValueError("The stored update-check state is not text.")
            self.state = UpdateState() if text is None else UpdateState.parse(text)
        except (ValueError, PreferencesError, OSError):
            logger.warning("The stored update-check state is unusable", exc_info=True)
            self.state = UpdateState()

    async def _save(self, state: UpdateState) -> None:
        if not await self.preferences.set(UPDATE_CHECK_KEY, state.to_json()):
            raise PreferencesError(self.tr("update_setting_failed"))

    async def _save_quietly(self) -> None:
        """Keep what a check learned for the next start; a failure only costs a repeat check."""
        try:
            await self._save(self.state)
        except (PreferencesError, OSError):
            logger.warning("Could not store the update-check state", exc_info=True)

    def available_update(self) -> tuple[Release, str] | None:
        return self.state.available(self.installed, platform=self.platform, abis=self.abis)

    def due(self) -> bool:
        return (
            self.state.enabled
            and not self._lock.locked()
            and check_due(self.state.last_attempt, self.clock())
        )

    def pending_announcement(self) -> Release | None:
        found = self.available_update()
        if found is not None and self.state.announced != str(found[0].version):
            return found[0]
        return None

    # -- rendering ---------------------------------------------------------------------------

    def render(self) -> None:
        state = self.state
        found = self.available_update()
        self.switch_label.value = self.tr("update_check_label")
        self.switch.value = state.enabled
        self.switch_help.value = self.tr("update_check_help")
        self.test_label.value = self.tr("update_test_label")
        self.test_switch.value = state.tests_included(self.installed)
        self.test_help.value = self.tr("update_test_help")
        self.test_options.visible = state.enabled
        self.check_button.content = self.tr("update_check_now")
        self.check_button.icon = self.ring if self.checking else ft.Icons.SYNC
        self.skip_button.content = self.tr("update_skip")
        self.skip_button.visible = found is not None
        self.notice.visible = found is not None
        if found is not None:
            release = found[0]
            self.notice_title.value = self.tr(
                "update_available_title", version=str(release.version)
            )
            self.notice_date.value = self.tr("update_released", date=self._date(release))
            self.download_button.content = self.tr("update_download")
            self.whats_new_button.content = self.tr("update_whats_new")
        status = self._status()
        self.status.value = status
        self.status.visible = bool(status)

    def _date(self, release: Release) -> str:
        return format_date(
            local_datetime(release.published, self.timezone()).date(), self.language()
        )

    def _when(self, moment: datetime) -> str:
        local = local_datetime(moment, self.timezone())
        if local.date() == local_datetime(self.clock(), self.timezone()).date():
            return self.tr("update_when_today", time=f"{local:%H:%M}")
        return f"{format_date(local.date(), self.language())} {local:%H:%M}"

    def _status(self) -> str:
        state = self.state
        if self.checking:
            return self.tr("update_status_checking")
        parts: list[str] = []
        if state.failure is not None:
            reason = self.tr(f"update_failure_{state.failure}")
            parts.append(self.tr("update_status_failed", reason=reason))
            if state.checked_at is not None:
                parts.append(
                    self.tr("update_status_last_success", when=self._when(state.checked_at))
                )
        elif state.checked_at is not None:
            if self.available_update() is None:
                parts.append(self.tr("update_status_newest"))
            parts.append(self.tr("update_status_checked", when=self._when(state.checked_at)))
        return " · ".join(parts)

    def _refresh(self) -> None:
        self.render()
        self.page.update()

    # -- settings ----------------------------------------------------------------------------

    async def _apply(self, state: UpdateState, restore: Callable[[], None] | None = None) -> bool:
        """Store a changed setting; on failure undo its control and report the error."""
        try:
            await self._save(state)
        except (PreferencesError, OSError) as exc:
            logger.warning("Could not store an update setting", exc_info=True)
            if restore is not None:
                restore()
            self.report_error(
                exc if isinstance(exc, PreferencesError) else PreferencesError(str(exc))
            )
            self._refresh()
            return False
        self.state = state
        self.render()
        self.on_changed()
        return True

    async def _enabled_changed(self, event: ft.Event[ft.Switch]) -> None:
        enabled = bool(event.control.value)

        def restore() -> None:
            self.switch.value = self.state.enabled

        if await self._apply(replace(self.state, enabled=enabled), restore) and enabled:
            await self._check(manual=False)

    async def _test_changed(self, event: ft.Event[ft.Switch]) -> None:
        included = bool(event.control.value)

        def restore() -> None:
            self.test_switch.value = self.state.tests_included(self.installed)

        if await self._apply(replace(self.state, include_test=included), restore):
            await self._check(manual=False)

    async def skip(self) -> None:
        found = self.available_update()
        if found is None:
            return
        await self._apply(replace(self.state, skipped=str(found[0].version)))

    async def _skip_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        await self.skip()

    # -- checking ----------------------------------------------------------------------------

    async def maybe_check(self) -> None:
        """The automatic check: only when switched on and a day has passed."""
        if self.due():
            await self._check(manual=False)

    async def check_now(self) -> None:
        await self._check(manual=True)

    async def _check_clicked(self, event: ft.Event[ft.OutlinedButton]) -> None:
        await self.check_now()

    async def _check(self, *, manual: bool) -> None:
        if self._lock.locked():
            return
        async with self._lock:
            self.checking = True
            self._refresh()
            message: str | None = None
            try:
                now = self.clock()
                try:
                    releases = await self.fetch(self.installed_text)
                except UpdateCheckError as exc:
                    logger.warning("Update check failed (%s)", exc.code, exc_info=True)
                    self.state = replace(self.state, failed_at=now, failure=exc.code)
                    message = self.tr(
                        "update_status_failed", reason=self.tr(f"update_failure_{exc.code}")
                    )
                else:
                    skipped = self.state.skipped
                    result = newest_update(
                        releases,
                        self.installed,
                        include_test=self.state.tests_included(self.installed),
                        platform=self.platform,
                        abis=self.abis,
                        skipped=parse_release_version(skipped) if skipped else None,
                    )
                    self.state = replace(
                        self.state,
                        checked_at=now,
                        failed_at=None,
                        failure=None,
                        found=None if result is None else result[0],
                    )
                    if result is None:
                        message = self.tr("update_newest_snackbar")
                await self._save_quietly()
            finally:
                self.checking = False
                self.render()
                self.on_changed()
                self.page.update()
        if manual and message is not None:
            self.show_message(message)

    # -- announcement ------------------------------------------------------------------------

    async def announce(self) -> None:
        """Offer the newer version once, then remember that it was offered."""
        release = self.pending_announcement()
        if release is None:
            return
        self.state = replace(self.state, announced=str(release.version))
        self.show_message(
            self.tr("update_available_snackbar", version=str(release.version)),
            action=(self.tr("update_view"), self.open_dialog),
        )
        await self._save_quietly()

    def show_message(
        self, message: str, *, action: tuple[str, Callable[[], None]] | None = None
    ) -> None:
        """A floating snackbar in the page overlay, where `pop_dialog` cannot reach it."""
        bar = ft.SnackBar(ft.Text(message), behavior=ft.SnackBarBehavior.FLOATING)
        if action is not None:
            bar.action, handler = action
            bar.persist = False
            bar.on_action = lambda: handler()
        bar.on_dismiss = lambda: self._dismissed(bar)
        bar.open = True
        self.page.overlay.append(bar)
        self.page.update()

    def _dismissed(self, bar: ft.SnackBar) -> None:
        for index, control in enumerate(self.page.overlay):
            if control is bar:
                del self.page.overlay[index]
                break
        self.page.update()

    # -- dialog and links --------------------------------------------------------------------

    def open_dialog(self) -> None:
        found = self.available_update()
        if found is None:
            return
        release, url = found
        notes = release.notes
        body: list[ft.Control] = [
            ft.Text(
                self.tr(
                    "update_dialog_summary",
                    installed=self.installed_text,
                    date=self._date(release),
                )
            )
        ]
        if notes:
            markdown = ft.Markdown(notes, on_tap_link=self._notes_link_tapped)
            short = (
                len(notes.splitlines()) <= SHORT_NOTES_LINES
                and len(notes) <= SHORT_NOTES_CHARACTERS
            )
            body.append(
                markdown
                if short
                else ft.Container(
                    content=ft.Column([markdown], scroll=ft.ScrollMode.AUTO),
                    height=NOTES_SCROLL_HEIGHT,
                )
            )
        if self.platform == "android":
            body.append(
                ft.Row(
                    [
                        ft.Icon(ft.Icons.INFO_OUTLINE, size=20),
                        ft.Text(self.tr("update_android_note"), expand=True),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.START,
                )
            )

        async def later(_: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()

        async def download(_: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()
            await self._launch(url)

        async def skip(_: ft.Event[ft.TextButton]) -> None:
            self.page.pop_dialog()
            await self.skip()

        body.append(ft.Row([ft.TextButton(self.tr("update_skip"), on_click=skip)]))
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                title=self.tr("update_available_title", version=str(release.version)),
                content=ft.Column(body, tight=True, spacing=12, scroll=ft.ScrollMode.AUTO),
                actions=[
                    ft.TextButton(self.tr("update_later"), on_click=later),
                    ft.TextButton(self.tr("update_download"), on_click=download),
                ],
            ),
        )

    async def _download_clicked(self, event: ft.Event[ft.Button]) -> None:
        found = self.available_update()
        if found is not None:
            await self._launch(found[1])

    async def _whats_new_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        found = self.available_update()
        if found is not None:
            await self._launch(found[0].page_url)

    async def _notes_link_tapped(self, event: ft.Event[ft.Markdown]) -> None:
        url = event.data
        if isinstance(url, str) and url.startswith("https://"):
            await self._launch(url)

    async def _launch(self, url: str) -> None:
        try:
            await self.launcher.launch_url(url)
        except Exception:
            logger.exception("Could not open a link from the update notice")
            self.show_message(self.tr("update_open_failed"))
