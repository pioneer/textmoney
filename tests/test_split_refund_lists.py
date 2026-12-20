"""Lists show which categories a split refund covers, and a filter its own part."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from test_split_lists import artwork, tile_icons, walk

from app.domain.ledger import DEFAULT_FEE_RULE, Account, Category, Ledger, Posting, Transaction
from app.domain.operations import (
    OperationScope,
    category_focus,
    matching_transactions,
    operation_page,
    split_row,
)
from app.domain.reporting import currency_totals, period_report
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.ui.finance import FinanceView

OPENED = date(2000, 1, 1)
FOOD, HOME, TRAVEL = "Expenses:Groceries", "Expenses:Household", "Expenses:Travel"


def refund(identifier: str, *lines: tuple[str, str]) -> Transaction:
    arrived = sum((Decimal(amount) for _, amount in lines), Decimal(0))
    return Transaction(
        identifier,
        date(2026, 3, 4),
        "2026-03-04T12:00:00+00:00",
        "",
        f"Synthetic {identifier}",
        (
            Posting("Assets:Card", arrived, "EUR"),
            *(Posting(account, -Decimal(amount), "EUR") for account, amount in lines),
        ),
        "reimbursement",
    )


SPLIT = refund("split", (FOOD, "20"), (HOME, "10"))
SINGLE = refund("single", (FOOD, "40"))
WIDE = refund("wide", (FOOD, "1"), (HOME, "2"), (TRAVEL, "3"))
LEDGER = Ledger(
    accounts=(Account("Assets:Card", "Card", ("EUR",), OPENED),),
    categories=tuple(
        Category(f"Expenses:{name}", name, OPENED) for name in ("Groceries", "Household", "Travel")
    ),
    transactions=(SPLIT, SINGLE, WIDE),
)
CATEGORY_IDS = frozenset(item.id for item in LEDGER.categories)
NAMES = {item.id: item.name for item in (*LEDGER.accounts, *LEDGER.categories)}


def details(transaction: Transaction):
    return LEDGER.cashflow_details(transaction, DEFAULT_FEE_RULE)


def focus_on(category: str, **scope: object):
    focus = category_focus(category, OperationScope(**scope), CATEGORY_IDS)  # type: ignore[arg-type]
    assert focus is not None
    return focus


def shown(control: ft.Control) -> list[str]:
    return [
        item.value.replace(" ", " ")
        for item in walk(control)
        if isinstance(item, ft.Text) and item.value
    ]


def routes(text: list[str], source: str, target: str) -> bool:
    """Whether the row reads ``source → target``; the route is drawn as separate texts."""
    return [source, "→", target] in [text[i : i + 3] for i in range(len(text))]


# --- domain -----------------------------------------------------------------


def test_row_categories_are_the_refund_lines_in_order() -> None:
    assert split_row(details(SPLIT)).categories == (FOOD, HOME)
    assert split_row(details(SPLIT)).is_split
    assert split_row(details(SINGLE)).categories == (FOOD,)
    assert not split_row(details(SINGLE)).is_split


def test_focus_takes_the_matching_refund_parts() -> None:
    part = split_row(details(SPLIT), focus_on(HOME))
    # Refund lines are negative: the part is what was taken back from the category.
    assert (part.matched, part.amount) == ((HOME,), Decimal("-10"))
    assert part.is_split
    parent = split_row(details(SPLIT), focus_on("Expenses"))
    assert parent.matched == (FOOD, HOME) and parent.amount == Decimal("-30")


def test_matching_transactions_and_pages_use_the_matching_part() -> None:
    found = [
        item.id
        for item in matching_transactions(
            LEDGER.transactions, "", HOME, scope=OperationScope(), categories=CATEGORY_IDS
        )
    ]
    assert found == ["split", "wide"]
    page = operation_page(LEDGER, "", HOME)
    assert {item.id for item in page.transactions} == {"split", "wide"}
    # Only the matching parts net the day's expenses.
    assert page.totals[0][1][0].expenses == Decimal("-12")
    whole = operation_page(LEDGER, "Assets:Card", "")
    assert whole.totals[0][1][0].expenses == Decimal("-76")


def test_totals_and_reports_add_up_only_the_matching_parts() -> None:
    day = date(2026, 3, 4)
    focus = focus_on(HOME)
    assert currency_totals(LEDGER, day, day, postings=focus)[0].expenses == Decimal("-12")
    report = period_report(LEDGER, day, day, postings=focus)
    assert report.currencies[0].expenses == Decimal("-12")
    assert [item.identifier for item in report.expense_categories] == [HOME]


# --- rows in the app --------------------------------------------------------


@pytest.fixture
def view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FinanceView:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    host = FinanceView()
    host.startup_complete = True
    host.body.scroll_to = AsyncMock()
    host.journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2028, 1, 1))
    host.journal.ledger = replace(LEDGER)
    host.journal.ready = True
    return host


def row_of(view: FinanceView, transaction: Transaction, focus=None) -> ft.Control:
    return view._transaction_card(transaction, NAMES, read_only=True, focus=focus)


def test_unfiltered_split_refund_names_the_first_category_and_stacks_icons(
    view: FinanceView,
) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT)
    text = shown(row)
    assert routes(text, "Groceries +1", "Card")
    # What came back is shown without a sign, as a refund always was.
    assert any(item == "30.00 EUR" for item in text)
    assert tile_icons(row) == [HOME, FOOD]
    wide = row_of(view, WIDE)
    assert routes(shown(wide), "Groceries +2", "Card") and len(tile_icons(wide)) == 3


def test_one_category_refund_looks_as_it_always_did(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SINGLE)
    text = shown(row)
    assert routes(text, "Groceries", "Card") and "40.00 EUR" in text
    assert not any(isinstance(item, ft.Stack) for item in walk(row))
    assert not any(isinstance(item, ft.Icon) for item in walk(row))
    images = [item.semantics_label for item in walk(row) if isinstance(item, ft.Image)]
    assert FOOD in images
    # A filter on its category shows the whole refund, with no second amount or mark.
    focused = row_of(view, SINGLE, focus_on(FOOD))
    assert shown(focused) == text
    assert not any(isinstance(item, ft.Icon) for item in walk(focused))


def test_focused_refund_shows_its_part_the_whole_and_a_badge(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT, focus_on(HOME))
    text = shown(row)
    assert "10.00 EUR" in text
    assert "of 30.00 EUR" in text
    assert routes(text, "Household", "Card")
    assert [item.icon for item in walk(row) if isinstance(item, ft.Icon)] == [ft.Icons.CALL_SPLIT]
    images = [item.semantics_label for item in walk(row) if isinstance(item, ft.Image)]
    assert HOME in images and FOOD not in images
    assert not any(isinstance(item, ft.Stack) and len(item.controls) == 3 for item in walk(row))


def test_focused_parent_adds_the_matching_parts(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    text = shown(row_of(view, SPLIT, focus_on("Expenses")))
    assert routes(text, "Groceries +1", "Card")
    # Every part matches, so the part equals the whole and no second amount follows.
    assert "30.00 EUR" in text and not any(item.startswith("of ") for item in text)
    two_of_three = shown(row_of(view, WIDE, focus_on(HOME)))
    assert "2.00 EUR" in two_of_three and "of 6.00 EUR" in two_of_three


def test_operations_list_and_daily_popup_use_the_refund_part(view: FinanceView) -> None:
    view.operations_category.value = HOME
    view.operations.sync()
    text = shown(view.operations.history)
    assert "of 30.00 EUR" in text and "of 6.00 EUR" in text
    page = view.page
    assert isinstance(page, MagicMock)
    view._daily_report(view.journal, date(2026, 3, 4))  # type: ignore[arg-type]
    popup = shown(page.show_dialog.call_args.args[0])
    assert any("12.00" in item for item in popup)
    assert not any("76.00" in item for item in popup)
