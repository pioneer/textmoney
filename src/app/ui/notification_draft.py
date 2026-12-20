"""How a suggested transaction reads: shared by inbox cards and the rule test."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import flet as ft

from app.domain.ledger import Account, Ledger
from app.localization import format_date_compact
from app.timekeeping import local_datetime
from app.ui.entity_labels import entity_display_name
from app.ui.operation_summary import (
    EntityIcon,
    Route,
    amount_text,
    movement_amount,
    no_entity_icon,
    operation_row,
)

_KINDS = ("expense", "income", "transfer")
_FEE_MODES = ("added", "deducted")
_UNKNOWN = "—"
_CATEGORY = "notification_rule_category"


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
    entity_icon: EntityIcon = no_entity_icon,
    max_lines: int | None = 2,
) -> list[ft.Control]:
    """The operation as its row will read, then what a decision about it also needs.

    `posted` is the notification's time, so a booking time that repeats it stays
    hidden. `problems` follow the operation. A `complete` description marks a route
    even for an unknown type and says how a fee is charged. `max_lines=None` shows
    the operation's name and route in full.
    """
    accounts: dict[str, Account] = (
        {account.id: account for account in ledger.accounts} if ledger else {}
    )
    categories = {category.id: category.name for category in ledger.categories} if ledger else {}
    names = {**{key: account.name for key, account in accounts.items()}, **categories}

    def label(identifier: str) -> str:
        return (
            entity_display_name(identifier, names[identifier])
            if identifier in names
            else identifier
        )

    kind = _text(draft, "kind")
    payee, description = _text(draft, "payee"), _text(draft, "description")
    account = _text(draft, "account") or ""
    other = _text(draft, "destination" if kind == "transfer" else "category") or ""
    amount, currency = _text(draft, "amount"), _text(draft, "currency")
    received = _text(draft, "destination_amount") if kind == "transfer" else None
    source_account, target_account = accounts.get(account), accounts.get(other)
    paid_in = currency or (source_account.single_currency if source_account else None)
    exchange = (
        received is not None
        and target_account is not None
        and paid_in is not None
        and not target_account.allows(paid_in)
    )

    value = _UNKNOWN
    debited: str | None = None
    if exchange:
        assert received is not None and target_account is not None
        value = _money(language, received, target_account.single_currency, None)
        if amount is not None:
            debited = f"−{_money(language, amount, currency, None)}"
    elif amount is not None:
        value = _money(language, amount, currency, kind)

    source = label(account) if account else None
    target = label(other) if other else None
    if received is not None and not exchange:
        extra = _money(
            language, received, target_account.single_currency if target_account else None, None
        )
        target = f"{target} · {extra}" if target else extra
    source_id, target_id = account, other
    # Income flows from its category into the account, as its row will show it.
    if kind == "income":
        source, target, source_id, target_id = target, source, other, account
    category_missing = kind in ("expense", "income") and not other
    source_missing = kind == "income" and category_missing
    target_missing = kind == "expense" and category_missing
    if source_missing:
        source = translate(_CATEGORY)
    if target_missing:
        target = translate(_CATEGORY)
    route: Route | None = None
    if complete or kind in _KINDS or source is not None or target is not None:
        # Both ends of a known type are marked, so a missing one cannot go unnoticed.
        if complete or kind in _KINDS:
            target = target or _UNKNOWN
        route = Route(
            source or _UNKNOWN,
            target,
            source_id,
            target_id,
            missing_source=source_missing,
            missing_target=target_missing,
        )

    fee = _text(draft, "fee")
    fee_line: str | None = None
    if fee is not None and fee.strip("0."):
        charged = _money(language, fee, _text(draft, "fee_currency"), None)
        fee_line = f"{translate('transfer_fee')}: {charged}"
        mode = _text(draft, "fee_mode")
        if complete and mode in _FEE_MODES:
            fee_line = f"{fee_line} · {translate(f'transfer_{mode}')}"

    lines: list[ft.Control] = [
        operation_row(
            name=description or payee or "",
            amount=amount_text(translate, value, kind),
            route=route,
            leading=other if kind in _KINDS else "",
            debited=debited,
            exchange_name=translate("kind_transfer"),
            fee=fee_line,
            entity_icon=entity_icon,
            max_lines=max_lines,
        )
    ]
    lines.extend(problems)
    if payee is not None and description is not None:
        lines.append(info_line(ft.Icons.PERSON_OUTLINE, payee))
    booked = _booked(translate, language, posted, _text(draft, "date"), _text(draft, "time"))
    if booked is not None:
        lines.append(info_line(ft.Icons.SCHEDULE, booked))
    return lines


def problem_line(translate: Callable[..., str], problem: DraftProblem) -> ft.Container:
    """A value the review form asks for is a to-do; anything else is a rule mistake."""
    color = ft.Colors.ON_SURFACE if problem.asked_at_review else ft.Colors.ERROR
    message = (
        translate("notification_rule_test_required") if problem.asked_at_review else problem.message
    )
    return ft.Container(
        ft.Row(
            [
                ft.Icon(
                    ft.Icons.EDIT_NOTE if problem.asked_at_review else ft.Icons.ERROR_OUTLINE,
                    size=18,
                    color=color,
                ),
                ft.Text(
                    spans=[
                        ft.TextSpan(problem.field, ft.TextStyle(weight=ft.FontWeight.W_700)),
                        ft.TextSpan(f" · {message}"),
                    ],
                    size=12,
                    color=color,
                    expand=True,
                ),
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        ),
        data=("todo" if problem.asked_at_review else "mistake", problem.field),
    )


def _money(language: str, raw: str, currency: str | None, kind: str | None) -> str:
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return f"{raw} {currency or ''}".rstrip()
    if not value.is_finite():
        return f"{raw} {currency or ''}".rstrip()
    return movement_amount(value, language, currency or "", kind)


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
