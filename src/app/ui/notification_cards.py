"""Notification queue cards and rows: presentation only, with handlers supplied by the inbox."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation

import flet as ft

from app.domain.ledger import Account, Ledger
from app.domain.notification_duplicates import DuplicateMatch, notification_duplicates
from app.infrastructure.notification_store import DAY, PENDING_AGE, QueueItem
from app.infrastructure.notifications_android import NotificationApp
from app.localization import format_amount, format_date_compact, format_epoch_compact
from app.timekeeping import local_datetime
from app.ui.notification_rules import describe_draft_errors
from app.ui.notification_text import compact_notification_text

# Notifications no rule turned into a transaction, and those no rule decided at all.
_SAMPLES = ("ignored", "unmatched", "uncertain")
_UNDECIDED = ("unmatched", "uncertain")
_KINDS: dict[str, tuple[ft.IconData, str]] = {
    "expense": (ft.Icons.NORTH_EAST, "kind_expense"),
    "income": (ft.Icons.SOUTH_WEST, "kind_income"),
    "transfer": (ft.Icons.SWAP_HORIZ, "kind_transfer"),
}


def local_moment(seconds: int) -> datetime:
    """The system-local wall time of a stored instant."""
    return local_datetime(datetime.fromtimestamp(seconds, UTC), "system")


@dataclass(frozen=True)
class CardHandlers:
    """Event handlers; each reads what it acts on from the event control's data."""

    review: Callable
    skip_suggestion: Callable
    skip: Callable
    accept: Callable
    rules: Callable
    ai: Callable | None
    recover: Callable
    show_duplicates: Callable


@dataclass(frozen=True)
class CardContext:
    """Facts shared by every card of one render."""

    apps: dict[str, NotificationApp]
    selected: frozenset[str]
    ledger: Ledger | None


def _text(draft: dict[str, object], field: str) -> str | None:
    value = draft.get(field)
    return value if isinstance(value, str) and value else None


class NotificationCards:
    def __init__(
        self,
        translate: Callable[..., str],
        handlers: CardHandlers,
        *,
        language: Callable[[], str],
        now: Callable[[], int],
    ) -> None:
        self.tr = translate
        self.handlers = handlers
        self.language = language
        self.now = now

    def section(self, title: str, count: int, action: ft.Control | None = None) -> ft.Container:
        """A triage group's heading, with the one action that covers all of it."""
        heading = ft.Row(
            [
                ft.Container(
                    ft.Text(
                        self.tr(title),
                        size=14,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.PRIMARY,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    expand=True,
                    expand_loose=True,
                ),
                ft.Text(str(count), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=8,
            expand=True,
        )
        return ft.Container(
            ft.Row(
                [heading, *([action] if action is not None else [])],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=("section", title),
            height=48,
            padding=ft.Padding.only(left=4),
        )

    def card(self, item: QueueItem, context: CardContext) -> ft.Container:
        """An unprocessed notification with the actions that can resolve it.

        The card itself is not tappable; every action is a labelled control.
        """
        selected = item.app_id in context.selected
        app = context.apps.get(item.app_id)
        title = compact_notification_text(item.title)
        body = compact_notification_text(item.body)
        # Many apps title a notification with their own name, which the header shows.
        if body and app is not None and title.casefold() == app.name.strip().casefold():
            title = ""
        sample = item.status in _SAMPLES
        # Without captured text nothing can be confirmed, mapped or drafted from it.
        textless = sample and item.title is None and item.body is None
        unselected = sample and not textless and not selected
        menu: list[ft.PopupMenuItem] = []
        if item.status == "ignored" and not textless and not unselected:
            menu.append(
                self._menu_item(
                    ft.Icons.POST_ADD, "notification_inbox_rule", item, self.handlers.rules
                )
            )
        if (
            self.handlers.ai is not None
            and item.status != "saving"
            and selected
            and (item.title is not None or item.body is not None)
        ):
            menu.append(
                self._menu_item(
                    ft.Icons.AUTO_AWESOME, "notification_inbox_ai_short", item, self.handlers.ai
                )
            )
        details: list[ft.Control] = []
        if item.status == "saving":
            details.append(
                self._line(
                    ft.Icons.SYNC_PROBLEM,
                    self.tr("notification_inbox_status_saving"),
                    color=ft.Colors.ERROR,
                    weight=ft.FontWeight.W_600,
                )
            )
        if item.status in ("pending", "saving") and item.draft is not None:
            details.extend(self._draft(item, context.ledger))
        details.extend(self._flags(item, textless=textless, unselected=unselected))
        if item.status == "pending" and context.ledger is not None:
            duplicates = notification_duplicates(context.ledger, item.draft)
            if duplicates:
                details.append(self._duplicate_row(item, duplicates))
        if item.status != "saving":
            if item.body is None and not textless:
                details.append(
                    self._line(
                        ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_body_unavailable")
                    )
                )
            source = self._source(title, body, lines=4 if item.status in _UNDECIDED else 2)
            if source is not None:
                details.append(source)
        if item.status == "pending" and item.rule_name:
            details.append(self._rule(item.rule_name))
        actions = self._actions(item, textless=textless, unselected=unselected)
        column: list[ft.Control] = [self._header(item, context, menu)]
        if details:
            column.append(
                ft.Container(
                    ft.Column(
                        details, spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
                    ),
                    padding=ft.Padding.only(right=8),
                )
            )
        column.append(actions)
        saving = item.status == "saving"
        return ft.Container(
            content=ft.Column(
                column, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
            ),
            data=item,
            margin=ft.Margin.only(bottom=8),
            padding=ft.Padding.only(left=12, top=4, right=4, bottom=4),
            border_radius=12,
            bgcolor=ft.Colors.SURFACE,
            border=ft.Border.all(
                2 if saving else 1, ft.Colors.ERROR if saving else ft.Colors.OUTLINE_VARIANT
            ),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def processed_rows(
        self, items: tuple[QueueItem, ...], context: CardContext
    ) -> list[ft.Control]:
        """Read-only records grouped by the day their notification was posted.

        Processed content is erased by design, and the store keeps no processing time.
        """
        rows: list[ft.Control] = []
        today = local_moment(self.now()).date()
        current: date | None = None
        for item in sorted(items, key=lambda entry: (entry.posted, entry.id), reverse=True):
            moment = local_moment(item.posted)
            if moment.date() != current:
                current = moment.date()
                age = (today - current).days
                label = (
                    self.tr("notification_inbox_today")
                    if age == 0
                    else self.tr("notification_inbox_yesterday")
                    if age == 1
                    else format_date_compact(current, self.language())
                )
                rows.append(
                    ft.Container(
                        ft.Text(
                            label,
                            size=12,
                            weight=ft.FontWeight.W_600,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        data=("day", current),
                        padding=ft.Padding.only(left=4, top=12, bottom=4),
                    )
                )
            rows.append(self._processed_row(item, context, f"{moment:%H:%M}"))
        return rows

    def _processed_row(self, item: QueueItem, context: CardContext, clock: str) -> ft.Container:
        icons = {
            "imported": ft.Icons.TASK_ALT,
            "skipped": ft.Icons.REMOVE_DONE,
            "expired": ft.Icons.HOURGLASS_DISABLED,
            "cleared": ft.Icons.DELETE_SWEEP_OUTLINED,
        }
        status = self.tr(f"notification_inbox_status_{item.status}")
        color = ft.Colors.PRIMARY if item.status == "imported" else ft.Colors.ON_SURFACE_VARIANT
        app = context.apps.get(item.app_id)
        source = app.name if app is not None else item.app_id
        outcome = f"{status} · {item.rule_name}" if item.rule_name else status
        return ft.Container(
            ft.Row(
                [
                    self._app_icon(app, source),
                    ft.Column(
                        [
                            ft.Text(
                                source,
                                size=14,
                                weight=ft.FontWeight.W_500,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS,
                            ),
                            ft.Row(
                                [
                                    ft.Icon(
                                        icons[item.status],
                                        size=16,
                                        color=color,
                                        semantics_label=status,
                                    ),
                                    ft.Text(
                                        outcome,
                                        size=12,
                                        color=color,
                                        max_lines=1,
                                        expand=True,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                ],
                                spacing=6,
                            ),
                        ],
                        spacing=2,
                        tight=True,
                        expand=True,
                    ),
                    ft.Text(clock, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=item,
            height=64,
            padding=ft.Padding.symmetric(horizontal=4),
            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
        )

    def _app_icon(self, app: NotificationApp | None, source: str) -> ft.Control:
        if app is not None and app.icon is not None:
            return ft.Image(
                src=app.icon, width=24, height=24, border_radius=5, semantics_label=source
            )
        return ft.Icon(ft.Icons.APPS, size=24, color=ft.Colors.ON_SURFACE_VARIANT)

    def _posted(self, seconds: int) -> str:
        moment = local_moment(seconds)
        age = (local_moment(self.now()).date() - moment.date()).days
        if age == 0:
            return f"{moment:%H:%M}"
        if age == 1:
            return self.tr("notification_inbox_yesterday_at", time=f"{moment:%H:%M}")
        return format_epoch_compact(seconds, self.language())

    def _header(
        self, item: QueueItem, context: CardContext, menu: list[ft.PopupMenuItem]
    ) -> ft.Control:
        app = context.apps.get(item.app_id)
        source = app.name if app is not None else item.app_id
        controls: list[ft.Control] = [
            self._app_icon(app, source),
            ft.Text(
                source,
                size=14,
                weight=ft.FontWeight.W_600,
                max_lines=1,
                expand=True,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Text(self._posted(item.posted), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ]
        if menu:
            controls.append(
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_VERT,
                    icon_size=20,
                    menu_position=ft.PopupMenuPosition.UNDER,
                    tooltip=self.tr("item_actions", name=source),
                    items=menu,
                )
            )
        return ft.Container(
            ft.Row(controls, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=48,
            padding=None if menu else ft.Padding.only(right=8),
        )

    def _menu_item(
        self, icon: ft.IconData, key: str, item: QueueItem, handler: Callable
    ) -> ft.PopupMenuItem:
        return ft.PopupMenuItem(icon=icon, content=self.tr(key), data=item, on_click=handler)

    def _line(
        self,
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

    def _draft(self, item: QueueItem, ledger: Ledger | None) -> list[ft.Control]:
        """The money movement first, then only what the notification header does not say."""
        draft = item.draft or {}
        accounts: dict[str, Account] = (
            {account.id: account for account in ledger.accounts} if ledger else {}
        )
        categories = (
            {category.id: category.name for category in ledger.categories} if ledger else {}
        )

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
                        semantics_label=self.tr(label),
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
                    self._money(amount, _text(draft, "currency"), kind),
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
            lines.append(
                ft.Row(headline, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
            )
        route = self._route(draft, kind, account_name, accounts, categories)
        if route is not None:
            lines.append(route)
        if item.status == "pending":
            lines.extend(
                self._line(
                    ft.Icons.ERROR_OUTLINE,
                    error,
                    color=ft.Colors.ERROR,
                    weight=ft.FontWeight.W_600,
                )
                for error in describe_draft_errors(self.tr, draft)
            )
        fee = _text(draft, "fee")
        if fee is not None and fee.strip("0."):
            value = self._money(fee, _text(draft, "fee_currency"), None)
            lines.append(self._line(ft.Icons.RECEIPT_LONG, f"{self.tr('transfer_fee')} {value}"))
        if payee is not None and description is not None:
            lines.append(self._line(ft.Icons.NOTES, description))
        booked = self._booked(item.posted, _text(draft, "date"), _text(draft, "time"))
        if booked is not None:
            lines.append(self._line(ft.Icons.SCHEDULE, booked))
        return lines

    def _money(self, raw: str, currency: str | None, kind: str | None) -> str:
        try:
            value = Decimal(raw)
        except InvalidOperation:
            return f"{raw} {currency or ''}".rstrip()
        if not value.is_finite():
            return f"{raw} {currency or ''}".rstrip()
        if kind == "expense":
            value = -value
        text = format_amount(value, self.language(), currency or "")
        return f"+{text}" if kind == "income" and value > 0 else text

    def _route(
        self,
        draft: dict[str, object],
        kind: str | None,
        account_name: Callable[[str], str],
        accounts: dict[str, Account],
        categories: dict[str, str],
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
                value = self._money(received, account.currency if account else None, None)
                target = f"{target} · {value}" if target else value
        else:
            identifier = _text(draft, "category")
            if identifier is not None:
                target = categories.get(identifier, identifier)
        if source is None and target is None:
            return None
        color = ft.Colors.ON_SURFACE_VARIANT
        controls: list[ft.Control] = [
            ft.Icon(ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED, size=18, color=color)
        ]
        if source is not None:
            controls.append(ft.Text(account_name(source), size=12, color=color))
        if target is not None:
            controls.extend(
                [
                    ft.Icon(ft.Icons.ARROW_FORWARD, size=14, color=color),
                    ft.Text(target, size=12, color=color),
                ]
            )
        return ft.Row(controls, spacing=8, run_spacing=2, wrap=True)

    def _booked(self, posted: int, day: str | None, clock: str | None) -> str | None:
        """The transaction moment, only when it differs from the notification's."""
        moment = local_moment(posted)
        other_day = day is not None and day != moment.date().isoformat()
        other_minute = clock is not None and clock[:5] != f"{moment:%H:%M}"
        if not other_day and not other_minute:
            return None
        parts: list[str] = []
        if day is not None:
            try:
                parts.append(format_date_compact(date.fromisoformat(day), self.language()))
            except ValueError:
                parts.append(day)
        if clock is not None:
            parts.append(clock)
        return self.tr("notification_inbox_booked", date=" · ".join(parts))

    def _flags(self, item: QueueItem, *, textless: bool, unselected: bool) -> list[ft.Control]:
        flags: list[ft.Control] = []
        if item.stale_rule:
            flags.append(
                self._line(
                    ft.Icons.UPDATE,
                    self.tr("notification_inbox_stale_rule"),
                    color=ft.Colors.TERTIARY,
                )
            )
        # An uncertain notification is changed by definition; its own flag says more.
        if item.changed and item.status != "uncertain":
            flags.append(
                self._line(
                    ft.Icons.SYNC_PROBLEM,
                    self.tr("notification_inbox_changed_source"),
                    color=ft.Colors.TERTIARY,
                )
            )
        if item.status == "pending" and item.first_seen + PENDING_AGE - self.now() <= 7 * DAY:
            flags.append(
                self._line(
                    ft.Icons.HOURGLASS_BOTTOM,
                    self.tr("notification_inbox_expiring"),
                    color=ft.Colors.ERROR,
                )
            )
        if item.status == "uncertain":
            flags.append(
                self._line(
                    ft.Icons.WARNING_AMBER,
                    self.tr("notification_inbox_uncertain"),
                    color=ft.Colors.TERTIARY,
                )
            )
        if unselected:
            flags.append(
                self._line(ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_not_selected"))
            )
        if textless:
            flags.append(
                self._line(ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_body_unavailable"))
            )
        return flags

    def _duplicate_row(self, item: QueueItem, matches: tuple[DuplicateMatch, ...]) -> ft.Container:
        color = ft.Colors.ON_TERTIARY_CONTAINER
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.CONTENT_COPY, size=20, color=color),
                    ft.Text(
                        self.tr("notification_duplicate_possible"),
                        color=color,
                        weight=ft.FontWeight.W_600,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=color),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=(item, matches),
            on_click=self.handlers.show_duplicates,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=14),
            border_radius=8,
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _source(self, title: str, body: str, *, lines: int) -> ft.Control | None:
        """The captured text, selectable without making the card tappable.

        Selection comes from the surrounding SelectionArea: Flet's selectable
        text always occupies max_lines, which leaves empty lines in the card.
        """
        content: list[ft.Control] = []
        if title:
            content.append(
                ft.Text(
                    title,
                    size=13,
                    weight=ft.FontWeight.W_600,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
            )
        if body:
            content.append(
                ft.Text(
                    body,
                    size=13,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    max_lines=lines,
                    overflow=ft.TextOverflow.ELLIPSIS,
                )
            )
        if not content:
            return None
        return ft.Container(
            content=ft.SelectionArea(content=ft.Column(content, spacing=0, tight=True)),
            padding=ft.Padding.only(left=10),
            border=ft.Border.only(left=ft.BorderSide(3, ft.Colors.OUTLINE_VARIANT)),
        )

    def _rule(self, name: str) -> ft.Row:
        color = ft.Colors.ON_SURFACE_VARIANT
        return ft.Row(
            [
                ft.Icon(ft.Icons.RULE, size=16, color=color),
                ft.Text(self.tr("notification_inbox_rule_label"), size=12, color=color),
                ft.Text(
                    name,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    max_lines=1,
                    expand=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=6,
        )

    def _actions(self, item: QueueItem, *, textless: bool, unselected: bool) -> ft.Row:
        """One end-aligned row: at most one prominent action beside a quiet one."""
        skip = ft.TextButton(
            self.tr("notification_inbox_skip"),
            data=item,
            on_click=self.handlers.skip,
        )
        controls: list[ft.Control]
        if item.status == "saving":
            controls = [
                ft.FilledButton(
                    self.tr("notification_inbox_recover_short"),
                    icon=ft.Icons.HISTORY,
                    data=item,
                    on_click=self.handlers.recover,
                )
            ]
        elif item.status == "pending":
            incomplete = bool(describe_draft_errors(self.tr, item.draft))
            skip.on_click = self.handlers.skip_suggestion
            controls = [
                skip,
                ft.FilledButton(
                    self.tr(
                        "notification_inbox_complete_short"
                        if incomplete
                        else "notification_inbox_review_short"
                    ),
                    icon=ft.Icons.EDIT_NOTE if incomplete else ft.Icons.FACT_CHECK,
                    data=item,
                    on_click=self.handlers.review,
                ),
            ]
        elif textless:
            controls = [skip]
        elif item.status == "ignored" and not unselected:
            return ft.Row(
                [
                    self._ignored_by(item.rule_name),
                    ft.FilledTonalButton(
                        self.tr("notification_inbox_accept"),
                        icon=ft.Icons.DONE,
                        data=item,
                        on_click=self.handlers.accept,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        else:
            controls = [
                skip,
                ft.FilledTonalButton(
                    self.tr("notification_inbox_rule"),
                    icon=ft.Icons.POST_ADD,
                    data=item,
                    on_click=self.handlers.rules,
                    disabled=unselected,
                ),
            ]
        return ft.Row(
            controls,
            alignment=ft.MainAxisAlignment.END,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            wrap=True,
            spacing=8,
        )

    def _ignored_by(self, rule_name: str | None) -> ft.Control:
        status = self.tr("notification_inbox_status_ignored")
        return ft.Row(
            [
                ft.Icon(
                    ft.Icons.VISIBILITY_OFF_OUTLINED,
                    size=18,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    semantics_label=status,
                ),
                ft.Text(
                    rule_name or status,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    max_lines=2,
                    expand=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=6,
            expand=True,
        )
