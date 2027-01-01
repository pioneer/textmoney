"""The app's one look, built from a color theme for both appearances.

Controls use `ft.Colors` roles only, so switching the theme means replacing `page.theme`
and `page.dark_theme`. Some roles have a fixed meaning here; see docs/architecture.md.
"""

import flet as ft

from app.ui.palettes import DEFAULT_PALETTE, PALETTES, Palette, desktop_palette

CORNER_RADIUS = 12
DESKTOP_CORNER_RADIUS = 8
# A highlighted or rippling row, on every device; a card keeps CORNER_RADIUS around it.
ROW_RADIUS = 8
_SHADOW = "#000000"
# Error colors are the same in every theme, so overspending is always the same red.
_LIGHT_ERRORS = ("#ba1a1a", "#ffffff", "#ffdad6", "#410002")
_DARK_ERRORS = ("#ffb4ab", "#690005", "#93000a", "#ffdad6")


def desktop_pointer(page: ft.Page, *, mobile_preview: bool = False) -> bool:
    return not mobile_preview and page.platform in {
        ft.PagePlatform.LINUX,
        ft.PagePlatform.WINDOWS,
        ft.PagePlatform.MACOS,
    }


def click_cursor() -> dict[ft.ControlState, ft.MouseCursor]:
    return {
        ft.ControlState.DISABLED: ft.MouseCursor.BASIC,
        ft.ControlState.DEFAULT: ft.MouseCursor.CLICK,
    }


def _button_style(*, fill: str, edge: str, text: str, ink: str, desktop: bool) -> ft.ButtonStyle:
    foreground: dict[ft.ControlState, str] = {
        ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ink),
        ft.ControlState.DEFAULT: text,
    }
    return ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=DESKTOP_CORNER_RADIUS if desktop else CORNER_RADIUS),
        side=ft.BorderSide(1, edge),
        elevation=0 if desktop else {ft.ControlState.DISABLED: 0, ft.ControlState.DEFAULT: 1},
        # Without an explicit shadow color an OutlinedButton draws no shadow.
        shadow_color=_SHADOW,
        bgcolor=fill,
        color=foreground,
        icon_color=foreground,
    )


def raised_style(*, desktop: bool = False) -> ft.ButtonStyle:
    """The boxed look of `Button`, for a control that only sometimes has a box."""
    return _button_style(
        fill=ft.Colors.SURFACE_CONTAINER_LOWEST,
        edge=ft.Colors.OUTLINE_VARIANT,
        text=ft.Colors.PRIMARY,
        ink=ft.Colors.ON_SURFACE,
        desktop=desktop,
    )


def add_style() -> ft.ButtonStyle:
    """The one filled button: Add transaction in the desktop header."""
    # Flet fills whatever a button's own style leaves out with its defaults, not the theme's.
    return ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=DESKTOP_CORNER_RADIUS),
        side=ft.BorderSide(0, ft.Colors.TRANSPARENT),
        padding=ft.Padding.symmetric(horizontal=16),
        bgcolor={
            ft.ControlState.DISABLED: ft.Colors.with_opacity(0.38, ft.Colors.TERTIARY),
            ft.ControlState.DEFAULT: ft.Colors.TERTIARY,
        },
        color=ft.Colors.ON_TERTIARY,
        icon_color=ft.Colors.ON_TERTIARY,
        overlay_color=ft.Colors.with_opacity(0.12, ft.Colors.ON_TERTIARY),
    )


def _color_scheme(p: Palette, *, dark: bool) -> ft.ColorScheme:
    error, on_error, error_container, on_error_container = _DARK_ERRORS if dark else _LIGHT_ERRORS
    return ft.ColorScheme(
        surface=p.page,
        surface_container_lowest=p.field,
        surface_container_low=p.card,
        # Cards inside dialogs: a dialog can have the card color itself.
        surface_container=p.dialog_card,
        surface_container_high=p.tile,
        surface_container_highest=p.tile,
        on_surface=p.ink,
        on_surface_variant=p.muted,
        primary=p.primary,
        on_primary=p.on_primary,
        secondary=p.primary,
        on_secondary=p.on_primary,
        primary_container=p.track,
        on_primary_container=p.on_track,
        secondary_container=p.tile,
        on_secondary_container=p.on_tile,
        tertiary=p.add,
        on_tertiary=p.on_add,
        tertiary_container=p.notice,
        on_tertiary_container=p.on_notice,
        primary_fixed=p.pill,
        on_primary_fixed=p.on_pill,
        tertiary_fixed=p.total or p.track,
        on_tertiary_fixed=p.on_total or p.on_track,
        secondary_fixed=p.nav,
        on_secondary_fixed=p.on_nav,
        outline_variant=p.edge,
        error=error,
        on_error=on_error,
        error_container=error_container,
        on_error_container=on_error_container,
    )


def _theme(p: Palette, *, dark: bool, desktop: bool) -> ft.Theme:
    if desktop:
        p = desktop_palette(p, dark=dark)
    radius = DESKTOP_CORNER_RADIUS if desktop else CORNER_RADIUS
    elevation = 0 if desktop else 1
    side = ft.BorderSide(1, p.edge)
    shape = ft.RoundedRectangleBorder(radius=radius)
    error = (_DARK_ERRORS if dark else _LIGHT_ERRORS)[0]

    def button() -> ft.ButtonStyle:
        return _button_style(fill=p.field, edge=p.edge, text=p.primary, ink=p.ink, desktop=desktop)

    def box(line: ft.BorderSide) -> ft.OutlineInputBorder:
        return ft.OutlineInputBorder(border_radius=radius, side=line)

    theme = ft.Theme(
        color_scheme_seed=p.primary,
        scaffold_bgcolor=p.page,
        color_scheme=_color_scheme(p, dark=dark),
        button_theme=ft.ButtonTheme(style=button()),
        outlined_button_theme=ft.OutlinedButtonTheme(style=button()),
        filled_button_theme=ft.FilledButtonTheme(style=button()),
        list_tile_theme=ft.ListTileTheme(shape=ft.RoundedRectangleBorder(radius=ROW_RADIUS)),
        segmented_button_theme=ft.SegmentedButtonTheme(
            style=ft.ButtonStyle(
                shape=shape, side=side, elevation=elevation, shadow_color=_SHADOW, bgcolor=p.field
            )
        ),
        # For the fields without a `FieldSurface`; the wrapped ones replace the border.
        input_decoration_theme=ft.InputDecorationTheme(
            filled=True,
            fill_color=p.field,
            border={
                ft.ControlState.FOCUSED: box(ft.BorderSide(2, p.primary)),
                ft.ControlState.ERROR: box(ft.BorderSide(1, error)),
                ft.ControlState.DEFAULT: box(side),
            },
        ),
        # A plain `ft.Card` is the raised box behind a field.
        card_theme=ft.CardTheme(
            elevation=elevation,
            margin=0,
            color=p.field,
            shadow_color=_SHADOW,
            shape=ft.RoundedRectangleBorder(radius=radius, side=side),
        ),
        navigation_rail_theme=ft.NavigationRailTheme(
            bgcolor=p.nav,
            indicator_color=ft.Colors.TRANSPARENT,
            selected_label_text_style=ft.TextStyle(color=p.on_nav),
            unselected_label_text_style=ft.TextStyle(color=p.on_nav),
        ),
        bottom_appbar_theme=ft.BottomAppBarTheme(bgcolor=p.nav),
        dialog_theme=ft.DialogTheme(bgcolor=p.dialog),
        dropdown_theme=ft.DropdownTheme(menu_style=ft.MenuStyle(bgcolor=p.dialog)),
        popup_menu_theme=ft.PopupMenuTheme(color=p.dialog),
        date_picker_theme=ft.DatePickerTheme(
            bgcolor=p.dialog,
            header_bgcolor=p.dialog,
            range_picker_bgcolor=p.dialog,
            range_picker_header_bgcolor=p.dialog,
        ),
        time_picker_theme=ft.TimePickerTheme(bgcolor=p.dialog),
        floating_action_button_theme=ft.FloatingActionButtonTheme(
            bgcolor=ft.Colors.TERTIARY,
            foreground_color=ft.Colors.ON_TERTIARY,
            size_constraints=ft.BoxConstraints(min_width=56, min_height=56, max_height=56),
        ),
    )
    if desktop:
        # Flutter's own search box is a tinted pill with a shadow, unlike the other fields.
        theme.search_bar_theme = ft.SearchBarTheme(
            bgcolor=p.field,
            elevation=0,
            shape=shape,
            border_side=side,
        )
    if dark:
        theme.surfaces = ft.ThemeSurfaces.TONAL
    return _desktop_actions(theme) if desktop else theme


def _desktop_actions(theme: ft.Theme) -> ft.Theme:
    """Add the pointer cursor without losing the look the button themes carry."""
    for buttons in (theme.button_theme, theme.outlined_button_theme, theme.filled_button_theme):
        if buttons is not None and buttons.style is not None:
            buttons.style.mouse_cursor = click_cursor()
    style = ft.ButtonStyle(mouse_cursor=click_cursor())
    theme.text_button_theme = ft.TextButtonTheme(style=style)
    theme.icon_button_theme = ft.IconButtonTheme(style=style)
    if theme.popup_menu_theme is not None:
        theme.popup_menu_theme.mouse_cursor = click_cursor()
    if theme.floating_action_button_theme is not None:
        theme.floating_action_button_theme.hover_color = ft.Colors.with_opacity(
            0.7, ft.Colors.ON_TERTIARY
        )
        theme.floating_action_button_theme.hover_elevation = 12
    return theme


def light_theme(name: str = DEFAULT_PALETTE, *, desktop: bool = False) -> ft.Theme:
    return _theme(PALETTES[name][0], dark=False, desktop=desktop)


def dark_theme(name: str = DEFAULT_PALETTE, *, desktop: bool = False) -> ft.Theme:
    return _theme(PALETTES[name][1], dark=True, desktop=desktop)
