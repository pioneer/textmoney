"""Shared layout for category and account hierarchy rows."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import flet as ft
import flet.canvas as fc
from popup_keyboard import MobileCategoryMenu

from app.icons import DISPLAY_SIZE

TREE_ROW_HEIGHT = 40
TREE_MENU_ROW_HEIGHT = 40
TREE_MOBILE_MENU_ROW_HEIGHT = 48
TREE_INDENT = 16


class CategoryMenuAnchor(fc.Canvas):
    def __init__(
        self,
        dropdown: ft.Dropdown,
        *,
        menu_style_provider: Callable[[], ft.MenuStyle | None] | None = None,
        mobile: bool = False,
        menu_height: float | None = None,
    ) -> None:
        height = dropdown.height or 56
        base_menu_height = dropdown.menu_height
        base_menu_style = dropdown.menu_style
        if menu_height is not None:
            dropdown.menu_height = menu_height
        super().__init__(
            content=(
                MobileCategoryMenu(
                    dropdown,
                    menu_height_limit=float(dropdown.menu_height or 672),
                    alignment=ft.Alignment.CENTER_LEFT,
                )
                if mobile
                else ft.Container(dropdown, alignment=ft.Alignment.CENTER_LEFT)
            ),
            height=height,
            expand=dropdown.expand,
            on_resize=self._resized,
        )
        self.dropdown = dropdown
        self._closed_height = height
        self._base_menu_height = base_menu_height
        self._base_menu_style = base_menu_style
        self._menu_style_provider = menu_style_provider
        self._field_height: float | None = float(height)
        self._align_menu()

    def restore(self) -> None:
        self.dropdown.menu_height = self._base_menu_height
        self.dropdown.menu_style = self._base_menu_style

    def before_update(self) -> None:
        super().before_update()
        # A fixed height would squeeze the field to make room for its error text.
        self.height = None if self.dropdown.error_text else self._closed_height
        self._align_menu()

    def _align_menu(self) -> None:
        if not self._field_height or self.dropdown.menu_height is None:
            return
        options_height = sum(
            float(option.content.height or TREE_MOBILE_MENU_ROW_HEIGHT)
            if isinstance(option.content, (ft.Container, fc.Canvas))
            else TREE_MOBILE_MENU_ROW_HEIGHT
            for option in self.dropdown.options
        )
        menu_height = min(float(self.dropdown.menu_height), options_height + 16)
        style = self._base_menu_style
        if style is None and self._menu_style_provider is not None:
            style = self._menu_style_provider()
        self.dropdown.menu_style = replace(
            style or ft.MenuStyle(),
            alignment=ft.Alignment(-1, -menu_height / self._field_height),
            padding=ft.Padding.symmetric(vertical=8),
        )

    def _resized(self, event: fc.CanvasResizeEvent) -> None:
        if event.height > 0 and event.height != self._field_height:
            self._field_height = event.height
            self._align_menu()
            self.update()


class CategoryConnectorRow(fc.Canvas):
    def __init__(
        self,
        content: ft.Container,
        continued: tuple[bool, ...],
        *,
        header_height: float | None = None,
        branch_length: float = TREE_INDENT / 2,
    ) -> None:
        super().__init__(content=content, height=content.height, on_resize=self._resized)
        self.continued = continued
        self._header_height = header_height
        self._branch_length = branch_length
        self._draw(float(content.height or header_height or TREE_MENU_ROW_HEIGHT))

    def _draw(self, height: float) -> None:
        self._row_height = height
        center = min(self._header_height or height, height) / 2
        shapes: list[fc.Shape] = []
        paint = ft.Paint(
            color=ft.Colors.OUTLINE_VARIANT,
            stroke_width=1.25,
            style=ft.PaintingStyle.STROKE,
        )
        for level, continued in enumerate(self.continued):
            position = TREE_INDENT * level + TREE_INDENT / 4
            if level < len(self.continued) - 1:
                if continued:
                    shapes.append(fc.Line(position, 0, position, height, paint))
                continue
            end = position + self._branch_length
            if continued:
                shapes.extend(
                    [
                        fc.Line(position, 0, position, height, paint),
                        fc.Line(position, center, end, center, paint),
                    ]
                )
            else:
                radius = min(TREE_INDENT * 3 / 16, center)
                shapes.append(
                    fc.Path(
                        elements=[
                            fc.Path.MoveTo(position, 0),
                            fc.Path.LineTo(position, center - radius),
                            fc.Path.QuadraticTo(position, center, position + radius, center),
                            fc.Path.LineTo(end, center),
                        ],
                        paint=paint,
                    )
                )
        self.shapes = shapes

    def _resized(self, event: fc.CanvasResizeEvent) -> None:
        if event.height > 0 and event.height != self._row_height:
            self._draw(event.height)
            self.update()


def compact_tree_theme() -> ft.Theme:
    return ft.Theme(
        icon_theme=ft.IconTheme(size=DISPLAY_SIZE),
        list_tile_theme=ft.ListTileTheme(
            # COMPACT density subtracts 4, leaving the entity label's 8-pixel gap.
            horizontal_spacing=12,
            min_leading_width=DISPLAY_SIZE,
            min_vertical_padding=0,
        ),
    )


class CompactTree(ft.Container):
    """Applies the compact tree theme in light and dark mode.

    Flet resolves a container's `theme` only in light mode and `dark_theme` in dark
    mode, so setting one alone leaves expansion headers at Flutter's default height
    and spacing in the other.
    """

    def __init__(self, content: ft.Control | None = None, **options: Any) -> None:
        super().__init__(
            content=content,
            theme=compact_tree_theme(),
            dark_theme=compact_tree_theme(),
            **options,
        )


def compact_tree_leaf(title: ft.Control, *, data: str | None = None) -> ft.ListTile:
    return ft.ListTile(
        title=title,
        data=data,
        dense=True,
        min_height=TREE_ROW_HEIGHT,
        min_vertical_padding=0,
        visual_density=ft.VisualDensity.COMPACT,
        content_padding=0,
    )


def compact_tree_tile(tile: ft.ExpansionTile) -> ft.ExpansionTile:
    tile.affinity = ft.TileAffinity.LEADING
    tile.dense = True
    tile.min_tile_height = TREE_ROW_HEIGHT
    tile.visual_density = ft.VisualDensity.COMPACT
    tile.tile_padding = 0
    tile.controls_padding = ft.Padding.only(left=16)
    tile.expanded_cross_axis_alignment = ft.CrossAxisAlignment.STRETCH
    tile.shape = ft.RoundedRectangleBorder()
    tile.collapsed_shape = ft.RoundedRectangleBorder()
    return tile
