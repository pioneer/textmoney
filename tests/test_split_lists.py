"""Lists show which categories a split payment covers, and a category filter its own part."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest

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
from app.ui.operation_summary import (
    STACK_TILE_SIZE,
    STACK_TINTS,
    amount_text,
    operation_row,
    stack_tiles,
)
from app.ui.theme import dark_theme, light_theme

OPENED = date(2000, 1, 1)
CATEGORIES = ("Food", "Home", "Fun", "Misc")


def purchase(identifier: str, *lines: tuple[str, str], fee: str | None = None) -> Transaction:
    postings = [Posting(account, Decimal(amount), "EUR") for account, amount in lines]
    if fee is not None:
        postings.append(Posting(BANK_FEES, Decimal(fee), "EUR"))
    paid = sum((post.amount for post in postings), Decimal(0))
    return Transaction(
        identifier,
        date(2026, 3, 4),
        "2026-03-04T12:00:00+00:00",
        "",
        f"Synthetic {identifier}",
        (Posting("Assets:Card", -paid, "EUR"), *postings),
        "expense",
    )


SPLIT = purchase("split", ("Expenses:Food", "300"), ("Expenses:Home", "200"), fee="2")
SINGLE = purchase("single", ("Expenses:Food", "40"), fee="1")
THREE_PLUS = purchase(
    "wide",
    ("Expenses:Food", "10"),
    ("Expenses:Home", "20"),
    ("Expenses:Fun", "30"),
    ("Expenses:Misc", "40"),
)
LEDGER = Ledger(
    accounts=(Account("Assets:Card", "Card", ("EUR",), OPENED),),
    categories=(
        *(Category(f"Expenses:{name}", name, OPENED) for name in CATEGORIES),
        Category(BANK_FEES, "Bank fees", OPENED),
    ),
    transactions=(SPLIT, SINGLE, THREE_PLUS),
)
CATEGORY_IDS = frozenset(item.id for item in LEDGER.categories)


def details(transaction: Transaction):
    return LEDGER.cashflow_details(transaction, DEFAULT_FEE_RULE)


def focus_on(category: str, **scope: object):
    focus = category_focus(category, OperationScope(**scope), CATEGORY_IDS)  # type: ignore[arg-type]
    assert focus is not None
    return focus


def artwork(identifier: str, *, size: float = 16) -> ft.Image | None:
    return ft.Image(src="synthetic.png", width=size, semantics_label=identifier)


def only(*known: str):
    def entity(identifier: str, *, size: float = 16) -> ft.Image | None:
        return artwork(identifier, size=size) if identifier in known else None

    return entity


def walk(control: ft.Control) -> Iterator[ft.Control]:
    yield control
    for name in ("content", "title"):
        child = getattr(control, name, None)
        if isinstance(child, ft.Control):
            yield from walk(child)
    for name in ("controls", "actions"):
        for child in getattr(control, name, None) or []:
            yield from walk(child)


def texts(control: ft.Control) -> list[str]:
    return [item.value for item in walk(control) if isinstance(item, ft.Text) and item.value]


# --- domain -----------------------------------------------------------------


def test_row_categories_are_the_non_fee_lines_in_order() -> None:
    assert split_row(details(SPLIT)).categories == ("Expenses:Food", "Expenses:Home")
    assert split_row(details(SPLIT)).is_split
    # A fee never makes a one-category purchase a split.
    assert split_row(details(SINGLE)).categories == ("Expenses:Food",)
    assert not split_row(details(SINGLE)).is_split
    assert split_row(details(SPLIT)).amount is None


def test_zero_amount_lines_do_not_count_as_categories() -> None:
    zero = purchase("zero", ("Expenses:Food", "10"), ("Expenses:Home", "0"))
    assert split_row(details(zero)).categories == ("Expenses:Food",)


def test_focus_takes_only_the_postings_it_accepts() -> None:
    food = split_row(details(SPLIT), focus_on("Expenses:Food"))
    assert (food.matched, food.amount) == (("Expenses:Food",), Decimal("300"))
    assert food.is_split
    parent = split_row(details(SPLIT), focus_on("Expenses"))
    assert parent.matched == ("Expenses:Food", "Expenses:Home", BANK_FEES)
    assert parent.amount == Decimal("502")
    fee = split_row(details(SPLIT), focus_on(BANK_FEES))
    assert (fee.matched, fee.amount) == ((BANK_FEES,), Decimal("2"))


def test_focus_follows_the_currency_and_report_scope() -> None:
    assert category_focus("", OperationScope(currency="EUR"), CATEGORY_IDS) is None
    report = focus_on("", report_root="Expenses", currency="EUR")
    assert split_row(details(SPLIT), report).amount == Decimal("502")
    other_currency = focus_on("Expenses:Food", currency="USD")
    assert split_row(details(SPLIT), other_currency).amount == Decimal(0)


def test_matching_transactions_use_the_same_predicate() -> None:
    scope = OperationScope()
    found = [
        item.id
        for item in matching_transactions(
            LEDGER.transactions, "", "Expenses:Home", scope=scope, categories=CATEGORY_IDS
        )
    ]
    assert found == ["split", "wide"]


def test_totals_and_reports_can_keep_only_some_postings() -> None:
    focus = focus_on("Expenses:Food")
    day = date(2026, 3, 4)
    whole = currency_totals(LEDGER, day, day)[0]
    part = currency_totals(LEDGER, day, day, postings=focus)[0]
    assert whole.expenses == Decimal("502") + Decimal("41") + Decimal("100")
    assert part.expenses == Decimal("350")
    report = period_report(LEDGER, day, day, postings=focus)
    assert report.currencies[0].expenses == Decimal("350")
    assert [item.identifier for item in report.expense_categories] == ["Expenses:Food"]


def test_filtered_pages_total_only_the_matching_part() -> None:
    day = date(2026, 3, 4)
    page = operation_page(LEDGER, "", "Expenses:Food")
    assert {item.id for item in page.transactions} == {"split", "single", "wide"}
    assert page.totals[0][0] == day and page.totals[0][1][0].expenses == Decimal("350")
    parent = operation_page(LEDGER, "", "Expenses")
    assert parent.totals[0][1][0].expenses == Decimal("643")
    fee = operation_page(LEDGER, "", BANK_FEES)
    assert {item.id for item in fee.transactions} == {"split", "single"}
    assert fee.totals[0][1][0].expenses == Decimal("3")
    # An account filter does not focus: whole payments count.
    account = operation_page(LEDGER, "Assets:Card", "")
    assert account.totals[0][1][0].expenses == Decimal("643")


# --- stacked tiles ----------------------------------------------------------


def tile_icons(control: ft.Control) -> list[str]:
    stack = next(item for item in walk(control) if isinstance(item, ft.Stack))
    return [
        str(image.semantics_label)
        for tile in stack.controls
        for image in walk(tile)
        if isinstance(image, ft.Image)
    ]


@pytest.mark.parametrize(
    ("identifiers", "drawn"),
    [
        (("Expenses:Food", "Expenses:Home"), ["Expenses:Home", "Expenses:Food"]),
        (
            ("Expenses:Food", "Expenses:Home", "Expenses:Fun"),
            ["Expenses:Fun", "Expenses:Home", "Expenses:Food"],
        ),
        # A fourth category adds no tile.
        (
            ("Expenses:Food", "Expenses:Home", "Expenses:Fun", "Expenses:Misc"),
            ["Expenses:Fun", "Expenses:Home", "Expenses:Food"],
        ),
    ],
)
def test_stack_draws_the_first_category_last_so_it_is_in_front(
    identifiers: tuple[str, ...], drawn: list[str]
) -> None:
    stack = stack_tiles(identifiers, artwork, "Categories")
    assert stack is not None
    assert tile_icons(stack) == drawn
    tiles = [
        item
        for item in walk(stack)
        if isinstance(item, ft.Container) and item.width == STACK_TILE_SIZE
    ]
    # Each tile sits further up and to the right than the one in front of it.
    lefts = [float(tile.left or 0) for tile in tiles]
    assert lefts == sorted(lefts, reverse=True)
    assert tiles[-1].left == 0 and tiles[0].top == 0


@pytest.mark.parametrize("theme", [light_theme(), dark_theme()], ids=["light", "dark"])
def test_stack_tiles_stand_apart_from_the_page_and_each_other(theme: ft.Theme) -> None:
    scheme = theme.color_scheme
    assert scheme is not None
    shades = [getattr(scheme, tint.name.lower()) for tint in STACK_TINTS]
    assert all(shades), "every tint must be set by the theme, not derived from a seed"
    assert scheme.surface not in shades
    assert theme.scaffold_bgcolor not in shades
    assert len(set(shades)) == len(shades)


def test_stack_tiles_use_the_theme_tints() -> None:
    stack = stack_tiles(("Expenses:Food", "Expenses:Home", "Expenses:Fun"), artwork)
    assert stack is not None
    tiles = [
        item
        for item in walk(stack)
        if isinstance(item, ft.Container) and item.width == STACK_TILE_SIZE
    ]
    assert [tile.bgcolor for tile in reversed(tiles)] == list(STACK_TINTS)


def test_stack_skips_categories_without_artwork_and_needs_two() -> None:
    names = ("Expenses:Food", "Expenses:Home", "Expenses:Fun")
    both = stack_tiles(names, only("Expenses:Food", "Expenses:Fun"))
    assert both is not None and tile_icons(both) == ["Expenses:Fun", "Expenses:Food"]
    assert stack_tiles(names, only("Expenses:Home")) is None
    assert stack_tiles(names, only()) is None
    assert stack_tiles(("Expenses:Food",), artwork) is None


def build(**options: object) -> ft.Row:
    return operation_row(
        name="Synthetic",
        amount=amount_text(lambda key, **values: key, "−502.00 EUR", "expense"),
        route=None,
        entity_icon=artwork,
        **options,  # type: ignore[arg-type]
    )


def test_row_uses_the_stack_in_place_of_the_single_tile() -> None:
    row = build(
        leading="Expenses:Food",
        leading_stack=("Expenses:Food", "Expenses:Home"),
        stack_label="Categories: Food, Home",
    )
    assert any(isinstance(item, ft.Semantics) for item in walk(row))
    assert tile_icons(row) == ["Expenses:Home", "Expenses:Food"]
    # The tiles are decorative: nothing in them is tappable.
    assert not any(
        isinstance(item, ft.Container) and item.on_click is not None for item in walk(row)
    )


def test_row_falls_back_to_the_single_tile_without_two_artworks() -> None:
    row = operation_row(
        name="Synthetic",
        amount=amount_text(lambda key, **values: key, "−502.00 EUR", "expense"),
        route=None,
        leading="Expenses:Food",
        leading_stack=("Expenses:Food", "Expenses:Home"),
        entity_icon=only("Expenses:Food"),
    )
    assert not any(isinstance(item, ft.Stack) for item in walk(row))
    assert [item.semantics_label for item in walk(row) if isinstance(item, ft.Image)] == [
        "Expenses:Food"
    ]


def test_split_badge_and_total_are_added_to_the_row() -> None:
    row = build(
        leading="Expenses:Food", split_badge="Part of a split payment", total="of −502.00 EUR"
    )
    badge = [item for item in walk(row) if isinstance(item, ft.Icon)]
    assert [item.icon for item in badge] == [ft.Icons.CALL_SPLIT]
    assert any(
        isinstance(item, ft.Semantics) and item.label == "Part of a split payment"
        for item in walk(row)
    )
    assert "of −502.00 EUR" in texts(row)
    plain = build(leading="Expenses:Food")
    assert not any(isinstance(item, ft.Icon) for item in walk(plain))
    assert not any(text.startswith("of ") for text in texts(plain))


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


NAMES = {item.id: item.name for item in (*LEDGER.accounts, *LEDGER.categories)}


def row_of(view: FinanceView, transaction: Transaction, focus=None) -> ft.Control:
    return view._transaction_card(transaction, NAMES, read_only=True, focus=focus)


def test_unfiltered_split_row_names_the_first_category_and_the_rest(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT)
    assert "Food +1" in texts(row)
    # The payment is whole, the fee line stays, and a fee adds no tile.
    assert "−502.00 EUR" in " ".join(texts(row)).replace(" ", " ") or any(
        "502" in text for text in texts(row)
    )
    assert any(text.startswith("Fee") for text in texts(row))
    assert tile_icons(row) == ["Expenses:Home", "Expenses:Food"]
    wide = row_of(view, THREE_PLUS)
    assert "Food +3" in texts(wide)
    assert len(tile_icons(wide)) == 3


def test_one_category_row_is_unchanged_by_its_fee(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SINGLE)
    assert not any(isinstance(item, ft.Stack) for item in walk(row))
    assert not any("+" in text and "Food" in text for text in texts(row))
    assert not any(isinstance(item, ft.Icon) for item in walk(row))


def test_focused_row_shows_its_part_the_payment_and_a_badge(view: FinanceView) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    row = row_of(view, SPLIT, focus_on("Expenses:Home"))
    shown = [text.replace(" ", " ") for text in texts(row)]
    assert any("200" in text and "−" in text for text in shown)
    assert any(text.startswith("of ") and "502" in text for text in shown)
    assert not any(isinstance(item, ft.Stack) and len(item.controls) == 3 for item in walk(row))
    assert [item.icon for item in walk(row) if isinstance(item, ft.Icon)] == [ft.Icons.CALL_SPLIT]
    images = [item.semantics_label for item in walk(row) if isinstance(item, ft.Image)]
    assert "Expenses:Home" in images and "Expenses:Food" not in images


def test_focused_parent_matches_several_lines_and_a_single_category_has_no_badge(
    view: FinanceView,
) -> None:
    view._entity_icon = artwork  # type: ignore[method-assign]
    parent = texts(row_of(view, SPLIT, focus_on("Expenses")))
    assert any(text.endswith("+2") for text in parent)
    # A one-category purchase with a fee still shows the payment beneath its part.
    single = row_of(view, SINGLE, focus_on("Expenses:Food"))
    shown = [text.replace(" ", " ") for text in texts(single)]
    assert any(text.startswith("of ") and "41" in text for text in shown)
    assert not any(isinstance(item, ft.Icon) for item in walk(single))
    # A matching part equal to the payment adds no second amount.
    whole = texts(row_of(view, THREE_PLUS, focus_on("Expenses")))
    assert not any(text.startswith("of ") for text in whole)


def test_fee_filter_shows_only_the_fee_part(view: FinanceView) -> None:
    shown = [text.replace(" ", " ") for text in texts(row_of(view, SPLIT, focus_on(BANK_FEES)))]
    assert any("2.00" in text and "−" in text for text in shown)
    assert any(text.startswith("of ") and "502" in text for text in shown)


def test_account_filter_and_search_do_not_focus_rows(view: FinanceView) -> None:
    assert category_focus("", OperationScope(query="synthetic", currency=""), CATEGORY_IDS) is None
    row = row_of(view, SPLIT, None)
    assert not any(text.startswith("of ") for text in texts(row))


def test_operations_list_and_daily_popup_use_the_category_part(view: FinanceView) -> None:
    view.operations_category.value = "Expenses:Home"
    focus = view.operations.focus()
    assert focus is not None
    assert split_row(details(SPLIT), focus).amount == Decimal("200")
    view.operations.sync()
    shown = [text.replace(" ", " ") for text in texts(view.operations.history)]
    assert any(text.startswith("of ") and "502" in text for text in shown)
    view.operations_category.value = ""
    assert view.operations.focus() is None


def test_budget_preview_and_daily_popup_show_the_matching_part(view: FinanceView) -> None:
    page = view.page
    assert isinstance(page, MagicMock)
    focus = focus_on("Expenses:Home")
    view._show_category_transactions(
        "Expenses:Home", "Home", (SPLIT, THREE_PLUS), NAMES, focus=focus
    )
    dialog = page.show_dialog.call_args.args[0]
    shown = [text.replace("\u00a0", " ") for text in texts(dialog)]
    assert sum(text.startswith("of ") for text in shown) == 2
    assert any("200" in text for text in shown) and any("20.00" in text for text in shown)

    view.operations_category.value = "Expenses:Home"
    view.operations.sync()
    view._daily_report(view.journal, date(2026, 3, 4))  # type: ignore[arg-type]
    popup = [text.replace("\u00a0", " ") for text in texts(page.show_dialog.call_args.args[0])]
    assert any("220.00" in text for text in popup)
    assert not any("502" in text or "643" in text for text in popup)


def test_split_badge_stays_inside_the_tile_beside_the_icon() -> None:
    row = build(leading="Expenses:Food", split_badge="Part of a split payment")
    stack = next(item for item in walk(row) if isinstance(item, ft.Stack))
    badge = next(
        item
        for item in stack.controls
        if isinstance(item, ft.Container) and item.width == item.height == 16
    )
    # A tile clips what overhangs it, so no offset may be negative.
    assert (badge.right or 0) >= 0 and (badge.bottom or 0) >= 0
    assert stack.width == 40 and stack.height is not None and stack.height < 40
