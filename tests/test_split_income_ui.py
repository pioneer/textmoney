"""The transaction form's income lines: balancing with a fee, drafts per direction, reopening."""

import asyncio
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import TransactionForm, change, click, click_async
from test_split_expense_ui import (
    add_button,
    counter,
    open_edit,
    open_new,
    pick,
    save_of,
    setup,
    start_split,
    type_amount,
)

from app.domain.ledger import BANK_FEES, EPOCH
from app.journal import Journal
from app.localization import format_amount
from app.ui.finance import FinanceView

SALARY, BONUS, FOOD, HOME = "Income:Salary", "Income:Bonus", "Expenses:Food", "Expenses:Home"


async def income_setup(
    path: Path, monkeypatch: pytest.MonkeyPatch, **options: int | str
) -> tuple[FinanceView, MagicMock, Journal]:
    view, page, journal = await setup(path, monkeypatch, **options)  # type: ignore[arg-type]
    await journal.create_category("Bonus", "Synthetic bonus", root="Income", opened=EPOCH)
    return view, page, journal


def fill_income(form: TransactionForm, amount: str = "2950") -> None:
    form.sign.selected = ["+"]
    change(form.sign)
    form.account.value = "Assets:Cash"
    form.category.value = SALARY
    form.amount.value = amount
    form.description.value = "Synthetic pay"


def with_fee(form: TransactionForm, fee: str = "50") -> None:
    form.fee_enabled.value, form.fee.value = True, fee
    form.fee_category.value = BANK_FEES
    change(form.fee_enabled)


def walk(control: ft.Control) -> Iterator[ft.Control]:
    yield control
    for name in ("content", "title"):
        child = getattr(control, name, None)
        if isinstance(child, ft.Control):
            yield from walk(child)
    for name in ("controls", "actions"):
        for child in getattr(control, name, None) or []:
            yield from walk(child)


def option_keys(dropdown: object) -> set[str | None]:
    return {item.key for item in dropdown.options}  # type: ignore[attr-defined]


def usd(value: str) -> str:
    return format_amount(Decimal(value), "en", "USD")


def test_split_button_is_offered_except_for_an_adjustment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        for kind, offered in (
            ("income", True),
            ("reimbursement", True),
            ("adjustment", False),
            ("expense", True),
        ):
            form.choose(kind)
            assert form.split_button.visible is offered, kind
            assert not form.split_lines.visible

    asyncio.run(scenario())


def test_starting_a_split_moves_the_fee_into_what_arrives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        # Net 2950 arrives after a 50 fee; the single form says "added", so the line is 3000.
        fill_income(form)
        with_fee(form)
        assert form.fee_mode.value == "added"
        await start_split(form)
        assert form.split_lines.visible and not form.split_button.visible
        assert not form.fee_mode.visible and not form.preview.visible
        assert form.amount.label == f"{view.tr('split_total')} (USD)"
        assert form.amount.value == "2950"
        first, second = form.split_rows()
        assert (first[0].value, first[1].value) == (SALARY, "3000")
        assert (second[0].value, second[1].value) == (None, "")
        assert first[0].label == view.tr("income_category")
        # Only income categories are offered.
        assert option_keys(first[0]) == {SALARY, BONUS}
        assert form.fee_included.visible
        assert form.fee_included.value == view.tr("split_fee_taken_off", total=usd("2950"))
        assert save_of(dialog).disabled

    asyncio.run(scenario())


def test_counter_and_save_follow_the_remaining_amount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_income(form)
        with_fee(form)
        await start_split(form)
        save = save_of(dialog)
        first, second = form.split_rows()
        type_amount(first[1], "2500")
        # 2950 arrives after 50, so the lines must add up to 3000.
        assert counter(form).value == view.tr("split_left", amount=usd("500"))
        assert save.disabled
        pick(second[0], BONUS)
        type_amount(second[1], "600")
        assert counter(form).value == view.tr("split_over", amount=usd("100"))
        assert save.disabled
        type_amount(second[1], "500")
        assert counter(form).value == view.tr("split_assigned_after_fee", fee=usd("50"))
        assert "50" in str(counter(form).value) and "after" in str(counter(form).value)
        assert not save.disabled
        # What arrives is the total: changing it unbalances the lines.
        type_amount(form.amount, "3000")
        assert save.disabled
        type_amount(form.amount, "2950")
        assert not save.disabled
        form.fee_enabled.value = False
        change(form.fee_enabled)
        assert not form.fee_included.visible
        assert counter(form).value == view.tr("split_over", amount=usd("50"))
        assert save.disabled
        type_amount(form.amount, "3000")
        assert counter(form).value == view.tr("split_assigned")
        assert not save.disabled
        await click_async(save)
        assert view.error_message is None
        assert [(p.account, p.amount) for p in journal.ledger.transactions[-1].postings] == [
            ("Assets:Cash", 3000),
            (SALARY, -2500),
            (BONUS, -500),
        ]

    asyncio.run(scenario())


def test_the_first_income_line_follows_what_is_left_after_the_fee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_income(form)
        with_fee(form)
        await start_split(form)
        first, second = form.split_rows()
        assert first[1].value == "3000"
        pick(second[0], BONUS)
        type_amount(second[1], "500")
        assert first[1].value == "2500"
        type_amount(form.fee, "100")
        assert first[1].value == "2550"
        type_amount(first[1], "2000")
        type_amount(second[1], "400")
        assert first[1].value == "2000"

    asyncio.run(scenario())


def test_saving_writes_account_then_lines_then_fee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_income(form)
        with_fee(form)
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "2500")
        pick(second[0], BONUS)
        type_amount(second[1], "500")
        await click_async(save_of(dialog))
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert saved.kind == "income"
        assert [(p.account, p.amount) for p in saved.postings] == [
            ("Assets:Cash", 2950),
            (SALARY, -2500),
            (BONUS, -500),
            (BANK_FEES, 50),
        ]
        assert "textmoney-" not in journal.source

    asyncio.run(scenario())


def test_add_category_prefills_the_remainder_and_lines_reorder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_income(form, "100")
        with_fee(form, "10")
        await start_split(form)
        type_amount(form.split_rows()[0][1], "60")
        click(add_button(form))
        rows = form.split_rows()
        assert len(rows) == 3 and rows[2][1].value == "50"

    asyncio.run(scenario())


def test_removing_lines_down_to_one_returns_to_the_single_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_income(form)
        with_fee(form)
        await start_split(form)
        first, second = form.split_rows()
        pick(second[0], BONUS)
        click(second[2])
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == SALARY and form.amount.value == "2950"
        assert form.fee_mode.value == "added" and form.fee_mode.visible
        assert not save_of(dialog).disabled
        await click_async(save_of(dialog))
        details = journal.ledger.cashflow_details(journal.ledger.transactions[-1])
        # What arrived stays 2950; the one line is the 3000 it came from.
        assert details.account.amount == 2950 and details.fee == 50
        assert [(p.account, p.amount) for p in details.lines] == [(SALARY, -3000)]

    asyncio.run(scenario())


def test_each_direction_keeps_its_own_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        form.account.value = "Assets:Cash"
        form.amount.value = "50"
        form.category.value = FOOD
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "30")
        pick(second[0], HOME)
        type_amount(second[1], "20")
        assert option_keys(first[0]) >= {FOOD, HOME}
        expense_rows = [(r[0].value, r[1].value) for r in form.split_rows()]
        assert expense_rows == [(FOOD, "30"), (HOME, "20")]

        # Income has none yet: the lines are hidden and no expense category leaks in.
        form.choose("income")
        assert not form.split_lines.visible and form.split_button.visible
        assert not save_of(dialog).disabled
        form.category.value = SALARY
        await start_split(form)
        rows = form.split_rows()
        assert rows[0][0].value == SALARY and option_keys(rows[0][0]) == {SALARY, BONUS}
        assert rows[0][0].label == view.tr("income_category")
        type_amount(rows[0][1], "30")
        pick(rows[1][0], BONUS)
        type_amount(rows[1][1], "20")
        assert save_of(dialog).disabled is False

        # Back to the expense draft, then the income draft again; neither changed.
        form.choose("expense")
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == expense_rows
        assert all(r[0].value in {FOOD, HOME} for r in form.split_rows())
        assert form.split_rows()[0][0].label == view.tr("expense_category")
        form.choose("income")
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [
            (SALARY, "30"),
            (BONUS, "20"),
        ]
        # Another receipt type hides the lines and keeps the draft.
        form.choose("reimbursement")
        assert not form.split_lines.visible and form.split_button.visible
        assert not save_of(dialog).disabled
        form.choose("income")
        assert form.split_lines.visible
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [
            (SALARY, "30"),
            (BONUS, "20"),
        ]
        await click_async(save_of(dialog))
        assert view.error_message is None
        assert [p.account for p in journal.ledger.transactions[-1].postings] == [
            "Assets:Cash",
            SALARY,
            BONUS,
        ]

    asyncio.run(scenario())


def test_an_emptied_direction_draft_is_not_restored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_income(form, "100")
        await start_split(form)
        click(form.split_rows()[1][2])
        assert not form.split_lines.visible
        form.choose("expense")
        form.choose("income")
        assert not form.split_lines.visible and form.split_button.visible

    asyncio.run(scenario())


def test_reopening_a_split_income_shows_lines_total_and_fee_under_advanced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        await journal.add_incoming(
            "Assets:Cash",
            "",
            "2950",
            "",
            "2026-01-10",
            "income",
            "Synthetic pay",
            "2026-01-10T12:00:00",
            fee="50",
            lines=[(BONUS, "500"), (SALARY, "2500")],
        )
        saved = journal.ledger.transactions[-1]
        dialog, form = open_edit(view, page, saved)
        assert form.split_lines.visible and not form.split_button.visible
        assert [(r[0].value, r[1].value) for r in form.split_rows()] == [
            (BONUS, "500"),
            (SALARY, "2500"),
        ]
        assert form.amount.value == "2950"
        assert form.fee_enabled.value and form.fee.value == "50" and not form.fee_mode.visible
        assert form.fee_included.value == view.tr("split_fee_taken_off", total=usd("2950"))
        assert not save_of(dialog).disabled
        # The form cannot become a different kind of entry.
        assert form.sign.disabled
        type_amount(form.split_rows()[0][1], "400")
        assert save_of(dialog).disabled
        type_amount(form.split_rows()[1][1], "2600")
        await click_async(save_of(dialog))
        assert view.error_message is None
        updated = journal.ledger.transactions[-1]
        assert [(p.account, p.amount) for p in updated.postings] == [
            ("Assets:Cash", 2950),
            (BONUS, -400),
            (SALARY, -2600),
            (BANK_FEES, 50),
        ]

    asyncio.run(scenario())


def test_a_one_line_income_with_a_fee_opens_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await income_setup(tmp_path, monkeypatch)
        await journal.add_incoming(
            "Assets:Cash",
            SALARY,
            "100",
            "",
            "2026-01-10",
            "income",
            "Synthetic pay",
            "2026-01-10T12:00:00",
            fee="5",
        )
        _, form = open_edit(view, page, journal.ledger.transactions[-1])
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == SALARY and form.amount.value == "100"
        assert form.fee_enabled.value and form.fee.value == "5"
        # Splitting it keeps what arrived and gives a line that adds the fee back.
        await start_split(form)
        assert form.amount.value == "100"
        assert [(r[0].value, r[1].value) for r in form.split_rows()][0] == (SALARY, "105")

    asyncio.run(scenario())


def test_income_lines_inside_a_compact_screen_use_income_categories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch, width=390)
        _, form = open_new(view, page)
        fill_income(form, "100")
        await start_split(form)
        rows = form.split_rows()
        assert len(rows) == 2 and all(option_keys(row[0]) == {SALARY, BONUS} for row in rows)

    asyncio.run(scenario())


def test_the_batch_dialog_offers_no_split(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, page, _ = await income_setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_income(form, "100")
        batch = next(
            item
            for item in walk(page.show_dialog.call_args.args[0])  # type: ignore[attr-defined]
            if getattr(item, "data", None) == "batch_start"
        )
        assert not batch.disabled
        assert isinstance(batch, ft.TextButton)
        click(batch)
        dialog = page.show_dialog.call_args.args[0]  # type: ignore[attr-defined]
        assert not any(getattr(item, "data", None) == "split_start" for item in walk(dialog))

    asyncio.run(scenario())
