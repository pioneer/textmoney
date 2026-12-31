"""The transaction form's category lines: entering, balancing, reordering, saving, reopening."""

import asyncio
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import TransactionForm, change, click, click_async, transaction_form

from app.domain.ledger import BANK_FEES, EPOCH, Transaction
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.preferences import FeePreferences
from app.journal import FILENAME, Journal
from app.localization import format_amount
from app.ui.finance import FinanceView

FOOD, HOME, CAFE = "Expenses:Food", "Expenses:Home", "Expenses:Cafe"


async def setup(
    path: Path, monkeypatch: pytest.MonkeyPatch, language: str = "en", width: int = 1366
) -> tuple[FinanceView, MagicMock, Journal]:
    journal = Journal(DesktopFolder(str(path), FILENAME))
    await journal.load()
    await journal.create_account("Cash", "Synthetic cash", "USD", "1000", opened=EPOCH)
    await journal.create_account("Euro", "Synthetic euro", "EUR", opened=EPOCH)
    for name in ("Food", "Home", "Cafe"):
        await journal.create_category(name, f"Synthetic {name}", opened=EPOCH)
    await journal.create_category("Salary", "Synthetic salary", root="Income", opened=EPOCH)
    await journal.create_category("Bank-Fees", "Synthetic fees", opened=EPOCH)
    monkeypatch.setattr(ft.Dropdown, "focus", AsyncMock())
    page = MagicMock(spec=ft.Page)
    page.width = width
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal, view.language, view.timezone_name = journal, language, "UTC"
    view._refresh()
    return view, page, journal


def open_new(view: FinanceView, page: MagicMock) -> tuple[ft.AlertDialog, TransactionForm]:
    view._new_transaction(MagicMock())
    dialog = page.show_dialog.call_args.args[0]
    return dialog, transaction_form(dialog)


def open_edit(
    view: FinanceView, page: MagicMock, transaction: Transaction
) -> tuple[ft.AlertDialog, TransactionForm]:
    view._edit_transaction(MagicMock(control=ft.IconButton(data=transaction.id)))
    dialog = page.show_dialog.call_args.args[0]
    return dialog, transaction_form(dialog)


def marked(field: ft.Dropdown) -> bool:
    """Whether the box draws the red line under an input that still needs a value."""
    assert isinstance(field.border, dict)
    border = field.border[ft.ControlState.DEFAULT]
    assert isinstance(border, ft.UnderlineInputBorder) and border.side is not None
    return border.side.color == ft.Colors.ERROR


def save_of(dialog: ft.AlertDialog) -> ft.TextButton:
    button = (dialog.actions or [])[-1]
    assert isinstance(button, ft.TextButton)
    return button


def type_amount(field: ft.TextField, value: str) -> None:
    field.value = value
    change(field)


def pick(dropdown: ft.Dropdown, value: str) -> None:
    dropdown.value = value
    change(dropdown)


def counter(form: TransactionForm) -> ft.Text:
    assert isinstance(form.split_lines.content, ft.Column)
    footer = form.split_lines.content.controls[-1]
    assert isinstance(footer, ft.Row)
    holder = footer.controls[-1]
    assert isinstance(holder, ft.Container) and isinstance(holder.content, ft.Text)
    return holder.content


def listing(form: TransactionForm) -> ft.ReorderableListView:
    assert isinstance(form.split_lines.content, ft.Column)
    return next(
        item
        for item in form.split_lines.content.controls
        if isinstance(item, ft.ReorderableListView)
    )


def add_button(form: TransactionForm) -> ft.TextButton:
    assert isinstance(form.split_lines.content, ft.Column)
    footer = form.split_lines.content.controls[-1]
    assert isinstance(footer, ft.Row) and isinstance(footer.controls[0], ft.TextButton)
    return footer.controls[0]


def fill_basics(form: TransactionForm, amount: str = "100") -> None:
    form.account.value = "Assets:Cash"
    form.category.value = FOOD
    form.amount.value = amount
    form.description.value = "Synthetic purchase"


async def start_split(form: TransactionForm) -> None:
    await click_async(form.split_button)


def test_split_button_is_offered_for_expenses_and_income_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        assert form.split_button.visible and form.split_button.icon == ft.Icons.CALL_SPLIT
        assert form.split_button.content == view.tr("split_between_categories")
        assert not form.split_lines.visible
        form.sign.selected = {"+"}
        change(form.sign)
        assert form.split_button.visible and not form.split_lines.visible
        form.sign.selected = {"transfer"}
        change(form.sign)
        assert not form.split_button.visible and not form.split_lines.visible
        form.sign.selected = {"-"}
        change(form.sign)
        assert form.split_button.visible

    asyncio.run(scenario())


def test_entering_lines_moves_the_fee_into_the_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form)
        form.fee_enabled.value, form.fee.value, form.fee_mode.value = True, "5", "added"
        form.fee_category.value = BANK_FEES
        change(form.fee_enabled)
        assert form.fee_mode.visible
        await start_split(form)
        assert form.split_lines.visible and not form.split_button.visible
        assert not form.fee_mode.visible and not form.preview.visible
        assert form.amount.value == "105"
        assert form.amount.label == f"{view.tr('split_total')} (USD)"
        first, second = form.split_rows()
        assert first[0].value == FOOD and first[1].value == "100"
        assert second[0].value is None and second[1].value == ""
        assert form.fee_included.visible
        assert form.fee_included.value == view.tr(
            "split_fee_included", total=format_amount(Decimal("105"), "en", "USD")
        )
        assert save_of(dialog).disabled
        ft.Dropdown.focus.assert_awaited_once()  # type: ignore[attr-defined]

    asyncio.run(scenario())


def test_counter_and_save_follow_the_remaining_amount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "50")
        form.fee_enabled.value, form.fee.value = True, "2"
        form.fee_category.value = BANK_FEES
        change(form.fee_enabled)
        await start_split(form)
        save = save_of(dialog)
        (first, second) = form.split_rows()
        assert form.amount.value == "52"
        type_amount(first[1], "30")
        assert counter(form).value == view.tr(
            "split_left", amount=format_amount(Decimal("20"), "en", "USD")
        )
        assert save.disabled
        pick(second[0], HOME)
        type_amount(second[1], "25")
        assert counter(form).value == view.tr(
            "split_over", amount=format_amount(Decimal("5"), "en", "USD")
        )
        assert save.disabled
        type_amount(second[1], "20")
        assert counter(form).value == view.tr(
            "split_assigned_fee", fee=format_amount(Decimal("2"), "en", "USD")
        )
        assert not save.disabled
        # The total is what the bank shows: changing it unbalances the lines.
        type_amount(form.amount, "60")
        assert save.disabled
        type_amount(form.amount, "52")
        assert not save.disabled
        form.fee_enabled.value = False
        change(form.fee_enabled)
        assert counter(form).value == view.tr(
            "split_left", amount=format_amount(Decimal("2"), "en", "USD")
        )
        assert save.disabled

    asyncio.run(scenario())


def test_the_first_line_follows_what_is_left_until_its_amount_is_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_basics(form, "100")
        form.fee_enabled.value, form.fee.value = True, "5"
        form.fee_category.value = BANK_FEES
        change(form.fee_enabled)
        await start_split(form)
        (first, second) = form.split_rows()
        assert form.amount.value == "105" and first[1].value == "100"
        pick(second[0], HOME)
        type_amount(second[1], "30")
        assert first[1].value == "70"
        type_amount(second[1], "")
        assert first[1].value == "100"
        type_amount(second[1], "30")
        # The total and the fee move what is left.
        type_amount(form.amount, "115")
        assert first[1].value == "80"
        type_amount(form.fee, "15")
        assert first[1].value == "70"
        # Typing into the line makes its amount the user's own.
        type_amount(first[1], "50")
        type_amount(second[1], "20")
        assert first[1].value == "50"
        assert counter(form).value == view.tr(
            "split_left", amount=format_amount(Decimal("30"), "en", "USD")
        )

    asyncio.run(scenario())


def test_a_following_line_with_nothing_left_is_empty_and_the_counter_says_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_basics(form, "100")
        await start_split(form)
        (first, second) = form.split_rows()
        pick(second[0], HOME)
        type_amount(second[1], "130")
        assert first[1].value == ""
        assert counter(form).value == view.tr(
            "split_over", amount=format_amount(Decimal("30"), "en", "USD")
        )
        # An unreadable total leaves the line as it was.
        type_amount(second[1], "40")
        assert first[1].value == "60"
        type_amount(form.amount, "abc")
        assert first[1].value == "60"

    asyncio.run(scenario())


def test_dragging_keeps_the_same_line_following_and_removing_it_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_basics(form, "100")
        await start_split(form)
        followed, other = form.split_rows()
        pick(other[0], HOME)
        type_amount(other[1], "30")
        reorder = cast(Callable[[object], None], listing(form).on_reorder)
        reorder(MagicMock(old_index=0, new_index=1))
        assert [row[0].value for row in form.split_rows()] == [HOME, FOOD]
        type_amount(other[1], "10")
        assert followed[1].value == "90"
        click(add_button(form))
        third = form.split_rows()[2]
        assert third[1].value == ""
        pick(third[0], CAFE)
        type_amount(third[1], "5")
        assert followed[1].value == "85"
        click(followed[2])
        assert [row[0].value for row in form.split_rows()] == [HOME, CAFE]
        type_amount(third[1], "7")
        assert other[1].value == "10"

    asyncio.run(scenario())


def test_a_saved_split_has_no_following_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Cash",
            "",
            "50",
            "",
            "2026-01-10",
            "Synthetic split",
            "2026-01-10T12:00:00",
            lines=[(FOOD, "30"), (HOME, "20")],
        )
        _, form = open_edit(view, page, journal.ledger.transactions[-1])
        first, second = form.split_rows()
        type_amount(second[1], "15")
        assert first[1].value == "30"

    asyncio.run(scenario())


def test_add_category_prefills_the_remainder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_basics(form, "100")
        await start_split(form)
        type_amount(form.split_rows()[0][1], "60")
        click(add_button(form))
        rows = form.split_rows()
        assert len(rows) == 3 and rows[2][1].value == "40"
        assert listing(form).height == 64 * 3

    asyncio.run(scenario())


def test_saving_writes_lines_in_form_order_then_account_then_fee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "50")
        form.fee_enabled.value, form.fee.value = True, "2"
        form.fee_category.value = BANK_FEES
        change(form.fee_enabled)
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "30")
        pick(second[0], HOME)
        type_amount(second[1], "20")
        await click_async(save_of(dialog))
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert [(p.account, p.amount) for p in saved.postings] == [
            (FOOD, 30),
            (HOME, 20),
            ("Assets:Cash", -52),
            (BANK_FEES, 2),
        ]

    asyncio.run(scenario())


def test_dragging_a_line_changes_the_saved_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "50")
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "30")
        pick(second[0], HOME)
        type_amount(second[1], "20")
        reorder = cast(Callable[[object], None], listing(form).on_reorder)
        reorder(MagicMock(old_index=0, new_index=1))
        assert [row[0].value for row in form.split_rows()] == [HOME, FOOD]
        await click_async(save_of(dialog))
        saved = journal.ledger.transactions[-1]
        assert [p.account for p in saved.postings] == [HOME, FOOD, "Assets:Cash"]
        # Reopening shows the same order.
        _, edit = open_edit(view, page, saved)
        assert [row[0].value for row in edit.split_rows()] == [HOME, FOOD]

    asyncio.run(scenario())


def test_the_same_category_twice_blocks_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "50")
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "30")
        pick(second[0], FOOD)
        type_amount(second[1], "20")
        assert save_of(dialog).disabled
        assert counter(form).value == view.tr("split_duplicate")
        assert marked(second[0]) and not marked(first[0])
        pick(second[0], HOME)
        assert not save_of(dialog).disabled

    asyncio.run(scenario())


def test_removing_lines_down_to_one_returns_to_the_single_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "52")
        form.fee_enabled.value, form.fee.value = True, "2"
        form.fee_category.value = BANK_FEES
        change(form.fee_enabled)
        await start_split(form)
        first, second = form.split_rows()
        pick(second[0], HOME)
        click(second[2])
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == FOOD and form.amount.value == "54"
        assert form.fee_mode.value == "deducted" and form.fee_mode.visible
        assert not save_of(dialog).disabled
        await click_async(save_of(dialog))
        details = journal.ledger.cashflow_details(journal.ledger.transactions[-1])
        # The account movement is the total that was shown: the fee stayed inside it.
        assert details.account.amount == -54 and details.fee == 2 and details.amount == 52

    asyncio.run(scenario())


def test_lines_survive_sign_changes_and_come_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_basics(form, "50")
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "30")
        pick(second[0], HOME)
        type_amount(second[1], "20")
        form.sign.selected = {"+"}
        change(form.sign)
        assert not form.split_lines.visible and not save_of(dialog).disabled
        assert form.split_button.visible
        form.sign.selected = {"transfer"}
        change(form.sign)
        assert not form.split_lines.visible and not form.split_button.visible
        form.sign.selected = {"-"}
        change(form.sign)
        assert form.split_lines.visible
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [(FOOD, "30"), (HOME, "20")]
        assert not save_of(dialog).disabled

    asyncio.run(scenario())


def test_split_mode_cannot_start_a_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_basics(form, "50")
        await start_split(form)
        assert isinstance(listing(form), ft.ReorderableListView)
        dialog = page.show_dialog.call_args.args[0]
        content = dialog.content
        batch = next(
            item
            for item in (content.content if hasattr(content, "content") else content).controls
            if isinstance(item, ft.TextButton) and item.data == "batch_start"
        )
        assert batch.disabled

    asyncio.run(scenario())


def test_reopening_a_split_shows_lines_total_and_fee_under_advanced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Cash",
            "",
            "52",
            "",
            "2026-01-10",
            "Synthetic split",
            "2026-01-10T12:00:00",
            fee="2",
            lines=[(CAFE, "12"), (FOOD, "30"), (HOME, "8")],
        )
        saved = journal.ledger.transactions[-1]
        dialog, form = open_edit(view, page, saved)
        assert form.split_lines.visible
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [
            (CAFE, "12"),
            (FOOD, "30"),
            (HOME, "8"),
        ]
        assert form.amount.value == "52.00" or form.amount.value == "52"
        assert form.fee_enabled.value and form.fee.value == "2" and not form.fee_mode.visible
        assert form.fee_category.value == BANK_FEES
        assert not save_of(dialog).disabled
        # Change amounts and save: the fee is still written last.
        type_amount(form.split_rows()[0][1], "10")
        type_amount(form.split_rows()[2][1], "10")
        await click_async(save_of(dialog))
        assert view.error_message is None
        updated = journal.ledger.transactions[-1]
        assert [(p.account, p.amount) for p in updated.postings] == [
            (CAFE, 10),
            (FOOD, 30),
            (HOME, 10),
            ("Assets:Cash", -52),
            (BANK_FEES, 2),
        ]

    asyncio.run(scenario())


def test_a_one_category_purchase_with_a_fee_opens_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Cash",
            FOOD,
            "100",
            "",
            "2026-01-10",
            "Corner shop",
            "2026-01-10T12:00:00",
            fee="5",
        )
        _, form = open_edit(view, page, journal.ledger.transactions[-1])
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == FOOD and form.amount.value == "100"
        assert form.fee_enabled.value and form.fee.value == "5"
        assert form.fee_mode.value == "added" and form.fee_category.value == BANK_FEES

    asyncio.run(scenario())


def test_a_fee_category_outside_the_unnarrowed_fee_setting_opens_as_a_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        await journal.add_expense(
            "Assets:Cash", FOOD, "100", "", "2026-01-10", "Shop", "2026-01-10T12:00:00",
            fee="5", fee_category=CAFE,
        )  # fmt: skip
        saved = journal.ledger.transactions[-1]
        _, form = open_edit(view, page, saved)
        assert form.split_lines.visible and not form.fee_enabled.value
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [
            (FOOD, "100"),
            (CAFE, "5"),
        ]
        # Narrowing the setting changes only how the entry opens.
        view.fee_preferences = FeePreferences((CAFE,), CAFE)
        _, form = open_edit(view, page, saved)
        assert not form.split_lines.visible and form.fee_enabled.value
        assert form.fee_category.value == CAFE

    asyncio.run(scenario())


def test_open_form_keeps_the_rule_it_opened_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        view.fee_preferences = FeePreferences((CAFE,), CAFE)
        await journal.add_expense(
            "Assets:Cash", FOOD, "100", "", "2026-01-10", "Shop", "2026-01-10T12:00:00",
            fee="5", fee_category=CAFE,
        )  # fmt: skip
        dialog, form = open_edit(view, page, journal.ledger.transactions[-1])
        assert form.fee_enabled.value
        # Shared settings reload while the dialog is open; this form must not reinterpret.
        view.fee_preferences = FeePreferences()
        type_amount(form.amount, "120")
        await click_async(save_of(dialog))
        assert view.error_message is None
        details = journal.ledger.cashflow_details(
            journal.ledger.transactions[-1], FeePreferences((CAFE,), CAFE).rule()
        )
        assert details.fee == 5 and details.fee_category == CAFE and details.amount == 120

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_compact_screens_use_the_mobile_category_menu_in_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch, language, width=390)
        _, form = open_new(view, page)
        fill_basics(form, "50")
        await start_split(form)
        rows = form.split_rows()
        assert len(rows) == 2 and all(row[0].options for row in rows)
        assert all(remove.tooltip == view.tr("split_remove_line") for _, _, remove in rows)

    asyncio.run(scenario())
