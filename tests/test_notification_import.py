import asyncio
import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock
from unittest.mock import call as mock_call

import flet as ft
import pytest
from finance_saf import FinanceSaf
from form_controls import (
    TransactionForm,
    change,
    click,
    click_async,
    field_of,
    transaction_form,
)
from popup_keyboard import PopupMenuBackScope

import app.infrastructure.notification_import as notification_import
import app.ui.finance as finance_ui
from app.domain.journals import JournalList, JournalRef
from app.domain.ledger import EPOCH, Account, Category, Ledger, LedgerError
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.domain.notification_sharing import phone_key
from app.infrastructure.ai import AIError, AISettings, Capability, Model, Provider
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.journal_files import JournalText
from app.infrastructure.notification_import import (
    capture_background_notification,
    check_notifications,
    journal_identity,
    matching_rule_id,
    open_notification_access_settings,
    preview_re_evaluation,
    preview_recent_re_evaluation,
    preview_split,
    read_review_draft,
    recent_outcome_changes,
    recover_old_notification,
    resolve_reviewed_import,
    save_reviewed_notification,
    set_manual_monitoring,
)
from app.infrastructure.notification_import import (
    test_rule as try_rule,
)
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationJournalMismatch,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationBridgeError,
    NotificationReading,
)
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.localization import date_input
from app.storage import WriteError
from app.ui.finance import NOTIFICATION_IMPORT_KEY, FinanceView, NotificationReview


def _bind(store: NotificationStore, item_id: int) -> None:
    """Leave a draft as a refused save does: pending and bound to the test journal."""
    store.begin_import(item_id, journal_id="a" * 64)
    store.finish_import(item_id, saved=False)


def test_experimental_notification_import_is_an_opt_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
        page._dialogs = MagicMock(controls=[])
        device = MagicMock(spec=ft.AndroidDeviceInfo)
        device.locales = [ft.Locale("uk")]
        device.manufacturer, device.model, device.name = "Maker", "Model 1", "My phone"
        page.get_device_info = AsyncMock(return_value=device)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        preferences = DesktopPreferences(tmp_path / "preferences.json")
        monkeypatch.setattr(ft, "SharedPreferences", lambda: preferences)
        native = MagicMock()
        replies = {
            "storage_dir": str(tmp_path),
            "status": {"access": False, "connected": False},
            "apps": [],
        }
        native.call = AsyncMock(
            side_effect=lambda method, **_arguments: {"ok": True, "value": replies[method]}
        )
        monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))

        view = FinanceView()
        view.notification_supported = True
        view._sync_system_zone = AsyncMock()
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        view._navigate("settings")
        await view._initialize_notifications()
        native.call.assert_not_awaited()
        assert view.notification_section in view.settings_screen.controls
        assert view.notification_heading.value == "Імпорт зі сповіщень (бета)"
        assert not view.notification_toggle.value and not view.notification_details.visible
        assert not view.ai_panel.model_rows[Capability.NOTIFICATION_RULE].visible

        async def toggle(enabled: bool) -> None:
            view.notification_toggle.value = enabled
            await view._notification_opt_in_changed(MagicMock(control=view.notification_toggle))

        await toggle(True)
        assert await preferences.get(NOTIFICATION_IMPORT_KEY) == "on"
        assert view.notification_details.visible
        assert view.ai_panel.model_rows[Capability.NOTIFICATION_RULE].visible
        panel, store = view.notification_settings, view.notification_store
        assert panel is not None and store is not None
        try:
            assert view.notification_sharing is not None
            assert view.notification_sharing.phone == phone_key("Maker", "Model 1", "My phone")
            assert view.notification_details.controls == [panel.control]
            # Suggested operations and rule previews draw the operation rows' artwork.
            assert view.notification_inbox is not None
            assert view.notification_inbox.entity_icon == panel.entity_icon == view._entity_icon
            assert store.mode() == "off"
            store.set_app_selected("bank.app", True)
            view._navigate("transactions")
            view._open_notification_inbox(MagicMock())
            assert view.notification_inbox_open
            view._navigate("settings")

            restarted = FinanceView()
            restarted.notification_supported = True
            restarted._sync_system_zone = AsyncMock()
            with pytest.raises(asyncio.CancelledError):
                await restarted._lifecycle()
            assert restarted.notification_toggle.value and restarted.notification_details.visible
            page.run_task.assert_any_call(restarted._initialize_notifications)

            native.call.reset_mock()
            await toggle(False)
            assert await preferences.get(NOTIFICATION_IMPORT_KEY) == "off"
            assert not view.notification_details.visible
            assert view._back() and not view.notification_inbox_open
            view._open_notification_inbox(MagicMock())
            assert not view.notification_inbox_open and view.current_screen == "transactions"
            view._notification_lifecycle_changed(MagicMock(state=ft.AppLifecycleState.RESUME))
            native.call.assert_not_awaited()
            assert store.selected_apps() == ("bank.app",)

            view._navigate("settings")
            await toggle(True)
            assert view.notification_details.controls == [panel.control]
            assert [call.args[0] for call in native.call.await_args_list] == ["status", "apps"]
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("failing_count", [False, True])
def test_switching_imports_off_offers_to_delete_captured_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing_count: bool
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    monkeypatch.setattr(finance_ui.time, "time", lambda: 101)
    native = MagicMock()
    native.call = AsyncMock(return_value={"ok": True, "value": str(tmp_path)})
    monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
    view = FinanceView()
    view.notification_supported = True
    view.notification_opted_in = True
    view.preferences = MagicMock(spec=DesktopPreferences)
    view.preferences.set = AsyncMock(return_value=True)
    asyncio.run(view._initialize_notifications())
    store = view.notification_store
    assert store is not None
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        failure = MagicMock()
        if failing_count:
            monkeypatch.setattr(view, "_error", failure)
            monkeypatch.setattr(
                store, "captured_data", MagicMock(side_effect=sqlite3.OperationalError("failed"))
            )
        page.show_dialog.reset_mock()

        view.notification_toggle.value = False
        asyncio.run(view._notification_opt_in_changed(MagicMock(control=view.notification_toggle)))

        assert not view.notification_opted_in
        if failing_count:
            assert isinstance(failure.call_args.args[0], NotificationStoreError)
            page.show_dialog.assert_not_called()
            return
        offer = page.show_dialog.call_args.args[0]
        assert offer.title == view.tr("notification_stopped_imports_title")
        click(offer.actions[-1])
        confirmation = page.show_dialog.call_args.args[0]
        assert store.captured_data().drafts == 1
        click(confirmation.actions[-1])
        assert not store.captured_data()
    finally:
        store.close()


@pytest.mark.parametrize("failure", [False, OSError("preference unavailable")])
def test_experimental_switch_preserves_previous_visibility_on_save_failure(
    monkeypatch: pytest.MonkeyPatch, failure: bool | OSError
) -> None:
    page = MagicMock(spec=ft.Page)
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.notification_supported = True
    view._initialize_notifications = AsyncMock()
    view.preferences = MagicMock(spec=DesktopPreferences)
    if isinstance(failure, OSError):
        view.preferences.set = AsyncMock(side_effect=failure)
    else:
        view.preferences.set = AsyncMock(return_value=failure)

    view.notification_toggle.value = True
    asyncio.run(view._notification_opt_in_changed(MagicMock(control=view.notification_toggle)))

    assert not view.notification_toggle.value and not view.notification_details.visible
    assert not view.notification_toggle_tile.disabled
    assert view.notification_preference_error.visible
    view._initialize_notifications.assert_not_awaited()


def test_android_notification_composition_navigation_and_badge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform = ft.PagePlatform.ANDROID
    page.web = False
    page.width = 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    native = MagicMock()
    native.call = AsyncMock(return_value={"ok": True, "value": str(tmp_path)})
    monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
    monkeypatch.setattr(finance_ui.time, "time", lambda: 100)
    view = FinanceView()
    view.notification_supported = True
    view.notification_opted_in = True
    view.startup_complete = True
    asyncio.run(view._initialize_notifications())
    store = view.notification_store
    assert store is not None
    # Setup also reads access and the source apps, so the inbox opens complete.
    assert [call.args[0] for call in native.call.await_args_list] == ["storage_dir", "status"]
    assert view.notification_inbox is not None and view.notification_settings is not None
    view._navigate("transactions")
    view._open_notification_inbox(MagicMock())
    assert view.current_screen == "settings"
    assert not view.notification_inbox_open
    view._navigate("transactions")
    with monkeypatch.context() as patch:
        failure = MagicMock()
        patch.setattr(view, "_error", failure)
        patch.setattr(store, "count", MagicMock(side_effect=sqlite3.OperationalError("failed")))
        view._open_notification_inbox(MagicMock())
        assert isinstance(failure.call_args.args[0], NotificationStoreError)
        assert view.current_screen == "transactions"
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
    )
    view._notification_changed()
    transactions = view.bottom_buttons[1]
    assert view.bottom_items[1][1].badge == "1"
    assert view.notification_banner.visible
    assert view.notification_banner_text.value == "1 notification waiting"
    assert "1" in (view.bottom_semantics[1].label or "")
    rail_label = view.nav_rail.destinations[1].label
    assert isinstance(rail_label, ft.Semantics)
    assert "1" in (rail_label.label or "")
    inbox = view.notification_inbox
    with monkeypatch.context() as patch:
        patch.setattr(inbox, "pending_count", lambda: 101)
        view._build_navigation()
        rail_label = view.nav_rail.destinations[1].label
        assert isinstance(rail_label, ft.Semantics)
        assert "101" in (rail_label.label or "")
        assert view.bottom_items[1][1].badge == "99+"
    view._build_navigation()
    store.set_app_selected("bank.app", False)
    store.set_mode("off")
    view._open_notification_inbox(MagicMock())
    assert view.notification_inbox_open
    store.set_app_selected("bank.app", True)
    store.set_mode("manual")
    assert view._back()
    view._navigate("transactions")
    original = view.operations.location()
    assert view.notification_banner.visible and view.notification_import_button.visible
    assert view.notification_banner in view.transactions_screen.controls
    assert view.notification_banner.ink
    assert view.notification_banner.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
    assert view.header_actions.visible
    assert view.screen_header.padding == ft.Padding.only(left=20, right=8, top=8, bottom=8)
    assert view.notification_banner.on_click is not None
    cast(Callable[[object], None], view.notification_banner.on_click)(MagicMock())
    assert view.notification_inbox_open
    assert view.current_screen == "transactions"
    assert view.transactions_screen.controls == [view.notification_inbox.control]
    # No floating add button can trap the last card underneath it.
    assert page.floating_action_button is None
    # The inbox replaces the screen header, so its own menu carries the "More" entries.
    own = [inbox.settings, inbox.old_history, inbox.re_evaluate]
    assert inbox.menu.items[:3] == own
    assert [item.data for item in inbox.menu.items[3:]] == [
        None,
        "accounts",
        "categories",
        None,
        "settings",
    ]
    # A control cannot be in two menus.
    assert not {id(item) for item in inbox.menu.items} & {
        id(item) for item in view.overflow_menu.items
    }
    view._apply_layout(1280)
    assert inbox.menu.items == own
    view._apply_layout(390)
    with monkeypatch.context() as patch:
        leave = MagicMock()
        patch.setattr(inbox, "leave", leave)
        accounts = next(item for item in inbox.menu.items if item.data == "accounts")
        assert accounts.on_click is not None
        cast(Callable[[object], None], accounts.on_click)(MagicMock(control=accounts))
        assert view.current_screen == "accounts" and not view.notification_inbox_open
        # Leaving through the menu writes what waits behind Undo, as the bar does.
        leave.assert_called()
    assert view._back() and view.notification_inbox_open
    assert transactions is view.bottom_buttons[1]
    assert view._back()
    assert not view.notification_inbox_open
    assert view.operations.location() == original
    assert view._forward() and view.notification_inbox_open
    view._notification_open_settings()
    assert view.current_screen == "settings"
    assert view.notification_section in view.settings_screen.controls
    assert view.notification_settings.help.value is not None
    assert view.notification_settings_reveal
    assert view.notification_section.key == ft.ScrollKey("notification-settings-section")
    scroll = AsyncMock()
    monkeypatch.setattr(view.body, "scroll_to", scroll)
    asyncio.run(view._reveal_notification_settings(MagicMock(control=view.notification_section)))
    scroll.assert_awaited_once_with(scroll_key=view.notification_section.key, duration=0)
    assert not view.notification_settings_reveal
    help_text = view.notification_settings.help.value
    for label in ("notification_inbox_title", "notification_inbox_check"):
        assert view.tr(label) in help_text
    # The button opens the inbox itself, so the help no longer asks for that step.
    assert view.tr("nav_transactions") not in help_text
    panel = view.notification_settings
    panel.render()
    assert panel.open_inbox.content == view.tr("notification_inbox_title")
    assert not panel.open_inbox.disabled and not panel.open_inbox_hint.visible
    page.run_task.reset_mock()
    click(panel.open_inbox)
    # One tap from the import settings; nothing is checked or changed by opening it.
    assert view.current_screen == "transactions" and view.notification_inbox_open
    assert view.transactions_screen.controls == [view.notification_inbox.control]
    # Android Back returns to the import section, not to the top of Settings.
    scroll = AsyncMock()
    monkeypatch.setattr(view.body, "scroll_to", scroll)
    page.run_task.reset_mock()
    assert view._back() and view.current_screen == "settings"
    assert not view.notification_inbox_open
    assert view.notification_settings_reveal
    assert mock_call(view._scroll_to_top) not in page.run_task.call_args_list
    asyncio.run(view._reveal_notification_settings(MagicMock(control=view.notification_section)))
    scroll.assert_awaited_once_with(scroll_key=view.notification_section.key, duration=0)
    # Leaving Settings another way, or returning from other screens, still starts at the top.
    view._navigate("transactions")
    page.run_task.reset_mock()
    assert view._back() and view.current_screen == "settings"
    assert not view.notification_settings_reveal
    page.run_task.assert_any_call(view._scroll_to_top)
    assert [call.args[0] for call in native.call.await_args_list] == ["storage_dir", "status"]
    store.close()


def test_setup_reads_source_apps_before_the_inbox_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart the apps are read at once, not when the inbox is first opened."""
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    monkeypatch.setattr(finance_ui.time, "time", lambda: 101)
    seen: list[str] = []

    async def call(method: str, **arguments: object) -> object:
        seen.append(method)
        if method == "storage_dir":
            return {"ok": True, "value": str(tmp_path)}
        if method == "status":
            return {"ok": True, "value": {"access": True, "connected": True}}
        if method == "apps":
            assert arguments == {"icons": ["bank.app"]}
            return {"ok": True, "value": [{"id": "bank.app", "name": "Example Bank"}]}
        raise AssertionError(f"Unexpected bridge call: {method}")

    native = MagicMock()
    native.call = AsyncMock(side_effect=call)
    monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
    NotificationStore(tmp_path / "notification-import.sqlite").set_app_selected("bank.app", True)

    view = FinanceView()
    view.notification_supported = True
    view.notification_opted_in = True
    view.startup_complete = True
    assert view.current_screen != "settings"
    asyncio.run(view._initialize_notifications())
    panel = view.notification_settings
    assert panel is not None
    try:
        assert seen == ["storage_dir", "status", "apps"]
        assert panel.apps_loaded and [app.id for app in panel.apps] == ["bank.app"]
        assert panel.access_loaded
    finally:
        assert view.notification_store is not None
        view.notification_store.close()


def test_inbox_refreshes_access_and_app_names_without_checking_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    monkeypatch.setattr(finance_ui.time, "time", lambda: 101)
    status: list[object] = [{"ok": True, "value": {"access": False, "connected": False}}]
    apps: list[object] = [[{"id": "bank.app", "name": "Example Bank"}]]
    native = MagicMock()

    async def call(method: str, **_arguments: object) -> object:
        if method == "storage_dir":
            return {"ok": True, "value": str(tmp_path)}
        if method == "status":
            return status[0]
        if method == "apps":
            return {"ok": True, "value": apps[0]}
        raise AssertionError(f"Unexpected bridge call: {method}")

    native.call = AsyncMock(side_effect=call)
    monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
    view = FinanceView()
    view.notification_supported = True
    view.notification_opted_in = True
    view.startup_complete = True
    asyncio.run(view._initialize_notifications())
    store = view.notification_store
    inbox = view.notification_inbox
    panel = view.notification_settings
    assert store is not None and inbox is not None and panel is not None
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        view._navigate("transactions")
        page.run_task.reset_mock()
        view._open_notification_inbox(MagicMock())
        assert page.run_task.call_args_list == [
            mock_call(view._scroll_to_top),
            mock_call(inbox.processed.settle),
            mock_call(view._refresh_notification_ai),
            mock_call(panel.load_status),
        ]

        def notices() -> list[str]:
            return [
                control.data
                for control in inbox.content.controls
                if isinstance(control, ft.Container) and isinstance(control.data, str)
            ]

        def source() -> str | None:
            """The app name heading the first card."""
            card = next(
                control
                for control in inbox.content.controls
                if isinstance(control, ft.Container) and isinstance(control.data, QueueItem)
            )
            assert isinstance(card.content, ft.Column)
            header = card.content.controls[0]
            assert isinstance(header, ft.Container) and isinstance(header.content, ft.Row)
            name = header.content.controls[1]
            assert isinstance(name, ft.Text)
            return name.value

        inbox.render()
        assert notices() == ["notification_settings_access_required"]
        assert source() == "Example Bank"
        asyncio.run(panel.load())
        assert notices() == ["notification_settings_access_required"]
        assert source() == "Example Bank"
        store.set_mode("off")
        inbox.render()
        assert notices() == ["notification_inbox_setup"]
        store.set_mode("manual")

        status[0] = {"ok": True, "value": {"access": True, "connected": False}}
        page.run_task.reset_mock()
        view._notification_lifecycle_changed(MagicMock(state=ft.AppLifecycleState.RESUME))
        assert page.run_task.call_args_list == [
            mock_call(view._refresh_notification_ai),
            mock_call(panel.load_status),
        ]
        asyncio.run(panel.load())
        assert notices() == ["notification_settings_disconnected"]

        status[0] = {"ok": False, "error": "listener_unavailable"}
        asyncio.run(panel.load())
        assert notices() == ["notification_settings_bridge_error"]
        status[0] = {"ok": True, "value": {"access": True, "connected": True}}
        apps[0] = []
        asyncio.run(panel.load())
        assert notices() == []
        assert source() == "bank.app"
        assert view._back()
        page.run_task.reset_mock()
        assert view._forward()
        assert page.run_task.call_args_list == [
            mock_call(view._scroll_to_top),
            mock_call(panel.load_status),
        ]
        assert all(call.args[0] != "active" for call in native.call.await_args_list)
    finally:
        store.close()


def test_notification_retention_pruned_on_startup_and_resume_without_reading_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    clock = [100]
    monkeypatch.setattr(finance_ui.time, "time", lambda: clock[0])
    native = MagicMock()
    native.call = AsyncMock(return_value={"ok": True, "value": str(tmp_path)})
    monkeypatch.setattr(finance_ui, "NotificationBridge", lambda: native)
    store = NotificationStore(tmp_path / "notification-import.sqlite")
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        IncomingNotification("bank.app", "old", 100, "v1", "Bank", "Paid"),
        now=100,
        source="manual",
        evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
    )
    store.close()

    clock[0] += 31 * 86400
    view = FinanceView()
    view.notification_supported = True
    view.notification_opted_in = True
    view.startup_complete = True
    asyncio.run(view._initialize_notifications())
    store = view.notification_store
    assert store is not None
    assert store.count(("pending",)) == 0
    assert store.expired_count() == 1
    store.intake(
        IncomingNotification("bank.app", "new", clock[0], "v1", "Bank", "Paid"),
        now=clock[0],
        source="manual",
        evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
    )
    view._notification_changed()
    assert view.notification_banner.visible
    clock[0] += 31 * 86400
    view.current_screen = "settings"
    view._notification_lifecycle_changed(MagicMock(state=ft.AppLifecycleState.RESUME))
    assert store.count(("pending",)) == 0
    assert store.expired_count() == 2
    assert not view.notification_banner.visible
    assert view.notification_settings is not None
    resumed = [
        mock_call(view._refresh_notification_ai),
        mock_call(view.notification_settings.load),
    ]
    assert page.run_task.call_args_list == resumed
    clock[0] -= 1
    error = MagicMock()
    monkeypatch.setattr(view, "_error", error)
    view._notification_lifecycle_changed(MagicMock(state=ft.AppLifecycleState.RESUME))
    assert isinstance(error.call_args.args[0], NotificationStoreError)
    assert error.call_args.kwargs == {"notify": True}
    error.reset_mock()
    monkeypatch.setattr(store, "prune", MagicMock(side_effect=sqlite3.OperationalError("failed")))
    view._notification_lifecycle_changed(MagicMock(state=ft.AppLifecycleState.RESUME))
    assert isinstance(error.call_args.args[0], NotificationStoreError)
    assert error.call_args.kwargs == {"notify": True}
    # A failed resume starts nothing more.
    assert page.run_task.call_args_list == resumed
    # Setup also reads access and the source apps, so the inbox opens complete.
    assert [call.args[0] for call in native.call.await_args_list] == ["storage_dir", "status"]
    store.close()


def test_notification_ai_checks_model_and_opens_consent_without_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    settings = MagicMock(spec=AISettings)
    model = Model(Provider.OPENAI, "gpt-5.4-mini")
    settings.resolve = AsyncMock(return_value=(model, "test-key"))
    view._ai_settings = settings
    view.preferences = MagicMock()
    bridge = MagicMock()
    bridge.active = AsyncMock(
        return_value=(IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),)
    )
    panel = MagicMock()
    panel.bridge = bridge
    view.notification_settings = panel
    consent = MagicMock()
    monkeypatch.setattr(finance_ui, "NotificationAIConsent", consent)
    callback = MagicMock()

    async def start() -> None:
        await view._notification_ai_starter("bank.app")("Bank", "Paid", callback)

    asyncio.run(start())
    settings.resolve.assert_awaited_once_with(Capability.NOTIFICATION_RULE)
    consent.assert_called_once()
    assert consent.call_args.kwargs["body"] == "Paid"
    assert consent.call_args.kwargs["on_draft"] is callback
    assert consent.call_args.kwargs["samples"] == bridge.active.return_value
    bridge.active.assert_awaited_once_with(("bank.app",))
    consent.return_value.open.assert_called_once()
    callback.assert_not_called()

    settings.resolve.side_effect = AIError("ai_unconfigured")
    missing = MagicMock()
    monkeypatch.setattr(view, "_notification_ai_setup_dialog", missing)
    asyncio.run(start())
    missing.assert_called_once_with("ai_unconfigured")
    assert consent.call_count == 1


@pytest.mark.parametrize(
    ("platform", "web"),
    [
        (ft.PagePlatform.LINUX, False),
        (ft.PagePlatform.WINDOWS, False),
        (ft.PagePlatform.MACOS, False),
        (ft.PagePlatform.IOS, False),
        (ft.PagePlatform.ANDROID, True),
    ],
)
def test_notification_composition_never_initializes_on_unsupported_platform(
    platform: ft.PagePlatform, web: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web = platform, web
    page.width = 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    bridge = MagicMock()
    monkeypatch.setattr(finance_ui, "NotificationBridge", bridge)
    view = FinanceView()
    asyncio.run(view._initialize_notifications())
    bridge.assert_not_called()
    assert view.notification_inbox is None
    assert not view.notification_import_button.visible
    assert not view.notification_banner.visible


class FakeBridge:
    def __init__(self, response: object) -> None:
        self.response = response

    async def call(self, method: str, **arguments: object) -> object:
        assert method == "active"
        assert arguments == {"apps": ["bank.app"]}
        return self.response


def test_monitoring_mode_changes_take_effect_before_native_calls(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    bridge = MagicMock(spec=AndroidNotifications)
    observed: list[str] = []

    async def enable() -> None:
        observed.append(store.mode())

    async def disable() -> None:
        observed.append(store.mode())
        raise NotificationBridgeError("listener_unavailable")

    bridge.enable = AsyncMock(side_effect=enable)
    bridge.disable = AsyncMock(side_effect=disable)
    try:
        asyncio.run(set_manual_monitoring(bridge, store, enabled=True))
        with pytest.raises(NotificationBridgeError, match="listener_unavailable"):
            asyncio.run(set_manual_monitoring(bridge, store, enabled=False))
        assert observed == ["manual", "off"]
        assert store.mode() == "off"
    finally:
        store.close()


def test_requesting_access_does_not_change_capture_mode(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    bridge = MagicMock(spec=AndroidNotifications)
    try:
        asyncio.run(open_notification_access_settings(bridge))
        bridge.enable.assert_awaited_once()
        bridge.open_settings.assert_awaited_once()
        assert store.mode() == "off"
    finally:
        store.close()


def test_off_mode_never_accesses_native_notifications(tmp_path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        with pytest.raises(ValueError, match="Enable"):
            asyncio.run(
                check_notifications(
                    AndroidNotifications(FakeBridge(None)),
                    store,
                    Ledger(),
                    now=1_800_000_010,
                    today=date(2026, 11, 23),
                )
            )
    finally:
        store.close()


def test_manual_check_creates_review_draft_and_rechecks_do_not_duplicate(tmp_path) -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(Account("Assets:Bank", "Bank", ("EUR",), opened),),
        categories=(Category("Expenses:Food", "Food", opened),),
    )
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule(
                "Purchase",
                "bank.app",
                "suggest",
                body=Pattern.parse("Paid {amount} {currency}. Fee {fee} {fee_currency}"),
                mapping=TransactionMapping(
                    kind=Value("expense"),
                    amount=Value("amount", captured=True),
                    currency=Value("currency", captured=True),
                    fee=Value("fee", captured=True),
                    fee_currency=Value("fee_currency", captured=True),
                    fee_mode=Value("added"),
                    account=Value("Assets:Bank"),
                    category=Value("Expenses:Food"),
                    date=Value("2026-11-20"),
                ),
            ),
        )
        bridge = AndroidNotifications(
            FakeBridge(
                {
                    "ok": True,
                    "value": {
                        "notifications": [
                            {
                                "app_id": "bank.app",
                                "key": "key",
                                "posted": 1_800_000_000,
                                "posted_millis": 1_800_000_000_000,
                                "version": "a" * 64,
                                "title": "Bank",
                                "body": "Paid 5 EUR. Fee 1 EUR",
                            }
                        ],
                        "skipped": [],
                        "shown": [
                            {
                                "app_id": "bank.app",
                                "key": "key",
                                "posted_millis": 1_800_000_000_000,
                            }
                        ],
                    },
                }
            )
        )
        result = asyncio.run(
            check_notifications(bridge, store, ledger, now=1_800_000_010, today=date(2026, 11, 23))
        )
        assert result.recorded == 1
        item = store.items(("pending",))[0]
        assert item.draft is not None
        assert item.draft["amount"] == "5" and item.draft["fee"] == "1"
        assert item.draft["fee_currency"] == "EUR" and item.draft["fee_mode"] == "added"
        assert item.draft["errors"] == []
        decoded = read_review_draft(item)
        assert decoded.amount == Decimal("5") and decoded.fee == Decimal("1")
        assert decoded.date == date(2026, 11, 20)
        with pytest.raises(NotificationStoreError, match="invalid"):
            read_review_draft(replace(item, draft={**item.draft, "amount": "NaN"}))
        assert not ledger.transactions
        repeated = asyncio.run(
            check_notifications(bridge, store, ledger, now=1_800_000_011, today=date(2026, 11, 23))
        )
        assert repeated.duplicates == 1
        assert len(store.items(("pending",))) == 1
    finally:
        store.close()


def test_matching_rule_lookup_uses_priority_and_refuses_changed_sources(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        first = Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid {amount}"))
        store.save_rule("first", first)
        store.save_rule("second", first)
        source = IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5")
        store.intake(
            source,
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Purchase", {"amount": "5"}),
        )
        item = store.items(("pending",))[0]
        assert matching_rule_id(store, item) == "first"
        store.reorder_rules("bank.app", ("second", "first"))
        assert matching_rule_id(store, item) is None
        store.reorder_rules("bank.app", ("first", "second"))
        assert matching_rule_id(store, item) == "first"
        store.intake(
            replace(source, version="v2", body="Paid 7"),
            now=102,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Purchase", {"amount": "7"}),
        )
        assert matching_rule_id(store, item) is None
    finally:
        store.close()


def test_background_event_is_only_evaluated_when_enabled_and_selected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        item = IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule(
                "Purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount} {currency}"),
                mapping=TransactionMapping(
                    kind=Value("expense"),
                    amount=Value("amount", captured=True),
                    currency=Value("currency", captured=True),
                ),
            ),
        )
        rules = MagicMock(wraps=store.rules)
        monkeypatch.setattr(store, "rules", rules)
        kwargs = {"now": 101, "today": date(2026, 11, 23)}
        assert capture_background_notification(store, item, **kwargs) == "off"
        store.set_mode("manual")
        assert capture_background_notification(store, item, **kwargs) == "off"
        store.set_mode("background")
        unselected = replace(item, app_id="other.app")
        assert capture_background_notification(store, unselected, **kwargs) == "unselected"
        assert store.items(("pending", "unmatched", "ignored")) == ()
        rules.assert_not_called()
        assert capture_background_notification(store, item, **kwargs) == "recorded"
        pending = store.items(("pending",))
        assert len(pending) == 1
        assert pending[0].journal_id is None
        assert pending[0].draft is not None and pending[0].draft["amount"] == "5"
        assert capture_background_notification(store, item, **kwargs) == "duplicate"
        rules.assert_called_once_with("bank.app")
    finally:
        store.close()


def test_android_journal_identity_is_stable_and_bound_to_folder_and_filename() -> None:
    bridge = MagicMock(spec=FinanceSaf)
    one = Journal(AndroidFolder(bridge, "content://provider/tree/one", FILENAME))
    same = Journal(AndroidFolder(bridge, "content://provider/tree/one", FILENAME))
    other = Journal(AndroidFolder(bridge, "content://provider/tree/two", FILENAME))
    assert journal_identity(one) == journal_identity(same)
    assert journal_identity(one) != journal_identity(other)
    assert len(journal_identity(one)) == 64


@pytest.mark.parametrize("saved", [False, True])
def test_uncertain_save_requires_same_unchanged_reviewed_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, saved: bool
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    journal = Journal(AndroidFolder(MagicMock(spec=FinanceSaf), "content://tree/one", FILENAME))
    other = Journal(AndroidFolder(MagicMock(spec=FinanceSaf), "content://tree/two", FILENAME))
    for candidate in (journal, other):
        candidate.ready = True
        candidate.storage.loaded = True
        candidate.files = JournalText.single("reviewed journal")
        candidate.storage.draft = candidate.source
    poll = AsyncMock(return_value=True)
    monkeypatch.setattr(journal, "poll", poll)
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        item = store.items(("pending",))[0]
        item = store.begin_review(
            item.id, item.review_snapshot, journal_id=journal_identity(journal)
        )
        store.begin_import(
            item.id, journal_id=journal_identity(journal), snapshot=item.review_snapshot
        )
        item = store.items(("saving",))[0]
        source_hash = hashlib.sha256(journal.source.encode()).hexdigest()
        with pytest.raises(NotificationJournalMismatch):
            asyncio.run(
                resolve_reviewed_import(store, item, other, source_hash=source_hash, saved=True)
            )
        with pytest.raises(NotificationStoreError, match="Journal changed"):
            asyncio.run(
                resolve_reviewed_import(store, item, journal, source_hash=source_hash, saved=True)
            )
        assert len(store.items(("saving",))) == 1
        poll.return_value = False
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v2", "Bank", "Updated"),
            now=102,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        with pytest.raises(NotificationStoreError, match="Notification changed"):
            asyncio.run(
                resolve_reviewed_import(store, item, journal, source_hash=source_hash, saved=saved)
            )
        item = store.items(("saving",))[0]
        asyncio.run(
            resolve_reviewed_import(store, item, journal, source_hash=source_hash, saved=saved)
        )
        assert len(store.items(("imported" if saved else "pending",))) == 1
        assert store.items(("pending" if saved else "imported",)) == ()
    finally:
        store.close()


def test_rule_preview_reports_winner_and_requires_fresh_explicit_application(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule(
            "first", Rule("First", "bank.app", "ignore", body=Pattern.parse("Paid {amount} EUR"))
        )
        store.save_rule(
            "second", Rule("Second", "bank.app", "ignore", body=Pattern.parse("{message}"))
        )
        item = store.items(("unmatched",))[0]
        preview = preview_re_evaluation(store, item, None, today=date(2026, 11, 23))
        assert preview.evaluation == Evaluation("ignored", "First")
        assert preview.captures == {"amount": "5"}
        assert store.items(("unmatched",))[0].id == item.id
        store.reorder_rules("bank.app", ("second", "first"))
        with pytest.raises(NotificationStoreError, match="changed"):
            store.apply_evaluation(item.id, preview.snapshot, preview.evaluation)
        refreshed = store.items(("unmatched",))[0]
        preview = preview_re_evaluation(store, refreshed, None, today=date(2026, 11, 23))
        assert preview.evaluation.rule_name == "Second"
        store.apply_evaluation(item.id, preview.snapshot, preview.evaluation)
        assert store.items(("ignored",))[0].rule_name == "Second"
    finally:
        store.close()


def test_recent_rule_preview_and_batch_are_explicit_and_atomic(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        for key in ("first", "second"):
            store.intake(
                IncomingNotification("bank.app", key, 100, "v1", "Bank", "Paid 5 EUR"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("unmatched"),
            )
        store.save_rule(
            "ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid {amount} EUR"))
        )
        previews = preview_recent_re_evaluation(store, None, now=101, today=date(2026, 11, 23))
        assert len(previews) == 2
        assert store.count(("unmatched",)) == 2
        batch = tuple(
            (entry.item.id, entry.preview.snapshot, entry.preview.evaluation) for entry in previews
        )
        store.set_app_selected("bank.app", False)
        store.set_app_selected("bank.app", True)
        with pytest.raises(NotificationStoreError):
            store.apply_recent_evaluations(batch, now=101)
        assert store.count(("cleared",)) == 2
        assert store.count(("ignored",)) == 0
    finally:
        store.close()


def test_recent_batch_rolls_back_if_a_later_preview_is_stale(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        for app_id in ("a.app", "b.app"):
            store.set_app_selected(app_id, True)
            store.intake(
                IncomingNotification(app_id, "key", 100, "v1", "Bank", "Paid"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("unmatched"),
            )
            store.save_rule(app_id, Rule("Ignore", app_id, "ignore", body=Pattern("Paid")))
        previews = preview_recent_re_evaluation(store, None, now=101, today=date(2026, 11, 23))
        batch = tuple(
            (entry.item.id, entry.preview.snapshot, entry.preview.evaluation) for entry in previews
        )
        stale = previews[-1].item.app_id
        store.save_rule("new", Rule("New", stale, "ignore", body=Pattern("Paid")))
        with pytest.raises(NotificationStoreError, match="changed"):
            store.apply_recent_evaluations(batch, now=101)
        assert store.count(("unmatched",)) == 2
        assert store.count(("ignored",)) == 0
        previews = preview_recent_re_evaluation(store, None, now=101, today=date(2026, 11, 23))
        batch = tuple(
            (entry.item.id, entry.preview.snapshot, entry.preview.evaluation) for entry in previews
        )
        store.apply_recent_evaluations(batch, now=101)
        assert store.count(("ignored",)) == 2
    finally:
        store.close()


def test_recent_preview_excludes_old_and_possible_duplicate_samples(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "old", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.reset_history(101)
        # The second recovery under one key is the one that stays a possible duplicate.
        for key, posted in (("seen", 99), ("uncertain", 98), ("uncertain", 100)):
            recover_old_notification(
                store,
                IncomingNotification("bank.app", key, posted, "v1", "Bank", "Paid"),
                None,
                now=102,
                today=date(2026, 11, 23),
            )
        for item in store.items(("unmatched",)):
            store.skip(item.id)
        store.intake(
            IncomingNotification("bank.app", "recent", 103, "v1", "Bank", "Paid"),
            now=103,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid")))
        previews = preview_recent_re_evaluation(store, None, now=103, today=date(2026, 11, 23))
        assert [entry.item.key for entry in previews] == ["recent"]
        # A reused key with new text is a new sample, which rules can still re-sort.
        store.intake(
            IncomingNotification("bank.app", "recent", 104, "v2", "Bank", "Paid again"),
            now=103,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule("all", Rule("All", "bank.app", "ignore", body=Pattern.parse("{text}")))
        assert [
            (entry.item.body, entry.item.origin)
            for entry in preview_recent_re_evaluation(
                store, None, now=103, today=date(2026, 11, 23)
            )
        ] == [("Paid again", "reposted"), ("Paid", None)]
        with pytest.raises(NotificationStoreError, match="clock moved backwards"):
            preview_recent_re_evaluation(store, None, now=102, today=date(2026, 11, 23))
        assert (
            preview_recent_re_evaluation(store, None, now=103 + 7 * 86400, today=date(2026, 11, 23))
            == ()
        )
        assert store.count(("uncertain",)) == 1
    finally:
        store.close()


def test_rule_draft_preview_reports_higher_priority_and_does_not_save(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "declined",
            Rule("Declined", "bank.app", "ignore", body=Pattern.parse("Paid {amount} EUR")),
        )
        proposed = Rule(
            "Purchase",
            "bank.app",
            "suggest",
            body=Pattern.parse("Paid {amount} EUR"),
            enabled=False,
            mapping=TransactionMapping(amount=Value("amount", captured=True)),
        )
        preview = try_rule(
            store,
            "purchase",
            proposed,
            1,
            title=None,
            body="Paid 5 EUR",
            ledger=None,
            today=date(2026, 11, 23),
        )
        assert preview.proposed_matched
        assert preview.winning_rule_id == "declined"
        assert preview.evaluation.outcome == "ignored"
        first = try_rule(
            store,
            "purchase",
            proposed,
            0,
            title=None,
            body="Paid 5 EUR",
            ledger=None,
            today=date(2026, 11, 23),
        )
        assert first.winning_rule_id == "purchase"
        assert first.evaluation.outcome == "pending"
        assert first.captures == {"amount": "5"}
        assert first.evaluation.draft is not None
        assert first.evaluation.draft["amount"] == "5"
        assert [entry.id for entry in store.rules("bank.app")] == ["declined"]
        assert store.items(("pending", "ignored", "unmatched")) == ()
        with pytest.raises(NotificationStoreError, match="position"):
            try_rule(
                store, "purchase", proposed, 2, title=None, body=None, ledger=None, today=EPOCH
            )
        incomplete = replace(
            proposed, mapping=TransactionMapping(amount=Value("missing", captured=True))
        )
        result = try_rule(
            store,
            "purchase",
            incomplete,
            0,
            title=None,
            body="Paid 5 EUR",
            ledger=None,
            today=EPOCH,
        )
        assert result.evaluation.draft is not None
        errors = result.evaluation.draft["errors"]
        assert isinstance(errors, (list, tuple))
        assert ("amount", "Mapped value is missing.") in errors
    finally:
        store.close()


def test_notification_editor_preserves_edits_and_saves_only_after_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            store.set_mode("manual")
            store.set_app_selected("bank.app", True)
            store.save_rule(
                "purchase",
                Rule(
                    "Purchase",
                    "bank.app",
                    "suggest",
                    body=Pattern.parse("Paid {amount} {currency}. Fee {fee} {fee_currency}"),
                    mapping=TransactionMapping(
                        kind=Value("expense"),
                        amount=Value("amount", captured=True),
                        currency=Value("currency", captured=True),
                        fee=Value("fee", captured=True),
                        fee_currency=Value("fee_currency", captured=True),
                        fee_mode=Value("added"),
                        account=Value("Assets:Cash"),
                        category=Value("Expenses:Food"),
                        date=Value("2026-11-20"),
                        time=Value("12:30"),
                    ),
                ),
            )
            bridge = AndroidNotifications(
                FakeBridge(
                    {
                        "ok": True,
                        "value": {
                            "notifications": [
                                {
                                    "app_id": "bank.app",
                                    "key": "key",
                                    "posted": 1_800_000_000,
                                    "posted_millis": 1_800_000_000_000,
                                    "version": "a" * 64,
                                    "title": "Bank\n\n",
                                    "body": "Paid 5 EUR.\n\nFee 1 EUR",
                                }
                            ],
                            "skipped": [],
                            "shown": [
                                {
                                    "app_id": "bank.app",
                                    "key": "key",
                                    "posted_millis": 1_800_000_000_000,
                                }
                            ],
                        },
                    }
                )
            )
            await check_notifications(
                bridge, store, journal.ledger, now=1_800_000_010, today=date(2026, 11, 23)
            )
            item = store.items(("pending",))[0]
            monkeypatch.setattr(notification_import, "journal_identity", lambda _: "a" * 64)
            monkeypatch.setattr(finance_ui, "journal_identity", lambda _: "a" * 64)
            _bind(store, item.id)
            review = NotificationReview(store, store.items(("pending",))[0])
            page = MagicMock(spec=ft.Page)
            page.platform = ft.PagePlatform.ANDROID
            page.web = False
            page.width = 390
            monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
            view = FinanceView()
            view.journal = journal
            view._refresh()
            view._transaction_dialog(journal, review=review)
            dialog = page.show_dialog.call_args.args[0]
            form = transaction_form(dialog)
            assert form.sign.selected == {"-"}
            assert form.account.value == "Assets:Cash"
            assert form.category.value == "Expenses:Food"
            assert form.amount.value == "5"
            assert form.fee_enabled.value and form.fee.value == "1"
            assert form.when.occurred.value == date_input(date(2026, 11, 20), "en")
            assert form.when.clock.value == "12:30"
            assert len(journal.ledger.transactions) == 1
            form.description.value = "Edited while reviewing"
            form.amount.value = "6"
            dialog.open = True
            page._dialogs = MagicMock(controls=[dialog])
            event = MagicMock()
            event.control.confirm_pop = AsyncMock()
            await view._system_back(event)
            event.control.confirm_pop.assert_awaited_once_with(False)
            view._transaction_dialog(journal, review=review)
            dialog = page.show_dialog.call_args.args[0]
            form = transaction_form(dialog)
            assert form.description.value == "Edited while reviewing"
            assert form.amount.value == "6"
            form.fee_enabled.value = True
            form.fee.value = "2"
            editors: list[finance_ui.NotificationRuleEditor] = []
            previews: list[finance_ui.NotificationRuleApplication] = []
            monkeypatch.setattr(
                finance_ui.NotificationRuleEditor, "open", lambda editor: editors.append(editor)
            )
            monkeypatch.setattr(
                finance_ui.NotificationRuleApplication,
                "open",
                lambda preview: previews.append(preview),
            )
            assert isinstance(dialog.content, PopupMenuBackScope)
            assert isinstance(dialog.content.content, ft.Column)
            source_tile = next(
                control
                for control in dialog.content.content.controls
                if isinstance(control, ft.ExpansionTile)
                and control.title == view.tr("notification_source")
            )
            assert source_tile.controls is not None
            source_texts = [
                control.value
                for control in source_tile.controls
                if isinstance(control, ft.Text) and isinstance(control.value, str)
            ]
            assert "Bank" in source_texts
            assert "Paid 5 EUR.\nFee 1 EUR" in source_texts
            assert all("\n\n" not in value for value in source_texts)
            source_actions = source_tile.controls[-1]
            assert isinstance(source_actions, ft.Row)

            def source_button(label: str) -> ft.TextButton:
                return next(
                    control
                    for control in source_actions.controls
                    if isinstance(control, ft.TextButton) and control.content == view.tr(label)
                )

            draft_button = source_button("notification_ai_title")
            setup_button = source_button("notification_rule_ai_setup_title")
            assert not draft_button.visible and setup_button.visible

            async def configure(refresh) -> None:
                view.notification_ai_ready = True
                refresh()

            with monkeypatch.context() as patch:
                open_settings = AsyncMock(side_effect=configure)
                starter = MagicMock()
                patch.setattr(view, "_open_notification_ai_settings", open_settings)
                patch.setattr(view, "_notification_ai_starter", starter)
                await click_async(setup_button)
                open_settings.assert_awaited_once()
                starter.assert_not_called()
            assert draft_button.visible and not setup_button.visible
            assert form.description.value == "Edited while reviewing"
            view.notification_ai_ready = False
            edit_button = next(
                control
                for control in source_actions.controls
                if isinstance(control, ft.TextButton)
                and control.content == view.tr("notification_edit_matching_rule")
            )
            click(edit_button)
            assert editors[-1].rule_id == "purchase"
            assert editors[-1].name.value == "Purchase"
            editors.clear()
            original_rule = store.rules("bank.app")[0].rule
            store.save_rule("purchase", replace(original_rule, name="Changed elsewhere"))
            with monkeypatch.context() as patch:
                report_error = MagicMock()
                patch.setattr(view, "_error", report_error)
                click(edit_button)
                assert not editors
                assert isinstance(report_error.call_args.args[0], NotificationStoreError)
            store.save_rule("purchase", original_rule)
            rule_button = source_actions.controls[0]
            assert isinstance(rule_button, ft.TextButton)
            click(rule_button)
            editor = editors[0]
            editor.name.value = "Revised purchase"
            editor.body_pattern.value = "Paid {amount} {currency}"
            editor.priority.value = "1"
            editor.enabled.value = True
            for field, mode, value in (
                ("kind", "fixed", "expense"),
                ("amount", "fixed", "9"),
                ("currency", "fixed", "EUR"),
                ("account", "fixed", "Assets:Cash"),
                ("category", "fixed", "Expenses:Food"),
                ("description", "fixed", "From revised rule"),
                ("date", "fixed", "2026-11-20"),
                ("time", "fixed", "12:30"),
            ):
                editor.mappings[field][0].value = mode
                editor.mappings[field][1].value = value
            saved_rule = editor.save_rule()
            assert editor.on_saved is not None
            editor.on_saved(saved_rule)
            assert len(previews) == 1
            assert form.amount.value == "6"
            assert form.description.value == "Edited while reviewing"
            await previews[0]._apply(MagicMock())
            assert form.amount.value == "9"
            assert form.description.value == "From revised rule"
            assert form.fee_enabled.value and form.fee.value == "2"
            assert len(journal.ledger.transactions) == 1
            form.fee_enabled.value = False
            form.fee.value = "0"
            form.amount.value = "6"
            form.description.value = "Edited while reviewing"
            currency = next(
                control
                for control in map(field_of, dialog.content.content.controls)
                if control.data == "notification_currency"
            )
            assert isinstance(currency, ft.TextField)
            currency.value = "USD"
            await click_async(dialog.actions[-1])
            assert len(store.items(("pending",))) == 1
            assert len(journal.ledger.transactions) == 1
            currency.value = "EUR"
            form.sign.selected = set()
            await click_async(dialog.actions[-1])
            assert len(journal.ledger.transactions) == 1
            form.sign.selected = {"-"}
            change(form.sign)
            form.amount.value = "invalid"
            await click_async(dialog.actions[-1])
            assert len(store.items(("pending",))) == 1
            assert len(journal.ledger.transactions) == 1
            form.amount.value = "6"
            await click_async(dialog.actions[-1])
            assert len(store.items(("imported",))) == 1
            assert len(journal.ledger.transactions) == 2
            assert journal.ledger.transactions[-1].narration == "Edited while reviewing"

            source = IncomingNotification(
                "bank.app", "second", 1_800_000_000, "v1", "Bank", "Paid 5 EUR"
            )
            assert item.draft is not None
            store.intake(
                source,
                now=1_800_000_011,
                source="manual",
                evaluate=lambda _: Evaluation("pending", "Purchase", item.draft),
            )
            second = store.items(("pending",))[0]
            _bind(store, second.id)
            second_review = NotificationReview(store, store.items(("pending",))[0])
            view._transaction_dialog(journal, review=second_review)
            dialog = page.show_dialog.call_args.args[0]
            changed = replace(source, version="v2", body="Paid 7 EUR")
            assert (
                store.intake(
                    changed,
                    now=1_800_000_012,
                    source="manual",
                    evaluate=lambda _: Evaluation("pending", "Purchase", item.draft),
                )
                == "changed"
            )
            await click_async(dialog.actions[-1])
            assert journal.ready
            assert len(journal.ledger.transactions) == 2
            assert store.items(("pending",))[0].changed
            assert view.message_key == "notification_state_error"
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["success", "validation", "uncertain"])
def test_reviewed_save_reserves_and_resolves_only_verified_journal_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    async def scenario() -> None:
        folder = DesktopFolder(str(tmp_path), FILENAME)
        journal = Journal(folder, today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            store.set_mode("manual")
            store.set_app_selected("bank.app", True)
            store.intake(
                IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("pending", "Purchase", {"amount": "5"}),
            )
            item_id = store.items(("pending",))[0].id
            monkeypatch.setattr(notification_import, "journal_identity", lambda _: "a" * 64)
            _bind(store, item_id)
            snapshot = store.items(("pending",))[0].review_snapshot
            original_write = folder.write

            async def fail_after_write(data: bytes, *, expected_hash: str | None) -> None:
                await original_write(data, expected_hash=expected_hash)
                raise WriteError("uncertain", committed=True)

            if outcome == "uncertain":
                monkeypatch.setattr(folder, "write", fail_after_write)

            async def save() -> str | None:
                return await journal.add_expense(
                    "Assets:Cash",
                    "Expenses:Food",
                    "invalid" if outcome == "validation" else "5",
                    "Shop",
                    "2026-11-20",
                )

            if outcome == "success":
                await save_reviewed_notification(store, item_id, journal, save, snapshot=snapshot)
                assert len(store.items(("imported",))) == 1
                assert len(journal.ledger.transactions) == 2
            else:
                error = LedgerError if outcome == "validation" else WriteError
                with pytest.raises(error):
                    await save_reviewed_notification(
                        store, item_id, journal, save, snapshot=snapshot
                    )
                if outcome == "validation":
                    assert len(store.items(("pending",))) == 1
                else:
                    assert len(store.items(("saving",))) == 1
                    reloaded = Journal(DesktopFolder(str(tmp_path), FILENAME))
                    await reloaded.load()
                    assert len(reloaded.ledger.transactions) == 2
                    with pytest.raises(NotificationStoreError):
                        await save_reviewed_notification(
                            store, item_id, reloaded, save, snapshot=snapshot
                        )
        finally:
            store.close()

    asyncio.run(scenario())


def test_check_processes_the_rest_and_counts_skipped_oversized_notifications(
    tmp_path: Path,
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        bridge = MagicMock()
        bridge.read = AsyncMock(
            return_value=NotificationReading(
                (IncomingNotification("bank.app", "small", 100, "v1", "Bank", "Paid 5 EUR"),),
                skipped=2,
            )
        )

        result = asyncio.run(
            check_notifications(bridge, store, None, now=101, today=date(2026, 11, 23))
        )

        assert result.skipped == 2 and result.recorded == 1
        assert [item.key for item in store.items(("unmatched",))] == ["small"]
    finally:
        store.close()


def test_check_skips_notifications_without_text(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        bridge = MagicMock()
        bridge.read = AsyncMock(
            return_value=NotificationReading(
                (IncomingNotification("bank.app", "bundle", 100, "v1", None, None),)
            )
        )

        result = asyncio.run(
            check_notifications(bridge, store, None, now=101, today=date(2026, 11, 23))
        )

        assert result.excluded == 1 and result.recorded == 0
        assert store.items(("pending", "unmatched", "ignored", "uncertain")) == ()
    finally:
        store.close()


def _save_review_rule(store: NotificationStore, *, name: str = "Revised", **values: str) -> None:
    """Replace the only rule with one that suggests these fixed values."""
    mapping = TransactionMapping()
    for key, value in {"currency": "EUR", **values}.items():
        mapping = replace(mapping, **{key: Value(value)})
    store.save_rule(
        "purchase",
        Rule(
            name,
            "bank.app",
            "suggest",
            body=Pattern("Paid 5 EUR"),
            mapping=mapping,
        ),
    )


def _open_review(
    store: NotificationStore,
    journal: Journal,
    monkeypatch: pytest.MonkeyPatch,
    **changes: str | None,
) -> tuple[FinanceView, MagicMock, ft.AlertDialog, NotificationReview]:
    """Open the review of one suggested expense of 5 EUR; ``changes`` edit its rule."""
    store.set_mode("background")
    store.set_app_selected("bank.app", True)
    values: dict[str, str | None] = {
        "kind": "expense",
        "amount": "5",
        "account": "Assets:Cash",
        "category": "Expenses:Food",
        "date": "2026-11-20",
        "time": "12:30",
        **changes,
    }
    _save_review_rule(
        store, name="Purchase", **{key: value for key, value in values.items() if value}
    )
    capture_background_notification(
        store,
        IncomingNotification("bank.app", "key", 1_800_000_000, "v1", "Bank", "Paid 5 EUR"),
        now=1_800_000_010,
        today=date(2026, 11, 23),
    )
    monkeypatch.setattr(notification_import, "journal_identity", lambda _: "a" * 64)
    monkeypatch.setattr(finance_ui, "journal_identity", lambda _: "a" * 64)
    review = NotificationReview(store, store.items(("pending",))[0])
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal = journal
    view._refresh()
    view._transaction_dialog(journal, review=review)
    return view, page, page.show_dialog.call_args.args[0], review


def _capture_applications(
    monkeypatch: pytest.MonkeyPatch,
) -> list[finance_ui.NotificationRuleApplication]:
    previews: list[finance_ui.NotificationRuleApplication] = []
    monkeypatch.setattr(
        finance_ui.NotificationRuleApplication, "open", lambda preview: previews.append(preview)
    )
    return previews


def _apply_open_rule(
    view: FinanceView,
    dialog: ft.AlertDialog,
    monkeypatch: pytest.MonkeyPatch,
    saved: Rule | None = None,
) -> None:
    """Press the review's rule button and save the editor straight away."""

    def save_at_once(editor: finance_ui.NotificationRuleEditor) -> None:
        assert editor.on_saved is not None
        editor.on_saved(saved or MagicMock())

    monkeypatch.setattr(finance_ui.NotificationRuleEditor, "open", save_at_once)
    assert isinstance(dialog.content, PopupMenuBackScope)
    assert isinstance(dialog.content.content, ft.Column)
    tile = next(
        control
        for control in dialog.content.content.controls
        if isinstance(control, ft.ExpansionTile) and control.title == view.tr("notification_source")
    )
    assert tile.controls is not None and isinstance(tile.controls[-1], ft.Row)
    button = tile.controls[-1].controls[0]
    assert isinstance(button, ft.TextButton)
    click(button)


def test_review_names_a_rule_saved_switched_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, _page, dialog, _review = _open_review(store, journal, monkeypatch)
            previews = _capture_applications(monkeypatch)
            rule = replace(store.rules("bank.app")[0].rule, enabled=False)
            store.save_rule("purchase", rule)

            _apply_open_rule(view, dialog, monkeypatch, rule)

            texts = _dialog_texts(previews[0].form)
            assert view.tr("notification_rule_off_help", name="Purchase") in texts
            # Applying would remove the suggestion, so the choice stays.
            assert view.tr("notification_apply_removes_suggestion") in texts
            assert store.items(("pending",))
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("kind", "extra"), [("income", {}), ("transfer", {"destination": "Assets:Savings"})]
)
def test_rule_fee_survives_a_change_of_transaction_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, extra: dict[str, str]
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_account("Savings", "Savings", "EUR", "0", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, _page, dialog, _review = _open_review(store, journal, monkeypatch)
            form = transaction_form(dialog)
            form.fee_enabled.value = True
            form.fee.value = "2"
            previews = _capture_applications(monkeypatch)
            values = {
                "kind": kind,
                "amount": "5",
                "fee": "3",
                "account": "Assets:Cash",
                "date": "2026-11-20",
                "time": "12:30",
                **extra,
            }
            _save_review_rule(store, **values)
            _apply_open_rule(view, dialog, monkeypatch)
            assert f"{view.tr('transfer_fee')}: 2 → 3" in _dialog_texts(previews[0].form)

            await previews[0]._apply(MagicMock())

            assert form.sign.selected == ({"+"} if kind == "income" else {"transfer"})
            assert form.fee_enabled.value and form.fee.value == "3"
            # Every value the preview proposed is now in the form.
            _apply_open_rule(view, dialog, monkeypatch)
            assert view.tr("notification_apply_no_changes") in _dialog_texts(previews[1].form)
            # Switching back restores what the expense held.
            form.sign.selected = {"-"}
            change(form.sign)
            assert form.fee.value == "2" and form.category.value == "Expenses:Food"
        finally:
            store.close()

    asyncio.run(scenario())


def test_recent_outcome_changes_match_the_preview_and_reopen_nothing(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.set_app_selected("other.app", True)
        now = 20 * 24 * 60 * 60

        def record(key: str, evaluation: Evaluation, *, app: str = "bank.app") -> None:
            store.intake(
                IncomingNotification(app, key, now, "v1", "Bank", key),
                now=now,
                source="manual",
                evaluate=lambda _: evaluation,
            )

        record("suggest me", Evaluation("unmatched"))
        record("ignore me", Evaluation("unmatched"))
        record("renamed", Evaluation("ignored", "Old name"))
        record("orphan", Evaluation("ignored", "Deleted"))
        record("settled", Evaluation("unmatched"))
        record("unselected", Evaluation("unmatched"), app="other.app")
        pending = Evaluation("pending", draft={"amount": "5"})
        for key in ("pending", "saving", "imported", "skipped"):
            record(key, pending)
        ids = {item.key: item.id for item in store.items(("unmatched", "ignored", "pending"))}
        for key in ("saving", "imported"):
            store.begin_import(ids[key], journal_id="a" * 64)
        store.finish_import(ids["imported"], saved=True)
        store.skip(ids["skipped"])
        store.set_app_selected("other.app", False)
        for rule_id, name, action, text in (
            ("suggest", "Suggest", "suggest", "suggest me"),
            ("ignore", "Ignore", "ignore", "ignore me"),
            ("renamed", "New name", "ignore", "renamed"),
            ("closed", "Closed", "ignore", "pending"),
            ("saving", "Saving", "ignore", "saving"),
            ("imported", "Imported", "ignore", "imported"),
            ("skipped", "Skipped", "ignore", "skipped"),
        ):
            rule = Rule(name, "bank.app", "ignore", body=Pattern(text))
            if action == "suggest":
                rule = replace(rule, action="suggest", mapping=TransactionMapping())
            store.save_rule(rule_id, rule)
        marker = store.change_marker()

        changes = recent_outcome_changes(store, now=now)
        previews = preview_recent_re_evaluation(store, None, now=now, today=date(2026, 11, 23))

        keys = {identifier: key for key, identifier in ids.items()}
        assert {
            (keys[entry.item_id], entry.before, entry.outcome, entry.rule_name, entry.rule_only)
            for entry in changes
        } == {
            ("suggest me", "unmatched", "pending", "Suggest", False),
            ("ignore me", "unmatched", "ignored", "Ignore", False),
            ("renamed", "ignored", "ignored", "New name", True),
            ("orphan", "ignored", "unmatched", None, False),
        }
        assert [(entry.item_id, entry.outcome, entry.rule_name) for entry in changes] == [
            (entry.item.id, entry.preview.evaluation.outcome, entry.preview.evaluation.rule_name)
            for entry in previews
        ]
        assert store.change_marker() == marker
        assert recent_outcome_changes(store, now=now + 7 * 24 * 60 * 60) == ()
        # Expired and cleared samples stay closed too.
        store.prune(now + 31 * 24 * 60 * 60)
        assert store.count(("expired",)) == 1
        assert recent_outcome_changes(store, now=now + 31 * 24 * 60 * 60) == ()
        store.clear_captured()
        assert recent_outcome_changes(store, now=now + 31 * 24 * 60 * 60) == ()
    finally:
        store.close()


def _dialog_texts(control: ft.Control) -> list[str]:
    if isinstance(control, ft.Text):
        return [control.value or ""]
    if isinstance(control, ft.Container):
        return _dialog_texts(control.content) if control.content is not None else []
    if isinstance(control, ft.Column | ft.Row):
        return [text for child in control.controls for text in _dialog_texts(child)]
    return []


def _form_values(form: TransactionForm) -> dict[str, object]:
    return {
        "amount": form.amount.value,
        "account": form.account.value,
        "category": form.category.value,
        "description": form.description.value,
        "payee": form.payee.value,
        "date": form.when.occurred.value,
        "time": form.when.clock.value,
        "fee_enabled": form.fee_enabled.value,
        "fee": form.fee.value,
        "reference": form.reference.value,
    }


def test_reopened_review_keeps_its_linked_expense(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        await journal.add_expense(
            "Assets:Cash", "Expenses:Food", "8", "", "2026-11-10", "Lunch", "2026-11-10T12:00"
        )
        expense = next(t for t in journal.ledger.transactions if t.kind == "expense")
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, page, dialog, review = _open_review(store, journal, monkeypatch)
            form = transaction_form(dialog)
            form.choose("reimbursement")
            form.reference.value = expense.id
            change(form.reference)
            # Leaving Reimbursement hides the field but keeps the linked expense.
            form.choose("adjustment")
            page._dialogs = MagicMock(controls=[dialog])
            dialog.open = True
            event = MagicMock()
            event.control.confirm_pop = AsyncMock()
            await view._system_back(event)
            view._transaction_dialog(journal, review=review)
            form = transaction_form(page.show_dialog.call_args.args[0])
            assert form.reference.value == expense.id
            assert expense.id in {option.key for option in form.reference.options}
        finally:
            store.close()

    asyncio.run(scenario())


def test_rule_application_shows_old_and_new_values_and_applies_exactly_those(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        transactions = len(journal.ledger.transactions)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, page, dialog, review = _open_review(store, journal, monkeypatch)
            form = transaction_form(dialog)
            form.amount.value = "6"
            form.description.value = "Typed by hand"
            # Back and reopen: the earlier edits must still be told apart.
            page._dialogs = MagicMock(controls=[dialog])
            dialog.open = True
            event = MagicMock()
            event.control.confirm_pop = AsyncMock()
            await view._system_back(event)
            view._transaction_dialog(journal, review=review)
            dialog = page.show_dialog.call_args.args[0]
            form = transaction_form(dialog)
            assert form.amount.value == "6"
            previews = _capture_applications(monkeypatch)
            _save_review_rule(
                store,
                kind="expense",
                amount="9",
                account="Assets:Cash",
                category="Expenses:Food",
                description="From the rule",
                date="2026-11-21",
                time="12:30",
            )
            before = _form_values(form)
            _apply_open_rule(view, dialog, monkeypatch)

            texts = _dialog_texts(previews[0].form)
            changes = [text for text in texts if " → " in text]
            assert changes == [
                "Amount: 6 → 9",
                "Description: Typed by hand → From the rule",
                f"Date: {date_input(date(2026, 11, 20), 'en')} → "
                f"{date_input(date(2026, 11, 21), 'en')}",
            ]
            assert texts.count(view.tr("notification_apply_replaces_edit")) == 2
            assert (
                view.tr("notification_apply_edits_replaced", fields="Amount, Description") in texts
            )
            await previews[0]._cancel(MagicMock())
            assert _form_values(form) == before
            assert store.items(("pending",))[0].rule_name == "Purchase"

            await previews[0]._apply(MagicMock())

            assert _form_values(form) == before | {
                "amount": "9",
                "description": "From the rule",
                "date": date_input(date(2026, 11, 21), "en"),
            }
            assert len(journal.ledger.transactions) == transactions

            # The applied draft is the new baseline: nothing counts as edited.
            _save_review_rule(store, kind="expense", amount="11", account="Assets:Cash")
            _apply_open_rule(view, dialog, monkeypatch)
            texts = _dialog_texts(previews[1].form)
            assert "Amount: 9 → 11" in texts
            assert view.tr("notification_apply_replaces_edit") not in texts
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("changes", "focused"),
    [
        ({}, "amount"),
        ({"category": None}, "category"),
        ({"amount": None, "category": None}, "amount"),
        ({"account": None, "category": None}, "account"),
        ({"date": None}, "date"),
    ],
)
def test_review_starts_on_the_first_field_the_suggestion_still_lacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, str | None],
    focused: str,
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            _, _, dialog, _ = _open_review(store, journal, monkeypatch, **changes)
            form = transaction_form(dialog)
            fields = {
                "amount": form.amount,
                "account": form.account,
                "category": form.category,
                "date": form.when.occurred,
            }
            assert {name for name, field in fields.items() if field.autofocus} == {focused}
        finally:
            store.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("changes", "focused"),
    [
        ({"category": None}, "category"),
        ({"amount": None, "category": None}, "amount"),
        ({}, None),
    ],
)
def test_applying_a_rule_focuses_the_first_field_still_needed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, str | None],
    focused: str | None,
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, page, dialog, _ = _open_review(
                store, journal, monkeypatch, amount=None, category=None
            )
            form = transaction_form(dialog)
            previews = _capture_applications(monkeypatch)
            rule = {
                "kind": "expense",
                "amount": "9",
                "account": "Assets:Cash",
                "category": "Expenses:Food",
                "date": "2026-11-21",
                "time": "12:30",
                **changes,
            }
            _save_review_rule(store, **{key: value for key, value in rule.items() if value})
            _apply_open_rule(view, dialog, monkeypatch)
            page.run_task.reset_mock()

            await previews[0]._apply(MagicMock())

            fields = {"amount": form.amount, "category": form.category}
            if focused is None:
                page.run_task.assert_not_called()
            else:
                page.run_task.assert_called_once_with(fields[focused].focus)
        finally:
            store.close()

    asyncio.run(scenario())


def test_edits_to_values_a_rule_leaves_alone_stay_marked_for_a_later_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, _page, dialog, _review = _open_review(store, journal, monkeypatch)
            form = transaction_form(dialog)
            form.fee_enabled.value = True
            form.fee.value = "2"
            previews = _capture_applications(monkeypatch)
            values = {"kind": "expense", "amount": "5", "account": "Assets:Cash"}
            _save_review_rule(store, **values)
            _apply_open_rule(view, dialog, monkeypatch)
            assert not any("Commission" in text for text in _dialog_texts(previews[0].form))
            await previews[0]._apply(MagicMock())
            assert form.fee_enabled.value and form.fee.value == "2"

            _save_review_rule(store, fee="3", fee_mode="added", **values)
            _apply_open_rule(view, dialog, monkeypatch)

            texts = _dialog_texts(previews[1].form)
            assert f"{view.tr('transfer_fee')}: 2 → 3" in texts
            assert view.tr("notification_apply_replaces_edit") in texts
        finally:
            store.close()

    asyncio.run(scenario())


async def _split_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, store: NotificationStore, **changes: str | None
) -> tuple[FinanceView, ft.AlertDialog, NotificationReview, Journal]:
    """Open a review of a 5 EUR expense and split it between Food and Home."""
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
    await journal.load()
    await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
    await journal.create_category("Food", "Food", opened=EPOCH)
    await journal.create_category("Home", "Home", opened=EPOCH)
    await journal.create_category("Salary", "Salary", root="Income", opened=EPOCH)
    monkeypatch.setattr(ft.Dropdown, "focus", AsyncMock())
    view, _page, dialog, review = _open_review(store, journal, monkeypatch, **changes)
    form = transaction_form(dialog)
    await click_async(form.split_button)
    first, second = form.split_rows()
    second[0].value = "Expenses:Home"
    change(second[0])
    second[1].value = "2"
    change(second[1])
    assert first[1].value == "3"
    return view, dialog, review, journal


def test_a_rule_applied_to_a_split_review_keeps_the_lines_and_updates_the_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, dialog, _review, _ = await _split_review(tmp_path, monkeypatch, store, fee="1")
            form = transaction_form(dialog)
            assert form.amount.value == "6"
            previews = _capture_applications(monkeypatch)
            _save_review_rule(
                store,
                kind="expense",
                amount="9",
                fee="2",
                fee_mode="added",
                account="Assets:Cash",
                category="Expenses:Home",
                date="2026-11-20",
                time="12:30",
            )
            _apply_open_rule(view, dialog, monkeypatch)

            texts = _dialog_texts(previews[0].form)
            assert view.tr("notification_apply_lines_kept") in texts
            changes = [text for text in texts if " → " in text]
            assert [text.split(":")[0] for text in changes] == ["Amount", "Fee"]
            assert changes[0] == "Amount: 6 → 11"

            await previews[0]._apply(MagicMock())

            assert form.amount.value == "11" and form.fee.value == "2"
            assert form.split_lines.visible and form.category.value == "Expenses:Food"
            first, second = form.split_rows()
            assert (first[0].value, second[0].value) == ("Expenses:Food", "Expenses:Home")
            # The line that followed takes the new difference.
            assert (first[1].value, second[1].value) == ("7", "2")
        finally:
            store.close()

    asyncio.run(scenario())


def test_a_rule_that_changes_the_type_parks_the_lines_and_switching_back_restores_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, dialog, _review, _ = await _split_review(tmp_path, monkeypatch, store)
            form = transaction_form(dialog)
            previews = _capture_applications(monkeypatch)
            _save_review_rule(
                store,
                kind="income",
                amount="9",
                account="Assets:Cash",
                category="Income:Salary",
                date="2026-11-20",
                time="12:30",
            )
            _apply_open_rule(view, dialog, monkeypatch)
            assert view.tr("notification_apply_lines_kept") not in _dialog_texts(previews[0].form)

            await previews[0]._apply(MagicMock())

            assert form.sign.selected == {"+"}
            assert not form.split_lines.visible and form.split_button.visible
            assert form.category.value == "Income:Salary" and form.amount.value == "9"
            form.sign.selected = {"-"}
            change(form.sign)
            # The total is the rule's; the line that followed takes what the other leaves.
            assert form.split_lines.visible and form.amount.value == "9"
            assert [(row[0].value, row[1].value) for row in form.split_rows()] == [
                ("Expenses:Food", "7"),
                ("Expenses:Home", "2"),
            ]
        finally:
            store.close()

    asyncio.run(scenario())


def test_a_rule_that_removes_the_suggestion_warns_that_the_split_is_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, dialog, _review, _ = await _split_review(tmp_path, monkeypatch, store)
            previews = _capture_applications(monkeypatch)
            store.save_rule(
                "purchase", Rule("Noise", "bank.app", "ignore", body=Pattern("Paid 5 EUR"))
            )
            _apply_open_rule(view, dialog, monkeypatch)

            texts = _dialog_texts(previews[0].form)
            assert view.tr("notification_apply_removes_suggestion") in texts
            assert view.tr("notification_apply_edits_discarded", fields="Categories") in texts
        finally:
            store.close()

    asyncio.run(scenario())


def test_an_ignore_rule_from_review_names_discarded_edits_and_saves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 11, 23))
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        transactions = len(journal.ledger.transactions)
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            view, page, dialog, _review = _open_review(store, journal, monkeypatch)
            transaction_form(dialog).amount.value = "6"
            previews = _capture_applications(monkeypatch)
            store.save_rule(
                "purchase", Rule("Noise", "bank.app", "ignore", body=Pattern("Paid 5 EUR"))
            )
            _apply_open_rule(view, dialog, monkeypatch)

            texts = _dialog_texts(previews[0].form)
            assert view.tr("notification_apply_removes_suggestion") in texts
            assert view.tr("notification_apply_edits_discarded", fields="Amount") in texts
            assert store.count(("pending",)) == 1

            await previews[0]._apply(MagicMock())

            assert store.count(("ignored",)) == 1
            page.pop_dialog.assert_called()
            assert len(journal.ledger.transactions) == transactions
        finally:
            store.close()

    asyncio.run(scenario())


def _purchase_rule(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.save_rule(
        "purchase",
        Rule(
            "Purchase",
            "bank.app",
            "suggest",
            body=Pattern.parse("Paid {amount} EUR"),
            mapping=TransactionMapping(amount=Value("amount", captured=True)),
        ),
    )


def _check(
    store: NotificationStore, *notifications: IncomingNotification, now: int = 200
) -> notification_import.CheckResult:
    bridge = MagicMock()
    bridge.read = AsyncMock(return_value=NotificationReading(notifications))
    return asyncio.run(
        check_notifications(
            bridge, store, None, now=now, today=date(2026, 11, 23), journal_id="a" * 64
        )
    )


def _paid(posted: int, amount: int = 5, *, key: str = "key") -> IncomingNotification:
    return IncomingNotification(
        "bank.app", key, posted, f"version-{amount}", "Bank", f"Paid {amount} EUR"
    )


def test_check_summary_counts_reposts_as_known_and_possible_duplicates_as_new(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _purchase_rule(store)
        assert _check(store, _paid(100)).recorded == 1

        linked = _check(store, _paid(101))
        assert (linked.recorded, linked.changed, linked.duplicates) == (0, 0, 1)
        reused = _check(store, _paid(102, 6))
        assert (reused.recorded, reused.changed, reused.duplicates) == (1, 0, 0)
        for item in store.items(("pending",)):
            store.skip(item.id)
        again = _check(store, _paid(103, 6))
        assert (again.recorded, again.changed, again.duplicates) == (1, 0, 0)
        assert store.count(("uncertain",)) == 1
        updated = _check(store, _paid(103, 7))
        assert (updated.recorded, updated.changed) == (0, 1)


@pytest.mark.parametrize(
    ("decision", "later"),
    [
        (None, _paid(100)),
        (None, _paid(101)),
        ("import", _paid(101)),
        ("skip", _paid(101)),
        (None, _paid(101, 6)),
        ("import", _paid(99)),
        ("skip", _paid(99)),
    ],
    ids=[
        "re-delivery",
        "identical re-post",
        "re-post after import",
        "re-post after skip",
        "key reuse",
        "out of order after import",
        "out of order after skip",
    ],
)
def test_no_check_creates_a_second_suggestion_for_the_same_notification(
    tmp_path: Path, decision: str | None, later: IncomingNotification
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _purchase_rule(store)

        def verify() -> None:
            open_items = store.items(("pending", "saving", "imported"))
            identities = [(item.app_id, item.key, item.version) for item in open_items]
            assert len(identities) == len(set(identities))

        _check(store, _paid(100))
        (first,) = store.items(("pending",))
        if decision == "import":
            store.begin_import(first.id, journal_id="a" * 64)
            store.finish_import(first.id, saved=True)
        elif decision == "skip":
            store.skip(first.id)
        for _ in range(2):
            _check(store, later)
            verify()
        if decision is not None:
            # Nothing the check did reopened the decision or suggested it again.
            assert store.count(("pending",)) == 0
            assert store.count(("imported",)) == (decision == "import")


def test_recovery_sorts_an_unseen_key_and_binds_the_current_journal(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _purchase_rule(store)
        store.reset_history(200)

        item_id = recover_old_notification(
            store,
            _paid(100),
            None,
            now=201,
            today=date(2026, 11, 23),
            journal_id="a" * 64,
        )

        (item,) = store.items(("pending",))
        assert item.id == item_id and item.origin == "recovered"
        assert item.journal_id == "a" * 64 and item.rule_name == "Purchase"
        assert item.draft is not None and item.draft["amount"] == "5"


def test_split_preview_needs_a_link_and_targets_the_current_journal(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _purchase_rule(store)
        _check(store, _paid(100))
        (item,) = store.items(("pending",))
        with pytest.raises(NotificationStoreError, match="no linked re-post"):
            preview_split(store, item, None, today=date(2026, 11, 23), journal_id="a" * 64)
        _check(store, _paid(101))
        (item,) = store.items(("pending",))

        preview = preview_split(store, item, None, today=date(2026, 11, 23), journal_id="b" * 64)

        assert preview.snapshot == item.snapshot
        assert preview.evaluation.outcome == "pending"
        assert preview.evaluation.journal_id == "b" * 64
        assert store.items(("pending",)) == (item,)
        with pytest.raises(NotificationJournalMismatch):
            preview_re_evaluation(store, item, None, today=date(2026, 11, 23), journal_id="b" * 64)


def test_card_actions_open_the_rule_preview_and_the_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    previews = _capture_applications(monkeypatch)
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _purchase_rule(store)
        bridge = MagicMock()
        for posted in (100, 101):
            bridge.read = AsyncMock(return_value=NotificationReading((_paid(posted),)))
            asyncio.run(check_notifications(bridge, store, None, now=200, today=date(2026, 11, 23)))
        (item,) = store.items(("pending",))
        page = MagicMock(spec=ft.Page)
        page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view = FinanceView()
        view.notification_store = store
        monkeypatch.setattr(view, "_notification_changed", MagicMock())
        errors = MagicMock()
        monkeypatch.setattr(view, "_error", errors)

        view._notification_apply_rules(item)
        view._notification_split(item)

        errors.assert_not_called()
        assert [preview.split for preview in previews] == [False, True]
        assert all(preview.item.id == item.id for preview in previews)
        store.skip(item.id)
        view._notification_split(item)
        errors.assert_called_once()
        assert len(previews) == 2


def _shade_check(
    store: NotificationStore, reading: NotificationReading | Exception, *, now: int = 200
) -> notification_import.CheckResult:
    bridge = MagicMock()
    bridge.read = AsyncMock(side_effect=[reading])
    return asyncio.run(
        check_notifications(
            bridge, store, None, now=now, today=date(2026, 11, 23), journal_id="a" * 64
        )
    )


def _skipped_pair(store: NotificationStore) -> None:
    """Two processed records, posted at 100 and 101."""
    _purchase_rule(store)
    _check(store, _paid(100, key="first"), _paid(101, key="second"))
    for item in store.items(("pending",)):
        store.skip(item.id)


def _listed(store: NotificationStore) -> list[str]:
    return sorted(item.key for item in store.items(("skipped",)))


def test_check_lists_only_processed_notifications_android_still_shows(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _skipped_pair(store)
        first = _paid(100, key="first")

        result = _shade_check(
            store,
            NotificationReading((first,), shown=frozenset({("bank.app", "first", 100_000)})),
        )

        assert _listed(store) == ["first"]
        assert result == notification_import.CheckResult(
            recorded=0, updated=0, changed=0, duplicates=1, excluded=0, capacity=0, skipped=0
        )


def test_check_keeps_a_notification_left_out_as_too_large(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _skipped_pair(store)
        shown = frozenset({("bank.app", "first", 100_000), ("bank.app", "second", 101_000)})

        _shade_check(store, NotificationReading((), skipped=2, shown=shown))

        assert _listed(store) == ["first", "second"]


@pytest.mark.parametrize("code", ["access_required", "listener_unavailable", "invalid_response"])
def test_a_failed_read_keeps_processed_notifications(tmp_path: Path, code: str) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _skipped_pair(store)

        with pytest.raises(NotificationBridgeError, match=code):
            _shade_check(store, NotificationBridgeError(code), now=201)

        assert _listed(store) == ["first", "second"]
        assert store.last_checked() == 200


def test_a_check_that_fails_part_way_keeps_processed_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _skipped_pair(store)

        def fail(*_: object, **__: object) -> str:
            raise NotificationStoreError("synthetic")

        monkeypatch.setattr(store, "intake", fail)
        reading = NotificationReading((_paid(150, key="new"),), shown=frozenset())

        with pytest.raises(NotificationStoreError, match="synthetic"):
            _shade_check(store, reading, now=201)

        assert _listed(store) == ["first", "second"]
        assert store.last_checked() == 200


@pytest.mark.parametrize(
    ("language", "count", "expected"),
    [
        ("en", 1, "1 notification waiting"),
        ("en", 3, "3 notifications waiting"),
        ("uk", 1, "1 сповіщення очікує"),
        ("uk", 3, "3 сповіщення очікують"),
        ("uk", 5, "5 сповіщень очікують"),
        ("ja", 4, "インポート待ちの通知 4 件"),
    ],
)
def test_notification_banner_text_follows_the_plural_rules(
    language: str, count: int, expected: str
) -> None:
    view = FinanceView()
    view.notification_supported = view.notification_opted_in = True
    view.notification_inbox = MagicMock(pending_count=lambda: count)
    view.language = language
    view._build_navigation()
    assert view.notification_banner.visible
    assert view.notification_banner_text.value == expected
    assert view.notification_banner_action.value == view.tr("notification_inbox_review_short")


def test_transactions_header_keeps_its_height_and_import_icon_without_pending_items() -> None:
    view = FinanceView()
    view.notification_supported = view.notification_opted_in = True
    view.notification_inbox = MagicMock(pending_count=lambda: 0)
    view.current_screen = "transactions"
    view._build_navigation()
    assert view.header_actions.visible
    assert view.notification_import_button.visible and not view.notification_banner.visible
    assert view.notification_import_button.tooltip == view.tr("notification_inbox_title")
    assert view.screen_header.padding == ft.Padding.only(left=20, right=8, top=8, bottom=8)
    view.current_screen = "home"
    view._build_navigation()
    assert not view.header_actions.visible
    # A phone's header ends with "More" on every screen, so its height stays.
    assert view.screen_header.padding == ft.Padding.only(left=20, right=8, top=8, bottom=8)
    view.screen_class = finance_ui.ScreenClass.EXPANDED
    view._build_navigation()
    assert view.screen_header.padding == ft.Padding.symmetric(horizontal=20, vertical=16)


def _check_header_view(
    monkeypatch: pytest.MonkeyPatch, *, configured: bool = True, pending: list[int] | None = None
) -> tuple[FinanceView, MagicMock]:
    page = MagicMock(spec=ft.Page)
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    counts = pending if pending is not None else [0]
    view = FinanceView()
    view.language = "en"
    view.notification_supported = view.notification_opted_in = True
    view.notification_inbox = MagicMock(
        pending_count=lambda: counts[0],
        busy=False,
        working=False,
        configured=lambda: configured,
        check_status=lambda: "Checked today 18:42",
        check_now=AsyncMock(),
    )
    view.current_screen = "transactions"
    view._show_notification_inbox = MagicMock()  # type: ignore[method-assign]
    view._build_navigation()
    return view, page


def test_transactions_header_offers_check_now_before_the_inbox_and_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _page = _check_header_view(monkeypatch)
    assert view.header_actions.visible
    assert view.header_actions.controls == [
        view.notification_check_button,
        view.notification_check_spinner,
        view.notification_import_button,
        view.operations_filter_toggle,
    ]
    assert view.notification_check_button.visible and not view.notification_check_spinner.visible
    assert view.notification_check_button.tooltip == (
        f"{view.tr('notification_inbox_check')} · Checked today 18:42"
    )
    view.current_screen = "home"
    view._build_navigation()
    assert not view.header_actions.visible


def test_check_now_is_hidden_when_import_is_unavailable_or_opted_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _page = _check_header_view(monkeypatch)
    view.notification_opted_in = False
    view._build_navigation()
    assert not view.notification_check_button.visible
    assert not view.notification_check_spinner.visible
    view.notification_opted_in = True
    view.notification_supported = False
    view._build_navigation()
    assert not view.notification_check_button.visible
    assert not view.notification_check_spinner.visible
    assert view.operations_filter_toggle in view.header_actions.controls


def test_a_running_check_replaces_the_icon_with_a_spinner_and_ignores_taps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _page = _check_header_view(monkeypatch)
    inbox = cast(MagicMock, view.notification_inbox)
    release = asyncio.Event()
    seen: list[tuple[bool, bool]] = []

    async def slow_check(*, open_inbox: Callable[[], None]) -> None:
        assert open_inbox == view._show_notification_inbox
        seen.append(
            (view.notification_check_button.visible, view.notification_check_spinner.visible)
        )
        await release.wait()

    inbox.check_now = AsyncMock(side_effect=slow_check)

    async def scenario() -> None:
        first = asyncio.create_task(view._check_notifications(MagicMock()))
        await asyncio.sleep(0)
        await view._check_notifications(MagicMock())
        release.set()
        await first

    asyncio.run(scenario())

    assert seen == [(False, True)]
    inbox.check_now.assert_awaited_once()
    assert not view.notification_checking
    assert view.notification_check_button.visible and not view.notification_check_spinner.visible
    inbox.busy = True
    view._build_navigation()
    assert view.notification_check_spinner.visible and not view.notification_check_button.visible


def test_check_now_without_setup_opens_the_inbox_instead_of_checking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _page = _check_header_view(monkeypatch, configured=False)
    inbox = cast(MagicMock, view.notification_inbox)

    asyncio.run(view._check_notifications(MagicMock()))

    cast(MagicMock, view._show_notification_inbox).assert_called_once_with()
    inbox.check_now.assert_not_called()
    assert not view.notification_checking


def test_check_now_that_records_an_item_shows_the_banner_and_resets_the_spinner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending = [0]
    view, _page = _check_header_view(monkeypatch, pending=pending)
    inbox = cast(MagicMock, view.notification_inbox)

    async def record(*, open_inbox: Callable[[], None]) -> None:
        pending[0] = 1

    inbox.check_now = AsyncMock(side_effect=record)
    assert not view.notification_banner.visible

    asyncio.run(view._check_notifications(MagicMock()))

    assert view.notification_banner.visible
    assert view.notification_banner_text.value == "1 notification waiting"
    assert not view.notification_checking and view.notification_check_button.visible


def test_a_failing_check_does_not_leave_the_header_spinning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _page = _check_header_view(monkeypatch)
    inbox = cast(MagicMock, view.notification_inbox)
    inbox.check_now = AsyncMock(side_effect=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(view._check_notifications(MagicMock()))

    assert not view.notification_checking
    assert view.notification_check_button.visible and not view.notification_check_spinner.visible


def test_transactions_header_shows_only_the_filter_icon_when_import_is_unavailable() -> None:
    view = FinanceView()
    view.current_screen = "transactions"
    view._build_navigation()
    assert view.header_actions.visible
    assert not view.notification_import_button.visible
    assert not view.notification_banner.visible
    assert view.operations_filter_toggle in view.header_actions.controls


def test_android_journal_identity_is_the_one_from_before_and_survives_a_reconnect() -> None:
    bridge = MagicMock(spec=FinanceSaf)
    uri = "content://provider/tree/one"
    # What earlier versions stored with waiting notifications; it must not change on update.
    identity = "9a44761665d9f6a936d039a834975bfe277e410cdbdc540ed56705703c664e32"
    assert journal_identity(Journal(AndroidFolder(bridge, uri, FILENAME))) == identity

    old = JournalRef(uri, FILENAME)
    new = JournalRef("content://provider/tree/renamed", "books.beancount")
    moved = JournalList((old,)).reconnected(old, new)
    folder = AndroidFolder(bridge, new.location, new.filename, identity=moved.identity(new))
    assert journal_identity(Journal(folder)) == identity
    # A journal put at the old place later is a different one.
    assert moved.identity(old) != identity
