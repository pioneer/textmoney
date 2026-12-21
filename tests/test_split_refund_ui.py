"""The transaction form's refund lines: splitting, balancing, linking to an expense, reopening."""

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import flet as ft
import pytest
from form_controls import TransactionForm, change, click, click_async
from test_split_expense_ui import (
    CAFE,
    FOOD,
    HOME,
    counter,
    open_edit,
    open_new,
    pick,
    save_of,
    setup,
    start_split,
    type_amount,
)

from app.domain.ledger import Transaction
from app.journal import Journal
from app.localization import format_amount
from app.ui.finance import FinanceView

SALARY = "Income:Salary"
CASH = "Assets:Cash"
DAY = "2026-01-05"


def usd(value: str) -> str:
    return format_amount(Decimal(value), "en", "USD")


def keys(dropdown: ft.Dropdown) -> set[str | None]:
    return {item.key for item in dropdown.options}


def categories(form: TransactionForm) -> set[str | None]:
    return keys(form.category) - {""}


async def expense(journal: Journal, lines: list[tuple[str, str]] | None, total: str) -> Transaction:
    await journal.add_expense(
        CASH,
        "" if lines else FOOD,
        total,
        "Synthetic shop",
        DAY,
        "Synthetic purchase",
        f"{DAY}T10:00:00",
        lines=lines,
    )
    return journal.ledger.transactions[-1]


def fill_refund(form: TransactionForm, amount: str = "30") -> None:
    form.sign.selected = ["+"]
    form.special.value = "reimbursement"
    change(form.sign)
    form.account.value = CASH
    form.category.value = FOOD
    form.amount.value = amount
    form.description.value = "Synthetic refund"


def link(form: TransactionForm, expense: Transaction) -> None:
    form.reference.value = expense.id
    change(form.reference)


def rows_of(form: TransactionForm) -> list[tuple[str | None, str | None]]:
    return [(r[0].value, r[1].value) for r in form.split_rows()]


def test_a_refund_is_split_with_a_total_that_its_lines_add_up_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_refund(form)
        assert form.split_button.visible
        await start_split(form)
        save = save_of(dialog)
        assert form.split_lines.visible and not form.split_button.visible
        assert form.amount.value == "30"
        assert form.amount.label == f"{view.tr('split_total')} (USD)"
        first, second = form.split_rows()
        assert (first[0].value, first[1].value) == (FOOD, "30")
        assert (second[0].value, second[1].value) == (None, "")
        assert first[0].label == view.tr("expense_category")
        assert second[0].label == view.tr("expense_category")
        # A refund has no fee: nothing about one is shown.
        assert not form.fee_included.visible and not form.fee_mode.visible
        assert not form.preview.visible
        assert save.disabled
        type_amount(first[1], "20")
        assert counter(form).value == view.tr("split_left", amount=usd("10"))
        assert save.disabled
        pick(second[0], HOME)
        type_amount(second[1], "12")
        assert counter(form).value == view.tr("split_over", amount=usd("2"))
        assert save.disabled
        type_amount(second[1], "10")
        assert counter(form).value == view.tr("split_assigned")
        assert not save.disabled
        # Changing the total unbalances the lines again.
        type_amount(form.amount, "31")
        assert save.disabled
        type_amount(form.amount, "30")
        pick(second[0], FOOD)
        assert counter(form).value == view.tr("split_duplicate")
        assert save.disabled
        pick(second[0], HOME)
        assert not save.disabled
        await click_async(save)
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert saved.kind == "reimbursement"
        assert [(p.account, p.amount) for p in saved.postings] == [
            (CASH, 30),
            (FOOD, -20),
            (HOME, -10),
        ]

    asyncio.run(scenario())


def test_removing_lines_goes_back_to_one_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_refund(form)
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "20")
        pick(second[0], HOME)
        type_amount(second[1], "10")
        click(second[2])
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == FOOD and form.amount.value == "30"
        assert not save_of(dialog).disabled
        await click_async(save_of(dialog))
        assert [(p.account, p.amount) for p in journal.ledger.transactions[-1].postings] == [
            (CASH, 30),
            (FOOD, -30),
        ]

    asyncio.run(scenario())


def test_each_receipt_type_keeps_its_own_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        await journal.create_category(
            "Bonus", "Synthetic bonus", root="Income", opened=journal.today()
        )
        dialog, form = open_new(view, page)
        fill_refund(form)
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "20")
        pick(second[0], HOME)
        type_amount(second[1], "10")
        refund_rows = rows_of(form)
        # An income starts from nothing and offers no expense category.
        form.choose("income")
        assert not form.split_lines.visible and form.split_button.visible
        form.category.value = SALARY
        await start_split(form)
        assert all(value in {SALARY, "Income:Bonus", None} for value, _ in rows_of(form))
        assert form.split_rows()[0][0].label == view.tr("income_category")
        # The expense does not see them either.
        form.choose("expense")
        assert not form.split_lines.visible and form.split_button.visible
        # Back to the refund: its draft, untouched.
        form.choose("reimbursement")
        assert form.split_lines.visible
        assert rows_of(form) == refund_rows
        assert form.split_rows()[0][0].label == view.tr("expense_category")
        assert not save_of(dialog).disabled
        # A balance adjustment never offers lines.
        form.choose("adjustment")
        assert not form.split_lines.visible and not form.split_button.visible

    asyncio.run(scenario())


def test_a_linked_split_expense_fills_the_refund_line_by_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        dialog, form = open_new(view, page)
        form.choose("reimbursement")
        form.account.value = CASH
        form.description.value = "Synthetic refund"
        link(form, split)
        assert form.split_lines.visible and not form.split_button.visible
        assert rows_of(form) == [(FOOD, "20"), (HOME, "10")]
        assert form.amount.value == "30"
        assert counter(form).value == view.tr("split_assigned")
        assert not save_of(dialog).disabled
        # A partial refund: trim one line and the total.
        first, _ = form.split_rows()
        type_amount(first[1], "5")
        type_amount(form.amount, "15")
        assert not save_of(dialog).disabled
        await click_async(save_of(dialog))
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert saved.kind == "reimbursement" and saved.related_expense == split.id
        assert [(p.account, p.amount) for p in saved.postings] == [
            (CASH, 15),
            (FOOD, -5),
            (HOME, -10),
        ]

    asyncio.run(scenario())


def test_the_first_refund_line_follows_what_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        _, form = open_new(view, page)
        fill_refund(form, "30")
        await start_split(form)
        first, second = form.split_rows()
        assert first[1].value == "30"
        pick(second[0], HOME)
        type_amount(second[1], "12")
        assert first[1].value == "18"
        type_amount(form.amount, "40")
        assert first[1].value == "28"
        type_amount(first[1], "20")
        type_amount(second[1], "5")
        assert first[1].value == "20"

    asyncio.run(scenario())


def test_a_linked_split_expense_fills_lines_that_follow_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        _, form = open_new(view, page)
        form.choose("reimbursement")
        form.account.value = CASH
        link(form, split)
        first, second = form.split_rows()
        type_amount(second[1], "4")
        assert first[1].value == "20"

    asyncio.run(scenario())


def test_a_linked_one_category_expense_leaves_lines_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        single = await expense(journal, None, "7")
        dialog, form = open_new(view, page)
        form.choose("reimbursement")
        form.account.value = CASH
        link(form, split)
        assert form.split_lines.visible
        link(form, single)
        assert not form.split_lines.visible and form.split_button.visible
        assert form.category.value == FOOD and form.amount.value == "7"
        # The draft was dropped: linking the split expense again starts from its lines.
        link(form, split)
        assert rows_of(form) == [(FOOD, "20"), (HOME, "10")]

    asyncio.run(scenario())


def test_an_inactive_category_of_the_expense_is_not_refunded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        await journal.edit_category(HOME, "Home", False, journal.source)
        # Entries are identified by their place in the source, which the edit rewrote.
        split = next(t for t in journal.ledger.transactions if t.kind == "expense")
        _, form = open_new(view, page)
        form.choose("reimbursement")
        link(form, split)
        # Only one line can be refunded, so the single form is used.
        assert not form.split_lines.visible
        assert form.category.value == FOOD and form.amount.value == "20"

    asyncio.run(scenario())


def test_a_linked_refund_offers_only_the_expenses_categories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        single = await expense(journal, None, "7")
        _, form = open_new(view, page)
        fill_refund(form)
        assert {FOOD, HOME, CAFE} <= categories(form) and form.category_create.visible
        link(form, single)
        # Even the one-category refund is limited now, and cannot add a category.
        assert categories(form) == {FOOD}
        assert not form.category_create.visible
        link(form, split)
        assert not form.category_create.visible
        assert keys(form.split_rows()[0][0]) == {FOOD, HOME}
        # Clearing the link widens the choices and keeps the values.
        form.reference.value = ""
        change(form.reference)
        assert {FOOD, HOME, CAFE} <= categories(form) and form.category_create.visible
        assert {FOOD, HOME, CAFE} <= keys(form.split_rows()[0][0])
        assert rows_of(form) == [(FOOD, "20"), (HOME, "10")]

    asyncio.run(scenario())


def test_a_line_outside_the_linked_expense_is_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        dialog, form = open_new(view, page)
        fill_refund(form)
        await start_split(form)
        first, second = form.split_rows()
        type_amount(first[1], "20")
        pick(second[0], CAFE)
        type_amount(second[1], "10")
        assert not save_of(dialog).disabled
        # Linking an expense without that category: the stray line is replaced by the
        # expense's own lines.
        link(form, split)
        assert rows_of(form) == [(FOOD, "20"), (HOME, "10")]
        # Widening again and choosing Cafe, then linking by hand-edited drafts, is not possible:
        # every line choice is one of the offered categories.
        for row in form.split_rows():
            assert keys(row[0]) == {FOOD, HOME}

    asyncio.run(scenario())


async def saved_split_refund(
    view: FinanceView, journal: Journal
) -> tuple[Transaction, Transaction]:
    original = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
    await journal.add_incoming(
        CASH,
        "",
        "30",
        "",
        "2026-01-06",
        "reimbursement",
        "Synthetic refund",
        "2026-01-06T10:00:00",
        original.id,
        lines=[(HOME, "10"), (FOOD, "20")],
    )
    view._refresh()
    return original, journal.ledger.transactions[-1]


def test_a_saved_split_refund_opens_in_lines_mode_and_saves_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        original, refund = await saved_split_refund(view, journal)
        dialog, form = open_edit(view, page, refund)
        assert form.split_lines.visible and not form.split_button.visible
        assert rows_of(form) == [(HOME, "10"), (FOOD, "20")]
        assert form.amount.value == "30"
        assert form.sign.disabled  # The saved kind stays fixed.
        assert not save_of(dialog).disabled
        before = journal.source
        await click_async(save_of(dialog))
        assert view.error_message is None
        assert journal.source == before
        # Edit an amount and the order.
        dialog, form = open_edit(view, page, journal.ledger.transactions[-1])
        first, second = form.split_rows()
        type_amount(first[1], "12")
        type_amount(second[1], "18")
        await click_async(save_of(dialog))
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert [(p.account, p.amount) for p in saved.postings] == [
            (CASH, 30),
            (HOME, -12),
            (FOOD, -18),
        ]
        assert saved.related_expense == original.id

    asyncio.run(scenario())


def test_editing_a_linked_refund_offers_its_expenses_and_its_own_categories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        _, refund = await saved_split_refund(view, journal)
        _, form = open_edit(view, page, refund)
        assert not form.category_create.visible
        for row in form.split_rows():
            assert keys(row[0]) == {FOOD, HOME}

    asyncio.run(scenario())


def test_editing_keeps_a_category_the_refund_already_had(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        text = (
            journal.source
            + '\n2026-01-05 * "Synthetic shop" "Purchase" ^trip\n  time: "10:00"\n'
            + "  Assets:Cash  -30.00 USD\n  Expenses:Food  20.00 USD\n  Expenses:Home  10.00 USD\n"
            + '\n2026-01-08 * "Synthetic shop" "By hand" ^trip\n  time: "09:00"\n'
            + "  Assets:Cash  9.00 USD\n  Expenses:Cafe  -4.00 USD\n  Expenses:Home  -5.00 USD\n"
        )
        (tmp_path / "textmoney.beancount").write_text(text, newline="")
        await journal.load()
        view._refresh()
        refund = next(t for t in journal.ledger.transactions if t.narration == "By hand")
        assert refund.related_expense is not None
        dialog, form = open_edit(view, page, refund)
        # The expense's categories and the one the refund already has, and no others.
        assert [keys(row[0]) for row in form.split_rows()] == [{FOOD, HOME, CAFE}] * 2
        assert not form.category_create.visible
        assert rows_of(form) == [(CAFE, "4.00"), (HOME, "5.00")]
        pick(form.split_rows()[0][0], FOOD)
        type_amount(form.split_rows()[0][1], "4")
        await click_async(save_of(dialog))
        assert view.error_message is None
        assert [p.account for p in journal.ledger.transactions[-1].postings] == [CASH, FOOD, HOME]

    asyncio.run(scenario())


def test_a_hand_written_split_refund_opens_as_an_editable_reimbursement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        text = (
            journal.source
            + '\n2026-01-08 * "Synthetic shop" "By hand"\n  time: "09:00"\n'
            + "  Expenses:Cafe  -4.00 USD\n  Assets:Cash  9.00 USD\n  Expenses:Home  -5.00 USD\n"
        )
        (tmp_path / "textmoney.beancount").write_text(text, newline="")
        await journal.load()
        view._refresh()
        refund = journal.ledger.transactions[-1]
        assert refund.kind == "reimbursement"
        dialog, form = open_edit(view, page, refund)
        assert form.split_lines.visible
        assert rows_of(form) == [(CAFE, "4.00"), (HOME, "5.00")]
        assert form.amount.value == "9.00"
        assert form.special.value == "reimbursement" and form.special.disabled
        assert not save_of(dialog).disabled
        before = journal.source
        await click_async(save_of(dialog))
        assert view.error_message is None
        assert journal.source == before

    asyncio.run(scenario())


def test_a_refund_never_starts_a_batch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, page, _ = await setup(tmp_path, monkeypatch)
        dialog, form = open_new(view, page)
        fill_refund(form)
        content: Any = dialog.content
        batch = next(
            item
            for item in (content.content if hasattr(content, "content") else content).controls
            if isinstance(item, ft.TextButton) and item.data == "batch_start"
        )
        # Batches are for plain expenses and incomes, with or without lines.
        assert batch.disabled
        await start_split(form)
        assert batch.disabled

    asyncio.run(scenario())


def test_a_stale_line_outside_the_linked_expense_is_emptied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        split = await expense(journal, [(FOOD, "20"), (HOME, "10")], "30")
        dialog, form = open_new(view, page)
        form.choose("reimbursement")
        link(form, split)
        # The choices cannot offer Cafe, but a value left over from before must not stay.
        first, second = form.split_rows()
        second[0].value = CAFE
        change(form.sign)
        assert second[0].value is None and second[0].leading_icon is None
        assert first[0].value == FOOD
        # An emptied line blocks saving until the user picks again.
        assert save_of(dialog).disabled

    asyncio.run(scenario())
