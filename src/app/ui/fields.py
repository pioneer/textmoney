"""The raised box behind an input.

Flet inputs cannot draw a shadow, so the layout places each one in a `FieldSurface`.
The input itself stays the object handlers, focus, values and `visible` work on.
"""

import flet as ft

from app.ui.tree_style import CategoryMenuAnchor

# Flutter's standard and compact density. A desktop platform draws its inputs compact.
FIELD_HEIGHT = 56
DESKTOP_FIELD_HEIGHT = 48
_DESKTOP = {ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS}


def field_height(platform: ft.PagePlatform | None) -> int:
    return DESKTOP_FIELD_HEIGHT if platform in _DESKTOP else FIELD_HEIGHT


def pinned_field_height(platform: ft.PagePlatform | None) -> float | None:
    """The height a category menu must be held to where fields are drawn compact."""
    return DESKTOP_FIELD_HEIGHT if platform in _DESKTOP else None


def mark_input(field: ft.TextField | ft.Dropdown, *, error: bool) -> None:
    """Draw a wrapped input's own line: focus, its error text, and a mark asked for here."""

    def line(width: float, color: str) -> ft.UnderlineInputBorder:
        return ft.UnderlineInputBorder(border_radius=12, side=ft.BorderSide(width, color))

    wrong = line(2, ft.Colors.ERROR)
    none = line(0, ft.Colors.TRANSPARENT)
    field.border = {
        ft.ControlState.ERROR: wrong,
        ft.ControlState.FOCUSED: line(2, ft.Colors.PRIMARY),
        ft.ControlState.DISABLED: none,
        ft.ControlState.DEFAULT: wrong if error else none,
    }


class FieldSurface(ft.Stack):
    """The raised box behind one input; helper and error text stay below it."""

    def __init__(self, content: ft.TextField | ft.Dropdown | CategoryMenuAnchor) -> None:
        self.field = content.dropdown if isinstance(content, CategoryMenuAnchor) else content
        # Its color, edge, shadow and corners come from the page's `card_theme`.
        self.card = ft.Card(left=0, right=0, top=0, height=FIELD_HEIGHT)
        super().__init__(
            [self.card, content],
            fit=ft.StackFit.PASS_THROUGH,
            clip_behavior=ft.ClipBehavior.NONE,
            expand=content.expand,
            width=self.field.width,
            visible=self.field.visible,
        )
        self.col = content.col
        # A margin on the field would move it out of its box.
        if isinstance(content, ft.TextField | ft.Dropdown) and content.margin is not None:
            self.margin, content.margin = content.margin, None
        self.field.filled = True
        self.field.fill_color = ft.Colors.TRANSPARENT
        # A field wrapped again keeps the mark it already has.
        if not isinstance(self.field.border, dict):
            mark_input(self.field, error=False)

    @property
    def wrapped(self) -> ft.Control:
        """What was wrapped: the input, or the menu anchor around it."""
        return self.controls[1]

    def before_update(self) -> None:
        super().before_update()
        # The app hides and resizes the field itself, so the box has to follow it.
        self.visible = self.field.visible
        self.width, self.expand = self.field.width, self.wrapped.expand
        try:
            platform = self.page.platform
        except RuntimeError:  # not on a page yet
            return
        self.card.height = field_height(platform)


def field_of(control: ft.Control) -> ft.Control:
    """The input inside a `FieldSurface` or `CategoryMenuAnchor`, or the control itself.

    A `Semantics` that only names the field for Android is looked through.
    """
    if isinstance(control, ft.Semantics) and control.content is not None:
        return field_of(control.content)
    if isinstance(control, FieldSurface):
        return control.field
    if isinstance(control, CategoryMenuAnchor):
        return control.dropdown
    return control
