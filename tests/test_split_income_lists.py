"""Lists show which income categories a split income covers, and a filter its own part."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from test_split_lists import artwork, tile_icons, walk

from app.domain.ledger import (
    BANK_FEES,
    DEFAULT_FEE_RULE,
    Account,
    Category,
    Ledger,
    Posting,
    Transaction,
)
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
SALARY, BONUS, GIFT = "Income:Salary", "Income:Bonus", "Income:Gift"


def payment(identifier: str, *lines: tuple[str, str], fee: str | None = None) -> Transaction:
    income = [Posting(account, -Decimal(amount), "EUR") for account, amount in lines]
    postings = [*income, *([Posting(BANK_FEES, Decimal(fee), "EUR")] if fee else [])]
    arrived = -sum((post.amount for post in postings), Decimal(0))
    return Transaction(
        identifier,
        date(2026, 3, 4),
        "2026-03-04T12:00:00+00:00",
        "",
        f"Synthetic {identifier}",
        (Posting("Assets:Card", arrived, "EUR"), *postings),
        "income",
    )


SPLIT = payment("split", (SALARY, "2500"), (BONUS, "500"), fee="50")
SINGLE = payment("single", (SALARY, "40"), fee="1")
WIDE = payment("wide", (SALARY, "10"), (BONUS, "20"), (GIFT, "30"))
LEDGER = Ledger(
    accounts=(Account("Assets:Card", "Card", ("EUR",), OPENED),),
    categories=(
        *(Category(f"Income:{name}", name, OPENED) for name in ("Salary", "Bonus", "Gift")),
        Category(BANK_FEES, "Bank fees", OPENED),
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
        item.value.replace(" ", " ")
        for item in walk(control)
        if isinstance(item, ft.Text) and item.value
    ]


# --- domain -----------------------------------------------------------------


def test_row_categories_are_the_non_fee_income_lines_in_order() -> None:
    assert split_row(details(SPLIT)).categories == (SALARY, BONUS)
    assert split_row(details(SPLIT)).is_split
    # A fee never makes a one-category income a split.
    assert split_row(details(SINGLE)).categories == (SALARY,)
    assert not split_row(details(SINGLE)).is_split


def test_focus_takes_the_income_parts_with_the_fee_as_spending() -> None:
    salary = split_row(details(SPLIT), focus_on(SALARY))
    # Income postings are negative; the sign tells the list which way the part went.
    assert (salary.matched, salary.amount) == ((SALARY,), Decimal("-2500"))
    assert salary.is_split
    parent = split_row(details(SPLIT), focus_on("Income"))
    assert parent.matched == (SALARY, BONUS) and parent.amount == Decimal("-3000")
    fee = split_row(details(SPLIT), focus_on(BANK_FEES))
    assert (fee.matched, fee.amount) == ((BANK_FEES,), Decimal("50"))


def test_matching_transactions_and_pages_use_the_matching_part() -> None:
    found = [
        item.id
        for item in matching_transactions(
            LEDGER.transactions, "", BONUS, scope=OperationScope(), categories=CATEGORY_IDS
        )
    ]
    assert found == ["split", "wide"]
    day = date(2026, 3, 4)
    page = operation_page(LEDGER, "", SALARY)
    assert {item.id for item in page.transactions} == {"split", "single", "wide"}
    assert page.totals[0][0] == day and page.totals[0][1][0].income == Decimal("2550")
    whole = operation_page(LEDGER, "Assets:Card", "")
    # Whole payments count income lines and fees as reports do, not what arrived.
    assert whole.totals[0][1][0].income == Decimal("3100")
    assert whole.totals[0][1][0].expenses == Decimal("51")


def test_totals_and_reports_add_up_only_the_matching_parts() -> None:
    day = date(2026, 3, 4)
    focus = focus_on(BONUS)
    part = currency_totals(LEDGER, day, day, postings=focus)[0]
    assert part.income == Decimal("520")
    report = period_report(LEDGER, day, day, postings=focus)
    assert report.currencies[0].income == Decimal("520")
    assert [item.identifier for item in report.income_categories] == [BONUS]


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


def test_unfiltered_split_income_names_the_first_category_and_stacks_icons(
    view: FinanceView,
) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT)
    text = shown(row)
    assert "Salary +1" in text
    # What arrived keeps the income sign, and the fee line stays.
    assert any(item.startswith("+2,950.00") or "2,950.00" in item for item in text)
    assert any(item.startswith("Fee") for item in text)
    # The first line is in front and a fee adds no tile.
    assert tile_icons(row) == [BONUS, SALARY]
    wide = row_of(view, WIDE)
    assert "Salary +2" in shown(wide) and len(tile_icons(wide)) == 3


def test_one_category_income_is_unchanged_by_its_fee(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SINGLE)
    assert not any(isinstance(item, ft.Stack) for item in walk(row))
    assert not any(isinstance(item, ft.Icon) for item in walk(row))


def test_focused_income_shows_its_part_what_arrived_and_a_badge(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT, focus_on(BONUS))
    text = shown(row)
    assert any("500.00" in item and item.startswith("+") for item in text)
    assert any(item.startswith("of ") and "2,950.00" in item and "+" in item for item in text)
    assert [item.icon for item in walk(row) if isinstance(item, ft.Icon)] == [ft.Icons.CALL_SPLIT]
    images = [item.semantics_label for item in walk(row) if isinstance(item, ft.Image)]
    assert BONUS in images and SALARY not in images
    assert not any(isinstance(item, ft.Stack) and len(item.controls) == 3 for item in walk(row))


def test_focused_parent_and_single_category_income(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    assert any(item.endswith("+1") for item in shown(row_of(view, SPLIT, focus_on("Income"))))
    single = row_of(view, SINGLE, focus_on(SALARY))
    assert any(item.startswith("of ") and "39.00" in item for item in shown(single))
    assert not any(isinstance(item, ft.Icon) for item in walk(single))
    # A part equal to what arrived adds no second amount.
    assert not any(item.startswith("of ") for item in shown(row_of(view, WIDE, focus_on("Income"))))


def test_fee_filter_shows_the_fee_part_as_spending(view: FinanceView) -> None:
    text = shown(row_of(view, SPLIT, focus_on(BANK_FEES)))
    # The account pays the fee, so the route no longer starts at the income category.
    assert "Card → Bank fees" in text
    assert any("50.00" in item and "−" in item for item in text)
    assert any(item.startswith("of ") and "2,950.00" in item for item in text)


def test_operations_list_and_daily_popup_use_the_income_part(view: FinanceView) -> None:
    view.operations_category.value = BONUS
    view.operations.sync()
    text = shown(view.operations.history)
    assert any(item.startswith("of ") and "2,950.00" in item for item in text)
    page = view.page
    assert isinstance(page, MagicMock)
    view._daily_report(view.journal, date(2026, 3, 4))  # type: ignore[arg-type]
    popup = shown(page.show_dialog.call_args.args[0])
    assert any("520.00" in item for item in popup)
    assert not any("2,950.00" in item for item in popup)
