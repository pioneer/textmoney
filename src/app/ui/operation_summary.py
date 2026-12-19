"""How one money movement reads, shared by operation rows and suggested transactions."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import flet as ft

from app.domain.ledger import Transaction
from app.icons import DISPLAY_SIZE
from app.localization import format_amount

NAME_SIZE = 14
DETAIL_SIZE = 12
LEADING_ICON_SIZE = 25.92
TILE_SIZE = 40
STACK_TILE_SIZE = 30
STACK_ICON_SIZE = 20
MAX_STACKED = 3
BADGE_SIZE = 16
BADGED_HEIGHT = 32
# Front tile first. Each is a tint, never the page surface, which both themes
# keep white or near-black: a tile in that colour would show only its icon.
STACK_TINTS = (
    ft.Colors.SECONDARY_CONTAINER,
    ft.Colors.PRIMARY_CONTAINER,
    ft.Colors.OUTLINE_VARIANT,
)

_KIND_LABELS = {"expense": "kind_expense", "income": "kind_income", "transfer": "kind_transfer"}
_SIGNS = {"expense": "−", "income": "+"}

# An entity's assigned artwork, if any: called with its identifier and an optional `size`.
EntityIcon = Callable[..., ft.Control | None]


def no_entity_icon(identifier: str, *, size: float = DISPLAY_SIZE) -> None:
    return None


def transaction_title(transaction: Transaction) -> str:
    """The operation's own description, with its payee only as a fallback."""
    return " ".join(transaction.narration.split()) or " ".join(transaction.payee.split())


@dataclass(frozen=True)
class Route:
    """Where money moves; identifiers are only used to find entity artwork."""

    source: str
    target: str | None
    source_id: str = ""
    target_id: str = ""
    # A required end still to complete: its placeholder is drawn as an error.
    missing_source: bool = False
    missing_target: bool = False

    @property
    def text(self) -> str:
        return self.source if self.target is None else f"{self.source} → {self.target}"


def movement_amount(value: Decimal, language: str, currency: str, kind: str | None) -> str:
    """Direction is a sign, so it never rests on colour; transfers have neither."""
    text = format_amount(value, language, currency)
    return f"{_SIGNS[kind]}{text}" if kind in _SIGNS and value > 0 else text


def amount_text(translate: Callable[..., str], text: str, kind: str | None) -> ft.Text:
    """Income is also tinted; spending is never painted as an error."""
    label = _KIND_LABELS.get(kind or "")
    return ft.Text(
        text,
        size=NAME_SIZE,
        weight=ft.FontWeight.W_500,
        color=ft.Colors.PRIMARY if kind == "income" else None,
        semantics_label=f"{translate(label)}, {text}" if label else None,
    )


def operation_row(
    *,
    name: str,
    amount: ft.Text,
    route: Route | None,
    leading: str = "",
    debited: str | None = None,
    exchange_name: str = "",
    fee: str | None = None,
    entity_icon: EntityIcon = no_entity_icon,
    max_lines: int | None = 1,
    actions: Sequence[ft.Control] = (),
    leading_stack: Sequence[str] = (),
    stack_label: str = "",
    split_badge: str = "",
    total: str | None = None,
    note: str = "",
) -> ft.Row:
    """Leading artwork, then the name beside the amount, then the route.

    Without a `name` the route takes its place. An exchange passes what left the
    source as `debited`, and `exchange_name` to head it when it has no name.
    `max_lines=None` wraps the name and route in full.

    `leading_stack` lists categories of one split payment, first in front, as
    overlapping tiles in place of `leading`; `stack_label` is what they read as.
    `split_badge` marks the `leading` tile as part of a split and is its label.
    `total` is the whole payment, in small text under the amount.
    `note` is one more small line after the route, for what the row is rather than where it goes.
    """
    image = entity_icon(leading, size=LEADING_ICON_SIZE) if leading else None
    stacked = stack_tiles(leading_stack, entity_icon, stack_label)
    shown_amount: ft.Control = amount
    if total is not None:
        amount.text_align = ft.TextAlign.RIGHT
        shown_amount = ft.Column(
            [
                amount,
                ft.Text(total, size=DETAIL_SIZE, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=0,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.END,
        )
    route_icons = route is not None and any(
        identifier and entity_icon(identifier) is not None
        for identifier in (route.source_id, route.target_id)
    )

    def text(value: str, size: int, *, expand: bool = False) -> ft.Text:
        return ft.Text(
            value,
            size=size,
            expand=expand,
            max_lines=max_lines,
            # An ellipsis cuts unlimited text to one line, so only a limit gets one.
            overflow=ft.TextOverflow.CLIP if max_lines is None else ft.TextOverflow.ELLIPSIS,
        )

    def entity(identifier: str, value: str, *, missing: bool = False) -> ft.Control:
        label = text(value, DETAIL_SIZE, expand=True)
        if missing:
            label.color = ft.Colors.ERROR
        # The leading artwork is not repeated beside the same entity's name.
        artwork = entity_icon(identifier) if identifier and identifier != leading else None
        if artwork is None:
            return label
        return ft.Row([artwork, label], spacing=8, expand=True)

    def route_line(shown: Route, *trailing: ft.Control) -> ft.Control:
        if (
            not route_icons
            and debited is None
            and not shown.missing_source
            and not shown.missing_target
        ):
            return text(shown.text, DETAIL_SIZE)
        destination: list[ft.Control] = []
        if shown.target is not None:
            destination = [
                ft.Text("→", size=DETAIL_SIZE),
                entity(shown.target_id, shown.target, missing=shown.missing_target),
            ]
        source = entity(shown.source_id, shown.source, missing=shown.missing_source)
        # The source gets 2/5 of the line, or 1/3 when an amount shares the other side.
        source_share, destination_share = (1, 2) if trailing else (2, 3)
        source.expand = source_share
        return ft.Row(
            [source, ft.Row([*destination, *trailing], spacing=4, expand=destination_share)],
            spacing=4,
            expand=True,
        )

    def heading(label: ft.Control) -> ft.Row:
        return ft.Row(
            [label, shown_amount], spacing=8, vertical_alignment=ft.CrossAxisAlignment.BASELINE
        )

    if debited is not None:
        amount.text_align = ft.TextAlign.RIGHT
    lines: list[ft.Control]
    if name:
        lines = [heading(text(name, NAME_SIZE, expand=True))]
    elif debited is not None:
        lines = [heading(text(exchange_name, DETAIL_SIZE, expand=True))]
    elif route is None:
        lines = [heading(ft.Container(expand=True))]
    elif route_icons or route.missing_source or route.missing_target:
        lines = [route_line(route, shown_amount)]
    else:
        lines = [heading(text(route.text, DETAIL_SIZE, expand=True))]
    fee_line = ft.Text(fee, size=DETAIL_SIZE) if fee is not None else None
    if route is not None and debited is not None:
        left = ft.Text(
            debited,
            size=DETAIL_SIZE,
            color=ft.Colors.ON_SURFACE_VARIANT,
            style=ft.TextStyle(height=1),
            text_align=ft.TextAlign.RIGHT,
            expand=2,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
            tooltip=debited,
        )
        lines.append(route_line(route, left))
        if fee_line is not None:
            lines.append(fee_line)
    else:
        if fee_line is not None:
            lines.append(fee_line)
        if route is not None and name:
            lines.append(route_line(route))
    if note:
        shown = text(note, DETAIL_SIZE)
        shown.color = ft.Colors.ON_SURFACE_VARIANT
        lines.append(shown)
    tile: list[ft.Control] = []
    if stacked is not None:
        tile.append(stacked)
    elif image is not None:
        tile.append(
            ft.Container(
                content=_badged(image, split_badge) if split_badge else image,
                width=TILE_SIZE,
                bgcolor=ft.Colors.SECONDARY_CONTAINER,
                border_radius=8,
                margin=ft.Margin.only(right=8),
                alignment=ft.Alignment.CENTER,
            )
        )
    return ft.Row(
        [
            *tile,
            ft.Column(
                lines,
                spacing=1,
                expand=True,
                alignment=ft.MainAxisAlignment.CENTER if tile else ft.MainAxisAlignment.START,
            ),
            *actions,
        ],
        spacing=0,
        intrinsic_height=bool(tile),
        vertical_alignment=ft.CrossAxisAlignment.STRETCH if tile else ft.CrossAxisAlignment.CENTER,
    )


def stack_tiles(
    identifiers: Sequence[str], entity_icon: EntityIcon, label: str = ""
) -> ft.Control | None:
    """Overlapping tiles for a split's categories, the first in front; none under two."""
    artwork = [
        image
        for identifier in identifiers
        if (image := entity_icon(identifier, size=STACK_ICON_SIZE)) is not None
    ][:MAX_STACKED]
    if len(artwork) < 2:
        return None
    step = (TILE_SIZE - STACK_TILE_SIZE) // (len(artwork) - 1)
    # Later children are drawn on top, so the front tile goes last.
    tiles: list[ft.Control] = [
        ft.Container(
            content=image,
            width=STACK_TILE_SIZE,
            height=STACK_TILE_SIZE,
            left=step * depth,
            top=TILE_SIZE - STACK_TILE_SIZE - step * depth,
            bgcolor=STACK_TINTS[depth],
            border=ft.Border.all(1.5, ft.Colors.SURFACE),
            border_radius=7,
            alignment=ft.Alignment.CENTER,
        )
        for depth, image in reversed(list(enumerate(artwork)))
    ]
    stack = ft.Stack(tiles, width=TILE_SIZE, height=TILE_SIZE)
    return ft.Container(
        content=ft.Semantics(label=label, content=stack, exclude_semantics=True)
        if label
        else stack,
        width=TILE_SIZE,
        margin=ft.Margin.only(right=8),
        alignment=ft.Alignment.CENTER,
    )


def _badged(image: ft.Control, label: str) -> ft.Control:
    """The tile's artwork with a small split mark on the icon's bottom-right corner.

    The mark stays inside the tile: the tile clips whatever overhangs it, and a tall
    tile's own corner is far from its centred icon.
    """
    badge = ft.Container(
        content=ft.Semantics(
            label=label,
            content=ft.Icon(ft.Icons.CALL_SPLIT, size=BADGE_SIZE - 6, color=ft.Colors.ON_PRIMARY),
            exclude_semantics=True,
        ),
        width=BADGE_SIZE,
        height=BADGE_SIZE,
        right=2,
        bottom=0,
        bgcolor=ft.Colors.PRIMARY,
        border=ft.Border.all(2, ft.Colors.SURFACE),
        border_radius=BADGE_SIZE / 2,
        alignment=ft.Alignment.CENTER,
    )
    return ft.Stack(
        [
            ft.Container(image, left=0, top=0, right=0, bottom=0, alignment=ft.Alignment.CENTER),
            badge,
        ],
        width=TILE_SIZE,
        height=BADGED_HEIGHT,
    )
