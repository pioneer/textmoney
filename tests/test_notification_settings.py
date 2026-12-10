import asyncio
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Literal, cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import msgpack
import pytest
from flet.controls.object_patch import ObjectPatch
from flet.messaging.protocol import configure_encode_object_for_msgpack
from form_controls import click, click_async

import app.ui.notification_settings as notification_settings
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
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
            on_open_inbox=lambda: None,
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


def _rule_lists(panel: NotificationSettingsPanel) -> list[ft.ReorderableListView]:
    return [
        control for control in panel.rules.controls if isinstance(control, ft.ReorderableListView)
    ]


def _rule_cards(panel: NotificationSettingsPanel) -> list[ft.Container]:
    return [
        card
        for listing in _rule_lists(panel)
        for card in listing.controls
        if isinstance(card, ft.Container)
    ]


def _card_column(card: ft.Container) -> ft.Column:
    """The card's rows, whether or not a tap menu wraps them."""
    content = card.content
    if isinstance(content, ft.ContextMenu):
        assert isinstance(content.content, ft.Semantics)
        surface = content.content.content
        assert isinstance(surface, ft.Container)
        content = surface.content
    assert isinstance(content, ft.Column)
    return content


def _card_header(card: ft.Container) -> ft.Row:
    header = _card_column(card).controls[0]
    assert isinstance(header, ft.Row)
    return header


def _rule_title(card: ft.Container) -> ft.Text:
    return next(control for control in _card_header(card).controls if isinstance(control, ft.Text))


def _rule_switch(card: ft.Container) -> ft.Switch:
    return next(
        control for control in _card_header(card).controls if isinstance(control, ft.Switch)
    )


def _rule_move(card: ft.Container, direction: int) -> ft.IconButton:
    return next(
        control
        for control in _card_header(card).controls
        if isinstance(control, ft.IconButton) and control.data[-1] == direction
    )


def _desktop(panel: NotificationSettingsPanel) -> None:
    panel.mobile_actions = lambda: False
    panel.render()


def _menu(card: ft.Container) -> ft.ContextMenu:
    assert isinstance(card.content, ft.ContextMenu)
    return card.content


def _menu_labels(card: ft.Container) -> list[str | None]:
    """Item labels in order; None marks the divider."""
    labels: list[str | None] = []
    for item in _menu(card).items:
        assert isinstance(item, ft.PopupMenuItem)
        if item.content is None:
            labels.append(None)
            continue
        assert isinstance(item.content, ft.Row)
        text = next(control for control in item.content.controls if isinstance(control, ft.Text))
        labels.append(text.value)
    return labels


def _select(card: ft.Container, label: str) -> None:
    for item, name in zip(_menu(card).items, _menu_labels(card), strict=True):
        if name == label:
            assert isinstance(item, ft.PopupMenuItem) and item.on_click is not None
            cast(Callable[[ft.Event[ft.PopupMenuItem]], None], item.on_click)(
                ft.Event(name="click", control=item)
            )
            return
    raise AssertionError(label)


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
    ("action", "enabled", "badge", "action_icon"),
    [
        ("suggest", True, ft.Colors.TERTIARY_CONTAINER, ft.Icons.POST_ADD),
        ("ignore", False, ft.Colors.ERROR_CONTAINER, ft.Icons.NOTIFICATIONS_OFF),
    ],
)
def test_rule_card_color_codes_action_and_leaves_state_to_the_switch(
    tmp_path: Path,
    action: Literal["suggest", "ignore"],
    enabled: bool,
    badge: ft.Colors,
    action_icon: ft.IconData,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "rule",
            Rule("Name", "bank.app", action, body=Pattern("Paid"), enabled=enabled),
        )
        panel, _bridge = _panel(store)
        card = _rule_cards(panel)[0]
        title = _rule_title(card)
        pill = _card_column(card).controls[1]
        assert isinstance(title, ft.Text) and title.weight == ft.FontWeight.BOLD
        assert isinstance(pill, ft.Container) and pill.bgcolor == badge
        assert pill.on_click is None and isinstance(pill.content, ft.Row)
        icon, label = pill.content.controls
        assert isinstance(icon, ft.Icon) and icon.icon == action_icon
        assert isinstance(label, ft.Text) and label.value == f"notification_rule_{action}"
        assert _rule_switch(card).value is enabled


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
            on_open_inbox=lambda: None,
        )
        asyncio.run(panel.load())

        cards = _rule_cards(panel)
        assert len(cards) == count
        for position, card in enumerate(cards, start=1):
            assert card.border is not None
            assert card.bgcolor is None
            column = _card_column(card)
            assert not any(
                isinstance(control, ft.Text) and control.expand for control in column.controls
            )
            assert not [
                control
                for row in column.controls
                if isinstance(row, ft.Row)
                for control in row.controls
                if isinstance(control, ft.TextButton | ft.IconButton)
            ]
            title = _rule_title(card)
            assert title.value.startswith(f"{position}. ") and not title.selectable
            assert _menu_labels(card)[1:] == [
                "Редагувати",
                "Дублювати",
                "Перемістити вгору",
                "Перемістити вниз",
                None,
                "Видалити",
            ]

        add_rule = next(
            button
            for row in panel.rules.controls
            if isinstance(row, ft.Row)
            for button in row.controls
            if isinstance(button, ft.TextButton) and button.content == "Додати правило"
        )
        assert add_rule.icon == ft.Icons.ADD
        assert add_rule.data == "bank.app"
        assert add_rule.on_click is not None and not add_rule.disabled
    finally:
        store.close()


@pytest.mark.parametrize(
    ("platform", "draggable"),
    [(ft.PagePlatform.ANDROID, True), (ft.PagePlatform.LINUX, False)],
)
def test_rule_reorder_controls_match_platform(
    tmp_path: Path, platform: ft.PagePlatform, draggable: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        for rule_id, name in (("first", "First"), ("second", "Second")):
            store.save_rule(
                rule_id,
                Rule(name, "bank.app", "ignore", body=Pattern("Paid"), enabled=False),
            )
        panel, _bridge = _panel(store)
        panel.page.platform = platform
        panel.render()

        listing = _rule_lists(panel)[0]
        assert not listing.show_default_drag_handles
        assert bool(listing.on_reorder) is draggable
        cards = _rule_cards(panel)
        handles = [
            control
            for card in cards
            for control in _card_header(card).controls
            if isinstance(control, ft.ReorderableDragHandle)
        ]
        assert len(handles) == (2 if draggable else 0)
        assert all(isinstance(card.content, ft.ContextMenu) for card in cards) is draggable
        for handle in handles:
            semantics = handle.content
            assert isinstance(semantics, ft.Semantics) and semantics.exclude_semantics
            assert semantics.label == "notification_settings_rule_drag"
            assert semantics.on_tap is None
            surface = semantics.content
            assert isinstance(surface, ft.Container)
            assert surface.ink and surface.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
            assert surface.on_tap_down is not None and surface.on_click is None
            assert surface.tooltip is None


def test_rule_layout_follows_the_mobile_actions_flag_not_the_platform(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule("rule", Rule("Name", "bank.app", "ignore", body=Pattern("Paid")))
        panel, _bridge = _panel(store)
        panel.page.platform = ft.PagePlatform.LINUX
        panel.mobile_actions = lambda: True
        panel.render()
        assert isinstance(_rule_cards(panel)[0].content, ft.ContextMenu)
        panel.page.platform = ft.PagePlatform.ANDROID
        panel.mobile_actions = lambda: False
        panel.render()
        assert not isinstance(_rule_cards(panel)[0].content, ft.ContextMenu)


def test_desktop_rule_card_has_labeled_icon_buttons_and_no_tap_menu(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        for rule_id in ("first", "second"):
            store.save_rule(
                rule_id, Rule(rule_id.title(), "bank.app", "ignore", body=Pattern("Paid"))
            )
        panel, _bridge = _panel(store)
        _desktop(panel)

        card = _rule_cards(panel)[0]
        header = _card_header(card)
        assert _rule_title(card).selectable
        buttons = [control for control in header.controls if isinstance(control, ft.IconButton)]
        assert [
            (button.tooltip, cast(ft.Icon, button.icon).semantics_label) for button in buttons
        ] == [
            ("notification_settings_rule_move_up", "notification_settings_rule_move_up"),
            ("notification_settings_rule_move_down", "notification_settings_rule_move_down"),
            ("notification_settings_edit", "notification_settings_rule_edit"),
            ("notification_settings_duplicate", "notification_settings_rule_duplicate"),
            ("notification_settings_delete", "notification_settings_rule_delete"),
        ]
        assert header.controls[-1] is _rule_switch(card)
        assert not any(isinstance(control, ft.ContextMenu) for control in header.controls)
        assert card.content is _card_column(card)
        assert buttons[0].disabled and not buttons[1].disabled


def _three_rules(store: NotificationStore) -> None:
    store.set_app_selected("bank.app", True)
    for rule_id in ("first", "second", "third"):
        store.save_rule(rule_id, Rule(rule_id.title(), "bank.app", "ignore", body=Pattern(rule_id)))


def test_mobile_menu_lists_actions_with_edges_disabled_and_delete_last(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)

        cards = _rule_cards(panel)
        assert _menu_labels(cards[1]) == [
            "2. Second",
            "notification_settings_edit",
            "notification_settings_duplicate",
            "notification_settings_move_up",
            "notification_settings_move_down",
            None,
            "notification_settings_delete",
        ]
        menu = _menu(cards[1])
        assert menu.secondary_trigger is None and menu.tertiary_trigger is None
        assert [getattr(item, "disabled", False) for item in menu.items] == [
            True,
            False,
            False,
            False,
            False,
            False,
            False,
        ]
        first, last = (_menu(card).items for card in (cards[0], cards[2]))
        assert cast(ft.PopupMenuItem, first[3]).disabled
        assert not cast(ft.PopupMenuItem, first[4]).disabled
        assert cast(ft.PopupMenuItem, last[4]).disabled
        assert not cast(ft.PopupMenuItem, last[3]).disabled


def test_mobile_menu_actions_act_on_the_chosen_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        opened: list[NotificationRuleEditor] = []
        monkeypatch.setattr(NotificationRuleEditor, "open", lambda editor: opened.append(editor))
        shown = MagicMock()
        monkeypatch.setattr(notification_settings, "show_dialog", shown)

        _select(_rule_cards(panel)[1], "notification_settings_edit")
        assert opened[-1].name.value == "Second" and opened[-1].rule_id == "second"

        _select(_rule_cards(panel)[2], "notification_settings_duplicate")
        assert opened[-1].name.value == "Third" and opened[-1].rule_id != "third"

        _select(_rule_cards(panel)[0], "notification_settings_move_down")
        assert [entry.id for entry in store.rules("bank.app")] == ["second", "first", "third"]
        _select(_rule_cards(panel)[2], "notification_settings_move_up")
        assert [entry.id for entry in store.rules("bank.app")] == ["second", "third", "first"]

        _select(_rule_cards(panel)[1], "notification_settings_delete")
        dialog = shown.call_args.args[1]
        assert len(store.rules("bank.app")) == 3
        asyncio.run(click_async(dialog.actions[0]))
        assert len(store.rules("bank.app")) == 3
        asyncio.run(click_async(dialog.actions[-1]))
        assert [entry.id for entry in store.rules("bank.app")] == ["second", "first"]


def test_delete_confirmation_names_the_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        panel.tr = lambda key, **values: f"{key}:{values.get('name', '')}"
        panel.render()
        shown = MagicMock()
        monkeypatch.setattr(notification_settings, "show_dialog", shown)
        _select(_rule_cards(panel)[1], "notification_settings_delete:")
        assert shown.call_args.args[1].title == "notification_settings_delete_title:Second"


@pytest.mark.parametrize("change", ["changed", "deleted", "busy"])
def test_mobile_menu_refuses_a_stale_or_busy_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        opened = MagicMock()
        monkeypatch.setattr(NotificationRuleEditor, "open", opened)
        shown = MagicMock()
        monkeypatch.setattr(notification_settings, "show_dialog", shown)
        card = _rule_cards(panel)[1]
        if change == "changed":
            store.save_rule("second", Rule("Renamed", "bank.app", "ignore", body=Pattern("x")))
            panel.render()
        elif change == "deleted":
            store.delete_rule("second", expected_revision=store.rule_revision("bank.app"))
            panel.render()
        else:
            panel.busy = True

        before = [entry.id for entry in store.rules("bank.app")]
        for label in (
            "notification_settings_edit",
            "notification_settings_duplicate",
            "notification_settings_move_up",
            "notification_settings_move_down",
            "notification_settings_delete",
        ):
            panel.notice = None
            _select(card, label)
            assert panel.notice == "notification_settings_store_error"
        assert [entry.id for entry in store.rules("bank.app")] == before
        opened.assert_not_called()
        shown.assert_not_called()


def test_busy_panel_disables_every_menu_action(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        panel.busy = True
        panel.render()
        assert all(
            cast(ft.PopupMenuItem, item).disabled
            for item in _menu(_rule_cards(panel)[1]).items
            if getattr(item, "content", None)
        )


def test_mobile_switch_and_handle_stay_outside_the_menu_label(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        card = _rule_cards(panel)[0]
        target = _menu(card).content
        assert isinstance(target, ft.Semantics) and target.container and target.button
        assert target.label == "item_actions"
        surface = target.content
        assert isinstance(surface, ft.Container) and surface.ink
        assert surface.clip_behavior == ft.ClipBehavior.HARD_EDGE
        assert isinstance(_rule_switch(card), ft.Switch)
        assert any(isinstance(c, ft.ReorderableDragHandle) for c in _card_header(card).controls)


def test_rule_list_can_toggle_and_move_rules_directly(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        for rule_id, name in (("first", "First"), ("second", "Second")):
            store.save_rule(
                rule_id,
                Rule(name, "bank.app", "ignore", body=Pattern("Paid"), enabled=False),
            )
        panel, _bridge = _panel(store)
        _desktop(panel)

        first = _rule_cards(panel)[0]
        enabled = _rule_switch(first)
        enabled.value = True
        assert enabled.on_change is not None
        cast(Callable[[ft.Event[ft.Switch]], None], enabled.on_change)(
            ft.Event(name="change", control=enabled)
        )
        assert store.rules("bank.app")[0].rule.enabled
        assert _rule_switch(_rule_cards(panel)[0]).value

        click(_rule_move(_rule_cards(panel)[0], 1))
        assert [entry.id for entry in store.rules("bank.app")] == ["second", "first"]
        assert [_rule_title(card).value for card in _rule_cards(panel)] == [
            "1. Second",
            "2. First",
        ]
        assert panel.notice is None


def test_rule_list_keeps_its_scroll_position_when_a_rule_changes(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _three_rules(store)
        panel, _bridge = _panel(store)
        encode = configure_encode_object_for_msgpack(ft.BaseControl)
        msgpack.packb(panel.rules, default=encode)
        client_id = _rule_lists(panel)[0]._i

        enabled = _rule_switch(_rule_cards(panel)[2])
        enabled.value = False
        assert enabled.on_change is not None
        cast(Callable[[ft.Event[ft.Switch]], None], enabled.on_change)(
            ft.Event(name="change", control=enabled)
        )
        ObjectPatch.from_diff(panel.rules, panel.rules, ft.BaseControl)

        # A new id would replace the list on screen and lose where it was scrolled to.
        assert _rule_lists(panel)[0]._i == client_id


def test_rule_list_drag_reorders_only_through_mobile_handle(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        for rule_id in ("first", "second"):
            store.save_rule(
                rule_id,
                Rule(rule_id.title(), "bank.app", "ignore", body=Pattern("Paid")),
            )
        panel, _bridge = _panel(store)
        listing = _rule_lists(panel)[0]
        assert listing.on_reorder is not None
        assert not listing.show_default_drag_handles
        assert all(card.on_click is None for card in _rule_cards(panel))

        cast(Callable[[object], None], listing.on_reorder)(
            MagicMock(control=listing, old_index=0, new_index=1)
        )
        assert [entry.id for entry in store.rules("bank.app")] == ["second", "first"]


def test_rule_list_cannot_enable_rule_with_missing_mapping_captures(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "draft",
            Rule(
                "Draft",
                "bank.app",
                "suggest",
                body=Pattern("Paid"),
                enabled=False,
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        panel, _bridge = _panel(store)

        switch = _rule_switch(_rule_cards(panel)[0])
        assert switch.disabled and not switch.value


@pytest.mark.parametrize("change", ["toggle", "move"])
def test_rule_list_stale_change_keeps_saved_state_and_reports_failure(
    tmp_path: Path, change: str
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        original = Rule("First", "bank.app", "ignore", body=Pattern("Paid"), enabled=False)
        store.save_rule("first", original)
        store.save_rule("second", Rule("Second", "bank.app", "ignore", body=Pattern("Other")))
        panel, _bridge = _panel(store)
        _desktop(panel)
        card = _rule_cards(panel)[0]
        store.save_rule("first", replace(original, name="Changed elsewhere"))

        if change == "toggle":
            switch = _rule_switch(card)
            switch.value = True
            assert switch.on_change is not None
            cast(Callable[[ft.Event[ft.Switch]], None], switch.on_change)(
                ft.Event(name="change", control=switch)
            )
        else:
            click(_rule_move(card, 1))

        saved = store.rules("bank.app")
        assert [entry.id for entry in saved] == ["first", "second"]
        assert saved[0].rule == replace(original, name="Changed elsewhere")
        assert panel.notice == "notification_settings_store_error"


@pytest.mark.parametrize("change", ["toggle", "move"])
def test_rule_list_storage_failure_keeps_saved_state_and_reports_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "first",
            Rule("First", "bank.app", "ignore", body=Pattern("Paid"), enabled=False),
        )
        store.save_rule("second", Rule("Second", "bank.app", "ignore", body=Pattern("Other")))
        panel, _bridge = _panel(store)
        _desktop(panel)
        card = _rule_cards(panel)[0]
        if change == "toggle":
            method = "save_rule"
            switch = _rule_switch(card)
            switch.value = True

            def action() -> None:
                cast(Callable[[ft.Event[ft.Switch]], None], switch.on_change)(
                    ft.Event(name="change", control=switch)
                )

        else:
            method = "reorder_rules"

            def action() -> None:
                click(_rule_move(card, 1))

        monkeypatch.setattr(
            store,
            method,
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )

        action()

        assert [entry.id for entry in store.rules("bank.app")] == ["first", "second"]
        assert not store.rules("bank.app")[0].rule.enabled
        assert panel.notice == "notification_settings_store_error"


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


def test_history_clearing_and_reset_require_explicit_confirmation(tmp_path: Path) -> None:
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
        panel._confirm_clear(MagicMock())
        assert store.count(("pending",)) == 1
        click(cast(ft.TextButton, _dialog(panel).actions[-1]))
        assert store.count(("pending",)) == 0
        assert store.intake(item, now=102, source="manual", evaluate=evaluate) == "duplicate"
        panel._confirm_reset(MagicMock())
        dialog = _dialog(panel)
        assert isinstance(dialog.actions[-1], ft.TextButton)
        asyncio.run(click_async(dialog.actions[-1]))
        assert store.intake(item, now=201, source="manual", evaluate=evaluate) == "too_old"
    finally:
        store.close()


def _dialog(panel: NotificationSettingsPanel) -> ft.AlertDialog:
    return cast(MagicMock, panel.page).show_dialog.call_args.args[0]


def _shown(panel: NotificationSettingsPanel) -> int:
    return cast(MagicMock, panel.page).show_dialog.call_count


def _lines(dialog: ft.AlertDialog) -> list[str]:
    assert isinstance(dialog.content, ft.Column)
    return [cast(str, line.value) for line in dialog.content.controls if isinstance(line, ft.Text)]


def _labels(dialog: ft.AlertDialog) -> list[object]:
    return [cast(ft.TextButton, action).content for action in dialog.actions]


def _press(dialog: ft.AlertDialog, index: int) -> None:
    click(cast(ft.TextButton, dialog.actions[index]))


def _press_async(dialog: ft.AlertDialog, index: int) -> None:
    asyncio.run(click_async(cast(ft.TextButton, dialog.actions[index])))


def _capture(
    store: NotificationStore, app_id: str, key: str, outcome: Literal["pending", "unmatched"]
) -> None:
    store.set_mode("manual")
    store.set_app_selected(app_id, True)
    store.intake(
        IncomingNotification(app_id, key, 100, "v1", "Bank", "Paid"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation(
            outcome, draft={"amount": "5"} if outcome == "pending" else None
        ),
    )


_EXPLANATION = [
    f"notification_access_{part}" for part in ("scope", "kept", "history", "processed", "untouched")
]


@pytest.mark.parametrize("button", ["enable", "access_button"])
@pytest.mark.parametrize("status", [NotificationAccess(False, False), None])
def test_android_permission_screen_opens_only_after_the_explanation(
    tmp_path: Path, button: str, status: NotificationAccess | None
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        panel.access = status
        panel.render()

        asyncio.run(click_async(getattr(panel, button)))
        dialog = _dialog(panel)
        assert dialog.title == "notification_access_about"
        assert _lines(dialog) == _EXPLANATION
        assert _labels(dialog) == ["crud_cancel", "notification_access_continue"]
        _press(dialog, 0)
        assert store.mode() == "off"
        bridge.enable.assert_not_awaited()
        bridge.open_settings.assert_not_awaited()

        asyncio.run(click_async(getattr(panel, button)))
        bridge.open_settings.assert_not_awaited()
        dialog = _dialog(panel)
        _press_async(dialog, 1)
        _press_async(dialog, 1)
        bridge.enable.assert_awaited_once_with()
        bridge.open_settings.assert_awaited_once_with()
        mode = "manual" if button == "enable" else "off"
        assert store.mode() == mode

        # Resuming the app reads the status again into the same setup state.
        bridge.status.return_value = NotificationAccess(True, True)
        asyncio.run(panel.load())
        assert panel.permission.value == "notification_settings_connected"
        assert store.mode() == mode
        bridge.active.assert_not_awaited()


def test_granted_access_needs_no_explanation(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        asyncio.run(panel.load())
        asyncio.run(click_async(panel.enable))
        assert store.mode() == "manual"
        bridge.open_settings.assert_not_awaited()

        panel.access = NotificationAccess(True, False)
        asyncio.run(click_async(panel.access_button))
        bridge.open_settings.assert_awaited_once_with()
        assert _shown(panel) == 0


def test_explanation_can_be_reread_and_waits_for_a_running_status_read(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        click(panel.about_access)
        dialog = _dialog(panel)
        assert _lines(dialog) == _EXPLANATION
        assert _labels(dialog) == ["notification_close"]
        _press(dialog, 0)
        cast(MagicMock, panel.page).pop_dialog.assert_called_once_with()
        bridge.open_settings.assert_not_awaited()

        asyncio.run(click_async(panel.enable))
        dialog = _dialog(panel)
        panel.busy = True
        _press_async(dialog, 1)
        # Still open: the tap is neither lost behind a closed dialog nor acted on.
        cast(MagicMock, panel.page).pop_dialog.assert_called_once_with()
        panel.busy = False
        _press_async(dialog, 1)
        bridge.open_settings.assert_awaited_once_with()


def test_failure_to_open_android_settings_is_reported(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, bridge = _panel(store)
        bridge.open_settings = AsyncMock(side_effect=NotificationBridgeError("settings_failed"))
        asyncio.run(click_async(panel.access_button))
        _press_async(_dialog(panel), 1)
        assert panel.status.value == "notification_settings_bridge_error"
        assert "settings_failed" in caplog.text


@pytest.mark.parametrize("listener_fails", [False, True])
def test_turning_off_explains_what_is_kept_and_deletes_only_after_confirmation(
    tmp_path: Path, listener_fails: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _capture(store, "bank.app", "draft", "pending")
        _capture(store, "other.app", "sample", "unmatched")
        panel, bridge = _panel(store)
        if listener_fails:
            bridge.disable = AsyncMock(side_effect=NotificationBridgeError("listener_failed"))

        asyncio.run(click_async(panel.disable))
        offer = _dialog(panel)
        assert store.mode() == "off"
        assert offer.title == "notification_stopped_monitoring_title"
        assert _lines(offer) == [
            "notification_captured_drafts",
            "notification_captured_samples",
            "notification_stopped_monitoring_kept",
            "notification_captured_untouched",
        ]
        assert _labels(offer) == ["notification_captured_keep", "notification_settings_clear"]
        _press(offer, 0)
        assert _shown(panel) == 1
        assert store.captured_data().drafts == 1 and store.captured_data().samples == 1

        store.set_mode("manual")
        asyncio.run(click_async(panel.disable))
        _press(_dialog(panel), 1)
        confirmation = _dialog(panel)
        assert _lines(confirmation)[0] == "notification_settings_clear_help"
        assert store.captured_data()
        _press(confirmation, 0)
        assert store.captured_data().drafts == 1

        panel._confirm_clear(MagicMock())
        _press(_dialog(panel), 1)
        assert not store.captured_data()
        assert store.selected_apps() == ("bank.app", "other.app")


def test_turning_off_with_nothing_captured_asks_nothing(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        panel, _bridge = _panel(store)
        asyncio.run(click_async(panel.disable))
        assert store.mode() == "off"
        assert _shown(panel) == 0


def test_turning_off_reports_data_that_cannot_be_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        panel, _bridge = _panel(store)
        monkeypatch.setattr(
            store, "captured_data", MagicMock(side_effect=sqlite3.OperationalError("failed"))
        )
        asyncio.run(click_async(panel.disable))
        assert panel.status.value == "notification_settings_store_error"
        assert "could not be counted" in caplog.text
        assert _shown(panel) == 0


def test_deselecting_an_app_offers_to_delete_only_its_captured_data(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _capture(store, "bank.app", "draft", "pending")
        _capture(store, "bank.app", "sample", "unmatched")
        _capture(store, "other.app", "kept", "pending")
        panel, _bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)

        _toggle_app(panel, "bank.app", False)
        offer = _dialog(panel)
        assert offer.title == "notification_stopped_app_title"
        assert _lines(offer) == [
            "notification_captured_drafts",
            "notification_stopped_app_kept",
            "notification_stopped_app_removed",
            "notification_captured_untouched",
        ]
        _press(offer, 1)
        confirmation = _dialog(panel)
        assert _lines(confirmation)[0] == "notification_captured_delete_app_help"
        assert store.captured_data("bank.app").drafts == 1
        _press(confirmation, 1)

        assert not store.captured_data("bank.app")
        assert store.captured_data("other.app").drafts == 1
        assert store.selected_apps() == ("other.app",)


def test_deselecting_names_the_app_and_stays_quiet_without_captured_data(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _capture(store, "bank.app", "sample", "unmatched")
        store.set_app_selected("other.app", True)
        panel, _bridge = _panel(store)
        panel.tr = lambda key, **values: f"{key} {values.get('name', '')}".strip()
        asyncio.run(panel.load())
        click(panel.choose_apps)
        opened = _shown(panel)

        _toggle_app(panel, "other.app", False)
        assert _shown(panel) == opened

        _toggle_app(panel, "bank.app", False)
        notice = _dialog(panel)
        assert notice.title == "notification_stopped_app_title Bank"
        # Its samples are gone already, so there is nothing left to delete.
        assert _labels(notice) == ["notification_close"]
        assert _lines(notice) == [
            "notification_stopped_app_removed",
            "notification_captured_untouched",
        ]


def test_refused_deselection_offers_no_deletion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _capture(store, "bank.app", "draft", "pending")
        panel, _bridge = _panel(store)
        asyncio.run(panel.load())
        click(panel.choose_apps)
        opened = _shown(panel)
        monkeypatch.setattr(
            store,
            "set_app_selected",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
        _toggle_app(panel, "bank.app", False)
        assert _shown(panel) == opened
        assert panel.app_status.value == "notification_settings_store_error"


def test_failed_deletion_keeps_the_data_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _capture(store, "bank.app", "draft", "pending")
        panel, _bridge = _panel(store)
        panel._confirm_clear(MagicMock())
        dialog = _dialog(panel)
        monkeypatch.setattr(
            store,
            "clear_captured",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
        _press(dialog, 1)
        assert _lines(dialog)[-1] == "notification_captured_delete_failed"
        cast(MagicMock, panel.page).pop_dialog.assert_not_called()
        assert store.captured_data().drafts == 1
        assert "deletion storage failed" in caplog.text


def test_import_button_is_disabled_with_a_reason_until_an_app_is_selected(
    tmp_path: Path,
) -> None:
    opened = MagicMock()
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, _bridge = _panel(store)
        panel.on_open_inbox = opened
        assert panel.open_inbox.content == "notification_inbox_title"
        assert panel.open_inbox.disabled
        assert panel.open_inbox_hint.visible
        assert panel.open_inbox_hint.value == "notification_settings_import_needs_app"
        assert panel.open_inbox_group.controls == [
            panel.open_inbox,
            panel.help,
            panel.open_inbox_hint,
        ]
        assert not panel.help.visible

        store.set_app_selected("bank.app", True)
        panel.render()
        assert not panel.open_inbox.disabled and not panel.open_inbox_hint.visible
        assert panel.help.visible
        click(panel.open_inbox)
        opened.assert_called_once_with()

        store.set_app_selected("bank.app", False)
        panel.render()
        assert panel.open_inbox.disabled and panel.open_inbox_hint.visible
        assert not panel.help.visible


def test_import_button_stays_available_when_setup_state_cannot_be_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, _bridge = _panel(store)
        store.needs_setup = MagicMock(side_effect=sqlite3.OperationalError("failed"))  # type: ignore[method-assign]
        with caplog.at_level("ERROR"):
            panel.render()
        assert not panel.open_inbox.disabled and not panel.open_inbox_hint.visible
        assert "Notification setup state could not be read" in caplog.text
        assert any(record.exc_info for record in caplog.records)


def _primary_buttons(panel: NotificationSettingsPanel) -> list[ft.Control]:
    buttons = (
        panel.enable,
        panel.access_button,
        panel.refresh_action,
        panel.choose_apps,
        panel.open_inbox,
    )
    return [button for button in buttons if button.visible and button.style is _PRIMARY]


_PRIMARY = notification_settings._PRIMARY_STYLE


@pytest.mark.parametrize(
    ("mode", "access", "app", "primary"),
    [
        ("off", None, False, "enable"),
        ("off", NotificationAccess(False, False), True, "enable"),
        ("manual", None, True, "refresh_action"),
        ("manual", NotificationAccess(False, False), True, "access_button"),
        ("manual", NotificationAccess(True, False), True, "access_button"),
        ("manual", NotificationAccess(True, True), False, "choose_apps"),
        ("manual", NotificationAccess(True, True), True, "open_inbox"),
    ],
)
def test_exactly_one_action_is_highlighted_for_the_current_state(
    tmp_path: Path,
    mode: Literal["off", "manual"],
    access: NotificationAccess | None,
    app: bool,
    primary: str,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode(mode)
        store.set_app_selected("bank.app", app)
        panel, _bridge = _panel(store)
        panel.access = access
        panel.render()

        assert _primary_buttons(panel) == [getattr(panel, primary)]
        for other in (panel.enable, panel.access_button, panel.choose_apps, panel.open_inbox):
            if other is not getattr(panel, primary):
                assert other.style is notification_settings._TONAL_STYLE
        assert panel.refresh_action.visible == (primary == "refresh_action")


@pytest.mark.parametrize(
    ("mode", "access", "visible"),
    [
        ("off", None, {"enable", "access_button", "about_access"}),
        ("manual", NotificationAccess(False, False), {"disable", "access_button", "about_access"}),
        ("manual", NotificationAccess(True, True), {"disable", "about_access"}),
    ],
)
def test_state_actions_follow_the_mode_and_access(
    tmp_path: Path,
    mode: Literal["off", "manual"],
    access: NotificationAccess | None,
    visible: set[str],
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode(mode)
        panel, _bridge = _panel(store)
        panel.access = access
        panel.render()

        names = ("enable", "disable", "access_button", "about_access")
        assert {name for name in names if getattr(panel, name).visible} == visible
        assert panel.refresh_slot.content is panel.refresh


def test_busy_disables_actions_swaps_refresh_for_progress_and_keeps_emphasis(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        panel, _bridge = _panel(store)
        panel.render()
        before = [panel.open_inbox.style, panel.choose_apps.style]

        panel.busy = True
        panel.render()

        for control in (
            panel.enable,
            panel.disable,
            panel.access_button,
            panel.refresh,
            panel.refresh_action,
            panel.choose_apps,
            panel.clear,
            panel.reset,
        ):
            assert control.disabled
        assert not panel.about_access.disabled and not panel.open_inbox.disabled
        assert panel.refresh_slot.content is panel.refresh_progress
        assert panel.refresh_progress.semantics_label == "notification_settings_busy"
        assert [panel.open_inbox.style, panel.choose_apps.style] == before
        add_rule = [
            button
            for row in panel.rules.controls
            if isinstance(row, ft.Row)
            for button in row.controls
            if isinstance(button, ft.TextButton)
        ]
        assert add_rule and all(button.disabled for button in add_rule)

        panel.busy = False
        panel.render()
        assert panel.refresh_slot.content is panel.refresh and not panel.refresh.disabled


def test_both_refresh_controls_read_the_status(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        panel, bridge = _panel(store)
        panel.access = None
        panel.render()

        asyncio.run(click_async(panel.refresh_action))
        asyncio.run(click_async(panel.refresh))
        assert bridge.status.await_count == 2


def test_data_actions_are_a_separate_error_styled_group(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel, _bridge = _panel(store)
        controls = panel.control.controls
        heading = controls.index(panel.data_heading)
        group = controls[heading + 1]

        assert isinstance(controls[heading - 1], ft.Divider)
        assert panel.data_heading.value == "notification_settings_data_title"
        assert isinstance(group, ft.Row) and group.controls == [panel.clear, panel.reset]
        assert heading + 2 == len(controls)
        style = panel.clear.style
        assert style is panel.reset.style and style is not None
        color = cast(dict[ft.ControlState, ft.ColorValue], style.color)
        side = cast(dict[ft.ControlState, ft.BorderSide], style.side)
        assert color[ft.ControlState.DEFAULT] == ft.Colors.ERROR
        assert color[ft.ControlState.DISABLED] != ft.Colors.ERROR
        assert side[ft.ControlState.DISABLED] != side[ft.ControlState.DEFAULT]


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_every_action_has_a_localized_label(tmp_path: Path, language: str) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        panel = NotificationSettingsPanel(
            MagicMock(spec=ft.Page),
            lambda key, **values: translate(language, key, **values),
            MagicMock(spec=AndroidNotifications),
            store,
            ledger=lambda: None,
            today=lambda: date(2026, 11, 23),
            on_changed=lambda: None,
            on_open_inbox=lambda: None,
        )
        label = translate(language, "notification_settings_refresh")
        assert panel.refresh.tooltip == label and panel.refresh_icon.semantics_label == label
        assert panel.refresh_progress.semantics_label == translate(
            language, "notification_settings_busy"
        )
        assert panel.data_heading.value == translate(language, "notification_settings_data_title")
        for button in (
            panel.enable,
            panel.disable,
            panel.access_button,
            panel.refresh_action,
            panel.about_access,
            panel.choose_apps,
            panel.open_inbox,
            panel.clear,
            panel.reset,
        ):
            assert isinstance(button.content, str) and button.content
