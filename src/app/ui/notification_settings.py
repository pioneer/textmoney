"""Android notification source and rule configuration."""

import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import date

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_rules import Rule
from app.domain.notification_sharing import CONFLICT_PREFIX
from app.infrastructure.notification_import import (
    open_notification_access_settings,
    set_manual_monitoring,
)
from app.infrastructure.notification_store import (
    CapturedData,
    NotificationStore,
    NotificationStoreError,
    StoredRule,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationAccess,
    NotificationApp,
    NotificationBridgeError,
)
from app.localization import format_epoch_compact
from app.notification_sharing import NotificationSharing
from app.ui.dialogs import show_dialog
from app.ui.layout import menu_item, tap_menu
from app.ui.notification_combine import show_combine
from app.ui.notification_privacy import (
    Stopped,
    confirm_captured_deletion,
    offer_captured_deletion,
    show_access_explanation,
)
from app.ui.notification_rules import AISettingsOpener, AIStarter, NotificationRuleEditor
from app.ui.operation_summary import EntityIcon, no_entity_icon

logger = logging.getLogger(__name__)


def _app_icon(icon: bytes | None, size: int) -> ft.Control:
    """The app's Android launcher icon, or a generic mark when none is available."""
    if icon is None:
        return ft.Icon(ft.Icons.APPS, size=size, color=ft.Colors.ON_SURFACE_VARIANT)
    return ft.Image(
        src=icon,
        width=size,
        height=size,
        border_radius=size // 5,
        gapless_playback=True,
        exclude_from_semantics=True,
    )


def _faded(opacity: float) -> ft.ColorValue:
    return ft.Colors.with_opacity(opacity, ft.Colors.ON_SURFACE)


# Every state is given explicitly: a state-less colour would stay vivid while disabled.
_PRIMARY_STYLE = ft.ButtonStyle(
    bgcolor={ft.ControlState.DEFAULT: ft.Colors.PRIMARY, ft.ControlState.DISABLED: _faded(0.12)},
    color={ft.ControlState.DEFAULT: ft.Colors.ON_PRIMARY, ft.ControlState.DISABLED: _faded(0.38)},
)
_TONAL_STYLE = ft.ButtonStyle(
    bgcolor={
        ft.ControlState.DEFAULT: ft.Colors.SECONDARY_CONTAINER,
        ft.ControlState.DISABLED: _faded(0.12),
    },
    color={
        ft.ControlState.DEFAULT: ft.Colors.ON_SECONDARY_CONTAINER,
        ft.ControlState.DISABLED: _faded(0.38),
    },
)
_DESTRUCTIVE_STYLE = ft.ButtonStyle(
    color={ft.ControlState.DEFAULT: ft.Colors.ERROR, ft.ControlState.DISABLED: _faded(0.38)},
    side={
        ft.ControlState.DEFAULT: ft.BorderSide(1, ft.Colors.ERROR),
        ft.ControlState.DISABLED: ft.BorderSide(1, _faded(0.12)),
    },
)


def _set_emphasis(button: ft.FilledButton, primary: bool) -> None:
    button.style = _PRIMARY_STYLE if primary else _TONAL_STYLE


def _rule_traits(rule: Rule, translate: Callable[..., str]) -> ft.Container:
    """A rule's action as a filled badge; the switch beside the name shows its state."""
    if rule.action == "ignore":
        icon = ft.Icons.NOTIFICATIONS_OFF
        background, foreground = ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER
    else:
        icon = ft.Icons.POST_ADD
        background, foreground = ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER
    return ft.Container(
        content=ft.Row(
            [
                ft.Icon(icon, size=16, color=foreground),
                ft.Text(
                    translate(f"notification_rule_{rule.action}"),
                    size=12,
                    weight=ft.FontWeight.W_600,
                    color=foreground,
                ),
            ],
            tight=True,
            spacing=4,
        ),
        bgcolor=background,
        border_radius=12,
        padding=ft.Padding.symmetric(horizontal=8, vertical=4),
    )


class NotificationSettingsPanel:
    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        bridge: AndroidNotifications,
        store: NotificationStore,
        *,
        ledger: Callable[[], Ledger | None],
        today: Callable[[], date],
        on_changed: Callable[[], None],
        on_open_inbox: Callable[[], None],
        on_ai: Callable[[str], AIStarter | None] | None = None,
        on_ai_settings: AISettingsOpener | None = None,
        ai_ready: Callable[[], bool] = lambda: True,
        language: Callable[[], str] = lambda: "en",
        now: Callable[[], int] = lambda: int(time.time()),
        entity_icon: EntityIcon = no_entity_icon,
        show_codes: Callable[[], bool] = lambda: False,
        sharing: NotificationSharing | None = None,
        on_sync: Callable[[], Awaitable[None]] | None = None,
        mobile_actions: Callable[[], bool] | None = None,
    ) -> None:
        self.page = page
        self.mobile_actions = mobile_actions or self._platform_is_mobile
        self.sharing = sharing
        self.on_sync = on_sync
        self.entity_icon = entity_icon
        self.show_codes = show_codes
        self.tr = translate
        self.bridge = bridge
        self.store = store
        self.ledger = ledger
        self.today = today
        self.on_changed = on_changed
        self.on_ai = on_ai
        self.on_ai_settings = on_ai_settings
        self.ai_ready = ai_ready
        self.language = language
        self.now = now
        self.busy = False
        self.apps: tuple[NotificationApp, ...] = ()
        # Every app whose icon has been requested; None means Android supplied none.
        self.icons: dict[str, bytes | None] = {}
        self.icons_loading = False
        self.icons_failed = False
        self.listed_apps: tuple[str, ...] = ()
        self.access: NotificationAccess | None = None
        # False only until the first status/app read finishes; later reads must
        # keep showing whatever is already known rather than flash a banner.
        self.access_loaded = False
        self.apps_loaded = False
        self.notice: str | None = None
        self.rule_entries: dict[str, tuple[StoredRule, ...]] = {}
        self.rule_revisions: dict[str, str] = {}
        self.help = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.mode = ft.Text(size=14)
        self.permission = ft.Text(size=16, weight=ft.FontWeight.W_600, expand=True)
        self.access_icon = ft.Icon(ft.Icons.INFO_OUTLINE, size=22)
        self.last_checked = ft.Text(size=14, expand=True)
        self.refresh_icon = ft.Icon(ft.Icons.REFRESH)
        self.refresh = ft.IconButton(icon=self.refresh_icon, on_click=self._refresh)
        self.refresh_progress = ft.ProgressRing(width=20, height=20, stroke_width=2)
        # One fixed slot, so swapping the button for the ring never moves the text.
        self.refresh_slot = ft.Container(
            content=self.refresh, width=48, height=48, alignment=ft.Alignment.CENTER
        )
        self.access_status = ft.Container(
            content=ft.Column(
                [
                    ft.Semantics(
                        content=ft.Row(
                            [self.access_icon, self.permission],
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                        container=True,
                        live_region=True,
                    ),
                    self.mode,
                    ft.Row(
                        [self.last_checked, self.refresh_slot],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ],
                spacing=4,
            ),
            padding=ft.Padding.only(left=12, top=12, right=4, bottom=4),
            border_radius=12,
        )
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True)
        self.enable = ft.FilledButton(
            icon=ft.Icons.NOTIFICATIONS_ACTIVE_OUTLINED, on_click=self._enable
        )
        self.disable = ft.TextButton(icon=ft.Icons.POWER_SETTINGS_NEW, on_click=self._disable)
        self.access_button = ft.FilledButton(icon=ft.Icons.OPEN_IN_NEW, on_click=self._open_access)
        # Shown only while the status is unknown, when reading it is the next step.
        self.refresh_action = ft.FilledButton(icon=ft.Icons.REFRESH, on_click=self._refresh)
        self.about_access = ft.TextButton(icon=ft.Icons.HELP_OUTLINE, on_click=self._about_access)
        self.on_open_inbox = on_open_inbox
        self.open_inbox = ft.FilledButton(icon=ft.Icons.MOVE_TO_INBOX, on_click=self._open_inbox)
        self.open_inbox_hint = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        self.open_inbox_group = ft.Column(
            [self.open_inbox, self.help, self.open_inbox_hint], spacing=4, tight=True
        )
        self.choose_apps = ft.FilledButton(icon=ft.Icons.APP_REGISTRATION, on_click=self._open_apps)
        self.apps_dialog: ft.AlertDialog | None = None
        self.search: ft.TextField
        self.app_list: ft.Column
        self.app_status: ft.Text
        self.app_rows: dict[str, tuple[ft.MergeSemantics, ft.ListTile, ft.Checkbox]] = {}
        self.rules_heading = ft.Text(size=18)
        self.rules = ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.sharing_heading = ft.Text(size=18)
        self.sharing_help = ft.Text()
        self.sharing_state = ft.Text(weight=ft.FontWeight.W_600)
        self.sharing_others = ft.Text()
        self.combine = ft.OutlinedButton(on_click=lambda _: self.open_combine())
        self.sharing_refresh = ft.TextButton(on_click=self._check_sharing)
        self.sharing_section = ft.Column(
            [
                self.sharing_heading,
                self.sharing_help,
                ft.Semantics(content=self.sharing_state, container=True, live_region=True),
                self.sharing_others,
                ft.Row([self.combine, self.sharing_refresh], wrap=True),
            ],
            spacing=8,
            visible=sharing is not None,
        )
        self.data_heading = ft.Text(size=18)
        self.clear = ft.OutlinedButton(
            icon=ft.Icons.DELETE_OUTLINE, style=_DESTRUCTIVE_STYLE, on_click=self._confirm_clear
        )
        self.reset = ft.OutlinedButton(
            icon=ft.Icons.RESTART_ALT, style=_DESTRUCTIVE_STYLE, on_click=self._confirm_reset
        )
        self.control = ft.Column(
            [
                self.access_status,
                ft.Row(
                    [
                        self.refresh_action,
                        self.enable,
                        self.access_button,
                        self.about_access,
                        self.disable,
                    ],
                    wrap=True,
                    spacing=8,
                    run_spacing=8,
                ),
                self.status,
                self.open_inbox_group,
                self.rules_heading,
                self.choose_apps,
                self.rules,
                self.sharing_section,
                ft.Divider(),
                self.data_heading,
                ft.Row([self.clear, self.reset], wrap=True, spacing=8, run_spacing=8),
            ],
            spacing=8,
        )
        self.render()

    def render(self) -> None:
        self.help.value = self.tr(
            "notification_settings_help",
            inbox=self.tr("notification_inbox_title"),
            check=self.tr("notification_inbox_check"),
        )
        self.open_inbox.content = self.tr("notification_inbox_title")
        # Disabled, never silent: the reason replaces the help below the button.
        needs_setup = self._needs_setup()
        self.open_inbox.disabled = needs_setup
        self.open_inbox_hint.value = self.tr("notification_settings_import_needs_app")
        self.open_inbox_hint.visible = needs_setup
        self.help.visible = not needs_setup
        self.mode.value = self.tr(f"notification_settings_mode_{self.store.mode()}")
        if self.access is None:
            access_key = "notification_settings_access_unknown"
            icon = ft.Icons.INFO_OUTLINE
            background, foreground = ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE
        elif self.access.granted and self.access.connected:
            access_key = "notification_settings_connected"
            icon = ft.Icons.CHECK_CIRCLE
            background, foreground = ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER
        else:
            access_key = (
                "notification_settings_disconnected"
                if self.access.granted
                else "notification_settings_access_required"
            )
            icon = ft.Icons.ERROR_OUTLINE
            background, foreground = ft.Colors.ERROR_CONTAINER, ft.Colors.ON_ERROR_CONTAINER
        self.permission.value = self.tr(access_key)
        self.permission.color = self.access_icon.color = foreground
        self.mode.color = self.last_checked.color = foreground
        self.access_icon.icon = icon
        self.access_status.bgcolor = background
        self.access_button.visible = access_key != "notification_settings_connected"
        last_checked = self.store.last_checked()
        self.last_checked.value = (
            self.tr(
                "notification_settings_last_check",
                time=format_epoch_compact(last_checked, self.language()),
            )
            if last_checked is not None
            else self.tr("notification_settings_never_checked")
        )
        self.status.value = self.tr(self.notice) if self.notice else ""
        self.status.visible = bool(self.notice)
        self.enable.content = self.tr("notification_settings_enable")
        self.enable.visible = self.store.mode() == "off"
        self.disable.content = self.tr("notification_settings_disable")
        self.disable.visible = self.store.mode() != "off"
        self.access_button.content = self.tr("notification_settings_access_button")
        refresh_label = self.tr("notification_settings_refresh")
        self.refresh.tooltip = self.refresh_icon.semantics_label = refresh_label
        self.refresh_action.content = refresh_label
        self.refresh_progress.semantics_label = self.tr("notification_settings_busy")
        self.refresh_slot.content = self.refresh_progress if self.busy else self.refresh
        self.about_access.content = self.tr("notification_access_about")
        self.choose_apps.content = self.tr("notification_settings_apps")
        self.rules_heading.value = self.tr("notification_settings_rules")
        self.data_heading.value = self.tr("notification_settings_data_title")
        self.clear.content = self.tr("notification_settings_clear")
        self.reset.content = self.tr("notification_settings_reset")
        primary = self._primary()
        self.refresh_action.visible = primary is self.refresh_action
        for button in (
            self.enable,
            self.access_button,
            self.refresh_action,
            self.choose_apps,
            self.open_inbox,
        ):
            _set_emphasis(button, button is primary)
        for control in (
            self.enable,
            self.disable,
            self.access_button,
            self.refresh,
            self.refresh_action,
            self.choose_apps,
            self.clear,
            self.reset,
        ):
            control.disabled = self.busy

        selected = set(self.store.selected_apps())
        names = self._app_names(selected)
        self._render_apps(names, selected)
        self.rule_entries.clear()
        self.rule_revisions.clear()
        controls: list[ft.Control] = []
        for app_id in sorted(selected, key=lambda value: (names[value].casefold(), value)):
            controls.append(
                ft.Row(
                    [
                        _app_icon(self.icons.get(app_id), 32),
                        ft.Text(names[app_id], weight=ft.FontWeight.W_600, expand=True),
                    ],
                    spacing=10,
                )
            )
            entries = self.store.rules(app_id)
            self.rule_entries[app_id] = entries
            self.rule_revisions[app_id] = self.store.rule_revision(app_id)
            if entries:
                mobile = self.mobile_actions()
                row_height = 116
                if any(entry.id.startswith(CONFLICT_PREFIX) for entry in entries):
                    row_height += 48
                listing = ft.ReorderableListView(
                    # Keyed so a redraw updates the list in place and keeps its scroll position.
                    key=f"notification-rules-{app_id}",
                    data=app_id,
                    controls=[
                        self._rule_card(app_id, position, entry, len(entries), mobile=mobile)
                        for position, entry in enumerate(entries, start=1)
                    ],
                    height=min(560, max(row_height, len(entries) * row_height)),
                    show_default_drag_handles=False,
                    spacing=8,
                )
                if mobile:
                    listing.on_reorder = self._rule_reordered
                    listing.on_reorder_start = self._rule_reorder_started
                    listing.on_reorder_end = self._rule_reorder_ended
                controls.append(listing)
            # A row keeps the button at its natural width, left-aligned in the stretched column.
            controls.append(
                ft.Row(
                    [
                        ft.TextButton(
                            self.tr("notification_settings_add_rule"),
                            icon=ft.Icons.ADD,
                            data=app_id,
                            on_click=self._add_rule,
                            disabled=self.busy,
                        )
                    ]
                )
            )
        if not controls:
            controls.append(ft.Text(self.tr("notification_settings_choose_apps")))
        if unmonitored := self.store.unmonitored_rules():
            listed = ", ".join(
                f"{self._app_name(app_id)} ({total})" for app_id, total in unmonitored
            )
            controls.append(
                ft.Text(self.tr("notification_sharing_unmonitored", apps=listed), size=12)
            )
        self.rules.controls = controls
        self._render_sharing()
        if self.control.parent is not None:
            self.control.update()

    def _primary(self) -> ft.FilledButton:
        """The one action that matters now; the first matching step wins."""
        if self.store.mode() == "off":
            return self.enable
        if self.access is None:
            return self.refresh_action
        if not (self.access.granted and self.access.connected):
            return self.access_button
        if not self.store.selected_apps():
            return self.choose_apps
        return self.open_inbox

    def _platform_is_mobile(self) -> bool:
        return self.page.platform in {ft.PagePlatform.ANDROID, ft.PagePlatform.IOS}

    def _render_sharing(self) -> None:
        sharing = self.sharing
        if sharing is None:
            return
        status = sharing.status
        self.sharing_heading.value = self.tr("notification_sharing_title")
        self.sharing_help.value = self.tr(
            "notification_sharing_help", name=self.store.replica.label
        )
        if not status.attached:
            state = "notification_sharing_no_folder"
        elif status.problem is not None:
            state = f"notification_sharing_problem_{status.problem}"
        elif status.needs_combine:
            state = "notification_sharing_not_combined"
        elif status.unpublished:
            state = "notification_sharing_unpublished"
        else:
            state = "notification_sharing_current"
        self.sharing_state.value = self.tr(state)
        self.sharing_state.color = (
            ft.Colors.ERROR if status.problem is not None or status.unpublished else None
        )
        self.sharing_others.value = (
            self.tr("notification_sharing_others", names=", ".join(status.others))
            if status.others
            else self.tr("notification_sharing_alone")
        )
        self.sharing_others.visible = status.attached
        self.combine.content = self.tr("notification_combine_review")
        self.combine.visible = status.needs_combine
        self.combine.disabled = self.busy or status.problem is not None
        self.sharing_refresh.content = self.tr("notification_sharing_refresh")
        self.sharing_refresh.visible = status.attached and self.on_sync is not None
        self.sharing_refresh.disabled = self.busy

    def open_combine(self) -> None:
        if self.sharing is None or self.busy:
            return
        show_combine(
            self.page,
            self.tr,
            self.sharing,
            language=self.language(),
            on_done=self._history_changed,
        )

    async def _check_sharing(self, event: ft.Event) -> None:
        if self.on_sync is not None:
            await self.on_sync()
        self.render()

    def _rule_card(
        self,
        app_id: str,
        position: int,
        entry: StoredRule,
        count: int,
        *,
        mobile: bool,
    ) -> ft.Container:
        name = entry.rule.name
        title = ft.Text(
            f"{position}. {name}",
            weight=ft.FontWeight.BOLD,
            selectable=not mobile,
            expand=True,
        )
        switch = ft.Switch(
            value=entry.rule.enabled,
            data=(app_id, entry.id),
            on_change=self._rule_enabled_changed,
            disabled=self.busy or (not entry.rule.enabled and bool(entry.rule.missing_captures())),
            tooltip=self.tr("notification_rule_enabled"),
            material_tap_target_size=ft.MaterialTapTargetSize.PADDED,
        )
        body: list[ft.Control] = []
        if mobile:
            header: list[ft.Control] = [
                ft.ReorderableDragHandle(
                    # A long-press tooltip competes with the handle's touch feedback.
                    ft.Semantics(
                        label=self.tr("notification_settings_rule_drag", name=name),
                        exclude_semantics=True,
                        content=ft.Container(
                            ft.Icon(ft.Icons.DRAG_HANDLE),
                            width=48,
                            height=48,
                            alignment=ft.Alignment.CENTER,
                            border_radius=24,
                            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                            ink=True,
                            # Flet needs a tap handler to install the native ink effect.
                            on_tap_down=lambda _: None,
                        ),
                    ),
                    mouse_cursor=ft.MouseCursor.GRAB,
                    disabled=self.busy,
                ),
                title,
                switch,
            ]
        else:
            header = [
                title,
                *self._rule_buttons(app_id, position, entry, count),
                switch,
            ]
        body.append(ft.Row(header, spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER))
        body.append(_rule_traits(entry.rule, self.tr))
        if entry.id.startswith(CONFLICT_PREFIX) and not entry.rule.enabled:
            body.append(ft.Text(self.tr("notification_sharing_conflict_copy"), size=12))
        content: ft.Control = ft.Column(body, spacing=8)
        if mobile:
            content = tap_menu(
                content,
                self.tr("item_actions", name=name),
                self._rule_menu(app_id, position, entry, count),
                on_failed=self._rule_menu_failed,
                merge_semantics=False,
                padding=12,
                min_height=None,
                border_radius=7,
            )
        return ft.Container(
            key=entry.id,
            data=(app_id, entry.id),
            padding=0 if mobile else 12,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            border_radius=8,
            clip_behavior=ft.ClipBehavior.HARD_EDGE if mobile else None,
            content=content,
        )

    def _rule_buttons(
        self, app_id: str, position: int, entry: StoredRule, count: int
    ) -> list[ft.Control]:
        """Inline icon buttons for desktop, which has no tap menu."""
        name = entry.rule.name

        def button(
            icon: ft.IconData,
            tooltip: str,
            semantics: str,
            data: tuple[str, ...] | tuple[str, str, int],
            handler: Callable[..., None],
            *,
            disabled: bool = False,
        ) -> ft.IconButton:
            return ft.IconButton(
                icon=ft.Icon(icon, semantics_label=semantics),
                tooltip=tooltip,
                data=data,
                disabled=self.busy or disabled,
                on_click=handler,
                size_constraints=ft.BoxConstraints(min_width=48, min_height=48),
            )

        key = (app_id, entry.id)
        move_up = self.tr("notification_settings_rule_move_up", name=name)
        move_down = self.tr("notification_settings_rule_move_down", name=name)
        return [
            button(
                ft.Icons.ARROW_UPWARD,
                move_up,
                move_up,
                (*key, -1),
                self._rule_moved,
                disabled=position == 1,
            ),
            button(
                ft.Icons.ARROW_DOWNWARD,
                move_down,
                move_down,
                (*key, 1),
                self._rule_moved,
                disabled=position == count,
            ),
            ft.Container(width=8),
            button(
                ft.Icons.EDIT_OUTLINED,
                self.tr("notification_settings_edit"),
                self.tr("notification_settings_rule_edit", name=name),
                key,
                self._edit_rule,
            ),
            button(
                ft.Icons.CONTENT_COPY_OUTLINED,
                self.tr("notification_settings_duplicate"),
                self.tr("notification_settings_rule_duplicate", name=name),
                key,
                self._duplicate_rule,
            ),
            ft.Container(width=16),
            button(
                ft.Icons.DELETE_OUTLINE,
                self.tr("notification_settings_delete"),
                self.tr("notification_settings_rule_delete", name=name),
                key,
                self._confirm_delete,
            ),
        ]

    def _rule_menu(
        self, app_id: str, position: int, entry: StoredRule, count: int
    ) -> list[ft.PopupMenuItem]:
        # The revision shown here guards every selection against a changed rule list.
        data = (app_id, entry.id, self.rule_revisions.get(app_id))

        def item(
            icon: ft.IconData, key: str, handler: Callable[..., None], *, disabled: bool = False
        ) -> ft.PopupMenuItem:
            return menu_item(
                icon,
                self.tr(key),
                data=data,
                on_click=handler,
                disabled=self.busy or disabled,
            )

        return [
            ft.PopupMenuItem(
                content=ft.Row([ft.Text(f"{position}. {entry.rule.name}", expand=True)]),
                disabled=True,
            ),
            item(ft.Icons.EDIT_OUTLINED, "notification_settings_edit", self._menu_edit),
            item(
                ft.Icons.CONTENT_COPY_OUTLINED,
                "notification_settings_duplicate",
                self._menu_duplicate,
            ),
            item(
                ft.Icons.ARROW_UPWARD,
                "notification_settings_move_up",
                self._menu_move_up,
                disabled=position == 1,
            ),
            item(
                ft.Icons.ARROW_DOWNWARD,
                "notification_settings_move_down",
                self._menu_move_down,
                disabled=position == count,
            ),
            ft.PopupMenuItem(),
            item(ft.Icons.DELETE_OUTLINE, "notification_settings_delete", self._menu_delete),
        ]

    def _menu_target(self, event: ft.Event[ft.PopupMenuItem]) -> tuple[str, str, str] | None:
        """The rule a menu item was built for, unless the list has changed since."""
        app_id, rule_id, revision = event.control.data
        if (
            self.busy
            or revision is None
            or self.rule_revisions.get(app_id) != revision
            or all(entry.id != rule_id for entry in self.rule_entries.get(app_id, ()))
        ):
            self._rule_change_refused("Notification rule menu is out of date.")
            return None
        return app_id, rule_id, revision

    def _menu_edit(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        if (target := self._menu_target(event)) is not None:
            self._editor(target[0], rule_id=target[1])

    def _menu_duplicate(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        if (target := self._menu_target(event)) is not None:
            self._editor(target[0], rule_id=target[1], duplicate=True)

    def _menu_move_up(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        self._menu_move(event, -1)

    def _menu_move_down(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        self._menu_move(event, 1)

    def _menu_move(self, event: ft.Event[ft.PopupMenuItem], direction: int) -> None:
        if (target := self._menu_target(event)) is None:
            return
        app_id, rule_id, _ = target
        source = next(
            index for index, entry in enumerate(self.rule_entries[app_id]) if entry.id == rule_id
        )
        self._save_rule_order(app_id, source, source + direction)

    def _menu_delete(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        if (target := self._menu_target(event)) is not None:
            self._delete_dialog(*target)

    def _rule_menu_failed(self) -> None:
        self.notice = "notification_settings_store_error"
        self.render()

    def _rule_moved(self, event: ft.Event[ft.IconButton]) -> None:
        app_id, rule_id, direction = event.control.data
        entries = self.rule_entries.get(app_id, ())
        positions = {entry.id: index for index, entry in enumerate(entries)}
        source = positions.get(rule_id)
        if source is None:
            self._rule_change_refused("Notification rule is unavailable.")
            return
        self._save_rule_order(app_id, source, source + direction)

    def _rule_reordered(self, event: ft.OnReorderEvent) -> None:
        app_id = event.control.data
        if event.old_index is None or event.new_index is None:
            self._rule_change_refused("Notification rule drag did not provide positions.")
            return
        self._save_rule_order(app_id, event.old_index, event.new_index)

    def _save_rule_order(self, app_id: str, source: int, target: int) -> None:
        entries = self.rule_entries.get(app_id, ())
        revision = self.rule_revisions.get(app_id)
        if (
            revision is None
            or source < 0
            or source >= len(entries)
            or target < 0
            or target >= len(entries)
        ):
            self._rule_change_refused("Notification rule order is unavailable.")
            return
        if source == target:
            return
        order = [entry.id for entry in entries]
        moved = order.pop(source)
        order.insert(target, moved)
        try:
            self.store.reorder_rules(
                app_id,
                tuple(order),
                expected_revision=revision,
            )
        except NotificationStoreError as exc:
            logger.warning("Notification rule reorder was refused: %s", exc)
            self.notice = "notification_settings_store_error"
        except sqlite3.Error:
            logger.exception("Notification rule reorder storage failed")
            self.notice = "notification_settings_store_error"
        else:
            self.notice = None
            self.on_changed()
        self.render()

    def _rule_enabled_changed(self, event: ft.Event[ft.Switch]) -> None:
        app_id, rule_id = event.control.data
        entry = next(
            (
                candidate
                for candidate in self.rule_entries.get(app_id, ())
                if candidate.id == rule_id
            ),
            None,
        )
        revision = self.rule_revisions.get(app_id)
        enabled = bool(event.control.value)
        if entry is None or revision is None or enabled == entry.rule.enabled:
            self._rule_change_refused("Notification rule toggle is unavailable.")
            return
        try:
            self.store.save_rule(
                rule_id,
                replace(entry.rule, enabled=enabled),
                expected_revision=revision,
            )
        except NotificationStoreError as exc:
            logger.warning("Notification rule toggle was refused: %s", exc)
            self.notice = "notification_settings_store_error"
        except sqlite3.Error:
            logger.exception("Notification rule toggle storage failed")
            self.notice = "notification_settings_store_error"
        else:
            self.notice = None
            self.on_changed()
        self.render()

    def _rule_change_refused(self, message: str) -> None:
        logger.warning(message)
        self.notice = "notification_settings_store_error"
        self.render()

    @staticmethod
    def _rule_drag_card(event: ft.OnReorderEvent) -> ft.Container | None:
        if event.old_index is None or not isinstance(event.control, ft.ReorderableListView):
            return None
        controls = event.control.controls
        if not 0 <= event.old_index < len(controls):
            return None
        card = controls[event.old_index]
        return card if isinstance(card, ft.Container) else None

    def _rule_reorder_started(self, event: ft.OnReorderEvent) -> None:
        card = self._rule_drag_card(event)
        if card is not None:
            card.bgcolor = ft.Colors.SURFACE_CONTAINER_HIGHEST
            if card.parent is not None:
                card.update()

    def _rule_reorder_ended(self, event: ft.OnReorderEvent) -> None:
        if isinstance(event.control, ft.ReorderableListView):
            for card in event.control.controls:
                if isinstance(card, ft.Container):
                    card.bgcolor = None
            if event.control.parent is not None:
                event.control.update()

    async def _run(self, action: Callable[[], Awaitable[None]]) -> None:
        if self.busy:
            return
        self.busy = True
        self.notice = None
        self.render()
        try:
            await action()
        except NotificationBridgeError as exc:
            logger.warning("Notification bridge operation failed (code=%s)", exc.code)
            self.access = None
            self.notice = "notification_settings_bridge_error"
        except NotificationStoreError:
            logger.warning("Notification settings operation was refused")
            self.notice = "notification_settings_store_error"
        except sqlite3.Error:
            logger.exception("Notification settings storage failed")
            self.notice = "notification_settings_store_error"
        finally:
            self.busy = False
            self.access_loaded = True
            self.render()
            self.on_changed()

    async def _read_apps(self, icons: tuple[str, ...]) -> None:
        """Read the installed apps, requesting some icons and keeping those already read."""
        try:
            apps = await self.bridge.apps(icons)
        finally:
            # The cards may fall back to ids only after a read has been attempted.
            self.apps_loaded = True
        found = {app.id: app.icon for app in apps}
        self.icons.update((app_id, found.get(app_id)) for app_id in icons)
        self.apps = tuple(replace(app, icon=self.icons.get(app.id)) for app in apps)

    async def load(self) -> None:
        async def action() -> None:
            self.access = await self.bridge.status()
            await self._read_apps(self.store.selected_apps())

        await self._run(action)

    async def load_status(self) -> None:
        async def action() -> None:
            self.access = await self.bridge.status()
            selected = self.store.selected_apps()
            if set(selected) - self.icons.keys() or not self.apps:
                await self._read_apps(selected)

        await self._run(action)

    async def load_listed_icons(self) -> None:
        """Fill in the icons of the apps the open picker lists, including later searches."""
        if self.icons_loading:
            return
        self.icons_loading = True
        try:
            while self.apps_dialog is not None:
                missing = tuple(app for app in self.listed_apps if app not in self.icons)
                if not missing:
                    break
                await self._read_apps(missing)
                self.render()
        except NotificationBridgeError as exc:
            logger.warning("Notification app icons failed (code=%s)", exc.code)
            self.icons_failed = True
            self.render()
        finally:
            self.icons_loading = False

    async def _refresh(self, event: ft.Event) -> None:
        await self.load()

    def _needs_setup(self) -> bool:
        try:
            return self.store.needs_setup()
        except (NotificationStoreError, sqlite3.Error):
            # Left enabled: opening the inbox reports the storage failure itself.
            logger.exception("Notification setup state could not be read")
            return False

    def _open_inbox(self, event: ft.Event) -> None:
        self.on_open_inbox()

    def _access_granted(self) -> bool:
        return self.access is not None and self.access.granted

    def _explain_access(self, then: Callable[[], Awaitable[None]]) -> None:
        """Android's permission screen is opened only after the user has read why."""
        show_access_explanation(
            self.page,
            self.tr,
            on_continue=lambda: self._run(then),
            busy=lambda: self.busy,
        )

    def _about_access(self, event: ft.Event) -> None:
        show_access_explanation(self.page, self.tr)

    async def _enable(self, event: ft.Event) -> None:
        if self.busy:
            return

        async def check() -> None:
            await set_manual_monitoring(self.bridge, self.store, enabled=True)
            self.access = await self.bridge.status()

        async def check_and_ask() -> None:
            await set_manual_monitoring(self.bridge, self.store, enabled=True)
            # The settings panel reads the status again when the app resumes.
            await self.bridge.open_settings()

        if self._access_granted():
            await self._run(check)
        else:
            self._explain_access(check_and_ask)

    async def _disable(self, event: ft.Event) -> None:
        if self.busy:
            return

        async def action() -> None:
            await set_manual_monitoring(self.bridge, self.store, enabled=False)
            self.access = await self.bridge.status()

        await self._run(action)
        try:
            # The listener may have failed after monitoring was already stopped.
            if self.store.mode() != "off":
                return
            captured = self.store.captured_data()
        except (NotificationStoreError, sqlite3.Error):
            logger.exception("Captured notification data could not be counted")
            self.notice = "notification_settings_store_error"
            self.render()
            return
        self.offer_deletion("monitoring", captured)

    async def _open_access(self, event: ft.Event) -> None:
        if self.busy:
            return

        async def ask() -> None:
            await open_notification_access_settings(self.bridge)

        if self._access_granted():
            await self._run(ask)
        else:
            self._explain_access(ask)

    def offer_deletion(
        self,
        stopped: Stopped,
        captured: CapturedData,
        *,
        app_id: str | None = None,
        samples_removed: bool = False,
    ) -> None:
        """Explain what stopping left behind and offer to delete it."""
        offer_captured_deletion(
            self.page,
            self.tr,
            captured,
            stopped=stopped,
            app_name=self._app_name(app_id),
            samples_removed=samples_removed,
            on_delete=lambda: self._confirm_deletion(app_id),
        )

    def _confirm_deletion(self, app_id: str | None) -> None:
        confirm_captured_deletion(
            self.page,
            self.tr,
            self.store,
            app_id=app_id,
            app_name=self._app_name(app_id),
            on_deleted=self._history_changed,
        )

    def _history_changed(self) -> None:
        self.render()
        self.on_changed()

    def _open_apps(self, event: ft.Event) -> None:
        if self.busy or self.apps_dialog is not None:
            return
        self.search = ft.TextField(
            label=self.tr("notification_settings_search"), on_change=self._search_changed
        )
        self.app_status = ft.Text(color=ft.Colors.ERROR, selectable=True, visible=False)
        self.app_list = ft.Column(spacing=0)

        def close(_: ft.Event) -> None:
            if dialog.open:
                self.page.pop_dialog()

        def dismissed(_: ft.Event) -> None:
            self.apps_dialog = None
            self.app_list.controls.clear()
            self.app_rows.clear()
            self.listed_apps = ()

        dialog = ft.AlertDialog(
            modal=True,
            scrollable=True,
            title=self.tr("notification_settings_apps"),
            inset_padding=ft.Padding.symmetric(horizontal=16, vertical=24),
            content=ft.Column([self.search, self.app_status, self.app_list], width=420),
            actions=[ft.TextButton(self.tr("notification_settings_apps_close"), on_click=close)],
            on_dismiss=dismissed,
        )
        self.apps_dialog = dialog
        self.icons_failed = False
        self.render()
        show_dialog(self.page, dialog)
        self.page.run_task(self.load_listed_icons)

    def _app_name(self, app_id: str | None) -> str:
        if app_id is None:
            return ""
        return next((app.name for app in self.apps if app.id == app_id), app_id)

    def _app_names(self, selected: set[str]) -> dict[str, str]:
        names = {app.id: app.name for app in self.apps}
        names.update((app_id, app_id) for app_id in sorted(selected - names.keys()))
        return names

    def _render_apps(self, names: dict[str, str], selected: set[str]) -> None:
        dialog = self.apps_dialog
        if dialog is None:
            return
        self.search.disabled = self.busy
        notice = self.notice or (
            "notification_settings_bridge_error" if self.icons_failed else None
        )
        self.app_status.value = self.tr(notice) if notice else ""
        self.app_status.visible = bool(notice)
        query = (self.search.value or "").strip().casefold()
        matching = [
            app_id for app_id, name in names.items() if query in f"{name} {app_id}".casefold()
        ]
        self.listed_apps = tuple(matching[:100])
        controls: list[ft.Control] = []
        for app_id in self.listed_apps:
            if app_id not in self.app_rows:
                checkbox = ft.Checkbox(data=app_id, on_change=self._app_changed)
                tile = ft.ListTile(
                    leading=ft.Container(width=36, height=36, alignment=ft.Alignment.CENTER),
                    trailing=checkbox,
                    toggle_inputs=True,
                    content_padding=0,
                    shape=ft.RoundedRectangleBorder(radius=8),
                )
                self.app_rows[app_id] = (ft.MergeSemantics(content=tile), tile, checkbox)
            row, tile, checkbox = self.app_rows[app_id]
            name = names[app_id]
            tile.title = name
            tile.subtitle = app_id if name != app_id else None
            slot = tile.leading
            assert isinstance(slot, ft.Container)
            icon = self.icons.get(app_id)
            # Rebuild only on change, so searching does not resend every image.
            if slot.content is None or slot.data != icon:
                slot.data = icon
                slot.content = _app_icon(icon, 36)
            tile.disabled = checkbox.disabled = self.busy
            checkbox.value = app_id in selected
            controls.append(row)
        if len(matching) > 100:
            controls.append(ft.Text(self.tr("notification_settings_search_more")))
        elif not matching:
            controls.append(ft.Text(self.tr("notification_settings_apps_empty")))
        self.app_list.controls = controls
        if dialog.open and dialog.parent is not None:
            dialog.update()

    def _search_changed(self, event: ft.Event) -> None:
        if self.apps_dialog is not None and self.apps_dialog.open and event.control is self.search:
            selected = set(self.store.selected_apps())
            self.icons_failed = False
            self._render_apps(self._app_names(selected), selected)
            if any(app not in self.icons for app in self.listed_apps):
                self.page.run_task(self.load_listed_icons)

    def _app_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        if self.busy or self.apps_dialog is None or not self.apps_dialog.open:
            return
        row = self.app_rows.get(event.control.data)
        if row is None or row[2] is not event.control:
            return
        self.notice = None
        app_id, selected = event.control.data, bool(event.control.value)
        before = after = CapturedData()
        try:
            if not selected:
                before = self.store.captured_data(app_id)
            self.store.set_app_selected(app_id, selected)
            if before:
                after = self.store.captured_data(app_id)
        except NotificationStoreError:
            logger.warning("Notification source selection was refused")
            self.notice = "notification_settings_store_error"
        except sqlite3.Error:
            logger.exception("Notification source selection storage failed")
            self.notice = "notification_settings_store_error"
        self.render()
        self.on_changed()
        if before and self.notice is None:
            self.offer_deletion(
                "app", after, app_id=app_id, samples_removed=before.samples > after.samples
            )

    def _saved(self, rule: object) -> None:
        self.render()
        self.on_changed()

    def _editor(self, app_id: str, *, rule_id: str | None = None, duplicate: bool = False) -> None:
        try:
            draft = None
            if duplicate:
                draft = next(
                    (entry.rule for entry in self.store.rules(app_id) if entry.id == rule_id), None
                )
                if draft is None:
                    raise NotificationStoreError("Rule is unavailable.")
                rule_id = None
            NotificationRuleEditor(
                self.page,
                self.tr,
                self.store,
                app_id,
                rule_id=rule_id,
                draft=draft,
                ledger=self.ledger(),
                today=self.today,
                on_saved=self._saved,
                on_ai=self.on_ai(app_id) if self.on_ai is not None else None,
                on_ai_settings=self.on_ai_settings,
                ai_ready=self.ai_ready,
                language=self.language,
                entity_icon=self.entity_icon,
                show_codes=self.show_codes,
            ).open()
        except NotificationStoreError:
            logger.warning("Notification rule is unavailable")
            self.notice = "notification_settings_store_error"
            self.render()
        except sqlite3.Error:
            logger.exception("Notification rule editor storage failed")
            self.notice = "notification_settings_store_error"
            self.status.value = self.tr(self.notice)
            self.status.visible = True
            if self.status.parent is not None:
                self.status.update()

    def _add_rule(self, event: ft.Event[ft.TextButton]) -> None:
        self._editor(event.control.data)

    def _edit_rule(self, event: ft.Event[ft.IconButton]) -> None:
        app_id, rule_id = event.control.data
        self._editor(app_id, rule_id=rule_id)

    def _duplicate_rule(self, event: ft.Event[ft.IconButton]) -> None:
        app_id, rule_id = event.control.data
        self._editor(app_id, rule_id=rule_id, duplicate=True)

    def _confirm_delete(self, event: ft.Event[ft.IconButton]) -> None:
        app_id, rule_id = event.control.data
        self._delete_dialog(app_id, rule_id)

    def _delete_dialog(self, app_id: str, rule_id: str, revision: str | None = None) -> None:
        try:
            if revision is None:
                revision = self.store.rule_revision(app_id)
        except sqlite3.Error:
            logger.exception("Notification rule deletion lookup failed")
            self.notice = "notification_settings_store_error"
            self.status.value = self.tr(self.notice)
            self.status.visible = True
            if self.status.parent is not None:
                self.status.update()
            return
        error = ft.Text(color=ft.Colors.ERROR, selectable=True)

        async def cancel(_: ft.Event) -> None:
            self.page.pop_dialog()

        async def delete(_: ft.Event) -> None:
            try:
                self.store.delete_rule(rule_id, expected_revision=revision)
            except NotificationStoreError:
                logger.warning("Notification rule deletion was refused")
                error.value = self.tr("notification_settings_store_error")
                if error.parent is not None:
                    error.update()
            except sqlite3.Error:
                logger.exception("Notification rule deletion storage failed")
                error.value = self.tr("notification_settings_store_error")
                if error.parent is not None:
                    error.update()
            else:
                self.page.pop_dialog()
                self.render()
                self.on_changed()

        name = next(
            (entry.rule.name for entry in self.rule_entries.get(app_id, ()) if entry.id == rule_id),
            "",
        )
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                title=self.tr("notification_settings_delete_title", name=name),
                content=ft.Column(
                    [ft.Text(self.tr("notification_settings_delete_help")), error], tight=True
                ),
                actions=[
                    ft.TextButton(self.tr("crud_cancel"), on_click=cancel),
                    ft.TextButton(self.tr("notification_settings_delete"), on_click=delete),
                ],
            ),
        )

    def _confirm_clear(self, event: ft.Event) -> None:
        self._confirm_deletion(None)

    def _confirm_reset(self, event: ft.Event) -> None:
        error = ft.Text(color=ft.Colors.ERROR, selectable=True)

        async def cancel(_: ft.Event) -> None:
            self.page.pop_dialog()

        async def confirm(_: ft.Event) -> None:
            try:
                self.store.reset_history(self.now())
            except NotificationStoreError:
                logger.warning("Notification history operation was refused")
                error.value = self.tr("notification_settings_history_failed")
                error.update()
            except sqlite3.Error:
                logger.exception("Notification history storage failed")
                error.value = self.tr("notification_settings_history_failed")
                error.update()
            else:
                self.page.pop_dialog()
                self._history_changed()

        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                title=self.tr("notification_settings_reset_title"),
                content=ft.Column(
                    [ft.Text(self.tr("notification_settings_reset_help")), error], tight=True
                ),
                actions=[
                    ft.TextButton(self.tr("crud_cancel"), on_click=cancel),
                    ft.TextButton(self.tr("notification_settings_reset"), on_click=confirm),
                ],
            ),
        )
