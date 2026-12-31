from unittest.mock import MagicMock

import flet as ft
import pytest

from app.ui.fields import (
    DESKTOP_FIELD_HEIGHT,
    FIELD_HEIGHT,
    FieldSurface,
    field_height,
    field_of,
    mark_input,
    pinned_field_height,
)
from app.ui.tree_style import CategoryMenuAnchor


def line(field: ft.TextField | ft.Dropdown, state: ft.ControlState) -> tuple[float, str | None]:
    assert isinstance(field.border, dict)
    border = field.border[state]
    assert isinstance(border, ft.UnderlineInputBorder)
    assert border.side is not None
    return border.side.width, str(border.side.color)


@pytest.mark.parametrize(
    "platform,height,pinned",
    [
        (ft.PagePlatform.ANDROID, FIELD_HEIGHT, None),
        (ft.PagePlatform.IOS, FIELD_HEIGHT, None),
        (None, FIELD_HEIGHT, None),
        (ft.PagePlatform.LINUX, DESKTOP_FIELD_HEIGHT, DESKTOP_FIELD_HEIGHT),
        (ft.PagePlatform.WINDOWS, DESKTOP_FIELD_HEIGHT, DESKTOP_FIELD_HEIGHT),
        (ft.PagePlatform.MACOS, DESKTOP_FIELD_HEIGHT, DESKTOP_FIELD_HEIGHT),
    ],
)
def test_box_height_follows_the_platform(
    monkeypatch: pytest.MonkeyPatch,
    platform: ft.PagePlatform | None,
    height: int,
    pinned: int | None,
) -> None:
    assert field_height(platform) == height
    assert pinned_field_height(platform) == pinned
    page = MagicMock(spec=ft.Page)
    page.platform = platform
    monkeypatch.setattr(FieldSurface, "page", property(lambda _: page))
    surface = FieldSurface(ft.TextField())
    surface.before_update()
    assert surface.card.height == height


def test_box_lies_behind_the_field_and_follows_it() -> None:
    field = ft.TextField(width=200, expand=True, visible=False, col=6)
    surface = FieldSurface(field)
    assert surface.controls == [surface.card, field]
    assert surface.wrapped is field and surface.field is field
    assert surface.width == 200 and surface.expand is True and surface.col == 6
    assert not surface.visible
    assert field.filled and field.fill_color == ft.Colors.TRANSPARENT
    # The app shows, hides and resizes the field itself.
    field.visible, field.width, field.expand = True, None, False
    surface.before_update()
    assert surface.visible and surface.width is None and surface.expand is False


def test_margin_moves_to_the_box() -> None:
    field = ft.TextField(margin=ft.Margin.only(top=12))
    surface = FieldSurface(field)
    assert surface.margin == ft.Margin.only(top=12) and field.margin is None


def test_category_menu_is_wrapped_with_its_dropdown_as_the_field() -> None:
    dropdown = ft.Dropdown(menu_height=480, expand=True)
    anchor = CategoryMenuAnchor(dropdown)
    surface = FieldSurface(anchor)
    assert surface.wrapped is anchor and surface.field is dropdown
    assert field_of(surface) is dropdown and field_of(anchor) is dropdown
    other = ft.Text()
    assert field_of(other) is other and field_of(dropdown) is dropdown


@pytest.mark.parametrize("control", [ft.TextField, ft.Dropdown])
def test_own_line_shows_focus_errors_and_a_requested_mark(
    control: type[ft.TextField] | type[ft.Dropdown],
) -> None:
    field = control()
    FieldSurface(field)
    none = (0, str(ft.Colors.TRANSPARENT))
    wrong = (2, str(ft.Colors.ERROR))
    assert line(field, ft.ControlState.DEFAULT) == none
    assert line(field, ft.ControlState.DISABLED) == none
    assert line(field, ft.ControlState.ERROR) == wrong
    assert line(field, ft.ControlState.FOCUSED) == (2, str(ft.Colors.PRIMARY))
    mark_input(field, error=True)
    assert line(field, ft.ControlState.DEFAULT) == wrong
    # Wrapping it again, as a resized layout does, keeps the mark.
    FieldSurface(field)
    assert line(field, ft.ControlState.DEFAULT) == wrong
    mark_input(field, error=False)
    assert line(field, ft.ControlState.DEFAULT) == none
