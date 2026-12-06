import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Literal, cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import click, click_async

import app.ui.notification_settings as notification_settings
from app.domain.notification_rules import Pattern, Rule
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationAccess,
    NotificationApp,
    NotificationBridgeError,
)
from app.localization import translate
from app.ui.notification_rules import NotificationRuleEditor
from app.ui.notification_settings import NotificationSettingsPanel


def _panel(store: NotificationStore) -> tuple[NotificationSettingsPanel, MagicMock]:
    bridge = MagicMock(spec=AndroidNotifications)
    bridge.status = AsyncMock(return_value=NotificationAccess(True, True))
    bridge.apps = AsyncMock(
        return_value=(NotificationApp("bank.app", "Bank"), NotificationApp("other.app", "Other"))
    )
    page = MagicMock(spec=ft.Page)
    page.platform = ft.PagePlatform.ANDROID
    page.show_dialog.side_effect = lambda dialog: setattr(dialog, "open", True)
    return (
        NotificationSettingsPanel(
            page,
            lambda key, **values: key,
            bridge,
            store,
            ledger=lambda: None,
            today=lambda: date(2026, 11, 23),
            on_changed=lambda: None,
            on_open_transactions=lambda: None,
        ),
        bridge,
    )


def _toggle_app(panel: NotificationSettingsPanel, app_id: str, value: bool) -> None:
    checkbox = panel.app_rows[app_id][2]
    checkbox.value = value
    assert checkbox.on_change is not None
    event = ft.Event(name="change", control=checkbox)
    cast(Callable[[ft.Event[ft.Checkbox]], None], checkbox.on_change)(event)


def test_settings_manual_setup_never_reads_notifications(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        panel, bridge = _panel(store)
        asyncio.run(panel.load())
        assert panel.permission.value == "notification_settings_connected"
        assert panel.apps_dialog is None
        click(panel.choose_apps)
        assert panel.search not in panel.control.controls
        assert panel.app_list not in panel.control.controls
        assert panel.apps_dialog is not None and panel.apps_dialog.scrollable
        assert len(panel.app_list.controls) == 2
        row, tile, checkbox = panel.app_rows["bank.app"]
        assert row.content is tile and tile.trailing is checkbox and tile.toggle_inputs
        _toggle_app(panel, "bank.app", True)
        assert store.selected_apps() == ("bank.app",)
        assert panel.app_rows["bank.app"][0] is row
        _icon, name = _heading(panel)
        assert name.value == "Bank"
        asyncio.run(panel._enable(MagicMock()))
        assert store.mode() == "manual"
        asyncio.run(panel._disable(MagicMock()))
        assert store.mode() == "off"
        bridge.active.assert_not_awaited()
    finally:
        store.close()


def test_inbox_status_refresh_does_not_reload_known_app_icons(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        panel, bridge = _panel(store)
        panel.apps = (NotificationApp("bank.app", "Bank", b"png"),)
        panel.icons = {"bank.app": b"png"}

        asyncio.run(panel.load_status())

        bridge.status.assert_awaited_once()
        bridge.apps.assert_not_awaited()


def test_status_and_app_names_are_pending_only_until_the_first_read_finishes(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        panel, bridge = _panel(store)
        assert not panel.access_loaded and not panel.apps_loaded

        asyncio.run(panel.load_status())

        assert panel.access_loaded and panel.apps_loaded
        # A later read keeps both known while it runs, so the inbox does not flash.
        bridge.status.side_effect = NotificationBridgeError("listener_unavailable")
        asyncio.run(panel.load_status())
        assert panel.access_loaded and panel.apps_loaded
        assert panel.notice == "notification_settings_bridge_error"


def _heading(panel: NotificationSettingsPanel) -> tuple[ft.Control, ft.Text]:
    heading = panel.rules.controls[0]
    assert isinstance(heading, ft.Row)
    icon, name = heading.controls
    assert isinstance(name, ft.Text)
    return icon, name


def _row_icon(panel: NotificationSettingsPanel, app_id: str) -> ft.Control:
    slot = panel.app_rows[app_id][1].leading
    assert isinstance(slot, ft.Container) and slot.content is not None
    return slot.content


def test_selected_and_listed_apps_show_their_android_icons(tmp_path: Path) -> None:
    icons = {"bank.app": b"bank-png", "other.app": b"other-png"}
    names = {"bank.app": "Bank", "other.app": "Other", "plain.app": "Plain"}

    async def apps(requested: tuple[str, ...] = ()) -> tuple[NotificationApp, ...]:
        return tuple(
            NotificationApp(app_id, name, icons.get(app_id) if app_id in requested else None)
            for app_id, name in names.items()
        )

    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        panel, bridge = _panel(store)
        bridge.apps = AsyncMock(side_effect=apps)
        asyncio.run(panel.load())
        icon, _name = _heading(panel)
        assert isinstance(icon, ft.Image) and icon.src == b"bank-png"

        click(panel.choose_apps)
        cast(MagicMock, panel.page.run_task).assert_called_once_with(panel.load_listed_icons)
        assert isinstance(_row_icon(panel, "other.app"), ft.Icon)
        bridge.apps.reset_mock()
        asyncio.run(panel.load_listed_icons())
        bridge.apps.assert_awaited_once_with(("other.app", "plain.app"))
        shown = _row_icon(panel, "other.app")
        assert isinstance(shown, ft.Image) and shown.src == b"other-png"
        assert isinstance(_row_icon(panel, "bank.app"), ft.Image)
        # An app without an icon keeps the generic mark and is not requested again.
        assert isinstance(_row_icon(panel, "plain.app"), ft.Icon)
        assert {app.id: app.icon for app in panel.apps} == {**icons, "plain.app": None}

        cast(MagicMock, panel.page.run_task).reset_mock()
        bridge.apps.reset_mock()
        panel.search.value = "other"
        assert panel.search.on_change is not None
        cast(Callable[[ft.Event[ft.TextField]], None], panel.search.on_change)(
            ft.Event(name="change", control=panel.search)
        )
        asyncio.run(panel.load_listed_icons())
        cast(MagicMock, panel.page.run_task).assert_not_called()
        bridge.apps.assert_not_awaited()
        assert _row_icon(panel, "other.app") is shown

        _toggle_app(panel, "other.app", True)
        assert [
            control.controls[0].src
            for control in panel.rules.controls
            if isinstance(control, ft.Row) and isinstance(control.controls[0], ft.Image)
        ] == [b"bank-png", b"other-png"]


def test_app_picker_reports_icon_failure_without_losing_the_list(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)
        bridge.apps = AsyncMock(side_effect=NotificationBridgeError("apps_unavailable"))
        asyncio.run(panel.load_listed_icons())
        assert panel.app_status.visible
        assert panel.app_status.value == "notification_settings_bridge_error"
        assert panel.notice is None and not panel.icons_loading
        assert len(panel.app_list.controls) == 2 and not panel.app_rows["bank.app"][2].disabled
        assert "apps_unavailable" in caplog.text


@pytest.mark.parametrize(
    ("action", "enabled", "badge", "action_icon", "state", "state_icon", "state_color"),
    [
        (
            "suggest",
            True,
            ft.Colors.TERTIARY_CONTAINER,
            ft.Icons.POST_ADD,
            "notification_settings_rule_enabled",
            ft.Icons.CHECK_CIRCLE,
            ft.Colors.PRIMARY,
        ),
        (
            "ignore",
            False,
            ft.Colors.ERROR_CONTAINER,
            ft.Icons.NOTIFICATIONS_OFF,
            "notification_settings_rule_disabled",
            ft.Icons.PAUSE_CIRCLE,
            ft.Colors.OUTLINE,
        ),
    ],
)
def test_rule_card_color_codes_action_and_state(
    tmp_path: Path,
    action: Literal["suggest", "ignore"],
    enabled: bool,
    badge: ft.Colors,
    action_icon: ft.IconData,
    state: str,
    state_icon: ft.IconData,
    state_color: ft.Colors,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "rule",
            Rule("Name", "bank.app", action, body=Pattern("Paid"), enabled=enabled),
        )
        panel, _bridge = _panel(store)
        card = panel.rules.controls[1]
        assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
        title, traits = card.content.controls[:2]
        assert isinstance(title, ft.Text) and title.weight == ft.FontWeight.BOLD
        assert isinstance(traits, ft.Row) and traits.wrap
        pill, status = traits.controls
        assert isinstance(pill, ft.Container) and pill.bgcolor == badge
        assert pill.on_click is None and isinstance(pill.content, ft.Row)
        icon, label = pill.content.controls
        assert isinstance(icon, ft.Icon) and icon.icon == action_icon
        assert isinstance(label, ft.Text) and label.value == f"notification_rule_{action}"
        assert isinstance(status, ft.Row)
        icon, label = status.controls
        assert isinstance(icon, ft.Icon) and icon.icon == state_icon and icon.color == state_color
        assert isinstance(label, ft.Text) and label.value == state and label.color == state_color


@pytest.mark.parametrize("count", [0, 1, 4])
def test_rule_list_is_phone_safe_and_keeps_actions_reachable(tmp_path: Path, count: int) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        for index in range(count):
            name = (
                "Дуже довга назва правила для оплати в Example Bank online 2.0, "
                "яка повинна переноситися без перекриття кнопок"
                if index == count - 1
                else f"Правило {index + 1}"
            )
            store.save_rule(
                f"rule-{index}",
                Rule(
                    name,
                    "bank.app",
                    "suggest" if index % 2 == 0 else "ignore",
                    body=Pattern("Notification"),
                    enabled=index % 2 == 0,
                ),
            )
        bridge = MagicMock(spec=AndroidNotifications)
        bridge.apps = AsyncMock(
            return_value=(NotificationApp("bank.app", "Example Bank online 2.0"),)
        )
        page = MagicMock(spec=ft.Page)
        page.platform, page.width = ft.PagePlatform.ANDROID, 390
        panel = NotificationSettingsPanel(
            page,
            lambda key, **values: translate("uk", key, **values),
            bridge,
            store,
            ledger=lambda: None,
            today=lambda: date(2026, 11, 23),
            on_changed=lambda: None,
            on_open_transactions=lambda: None,
        )
        asyncio.run(panel.load())

        cards = [
            control
            for control in panel.rules.controls
            if isinstance(control, ft.Container) and control.data is not None
        ]
        assert len(cards) == count
        for card in cards:
            assert card.border is not None
            assert card.bgcolor is None
            assert isinstance(card.content, ft.Column)
            assert not any(
                isinstance(control, ft.Text) and control.expand for control in card.content.controls
            )
            buttons = [
                control
                for control in card.content.controls
                if isinstance(control, ft.Row)
                for control in control.controls
                if isinstance(control, ft.TextButton)
            ]
            assert [button.content for button in buttons] == [
                "Редагувати",
                "Дублювати",
                "Видалити",
            ]
            assert all(button.on_click is not None and not button.disabled for button in buttons)
            assert next(
                control for control in card.content.controls if isinstance(control, ft.Text)
            ).value.startswith(f"{cards.index(card) + 1}. ")

        add_rule = next(
            control
            for control in panel.rules.controls
            if isinstance(control, ft.TextButton) and control.content == "Додати правило"
        )
        assert add_rule.data == "bank.app"
        assert add_rule.on_click is not None and not add_rule.disabled
    finally:
        store.close()


def test_app_picker_search_close_and_reopen_preserve_selection(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)
        dialog = panel.apps_dialog
        assert dialog is not None
        old_search = panel.search
        panel.search.value = " BANK.APP "
        assert panel.search.on_change is not None
        cast(Callable[[ft.Event[ft.TextField]], None], panel.search.on_change)(
            ft.Event(name="change", control=panel.search)
        )
        assert panel.app_list.controls == [panel.app_rows["bank.app"][0]]
        _toggle_app(panel, "bank.app", True)
        click(cast(ft.TextButton, dialog.actions[0]))
        cast(MagicMock, panel.page.pop_dialog).assert_called_once_with()
        assert dialog.on_dismiss is not None
        cast(Callable[[ft.Event[ft.AlertDialog]], None], dialog.on_dismiss)(
            ft.Event(name="dismiss", control=dialog)
        )
        click(panel.choose_apps)
        assert panel.apps_dialog is not dialog
        assert panel.search is not old_search and not panel.search.value
        assert len(panel.app_list.controls) == 2
        assert panel.app_rows["bank.app"][2].value is True
        bridge.active.assert_not_awaited()


def test_app_picker_reports_selection_failure_and_restores_checkbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, _bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)
        monkeypatch.setattr(
            store,
            "set_app_selected",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
        _toggle_app(panel, "bank.app", True)
        assert store.selected_apps() == ()
        assert panel.app_rows["bank.app"][2].value is False
        assert panel.app_status.visible
        assert panel.app_status.value == "notification_settings_store_error"


def test_settings_reports_listener_failure_without_false_connected_state(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        panel, bridge = _panel(store)
        asyncio.run(panel.load())
        bridge.disable = AsyncMock(side_effect=NotificationBridgeError("listener_unavailable"))
        asyncio.run(panel._disable(MagicMock()))
        assert store.mode() == "off"
        assert panel.permission.value == "notification_settings_access_unknown"
        assert panel.access_icon.icon == ft.Icons.INFO_OUTLINE
        assert panel.access_button.visible
        assert panel.status.value == "notification_settings_bridge_error"
    finally:
        store.close()


def test_settings_updates_access_banner_and_recovery_action(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        assert panel.access_button.visible
        for access, key in (
            (NotificationAccess(False, False), "notification_settings_access_required"),
            (NotificationAccess(True, False), "notification_settings_disconnected"),
        ):
            bridge.status.return_value = access
            asyncio.run(click_async(panel.refresh))
            assert panel.permission.value == key
            assert panel.access_status.bgcolor == ft.Colors.ERROR_CONTAINER
            assert panel.access_icon.icon == ft.Icons.ERROR_OUTLINE
            assert panel.access_button.visible

        bridge.status.return_value = NotificationAccess(True, True)
        asyncio.run(click_async(panel.refresh))
        assert panel.permission.value == "notification_settings_connected"
        assert panel.access_status.bgcolor == ft.Colors.PRIMARY_CONTAINER
        assert panel.access_icon.icon == ft.Icons.CHECK_CIRCLE
        assert not panel.access_button.visible
        bridge.active.assert_not_awaited()


def test_settings_can_remove_uninstalled_sources_and_duplicate_disabled_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("missing.app", True)
        store.save_rule(
            "rule",
            Rule("Declined", "missing.app", "ignore", body=Pattern("Declined"), enabled=True),
        )
        panel, _bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)
        assert panel.app_rows["missing.app"][2].value is True
        opened: list[NotificationRuleEditor] = []
        monkeypatch.setattr(NotificationRuleEditor, "open", lambda editor: opened.append(editor))
        event = MagicMock()
        event.control.data = ("missing.app", "rule")
        panel._duplicate_rule(event)
        assert len(opened) == 1
        assert opened[0].name.value == "Declined"
        assert opened[0].enabled.value is False
        assert len(store.rules("missing.app")) == 1
        _toggle_app(panel, "missing.app", False)
        assert store.selected_apps() == ()
    finally:
        store.close()


def test_rule_deletion_reports_storage_failure_without_removing_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        store.save_rule("rule", Rule("Declined", "bank.app", "ignore", body=Pattern("Declined")))
        panel, _bridge = _panel(store)
        shown = MagicMock()
        monkeypatch.setattr(notification_settings, "show_dialog", shown)
        event = MagicMock()
        event.control.data = ("bank.app", "rule")
        with monkeypatch.context() as patch:
            patch.setattr(
                store,
                "rule_revision",
                MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
            )
            panel._confirm_delete(event)
            assert panel.status.value == "notification_settings_store_error"
            shown.assert_not_called()
        panel._confirm_delete(event)
        dialog = shown.call_args.args[1]
        with monkeypatch.context() as patch:
            patch.setattr(
                store,
                "delete_rule",
                MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
            )
            asyncio.run(click_async(dialog.actions[-1]))
            assert dialog.content.controls[-1].value == "notification_settings_store_error"
        assert [entry.id for entry in store.rules("bank.app")] == ["rule"]
    finally:
        store.close()


def test_rule_editor_reports_storage_failure_without_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        panel, _bridge = _panel(store)
        opened = MagicMock()
        monkeypatch.setattr(NotificationRuleEditor, "open", opened)
        monkeypatch.setattr(
            store, "rules", MagicMock(side_effect=sqlite3.OperationalError("storage unavailable"))
        )
        panel._editor("bank.app")
        assert panel.status.value == "notification_settings_store_error"
        assert panel.status.visible
        opened.assert_not_called()
    finally:
        store.close()


def test_history_clearing_and_reset_require_explicit_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        item = IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid")

        def evaluate(_: IncomingNotification) -> Evaluation:
            return Evaluation("pending", draft={"amount": "5"})

        store.intake(item, now=101, source="manual", evaluate=evaluate)
        panel, _bridge = _panel(store)
        panel.now = lambda: 200
        shown = MagicMock()
        monkeypatch.setattr(notification_settings, "show_dialog", shown)
        panel._confirm_clear(MagicMock())
        assert store.count(("pending",)) == 1
        dialog = shown.call_args.args[1]
        assert isinstance(dialog.actions[-1], ft.TextButton)
        asyncio.run(click_async(dialog.actions[-1]))
        assert store.count(("pending",)) == 0
        assert store.intake(item, now=102, source="manual", evaluate=evaluate) == "duplicate"
        panel._confirm_reset(MagicMock())
        dialog = shown.call_args.args[1]
        assert isinstance(dialog.actions[-1], ft.TextButton)
        asyncio.run(click_async(dialog.actions[-1]))
        assert store.intake(item, now=201, source="manual", evaluate=evaluate) == "too_old"
    finally:
        store.close()
