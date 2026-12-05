"""How a suggested transaction reads: shared by inbox cards and the rule test."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import flet as ft

from app.domain.ledger import Account, Ledger
from app.localization import format_amount, format_date_compact
from app.timekeeping import local_datetime

_KINDS: dict[str, tuple[ft.IconData, str]] = {
    "expense": (ft.Icons.NORTH_EAST, "kind_expense"),
    "income": (ft.Icons.SOUTH_WEST, "kind_income"),
    "transfer": (ft.Icons.SWAP_HORIZ, "kind_transfer"),
}
_FEE_MODES = ("added", "deducted")
_UNKNOWN = "—"


@dataclass(frozen=True)
class DraftProblem:
    """One translated problem of a suggested transaction."""

    field: str
    message: str
    # Review asks for this value anyway, so it is not a mistake in the rule.
    asked_at_review: bool


def local_moment(seconds: int) -> datetime:
    """The system-local wall time of a stored instant."""
    return local_datetime(datetime.fromtimestamp(seconds, UTC), "system")


def info_line(
    icon: ft.IconData,
    text: str,
    *,
    color: ft.ColorValue = ft.Colors.ON_SURFACE_VARIANT,
    weight: ft.FontWeight | None = None,
) -> ft.Row:
    return ft.Row(
        [
            ft.Icon(icon, size=18, color=color),
            ft.Text(text, size=12, color=color, weight=weight, expand=True),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


def _text(draft: dict[str, object], field: str) -> str | None:
    value = draft.get(field)
    return value if isinstance(value, str) and value else None


def draft_lines(
    translate: Callable[..., str],
    language: str,
    draft: dict[str, object],
    ledger: Ledger | None,
    *,
    posted: int | None = None,
    problems: Sequence[ft.Control] = (),
    complete: bool = False,
) -> list[ft.Control]:
    """The money movement first, then only what its notification does not already say.

    `posted` is the notification's time, so a booking time that repeats it stays
    hidden. `problems` follow the route. A `complete` description also marks a
    missing side of the route and says how a fee is charged.
    """
    accounts: dict[str, Account] = (
        {account.id: account for account in ledger.accounts} if ledger else {}
    )
    categories = {category.id: category.name for category in ledger.categories} if ledger else {}

    def account_name(identifier: str) -> str:
        account = accounts.get(identifier)
        return account.name if account is not None else identifier

    kind = _text(draft, "kind")
    payee, description = _text(draft, "payee"), _text(draft, "description")
    headline: list[ft.Control] = []
    if kind in _KINDS:
        icon, label = _KINDS[kind]
        headline.append(
            ft.Container(
                ft.Icon(
                    icon,
                    size=16,
                    color=ft.Colors.ON_SECONDARY_CONTAINER,
                    semantics_label=translate(label),
                ),
                width=28,
                height=28,
                border_radius=14,
                alignment=ft.Alignment.CENTER,
                bgcolor=ft.Colors.SECONDARY_CONTAINER,
            )
        )
    amount = _text(draft, "amount")
    if amount is not None:
        headline.append(
            ft.Text(
                _money(language, amount, _text(draft, "currency"), kind),
                size=20,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.PRIMARY if kind == "income" else None,
            )
        )
    subject = payee or description
    if subject is not None:
        headline.append(
            ft.Text(
                subject,
                size=14,
                max_lines=2,
                expand=True,
                overflow=ft.TextOverflow.ELLIPSIS,
            )
        )
    lines: list[ft.Control] = []
    if headline:
        lines.append(ft.Row(headline, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))
    route = _route(language, draft, kind, account_name, accounts, categories, complete=complete)
    if route is not None:
        lines.append(route)
    lines.extend(problems)
    fee = _text(draft, "fee")
    if fee is not None and fee.strip("0."):
        value = _money(language, fee, _text(draft, "fee_currency"), None)
        text = f"{translate('transfer_fee')} {value}"
        mode = _text(draft, "fee_mode")
        if complete and mode in _FEE_MODES:
            text = f"{text} · {translate(f'transfer_{mode}')}"
        lines.append(info_line(ft.Icons.RECEIPT_LONG, text))
    if payee is not None and description is not None:
        lines.append(info_line(ft.Icons.NOTES, description))
    booked = _booked(translate, language, posted, _text(draft, "date"), _text(draft, "time"))
    if booked is not None:
        lines.append(info_line(ft.Icons.SCHEDULE, booked))
    return lines


def _money(language: str, raw: str, currency: str | None, kind: str | None) -> str:
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return f"{raw} {currency or ''}".rstrip()
    if not value.is_finite():
        return f"{raw} {currency or ''}".rstrip()
    if kind == "expense":
        value = -value
    text = format_amount(value, language, currency or "")
    return f"+{text}" if kind == "income" and value > 0 else text


def _route(
    language: str,
    draft: dict[str, object],
    kind: str | None,
    account_name: Callable[[str], str],
    accounts: dict[str, Account],
    categories: dict[str, str],
    *,
    complete: bool,
) -> ft.Row | None:
    """Where the money moves: account, then category or destination account."""
    source = _text(draft, "account")
    target: str | None = None
    if kind == "transfer":
        identifier = _text(draft, "destination")
        if identifier is not None:
            target = account_name(identifier)
        received = _text(draft, "destination_amount")
        if received is not None:
            account = accounts.get(identifier or "")
            value = _money(language, received, account.currency if account else None, None)
            target = f"{target} · {value}" if target else value
    else:
        identifier = _text(draft, "category")
        if identifier is not None:
            target = categories.get(identifier, identifier)
    if source is None and target is None and not complete:
        return None
    color = ft.Colors.ON_SURFACE_VARIANT
    controls: list[ft.Control] = [
        ft.Icon(ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED, size=18, color=color)
    ]
    shown = account_name(source) if source is not None else _UNKNOWN if complete else None
    if shown is not None:
        controls.append(ft.Text(shown, size=12, color=color))
    if target is None and complete:
        target = _UNKNOWN
    if target is not None:
        controls.extend(
            [
                ft.Icon(ft.Icons.ARROW_FORWARD, size=14, color=color),
                ft.Text(target, size=12, color=color),
            ]
        )
    return ft.Row(controls, spacing=8, run_spacing=2, wrap=True)


def _booked(
    translate: Callable[..., str],
    language: str,
    posted: int | None,
    day: str | None,
    clock: str | None,
) -> str | None:
    """The transaction moment, only when it differs from the notification's."""
    moment = local_moment(posted) if posted is not None else None
    other_day = day is not None and (moment is None or day != moment.date().isoformat())
    other_minute = clock is not None and (moment is None or clock[:5] != f"{moment:%H:%M}")
    if not other_day and not other_minute:
        return None
    parts: list[str] = []
    if day is not None:
        try:
            parts.append(format_date_compact(date.fromisoformat(day), language))
        except ValueError:
            parts.append(day)
    if clock is not None:
        parts.append(clock)
    return translate("notification_inbox_booked", date=" · ".join(parts))
