"""The balance check dialog: compare TextMoney's balance of an account with the real one.

The user picks the end of a day and types the actual balance. The dialog shows what TextMoney
holds for that day and the difference, and writes a check only when they are equal. It also lists
the account's earlier checks, which can be changed or deleted. Everything it writes goes through
`Journal`; the host view owns navigation, errors and the status line.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

import flet as ft

from app.domain.balance_checks import (
    BalanceCheck,
    RunningBalance,
    account_checks,
    on_day,
    shown_difference,
    written_amount,
)
from app.domain.ledger import Account, LedgerError
from app.domain.operations import OperationScope
from app.domain.storage import ConflictError
from app.journal import Journal
from app.localization import (
    date_input,
    format_amount,
    format_date,
    format_signed_amount,
    parse_date_input,
)
from app.ui.datetime_fields import DateTimeFields
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.fields import FieldSurface
from app.ui.operations import OperationsLocation

logger = logging.getLogger(__name__)

FIRST_SHOWN = 5
MORE_SHOWN = 20
WIDTH = 360
BALANCE_CHECK_DAY_KEY = "balance-check-day"
BALANCE_CHECK_AMOUNT_KEY = "balance-check-amount"


class BalanceCheckHost(Protocol):
    """What the dialog needs from the application view."""

    @property
    def page(self) -> ft.Page: ...
    @property
    def language(self) -> str: ...
    @property
    def journal(self) -> Journal | None: ...
    def tr(self, key: str, **values: object) -> str: ...
    def _effective_zone(self) -> str: ...
    def _picker_zone(self) -> str | None: ...
    async def _action(self, action: Callable[[], Awaitable[None]]) -> None: ...
    def _error(
        self, exc: Exception, notify: bool = False, *, dialog_validation: bool = False
    ) -> None: ...
    def _saved(self, backup: str | None) -> None: ...
    def _navigate(self, screen: str, *, operations: OperationsLocation | None = None) -> None: ...
    def _edit_dialog(
        self,
        title: str,
        controls: list[ft.Control],
        journal: Journal,
        save: Callable[[], Awaitable[str | None]],
        *,
        deleting: bool = False,
        after_save: Callable[[], Awaitable[None]] | None = None,
    ) -> ft.TextButton: ...


class BalanceCheckDialog:
    def __init__(
        self,
        host: BalanceCheckHost,
        journal: Journal,
        account: Account,
        name: str,
        *,
        currency: str,
        compact: Callable[[], bool],
    ) -> None:
        """Check one of the account's currencies; an account may hold several."""
        self.host = host
        self.journal = journal
        self.account = account
        self.name = name
        self.currency = currency
        self.source = journal.source
        self.running = RunningBalance(journal.ledger, account.id, currency)
        self.places = dict(journal.ledger.currency_precisions).get(currency, 2)
        self.changing: BalanceCheck | None = None
        self.shown = FIRST_SHOWN
        self.busy = False

        self.day = DateTimeFields(
            host.language,
            host._effective_zone(),
            journal.today(),
            device_zone=host._picker_zone(),
            compact=True,
            show_accounting_date=True,
        )
        self.day.occurred.label = host.tr("balance_check_day")
        self.day.occurred.key = BALANCE_CHECK_DAY_KEY
        self.day.watch(self._changed)
        self.amount = ft.TextField(
            key=BALANCE_CHECK_AMOUNT_KEY,
            label=host.tr(
                "balance_check_actual_debt" if account.liability else "balance_check_actual"
            ),
            autofocus=True,
            on_change=lambda _: self._changed(),
        )
        self.calculated = ft.Text(size=14, visible=False)
        self.status_icon = ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=18)
        self.status_text = ft.Text(expand=True)
        self.status = ft.Row(
            [self.status_icon, self.status_text],
            spacing=8,
            visible=False,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.find = ft.Text(host.tr("balance_check_find"), size=12, visible=False)
        self.show_transactions = ft.TextButton(
            host.tr("balance_check_show_transactions"),
            icon=ft.Icons.RECEIPT_LONG,
            visible=False,
            on_click=self._show_transactions,
        )
        self.today_note = ft.Text(host.tr("balance_check_today_note"), size=12, visible=False)
        self.replaces_note = ft.Text(size=12, visible=False)
        self.earlier = ft.Column(spacing=0)
        self.more = ft.TextButton(
            host.tr("balance_check_more"), visible=False, on_click=self._show_more
        )
        self.cancel = ft.TextButton(host.tr("crud_cancel"), on_click=self._cancel)
        self.submit = ft.TextButton(host.tr("balance_check_save"), disabled=True)
        self.submit.on_click = self._save
        self.form = ft.Column(
            [
                self.day,
                FieldSurface(self.amount),
                self.calculated,
                self.status,
                self.find,
                self.show_transactions,
                self.today_note,
                self.replaces_note,
                self.earlier,
                self.more,
            ],
            tight=True,
            spacing=12,
            width=WIDTH,
            horizontal_alignment=ft.CrossAxisAlignment.START,
        )
        self.dialog = EditorDialog(
            host.tr("balance_check_title", account=name),
            self.form,
            [self.cancel, self.submit],
            compact=compact,
        )
        self._update()
        self._rebuild_earlier()

    def open(self) -> None:
        show_dialog(self.host.page, self.dialog)

    # --- live figures --------------------------------------------------------------------

    def _changed(self) -> None:
        self._update()
        self.host.page.update()

    def _end_of(self) -> date | None:
        try:
            day = parse_date_input(self.day.occurred.value or "", self.host.language)
        except LedgerError:
            return None
        return day if self.account.opened <= day <= self.journal.today() else None

    def _term(self, value: Decimal) -> Decimal:
        """A balance as the field states it: a liability is a debt, owed as positive."""
        shown = -value if self.account.liability else value
        return shown if shown else Decimal(0)

    def _update(self) -> None:
        tr = self.host.tr
        language = self.host.language
        currency = self.currency
        end_of = self._end_of()
        self.day.occurred.error = tr("balance_check_date") if end_of is None else None
        text = (self.amount.value or "").strip()
        amount: Decimal | None = None
        self.amount.error = None
        if text:
            try:
                amount = written_amount(text, liability=self.account.liability, places=self.places)
            except LedgerError:
                self.amount.error = tr("balance_check_amount")
        calculated: Decimal | None = None
        same: tuple[BalanceCheck, ...] = ()
        taken = False
        if end_of is not None:
            written_day = end_of + timedelta(days=1)
            calculated = self.running.before(written_day)
            same = on_day(self.journal.ledger, self.account.id, currency, written_day)
            taken = (
                any(check.id != self.changing.id for check in same)
                if self.changing is not None
                else len(same) > 1
            )
            if taken:
                self.day.occurred.error = tr("balance_check_taken")
        self.calculated.visible = calculated is not None
        if calculated is not None:
            self.calculated.value = tr(
                "balance_check_calculated_debt"
                if self.account.liability
                else "balance_check_calculated",
                amount=format_amount(self._term(calculated), language, currency),
            )
        difference: Decimal | None = None
        if calculated is not None and amount is not None:
            difference = shown_difference(amount, calculated, liability=self.account.liability)
        self.status.visible = difference is not None
        matches = difference == 0
        if difference is not None:
            self.status_icon.icon = (
                ft.Icons.CHECK_CIRCLE_OUTLINE if matches else ft.Icons.ERROR_OUTLINE
            )
            color = ft.Colors.PRIMARY if matches else ft.Colors.ERROR
            self.status_icon.color = self.status_text.color = color
            self.status_text.value = (
                tr("balance_check_matches")
                if matches
                else tr(
                    "balance_check_difference",
                    difference=format_signed_amount(difference, language, currency),
                )
            )
        self.find.visible = self.show_transactions.visible = difference is not None and not matches
        self.today_note.visible = end_of is not None and end_of == self.journal.today()
        replaced = next(iter(same), None) if self.changing is None and len(same) == 1 else None
        self.replaces_note.visible = replaced is not None
        if replaced is not None:
            self.replaces_note.value = tr(
                "balance_check_replaces", date=format_date(replaced.end_of, language)
            )
        self.submit.disabled = not (matches and not taken) or self.busy

    # --- earlier checks -------------------------------------------------------------------

    def _rebuild_earlier(self) -> None:
        tr = self.host.tr
        checks = tuple(
            check
            for check in account_checks(self.journal.ledger, self.account.id)
            if check.currency == self.currency
        )
        self.earlier.controls = []
        if checks:
            self.earlier.controls = [
                ft.Text(tr("balance_check_earlier"), size=14, weight=ft.FontWeight.W_500),
                *(self._row(check) for check in checks[: self.shown]),
            ]
        self.more.visible = len(checks) > self.shown

    def _row(self, check: BalanceCheck) -> ft.Control:
        tr = self.host.tr
        language = self.host.language
        currency = self.currency
        if check.failed:
            difference = check.shown_difference
            assert difference is not None, "a failed check has a difference"
            status = ft.Text(
                tr(
                    "balance_check_difference",
                    difference=format_signed_amount(difference, language, currency),
                ),
                size=12,
                color=ft.Colors.ERROR,
            )
        else:
            status = ft.Text(tr("balance_check_matches"), size=12)
        return ft.Row(
            [
                ft.Column(
                    [
                        ft.Text(
                            tr("balance_check_end_of", date=format_date(check.end_of, language)),
                            size=14,
                        ),
                        ft.Row(
                            [
                                ft.Text(
                                    format_amount(self._term(check.amount), language, currency),
                                    size=12,
                                ),
                                status,
                            ],
                            spacing=8,
                            run_spacing=0,
                            wrap=True,
                        ),
                    ],
                    spacing=0,
                    expand=True,
                ),
                ft.IconButton(
                    icon=ft.Icons.EDIT_OUTLINED,
                    tooltip=tr("balance_check_change"),
                    data=check.id,
                    icon_size=20,
                    on_click=self._change,
                    style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT),
                ),
                ft.IconButton(
                    icon=ft.Icons.DELETE_OUTLINE,
                    tooltip=tr("crud_delete"),
                    data=check.id,
                    icon_size=20,
                    on_click=self._delete,
                    style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT),
                ),
            ],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _check(self, identifier: object) -> BalanceCheck:
        for check in self.journal.ledger.balance_checks:
            if check.id == identifier and check.account == self.account.id:
                return check
        raise LedgerError("crud_stale")

    def _show_more(self, event: ft.Event[ft.TextButton]) -> None:
        self.shown += MORE_SHOWN
        self._rebuild_earlier()
        self.host.page.update()

    def _change(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            check = self._check(event.control.data)
        except LedgerError as exc:
            self.host._error(exc, notify=True)
            return
        self.changing = check
        self.dialog.title = self.host.tr("balance_check_change_title", account=self.name)
        self.day.occurred.value = date_input(check.end_of, self.host.language)
        self.amount.value = str(self._term(check.amount))
        self._update()
        self.host.page.update()

    def _delete(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            check = self._check(event.control.data)
        except LedgerError as exc:
            self.host._error(exc, notify=True)
            return
        source = self.source
        journal = self.journal

        async def delete() -> str | None:
            return await journal.delete_balance_check(check.id, source)

        async def refresh() -> None:
            # What the dialog shows is the journal as it is now.
            self.source = journal.source
            self.running = RunningBalance(journal.ledger, self.account.id, self.currency)
            if self.changing is not None and self.changing.id == check.id:
                self.changing = None
                self.dialog.title = self.host.tr("balance_check_title", account=self.name)
            self._rebuild_earlier()
            self._update()
            self.host.page.update()

        self.host._edit_dialog(
            self.host.tr(
                "balance_check_delete", date=format_date(check.end_of, self.host.language)
            ),
            [ft.Text(self.host.tr("balance_check_delete_body"))],
            journal,
            delete,
            deleting=True,
            after_save=refresh,
        )

    # --- actions --------------------------------------------------------------------------

    def _show_transactions(self, event: ft.Event[ft.TextButton]) -> None:
        end_of = self._end_of()
        if end_of is None:
            return
        self.host.page.pop_dialog()
        self.host._navigate(
            "transactions",
            operations=OperationsLocation(
                account=self.account.id, scope=OperationScope(end=end_of)
            ),
        )

    def _cancel(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.busy:
            self.host.page.pop_dialog()

    async def _save(self, event: ft.Event[ft.TextButton]) -> None:
        end_of = self._end_of()
        if self.submit.disabled or self.busy or end_of is None:
            return
        journal = self.journal
        identifier = self.changing.id if self.changing is not None else None
        actual = self.amount.value or ""
        source = self.source
        self.busy = True
        self.submit.disabled = self.cancel.disabled = True
        self.host.page.update()

        async def action() -> None:
            if self.host.journal is not journal:
                raise ConflictError("crud_stale")
            try:
                backup = await journal.save_balance_check(
                    self.account.id,
                    end_of,
                    actual,
                    source,
                    identifier=identifier,
                    currency=self.currency,
                )
            except LedgerError as exc:
                if not journal.ready or not journal.storage.loaded:
                    raise
                self.host._error(exc, notify=True, dialog_validation=True)
                return
            self.host.page.pop_dialog()
            self.host._saved(backup)

        try:
            await self.host._action(action)
        finally:
            self.busy = False
            self.cancel.disabled = False
            self._update()
            self.host.page.update()
