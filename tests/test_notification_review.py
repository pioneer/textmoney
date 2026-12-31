import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import TransactionForm, change, click, click_async, transaction_form
from popup_keyboard import PopupMenuBackScope
from test_split_expense_ui import listing

import app.infrastructure.notification_import as notification_import
import app.ui.finance as finance_ui
from app.domain.ledger import BANK_FEES, EPOCH, Account, Category, Ledger, LedgerError
from app.domain.notification_review import (
    FieldChange,
    ReviewForm,
    arrival_time,
    field_changes,
    review_gaps,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
)
from app.journal import FILENAME, Journal
from app.localization import date_input
from app.timekeeping import local_datetime
from app.ui.datetime_fields import DateTimeFields
from app.ui.finance import FinanceView, NotificationReview
from app.ui.tree_style import CategoryMenuAnchor

TODAY = date(2026, 11, 23)
ARRIVED = int(datetime(2026, 11, 20, 12, 35, tzinfo=UTC).timestamp())
OPENED = date(2026, 1, 1)
LEDGER = Ledger(
    accounts=(
        Account("Assets:Cash", "Cash", ("EUR",), OPENED),
        Account("Assets:Bank", "Bank", ("EUR",), OPENED),
        Account("Assets:Dollars", "Dollars", ("USD",), OPENED),
    ),
    categories=(
        Category("Expenses:Food", "Food", OPENED),
        Category("Income:Salary", "Salary", OPENED),
    ),
)
EXPENSE = ReviewForm(
    kind="expense",
    currency="EUR",
    account="Assets:Cash",
    category="Expenses:Food",
    amount="5",
    destination=None,
    destination_amount="",
    date_text="11/20/2026",
    occurred=date(2026, 11, 20),
    time="12:30",
    fee_enabled=False,
    fee="0",
    fee_mode="added",
    fee_category=BANK_FEES,
    fee_currency=None,
)
EXCHANGE = replace(
    EXPENSE,
    kind="transfer",
    category=None,
    destination="Assets:Dollars",
    destination_amount="6",
    fee_currency="EUR",
)


def _gaps(form: ReviewForm) -> list[tuple[str, str]]:
    return [(gap.name, gap.message) for gap in review_gaps(form, LEDGER, today=TODAY)]


@pytest.mark.parametrize(
    "form",
    [
        EXPENSE,
        replace(EXPENSE, kind="income", category="Income:Salary"),
        replace(EXPENSE, kind="transfer", category=None, destination="Assets:Bank"),
        EXCHANGE,
        # Fees that are off, zero, or use the not yet declared standard category.
        replace(EXPENSE, fee="nonsense", fee_category=None),
        replace(EXPENSE, fee_enabled=True, fee="", fee_category=None),
        replace(EXPENSE, fee_enabled=True, fee="1"),
    ],
)
def test_complete_forms_have_no_gaps(form: ReviewForm) -> None:
    assert _gaps(form) == []


@pytest.mark.parametrize(
    ("form", "expected"),
    [
        (
            replace(EXPENSE, account=None, category=None, time=""),
            [
                ("account", "notification_gap_account"),
                ("category", "notification_gap_category"),
                ("time", "notification_gap_time"),
            ],
        ),
        # A category cannot be judged before the type is chosen.
        (replace(EXPENSE, kind="", category=None), [("kind", "notification_gap_type")]),
        (replace(EXPENSE, currency=""), [("currency", "notification_gap_currency")]),
        (replace(EXPENSE, currency="USD"), [("account", "notification_gap_account_currency")]),
        (replace(EXPENSE, amount=""), [("amount", "notification_gap_amount")]),
        (replace(EXPENSE, amount="0"), [("amount", "notification_gap_amount")]),
        (replace(EXPENSE, amount="1.234"), [("amount", "error_amount_format")]),
        (replace(EXPENSE, date_text="", occurred=None), [("date", "notification_gap_date")]),
        (
            replace(EXPENSE, date_text="20.11", occurred=None),
            [("date", "notification_gap_date_format")],
        ),
        (replace(EXPENSE, occurred=date(2026, 11, 24)), [("date", "incoming_date")]),
        (
            replace(EXPENSE, occurred=date(2025, 12, 31)),
            [
                ("account", "notification_rule_error_account_date"),
                ("category", "notification_rule_error_category_date"),
            ],
        ),
        (replace(EXPENSE, time="25:00"), [("time", "crud_time_invalid")]),
        (replace(EXPENSE, category="Income:Salary"), [("category", "notification_gap_category")]),
        (
            replace(EXCHANGE, destination=None),
            [("destination", "notification_gap_account")],
        ),
        (
            replace(EXCHANGE, destination="Assets:Cash", destination_amount=""),
            [("destination", "transfer_accounts")],
        ),
        (
            replace(EXCHANGE, destination_amount=""),
            [("destination_amount", "notification_gap_amount")],
        ),
        (replace(EXPENSE, fee_enabled=True, fee="x"), [("fee", "error_amount_format")]),
        (
            replace(EXPENSE, fee_enabled=True, fee="5", fee_mode="deducted"),
            [("fee", "commission_amount")],
        ),
        (
            replace(EXPENSE, fee_enabled=True, fee="1", fee_category=None),
            [("fee_category", "notification_gap_category")],
        ),
        (replace(EXCHANGE, fee_enabled=True, fee="5"), [("fee", "transfer_amount")]),
        (
            replace(EXCHANGE, fee_enabled=True, fee="1", fee_currency="GBP"),
            [("fee_currency", "exchange_fee_invalid")],
        ),
    ],
)
def test_gaps_name_each_blocking_field(form: ReviewForm, expected: list[tuple[str, str]]) -> None:
    assert _gaps(form) == expected


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"amount": "0"},
        {"category": None},
        {"account": None},
        {"fee_enabled": True, "fee": "1"},
        {"fee_enabled": True, "fee": "1", "fee_category": None},
        {"fee_enabled": True, "fee": "5", "fee_mode": "deducted"},
        {"occurred": date(2026, 11, 24)},
        {"occurred": date(2025, 12, 31)},
    ],
)
def test_gaps_agree_with_what_the_journal_refuses(tmp_path: Path, changes: dict) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=OPENED)
        await journal.create_category("Food", "Food", opened=OPENED)
        form = replace(EXPENSE, **changes)
        assert form.occurred is not None
        gaps = review_gaps(form, journal.ledger, today=TODAY)
        refused = False
        try:
            await journal.add_expense(
                form.account or "",
                form.category or "",
                form.amount,
                "",
                form.occurred.isoformat(),
                "",
                f"{form.occurred.isoformat()}T{form.time}",
                fee=form.fee if form.fee_enabled else "0",
                fee_category=form.fee_category or "",
                fee_mode=form.fee_mode,
            )
        except LedgerError:
            refused = True
        assert bool(gaps) is refused

    asyncio.run(scenario())


def test_arrival_time_only_stands_in_for_a_missing_time_on_the_arrival_date() -> None:
    day = date(2026, 11, 20)
    assert arrival_time(ARRIVED, day, None, "UTC") == "12:35"
    assert arrival_time(ARRIVED, day, "09:00", "UTC") is None
    assert arrival_time(ARRIVED, date(2026, 11, 19), None, "UTC") is None
    assert arrival_time(ARRIVED, None, None, "UTC") is None
    # The arrival date is judged in the display zone, not UTC.
    assert arrival_time(ARRIVED, date(2026, 11, 21), None, "Pacific/Auckland") == "01:35"
    assert arrival_time(ARRIVED, day, None, "Pacific/Auckland") is None


def marked(field: ft.TextField | ft.Dropdown) -> bool:
    """Whether the box draws the red line under an input that still needs a value."""
    assert isinstance(field.border, dict)
    border = field.border[ft.ControlState.DEFAULT]
    assert isinstance(border, ft.UnderlineInputBorder) and border.side is not None
    return border.side.color == ft.Colors.ERROR


def _walk(control: ft.Control):
    yield control
    content = getattr(control, "content", None)
    if isinstance(content, ft.Control):
        yield from _walk(content)
    for child in getattr(control, "controls", None) or []:
        yield from _walk(child)


def _action(dialog: ft.AlertDialog, index: int = -1) -> ft.TextButton:
    button = dialog.actions[index]
    assert isinstance(button, ft.TextButton)
    return button


class Opened:
    def __init__(
        self,
        view: FinanceView,
        page: MagicMock,
        journal: Journal,
        item_id: int,
        review: NotificationReview | None = None,
    ):
        self.view, self.page, self.journal, self.item_id = view, page, journal, item_id
        self.review = review
        self.dialog: ft.AlertDialog = page.show_dialog.call_args.args[0]

    @property
    def form(self) -> TransactionForm:
        return transaction_form(self.dialog)

    @property
    def column(self) -> ft.Column:
        content = self.dialog.content
        assert isinstance(content, PopupMenuBackScope)
        assert isinstance(content.content, ft.Column)
        return content.content

    def tagged[T: ft.Control](self, data: str, cls: type[T]) -> T:
        found = next(item for item in _walk(self.column) if item.data == data)
        assert isinstance(found, cls)
        return found

    @property
    def summary(self) -> str | None:
        strip = self.tagged("review_gaps", ft.Container)
        if not strip.visible:
            return None
        assert isinstance(strip.content, ft.Row)
        text = strip.content.controls[1]
        assert isinstance(text, ft.Text)
        return text.value

    @property
    def time_in_view(self) -> bool:
        """The time inputs sit in the form itself rather than under Advanced."""
        return self.form.when.time_controls in self.column.controls


def _review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    check: Callable[[Opened], Awaitable[None]],
    **draft: object,
) -> None:
    async def scenario() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        await journal.create_category("Home", "Home", opened=EPOCH)
        await journal.create_category("Salary", "Salary", root="Income", opened=EPOCH)
        await journal.create_category("Bonus", "Bonus", root="Income", opened=EPOCH)
        monkeypatch.setattr(ft.Dropdown, "focus", AsyncMock())
        page = MagicMock(spec=ft.Page)
        page.platform = ft.PagePlatform.ANDROID
        page.web = False
        page.width = 390
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(DateTimeFields, "page", property(lambda _: page))
        monkeypatch.setattr(notification_import, "journal_identity", lambda _: "a" * 64)
        monkeypatch.setattr(finance_ui, "journal_identity", lambda _: "a" * 64)
        view = FinanceView()
        view.journal = journal
        view._refresh()
        arrived = local_datetime(datetime.fromtimestamp(ARRIVED, UTC), view._effective_zone())
        values: dict[str, object] = dict.fromkeys(
            ("account", "destination", "destination_amount", "category", "payee", "description")
        ) | {
            "kind": "expense",
            "amount": "5",
            "currency": "EUR",
            "date": "2026-11-18",
            "time": None,
            "errors": [],
        }
        values |= draft
        if values["date"] == "arrival":
            values["date"] = arrived.date().isoformat()
        store = NotificationStore(tmp_path / "notifications.sqlite")
        try:
            store.set_mode("manual")
            store.set_app_selected("example.app", True)
            store.intake(
                IncomingNotification("example.app", "key", ARRIVED, "v", "Example", "Paid"),
                now=ARRIVED + 1,
                source="manual",
                evaluate=lambda _: Evaluation("pending", "Purchase", values, "a" * 64),
            )
            item_id = store.items(("pending",))[0].id
            review = NotificationReview(store, store.items(("pending",))[0])
            view._transaction_dialog(journal, review=review)
            await check(Opened(view, page, journal, item_id, review))
        finally:
            store.close()

    asyncio.run(scenario())


def test_missing_fields_are_marked_and_clear_as_they_are_filled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        assert form.account.error_text == "Choose an account"
        assert form.category.error_text == "Choose a category"
        assert form.when.clock.error == "Enter the time"
        assert form.amount.error is None and form.when.occurred.error is None
        assert form.description.error is None and form.payee.error is None
        assert opened.summary == "Still to complete: Source account, Category, " + str(
            form.when.clock.label
        )
        assert opened.time_in_view and not form.advanced.expanded
        # The time stays in view, so the collapsed Advanced line leaves it out.
        assert isinstance(form.advanced.subtitle, ft.Text)
        assert "Time" not in str(form.advanced.subtitle.value)

        form.account.value = "Assets:Cash"
        change(form.account)
        assert form.account.error_text is None and form.category.error_text is not None
        form.category.value = "Expenses:Food"
        change(form.category)
        assert form.category.error_text is None
        form.when.clock.value = "09:15"
        change(form.when.clock)
        assert form.when.clock.error is None and opened.summary is None

        form.amount.value = ""
        change(form.amount)
        assert form.amount.error == "Enter an amount above zero"
        assert opened.summary is not None and "Amount" in opened.summary

    _review(tmp_path, monkeypatch, check)


def test_save_names_every_gap_at_once_and_writes_only_a_complete_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        before = len(opened.journal.ledger.transactions)
        await click_async(_action(opened.dialog))
        popup = opened.page.show_dialog.call_args.args[0]
        assert popup is not opened.dialog and popup.title == "Complete these fields first"
        assert isinstance(popup.content, ft.Column)
        lines = [line.value for line in popup.content.controls if isinstance(line, ft.Text)]
        assert len(lines) == 3
        assert lines[0] == "• Source account: Choose an account"
        assert len(opened.journal.ledger.transactions) == before
        form = opened.form
        click(_action(popup, 0))
        opened.page.pop_dialog.assert_called_once_with()

        form.account.value = "Assets:Cash"
        change(form.account)
        form.category.value = "Expenses:Food"
        change(form.category)
        form.when.clock.value = "09:15"
        change(form.when.clock)
        await click_async(_action(opened.dialog))
        assert len(opened.journal.ledger.transactions) == before + 1

    _review(tmp_path, monkeypatch, check)


def test_missing_time_is_estimated_from_arrival_on_the_same_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        arrived = local_datetime(
            datetime.fromtimestamp(ARRIVED, UTC), opened.view._effective_zone()
        )
        assert form.when.clock.value == arrived.strftime("%H:%M")
        assert form.when.clock.helper == "From the notification's arrival time"
        assert form.when.clock.error is None
        assert opened.time_in_view and not form.advanced.expanded
        form.when.clock.value = "08:00"
        change(form.when.clock)
        assert form.when.clock.helper is None

    _review(tmp_path, monkeypatch, check, date="arrival")


def test_an_extracted_time_leaves_advanced_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        assert form.when.clock.value == "10:00" and form.when.clock.helper is None
        assert not opened.time_in_view and not form.advanced.expanded
        assert opened.summary is None
        assert isinstance(form.advanced.subtitle, ft.Text)
        assert "10:00" in str(form.advanced.subtitle.value)
        form.when.clock.value = "11:30"
        change(form.when.clock)
        assert "11:30" in str(form.advanced.subtitle.value)
        form.when.clock.value = "10:00"
        change(form.when.clock)
        # Clearing it inside Advanced opens that section when Save refuses.
        form.when.clock.value = ""
        change(form.when.clock)
        await click_async(_action(opened.dialog))
        assert form.advanced.expanded

    _review(
        tmp_path,
        monkeypatch,
        check,
        time="10:00",
        account="Assets:Cash",
        category="Expenses:Food",
    )


@pytest.mark.parametrize(
    "draft",
    [{"fee": "1", "fee_mode": "added"}, {"payee": "Example shop"}],
    ids=["fee", "payee"],
)
def test_values_filled_under_advanced_open_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, draft: dict[str, object]
) -> None:
    async def check(opened: Opened) -> None:
        assert opened.form.advanced.expanded
        assert not opened.tagged("fee_note", ft.Text).visible

    _review(tmp_path, monkeypatch, check, time="10:00", **draft)


def test_an_unreadable_fee_is_pointed_out_under_advanced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        assert opened.form.advanced.expanded
        assert opened.tagged("fee_note", ft.Text).visible
        assert opened.form.fee.error is None

    _review(
        tmp_path, monkeypatch, check, time="10:00", errors=[["fee", "Mapped value is missing."]]
    )


def test_an_undetected_type_is_marked_on_the_sign_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        assert form.sign.selected == set()
        assert form.sign.style is not None and form.sign.style.side is not None
        assert form.sign_hint.value == "Choose the transaction type"
        assert form.sign_hint.color == ft.Colors.ERROR
        assert form.account.label == "Account"
        assert opened.summary is not None and "Transaction type" in opened.summary

        form.sign.selected = {"-"}
        change(form.sign)
        assert form.sign.style is not None and form.sign.style.side is None
        assert form.sign.style.padding is not None
        assert form.sign_hint.color is None
        assert form.sign_hint.value != "Choose the transaction type"

    _review(tmp_path, monkeypatch, check, kind=None)


def test_picked_date_and_time_update_the_marks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        assert form.when.occurred.error == "Enter the date"
        row = form.when.controls[0]
        assert isinstance(row, ft.Row)
        calendar = row.controls[1]
        assert isinstance(calendar, ft.IconButton) and calendar.on_click is not None
        form.when.device_zone = "UTC"
        cast(Callable[[], None], calendar.on_click)()
        picker = opened.page.show_dialog.call_args.args[0]
        picker.value = date(2026, 11, 18)
        picker.on_change(MagicMock())
        assert form.when.occurred.value == date_input(date(2026, 11, 18), "en")
        assert form.when.occurred.error is None

        form.when._pick_time()
        picker = opened.page.show_dialog.call_args.args[0]
        picker.value = time(7, 45)
        cast(Callable[[], None], picker.on_change)()
        assert form.when.clock.error is None

    _review(tmp_path, monkeypatch, check, date=None)


def test_ordinary_new_transaction_is_not_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        opened.view._transaction_dialog(opened.journal)
        dialog = opened.page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        assert form.account.error_text is None and form.category.error_text is None
        assert form.amount.error is None and not form.advanced.expanded
        assert isinstance(dialog.content, PopupMenuBackScope)
        column = dialog.content.content
        assert isinstance(column, ft.Column)
        assert not any(item.data == "review_gaps" for item in _walk(column))
        assert form.when.time_controls not in column.controls

    _review(tmp_path, monkeypatch, check)


FOOD, HOME = "Expenses:Food", "Expenses:Home"


def _type(form: TransactionForm, kind: str) -> None:
    form.sign.selected = {"-"} if kind == "expense" else {"+"}
    change(form.sign)
    if kind == "reimbursement":
        form.special.value = "reimbursement"
        change(form.special)


def _complete(form: TransactionForm, category: str | None = FOOD) -> None:
    """Fill what a review of the default draft still needs, apart from the split."""
    form.account.value = "Assets:Cash"
    change(form.account)
    form.category.value = category
    change(form.category)
    form.when.clock.value = "09:15"
    change(form.when.clock)


async def _split(opened: Opened, kind: str = "expense") -> None:
    """Complete the review as ``kind`` and tap Split between categories."""
    if kind != "expense":
        _type(opened.form, kind)
    _complete(opened.form, "Income:Salary" if kind == "income" else FOOD)
    await click_async(opened.form.split_button)


@pytest.mark.parametrize("kind", ["expense", "income", "reimbursement"])
def test_review_form_offers_category_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        if kind == "reimbursement":
            _type(form, kind)
        assert form.split_button.visible
        assert not form.split_lines.visible

    _review(tmp_path, monkeypatch, check, kind="expense" if kind == "reimbursement" else kind)


def test_review_form_offers_no_category_lines_for_transfers_or_no_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        form = opened.form
        assert not form.split_button.visible
        form.sign.selected = {"transfer"}
        change(form.sign)
        assert not form.split_button.visible
        form.sign.selected = {"-"}
        change(form.sign)
        assert form.split_button.visible

    _review(tmp_path, monkeypatch, check, kind=None)


def test_starting_a_split_in_a_review_puts_the_fee_inside_the_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        assert form.split_lines.visible and not form.split_button.visible
        assert form.amount.value == "6.5"
        (first, second) = form.split_rows()
        assert first[0].value == FOOD and Decimal(first[1].value or "") == 5
        assert (second[0].value, second[1].value) == (None, "")

    _review(tmp_path, monkeypatch, check, fee="1.5", fee_mode="added")


def test_unbalanced_lines_are_listed_marked_and_explained_by_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        before = len(opened.journal.ledger.transactions)
        assert opened.summary == "Still to complete: Categories"
        (first, second) = form.split_rows()
        # The second line has no category yet: it is outlined and comes first to fill.
        assert marked(second[0]) and not marked(first[0])
        assert form.category.error_text is None
        save = _action(opened.dialog)
        assert not save.disabled

        await click_async(save)
        popup = opened.page.show_dialog.call_args.args[0]
        assert popup.title == "Complete these fields first"
        lines = [line.value for line in popup.content.controls if isinstance(line, ft.Text)]
        assert lines == ["• Categories: Choose a category"]
        assert len(opened.journal.ledger.transactions) == before
        click(_action(popup, 0))

        second[0].value = HOME
        change(second[0])
        assert not marked(second[0])
        # The next problem is the amount line 2 still lacks.
        assert opened.summary == "Still to complete: Categories"
        assert not marked(second[0]) and marked(second[1])
        # Line 1 follows what line 2 leaves, so lines add up; an empty line 2 amount does not.
        assert first[1].value == "5"
        second[1].value = "2"
        change(second[1])
        assert first[1].value == "3" and opened.summary is None

        second[1].value = ""
        change(second[1])
        assert marked(second[1])
        first[1].value = "2"
        change(first[1])
        await click_async(save)
        popup = opened.page.show_dialog.call_args.args[0]
        lines = [line.value for line in popup.content.controls if isinstance(line, ft.Text)]
        assert lines == ["• Categories: Enter an amount above zero"]

    _review(tmp_path, monkeypatch, check)


def test_lines_that_do_not_add_up_say_how_much_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        (first, second) = form.split_rows()
        second[0].value = HOME
        change(second[0])
        first[1].value = "2"
        change(first[1])
        second[1].value = "1"
        change(second[1])
        assert opened.summary == "Still to complete: Categories"
        await click_async(_action(opened.dialog))
        popup = opened.page.show_dialog.call_args.args[0]
        lines = [line.value for line in popup.content.controls if isinstance(line, ft.Text)]
        assert lines == ["• Categories: 2.00 EUR left to assign"]

    _review(tmp_path, monkeypatch, check)


@pytest.mark.parametrize("kind", ["expense", "income", "reimbursement"])
def test_complete_lines_save_one_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened, kind)
        form = opened.form
        before = len(opened.journal.ledger.transactions)
        (first, second) = form.split_rows()
        second[0].value = "Income:Bonus" if kind == "income" else HOME
        change(second[0])
        second[1].value = "2"
        change(second[1])
        assert first[1].value == "3" and opened.summary is None

        await click_async(_action(opened.dialog))
        added = opened.journal.ledger.transactions[before:]
        assert len(added) == 1
        postings = {p.account: p.amount for p in added[0].postings}
        income = "Income:Bonus" if kind == "income" else HOME
        first_category = "Income:Salary" if kind == "income" else FOOD
        sign = {"expense": 1, "income": -1, "reimbursement": -1}[kind]
        assert postings == {
            first_category: 3 * sign,
            income: 2 * sign,
            "Assets:Cash": -5 * sign,
        }
        assert not opened.view.notification_reviews

    _review(tmp_path, monkeypatch, check, kind="expense" if kind == "reimbursement" else kind)


def test_a_fee_stays_inside_the_total_of_a_saved_expense_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        before = len(opened.journal.ledger.transactions)
        (first, second) = form.split_rows()
        second[0].value = HOME
        change(second[0])
        second[1].value = "2"
        change(second[1])
        assert first[1].value == "3" and opened.summary is None
        await click_async(_action(opened.dialog))
        (added,) = opened.journal.ledger.transactions[before:]
        assert sorted(p.amount for p in added.postings) == [-6, 1, 2, 3]
        assert {p.account: p.amount for p in added.postings}[FOOD] == 3

    _review(tmp_path, monkeypatch, check, fee="1", fee_mode="added")


def test_reopening_a_review_keeps_the_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        (first, second) = form.split_rows()
        second[0].value = HOME
        change(second[0])
        second[1].value = "2"
        change(second[1])
        # Dragging the second line first changes the order, not what follows.
        reorder = cast(Callable[[object], None], listing(form).on_reorder)
        reorder(MagicMock(old_index=1, new_index=0))
        click(_action(opened.dialog, 0))
        assert opened.review is not None and opened.review.state is not None

        opened.view._transaction_dialog(opened.journal, review=opened.review)
        again = transaction_form(opened.page.show_dialog.call_args.args[0])
        assert again.split_lines.visible and not again.split_button.visible
        assert [(row[0].value, row[1].value) for row in again.split_rows()] == [
            (HOME, "2"),
            (FOOD, "3"),
        ]
        # The line that followed still follows.
        again.split_rows()[0][1].value = "1"
        change(again.split_rows()[0][1])
        assert again.split_rows()[1][1].value == "4"

    _review(tmp_path, monkeypatch, check)


def test_a_split_with_no_other_edit_is_still_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        # Nothing but the split differs from the suggestion.
        await click_async(opened.form.split_button)
        click(_action(opened.dialog, 0))
        assert opened.review is not None and opened.review.state is not None
        opened.view._transaction_dialog(opened.journal, review=opened.review)
        again = transaction_form(opened.page.show_dialog.call_args.args[0])
        assert again.split_lines.visible

    _review(
        tmp_path,
        monkeypatch,
        check,
        time="10:00",
        account="Assets:Cash",
        category=FOOD,
    )


def test_an_untouched_review_is_still_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        click(_action(opened.dialog, 0))
        assert opened.review is not None and opened.review.state is None

    _review(tmp_path, monkeypatch, check, time="10:00", account="Assets:Cash", category=FOOD)


def test_switching_the_type_parks_and_restores_the_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def check(opened: Opened) -> None:
        await _split(opened)
        form = opened.form
        (first, second) = form.split_rows()
        second[0].value = HOME
        change(second[0])
        _type(form, "income")
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.error_text is not None
        # Hidden lines are not reported as a gap of the other type.
        assert opened.summary is not None and "Categories" not in opened.summary
        _type(form, "expense")
        assert form.split_lines.visible
        rows = form.split_rows()
        assert [(row[0].value, row[1].value) for row in rows] == [(FOOD, "5"), (HOME, "")]
        click(_action(opened.dialog, 0))
        again = opened.view._transaction_dialog(opened.journal, review=opened.review)
        del again

    _review(tmp_path, monkeypatch, check)


def test_category_field_grows_to_fit_its_error_text() -> None:
    dropdown = ft.Dropdown(options=[ft.DropdownOption(key="a")], expand=True)
    anchor = CategoryMenuAnchor(dropdown)
    closed = anchor.height
    assert closed is not None
    dropdown.error_text = "Choose a category"
    anchor.before_update()
    assert anchor.height is None
    dropdown.error_text = None
    anchor.before_update()
    assert anchor.height == closed


def test_field_changes_lists_real_differences_in_order_and_marks_edits() -> None:
    names = ("amount", "fee", "payee", "date", "description")
    prefilled = {"amount": "5", "fee": "0", "payee": None, "date": "a", "description": "Old"}
    current = {"amount": "6", "fee": "6", "payee": "", "date": "a", "description": "Old"}
    proposed = {"amount": "9", "fee": "6.00", "payee": None, "date": "b", "description": " Old "}

    changes = field_changes(current, proposed, prefilled, names=names)

    assert changes == (
        FieldChange("amount", "6", "9", True),
        FieldChange("date", "a", "b", False),
    )
    assert not any(entry.edited for entry in field_changes(current, proposed, None, names=names))


def test_field_changes_compares_unreadable_amounts_as_text() -> None:
    names = ("amount",)

    assert field_changes({"amount": "abc"}, {"amount": "abc"}, None, names=names) == ()
    assert field_changes({"amount": "abc"}, {"amount": "5"}, None, names=names) == (
        FieldChange("amount", "abc", "5", False),
    )


CLOSED = date(2026, 11, 1)
CLOSED_LEDGER = replace(
    LEDGER,
    accounts=tuple(replace(a, closed=CLOSED) for a in LEDGER.accounts),
    categories=tuple(replace(c, closed=CLOSED) for c in LEDGER.categories)
    + (Category("Expenses:Fees", "Fees", OPENED, closed=CLOSED),),
)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            {"occurred": date(2026, 11, 2)},
            [
                ("account", "notification_rule_error_account_date"),
                ("category", "notification_rule_error_category_date"),
            ],
        ),
        ({"occurred": CLOSED}, []),
        # With no date the draft is judged on today.
        (
            {"occurred": None, "date_text": ""},
            [
                ("account", "notification_rule_error_account_date"),
                ("category", "notification_rule_error_category_date"),
                ("date", "notification_gap_date"),
            ],
        ),
        (
            {
                "kind": "transfer",
                "category": None,
                "destination": "Assets:Bank",
                "occurred": date(2026, 11, 2),
            },
            [
                ("account", "notification_rule_error_account_date"),
                ("destination", "notification_rule_error_account_date"),
            ],
        ),
        (
            {"fee_enabled": True, "fee": "1", "fee_category": "Expenses:Fees", "occurred": CLOSED},
            [],
        ),
    ],
)
def test_closed_accounts_and_categories_are_gaps_after_their_closing_day(
    changes: dict, expected: list[tuple[str, str]]
) -> None:
    form = replace(EXPENSE, **changes)

    gaps = [(gap.name, gap.message) for gap in review_gaps(form, CLOSED_LEDGER, today=TODAY)]

    assert gaps == expected


def test_a_fee_category_closed_before_the_date_is_a_gap() -> None:
    form = replace(
        EXPENSE,
        fee_enabled=True,
        fee="1",
        fee_category="Expenses:Fees",
        occurred=date(2026, 11, 2),
    )
    ledger = replace(
        CLOSED_LEDGER,
        accounts=LEDGER.accounts,
        categories=(Category("Expenses:Food", "Food", OPENED), CLOSED_LEDGER.categories[-1]),
    )

    gaps = [(gap.name, gap.message) for gap in review_gaps(form, ledger, today=TODAY)]

    assert gaps == [("fee_category", "notification_rule_error_category_date")]


MULTI = Ledger(
    accounts=(
        Account("Assets:Wallet", "Wallet", ("EUR", "USD"), OPENED),
        Account("Assets:Any", "Any", (), OPENED),
        Account("Assets:Bank", "Bank", ("EUR",), OPENED),
    ),
    categories=(
        Category("Expenses:Food", "Food", OPENED),
        Category("Expenses:Euro", "Euro only", OPENED, True, None, ("EUR",)),
    ),
)


def _multi_gaps(form: ReviewForm) -> list[tuple[str, str]]:
    return [(gap.name, gap.message) for gap in review_gaps(form, MULTI, today=TODAY)]


@pytest.mark.parametrize("currency", ["EUR", "USD"])
def test_an_account_with_several_currencies_takes_each_of_them(currency: str) -> None:
    assert _multi_gaps(replace(EXPENSE, account="Assets:Wallet", currency=currency)) == []


def test_an_account_with_several_currencies_refuses_another() -> None:
    form = replace(EXPENSE, account="Assets:Wallet", currency="GBP")

    assert _multi_gaps(form) == [("account", "notification_gap_account_currency")]


def test_an_account_with_no_currency_takes_any_code() -> None:
    assert _multi_gaps(replace(EXPENSE, account="Assets:Any", currency="CHF")) == []


def test_a_category_limited_to_a_currency_refuses_another() -> None:
    form = replace(EXPENSE, category="Expenses:Euro", currency="USD", account="Assets:Wallet")

    assert _multi_gaps(form) == [("category", "error_currency_mismatch")]
    assert _multi_gaps(replace(form, currency="EUR")) == []


SPLIT_LEDGER = Ledger(
    accounts=(Account("Assets:Cash", "Cash", ("EUR",), OPENED),),
    categories=(
        Category("Expenses:Food", "Food", OPENED),
        Category("Expenses:Home", "Home", OPENED),
        Category("Expenses:Hidden", "Hidden", OPENED, False),
        Category("Expenses:Later", "Later", date(2026, 12, 1)),
        Category("Expenses:Euro", "Euro only", OPENED, True, None, ("USD",)),
        Category("Income:Salary", "Salary", OPENED),
        Category("Income:Bonus", "Bonus", OPENED),
    ),
)
SPLIT = replace(
    EXPENSE,
    amount="10",
    lines=(("Expenses:Food", "6"), ("Expenses:Home", "4")),
)


def _line_gaps(form: ReviewForm) -> list[tuple[str, str, int | None, str | None]]:
    return [
        (gap.name, gap.message, gap.line, gap.part)
        for gap in review_gaps(form, SPLIT_LEDGER, today=TODAY)
    ]


@pytest.mark.parametrize(
    "form",
    [
        SPLIT,
        # The fee sits inside an expense total and is added to an income total.
        replace(
            SPLIT, fee_enabled=True, fee="1", lines=(("Expenses:Food", "6"), ("Expenses:Home", "3"))
        ),
        replace(
            SPLIT,
            kind="income",
            fee_enabled=True,
            fee="1",
            lines=(("Income:Salary", "6"), ("Income:Bonus", "5")),
        ),
        # A refund has no fee, so one left on is ignored.
        replace(SPLIT, kind="reimbursement", fee_enabled=True, fee="3"),
        # The single category is not judged while lines are open.
        replace(SPLIT, category=None),
    ],
)
def test_complete_lines_have_no_gaps(form: ReviewForm) -> None:
    assert _line_gaps(form) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        (
            {"lines": (("Expenses:Food", "6"), (None, "4"))},
            ("notification_gap_category", 1, "category"),
        ),
        (
            {"lines": (("Income:Salary", "6"), ("Expenses:Home", "4"))},
            ("notification_gap_category", 0, "category"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Hidden", "4"))},
            ("notification_gap_category", 1, "category"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Later", "4"))},
            ("notification_rule_error_category_date", 1, "category"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Euro", "4"))},
            ("error_currency_mismatch", 1, "category"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Home", ""))},
            ("notification_gap_amount", 1, "amount"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Home", "4.567"))},
            ("error_amount_format", 1, "amount"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Food", "4"))},
            ("split_duplicate", 1, "category"),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Home", "3"))},
            ("split_left", None, None),
        ),
        (
            {"lines": (("Expenses:Food", "6"), ("Expenses:Home", "5"))},
            ("split_over", None, None),
        ),
        # Only the first problem line is reported.
        (
            {"lines": ((None, ""), (None, ""))},
            ("notification_gap_category", 0, "category"),
        ),
    ],
)
def test_a_problem_in_the_lines_is_one_gap_naming_the_line(
    changes: dict, expected: tuple[str, int | None, str | None]
) -> None:
    form = replace(SPLIT, **changes)

    assert _line_gaps(form) == [("lines", *expected)]


def test_lines_that_do_not_add_up_say_by_how_much() -> None:
    form = replace(
        SPLIT, fee_enabled=True, fee="1", lines=(("Expenses:Food", "6"), ("Expenses:Home", "2"))
    )

    (gap,) = review_gaps(form, SPLIT_LEDGER, today=TODAY)

    assert (gap.message, dict(gap.values)) == ("split_left", {"amount": "1"})
    over = replace(form, lines=(("Expenses:Food", "6"), ("Expenses:Home", "5")))
    (gap,) = review_gaps(over, SPLIT_LEDGER, today=TODAY)
    assert (gap.message, dict(gap.values)) == ("split_over", {"amount": "2"})


def test_a_fee_as_large_as_the_total_is_left_to_the_sum_of_the_lines() -> None:
    form = replace(
        SPLIT,
        fee_enabled=True,
        fee="10",
        lines=(("Expenses:Food", "6"), ("Expenses:Home", "4")),
    )

    assert _line_gaps(form) == [("lines", "split_over", None, None)]


def test_an_unreadable_total_is_the_only_gap_for_lines() -> None:
    assert _line_gaps(replace(SPLIT, amount="abc")) == [
        ("amount", "error_amount_format", None, None)
    ]
    assert _line_gaps(replace(SPLIT, amount="")) == [
        ("amount", "notification_gap_amount", None, None)
    ]


def test_an_exchange_into_an_account_of_several_currencies_needs_the_destination_currency() -> None:
    form = replace(EXCHANGE, account="Assets:Any", currency="GBP", destination="Assets:Wallet")

    assert _multi_gaps(form) == [("destination", "form_currency_required")]
    assert _multi_gaps(replace(form, destination_currency="USD")) == []
    assert _multi_gaps(replace(form, destination_currency="CHF")) == [
        ("destination", "error_currency_mismatch")
    ]
