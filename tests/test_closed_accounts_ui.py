"""Closed accounts and categories (a Beancount `close`) in the screens. Synthetic data only."""

import asyncio
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from form_controls import dropdown_field, transaction_form

from app.domain.ledger import Account, Category, Transaction
from app.domain.reporting import AccountBalance
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.preferences import DesktopPreferences
from app.journal import FILENAME, Journal
from app.localization import format_date
from app.ui.finance import FinanceView
from app.ui.layout import HoverRow

CLOSED = date(2001, 1, 1)
SOURCE = """option "operating_currency" "USD"
option "operating_currency" "EUR"
2000-01-01 open Assets:Cash USD
  name: "Cash"
2000-01-01 open Assets:Spent USD
  name: "Spent"
2000-01-01 open Assets:Held USD
  name: "Held"
2000-01-01 open Assets:Euro EUR
  name: "Euro"
2000-01-01 open Expenses:Food
2000-01-01 open Expenses:Gone
2000-01-01 open Income:Salary
2000-01-02 * "Pay" "Salary"
  Assets:Cash 20 USD
  Income:Salary -20 USD
2000-01-03 * "Pay" "Held money"
  Assets:Held 7 USD
  Income:Salary -7 USD
2000-01-03 * "Pay" "Spent money"
  Assets:Spent 2 USD
  Income:Salary -2 USD
2000-01-04 * "Shop" "Old purchase"
  Expenses:Food 2 USD
  Assets:Spent -2 USD
2000-01-05 * "Shop" "Gone purchase"
  Expenses:Gone 1 USD
  Assets:Cash -1 USD
"""
CLOSED_ACCOUNTS = {"Assets:Spent", "Assets:Held", "Assets:Euro"}


async def setup(
    path: Path, monkeypatch: pytest.MonkeyPatch, width: int = 1366
) -> tuple[FinanceView, MagicMock, Journal]:
    (path / FILENAME).write_text(SOURCE, newline="")
    journal = Journal(DesktopFolder(str(path), FILENAME))
    await journal.load()
    # The journal is read by the established reader, which refuses `close`: the closing days
    # are given to the ledger directly.
    journal.ledger = replace(
        journal.ledger,
        accounts=tuple(
            replace(a, closed=CLOSED) if a.id in CLOSED_ACCOUNTS else a
            for a in journal.ledger.accounts
        ),
        categories=tuple(
            replace(c, closed=CLOSED) if c.id == "Expenses:Gone" else c
            for c in journal.ledger.categories
        ),
    )
    page = MagicMock(spec=ft.Page)
    page.width = width
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal = journal
    view.preferences = DesktopPreferences(path / "preferences.json")
    await view._load_shared_defaults(reset=("account", "commission"))
    view._refresh()
    return view, page, journal


def texts(control: object) -> list[str]:
    found: list[str] = []
    if isinstance(control, ft.Text):
        found.append(control.value or "")
    for attribute in ("controls", "content", "title"):
        child = getattr(control, attribute, None)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(texts(item))
    return found


def closed_text(view: FinanceView) -> str:
    return view.tr("closed_label", date=format_date(CLOSED, view.language))


def account(journal: Journal, identifier: str) -> Account:
    return next(a for a in journal.ledger.accounts if a.id == identifier)


def transaction(journal: Journal, narration: str) -> Transaction:
    return next(t for t in journal.ledger.transactions if t.narration == narration)


@pytest.mark.parametrize("width", [390, 1366])
def test_home_leaves_out_an_empty_closed_account_and_marks_one_with_money(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        view, _, _ = await setup(tmp_path, monkeypatch, width)
        shown = [text for group in view.home_balances.controls for text in texts(group)]

        # Closed with nothing left: left out, and the euro group with it.
        assert "Spent" not in shown and "Euro" not in shown
        assert not any("EUR" in text for text in shown)
        # Closed with money left: kept, with the caption. Open accounts have none.
        assert "Held" in shown and "Cash" in shown
        assert shown.count(closed_text(view)) == 1
        assert shown.index(closed_text(view)) == shown.index("Held") + 1

    asyncio.run(scenario())


def test_home_shows_nothing_but_the_empty_message_when_every_account_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch)
        journal.ledger = replace(
            journal.ledger,
            accounts=(account(journal, "Assets:Spent"),),
            transactions=(),
        )
        view._refresh()

        assert [text for item in view.home_balances.controls for text in texts(item)] == [
            view.tr("home_no_accounts")
        ]

    asyncio.run(scenario())


def test_the_accounts_screen_marks_every_closed_account_instead_of_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch)
        # Closing is separate from Active, and wins over it in the label.
        journal.ledger = replace(
            journal.ledger,
            accounts=tuple(
                replace(a, active=False) if a.id == "Assets:Held" else a
                for a in journal.ledger.accounts
            ),
        )
        view._refresh()
        rows = [
            row
            for group in view.account_list.controls
            for row in group.content.controls[1].controls  # type: ignore[attr-defined]
            if isinstance(row, HoverRow)
        ]

        by_name = {texts(row)[0]: texts(row) for row in rows}
        assert set(by_name) == {"Cash", "Spent", "Held", "Euro"}
        for name in ("Spent", "Held", "Euro"):
            assert closed_text(view) in by_name[name], name
            assert view.tr("crud_inactive_label") not in by_name[name], name
        assert closed_text(view) not in by_name["Cash"]

    asyncio.run(scenario())


def test_the_category_tree_marks_a_closed_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch)
        expenses, _ = view._category_tree(journal.ledger.categories)

        shown = texts(expenses)

        assert shown.index(closed_text(view)) == shown.index("Gone") + 1
        assert shown.count(closed_text(view)) == 1

    asyncio.run(scenario())


def option_keys(control: ft.Control) -> set[str]:
    field = dropdown_field(control)
    assert isinstance(field, ft.Dropdown)
    return {option.key for option in field.options if option.key}


def test_new_transaction_forms_do_not_offer_closed_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        view._new_transaction(MagicMock())
        form = transaction_form(page.show_dialog.call_args.args[0])

        assert option_keys(form.account) == {"Assets:Cash"}
        assert option_keys(form.category) == {"Expenses:Food"}

    asyncio.run(scenario())


def test_editing_a_transaction_keeps_the_closed_items_it_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)

        view._transaction_dialog(journal, transaction(journal, "Old purchase"))
        form = transaction_form(page.show_dialog.call_args.args[0])
        assert form.account.value == "Assets:Spent"
        assert option_keys(form.account) == {"Assets:Cash", "Assets:Spent"}

        view._transaction_dialog(journal, transaction(journal, "Gone purchase"))
        form = transaction_form(page.show_dialog.call_args.args[0])
        assert form.category.value == "Expenses:Gone" or "Expenses:Gone" in option_keys(
            form.category
        )
        assert option_keys(form.category) == {"Expenses:Food", "Expenses:Gone"}

    asyncio.run(scenario())


def test_a_closed_default_account_is_unavailable_and_not_preselected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        view.default_account_id = "Assets:Held"
        view.default_account_journal = None
        view._refresh()

        assert view.default_account_notice.visible
        assert [o.key for o in view.default_account.options if o.key] == [
            "Assets:Cash",
            "Assets:Held",
        ]
        assert (view.default_account.options[-1].text or "").endswith("(unavailable)")
        view._new_transaction(MagicMock())
        assert transaction_form(page.show_dialog.call_args.args[0]).account.value is None

        view.default_account.value = "Assets:Spent"
        await view._save_default_account(MagicMock())
        assert view.error_message is not None

    asyncio.run(scenario())


def test_the_edit_dialog_of_a_closed_item_says_so_and_keeps_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        for kind, identifier in (("account", "Assets:Spent"), ("category", "Expenses:Gone")):
            view._edit_entity(MagicMock(control=ft.IconButton(data=(kind, identifier))))
            dialog = page.show_dialog.call_args.args[0]
            assert isinstance(dialog.content, ft.Column)
            controls = dialog.content.controls

            assert closed_text(view) in texts(dialog.content)
            assert any(isinstance(c, ft.Checkbox) and c.value for c in controls)
            code = next(c for c in controls if isinstance(c, ft.Text) and c.value == identifier)
            assert controls.index(code) + 1 == next(
                i
                for i, c in enumerate(controls)
                if isinstance(c, ft.Text) and c.value == closed_text(view)
            )
            view._dismiss(MagicMock())

        view._edit_entity(MagicMock(control=ft.IconButton(data=("account", "Assets:Cash"))))
        assert closed_text(view) not in texts(page.show_dialog.call_args.args[0].content)

    asyncio.run(scenario())


def test_a_category_that_was_never_closed_has_no_closing_state() -> None:
    assert Category("Expenses:Food", "Food", date(2000, 1, 1)).closed is None


def test_report_balance_cards_mark_a_closed_account_and_only_that_one() -> None:
    view = FinanceView()
    balances = (
        AccountBalance("Assets:Cash", "Cash", "USD", Decimal("1"), Decimal("0")),
        AccountBalance("Assets:Held", "Held", "USD", Decimal("7"), Decimal("0"), CLOSED),
    )

    shown = texts(ft.Column(view._report_balance_cards(balances, ("USD",), False)))

    assert shown.count(closed_text(view)) == 1
    assert shown.index(closed_text(view)) == shown.index("Held") + 1
