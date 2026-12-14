import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest

from app.domain.updates import Release, UpdateState, parse_release_version
from app.infrastructure.preferences import DesktopPreferences, PreferencesError
from app.infrastructure.updates import UpdateCheckError
from app.ui import finance, updates
from app.ui.dialogs import _controls, show_dialog
from app.ui.finance import FinanceView

NOW = datetime(2026, 12, 14, 18, 42, tzinfo=UTC)
APK = "textmoney-0.4.34-arm64-v8a.apk"


def make_release(version: str = "0.4.34", notes: str = "- Faster start-up") -> Release:
    parsed = parse_release_version(version)
    name = f"textmoney-{version}-arm64-v8a.apk"
    return Release(
        version=parsed,
        tag=f"v{version}",
        published=NOW - timedelta(days=1),
        notes=notes,
        page_url=f"https://github.test/releases/v{version}",
        assets={name: f"https://github.test/download/{name}"},
    )


class Env:
    """A FinanceView with a fake page, preferences on disk and a counting fetch."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.monkeypatch = monkeypatch
        self.prefs_path = tmp_path / "preferences.json"
        self.installed = "0.4.33"
        self.packaged = True
        self.package = "com.pioneer.textmoney"
        self.now = NOW
        self.releases: list[Release] = [make_release()]
        self.error: UpdateCheckError | None = None
        self.calls = 0
        self.tasks: list[asyncio.Future[None]] = []
        self.dialogs: list[ft.AlertDialog] = []
        self.page = MagicMock(spec=ft.Page)
        self.page.width = 390
        self.page.web = False
        self.page.app_visible = True
        self.page.platform = ft.PagePlatform.ANDROID
        self.page._dialogs = MagicMock(controls=[])
        self.page.overlay = []
        self.page.get_package_info = AsyncMock(
            side_effect=lambda: SimpleNamespace(package_name=self.package)
        )
        self.page.run_task = self.run_task
        monkeypatch.setattr(FinanceView, "page", property(lambda _: self.page))
        monkeypatch.setattr(finance, "packaged_release", lambda: self.packaged)
        monkeypatch.setattr(finance, "release_identity", lambda: (self.installed, 70))
        monkeypatch.setattr(
            updates, "show_dialog", lambda _page, dialog: self.dialogs.append(dialog)
        )
        self.view = self.new_view()

    def new_view(self) -> FinanceView:
        view = FinanceView()
        view.startup_complete = True
        view.timezone_name = "UTC"
        view.preferences = DesktopPreferences(self.prefs_path)
        view.supported_abis = ("arm64-v8a",)
        view._apply_layout(self.page.width)
        return view

    def run_task(self, function: Callable[..., Awaitable[None]], *args: object) -> asyncio.Future:
        task = asyncio.ensure_future(function(*args))
        self.tasks.append(task)
        return task

    async def fetch(self, version: str) -> list[Release]:
        self.calls += 1
        assert version == self.installed
        if self.error is not None:
            raise self.error
        return self.releases

    async def start(self, view: FinanceView | None = None) -> "UpdatePanelProbe":
        view = view or self.view
        await view._init_updates()
        if view.updates is not None:
            view.updates.fetch = self.fetch
            view.updates.clock = lambda: self.now
            view.updates.launcher = MagicMock(launch_url=AsyncMock())
        return UpdatePanelProbe(self, view)

    async def settle(self) -> None:
        while self.tasks:
            await asyncio.gather(*self.tasks)
            self.tasks.clear()


class UpdatePanelProbe:
    def __init__(self, env: Env, view: FinanceView) -> None:
        self.env = env
        self.view = view

    @property
    def panel(self) -> updates.UpdatePanel:
        assert self.view.updates is not None
        return self.view.updates

    async def tick(self) -> None:
        await self.view._updates_tick()
        await self.env.settle()

    async def turn_on(self) -> None:
        self.panel.switch.value = True
        await self.panel._enabled_changed(ft.Event(name="change", control=self.panel.switch))
        await self.env.settle()

    def messages(self) -> list[str]:
        bars = [bar for bar in self.env.page.overlay if isinstance(bar, ft.SnackBar)]
        return [bar.content.value for bar in bars if isinstance(bar.content, ft.Text)]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Env:
    return Env(monkeypatch, tmp_path)


def run(scenario: Awaitable[None]) -> None:
    asyncio.run(scenario)  # type: ignore[arg-type]


def texts(root: ft.Control) -> list[str]:
    return [control.value for control in _controls(root) if isinstance(control, ft.Text)]


def buttons(root: ft.Control) -> Iterator[ft.TextButton | ft.Button | ft.OutlinedButton]:
    for control in _controls(root):
        if isinstance(control, (ft.TextButton, ft.Button, ft.OutlinedButton)):
            yield control


def dot_of(control: object) -> ft.Badge | None:
    badge = getattr(control, "badge", None)
    return badge if isinstance(badge, ft.Badge) else None


def test_off_by_default_and_nothing_is_requested(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        panel = probe.panel
        panel.render()
        assert not panel.switch.value and not panel.test_options.visible
        for _ in range(3):
            await probe.tick()
        assert env.calls == 0
        assert not panel.status.visible and not panel.notice.visible
        assert panel.available_update() is None
        assert dot_of(env.view.overflow_menu.content.controls[0].content) is None  # type: ignore[union-attr]

    run(scenario())


def test_turning_it_on_saves_checks_once_and_survives_a_restart(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        assert env.calls == 1
        assert probe.panel.state.enabled and probe.panel.available_update() is not None
        await probe.tick()
        assert env.calls == 1
        assert await env.view.preferences.get(updates.UPDATE_CHECK_KEY)  # type: ignore[union-attr]

        restarted = await env.start(env.new_view())
        assert restarted.panel.state.enabled and restarted.panel.switch.value is False
        restarted.panel.render()
        assert restarted.panel.switch.value
        await restarted.tick()
        assert env.calls == 1, "a check made less than a day ago is not repeated"
        env.now += timedelta(hours=24)
        await restarted.tick()
        assert env.calls == 2

    run(scenario())


def test_an_unreadable_stored_state_is_logged_and_replaced_by_the_default(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        await env.view.preferences.set(updates.UPDATE_CHECK_KEY, '{"enabled": "yes"}')  # type: ignore[union-attr]
        with caplog.at_level(logging.WARNING, logger="app.ui.updates"):
            probe = await env.start()
        assert probe.panel.state == UpdateState()
        assert any(record.exc_info for record in caplog.records)

    run(scenario())


def test_check_now_works_with_the_switch_off_and_says_so_when_nothing_is_newer(env: Env) -> None:
    async def scenario() -> None:
        env.releases = []
        probe = await env.start()
        await probe.panel.check_now()
        assert env.calls == 1 and not probe.panel.state.enabled
        assert probe.messages() == ["You have the newest version."]
        assert probe.panel.status.value.startswith("You have the newest version · Checked today ")
        env.releases = [make_release()]
        await probe.panel.check_now()
        assert probe.messages() == ["You have the newest version."]
        assert probe.panel.state.found is not None
        # Switched off, the found version is kept but neither shown nor announced.
        assert probe.panel.available_update() is None and not probe.panel.notice.visible

    run(scenario())


def test_failures_show_in_the_status_and_only_a_manual_check_adds_a_snackbar(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        await probe.tick()  # announces the version found, leaving only what the failure adds
        env.page.overlay.clear()
        env.now += timedelta(hours=25)
        env.error = UpdateCheckError("offline")
        with caplog.at_level(logging.WARNING, logger="app.ui.updates"):
            await probe.tick()
        failure = [record for record in caplog.records if "Update check failed" in record.message]
        assert len(failure) == 1 and failure[0].exc_info is not None
        assert env.page.overlay == []
        status = probe.panel.status.value
        assert status.startswith("Couldn't check: no internet connection · Last successful check:")
        assert probe.panel.available_update() is not None, "the earlier result is kept"
        # A failed attempt also spaces out the next automatic one.
        await probe.tick()
        assert env.calls == 2
        await probe.panel.check_now()
        assert probe.messages() == ["Couldn't check: no internet connection"]
        env.error = UpdateCheckError("rate_limited")
        await probe.panel.check_now()
        assert "try again later" in probe.messages()[-1]

    run(scenario())


def test_checking_shows_a_progress_ring_and_ignores_taps_meanwhile(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        gate = asyncio.Event()
        original = env.fetch

        async def slow(version: str) -> list[Release]:
            await gate.wait()
            return await original(version)

        probe.panel.fetch = slow
        first = asyncio.ensure_future(probe.panel.check_now())
        await asyncio.sleep(0)
        assert probe.panel.checking and probe.panel.check_button.icon is probe.panel.ring
        assert probe.panel.status.value == "Checking…"
        assert (probe.panel.ring.width, probe.panel.ring.height) == (20, 20)
        await probe.panel.check_now()
        assert env.calls == 0
        gate.set()
        await first
        assert env.calls == 1 and probe.panel.check_button.icon == ft.Icons.SYNC

    run(scenario())


def test_the_announcement_appears_once_per_version_when_nothing_is_in_use(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        bars = [bar for bar in env.page.overlay if isinstance(bar, ft.SnackBar)]
        assert probe.messages() == []
        await probe.tick()
        assert probe.messages() == ["Version 0.4.34 is available."]
        (bar,) = [bar for bar in env.page.overlay if isinstance(bar, ft.SnackBar)]
        assert bar.action == "View" and bar.behavior == ft.SnackBarBehavior.FLOATING
        assert probe.panel.state.announced == "0.4.34" and not bars
        await probe.tick()
        assert len(env.page.overlay) == 1
        restarted = await env.start(env.new_view())
        await restarted.tick()
        assert len(env.page.overlay) == 1
        bar.on_dismiss()  # type: ignore[misc]
        assert env.page.overlay == []
        # A strictly newer version is announced again.
        env.releases = [make_release("0.4.35")]
        await restarted.panel.check_now()
        env.page.overlay.clear()
        await restarted.tick()
        assert probe.messages() == ["Version 0.4.35 is available."]
        assert len(env.page.overlay) == 1

    run(scenario())


@pytest.mark.parametrize("busy", ["dialog", "setup", "inbox", "startup", "hidden"])
def test_the_announcement_waits_while_something_is_in_use(env: Env, busy: str) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        in_inbox = [busy == "inbox"]
        env.view._inbox_shown = lambda: in_inbox[0]  # type: ignore[method-assign]
        env.page._dialogs.controls = [SimpleNamespace(open=busy == "dialog")]
        env.view.setup = MagicMock() if busy == "setup" else None
        env.view.startup_complete = busy != "startup"
        env.page.app_visible = busy != "hidden"
        await probe.tick()
        assert env.page.overlay == [] and probe.panel.pending_announcement() is not None
        # An open snackbar is not a dialog in use.
        env.page._dialogs.controls = [ft.SnackBar(ft.Text("Earlier message"))]
        env.view.setup = None
        in_inbox[0] = False
        env.view.startup_complete = True
        env.page.app_visible = True
        await probe.tick()
        assert probe.messages() == ["Version 0.4.34 is available."]

    run(scenario())


def test_the_dot_marks_more_settings_and_the_rail_with_screen_reader_labels(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        view = env.view
        await probe.turn_on()
        env.view._build_navigation()
        more = view.overflow_menu.content
        assert isinstance(more, ft.Column)
        icons = [control for control in _controls(more) if isinstance(control, ft.Icon)]
        dot = dot_of(icons[0])
        assert dot is not None and dot.small_size == 8 and dot.label is None
        assert dot.bgcolor == ft.Colors.PRIMARY
        assert view.more_semantics.label == "More, new version available"
        settings = next(item for item in view.overflow_menu.items if item.data == "settings")
        assert isinstance(settings.icon, ft.Icon) and dot_of(settings.icon) is not None
        assert isinstance(settings.content, ft.Semantics)
        assert settings.content.label == "Settings, new version available"
        others = [item for item in view.overflow_menu.items if item.data not in {None, "settings"}]
        assert all(not isinstance(item.icon, ft.Icon) for item in others)
        rail = view.nav_rail.destinations[-1]
        assert isinstance(rail.icon, ft.Icon) and dot_of(rail.icon) is not None
        assert isinstance(rail.label, ft.Semantics)
        assert rail.label.label == "Settings, new version available"
        selected = rail.selected_icon
        assert isinstance(selected, ft.Container) and isinstance(selected.content, ft.Icon)
        assert dot_of(selected.content) is not None
        assert all(dot_of(item.icon) is None for item in view.nav_rail.destinations[:-1])

        view._desktop_pointer = True
        view._apply_layout(900)
        view._build_navigation()
        *_, settings_button = view.desktop_rail_buttons
        assert settings_button.data == "settings"
        icons = [c for c in _controls(settings_button.content) if isinstance(c, ft.Icon)]  # type: ignore[arg-type]
        assert dot_of(icons[0]) is not None
        assert view.desktop_rail_semantics[-1].label == "Settings, new version available"
        assert all(item.label is None for item in view.desktop_rail_semantics[:-1]), (
            "only Settings carries the dot"
        )

    run(scenario())


def test_skip_and_turning_the_switch_off_clear_the_dot_and_notice(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        view, panel = env.view, probe.panel
        await probe.turn_on()
        assert panel.notice.visible and panel.skip_button.visible
        assert panel.notice_title.value == "Version 0.4.34 is available"
        assert panel.notice_date.value == "Released Dec 13, 2026"
        assert view.more_semantics.label is not None

        await panel._skip_clicked(ft.Event(name="click", control=panel.skip_button))
        assert not panel.notice.visible and not panel.skip_button.visible
        assert view.more_semantics.label is None and panel.state.skipped == "0.4.34"
        env.releases = [make_release("0.4.34"), make_release("0.4.35")]
        restarted = await env.start(env.new_view())
        assert restarted.panel.available_update() is None
        await restarted.panel.check_now()
        found = restarted.panel.available_update()
        assert found is not None and str(found[0].version) == "0.4.35"

        restarted.panel.switch.value = False
        await restarted.panel._enabled_changed(
            ft.Event(name="change", control=restarted.panel.switch)
        )
        assert restarted.panel.available_update() is None
        assert not restarted.panel.notice.visible and not restarted.panel.test_options.visible
        assert restarted.panel.state.found is not None, "the result is kept, but hidden"
        assert restarted.view.more_semantics.label is None

    run(scenario())


def test_the_dialog_offers_later_and_download_and_keeps_skip_in_its_content(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        env.page.platform = ft.PagePlatform.LINUX
        env.view._desktop_pointer = True
        probe.panel.platform = "android"
        probe.panel.open_dialog()
        (dialog,) = env.dialogs
        assert dialog.title == "Version 0.4.34 is available"
        assert [button.content for button in dialog.actions] == ["Later", "Download"]  # type: ignore[union-attr]
        assert all(isinstance(button, ft.TextButton) for button in dialog.actions)
        content = dialog.content
        assert isinstance(content, ft.Column)
        shown = texts(content)
        assert shown[0] == "You have 0.4.33. Released Dec 13, 2026."
        assert any(
            isinstance(c, ft.Markdown) and "Faster start-up" in c.value for c in _controls(content)
        )
        skip = [button for button in buttons(content) if button.content == "Skip this version"]
        assert len(skip) == 1
        # The real helper accepts exactly this shape on desktop.
        real = ft.AlertDialog(modal=True, content=content, actions=list(dialog.actions))
        show_dialog(env.page, real)
        assert env.page.show_dialog.call_args.args[0] is real

    run(scenario())


def test_dialog_actions_download_skip_and_later(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        probe.panel.open_dialog()
        dialog = env.dialogs[-1]
        later, download = dialog.actions
        await later.on_click(None)  # type: ignore[union-attr, misc]
        assert env.page.pop_dialog.call_count == 1
        probe.panel.launcher.launch_url.assert_not_called()  # type: ignore[attr-defined]
        await download.on_click(None)  # type: ignore[union-attr, misc]
        probe.panel.launcher.launch_url.assert_awaited_once_with(  # type: ignore[attr-defined]
            f"https://github.test/download/{APK}"
        )
        assert probe.panel.available_update() is not None, "Download changes no state"
        skip = next(b for b in buttons(dialog.content) if b.content == "Skip this version")  # type: ignore[arg-type]
        await skip.on_click(None)  # type: ignore[misc]
        assert probe.panel.available_update() is None and probe.panel.state.skipped == "0.4.34"

    run(scenario())


def test_the_install_over_note_is_only_for_android(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        probe.panel.open_dialog()
        assert any("don't uninstall" in line for line in texts(env.dialogs[-1].content))  # type: ignore[arg-type]
        env.dialogs.clear()
        probe.panel.platform = "linux"
        probe.panel.abis = ()
        probe.panel.state = UpdateState(
            enabled=True,
            found=Release(
                version=parse_release_version("0.4.34"),
                tag="v0.4.34",
                published=NOW,
                notes="",
                page_url="https://github.test/r",
                assets={"TextMoney-0.4.34-x86_64.AppImage": "https://github.test/a.AppImage"},
            ),
        )
        probe.panel.open_dialog()
        shown = texts(env.dialogs[-1].content)  # type: ignore[arg-type]
        assert not any("uninstall" in line for line in shown)
        assert not any(isinstance(c, ft.Markdown) for c in _controls(env.dialogs[-1].content))  # type: ignore[arg-type]

    run(scenario())


def test_long_notes_scroll_in_a_capped_area_and_the_changelog_line_is_not_a_note(env: Env) -> None:
    async def scenario() -> None:
        env.releases = [make_release(notes="\n".join(f"- Change {n}" for n in range(30)))]
        probe = await env.start()
        await probe.turn_on()
        probe.panel.open_dialog()
        area = next(
            c
            for c in _controls(env.dialogs[-1].content)  # type: ignore[arg-type]
            if isinstance(c, ft.Container) and c.height == 240
        )
        assert isinstance(area.content, ft.Column) and area.content.scroll == ft.ScrollMode.AUTO

    run(scenario())


def test_notice_buttons_open_the_file_and_the_release_page(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        panel = probe.panel
        assert panel.download_button.content == "Download"
        assert panel.whats_new_button.content == "What's new"
        await panel._download_clicked(ft.Event(name="click", control=panel.download_button))
        await panel._whats_new_clicked(ft.Event(name="click", control=panel.whats_new_button))
        urls = [call.args[0] for call in panel.launcher.launch_url.await_args_list]  # type: ignore[attr-defined]
        assert urls == [
            f"https://github.test/download/{APK}",
            "https://github.test/releases/v0.4.34",
        ]
        assert panel.available_update() is not None

    run(scenario())


def test_a_link_that_cannot_be_opened_is_logged_and_reported(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        probe.panel.launcher.launch_url.side_effect = RuntimeError("no browser")  # type: ignore[attr-defined]
        with caplog.at_level(logging.ERROR, logger="app.ui.updates"):
            await probe.panel._download_clicked(
                ft.Event(name="click", control=probe.panel.download_button)
            )
        assert probe.messages() == ["Could not open the link."]
        assert any(record.exc_info for record in caplog.records)
        assert not any("github.test" in record.getMessage() for record in caplog.records)

    run(scenario())


@pytest.mark.parametrize("case", ["source", "dev-package", "web", "ios", "no-preferences"])
def test_the_controls_are_hidden_where_updates_do_not_apply(env: Env, case: str) -> None:
    async def scenario() -> None:
        if case == "source":
            env.packaged = False
        elif case == "dev-package":
            env.package = "com.pioneer.textmoney.dev"
        elif case == "web":
            env.page.web = True
        elif case == "ios":
            env.page.platform = ft.PagePlatform.IOS
        else:
            env.view.preferences = None
        await env.start()
        assert env.view.updates is None
        env.view._build_screens()
        assert env.view._update_controls() == []
        await env.view._updates_tick()
        assert env.calls == 0

    run(scenario())


def test_the_about_section_gains_the_controls_only_when_available(env: Env) -> None:
    async def scenario() -> None:
        env.view.journal = None
        env.view._build_screens()
        before = texts(env.view.settings_screen)
        assert "Check for new versions" not in before
        await env.start()
        env.view._build_screens()
        after = texts(env.view.settings_screen)
        assert "Check for new versions" in after and "Check now" not in after  # button content
        assert any(b.content == "Check now" for b in buttons(env.view.settings_screen))
        about = next(
            c
            for c in env.view.settings_screen.controls
            if isinstance(c, ft.Container) and c.key == ft.ScrollKey("about-section")
        )
        assert about.on_size_change is not None

    run(scenario())


def test_test_versions_default_follows_the_installed_kind_and_the_choice_is_kept(env: Env) -> None:
    async def scenario() -> None:
        env.installed = "0.4.33-alpha2"
        env.releases = [make_release("0.4.33")]
        probe = await env.start()
        panel = probe.panel
        panel.render()
        assert panel.test_switch.value
        await probe.turn_on()
        assert panel.test_options.visible and panel.available_update() is not None
        panel.test_switch.value = False
        await panel._test_changed(ft.Event(name="change", control=panel.test_switch))
        assert panel.state.include_test is False and env.calls == 2
        restarted = await env.start(env.new_view())
        restarted.panel.render()
        assert not restarted.panel.test_switch.value

    run(scenario())


def test_a_stable_install_ignores_test_versions_until_asked(env: Env) -> None:
    async def scenario() -> None:
        env.releases = [make_release("0.4.35-alpha1"), make_release("0.4.34")]
        probe = await env.start()
        panel = probe.panel
        await probe.turn_on()
        found = panel.available_update()
        assert found is not None and str(found[0].version) == "0.4.34"
        panel.test_switch.value = True
        await panel._test_changed(ft.Event(name="change", control=panel.test_switch))
        found = panel.available_update()
        assert found is not None and str(found[0].version) == "0.4.35-alpha1"

    run(scenario())


def test_a_preference_write_failure_restores_the_switch_and_reports_the_error(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        probe = await env.start()
        panel = probe.panel
        report = MagicMock()
        panel.report_error = report
        env.view.preferences.set = AsyncMock(side_effect=PreferencesError("disk full"))  # type: ignore[union-attr]
        panel.switch.value = True
        with caplog.at_level(logging.WARNING, logger="app.ui.updates"):
            await panel._enabled_changed(ft.Event(name="change", control=panel.switch))
        assert panel.switch.value is False and not panel.state.enabled
        assert env.calls == 0
        assert isinstance(report.call_args.args[0], PreferencesError)
        assert any(record.exc_info for record in caplog.records)

        env.view.preferences.set = AsyncMock(return_value=False)  # type: ignore[union-attr]
        panel.test_switch.value = True
        await panel._test_changed(ft.Event(name="change", control=panel.test_switch))
        assert panel.test_switch.value is False
        assert str(report.call_args.args[0]) == "Could not save this setting."

    run(scenario())


def test_a_state_that_cannot_be_stored_after_a_check_is_logged_not_fatal(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        probe = await env.start()
        env.view.preferences.set = AsyncMock(side_effect=PreferencesError("disk full"))  # type: ignore[union-attr]
        with caplog.at_level(logging.WARNING, logger="app.ui.updates"):
            await probe.panel.check_now()
        assert probe.panel.state.checked_at == NOW
        assert any(
            "Could not store" in record.message and record.exc_info for record in caplog.records
        )

    run(scenario())


def test_settings_opens_at_about_once_per_session_while_the_dot_shows(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        view = env.view
        await probe.turn_on()
        env.page.pop_dialog.return_value = None
        view.body.scroll_to = AsyncMock()  # type: ignore[method-assign]
        view._navigate("settings")
        assert view.updates_reveal
        about = next(
            c
            for c in view.settings_screen.controls
            if isinstance(c, ft.Container) and c.key == ft.ScrollKey("about-section")
        )
        await view._reveal_about(SimpleNamespace(control=about))  # type: ignore[arg-type]
        view.body.scroll_to.assert_awaited_once_with(scroll_key=about.key, duration=0)  # type: ignore[attr-defined]
        assert not view.updates_reveal
        view._navigate("home")
        view._navigate("settings")
        assert not view.updates_reveal, "only once per session"

    run(scenario())


def test_the_loop_checks_without_awaiting_the_request(env: Env) -> None:
    async def scenario() -> None:
        probe = await env.start()
        await probe.turn_on()
        env.now += timedelta(days=2)
        gate = asyncio.Event()
        original = env.fetch

        async def slow(version: str) -> list[Release]:
            await gate.wait()
            return await original(version)

        probe.panel.fetch = slow
        await env.view._updates_tick()
        assert env.view.update_check is not None and not env.view.update_check.done()
        await env.view._updates_tick()
        assert len(env.tasks) == 1, "no second check starts while one runs"
        gate.set()
        await env.settle()
        assert env.calls == 2

    run(scenario())
