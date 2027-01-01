from decimal import Decimal
from itertools import product
from unittest.mock import MagicMock

import flet as ft
import pytest

from app.domain.ledger import LedgerError
from app.ui.budgets import budget_progress_bar
from app.ui.finance import FinanceView
from app.ui.journal_viewer import highlight_spans
from app.ui.palettes import DEFAULT_PALETTE, PALETTES, desktop_palette
from app.ui.theme import add_style, dark_theme, light_theme, raised_style
from app.ui.tree_style import CategoryMenuAnchor

APPEARANCES = [(name, dark) for name, dark in product(PALETTES, (False, True))]
APPEARANCE_IDS = [f"{name}-{'dark' if dark else 'light'}" for name, dark in APPEARANCES]


def theme_of(name: str, dark: bool, *, desktop: bool = False) -> ft.Theme:
    return (dark_theme if dark else light_theme)(name, desktop=desktop)


def test_themes_are_listed_in_order_and_mint_is_the_default() -> None:
    assert list(PALETTES) == [
        "mint",
        "teal",
        "grey",
        "sunflower",
        "tangerine",
        "berry",
        "violet",
        "espresso",
    ]
    assert DEFAULT_PALETTE == "mint"
    assert light_theme() == light_theme("mint") and dark_theme() == dark_theme("mint")


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_every_theme_takes_its_colors_from_its_own_palette(name: str, dark: bool) -> None:
    palette = PALETTES[name][dark]
    theme = theme_of(name, dark)
    scheme = theme.color_scheme
    assert scheme is not None
    assert theme.color_scheme_seed == scheme.primary == palette.primary
    assert theme.scaffold_bgcolor == scheme.surface == palette.page
    assert scheme.surface_container_low == palette.card
    assert scheme.surface_container == palette.dialog_card
    assert scheme.surface_container_lowest == palette.field
    assert scheme.tertiary == palette.add and scheme.tertiary_container == palette.notice
    assert scheme.primary_fixed == palette.pill and scheme.secondary_fixed == palette.nav
    assert theme.navigation_rail_theme is not None
    assert theme.navigation_rail_theme.bgcolor == palette.nav
    assert theme.navigation_rail_theme.indicator_color == ft.Colors.TRANSPARENT
    assert theme.bottom_appbar_theme is not None
    assert theme.bottom_appbar_theme.bgcolor == palette.nav
    assert theme.dialog_theme is not None and theme.dialog_theme.bgcolor == palette.dialog
    assert theme.popup_menu_theme is not None
    assert theme.popup_menu_theme.color == palette.dialog
    assert theme.dropdown_theme is not None and theme.dropdown_theme.menu_style is not None
    assert theme.dropdown_theme.menu_style.bgcolor == palette.dialog
    assert theme.date_picker_theme is not None
    assert theme.date_picker_theme.bgcolor == palette.dialog
    assert theme.time_picker_theme is not None
    assert theme.time_picker_theme.bgcolor == palette.dialog


def test_overspending_is_the_same_red_in_every_theme() -> None:
    for dark in (False, True):
        errors = set()
        for name in PALETTES:
            scheme = theme_of(name, dark).color_scheme
            assert scheme is not None
            errors.add(
                (scheme.error, scheme.on_error, scheme.error_container, scheme.on_error_container)
            )
        assert len(errors) == 1


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_buttons_fields_and_cards_share_corners_edge_and_shadow(name: str, dark: bool) -> None:
    palette = PALETTES[name][dark]
    theme = theme_of(name, dark)
    edge = ft.BorderSide(1, palette.edge)
    buttons = (theme.button_theme, theme.outlined_button_theme, theme.filled_button_theme)
    for button in buttons:
        assert button is not None and button.style is not None
        assert button.style.shape == ft.RoundedRectangleBorder(radius=12)
        assert button.style.side == edge and button.style.bgcolor == palette.field
    assert theme.card_theme is not None
    assert theme.card_theme.shape == ft.RoundedRectangleBorder(radius=12, side=edge)
    assert theme.card_theme.color == palette.field and theme.card_theme.elevation == 1
    # A text action stays plain.
    assert theme.text_button_theme is None


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_desktop_adds_the_pointer_cursor_to_boxed_buttons(name: str, dark: bool) -> None:
    mobile = theme_of(name, dark)
    desktop = theme_of(name, dark, desktop=True)
    assert desktop.button_theme is not None and desktop.button_theme.style is not None
    assert mobile.button_theme is not None and mobile.button_theme.style is not None
    assert desktop.button_theme.style.mouse_cursor is not None
    assert mobile.button_theme.style.mouse_cursor is None


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_desktop_surfaces_are_neutral_and_accents_are_the_themes_own(name: str, dark: bool) -> None:
    palette = PALETTES[name][dark]
    neutral = desktop_palette(palette, dark=dark)
    scheme = theme_of(name, dark, desktop=True).color_scheme
    mint = theme_of("mint", dark, desktop=True).color_scheme
    assert scheme is not None and mint is not None
    for role in (
        "surface",
        "surface_container_low",
        "surface_container",
        "surface_container_lowest",
        "on_surface",
        "on_surface_variant",
        "outline_variant",
        "secondary_fixed",
        "on_secondary_fixed",
        "tertiary_fixed",
        "on_tertiary_fixed",
    ):
        assert getattr(scheme, role) == getattr(mint, role), role
    assert scheme.surface == neutral.page == ("#181818" if dark else "#ffffff")
    assert scheme.tertiary_fixed == ("#2c2c2c" if dark else "#ededed")
    assert scheme.primary == palette.primary and scheme.tertiary == palette.add
    assert scheme.primary_container == palette.track
    assert scheme.secondary_container == palette.tile
    assert scheme.primary_fixed == palette.pill
    assert scheme.tertiary_container == palette.notice


def test_desktop_themes_can_still_be_told_apart() -> None:
    for dark in (False, True):
        accents = set()
        for name in PALETTES:
            scheme = theme_of(name, dark, desktop=True).color_scheme
            assert scheme is not None
            accents.add((scheme.primary, scheme.primary_fixed, scheme.tertiary))
        assert len(accents) == len(PALETTES)


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_desktop_controls_are_flat_with_small_corners(name: str, dark: bool) -> None:
    neutral = desktop_palette(PALETTES[name][dark], dark=dark)
    theme = theme_of(name, dark, desktop=True)
    edge = ft.BorderSide(1, neutral.edge)
    shape = ft.RoundedRectangleBorder(radius=8)
    for button in (theme.button_theme, theme.outlined_button_theme, theme.filled_button_theme):
        assert button is not None and button.style is not None
        assert button.style.elevation == 0 and button.style.side == edge
        assert button.style.shape == shape
    assert theme.segmented_button_theme is not None
    segments = theme.segmented_button_theme.style
    assert segments is not None and segments.elevation == 0 and segments.shape == shape
    assert theme.card_theme is not None and theme.card_theme.elevation == 0
    assert theme.card_theme.shape == ft.RoundedRectangleBorder(radius=8, side=edge)
    assert theme.input_decoration_theme is not None
    fields = theme.input_decoration_theme.border
    assert isinstance(fields, dict)
    for border in fields.values():
        assert isinstance(border, ft.OutlineInputBorder) and border.border_radius == 8
    search = theme.search_bar_theme
    assert search is not None and search.elevation == 0
    assert search.shape == shape and search.border_side == edge
    assert search.bgcolor == neutral.field
    assert theme_of(name, dark).search_bar_theme is None


@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_phone_total_bands_keep_the_color_of_the_budget_track(name: str, dark: bool) -> None:
    scheme = theme_of(name, dark).color_scheme
    assert scheme is not None
    assert scheme.tertiary_fixed == scheme.primary_container == PALETTES[name][dark].track
    assert scheme.on_tertiary_fixed == scheme.on_primary_container


def test_raised_style_names_roles_so_it_follows_the_theme() -> None:
    style = raised_style()
    assert style.bgcolor == ft.Colors.SURFACE_CONTAINER_LOWEST
    assert style.side == ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)
    assert style.shape == ft.RoundedRectangleBorder(radius=12)


def test_raised_style_is_flat_on_desktop() -> None:
    style = raised_style(desktop=True)
    assert style.elevation == 0
    assert style.shape == ft.RoundedRectangleBorder(radius=8)


def test_add_button_style_leaves_nothing_to_flets_own_defaults() -> None:
    style = add_style()
    assert style.shape == ft.RoundedRectangleBorder(radius=8)
    assert style.side == ft.BorderSide(0, ft.Colors.TRANSPARENT)
    assert style.padding is not None and style.overlay_color is not None
    assert style.color == style.icon_color == ft.Colors.ON_TERTIARY
    assert isinstance(style.bgcolor, dict)
    assert style.bgcolor[ft.ControlState.DEFAULT] == ft.Colors.TERTIARY
    assert style.bgcolor[ft.ControlState.DISABLED] == ft.Colors.with_opacity(
        0.38, ft.Colors.TERTIARY
    )


def test_navigation_marks_the_selected_screen_with_the_pill() -> None:
    view = FinanceView()
    view._build_navigation()
    selected_icon = view.nav_rail.destinations[0].selected_icon
    assert isinstance(selected_icon, ft.Container)
    assert selected_icon.bgcolor == ft.Colors.PRIMARY_FIXED
    pill, unselected = view.bottom_items[0][0], view.bottom_items[1][0]
    assert pill.bgcolor == ft.Colors.PRIMARY_FIXED and unselected.bgcolor is None
    assert view.bottom_add.bgcolor == ft.Colors.TERTIARY


def test_desktop_add_button_uses_the_add_color_and_waits_for_a_journal() -> None:
    view = FinanceView()
    assert view.fab.content is view.fab_surface
    assert view.fab.on_click == view._new_transaction
    assert view.fab.disabled
    assert view.fab_surface.opacity == 0.38
    assert view.fab_surface.bgcolor == ft.Colors.TERTIARY


@pytest.mark.parametrize("desktop", [True, False])
def test_fab_cursor_tracks_readiness_without_changing_mobile(desktop: bool) -> None:
    view = FinanceView()
    view._desktop_pointer = desktop
    view._set_fab_ready(True)
    assert not view.fab.disabled
    assert view.fab.mouse_cursor == (ft.MouseCursor.CLICK if desktop else None)
    assert view.fab_surface.opacity == 0.9
    view._set_fab_ready(False)
    assert view.fab.disabled
    assert view.fab.mouse_cursor is None
    assert view.fab_surface.opacity == 0.38


@pytest.mark.parametrize("consumed,expected", [("-5", 0), ("50", 0.5), ("125", 1)])
def test_budget_bar_keeps_its_value_and_turns_red_when_overspent(
    consumed: str, expected: float
) -> None:
    progress = budget_progress_bar(Decimal(consumed), False, compact=True)
    assert progress.value == expected
    assert progress.height == progress.bar_height == 3
    assert progress.color == ft.Colors.PRIMARY
    assert progress.bgcolor == ft.Colors.PRIMARY_CONTAINER
    overspent = budget_progress_bar(Decimal(consumed), True)
    assert overspent.value == expected and overspent.color == ft.Colors.ERROR


@pytest.mark.parametrize("background", ["#ffffff", "#223344", None])
def test_category_menu_positioning_preserves_visual_style(background: str | None) -> None:
    style = ft.MenuStyle(bgcolor=background, elevation=5)
    dropdown = ft.Dropdown(menu_height=480, menu_style=style)
    anchor = CategoryMenuAnchor(dropdown)
    assert dropdown.menu_style is not None
    assert dropdown.menu_style.bgcolor == style.bgcolor
    assert dropdown.menu_style.elevation == style.elevation
    assert dropdown.menu_style.alignment is not None
    assert style.alignment is None
    anchor.before_update()
    assert dropdown.menu_style.bgcolor == style.bgcolor
    assert dropdown.menu_style.elevation == style.elevation


@pytest.mark.parametrize(
    "mode,brightness,dark",
    [
        (ft.ThemeMode.LIGHT, ft.Brightness.DARK, False),
        (ft.ThemeMode.DARK, ft.Brightness.LIGHT, True),
        (ft.ThemeMode.SYSTEM, ft.Brightness.LIGHT, False),
        (ft.ThemeMode.SYSTEM, ft.Brightness.DARK, True),
        (ft.ThemeMode.SYSTEM, None, False),
    ],
)
@pytest.mark.parametrize("dark_background", [None, "#223344"])
def test_category_menu_uses_active_account_dropdown_theme(
    monkeypatch: pytest.MonkeyPatch,
    mode: ft.ThemeMode,
    brightness: ft.Brightness | None,
    dark: bool,
    dark_background: str | None,
) -> None:
    page = MagicMock(spec=ft.Page)
    page.theme = light_theme()
    page.dark_theme = ft.Theme(
        dropdown_theme=ft.DropdownTheme(menu_style=ft.MenuStyle(bgcolor=dark_background))
    )
    page.theme_mode = mode
    page.platform_brightness = brightness
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    dropdown = ft.Dropdown(menu_height=480)
    anchor = view._category_menu_anchor(dropdown)
    assert isinstance(anchor, CategoryMenuAnchor)
    assert dropdown.menu_style is not None
    assert dropdown.menu_style.bgcolor == (dark_background if dark else "#ffffff")
    page.theme_mode = ft.ThemeMode.DARK if not dark else ft.ThemeMode.LIGHT
    anchor.before_update()
    assert dropdown.menu_style.bgcolor == (dark_background if not dark else "#ffffff")


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize(
    ("key", "icon", "color"),
    [
        ("no_folder", ft.Icons.INFO_OUTLINE, ft.Colors.ON_SURFACE_VARIANT),
        ("cancelled", ft.Icons.INFO_OUTLINE, ft.Colors.ON_SURFACE_VARIANT),
        ("journal_loaded", ft.Icons.CHECK_CIRCLE_OUTLINE, ft.Colors.PRIMARY),
        ("reloaded", ft.Icons.CHECK_CIRCLE_OUTLINE, ft.Colors.PRIMARY),
        ("saved_backup", ft.Icons.CHECK_CIRCLE_OUTLINE, ft.Colors.PRIMARY),
        ("backups_saved_warning", ft.Icons.ERROR_OUTLINE, ft.Colors.ERROR),
        ("error_timeout", ft.Icons.ERROR_OUTLINE, ft.Colors.ERROR),
        ("error_theme_save", ft.Icons.ERROR_OUTLINE, ft.Colors.ERROR),
    ],
)
def test_status_icons_follow_message_and_language(
    language: str, key: str, icon: ft.IconData, color: ft.Colors
) -> None:
    view = FinanceView()
    view.language = language
    view._set_message(key)
    assert view.message_status.controls == [view.message_icon, view.message]
    assert view.message.value == view.tr(key)
    assert view.message_icon.icon == icon and view.message_icon.color == color
    assert view.message_icon.size == 18 and view.message_status.visible
    view._refresh_labels()
    assert view.message_icon.icon == icon


def test_status_error_icon_resets_after_success() -> None:
    view = FinanceView()
    view._set_message("journal_loaded")
    view._set_error(LedgerError("crud_stale"))
    assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE
    assert view.message_icon.color == ft.Colors.ERROR
    view._refresh_labels()
    assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE
    view._set_message("reloaded")
    assert view.error_message is None
    assert view.message_icon.icon == ft.Icons.CHECK_CIRCLE_OUTLINE


def contrast(first: str, second: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [
            value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
            for value in channels
        ]
        return sum(
            value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
        )

    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("desktop", [False, True], ids=["phone", "desktop"])
@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_palette_text_contrast(name: str, dark: bool, desktop: bool) -> None:
    palette = PALETTES[name][dark]
    if desktop:
        palette = desktop_palette(palette, dark=dark)
    pairs = [
        (text, surface)
        for text in ("ink", "muted", "primary")
        for surface in ("page", "card", "dialog", "dialog_card", "field")
    ] + [
        ("on_primary", "primary"),
        ("on_tile", "tile"),
        ("on_track", "track"),
        ("on_nav", "nav"),
        ("on_pill", "pill"),
        ("on_add", "add"),
        ("on_notice", "notice"),
        ("ink", "notice"),
        ("ink", "tile"),
        ("ink", "track"),
    ]
    if desktop:
        pairs.append(("on_total", "total"))
    for text, surface in pairs:
        assert contrast(getattr(palette, text), getattr(palette, surface)) >= 4.5, (text, surface)
    scheme = theme_of(name, dark, desktop=desktop).color_scheme
    assert scheme is not None and isinstance(scheme.error, str)
    for surface in ("page", "card", "dialog", "field"):
        assert contrast(scheme.error, getattr(palette, surface)) >= 4.5, ("error", surface)
    # The bar is a graphic, which needs less than text does.
    assert contrast(palette.primary, palette.track) >= 3


@pytest.mark.parametrize("desktop", [False, True], ids=["phone", "desktop"])
@pytest.mark.parametrize("name,dark", APPEARANCES, ids=APPEARANCE_IDS)
def test_journal_viewer_tokens_stay_readable_and_stand_out(
    name: str, dark: bool, desktop: bool
) -> None:
    palette = PALETTES[name][dark]
    if desktop:
        palette = desktop_palette(palette, dark=dark)
    spans = highlight_spans('2026-01-02 open Assets:Wallet name: "Wallet"')
    roles: dict[str, ft.Colors] = {}
    for span in spans:
        if span.text and span.style is not None and isinstance(span.style.color, ft.Colors):
            roles[span.text] = span.style.color
    role_colors = {ft.Colors.ON_SURFACE_VARIANT: palette.muted}
    for token in ("2026-01-02", "Assets", "name"):
        color = role_colors[roles[token]]
        assert contrast(color, palette.card) >= 4.5, token
        assert color != palette.ink, token
    assert roles["2026-01-02"] != ft.Colors.TERTIARY


@pytest.mark.parametrize("desktop", [False, True])
def test_list_tiles_highlight_with_rounded_corners_on_every_device(desktop: bool) -> None:
    for theme in (light_theme("mint", desktop=desktop), dark_theme("mint", desktop=desktop)):
        assert theme.list_tile_theme is not None
        assert theme.list_tile_theme.shape == ft.RoundedRectangleBorder(radius=8)
