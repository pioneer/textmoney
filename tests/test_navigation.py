import asyncio
import sqlite3
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock, call

import flet as ft
import msgpack
import pytest
from flet.controls.object_patch import ObjectPatch
from flet.messaging.protocol import configure_encode_object_for_msgpack
from flet.messaging.session import Session
from form_controls import click, field_of, unwrapped
from popup_keyboard import ScreenMenuBackScope

from app.domain.journals import JournalRef
from app.domain.ledger import Account, Ledger
from app.domain.operations import OperationScope
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_store import NotificationStoreError
from app.journal import FILENAME, Journal
from app.ui import finance
from app.ui.finance import FinanceView
from app.ui.operations import OperationsLocation


@pytest.fixture
def navigation(monkeypatch: pytest.MonkeyPatch) -> tuple[FinanceView, MagicMock]:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    page._dialogs = MagicMock(controls=[])
    page.pop_dialog.return_value = None
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.startup_complete = True
    view._apply_layout(page.width)
    return view, page


def test_notification_review_reports_storage_failure(
    navigation: tuple[FinanceView, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    view, _page = navigation
    view.notification_store = MagicMock()
    monkeypatch.setattr(view, "_require_journal", MagicMock())
    monkeypatch.setattr("app.ui.finance.journal_identity", lambda _: "a" * 64)
    monkeypatch.setattr(
        view,
        "_transaction_dialog",
        MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
    )
    report = MagicMock()
    monkeypatch.setattr(view, "_error", report)
    item = MagicMock(id=1, journal_id=None)
    view._notification_review(item)
    assert isinstance(report.call_args.args[0], NotificationStoreError)
    assert report.call_args.kwargs["notify"] is True


@pytest.mark.parametrize("stage", ["open", "apply"])
def test_notification_rule_flow_reports_storage_failure(
    navigation: tuple[FinanceView, MagicMock], monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    view, _page = navigation
    view.notification_store = MagicMock()
    view.journal = None
    report = MagicMock()
    monkeypatch.setattr(view, "_error", report)
    editor = MagicMock()
    if stage == "open":
        editor.side_effect = sqlite3.OperationalError("storage unavailable")
    else:
        monkeypatch.setattr(
            finance,
            "NotificationRuleApplication",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
    monkeypatch.setattr(finance, "NotificationRuleEditor", editor)
    item = MagicMock(app_id="bank.app", title="Bank", body="Paid")
    view._notification_rule_editor(item)
    if stage == "apply":
        editor.call_args.kwargs["on_saved"](MagicMock())
    assert isinstance(report.call_args.args[0], NotificationStoreError)
    assert report.call_args.kwargs["notify"] is True


def test_compact_navigation_leaves_room_for_system_insets(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    assert page.bottom_appbar is view.navigation_bar
    assert view.navigation_bar.height is None
    assert view.navigation_bar.content is view.navigation_row
    assert all(button.height == 80 for button in view.bottom_buttons)
    more = view.overflow_menu.content
    assert isinstance(more, ft.Container) and (more.width, more.height) == (48, 48)


def test_desktop_compact_overflow_keeps_native_menu_and_click_cursor(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, _page = navigation
    view._desktop_pointer = True
    view._build_navigation()
    content = view.overflow_menu.content
    assert isinstance(content, ft.GestureDetector)
    assert content.mouse_cursor == ft.MouseCursor.CLICK
    assert isinstance(content.content, ft.Container)


@pytest.mark.parametrize("width", [600, 800, 1366])
def test_desktop_rail_has_clickable_selected_destinations(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view._desktop_pointer = True
    view._apply_layout(width)
    assert cast(ft.Container, view.controls[0]).content is view.desktop_rail
    assert view.vertical_alignment == ft.CrossAxisAlignment.STRETCH
    assert [button.data for button in view.desktop_rail_buttons] == list(finance.RAIL_DESTINATIONS)
    assert [item.selected for item in view.desktop_rail_semantics] == [
        True,
        False,
        False,
        False,
        False,
        False,
        False,
    ]
    buttons = tuple(view.desktop_rail_buttons)
    for button in buttons:
        assert button.style is not None
        assert button.style.mouse_cursor == {
            ft.ControlState.DISABLED: ft.MouseCursor.BASIC,
            ft.ControlState.DEFAULT: ft.MouseCursor.CLICK,
        }
        assert button.width == (224 if width >= 1024 else 78)
        assert button.height == (48 if width >= 1024 else 68)
    click(buttons[2])
    assert view.current_screen == "budgets"
    assert view.controls[0] is view.desktop_rail_surface
    assert view.controls[1] is view.desktop_rail_divider
    assert view.nav_rail.selected_index == 2
    assert [item.selected for item in view.desktop_rail_semantics] == [
        False,
        False,
        True,
        False,
        False,
        False,
        False,
    ]
    view._apply_layout(1366 if width < 1024 else 800)
    assert tuple(view.desktop_rail_buttons) == buttons


def test_mobile_rail_remains_native(navigation: tuple[FinanceView, MagicMock]) -> None:
    view, _page = navigation
    view._apply_layout(800)
    assert cast(ft.Container, view.controls[0]).content is view.nav_rail
    assert view.vertical_alignment == ft.CrossAxisAlignment.CENTER
    assert not view.desktop_rail_buttons


def test_navigation_controls_have_stable_keys_for_ui_tests(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, _page = navigation
    assert view.overflow_menu.key == finance.navigation_key("more")
    assert [button.key for button in view.bottom_buttons] == [
        finance.navigation_key(button.data) for button in view.bottom_buttons
    ]
    assert len({button.key for button in view.bottom_buttons}) == len(view.bottom_buttons)
    view._desktop_pointer = True
    view._apply_layout(1280)
    assert [button.key for button in view.desktop_rail_buttons] == [
        finance.navigation_key(screen) for screen in finance.RAIL_DESTINATIONS
    ]


def test_mobile_screen_history_back_forward_and_branching(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible
    view.budgets.month = date(2026, 2, 1)
    click(view.bottom_buttons[2])
    view._overflow_selected(MagicMock(control=MagicMock(data="accounts")))
    view._navigate("settings")
    assert view.screen_history == ["home", "budgets", "accounts", "settings"]
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible

    for screen in ("accounts", "budgets", "home"):
        assert view._back()
        assert view.current_screen == screen
        assert not view.navigation_back.visible
    assert view._compact_selected_index() == 0
    assert view._forward()
    assert view.current_screen == "budgets"
    assert view.budgets.month == date(2026, 2, 1)
    assert view._compact_selected_index() == 2
    assert page.bottom_appbar is view.navigation_bar
    assert view._forward() and view.current_screen == "accounts"
    assert view._forward() and view.current_screen == "settings"
    assert not view._forward()
    assert view._back() and view.current_screen == "accounts"
    assert view._back() and view.current_screen == "budgets"
    view._navigate("budgets")
    assert view.screen_history == ["home", "budgets", "accounts", "settings"]
    view._navigate("reports")
    assert view.screen_history == ["home", "budgets", "reports"]
    assert not view._forward()


@pytest.mark.parametrize(
    "platform,web,desktop",
    [
        (ft.PagePlatform.LINUX, False, True),
        (ft.PagePlatform.WINDOWS, False, True),
        (ft.PagePlatform.MACOS, False, True),
        (ft.PagePlatform.ANDROID, False, False),
        (ft.PagePlatform.IOS, False, False),
        (ft.PagePlatform.LINUX, True, False),
    ],
)
@pytest.mark.parametrize("width", [390, 800, 1366])
def test_desktop_history_buttons_follow_platform_not_width(
    navigation: tuple[FinanceView, MagicMock],
    platform: ft.PagePlatform,
    web: bool,
    desktop: bool,
    width: int,
) -> None:
    view, page = navigation
    page.platform, page.web, page.width = platform, web, width
    view.language = "uk"
    if not web:
        page.views = [ft.View()]
        view.did_mount()
        assert (page.on_keyboard_event == view._navigation_key) == desktop
    view._apply_layout(width)
    assert view.navigation_back.visible == desktop
    assert view.navigation_forward.visible == desktop
    assert view.navigation_back.disabled and view.navigation_forward.disabled
    assert view.navigation_back.tooltip == view.tr("nav_back")
    assert view.navigation_forward.tooltip == view.tr("nav_forward")
    view._navigate("budgets")
    assert view.navigation_back.visible == desktop
    assert view.navigation_forward.visible == desktop
    assert not view.navigation_back.disabled and view.navigation_forward.disabled
    if desktop:
        click(view.navigation_back)
    else:
        assert view._back()
    assert view.current_screen == "home"
    assert view.navigation_back.visible == desktop
    assert view.navigation_back.disabled and not view.navigation_forward.disabled
    if desktop:
        click(view.navigation_forward)
        assert view.current_screen == "budgets"
        assert not view.navigation_back.disabled and view.navigation_forward.disabled


def test_desktop_keyboard_handler_is_installed_and_removed(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.platform, page.web = ft.PagePlatform.LINUX, False
    view.did_mount()
    assert page.on_keyboard_event == view._navigation_key
    view.will_unmount()
    assert page.on_keyboard_event is None


def test_browser_history_restores_distinct_operations_scopes(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    first = OperationsLocation(scope=OperationScope(query="Food"))
    second = OperationsLocation(scope=OperationScope(query="Housing"))
    view._navigate("transactions", operations=first)
    first_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=first_route))
    view._navigate("transactions", operations=second)
    second_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=second_route))
    assert view.screen_history == ["home", "transactions", "transactions"]
    view._browser_route_changed(MagicMock(route=first_route))
    assert view.operations.scope == first.scope
    view._browser_route_changed(MagicMock(route=second_route))
    assert view.operations.scope == second.scope
    view._browser_route_changed(MagicMock(route=first_route))
    view._navigate("budgets")
    assert view.screen_history == ["home", "transactions", "budgets"]
    assert second_route not in view.browser_routes


def test_system_back_uses_history_and_allows_exit_at_start(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = navigation
    root = MagicMock(spec=ft.View)
    view._navigate("budgets")
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible
    asyncio.run(view._system_back(MagicMock(control=root)))
    assert view.current_screen == "home"
    root.confirm_pop.assert_awaited_once_with(False)
    root.confirm_pop.reset_mock()
    asyncio.run(view._system_back(MagicMock(control=root)))
    root.confirm_pop.assert_awaited_once_with(True)


@pytest.mark.parametrize(
    "popup_type",
    [ft.AlertDialog, ft.DatePicker, ft.TimePicker],
    ids=["alert-dialog", "date-picker", "time-picker"],
)
def test_system_back_dismisses_dialog_before_screen(
    navigation: tuple[FinanceView, MagicMock],
    popup_type: type[ft.DialogControl],
) -> None:
    view, page = navigation
    root = MagicMock(spec=ft.View)
    view._navigate("accounts")
    page.pop_dialog.side_effect = [popup_type(), None]
    asyncio.run(view._system_back(MagicMock(control=root)))
    assert view.current_screen == "accounts"
    assert view.screen_history == ["home", "accounts"]
    root.confirm_pop.assert_awaited_once_with(False)
    root.confirm_pop.reset_mock()
    asyncio.run(view._system_back(MagicMock(control=root)))
    assert view.current_screen == "home"
    root.confirm_pop.assert_awaited_once_with(False)


def test_shortcuts_filters_and_resizing_preserve_screen_history(
    navigation: tuple[FinanceView, MagicMock],
    tmp_path: Path,
) -> None:
    view, page = navigation
    view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
    view.journal.ready = True
    view.journal.ledger = Ledger(
        accounts=(Account("Assets:Cash", "Cash", ("USD",), date(2000, 1, 1)),)
    )
    view._refresh()
    view._go_accounts(MagicMock())
    view._navigate("transactions")
    view.operations_filters.visible = True
    view.operations_account.value = "Assets:Cash"
    view._apply_layout(800)
    view._apply_layout(390)
    assert view.screen_history == ["home", "accounts", "transactions"]
    view._navigate("budgets")
    view._back()
    assert view.current_screen == "transactions"
    assert view.operations_filters.visible
    assert view.operations_account.value == "Assets:Cash"
    assert view._compact_selected_index() == 1
    assert page.bottom_appbar is view.navigation_bar


def test_android_back_handler_is_installed_and_removed(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.platform = ft.PagePlatform.ANDROID
    page.web = False
    root = ft.View()
    page.views = [root]
    assert isinstance(view.screen_host, ScreenMenuBackScope)
    assert not view.screen_host.enabled
    assert view.screen_host.on_back is None
    view.did_mount()
    assert root.on_confirm_pop is None
    assert view.screen_host.enabled
    assert view.screen_host.on_back == view._system_back
    view.will_unmount()
    assert not view.screen_host.enabled
    assert view.screen_host.on_back is None


def test_browser_back_and_forward_retrace_visits(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.web = True
    page.route = "/"
    view._setup_browser_navigation()
    view._navigate("budgets")
    budget_route = view.browser_routes[-1]
    view._navigate("accounts")
    account_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=budget_route))
    view._browser_route_changed(MagicMock(route=account_route))
    assert view.current_screen == "accounts"
    view._browser_route_changed(MagicMock(route=budget_route))
    assert view.current_screen == "budgets"
    assert view._compact_selected_index() == 2
    view._browser_route_changed(MagicMock(route="/"))
    assert view.current_screen == "home"
    view._browser_route_changed(MagicMock(route=budget_route))
    assert view.current_screen == "budgets"
    view._browser_route_changed(MagicMock(route=account_route))
    assert view.current_screen == "accounts"
    view._browser_route_changed(MagicMock(route=budget_route))
    view._navigate("budgets")
    assert view.browser_routes == ["/", budget_route, account_route]
    view._navigate("reports")
    assert account_route not in view.browser_routes
    assert view.screen_history == ["home", "budgets", "reports"]


def test_browser_route_pushes_wait_for_each_route_acknowledgement(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    view._navigate("budgets")
    first = view.browser_routes[-1]
    view._navigate("accounts")
    second = view.browser_routes[-1]

    async def scenario() -> None:
        first_task = asyncio.create_task(view._push_browser_route(first))
        second_task = asyncio.create_task(view._push_browser_route(second))
        await asyncio.sleep(0)
        page.push_route.assert_awaited_once_with(first)
        view._browser_route_changed(MagicMock(route=first))
        await first_task
        await asyncio.sleep(0)
        assert page.push_route.await_count == 2
        view._browser_route_changed(MagicMock(route=second))
        await second_task

    asyncio.run(scenario())


def test_unknown_browser_route_does_not_change_screen_or_log_url(
    navigation: tuple[FinanceView, MagicMock], caplog: pytest.LogCaptureFixture
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    view._browser_route_changed(MagicMock(route="/private-data"))
    assert view.current_screen == "home"
    assert view.screen_history == ["home"]
    assert "unrecognized browser navigation route" in caplog.text
    assert "/private-data" not in caplog.text


def test_failed_browser_route_push_is_reported_and_clears_pending(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    view._navigate("budgets")
    route = view.browser_routes[-1]
    page.push_route.side_effect = RuntimeError("navigation failed")
    with pytest.raises(RuntimeError, match="navigation failed"):
        asyncio.run(view._push_browser_route(route))
    assert route not in view._browser_pending_routes


def test_mobile_web_back_uses_browser_history_before_forward(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    view._navigate("budgets")
    budget_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=budget_route))
    view._navigate("accounts")
    account_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=account_route))
    assert view._browser_history is not None
    view._browser_history.back = AsyncMock()

    async def scenario() -> None:
        back = asyncio.create_task(view._browser_back())
        await asyncio.sleep(0)
        assert view.current_screen == "accounts"
        view._browser_route_changed(MagicMock(route=budget_route))
        await back
        assert view.current_screen == "budgets"
        view._browser_route_changed(MagicMock(route=account_route))
        assert view.current_screen == "accounts"

    asyncio.run(scenario())
    view._browser_history.back.assert_awaited_once()


def test_destination_opened_during_browser_back_branches_after_back(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.route = "/"
    view._setup_browser_navigation()
    view._navigate("budgets")
    budget_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=budget_route))
    view._navigate("accounts")
    account_route = view.browser_routes[-1]
    view._browser_route_changed(MagicMock(route=account_route))
    assert view._browser_history is not None
    view._browser_history.back = AsyncMock()

    async def scenario() -> None:
        back = asyncio.create_task(view._browser_back())
        await asyncio.sleep(0)
        view._navigate("reports")
        page.run_task.assert_called_with(view._navigate_after_browser_back, "reports", None)
        deferred = asyncio.create_task(view._navigate_after_browser_back("reports"))
        await asyncio.sleep(0)
        assert view.current_screen == "accounts"
        view._browser_route_changed(MagicMock(route=budget_route))
        await back
        await deferred
        assert view.current_screen == "reports"
        assert view.screen_history == ["home", "budgets", "reports"]
        assert account_route not in view.browser_routes

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "order",
    [
        ("home", "transactions", "budgets", "reports", "settings"),
        ("home", "transactions", "budgets", "reports", "settings", "accounts"),
        ("home", "transactions", "budgets", "reports", "accounts", "categories", "settings"),
        ("settings", "categories", "accounts", "home", "reports", "transactions", "budgets"),
    ],
    ids=["settings-only", "added-destination", "management-and-settings", "reordered"],
)
def test_mobile_groups_follow_the_shared_order_and_navigate_directly(
    navigation: tuple[FinanceView, MagicMock],
    monkeypatch: pytest.MonkeyPatch,
    order: tuple[str, ...],
) -> None:
    view, page = navigation
    monkeypatch.setattr(finance, "RAIL_DESTINATIONS", order)
    screens = tuple(screen for screen in order if screen != "settings")
    bottom, overflow = screens[:4], (*screens[4:], "settings")
    view._apply_layout(page.width)
    assert finance.mobile_destination_groups() == (bottom, overflow)
    for button, screen in zip(view.bottom_buttons, bottom, strict=True):
        label = view.nav_rail.destinations[order.index(screen)].label
        assert isinstance(label, str)
        assert button.tooltip == ft.Tooltip(label, exclude_from_semantics=True)
    assert [item.data for item in view.overflow_menu.items if item.data] == list(overflow)
    assert [item.content for item in view.overflow_menu.items if item.data] == [
        view.nav_rail.destinations[order.index(screen)].label for screen in overflow
    ]
    items = tuple(view.overflow_menu.items)
    view._refresh_labels()
    view._apply_layout(page.width)
    assert all(
        before is after for before, after in zip(items, view.overflow_menu.items, strict=True)
    )
    assert view.overflow_menu.visible == bool(overflow)
    header = view.body.controls[0]
    assert isinstance(header, ft.Container) and isinstance(header.content, ft.Row)
    assert header.content.controls == [
        view.navigation_back,
        view.navigation_forward,
        view.header_titles,
        view.header_actions,
        view.header_add,
        view.more_slot,
    ]
    tabs = [slot for slot in view.navigation_row.controls if slot is not view.bottom_add_slot]
    for item, semantics in zip(tabs, view.bottom_semantics, strict=True):
        assert isinstance(item, ft.Container)
        assert isinstance(item.content, ft.MergeSemantics)
        assert item.content.content is semantics
    for index, screen in enumerate(bottom):
        click(view.bottom_buttons[index])
        assert view.current_screen == screen
        assert view.screen_host.content is getattr(view, f"{screen}_screen")
        assert view._selected_index() == index
        assert page.bottom_appbar is view.navigation_bar
        assert not view.navigation_back.visible
        assert not view.navigation_forward.visible
    for screen in overflow:
        view._navigate(bottom[0])
        item = next(item for item in view.overflow_menu.items if item.data == screen)
        assert item.on_click is not None
        cast(Callable[[object], object], item.on_click)(MagicMock(control=item))
        assert view.current_screen == screen
        assert view.screen_host.content is getattr(view, f"{screen}_screen")
        assert view._selected_index() == len(bottom)
        assert page.bottom_appbar is view.navigation_bar
        assert not view.navigation_back.visible
        assert not view.navigation_forward.visible
        assert view.overflow_menu.visible
        for width in (800, 390):
            page.width = width
            view._apply_layout(width)
            assert view.current_screen == screen
            assert view.nav_rail.selected_index == order.index(screen)
            assert view.overflow_menu.visible == (width <= 599)
            assert page.bottom_appbar is (view.navigation_bar if width <= 599 else None)
        if screen != "settings":
            view._navigate("settings")
            assert view.overflow_menu.visible
            assert view._back()
            assert view.current_screen == screen
            assert view._selected_index() == len(bottom)
            assert page.bottom_appbar is view.navigation_bar
        assert view._back()
        assert view.current_screen == bottom[0]
        assert view._compact_selected_index() == 0
        assert page.bottom_appbar is view.navigation_bar


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_management_actions_fill_narrow_content_and_align_right_on_wider_screens(
    navigation: tuple[FinanceView, MagicMock], language: str
) -> None:
    view, page = navigation
    view.language = language
    for width, action_width, panel_width in (
        (320, 280, 280),
        (390, 350, 350),
        (599, 559, 559),
        (600, 470, 470),
        (689, 559, 559),
        (690, 240, 560),
        (1366, 240, 1090),
        (1600, 240, 1324),
        (2560, 240, 2284),
        (390, 350, 350),
    ):
        page.width = width
        view._resized(MagicMock(spec=ft.PageResizeEvent, width=width))
        for screen, panel, controls in (
            ("accounts", view.accounts_panel, [view.account_save]),
            ("categories", view.categories_panel, [view.category_save]),
            ("budgets", None, [view.budgets.add, view.budgets.history]),
        ):
            view._navigate(screen)
            assert view.body.width is not None
            if panel is not None:
                assert panel.border is None and panel.padding is None
                assert panel.width == panel_width
                assert isinstance(panel.content, ft.Column)
                toolbar = panel.content.controls[0]
            else:
                toolbar = view.budgets.controls[0]
            assert isinstance(toolbar, ft.Container)
            assert toolbar.alignment == ft.Alignment.CENTER_RIGHT
            row = toolbar.content
            assert isinstance(row, ft.Row) and row.wrap
            assert row.alignment == ft.MainAxisAlignment.END
            assert row.controls == controls
            assert row.spacing == row.run_spacing == 8
            assert isinstance(controls[0], ft.Button)
            if screen == "budgets":
                assert isinstance(controls[1], ft.OutlinedButton)
            for button in controls:
                assert button.width == action_width and button.height == 48
                assert button.disabled
        view._navigate("transactions")
        assert view.header_actions.visible
        assert view.header_actions.controls == [
            view.notification_check_button,
            view.notification_check_spinner,
            view.notification_import_button,
            view.operations_filter_toggle,
        ]
        assert not any(
            isinstance(control, ft.Container)
            and isinstance(control.content, ft.Row)
            and view.operations_filter_toggle in control.content.controls
            for control in view.transactions_screen.controls
        )
        view._navigate("home")
        assert not view.header_actions.visible


@pytest.mark.parametrize("width", [320, 360, 800, 1366])
def test_settings_keep_group_frames_and_right_aligned_local_actions(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view._navigate("settings")
    storage, device, home, journal, about = view.settings_screen.controls[:5]
    assert isinstance(storage, ft.Container)
    assert isinstance(device, ft.Container)
    assert isinstance(home, ft.Container)
    assert isinstance(journal, ft.Container)
    assert isinstance(about, ft.Container)
    for section in (storage, device, home, journal, about):
        assert isinstance(section, ft.Container)
        assert section.padding == 16 and section.border_radius == 12
        assert section.border is None
        assert section.bgcolor == ft.Colors.SURFACE_CONTAINER_LOW
    assert view.settings_screen.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
    assert view.ai_section in view.settings_screen.controls
    assert view.ai_section.content is view.ai_panel.control
    assert view.ai_section.border is None
    assert view.ai_section.bgcolor == ft.Colors.SURFACE_CONTAINER_LOW
    assert view.ai_section.border_radius == 12
    assert view.ai_section.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
    assert view.ai_panel.control.tile_padding == 16
    assert isinstance(storage.content, ft.Column)
    assert isinstance(device.content, ft.Column)
    assert isinstance(home.content, ft.Column)
    assert isinstance(journal.content, ft.Column)
    home_heading = home.content.controls[0]
    assert isinstance(home_heading, ft.Text)
    assert home_heading.value == view.tr("home_section")
    assert home.content.controls[1] is view.home_budgets_toggle
    assert view.operating_surface in home.content.controls
    assert isinstance(home.content.controls[2], ft.Divider)
    beancount = view.settings_screen.controls[
        view.settings_screen.controls.index(view.ai_section) + 1
    ]
    assert isinstance(beancount, ft.Container) and isinstance(beancount.content, ft.Column)
    assert beancount.padding == 16 and beancount.border_radius == 12
    assert beancount.key == ft.ScrollKey(finance.BEANCOUNT_SECTION_KEY)
    beancount_heading, switch, viewer_entry, divider, engine = beancount.content.controls
    assert isinstance(beancount_heading, ft.Text)
    assert beancount_heading.value == view.tr("beancount_section")
    assert isinstance(switch, ft.MergeSemantics)
    assert switch.content is view.beancount_toggle_tile
    assert view.beancount_toggle_tile.toggle_inputs
    assert view.beancount_toggle_tile.trailing is view.beancount_toggle
    assert view.beancount_toggle_tile.subtitle is view.beancount_help
    assert viewer_entry is view.journal_viewer_open
    assert isinstance(divider, ft.Divider)
    assert isinstance(engine, ft.MergeSemantics)
    assert engine.content is view.new_engine_toggle_tile
    after = view.settings_screen.controls[view.settings_screen.controls.index(beancount) + 1]
    assert isinstance(after, ft.Row) and after.controls == [view.diagnostics_toggle]
    assert view.operating_currencies not in beancount.content.controls
    journal_heading = journal.content.controls[0]
    assert isinstance(journal_heading, ft.Text)
    assert journal_heading.value == view.tr("journal_defaults")
    assert view.home_budgets_toggle not in device.content.controls
    assert view.beancount_toggle_tile not in journal.content.controls
    for root, groups in (
        (
            storage.content.controls,
            [[view.select_button, view.reload_button], [view.backup_clean_button]],
        ),
        (
            device.content.controls,
            [[view.timezone_save]],
        ),
        (
            journal.content.controls,
            [[view.default_account_save], [view.default_fee_save]],
        ),
        (home.content.controls, [[view.operating_cancel, view.operating_save]]),
    ):
        for buttons in groups:
            row = next(
                item.content
                for item in root
                if isinstance(item, ft.Container)
                and isinstance(item.content, ft.Row)
                and item.content.controls == buttons
            )
            assert row.alignment == ft.MainAxisAlignment.END and row.wrap


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_settings_selectors_share_bounded_field_layout(
    navigation: tuple[FinanceView, MagicMock], language: str
) -> None:
    view, _page = navigation
    view.language = language
    view._refresh_labels()
    device = view.settings_screen.controls[1]
    home = view.settings_screen.controls[2]
    journal = view.settings_screen.controls[3]
    assert isinstance(device, ft.Container) and isinstance(device.content, ft.Column)
    assert isinstance(home, ft.Container) and isinstance(home.content, ft.Column)
    assert isinstance(journal, ft.Container) and isinstance(journal.content, ft.Column)
    device_items = device.content.controls
    home_items = home.content.controls
    journal_items = journal.content.controls
    device_headings = [item.value for item in device_items if isinstance(item, ft.Text)]
    home_headings = [item.value for item in home_items if isinstance(item, ft.Text)]
    journal_headings = [item.value for item in journal_items if isinstance(item, ft.Text)]
    assert view.tr("device_settings") in device_headings
    assert home_headings[0] == view.tr("home_section")
    assert view.tr("home_currencies_help") in home_headings
    assert view.operating_surface in home_items
    assert view.tr("journal_defaults") in journal_headings
    fields = [
        item
        for item in device_items + journal_items
        if isinstance(item, ft.Container) and isinstance(item.content, ft.Row) and item.width == 480
    ]
    assert len(fields) == 7
    rows = [field.content for field in fields]
    assert all(isinstance(row, ft.Row) for row in rows)
    assert [field_of(unwrapped(row.controls[0])) for row in rows if isinstance(row, ft.Row)][
        :5
    ] == [
        view.language_choice,
        view.color_theme_choice,
        view.theme_choice,
        view.motion_field,
        view.timezone_choice,
    ]
    assert isinstance(fields[5].content, ft.Row)
    assert field_of(fields[5].content.controls[0]) is view.default_account
    assert fields[6].content is view.default_fee_row
    ai_fields = [
        item
        for item in view.ai_panel.form.controls
        if isinstance(item, ft.Container) and isinstance(item.content, ft.Row) and item.width == 480
    ]
    ai_rows = [field.content for field in ai_fields]
    assert all(isinstance(row, ft.Row) for row in ai_rows)
    assert [field_of(row.controls[0]) for row in ai_rows if isinstance(row, ft.Row)] == [
        view.ai_panel.provider,
        view.ai_panel.key,
        *view.ai_panel.models.values(),
    ]
    assert view.ai_panel.key.expand is True
    assert view.ai_panel.key.password
    for width in (320, 360, 800, 1366):
        view._apply_layout(width)
        assert fields[6].content is view.default_fee_row


def test_settings_refresh_preserves_expanded_sections_and_drafts(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, _page = navigation
    view._navigate("settings")
    view.ai_panel.control.expanded = True
    view.ai_panel.key.value = "draft"
    view.operating_currencies.value = "EUR"
    view.timezone_choice.text = "Europe/Kyiv"

    view._refresh_labels()
    view._apply_layout(320)
    view._apply_layout(1366)

    assert view.ai_section.content is view.ai_panel.control
    assert view.ai_panel.control.expanded
    assert view.operating_currencies.value == "EUR"
    assert view.ai_panel.key.value == "draft"
    assert view.timezone_choice.text == "Europe/Kyiv"
    assert view.operating_cancel.on_click == view._reset_operating_currencies
    assert view.operating_save.on_click == view._save_operating_currencies


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize(
    "screen", ["home", "transactions", "accounts", "categories", "reports", "budgets"]
)
def test_mobile_more_settings_opens_separate_view_and_back_restores_screen(
    navigation: tuple[FinanceView, MagicMock], language: str, screen: str
) -> None:
    view, page = navigation
    view.language = language
    view._navigate(screen)
    item = view.overflow_menu.items[-1]
    assert item.content == view.tr("nav_settings")
    assert item.icon == ft.Icons.SETTINGS_OUTLINED
    assert [item.tooltip for item in view.bottom_buttons] == [
        ft.Tooltip(view.tr(key), exclude_from_semantics=True)
        for key in ("nav_home", "nav_transactions", "budget_title", "nav_reports")
    ]
    assert item.on_click is not None
    cast(Callable[[object], object], item.on_click)(MagicMock(control=item))
    assert view.current_screen == "settings"
    assert view.screen_host.content is view.settings_screen
    assert view.screen_history[view.history_index - 1] == screen
    assert page.bottom_appbar is view.navigation_bar
    assert page.floating_action_button is None
    assert view.overflow_menu.visible
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible
    assert view._compact_selected_index() == 4
    assert view.more_semantics.selected
    assert all(not semantics.selected for semantics in view.bottom_semantics)

    assert view._back()
    assert view.current_screen == screen
    assert page.bottom_appbar is view.navigation_bar
    assert page.floating_action_button is None
    assert view.overflow_menu.visible
    if screen in {"accounts", "categories"}:
        assert view._selected_index() == 4
    else:
        assert view._compact_selected_index() == view._selected_index()


@pytest.mark.parametrize("width", [320, 599, 600, 800, 1023, 1024, 1366])
def test_settings_destination_follows_layout_width(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view._apply_layout(width)
    compact = width <= 599
    assert view.overflow_menu.visible == compact
    assert not view.navigation_back.visible
    assert len(view.bottom_buttons) == 4
    assert len(view.nav_rail.destinations) == 7
    assert view.nav_rail.destinations[-1].label == view.tr("nav_settings")
    if compact:
        assert page.bottom_appbar is view.navigation_bar
    else:
        assert page.bottom_appbar is None
        assert isinstance(view.controls[0], ft.Container)
        assert view.controls[0].content is view.nav_rail
        assert view.controls[0].bgcolor == ft.Colors.SECONDARY_FIXED
        view.nav_rail.selected_index = 6
        view._rail_changed(MagicMock(control=view.nav_rail))
        assert view.current_screen == "settings"
        assert view.nav_rail.selected_index == 6
        assert not view.overflow_menu.visible and not view.navigation_back.visible


def test_settings_resize_preserves_return_screen_and_unsaved_preferences(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    view._navigate("reports")
    view.report_period.value = "custom"
    view.report_start.occurred.value = "10/"
    view._navigate("settings")
    view.operating_currencies.value = "EUR USD draft"
    view.timezone_choice.value = "Europe/Kyiv"
    for width in (800, 390, 1366, 599, 600, 390):
        page.width = width
        view._apply_layout(width)
        view._refresh_labels()
        assert view.current_screen == "settings"
        assert view.screen_host.content is view.settings_screen
        assert view.nav_rail.selected_index == 6
        assert view._compact_selected_index() == 4
        assert page.bottom_appbar is (view.navigation_bar if width <= 599 else None)
        assert not view.navigation_back.visible
        assert not view.navigation_forward.visible
        assert view.overflow_menu.visible == (width <= 599)
        assert view.operating_currencies.value == "EUR USD draft"
        assert view.timezone_choice.value == "Europe/Kyiv"
        assert view.screen_history[view.history_index - 1] == "reports"
    view._navigate("settings")
    assert view.screen_history[view.history_index - 1] == "reports"
    assert view._back()
    assert view.current_screen == "reports"
    assert view.report_period.value == "custom"
    assert view.report_start.occurred.value == "10/"
    assert page.bottom_appbar is view.navigation_bar


@pytest.mark.parametrize(
    "index,screen", list(enumerate(("home", "transactions", "budgets", "reports")))
)
def test_bottom_bar_still_navigates_to_each_primary_screen(
    navigation: tuple[FinanceView, MagicMock], index: int, screen: str
) -> None:
    view, _ = navigation
    click(view.bottom_buttons[index])
    assert view.current_screen == screen
    assert view._compact_selected_index() == index
    assert view.overflow_menu.visible
    assert view.bottom_semantics[index].selected
    assert not view.more_semantics.selected


def test_bottom_selection_updates_existing_indicators(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, _ = navigation
    contents = tuple(button.content for button in view.bottom_buttons)

    for index in (1, 3, 1, 3):
        click(view.bottom_buttons[index])
        selected = [
            item_index
            for item_index, button in enumerate(view.bottom_buttons)
            if isinstance(button.content, ft.Column)
            and isinstance(button.content.controls[0], ft.Container)
            and button.content.controls[0].bgcolor is not None
        ]
        assert selected == [index]
        assert all(
            button.content is content
            for button, content in zip(view.bottom_buttons, contents, strict=True)
        )


@pytest.mark.parametrize(("before", "after"), [(5, 1), (1, 5)])
@pytest.mark.parametrize("return_with_back", [False, True])
def test_remounted_home_and_navigation_patches_match_client(
    navigation: tuple[FinanceView, MagicMock],
    before: int,
    after: int,
    return_with_back: bool,
) -> None:
    view, _ = navigation
    view.home_activity.controls = [ft.Text(f"old {i}") for i in range(before)]
    wrapper = ft.Column([view.body, view.navigation_bar])
    encode = configure_encode_object_for_msgpack(ft.BaseControl)
    client = msgpack.unpackb(msgpack.packb(wrapper, default=encode), strict_map_key=False)

    def update() -> None:
        patch, _, _ = ObjectPatch.from_diff(wrapper, wrapper, ft.BaseControl)
        operations = msgpack.unpackb(
            msgpack.packb(patch.patch, default=encode), strict_map_key=False
        )
        for operation in operations:
            target = client
            for part in operation["path"][:-1]:
                target = target[part]
            key = operation["path"][-1]
            if operation["op"] == "add":
                if isinstance(target, list):
                    target.insert(key, operation["value"])
                else:
                    target[key] = operation["value"]
            elif operation["op"] == "remove":
                del target[key]
            elif operation["op"] == "replace":
                target[key] = operation["value"]
            else:
                pytest.fail(f"Unexpected navigation patch operation: {operation['op']}")

    click(view.bottom_buttons[1])
    update()
    view.home_activity.controls = [ft.Text(f"new {i}") for i in range(after)]
    if return_with_back:
        assert view._back()
    else:
        click(view.bottom_buttons[0])
    update()

    home = client["controls"][0]["controls"][-1]["content"]["content"]
    assert [row["value"] for row in home["controls"][4]["controls"]] == [
        f"new {i}" for i in range(after)
    ]
    slots = client["controls"][1]["content"]["controls"]
    tabs = slots[:2] + slots[3:]  # the add button is in the middle
    assert [item["content"]["content"]["selected"] for item in tabs] == [True, False, False, False]
    assert [
        item["content"]["content"]["content"]["content"]["controls"][0].get("bgcolor") is not None
        for item in tabs
    ] == [True, False, False, False]


def test_remounted_navigation_controls_dispatch_in_a_flet_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        connection = MagicMock()
        encode = configure_encode_object_for_msgpack(ft.BaseControl)
        connection.send_message.side_effect = lambda message: msgpack.packb(message, default=encode)
        session = Session(connection)
        session.page.width = 390
        session.page.platform = ft.PagePlatform.ANDROID
        msgpack.packb(session.get_page_patch(), default=encode)
        monkeypatch.setattr(FinanceView, "did_mount", lambda _: None)
        # This session's loop closes before a queued scroll could run.
        monkeypatch.setattr(FinanceView, "_start_visit_at_top", lambda _: None)
        view = FinanceView()
        view.startup_complete = True
        session.page.add(view)
        view._apply_layout(390)
        session.page.update()

        for index in (1, 0, 1, 0):
            await session.dispatch_event(view.bottom_buttons[index]._i, "click", None)
            assert view.current_screen == ("transactions" if index == 1 else "home")
            assert view.bottom_semantics[index].selected
        await session.dispatch_event(view.home_transactions_open._i, "click", None)
        assert view.current_screen == "transactions"

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize("primary", ["home", "transactions", "budgets", "reports"])
@pytest.mark.parametrize("tab", [0, 1])
def test_compact_management_menu_returns_to_previous_primary_screen(
    navigation: tuple[FinanceView, MagicMock], language: str, primary: str, tab: int
) -> None:
    view, page = navigation
    view.language = language
    view._navigate(primary)
    view.budgets.month = date(2026, 2, 1)
    view.budgets.category_id = "Expenses:Food"
    assert view.overflow_menu.visible
    assert not view.more_semantics.selected
    assert isinstance(view.overflow_menu.tooltip, ft.Tooltip)
    assert view.overflow_menu.tooltip.message == view.tr("nav_more")
    assert [item.data for item in view.overflow_menu.items] == [
        "accounts",
        "categories",
        None,
        "settings",
    ]
    assert [item.content for item in view.overflow_menu.items] == [
        view.tr("accounts_title"),
        view.tr("categories_title"),
        None,
        view.tr("nav_settings"),
    ]
    item = view.overflow_menu.items[tab]
    assert item.on_click is not None
    cast(Callable[[object], object], item.on_click)(MagicMock(control=item))
    screen = "categories" if tab else "accounts"
    assert view.current_screen == screen
    assert view.screen_host.content is getattr(view, f"{screen}_screen")
    assert view.screen_history[view.history_index - 1] == primary
    assert view.overflow_menu.visible
    assert view._compact_selected_index() == 4
    assert view.more_semantics.selected
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible
    assert page.bottom_appbar is view.navigation_bar
    assert page.floating_action_button is None
    view._navigate("settings")
    assert view._back()
    assert view.current_screen == screen
    assert view.screen_history[view.history_index - 1] == primary
    for width in (800, 390, 1366, 599, 600, 390):
        page.width = width
        view._apply_layout(width)
        view._refresh_labels()
        assert view.current_screen == screen
        assert not view.navigation_back.visible
        assert not view.navigation_forward.visible
        assert view.nav_rail.selected_index == 4 + tab
        assert page.bottom_appbar is (view.navigation_bar if width <= 599 else None)
        assert view.overflow_menu.visible == (width <= 599)
        assert view._compact_selected_index() == 4
    assert view._back()
    assert view.current_screen == primary
    assert page.bottom_appbar is view.navigation_bar
    index = view._compact_selected_index()
    assert index is not None
    assert view.bottom_buttons[index].tooltip == ft.Tooltip(
        view.tr("budget_title" if primary == "budgets" else f"nav_{primary}"),
        exclude_from_semantics=True,
    )
    assert view.budgets.month == date(2026, 2, 1)
    assert view.budgets.category_id == "Expenses:Food"


def test_rail_settings_resizes_into_mobile_settings_with_back_navigation(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    page.width = 1366
    view._apply_layout(page.width)
    view._navigate("categories")
    view.nav_rail.selected_index = 6
    view._rail_changed(MagicMock(control=view.nav_rail))
    page.width = 390
    view._apply_layout(page.width)
    assert view.current_screen == "settings"
    assert not view.navigation_back.visible
    assert not view.navigation_forward.visible
    assert page.bottom_appbar is view.navigation_bar
    assert view._back()
    assert view.current_screen == "categories"
    assert view._selected_index() == 4
    assert not view.navigation_back.visible and page.bottom_appbar is view.navigation_bar


@pytest.mark.parametrize("first,second", [("accounts", "categories"), ("categories", "accounts")])
def test_management_back_restores_previous_secondary_screen_after_resizing(
    navigation: tuple[FinanceView, MagicMock], first: str, second: str
) -> None:
    view, page = navigation
    view._navigate("budgets")
    page.width = 1366
    view._navigate(first)
    first_panel = getattr(view, f"{first}_panel")
    view._navigate(second)
    assert view.screen_history[: view.history_index] == ["home", "budgets", first]
    for width in (390, 800, 1366, 390):
        page.width = width
        view._apply_layout(width)
        assert view.current_screen == second
        assert view.screen_host.content is getattr(view, f"{second}_screen")
        assert view.nav_rail.selected_index == (4 if second == "accounts" else 5)
        assert view._compact_selected_index() == 4
    view._navigate("settings")
    assert view._back()
    assert view.screen_history[: view.history_index] == ["home", "budgets", first]
    assert view._back()
    assert view.current_screen == first
    restored = view.screen_host.content
    assert isinstance(restored, ft.Column) and restored.controls == [first_panel]
    assert not view.navigation_back.visible
    assert view._back()
    assert view.current_screen == "budgets"
    assert page.bottom_appbar is view.navigation_bar
    assert view.screen_history[view.history_index - 1] == "home"


@pytest.mark.parametrize("width", [390, 1366])
def test_budget_report_opens_from_navigation_and_returns_without_losing_state(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    budgets = view.budgets
    budgets.month = date(2026, 2, 1)
    budgets.category_id = "Expenses:Food"
    budgets.currency.value = "USD"
    budgets.overspent.value = True
    view._navigate("reports")
    overview = view.report_overview
    view.report_period.value = "custom"
    view.report_start.occurred.value = "10/"
    page.run_task.reset_mock()
    assert view.reports_screen.controls == [view.report_overview]
    assert not hasattr(view, "budgets_button")
    if width <= 599:
        click(view.bottom_buttons[2])
    else:
        view.nav_rail.selected_index = 2
        view._rail_changed(MagicMock(control=view.nav_rail))
    assert page.run_task.call_args_list == [call(budgets.refresh), call(view._scroll_to_top)]
    for resized_width in (width, 800, 390, 1366, 599, 600):
        page.width = resized_width
        view._apply_layout(resized_width)
        view._refresh_labels()
        assert view.current_screen == "budgets"
        assert view.screen_host.content is view.budgets_screen
        assert view.budgets_screen.controls == [budgets]
        assert view.budgets is budgets
        assert budgets.month == date(2026, 2, 1)
        assert budgets.category_id == "Expenses:Food"
        assert budgets.currency.value == "USD"
        assert budgets.overspent.value
        assert view.nav_rail.selected_index == 2
        assert view._compact_selected_index() == 2
        assert view._selected_index() == 2
        assert view.budgets_screen.controls == [budgets]
        assert len(view.nav_rail.destinations) == 7
        assert len(view.bottom_buttons) == 4
        assert view.screen_host.padding == (
            None if resized_width <= 599 else ft.Padding.only(bottom=96)
        )
        assert page.bottom_appbar is (view.navigation_bar if resized_width <= 599 else None)
        view._navigate("home")
        view._navigate("budgets")
        view._navigate("settings")
        assert view.screen_history[view.history_index - 1] == "budgets"
        assert view._compact_selected_index() == 4
        assert view.nav_rail.selected_index == 6
        view._back()
        assert view.current_screen == "budgets"
    page.width = 390
    view._apply_layout(page.width)
    click(view.bottom_buttons[3])
    assert view.current_screen == "reports"
    assert view.screen_host.content is view.reports_screen
    assert view.report_overview is overview
    assert view.report_period.value == "custom"
    assert view.report_start.occurred.value == "10/"
    click(view.bottom_buttons[2])
    assert view.current_screen == "budgets"
    assert budgets.month == date(2026, 2, 1)
    assert budgets.category_id == "Expenses:Food"
    view._navigate("categories")
    assert view.screen_host.content is view.categories_screen
    assert not hasattr(view, "accounting_tabs")
    assert view.nav_rail.selected_index == 5
    assert view._compact_selected_index() == 4


@pytest.mark.parametrize("width", [600, 800, 1366])
@pytest.mark.parametrize(
    "index,screen",
    list(
        enumerate(
            ("home", "transactions", "budgets", "reports", "accounts", "categories", "settings")
        )
    ),
)
def test_sidebar_order_and_screen_selection(
    navigation: tuple[FinanceView, MagicMock], width: int, index: int, screen: str
) -> None:
    view, page = navigation
    page.width = width
    view._apply_layout(width)
    assert [item.label for item in view.nav_rail.destinations] == [
        view.tr(key)
        for key in (
            "nav_home",
            "nav_transactions",
            "budget_title",
            "nav_reports",
            "accounts_title",
            "categories_title",
            "nav_settings",
        )
    ]
    view.nav_rail.selected_index = index
    view._rail_changed(MagicMock(control=view.nav_rail))
    assert view.current_screen == screen
    assert view.nav_rail.selected_index == view._selected_index() == index
    assert not view.overflow_menu.visible
    assert view.budgets_screen.controls == [view.budgets]


@pytest.mark.parametrize("width", [600, 1366])
def test_sidebar_budget_entry_preserves_state(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view._navigate("budgets")
    budgets = view.budgets
    budgets.month = date(2026, 2, 1)
    budgets.category_id = "Expenses:Food"
    budgets.currency.value = "USD"
    budgets.overspent.value = True
    view._navigate("home")
    view.nav_rail.selected_index = 2
    view._rail_changed(MagicMock(control=view.nav_rail))
    assert view.current_screen == "budgets"
    assert view.screen_host.content is view.budgets_screen
    assert view.nav_rail.selected_index == 2
    assert view.budgets is budgets
    assert budgets.month == date(2026, 2, 1)
    assert budgets.category_id == "Expenses:Food"
    assert budgets.currency.value == "USD"
    assert budgets.overspent.value


@pytest.mark.parametrize("width", [390, 599, 600, 800, 1366])
def test_home_keeps_scroll_clearance_for_floating_action(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    activity = ft.Text("Final synthetic transaction")
    view.home_activity.controls = [activity]
    for screen in ("home", "transactions", "settings", "home"):
        view._navigate(screen)
    assert view.screen_host.content is view.home_screen
    assert view.screen_host.padding == (ft.Padding.only(bottom=96) if width >= 600 else None)
    assert view.body.scroll == ft.ScrollMode.AUTO
    assert page.floating_action_button is (view.fab if width >= 600 else None)
    assert view.home_activity.controls == [activity]


@pytest.mark.parametrize("width", [390, 599, 600, 800, 1366])
@pytest.mark.parametrize("tab", [0, 1])
def test_accounting_keeps_scroll_clearance_for_both_tabs(
    navigation: tuple[FinanceView, MagicMock], width: int, tab: int
) -> None:
    view, page = navigation
    page.width = width
    screen = "categories" if tab else "accounts"
    view._navigate(screen)
    assert view.screen_host.content is getattr(view, f"{screen}_screen")
    expected_padding = ft.Padding.only(bottom=96) if width >= 600 else None
    assert view.screen_host.padding == expected_padding
    assert view.body.scroll == ft.ScrollMode.AUTO
    assert page.floating_action_button is (view.fab if width >= 600 else None)
    view._navigate("settings")
    view._back()
    assert view.current_screen == screen
    assert view.screen_host.padding == expected_padding


@pytest.mark.parametrize("width", [390, 599, 600, 800, 1366])
@pytest.mark.parametrize("diagnostics", [False, True])
def test_settings_clearance_follows_floating_action_visibility(
    navigation: tuple[FinanceView, MagicMock], width: int, diagnostics: bool
) -> None:
    view, page = navigation
    page.width = width
    view.diagnostics.controls = [ft.Text("Synthetic diagnostics")]
    view._navigate("settings")
    if diagnostics:
        view._diagnostics(MagicMock())
    assert view.screen_host.content is view.settings_screen
    assert view.diagnostics.visible == diagnostics
    assert view.screen_host.padding == (ft.Padding.only(bottom=96) if width >= 600 else None)
    assert view.body.scroll == ft.ScrollMode.AUTO
    assert page.floating_action_button is (view.fab if width >= 600 else None)


def test_screen_clearance_updates_on_resize_and_does_not_accumulate(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    for width in (1366, 390, 599, 600, 800, 390):
        page.width = width
        for screen in ("accounts", "settings", "reports", "budgets", "transactions", "home"):
            view._navigate(screen)
            view._apply_layout(width)
            view._refresh_labels()
            expected = (
                ft.Padding.only(bottom=96)
                if screen in {"home", "budgets", "accounts", "settings"} and width >= 600
                else None
            )
            assert view.screen_host.padding == expected
            view._refresh()
            assert view.screen_host.padding == expected


@pytest.mark.parametrize("width", [360, 800, 1366])
def test_open_inbox_owns_the_screen_and_hides_adding_operations(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view.notification_supported = view.notification_opted_in = True
    view.startup_complete = True
    inbox = view.notification_inbox = MagicMock(control=ft.Column(expand=True))
    inbox.pending_count.return_value = 0
    view._navigate("transactions")
    header = view.body.controls[0]
    operations_fab = page.floating_action_button
    assert header is view.screen_header and header.visible
    assert view.body.scroll == ft.ScrollMode.AUTO and not view.transactions_screen.expand

    view._navigate("transactions", notification_inbox=True)
    view._apply_layout(width)
    view._refresh()
    assert view.transactions_screen.controls == [inbox.control]
    # Only the inbox's own list scrolls, under its fixed app bar and tabs.
    assert view.body.scroll is None and view.transactions_screen.expand
    assert not header.visible
    assert page.floating_action_button is None

    view._navigate("transactions")
    assert header.visible and view.body.scroll == ft.ScrollMode.AUTO
    assert not view.transactions_screen.expand
    assert page.floating_action_button is operations_fab


def test_leaving_the_inbox_or_pausing_writes_what_waits_behind_undo(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    view.notification_supported = view.notification_opted_in = True
    view.startup_complete = True
    inbox = view.notification_inbox = MagicMock(control=ft.Column(expand=True))
    inbox.pending_count.return_value = 0

    view._navigate("transactions", notification_inbox=True)
    view._refresh()
    view._apply_layout(page.width)
    inbox.leave.assert_not_called()
    # A transient focus loss, such as a permission prompt, keeps Undo available.
    for state in (ft.AppLifecycleState.INACTIVE, ft.AppLifecycleState.SHOW):
        view._notification_lifecycle_changed(MagicMock(state=state))
    inbox.leave.assert_not_called()
    for state in (
        ft.AppLifecycleState.HIDE,
        ft.AppLifecycleState.PAUSE,
        ft.AppLifecycleState.DETACH,
    ):
        inbox.leave.reset_mock()
        view._notification_lifecycle_changed(MagicMock(state=state))
        inbox.leave.assert_called_once_with()

    for leave in (
        lambda: view._navigate("settings"),
        lambda: view._navigate("transactions"),
        view._back,
    ):
        view._navigate("transactions", notification_inbox=True)
        inbox.leave.reset_mock()
        leave()
        assert not view._inbox_shown()
        inbox.leave.assert_called()


def test_every_new_visit_starts_at_the_top_of_the_shared_scroll_view(
    navigation: tuple[FinanceView, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    view, page = navigation
    page.width = 390
    view.notification_supported = view.notification_opted_in = True
    view.startup_complete = True

    def scrolls() -> int:
        count = page.run_task.call_args_list.count(call(view._scroll_to_top))
        page.run_task.reset_mock()
        return count

    view._navigate("settings")
    assert scrolls() == 1
    click(view.bottom_buttons[1])
    assert view.current_screen == "transactions" and scrolls() == 1
    click(view.bottom_buttons[1])
    assert scrolls() == 0
    # The inbox shares the Operations screen but is a different page.
    view._navigate("transactions", notification_inbox=True)
    assert scrolls() == 1
    click(view.bottom_buttons[1])
    assert not view.notification_inbox_open and scrolls() == 1
    assert view._back() and scrolls() == 1
    assert view._forward() and scrolls() == 1

    scroll = AsyncMock()
    monkeypatch.setattr(view.body, "scroll_to", scroll)
    asyncio.run(view._scroll_to_top())
    scroll.assert_awaited_once_with(offset=0, duration=0)
    error = MagicMock()
    monkeypatch.setattr(view, "_error", error)
    failure = RuntimeError("Synthetic scroll failure")
    scroll.side_effect = failure
    asyncio.run(view._scroll_to_top())
    error.assert_called_once_with(failure, notify=True)


def test_phone_bar_has_the_add_button_in_the_middle(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    slots = view.navigation_row.controls
    assert len(slots) == 5 and all(slot.expand == 1 for slot in slots)
    assert slots[2] is view.bottom_add_slot
    assert [button.data for button in view.bottom_buttons] == [
        "home",
        "transactions",
        "budgets",
        "reports",
    ]
    add = view.bottom_add
    assert add.key == finance.navigation_key("add")
    assert add.on_click == view._new_transaction
    assert (add.width, add.height, add.border_radius) == (60, 48, 16)
    assert add.ink and add.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
    # Only the button takes taps, and it is a plus without text.
    assert view.bottom_add_slot.on_click is None
    assert isinstance(add.content, ft.Icon) and add.content.icon == ft.Icons.ADD
    assert view.bottom_add_semantics.label == view.tr("add_transaction")
    assert add.tooltip == ft.Tooltip(view.tr("add_transaction"), exclude_from_semantics=True)
    view._build_navigation()
    view._apply_layout(360)
    assert view.bottom_add is add and view.navigation_row.controls[2] is view.bottom_add_slot
    for screen in finance.RAIL_DESTINATIONS:
        view._navigate(screen)
        assert page.floating_action_button is None
        assert page.bottom_appbar is view.navigation_bar


def test_bar_add_button_is_disabled_without_a_journal_and_stays_in_place(
    navigation: tuple[FinanceView, MagicMock], tmp_path: Path
) -> None:
    view, _page = navigation
    assert view.bottom_add.disabled and view.bottom_add.opacity == 0.38
    view._set_fab_ready(True)
    assert not view.bottom_add.disabled and view.bottom_add.opacity == 1
    # A refused or lost journal cannot be written, on Settings too.
    view.lost = JournalRef(str(tmp_path), FILENAME)
    view._set_fab_ready(True)
    assert view.bottom_add.disabled and view.bottom_add.opacity == 0.38
    assert view.bottom_add.visible and view.bottom_add_slot.visible


def test_more_is_the_last_control_of_the_phone_header(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    header = view.screen_header.content
    assert isinstance(header, ft.Row) and header.controls[-1] is view.more_slot
    assert view.more_slot.content is view.more_semantics
    assert view.more_semantics.content is view.overflow_menu
    assert view.more_slot not in view.navigation_row.controls
    # The icon has no text, so the name is set for screen readers.
    assert view.more_semantics.button
    assert view.more_semantics.label == view.tr("nav_more")
    assert view.overflow_menu.menu_position == ft.PopupMenuPosition.UNDER
    for screen in ("home", "transactions", "accounts", "settings"):
        view._navigate(screen)
        assert view.more_semantics.visible
        assert view.screen_header.padding == ft.Padding.only(left=20, right=8, top=8, bottom=8)
    # No tab is selected on a screen that More opens.
    assert not any(semantics.selected for semantics in view.bottom_semantics)
    assert view.more_semantics.selected
    page.width = 1280
    view._apply_layout(1280)
    assert not view.more_semantics.visible and not view.overflow_menu.visible
    assert view.screen_header.padding == ft.Padding.symmetric(horizontal=20, vertical=16)
    assert page.floating_action_button is view.fab


@pytest.mark.parametrize("width", [390, 1280])
def test_only_a_floating_add_button_needs_scroll_clearance(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    page.width = width
    view._apply_layout(width)
    view._navigate("home")
    expected = None if width == 390 else ft.Padding.only(bottom=96)
    assert view.screen_host.padding == expected
    assert view.report_balances_frame.padding == expected
    assert view.operations_pager_frame.padding == expected


def mount(view: FinanceView, page: MagicMock, platform: ft.PagePlatform, width: int) -> None:
    page.platform, page.web, page.width = platform, False, width
    page.views = [ft.View()]
    view.did_mount()


@pytest.mark.parametrize("width", [600, 1280])
def test_desktop_adds_from_a_header_that_stays_outside_the_scrolling_body(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.LINUX, width)
    main = view.main
    view.did_mount()
    assert view.main is main and main.controls == [view.screen_header, view.body]
    assert main.expand and view.screen_header not in view.body.controls
    assert view.controls[-1] is main
    assert view.header_add.on_click == view._new_transaction
    assert view.header_add.icon == ft.Icons.ADD and view.header_add.height == 40
    # The style's own elevation would otherwise be replaced by the button's.
    assert view.header_add.elevation == 0
    for screen in finance.RAIL_DESTINATIONS:
        view._navigate(screen)
        assert view.header_add.visible, screen
        assert page.floating_action_button is None
        assert view.screen_header.height == 72
        assert view.screen_header.padding == ft.Padding.symmetric(horizontal=20)
        assert view.screen_host.padding is None
        assert view.report_balances_frame.padding is None
        assert view.operations_pager_frame.padding is None
    header = view.screen_header.content
    assert isinstance(header, ft.Row) and header.controls[-2] is view.header_add


def test_narrow_desktop_window_adds_from_the_bar_until_it_is_widened(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.WINDOWS, 1280)
    for width in (480, 1280, 599):
        page.width = width
        view._apply_layout(width)
        narrow = width < 600
        assert view.header_add.visible != narrow
        assert page.floating_action_button is None
        assert page.bottom_appbar is (view.navigation_bar if narrow else None)
        assert view.screen_header.height == (None if narrow else 72)
        assert view.controls[-1] is view.main


@pytest.mark.parametrize("width", [390, 800, 1366])
def test_touch_screens_keep_the_header_in_the_body_and_the_floating_button(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.ANDROID, width)
    assert view.main is view.body and view.body.controls[0] is view.screen_header
    assert not view.header_add.visible and view.screen_header.height is None
    assert page.floating_action_button is (view.fab if width >= 600 else None)


def test_header_add_button_waits_for_a_journal_and_follows_the_language(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.LINUX, 1280)
    assert view.header_add.visible and view.header_add.disabled
    view._set_fab_ready(True)
    assert not view.header_add.disabled
    view._set_fab_ready(False)
    assert view.header_add.disabled
    for language in ("uk", "en"):
        view.language = language
        view._refresh_labels()
        assert view.header_add.content == view.tr("add_transaction")
        view._apply_layout(1280)
        assert view.header_add.content == view.tr("add_transaction")


def test_header_add_button_is_hidden_while_the_journal_cannot_be_shown(
    navigation: tuple[FinanceView, MagicMock], tmp_path: Path
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.LINUX, 1280)
    view.lost = JournalRef(str(tmp_path), FILENAME)
    view._navigate("home")
    assert not view.header_add.visible and page.floating_action_button is None
    # Settings stays usable, with the button there but disabled.
    view._navigate("settings")
    view._set_fab_ready(True)
    assert view.header_add.visible


@pytest.mark.parametrize(
    "platform,height", [(ft.PagePlatform.LINUX, 40), (ft.PagePlatform.ANDROID, 48)]
)
def test_page_buttons_are_as_high_as_the_header_button_on_desktop(
    navigation: tuple[FinanceView, MagicMock], platform: ft.PagePlatform, height: int
) -> None:
    view, page = navigation
    mount(view, page, platform, 1280)
    for button in (view.account_save, view.category_save, view.budgets.add, view.budgets.history):
        assert button.height == height


@pytest.mark.parametrize("width", [390, 1280])
def test_the_menu_shows_keyboard_focus_only_after_tab(
    navigation: tuple[FinanceView, MagicMock], width: int
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.LINUX, width)
    page._dialogs.controls = []
    buttons = view.bottom_buttons if width < 600 else view.desktop_rail_buttons

    def rings() -> set[float]:
        widths = set()
        for button in buttons:
            assert button.style is not None
            overlay = cast(dict[ft.ControlState, object], button.style.overlay_color)
            # Focus never fills the row, which would read as a second selection.
            assert overlay[ft.ControlState.FOCUSED] == ft.Colors.TRANSPARENT
            side = cast(dict[ft.ControlState, ft.BorderSide], button.style.side)
            widths.add(side[ft.ControlState.FOCUSED].width)
        return widths

    def press(key: str, *, shift: bool = False) -> None:
        view._navigation_key(MagicMock(key=key, shift=shift, ctrl=False, alt=False, meta=False))

    hidden, shown = {0}, {2}
    assert rings() == hidden
    # Arrows move Flutter's focus into the menu; that must not look like a selection.
    press("Arrow Down")
    assert rings() == hidden
    press("Tab")
    assert rings() == shown
    view._navigate("budgets")
    assert rings() == hidden
    press("Tab", shift=True)
    assert rings() == shown
    view._back()
    assert rings() == hidden


def test_a_phone_keeps_its_own_menu_focus(navigation: tuple[FinanceView, MagicMock]) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.ANDROID, 390)
    assert view.bottom_buttons
    for button in view.bottom_buttons:
        assert button.style is not None
        assert button.style.overlay_color is None and button.style.side is None


def test_a_phones_tap_ripple_follows_a_rows_rounded_corners(
    navigation: tuple[FinanceView, MagicMock],
) -> None:
    view, page = navigation
    mount(view, page, ft.PagePlatform.ANDROID, 390)
    menu = view._item_menu(ft.Text("Synthetic"), "Synthetic", [])
    semantics = cast(ft.Semantics, cast(ft.MergeSemantics, menu.content).content)
    ripple = cast(ft.Container, semantics.content)
    assert ripple.ink and ripple.border_radius == 8
