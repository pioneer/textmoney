import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import field_of

from app.domain.ledger import (
    EPOCH,
    ZERO,
    Account,
    Category,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
)
from app.domain.operations import OperationScope, operation_page
from app.domain.reporting import (
    CategoryReport,
    account_balances,
    categories_by_amount,
    category_transactions,
    period_bounds,
    period_report,
    shift_month,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.localization import date_input, format_date
from app.ui.finance import REPORT_TWO_COLUMN_MIN_WIDTH, FinanceView


def transaction(
    identifier: str,
    occurred: date,
    *postings: Posting,
    kind: str = "expense",
) -> Transaction:
    return Transaction(
        identifier,
        occurred,
        f"{occurred.isoformat()}T12:00:00+00:00",
        "",
        identifier,
        tuple(postings),
        kind,
    )


def posting(account: str, amount: str, currency: str = "UAH") -> Posting:
    return Posting(account, Decimal(amount), currency)


def report_ledger() -> Ledger:
    categories = (
        Category("Expenses:Food", "Food", EPOCH),
        Category("Expenses:Food:Groceries", "Groceries", EPOCH, active=False),
        Category("Expenses:Bank-Fees", "Bank fees", EPOCH),
        Category("Income:Salary", "Salary", EPOCH),
        Category("Income:Contract", "Contract work", EPOCH),
    )
    transactions = (
        transaction(
            "income-start",
            date(2026, 1, 1),
            posting("Assets:Bank", "100"),
            posting("Income:Salary", "-100"),
            kind="income",
        ),
        transaction(
            "expense-end",
            date(2026, 1, 31),
            posting("Expenses:Food:Groceries", "30"),
            posting("Assets:Bank", "-30"),
        ),
        transaction(
            "partial-reimbursement",
            date(2026, 1, 31),
            posting("Expenses:Food:Groceries", "-10"),
            posting("Assets:Cash", "10"),
            kind="reimbursement",
        ),
        transaction(
            "excess-reimbursement",
            date(2026, 1, 31),
            posting("Expenses:Food:Groceries", "-25"),
            posting("Assets:Cash", "25"),
            kind="reimbursement",
        ),
        transaction(
            "same-currency-transfer-fee",
            date(2026, 1, 15),
            posting("Assets:Bank", "-102"),
            posting("Assets:Cash", "100"),
            posting("Expenses:Bank-Fees", "2"),
            kind="transfer",
        ),
        transaction(
            "cross-currency-transfer-and-fee",
            date(2026, 1, 20),
            posting("Assets:Bank", "-10"),
            posting("Assets:Euro", "5", "EUR"),
            posting("Expenses:Bank-Fees", "0.50", "EUR"),
            kind="transfer",
        ),
        transaction(
            "loan-principal",
            date(2026, 1, 22),
            posting("Assets:Bank", "-20"),
            posting("Liabilities:Loan", "20"),
            kind="transfer",
        ),
        transaction(
            "opening-balance",
            date(2026, 1, 1),
            posting("Assets:Cash", "50"),
            posting("Equity:Opening-Balances", "-50"),
            kind="opening",
        ),
        transaction(
            "balance-adjustment",
            date(2026, 1, 31),
            posting("Assets:Cash", "1"),
            posting("Equity:Balance-Adjustments", "-1"),
            kind="adjustment",
        ),
        transaction(
            "usd-income-one",
            date(2026, 1, 10),
            posting("Assets:USD", "0.10", "USD"),
            posting("Income:Contract", "-0.10", "USD"),
            kind="income",
        ),
        transaction(
            "usd-income-two",
            date(2026, 1, 10),
            posting("Assets:USD", "0.20", "USD"),
            posting("Income:Contract", "-0.20", "USD"),
            kind="income",
        ),
        transaction(
            "uncategorized-legacy-expense",
            date(2026, 1, 12),
            posting("Expenses:Legacy", "1", "EUR"),
            posting("Assets:Euro", "-1", "EUR"),
        ),
        transaction(
            "before-period",
            date(2025, 12, 31),
            posting("Income:Salary", "-500"),
            posting("Assets:Bank", "500"),
            kind="income",
        ),
        transaction(
            "after-period",
            date(2026, 2, 1),
            posting("Expenses:Food:Groceries", "500"),
            posting("Assets:Bank", "-500"),
        ),
    )
    return Ledger(categories=categories, transactions=transactions)


JANUARY = (date(2026, 1, 1), date(2026, 1, 31))


def category_sections(card: ft.Control) -> tuple[ft.Column, ft.Column]:
    """Expense and income sections of a currency card, however the card lays them out."""
    assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
    block = card.content.controls[-1]
    if isinstance(block, ft.ResponsiveRow):
        expenses, income = block.controls
    else:
        assert isinstance(block, ft.Column)
        expenses, divider, income = block.controls
        assert isinstance(divider, ft.Divider)
    assert isinstance(expenses, ft.Column) and isinstance(income, ft.Column)
    return expenses, income


def category(
    identifier: str,
    amounts: dict[str, str],
    children: tuple[CategoryReport, ...] = (),
) -> CategoryReport:
    return CategoryReport(
        identifier,
        identifier.rsplit(":", 1)[-1],
        tuple((currency, Decimal(value)) for currency, value in sorted(amounts.items())),
        children,
    )


def test_categories_by_amount_orders_every_level_for_the_requested_currency() -> None:
    tree = (
        category("Expenses:B", {"UAH": "10", "EUR": "90"}),
        category(
            "Expenses:A",
            {"UAH": "50", "EUR": "5"},
            (
                category("Expenses:A:Small", {"UAH": "5", "EUR": "4"}),
                category("Expenses:A:Large", {"UAH": "45", "EUR": "1"}),
            ),
        ),
        category("Expenses:Refund", {"UAH": "-3", "EUR": "7"}),
        category("Expenses:C", {"UAH": "10", "EUR": "0"}),
    )
    snapshot = repr(tree)

    uah = categories_by_amount(tree, "UAH")
    assert [item.identifier for item in uah] == [
        "Expenses:A",
        "Expenses:B",  # equal amounts follow the name
        "Expenses:C",
        "Expenses:Refund",  # a negative amount sorts last
    ]
    assert [item.identifier for item in uah[0].children] == [
        "Expenses:A:Large",
        "Expenses:A:Small",
    ]
    assert [item.identifier for item in categories_by_amount(tree, "EUR")] == [
        "Expenses:B",
        "Expenses:Refund",
        "Expenses:A",
        "Expenses:C",
    ]
    assert [item.identifier for item in categories_by_amount(tree, "EUR")[2].children] == [
        "Expenses:A:Small",
        "Expenses:A:Large",
    ]
    assert repr(tree) == snapshot
    assert categories_by_amount((), "UAH") == ()


def test_categories_by_amount_breaks_name_ties_by_identifier() -> None:
    first = replace(category("Expenses:Z", {"UAH": "1"}), name="Same")
    second = replace(category("Expenses:Y", {"UAH": "1"}), name="Same")
    other = replace(category("Expenses:X", {"UAH": "1"}), name="Another")
    ordered = categories_by_amount((first, second, other), "UAH")
    assert [item.identifier for item in ordered] == ["Expenses:X", "Expenses:Y", "Expenses:Z"]


def test_category_transactions_follow_report_postings_and_subtotals() -> None:
    ledger = report_ledger()
    ledger = replace(
        ledger,
        categories=(*ledger.categories, Category("Expenses:Foodie", "Foodie", EPOCH)),
        transactions=(
            *ledger.transactions,
            transaction(
                "multiple-postings",
                JANUARY[0],
                posting("Expenses:Food", "2"),
                posting("Expenses:Food:Groceries", "3"),
                posting("Expenses:Food:Unknown", "4"),
                posting("Expenses:Foodie", "5"),
                posting("Expenses:Food", "6", "EUR"),
            ),
        ),
    )

    def ids(currency: str, root: str, category: str | None) -> list[str]:
        return [
            item.id for item in category_transactions(ledger, *JANUARY, currency, root, category)
        ]

    assert ids("UAH", "Expenses", "Expenses:Food") == [
        "expense-end",
        "partial-reimbursement",
        "excess-reimbursement",
        "multiple-postings",
    ]
    assert ids("UAH", "Expenses", "Expenses:Food:Groceries") == [
        "expense-end",
        "partial-reimbursement",
        "excess-reimbursement",
        "multiple-postings",
    ]
    assert ids("EUR", "Expenses", "Expenses:Food") == ["multiple-postings"]
    assert ids("UAH", "Expenses", None) == ["multiple-postings"]
    assert ids("EUR", "Expenses", None) == ["uncategorized-legacy-expense"]
    assert ids("UAH", "Income", "Income:Salary") == ["income-start"]
    assert ids("USD", "Income", "Income:Salary") == []
    with pytest.raises(LedgerError):
        category_transactions(ledger, JANUARY[1], JANUARY[0], "UAH", "Income", None)
    for root, category in (
        ("Expenses", "Expenses:Food"),
        ("Expenses", "Expenses"),
        ("Expenses", None),
        ("Income", "Income"),
        ("Income", None),
    ):
        for currency in ("UAH", "EUR", "USD"):
            page = operation_page(
                ledger,
                category=category or root,
                scope=OperationScope(
                    start=JANUARY[0],
                    end=JANUARY[1],
                    currency=currency,
                    report_root=root,
                    unassigned=category is None,
                ),
            )
            assert {item.id for item in page.transactions} == set(ids(currency, root, category))


def balance_ledger() -> Ledger:
    accounts = (
        Account("Assets:Bank", "Bank", ("UAH",), EPOCH),
        Account("Assets:Cash", "Cash", ("UAH",), EPOCH),
        Account("Assets:Euro", "Euro", ("EUR",), EPOCH),
        Account("Liabilities:Loan", "Loan", ("UAH",), EPOCH),
        Account("Assets:Old", "Old", ("UAH",), EPOCH, active=False),
        Account("Assets:Closed", "Closed", ("UAH",), EPOCH, active=False),
        Account("Assets:Future", "Future", ("UAH",), date(2026, 2, 1)),
    )
    return replace(report_ledger(), accounts=accounts)


def test_account_balances_split_opening_inclusive_change_and_closing() -> None:
    result = {item.identifier: item for item in account_balances(balance_ledger(), *JANUARY)}

    assert list(result) == ["Assets:Bank", "Assets:Cash", "Assets:Euro", "Liabilities:Loan"]
    bank = result["Assets:Bank"]
    assert (bank.opening, bank.change, bank.closing) == (
        Decimal("500"),
        Decimal("-62"),
        Decimal("438"),
    )
    cash = result["Assets:Cash"]
    assert (cash.opening, cash.change, cash.closing) == (ZERO, Decimal("186"), Decimal("186"))
    euro = result["Assets:Euro"]
    assert (euro.currency, euro.change) == ("EUR", Decimal("4"))
    assert result["Liabilities:Loan"].closing == Decimal("20")


def test_account_balances_hide_idle_inactive_and_unopened_accounts() -> None:
    ledger = balance_ledger()
    ledger = replace(
        ledger,
        transactions=(
            *ledger.transactions,
            transaction(
                "old-funds",
                date(2025, 6, 1),
                posting("Assets:Old", "7"),
                posting("Equity:Opening-Balances", "-7"),
                kind="opening",
            ),
        ),
    )
    january = {item.identifier for item in account_balances(ledger, *JANUARY)}
    february = {
        item.identifier for item in account_balances(ledger, date(2026, 2, 1), date(2026, 2, 28))
    }

    assert "Assets:Closed" not in january and "Assets:Future" not in january
    assert "Assets:Old" in january
    assert "Assets:Future" in february
    with pytest.raises(LedgerError):
        account_balances(ledger, date(2026, 2, 1), date(2026, 1, 31))


def test_period_report_applies_accounting_dates_reimbursements_and_currency_rules() -> None:
    report = period_report(report_ledger(), date(2026, 1, 1), date(2026, 1, 31))

    assert [
        (item.currency, item.income, item.expenses, item.net) for item in report.currencies
    ] == [
        ("EUR", Decimal("0"), Decimal("1.50"), Decimal("-1.50")),
        ("UAH", Decimal("100"), Decimal("-3"), Decimal("103")),
        ("USD", Decimal("0.30"), Decimal("0"), Decimal("0.30")),
    ]
    assert report.unassigned_expenses == (("EUR", Decimal("1")),)
    assert report.unassigned_income == ()
    assert report.expense_categories[0].name == "Bank fees"
    assert report.expense_categories[0].amount("UAH") == Decimal("2")
    food = next(item for item in report.expense_categories if item.identifier == "Expenses:Food")
    groceries = food.children[0]
    assert food.amount("UAH") == Decimal("-5")
    assert groceries.amount("UAH") == Decimal("-5")
    assert not groceries.active
    salary = next(item for item in report.income_categories if item.identifier == "Income:Salary")
    assert salary.amount("UAH") == Decimal("100")


def test_empty_period_and_report_changes_follow_current_ledger_snapshot() -> None:
    ledger = report_ledger()
    empty = period_report(ledger, date(2030, 1, 1), date(2030, 1, 31))
    assert empty.currencies == ()
    assert empty.expense_categories == ()

    original = period_report(ledger, date(2026, 1, 1), date(2026, 1, 31))
    edited_transactions = tuple(item for item in ledger.transactions if item.id != "expense-end")
    edited = period_report(
        replace(ledger, transactions=edited_transactions),
        date(2026, 1, 1),
        date(2026, 1, 31),
    )
    assert next(item for item in original.currencies if item.currency == "UAH").expenses == -3
    assert next(item for item in edited.currencies if item.currency == "UAH").expenses == -33


def test_hierarchical_totals_include_parent_postings_without_changing_primary_totals() -> None:
    ledger = Ledger(
        categories=(
            Category("Expenses:Food", "Food", EPOCH),
            Category("Expenses:Food:Groceries", "Groceries", EPOCH),
            Category("Expenses:Food:Restaurants", "Restaurants", EPOCH),
        ),
        transactions=(
            transaction(
                "parent-direct",
                date(2026, 1, 1),
                posting("Expenses:Food", "6"),
                posting("Assets:Cash", "-6"),
            ),
            transaction(
                "child",
                date(2026, 1, 2),
                posting("Expenses:Food:Groceries", "4"),
                posting("Assets:Cash", "-4"),
            ),
        ),
    )

    report = period_report(ledger, date(2026, 1, 1), date(2026, 1, 31))
    food = report.expense_categories[0]
    assert food.amount("UAH") == Decimal("10")
    assert food.children[0].amount("UAH") == Decimal("4")
    assert report.currencies[0].expenses == Decimal("10")


def test_period_presets_cover_expected_calendar_boundaries() -> None:
    assert period_bounds("current_month", date(2026, 3, 31)) == (
        date(2026, 3, 1),
        date(2026, 3, 31),
    )
    assert period_bounds("previous_month", date(2024, 3, 5)) == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )
    assert period_bounds("current_year", date(2026, 6, 1)) == (
        date(2026, 1, 1),
        date(2026, 6, 1),
    )
    assert period_bounds("month", date(2024, 2, 1)) == (date(2024, 2, 1), date(2024, 2, 29))
    assert period_bounds("month", date(2025, 2, 1)) == (date(2025, 2, 1), date(2025, 2, 28))
    assert period_bounds("month", date(9999, 12, 1)) == (date(9999, 12, 1), date.max)
    with pytest.raises(LedgerError, match="report_date_range"):
        period_bounds("unknown", date(2026, 1, 1))
    with pytest.raises(LedgerError, match="report_date_range"):
        period_report(Ledger(), date(2026, 2, 1), date(2026, 1, 31))


def test_decimal_totals_remain_exact() -> None:
    ledger = Ledger(
        categories=(Category("Income:Sales", "Sales", EPOCH),),
        transactions=tuple(
            transaction(
                f"income-{index}",
                date(2026, 1, 1),
                posting("Income:Sales", "-0.10"),
                posting("Assets:Cash", "0.10"),
                kind="income",
            )
            for index in range(3)
        ),
    )

    report = period_report(ledger, date(2026, 1, 1), date(2026, 1, 1))
    assert report.currencies[0].income == Decimal("0.30")
    assert report.income_categories[0].amount("UAH") == Decimal("0.30")


def test_reports_navigation_and_custom_range_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        journal = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: date(2026, 3, 1),
        )
        await journal.load()
        view = FinanceView()
        page = MagicMock(spec=ft.Page)
        page.width = 390
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view.journal = journal
        view.current_screen = "reports"
        view._refresh()

        assert view._selected_index() == 3
        assert len(view.bottom_buttons) == 4
        assert view.report_period.value == "current_month"
        empty_state = view.report_summary.controls[0]
        assert isinstance(empty_state, ft.Text)
        assert empty_state.value == view.tr("report_empty_period")

        view.report_period.value = "custom"
        view.report_start.occurred.value = date_input(date(2026, 2, 2), view.language)
        view.report_end.occurred.value = date_input(date(2026, 2, 1), view.language)
        view._report_date_changed(MagicMock())
        assert view.report_error.visible
        assert view.report_error.value == view.tr("report_date_range")
        assert view.report_summary.controls == []

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "month,offset,expected",
    [
        (date(2026, 1, 31), -1, date(2025, 12, 1)),
        (date(2025, 12, 31), 1, date(2026, 1, 1)),
        (date(2024, 3, 31), -1, date(2024, 2, 1)),
        (date(2024, 2, 29), 1, date(2024, 3, 1)),
    ],
)
def test_month_navigation_uses_calendar_months(month: date, offset: int, expected: date) -> None:
    assert shift_month(month, offset) == expected


@pytest.mark.parametrize("month,offset", [(date.min, -1), (date.max, 1)])
def test_month_navigation_rejects_out_of_range_dates(month: date, offset: int) -> None:
    with pytest.raises(LedgerError, match="report_date_range"):
        shift_month(month, offset)


@pytest.mark.parametrize("width", [390, 1366])
@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_overview_month_arrows_presets_and_refresh_preserve_selected_month(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int, language: str
) -> None:
    async def scenario() -> None:
        today = [date(2024, 3, 5)]
        monkeypatch.setattr(FinanceView, "_today", lambda _: today[0])
        page = MagicMock(spec=ft.Page)
        page.width = width
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view = FinanceView()
        view.language = language
        view.startup_complete = True
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: today[0])
        await journal.load()
        view.journal = journal
        view._navigate("reports")

        previous, month_heading, following = view.report_month_navigation.controls
        assert previous is view.report_previous and following is view.report_next
        assert isinstance(month_heading, ft.Row)
        calendar, label = month_heading.controls
        assert isinstance(label, ft.Text)
        assert isinstance(calendar, ft.Icon) and calendar.icon == ft.Icons.CALENDAR_TODAY
        assert calendar.size == 16 and label is view.report_month_label
        assert month_heading.alignment == ft.MainAxisAlignment.CENTER
        assert label.size == 16 and label.weight == ft.FontWeight.W_500
        assert label.color == calendar.color == ft.Colors.PRIMARY
        budget_period = view.budgets.controls[1]
        assert isinstance(budget_period, ft.Column) and budget_period.spacing == 0
        budget_month, budget_actions = budget_period.controls
        assert isinstance(budget_month, ft.Row) and isinstance(budget_actions, ft.Row)
        assert budget_month.controls == [
            view.budgets.previous,
            view.budgets.period,
            view.budgets.next,
        ]
        assert view.budgets.current in budget_actions.controls
        filter_anchor = budget_actions.controls[-1]
        assert isinstance(filter_anchor, ft.Container)
        assert filter_anchor.content is view.budgets.filter_toggle
        assert filter_anchor.alignment == ft.Alignment.CENTER_RIGHT
        for arrow in (previous, following, view.budgets.previous, view.budgets.next):
            assert isinstance(arrow, ft.IconButton)
            assert arrow.icon_size == 20
            assert arrow.size_constraints == ft.BoxConstraints(min_width=48, min_height=48)
        assert isinstance(view.budgets.period.style, ft.ButtonStyle)
        assert view.budgets.period.style.text_style == ft.TextStyle(size=16, weight=label.weight)
        assert view.report_month_navigation.visible
        assert view.report_month_label.value == f"{view.tr('date_month_03')} 2024"
        assert view.report_previous.tooltip == view.tr("budget_previous")
        assert view.report_next.tooltip == view.tr("budget_next")
        assert view._report_dates() == (date(2024, 3, 1), today[0])

        view._report_previous_month(MagicMock())
        assert view.report_period.value == "month"
        assert view._report_dates() == (date(2024, 2, 1), date(2024, 2, 29))
        view._report_next_month(MagicMock())
        assert view._report_dates() == (date(2024, 3, 1), today[0])
        view._report_next_month(MagicMock())
        assert view._report_dates() == (date(2024, 4, 1), date(2024, 4, 30))
        assert any(
            option.key == "month" and option.text == f"{view.tr('date_month_04')} 2024"
            for option in view.report_period.options
        )
        cached = view._report_data
        view._refresh()
        assert view._report_data is cached
        view._navigate("home")
        view._navigate("reports")
        assert view.report_month == date(2024, 4, 1)
        view.language = "uk" if language != "uk" else "en"
        view._refresh_labels()
        view._render_reports()
        assert view.report_month_label.value == f"{view.tr('date_month_04')} 2024"
        assert view._report_dates() == (date(2024, 4, 1), date(2024, 4, 30))

        today[0] = date(2024, 5, 1)
        view._refresh()
        assert view._report_dates() == (date(2024, 4, 1), date(2024, 4, 30))
        journal.ledger = replace(journal.ledger, transactions=())
        view._refresh()
        assert view._report_data is not cached
        assert view.report_month == date(2024, 4, 1)

        view.report_period.value = "current_year"
        view._report_period_changed(MagicMock())
        assert not view.report_month_navigation.visible
        assert view._report_dates() == (date(2024, 1, 1), today[0])
        view._report_previous_month(MagicMock())
        assert view.report_period.value == "current_year"

        view.report_period.value = "custom"
        view.report_start.occurred.value = "10/"
        view._report_period_changed(MagicMock())
        assert not view.report_month_navigation.visible
        assert view.report_range.visible and view.report_error.visible
        view.report_period.value = "month"
        view._report_period_changed(MagicMock())
        assert view.report_month_navigation.visible and not view.report_range.visible
        assert not view.report_error.visible
        assert view.report_start.occurred.value == "10/"
        assert view._report_dates() == (date(2024, 4, 1), date(2024, 4, 30))

        view.report_period.value = "previous_month"
        view._report_period_changed(MagicMock())
        assert view._report_dates() == (date(2024, 4, 1), date(2024, 4, 30))
        view._report_previous_month(MagicMock())
        assert view._report_dates() == (date(2024, 3, 1), date(2024, 3, 31))
        view.report_period.value = "current_month"
        view._report_period_changed(MagicMock())
        assert view._report_dates() == (date(2024, 5, 1), today[0])

    asyncio.run(scenario())


@pytest.mark.parametrize("month,offset", [(date.min, -1), (date(9999, 12, 1), 1)])
def test_overview_month_boundary_errors_preserve_period_and_show_warning(
    monkeypatch: pytest.MonkeyPatch, month: date, offset: int
) -> None:
    page = MagicMock(spec=ft.Page)
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.report_month = month
    view.report_period.value = "month"
    view._render_reports()
    assert view.report_previous.disabled == (offset == -1)
    assert view.report_next.disabled == (offset == 1)
    assert (
        view.report_month_label.value == f"{view.tr(f'date_month_{month.month:02}')} {month.year}"
    )
    unavailable = view.report_summary.controls[0]
    assert isinstance(unavailable, ft.Text)
    assert unavailable.value == view.tr("report_unavailable")
    view._report_step_month(offset)
    assert view.report_month == month and view.report_period.value == "month"
    assert view.report_error.visible and view.report_error.value == view.tr("report_date_range")
    page.update.assert_called()


def test_overview_month_navigation_updates_inclusive_ledger_totals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(FinanceView, "_today", lambda _: date(2026, 1, 31))
        page = MagicMock(spec=ft.Page)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view = FinanceView()
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 1, 31))
        await journal.load()
        journal.ledger = report_ledger()
        view.journal = journal
        view._render_reports()
        january = view._report_data
        assert january is not None and january.currencies[1].expenses == Decimal("-3")
        view._report_next_month(MagicMock())
        february = view._report_data
        assert february is not None and february.currencies[0].expenses == Decimal("500")
        assert view._report_range == (date(2026, 2, 1), date(2026, 2, 28))
        view._report_previous_month(MagicMock())
        assert view._report_data == january
        view._report_previous_month(MagicMock())
        december = view._report_data
        assert december is not None and december.currencies[0].income == Decimal("500")
        assert view._report_range == (date(2025, 12, 1), date(2025, 12, 31))

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [390, 1366])
def test_report_category_tree_is_compact_borderless_and_has_no_root_indent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.width = width
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(FinanceView, "_today", lambda _: date(2026, 1, 31))
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        journal.ledger = report_ledger()
        view = FinanceView()
        view.journal = journal
        view._render_reports()
        card = view.report_summary.controls[1]
        assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
        assert card.theme is not None
        assert card.theme.list_tile_theme == ft.ListTileTheme(
            horizontal_spacing=12,
            min_leading_width=16,
            min_vertical_padding=0,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        assert card.theme.icon_theme == ft.IconTheme(size=16)
        expenses, _ = category_sections(card)
        assert expenses.spacing == 0
        heading, bank_fees, food = expenses.controls
        assert isinstance(heading, ft.Text)
        assert isinstance(bank_fees, ft.ListTile) and bank_fees.content_padding == 0
        assert isinstance(food, ft.ExpansionTile)
        assert food.affinity == ft.TileAffinity.LEADING
        assert food.dense and food.min_tile_height == 40
        assert food.tile_padding == 0
        assert food.controls_padding == ft.Padding.only(left=16)
        assert food.shape == food.collapsed_shape == ft.RoundedRectangleBorder()
        assert bank_fees.min_height == food.min_tile_height == 40
        assert bank_fees.min_vertical_padding == 0
        assert food.controls and isinstance(food.controls[0], ft.ListTile)
        groceries = food.controls[0]
        assert groceries.content_padding == 0 and groceries.min_height == 40
        assert isinstance(groceries.title, ft.Row)
        inactive = groceries.title.controls[0]
        assert isinstance(inactive, ft.Column)
        assert isinstance(inactive.controls[1], ft.Text)
        assert inactive.controls[1].value == view.tr("crud_inactive_label")

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [390, 1366])
def test_report_category_buttons_open_scoped_operations_and_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        # This reference book includes undeclared legacy postings for Uncategorized coverage.
        monkeypatch.setattr(
            Ledger,
            "balances",
            lambda self, **kwargs: {
                account.id: {code: ZERO for code in account.currencies} for account in self.accounts
            },
        )
        page = MagicMock(spec=ft.Page)
        page.width = width
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(FinanceView, "_today", lambda _: JANUARY[1])
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        journal.ledger = balance_ledger()
        view = FinanceView()
        view.journal = journal
        view._navigate("reports")
        view._render_reports()
        original_period = view.report_period.value
        original_month = view.report_month

        def category_button(
            currency_index: int, section_index: int, row_index: int
        ) -> ft.IconButton:
            card = view.report_summary.controls[currency_index]
            section = category_sections(card)[section_index]
            row = section.controls[row_index]
            assert isinstance(row, (ft.ListTile, ft.ExpansionTile))
            assert isinstance(row.title, ft.Row)
            button = row.title.controls[-1]
            assert isinstance(button, ft.IconButton) and button.on_click is not None
            return button

        food = category_button(1, 0, 2)
        assert food.tooltip == f"{view.tr('show_operations')}: Food"
        cast(Callable[[object], None], food.on_click)(MagicMock())
        assert view.current_screen == "transactions"
        page.show_dialog.assert_not_called()
        assert view.operations.scope.start == JANUARY[0]
        assert view.operations.scope.end == JANUARY[1]
        assert view.operations.scope.currency == "UAH"
        assert view.operations_category.value == "Expenses:Food"
        assert not view.operations_account.value
        expected = sorted(
            category_transactions(journal.ledger, *JANUARY, "UAH", "Expenses", "Expenses:Food"),
            key=view._transaction_sort_key,
            reverse=True,
        )
        assert {item.id for item in expected} == {
            "expense-end",
            "partial-reimbursement",
            "excess-reimbursement",
        }
        assert list(view.operations.page.transactions) == expected
        assert view.operations.reset in view.operations.chips.controls
        assert view.operations.chips.visible and view.operations.reset.visible
        assert view.operations_filter_toggle in view.header_actions.controls
        search = view.operations.search
        search.value = "PARTIAL"
        cast(Callable[[object], None], search.on_change)(MagicMock())
        assert [item.id for item in view.operations.page.transactions] == ["partial-reimbursement"]
        search.value = "NO MATCH"
        cast(Callable[[object], None], search.on_change)(MagicMock())
        assert not view.operations.page.transactions
        view._back()
        assert view.current_screen == "reports"
        assert view.report_period.value == original_period
        assert view.report_month == original_month

        uncategorized = category_button(0, 0, 2)
        cast(Callable[[object], None], uncategorized.on_click)(MagicMock())
        assert view.current_screen == "transactions"
        assert view.operations.scope.unassigned
        assert view.operations.scope.query == ""
        assert [item.id for item in view.operations.page.transactions] == [
            "uncategorized-legacy-expense"
        ]
        view._back()
        salary = category_button(1, 1, 1)
        cast(Callable[[object], None], salary.on_click)(MagicMock())
        assert not view.operations.scope.unassigned
        assert [item.id for item in view.operations.page.transactions] == ["income-start"]

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [390, 800, 1366])
@pytest.mark.parametrize("state", ["unavailable", "empty", "populated"])
def test_reports_keep_scroll_clearance_for_floating_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    state: str,
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page)
        page.width = width
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(FinanceView, "_today", lambda _: date(2026, 1, 31))
        view = FinanceView()
        view.startup_complete = True
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: date(2026, 1, 31))
        if state != "unavailable":
            await journal.load()
        if state == "populated":
            await journal.create_account("Cash", "Cash", "UAH", "100", opened=EPOCH)
            await journal.create_category("Food", "Food", opened=EPOCH)
            await journal.add_expense("Assets:Cash", "Expenses:Food", "10", "", "2026-01-15")
        view.journal = journal
        view._refresh()
        for screen in ("reports", "home", "reports"):
            view._navigate(screen)
            if screen != "reports":
                continue
            assert view.screen_host.content is view.reports_screen
            assert view.report_overview.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
            period_row = next(
                control
                for control in view.report_overview.controls
                if isinstance(control, ft.Row)
                and [field_of(c) for c in control.controls] == [view.report_period]
            )
            assert period_row.width is None and not period_row.wrap
            assert view.report_period.expand is True and view.report_period.width is None
            assert view.report_summary.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
            assert view.report_summary.width is None
            if state == "populated":
                assert all(
                    isinstance(card, ft.Container) and card.width is None
                    for card in view.report_summary.controls
                )
            listing = view.report_overview.controls[-1]
            assert isinstance(listing, ft.Container)
            assert listing.content is view.report_balances
            assert listing.padding == (ft.Padding.only(bottom=96) if width >= 600 else None)
            assert view.body.scroll == ft.ScrollMode.AUTO
            assert page.floating_action_button is (view.fab if width >= 600 else None)
            assert view.fab.disabled == (state == "unavailable")
            assert isinstance(view.report_summary.controls[0], ft.Container) == (
                state == "populated"
            )

    asyncio.run(scenario())


async def reports_view(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    ledger: Ledger | None = None,
) -> FinanceView:
    # The reference books include undeclared legacy postings, as in the drill-down test.
    monkeypatch.setattr(
        Ledger,
        "balances",
        lambda self, **kwargs: {
            account.id: {code: ZERO for code in account.currencies} for account in self.accounts
        },
    )
    page = MagicMock(spec=ft.Page)
    page.width = width
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    monkeypatch.setattr(FinanceView, "_today", lambda _: JANUARY[1])
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
    await journal.load()
    journal.ledger = ledger or balance_ledger()
    view = FinanceView()
    view.language = "en"
    view.startup_complete = True
    view.journal = journal
    view._apply_layout(width)
    view._navigate("reports")
    view._render_reports()
    return view


@pytest.mark.parametrize(
    ("width", "two_columns"), [(390, False), (800, False), (1100, False), (1366, True)]
)
def test_report_cards_put_categories_side_by_side_only_when_wide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int, two_columns: bool
) -> None:
    async def scenario() -> None:
        view = await reports_view(tmp_path, monkeypatch, width)
        assert (view.body.width or 0) >= REPORT_TWO_COLUMN_MIN_WIDTH if two_columns else True
        # One card per currency, holding the figures and both category lists.
        assert [isinstance(card, ft.Container) for card in view.report_summary.controls] == [
            True
        ] * 3
        for card in view.report_summary.controls:
            assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
            title, metrics, divider, block = card.content.controls
            assert isinstance(title, ft.Text) and isinstance(metrics, ft.Row)
            assert isinstance(divider, ft.Divider)
            if two_columns:
                assert isinstance(block, ft.ResponsiveRow)
                assert [item.col for item in block.controls] == [6, 6]
                assert block.vertical_alignment == ft.CrossAxisAlignment.START
            else:
                assert isinstance(block, ft.Column)
                assert isinstance(block.controls[1], ft.Divider)
        _, balances = view.report_balances.controls
        assert isinstance(balances, ft.ResponsiveRow)
        assert [card.col for card in balances.controls] == [6 if two_columns else 12] * len(
            balances.controls
        )

    asyncio.run(scenario())


def first_block(view: FinanceView) -> ft.Control:
    card = view.report_summary.controls[0]
    assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
    return card.content.controls[-1]


def test_report_layout_follows_resizing_without_needless_rebuilds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view = await reports_view(tmp_path, monkeypatch, 1366)
        renders = 0
        original = view._render_reports

        def counted() -> None:
            nonlocal renders
            renders += 1
            original()

        monkeypatch.setattr(view, "_render_reports", counted)
        block = first_block(view)
        assert isinstance(block, ft.ResponsiveRow)

        view._apply_layout(1300)
        assert renders == 0 and first_block(view) is block

        view._apply_layout(1100)
        assert renders == 1
        assert isinstance(first_block(view), ft.Column)
        view._apply_layout(900)
        assert renders == 1

        view._apply_layout(1366)
        assert renders == 2
        assert isinstance(
            first_block(view),
            ft.ResponsiveRow,
        )

        # Other screens are not rebuilt by a resize; opening Reports renders it again.
        view.current_screen = "home"
        view._apply_layout(500)
        assert renders == 2

    asyncio.run(scenario())


def test_report_categories_are_listed_largest_first_with_uncategorized_last(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        ledger = Ledger(
            categories=(
                Category("Expenses:Aaa", "Aaa", EPOCH),
                Category("Expenses:Big", "Big", EPOCH),
                Category("Expenses:Big:Low", "Low", EPOCH),
                Category("Expenses:Big:High", "High", EPOCH),
                Category("Expenses:Mid", "Mid", EPOCH),
            ),
            transactions=(
                transaction(
                    "a",
                    JANUARY[0],
                    posting("Expenses:Aaa", "5"),
                    posting("Expenses:Mid", "50"),
                    posting("Expenses:Big:Low", "10"),
                    posting("Expenses:Big:High", "70"),
                    posting("Expenses:Legacy", "900"),
                    posting("Assets:Bank", "-1035"),
                ),
            ),
        )
        view = await reports_view(tmp_path, monkeypatch, 390, ledger)
        expenses, _ = category_sections(view.report_summary.controls[0])

        def names(section: ft.Column) -> list[str]:
            rows = [
                row for row in section.controls if isinstance(row, (ft.ListTile, ft.ExpansionTile))
            ]
            return [
                next(
                    text.value
                    for text in walk_texts(row.title)
                    if text.value and text.value[0].isalpha()
                )
                for row in rows
            ]

        assert names(expenses) == ["Big", "Mid", "Aaa", view.tr("report_uncategorized")]
        big = expenses.controls[1]
        assert isinstance(big, ft.ExpansionTile)
        assert names(ft.Column(big.controls or [])) == ["High", "Low"]

    asyncio.run(scenario())


def walk_texts(control: object) -> list[ft.Text]:
    found: list[ft.Text] = []
    if isinstance(control, ft.Text):
        found.append(control)
    for attribute in ("controls", "content", "title"):
        child = getattr(control, attribute, None)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(walk_texts(item))
    return found


def test_net_result_shows_its_sign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        ledger = Ledger(
            categories=(
                Category("Expenses:Food", "Food", EPOCH),
                Category("Income:Salary", "Salary", EPOCH),
            ),
            transactions=(
                transaction(
                    "profit",
                    JANUARY[0],
                    posting("Assets:Bank", "100"),
                    posting("Income:Salary", "-100"),
                    posting("Expenses:Food", "40"),
                    posting("Assets:Bank", "-40"),
                    kind="income",
                ),
                transaction(
                    "loss",
                    JANUARY[0],
                    posting("Assets:Bank", "-30", "EUR"),
                    posting("Expenses:Food", "30", "EUR"),
                ),
                transaction(
                    "even",
                    JANUARY[0],
                    posting("Assets:Bank", "10", "USD"),
                    posting("Income:Salary", "-10", "USD"),
                    posting("Expenses:Food", "10", "USD"),
                    posting("Assets:Bank", "-10", "USD"),
                    kind="income",
                ),
            ),
        )
        view = await reports_view(tmp_path, monkeypatch, 390, ledger)

        def net(card: ft.Control) -> str | None:
            assert isinstance(card, ft.Container) and isinstance(card.content, ft.Column)
            metrics = card.content.controls[1]
            assert isinstance(metrics, ft.Row)
            income, expenses, result = metrics.controls
            for metric in (income, expenses):
                assert isinstance(metric, ft.Container) and isinstance(metric.content, ft.Column)
                text = metric.content.controls[1]
                assert isinstance(text, ft.Text) and text.value
                assert text.value[0] not in "+"
            assert isinstance(result, ft.Container) and isinstance(result.content, ft.Column)
            text = result.content.controls[1]
            assert isinstance(text, ft.Text)
            return text.value

        eur, uah, usd = view.report_summary.controls
        assert net(uah) == "+60.00 UAH"
        assert net(eur) == "−30.00 EUR"
        assert net(usd) == "0.00 USD"

    asyncio.run(scenario())


def test_account_balances_carry_closing_dates_and_leave_out_idle_closed_accounts() -> None:
    ledger = balance_ledger()
    closed = date(2025, 12, 31)
    ledger = replace(
        ledger,
        accounts=(
            *ledger.accounts,
            Account("Assets:Gone", "Gone", ("UAH",), EPOCH, closed=closed),
            Account("Assets:Kept", "Kept", ("UAH",), EPOCH, closed=closed),
            Account("Assets:Recent", "Recent", ("UAH",), EPOCH, closed=date(2026, 1, 10)),
        ),
        transactions=(
            *ledger.transactions,
            transaction(
                "kept-funds",
                date(2025, 6, 1),
                posting("Assets:Kept", "7"),
                posting("Equity:Opening-Balances", "-7"),
                kind="opening",
            ),
        ),
    )

    january = {item.identifier: item for item in account_balances(ledger, *JANUARY)}

    # Closed before the period with nothing in it: left out. Money left on it keeps it in.
    assert "Assets:Gone" not in january
    assert january["Assets:Kept"].closed == closed
    assert january["Assets:Kept"].closing == Decimal("7")
    # Closed during the period: still shown.
    assert january["Assets:Recent"].closed == date(2026, 1, 10)
    assert january["Assets:Bank"].closed is None


def test_category_reports_carry_closing_dates() -> None:
    ledger = report_ledger()
    ledger = replace(
        ledger,
        categories=tuple(
            replace(c, closed=date(2026, 6, 1)) if c.id == "Expenses:Food" else c
            for c in ledger.categories
        ),
    )

    report = period_report(ledger, *JANUARY)

    expenses = report.expense_categories
    food = next(item for item in expenses if item.identifier == "Expenses:Food")
    assert food.closed == date(2026, 6, 1)
    assert all(item.closed is None for item in expenses if item.identifier != "Expenses:Food")


def test_report_rows_show_closed_instead_of_inactive() -> None:
    view = FinanceView()
    closed = date(2026, 3, 1)
    section = view._report_category_section(
        "report_expense_categories",
        (
            CategoryReport(
                "Expenses:Gone", "Gone", (("EUR", Decimal("5")),), active=False, closed=closed
            ),
        ),
        (),
        "EUR",
        Decimal("5"),
    )

    values = [item.value for item in walk_texts(section)]

    assert view.tr("closed_label", date=format_date(closed, view.language)) in values
    assert view.tr("crud_inactive_label") not in values


def test_account_balances_list_an_account_once_for_each_currency_it_holds() -> None:
    ledger = replace(
        report_ledger(),
        accounts=(
            Account("Assets:Wallet", "Wallet", ("EUR", "USD"), EPOCH),
            Account("Assets:Any", "Any", (), EPOCH),
        ),
        transactions=(
            transaction(
                "wallet-eur",
                date(2026, 1, 5),
                posting("Assets:Wallet", "10", "EUR"),
                posting("Equity:Opening-Balances", "-10", "EUR"),
                kind="opening",
            ),
            transaction(
                "any-chf",
                date(2026, 1, 6),
                posting("Assets:Any", "4", "CHF"),
                posting("Equity:Opening-Balances", "-4", "CHF"),
                kind="opening",
            ),
        ),
    )

    rows = [
        (item.identifier, item.currency, item.change) for item in account_balances(ledger, *JANUARY)
    ]

    # Never added together; a declared currency with nothing posted still has its row.
    assert rows == [
        ("Assets:Any", "CHF", Decimal("4")),
        ("Assets:Wallet", "EUR", Decimal("10")),
        ("Assets:Wallet", "USD", ZERO),
    ]


def test_account_balances_leave_out_an_account_with_no_currency_and_no_postings() -> None:
    ledger = replace(report_ledger(), accounts=(Account("Assets:Any", "Any", (), EPOCH),))

    assert account_balances(ledger, *JANUARY) == ()


def test_an_inactive_account_keeps_only_the_currencies_that_moved() -> None:
    ledger = replace(
        report_ledger(),
        accounts=(Account("Assets:Old", "Old", ("EUR", "USD"), EPOCH, active=False),),
        transactions=(
            transaction(
                "old-usd",
                date(2026, 1, 5),
                posting("Assets:Old", "3", "USD"),
                posting("Equity:Opening-Balances", "-3", "USD"),
                kind="opening",
            ),
        ),
    )

    assert [item.currency for item in account_balances(ledger, *JANUARY)] == ["USD"]
