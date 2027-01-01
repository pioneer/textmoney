"""Shared layouts and row feedback for primary screens."""

import logging
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import flet as ft

from app.ui.theme import CORNER_RADIUS, ROW_RADIUS

logger = logging.getLogger(__name__)


class HoverRow(ft.Container):
    def __init__(
        self,
        content: ft.Control,
        *,
        enabled: Callable[[], bool],
        padding: ft.PaddingValue | None = None,
    ) -> None:
        super().__init__(
            content=content, padding=padding, border_radius=ROW_RADIUS, on_hover=self._hovered
        )
        self._hover_enabled = enabled

    def before_update(self) -> None:
        super().before_update()
        if not self._hover_enabled():
            self.bgcolor = None

    @staticmethod
    def _hovered(event: ft.Event[ft.Container]) -> None:
        # The row owns this handler, so a bound method would keep discarded rows alive.
        row = event.control
        assert isinstance(row, HoverRow)
        color = (
            ft.Colors.with_opacity(0.04, ft.Colors.ON_SURFACE)
            if event.data is True and row._hover_enabled()
            else None
        )
        if row.bgcolor != color:
            row.bgcolor = color
            row.update()


def row_card(*rows: ft.Control) -> ft.Container:
    """Rows that belong together, on one surface with room for their rounded highlight."""
    return ft.Container(
        ft.Column(
            list(rows),
            spacing=0,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        ),
        padding=8,
        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
        border_radius=CORNER_RADIUS,
    )


def action_toolbar(*controls: ft.Control) -> ft.Container:
    return ft.Container(
        ft.Row(
            list(controls),
            alignment=ft.MainAxisAlignment.END,
            wrap=True,
            spacing=8,
            run_spacing=8,
        ),
        alignment=ft.Alignment.CENTER_RIGHT,
    )


def menu_item(icon: ft.IconData, text: str | ft.Text, **options: Any) -> ft.PopupMenuItem:
    """A menu entry whose label wraps; pass a Text to relabel it later.

    Flet's own icon and string content leave the label unconstrained, so a long
    one runs past the menu.
    """
    label = text if isinstance(text, ft.Text) else ft.Text(text)
    label.expand = True
    return ft.PopupMenuItem(content=ft.Row([ft.Icon(icon), label], spacing=12), **options)


def menu_key() -> str:
    """A key of its own for every context menu.

    The client registers a menu for ``open`` only when it creates the menu's widget.
    A redraw that keeps the row but replaces its menu would otherwise reuse that
    widget, and ``open`` on the new menu would time out.
    """
    return f"menu-{uuid4().hex}"


def tap_menu(
    content: ft.Control,
    label: str,
    items: list[ft.PopupMenuItem],
    *,
    on_failed: Callable[[], None],
    merge_semantics: bool = True,
    padding: ft.PaddingValue | None = None,
    min_height: int | None = 64,
    border_radius: ft.BorderRadiusValue = ROW_RADIUS,
) -> ft.ContextMenu:
    """A tappable entry with ripple inside its bounds, opening its menu where tapped.

    Merged semantics expose the entry as one button. Pass False when the content has
    controls of its own, such as a switch, that must stay separate accessibility nodes.
    """
    tap: ft.TapEvent[ft.Container] | None = None

    def pressed(event: ft.TapEvent[ft.Container]) -> None:
        nonlocal tap
        tap = event

    async def opening(event: ft.Event) -> None:
        nonlocal tap
        position = tap if isinstance(event.control, ft.Container) else None
        tap = None
        try:
            await menu.open(
                local_position=position.local_position if position else None,
                global_position=position.global_position if position else None,
            )
        except Exception:
            logger.exception("Entry menu could not be opened")
            on_failed()

    target: ft.Control = ft.Semantics(
        label=label,
        button=True,
        container=not merge_semantics,
        on_tap=opening,
        content=ft.Container(
            content,
            min_height=min_height,
            padding=ft.Padding.symmetric(horizontal=4, vertical=8) if padding is None else padding,
            border_radius=border_radius,
            ink=True,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
            on_tap_down=pressed,
            on_click=opening,
        ),
    )
    menu = ft.ContextMenu(
        key=menu_key(),
        content=ft.MergeSemantics(content=target) if merge_semantics else target,
        secondary_trigger=None,
        tertiary_trigger=None,
        items=items,
    )
    return menu


def settings_field(row: ft.Row) -> ft.Container:
    return ft.Container(content=row, width=480)


def settings_section(content: ft.Control, *, expandable: bool = False) -> ft.Container:
    return ft.Container(
        content=content,
        padding=0 if expandable else 16,
        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
        border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS if expandable else None,
    )


def settings_expander(tile: ft.ExpansionTile) -> ft.Container:
    tile.tile_padding = 16
    tile.shape = ft.RoundedRectangleBorder()
    tile.collapsed_shape = ft.RoundedRectangleBorder()
    return settings_section(tile, expandable=True)


def month_navigation(
    previous: ft.IconButton, heading: ft.Control, following: ft.IconButton
) -> ft.Row:
    for button in (previous, following):
        button.icon_size = 20
        button.padding = 14
        button.visual_density = ft.VisualDensity.STANDARD
        button.size_constraints = ft.BoxConstraints(min_width=48, min_height=48)
    return ft.Row([previous, heading, following], spacing=8)
