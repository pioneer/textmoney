"""A suggested transaction reads like the operation row it will become."""

import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import flet as ft
import pytest
from test_daily_summary import walk
from test_icons import asset, store_at
from test_notification_inbox import _cards, _configured_store, _inbox, _record
from test_notification_inbox import _walk as walk_card
from test_notification_rule_editor import _complete, _controls, _part, _synthetic
from test_notification_rule_editor import _store as rule_store
from test_transfers import exchange_seeded, transfer

from app.domain.ledger import Account, Category, Ledger, Posting, Transaction
from app.infrastructure.notification_store import Evaluation
from app.localization import translate
from app.ui.finance import FinanceView
from app.ui.notification_draft import draft_lines
from app.ui.operation_summary import Route, operation_row

OPENED = date(2020, 1, 1)
LEDGER = Ledger(
    accounts=(
        Account("Assets:Pocket", "Pocket", ("EUR",), OPENED),
        Account("Assets:Jar", "Jar", ("EUR",), OPENED),
    ),
    categories=(
        Category("Expenses:Snacks", "Snacks", OPENED),
        Category("Income:Tutoring", "Tutoring", OPENED),
    ),
)
NAMES = {item.id: item.name for item in (*LEDGER.accounts, *LEDGER.categories)}


def entry(kind: str, source: str, target: str, *, payee: str = "", narration: str = "Note"):
    return Transaction(
        "synthetic",
        date(2026, 3, 4),
        "",
        payee,
        narration,
        (Posting(source, Decimal("-12.50"), "EUR"), Posting(target, Decimal("12.50"), "EUR")),
        kind,
    )


def draft_of(kind: str, **values: object) -> dict[str, object]:
    return {"kind": kind, "amount": "12.50", "currency": "EUR", **values}


def block(draft: dict[str, object], language: str = "en", **options) -> ft.Row:
    lines = draft_lines(
        lambda key, **values: translate(language, key, **values),
        language,
        draft,
        LEDGER,
        **options,
    )
    assert isinstance(lines[0], ft.Row)
    return lines[0]


def card_lines(draft: dict[str, object]) -> list[ft.Control]:
    return draft_lines(lambda key, **values: translate("en", key), "en", draft, LEDGER)


def texts(control: ft.Control) -> list[str]:
    return [item.value for item in walk(control) if isinstance(item, ft.Text) and item.value]


def looks(control: ft.Control) -> list[tuple[object, ...]]:
    """What is read and how it is set, leaving out how many lines a surface allows."""
    return [
        (item.value, item.size, item.weight, item.color, item.semantics_label)
        if isinstance(item, ft.Text)
        else (type(item).__name__, item.width, item.height)
        for item in walk(control)
        if isinstance(item, ft.Text | ft.Image)
    ]


def row_block(view: FinanceView, transaction: Transaction, names: dict[str, str]) -> ft.Row:
    row = view._transaction_card(transaction, names, read_only=True)
    assert isinstance(row, ft.Container) and isinstance(row.content, ft.Row)
    return row.content


@pytest.mark.parametrize("with_icons", [False, True])
@pytest.mark.parametrize(
    ("kind", "source", "target", "draft"),
    [
        (
            "expense",
            "Assets:Pocket",
            "Expenses:Snacks",
            draft_of("expense", account="Assets:Pocket", category="Expenses:Snacks"),
        ),
        (
            "income",
            "Income:Tutoring",
            "Assets:Pocket",
            draft_of("income", account="Assets:Pocket", category="Income:Tutoring"),
        ),
        (
            "transfer",
            "Assets:Pocket",
            "Assets:Jar",
            draft_of("transfer", account="Assets:Pocket", destination="Assets:Jar"),
        ),
    ],
)
def test_card_and_row_show_the_same_operation(
    tmp_path: Path,
    with_icons: bool,
    kind: str,
    source: str,
    target: str,
    draft: dict[str, object],
) -> None:
    view = FinanceView()
    if with_icons:
        view.icons = store_at(tmp_path)

        async def assign() -> None:
            assert view.icons is not None
            for identifier in (source, target):
                await view.icons.assign(identifier, asset(NAMES[identifier]), ())

        asyncio.run(assign())

    row = row_block(view, entry(kind, source, target), NAMES)
    card = block({**draft, "description": "Note"}, entity_icon=view._entity_icon)

    assert looks(card) == looks(row)
    assert card.intrinsic_height == row.intrinsic_height == with_icons


def test_exchange_card_matches_its_row(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await exchange_seeded(tmp_path)
        await transfer(
            journal,
            source_account="Assets:Bank",
            destination="Assets:Euro",
            amount="500",
            destination_amount="10",
        )
        view = FinanceView()
        view.journal = journal
        names = {item.id: item.name for item in journal.ledger.accounts}
        saved = journal.ledger.transactions[-1]
        row = row_block(view, replace(saved, narration="Note", payee=""), names)
        card = draft_lines(
            lambda key, **values: translate("en", key),
            "en",
            {
                "kind": "transfer",
                "amount": "500",
                "currency": "UAH",
                "account": "Assets:Bank",
                "destination": "Assets:Euro",
                "destination_amount": "10",
                "description": "Note",
            },
            journal.ledger,
        )[0]

        assert looks(card) == looks(row)
        assert texts(card)[:2] == ["Note", "10.00 EUR"]
        assert texts(card)[-1] == "−500.00 UAH"

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize(
    ("kind", "source", "target", "sign"),
    [
        ("expense", "Assets:Pocket", "Expenses:Snacks", "−"),
        ("income", "Income:Tutoring", "Assets:Pocket", "+"),
        ("transfer", "Assets:Pocket", "Assets:Jar", ""),
    ],
)
def test_row_direction_is_a_sign_and_is_spoken(
    language: str, kind: str, source: str, target: str, sign: str
) -> None:
    view = FinanceView()
    view.language = language
    row = row_block(view, entry(kind, source, target), NAMES)
    amount = next(
        item
        for item in walk(row)
        if isinstance(item, ft.Text) and (item.value or "").endswith("EUR")
    )
    number = "12.50" if language == "en" else "12,50"
    assert amount.value == f"{sign}{number} EUR"
    assert amount.semantics_label == f"{translate(language, f'kind_{kind}')}, {amount.value}"
    assert amount.color == (ft.Colors.PRIMARY if kind == "income" else None)


@pytest.mark.parametrize("kind", ["reimbursement", "adjustment", "external"])
def test_other_row_types_gain_no_sign_or_colour(kind: str) -> None:
    row = row_block(FinanceView(), entry(kind, "Expenses:Snacks", "Assets:Pocket"), NAMES)
    amount = next(item for item in walk(row) if isinstance(item, ft.Text) and item.size == 14)
    amounts = [
        item for item in walk(row) if isinstance(item, ft.Text) and item.value == "12.50 EUR"
    ]
    assert amount.value is not None and len(amounts) == 1
    assert amounts[0].color is None and amounts[0].semantics_label is None


@pytest.mark.parametrize(
    ("narration", "payee", "shown"),
    [
        ("Lunch", "Corner Stall", "Lunch"),
        ("", "Corner Stall", "Corner Stall"),
        (" \n ", " Corner \n Stall ", "Corner Stall"),
    ],
)
def test_payee_names_a_row_only_without_a_description(
    narration: str, payee: str, shown: str
) -> None:
    transaction = entry(
        "expense", "Assets:Pocket", "Expenses:Snacks", payee=payee, narration=narration
    )
    row = row_block(FinanceView(), transaction, NAMES)
    assert texts(row) == [shown, "−12.50 EUR", "Pocket → Snacks"]
    assert transaction.payee == payee and transaction.narration == narration


def test_payee_names_a_split_operation_without_a_description() -> None:
    transaction = replace(
        entry("external", "Assets:Pocket", "Expenses:Snacks", payee="Corner Stall", narration=""),
        postings=(
            Posting("Assets:Pocket", Decimal("-3"), "EUR"),
            Posting("Expenses:Snacks", Decimal("2"), "EUR"),
            Posting("Expenses:Other", Decimal("1"), "EUR"),
        ),
    )
    assert texts(row_block(FinanceView(), transaction, NAMES))[0] == "Corner Stall"


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        (
            draft_of("expense", account="Assets:Pocket"),
            ["−12.50 EUR", "Pocket", "→", "Category"],
        ),
        (
            draft_of("income", account="Assets:Pocket"),
            ["+12.50 EUR", "Category", "→", "Pocket"],
        ),
        (draft_of("transfer", account="Assets:Pocket"), ["12.50 EUR", "Pocket → —"]),
        ({"kind": "expense", "account": "Assets:Pocket"}, ["—", "Pocket", "→", "Category"]),
        (
            {"amount": "12.50", "currency": "EUR", "account": "Assets:Pocket"},
            ["12.50 EUR", "Pocket"],
        ),
        (
            {"amount": "12.50", "currency": "EUR", "category": "Expenses:Snacks"},
            ["12.50 EUR", "— → Snacks"],
        ),
        ({"amount": "12.50", "currency": "EUR"}, ["12.50 EUR"]),
        ({"amount": "about ten", "currency": "EUR"}, ["about ten EUR"]),
    ],
)
def test_incomplete_draft_marks_what_is_missing(
    draft: dict[str, object], expected: list[str]
) -> None:
    shown = block(draft)
    assert sorted(texts(shown)) == sorted(expected)
    assert not shown.intrinsic_height


@pytest.mark.parametrize(
    ("kind", "language", "placeholder"),
    [
        ("expense", "en", "Category"),
        ("expense", "uk", "Категорія"),
        ("income", "en", "Category"),
        ("income", "ru", "Категория"),
    ],
)
def test_missing_category_is_a_named_error_placeholder(
    kind: str, language: str, placeholder: str
) -> None:
    shown = block(draft_of(kind, account="Assets:Pocket"), language=language)
    label = next(
        item for item in walk(shown) if isinstance(item, ft.Text) and item.value == placeholder
    )
    assert label.color == ft.Colors.ERROR


def test_card_adds_the_payee_below_a_described_operation() -> None:
    draft = draft_of("expense", account="Assets:Pocket", payee="Corner Stall", description="Lunch")
    first, *rest = card_lines(draft)
    assert texts(first)[0] == "Lunch" and "Corner Stall" not in texts(first)
    assert [texts(line) for line in rest] == [["Corner Stall"]]

    only_payee = card_lines(draft_of("expense", payee="Corner Stall"))
    assert len(only_payee) == 1 and texts(only_payee[0])[0] == "Corner Stall"


def test_card_allows_two_lines_where_the_row_allows_one() -> None:
    transaction = entry("expense", "Assets:Pocket", "Expenses:Snacks")
    row = row_block(FinanceView(), transaction, NAMES)
    draft = draft_of(
        "expense", account="Assets:Pocket", category="Expenses:Snacks", description="Note"
    )
    card = block(draft)
    # A preview that must show every value wraps without any limit.
    full = block(draft, max_lines=None)
    for shown, lines, overflow in (
        (row, 1, ft.TextOverflow.ELLIPSIS),
        (card, 2, ft.TextOverflow.ELLIPSIS),
        (full, None, ft.TextOverflow.CLIP),
    ):
        names = [
            item
            for item in walk(shown)
            if isinstance(item, ft.Text) and item.value in ("Note", "Pocket → Snacks")
        ]
        assert [(item.max_lines, item.overflow) for item in names] == [(lines, overflow)] * 2


@pytest.mark.parametrize(
    ("kind", "draft", "leading"),
    [
        ("expense", {"category": "Expenses:Snacks"}, "Expenses:Snacks"),
        ("income", {"category": "Income:Tutoring"}, "Income:Tutoring"),
        ("transfer", {"destination": "Assets:Jar"}, "Assets:Jar"),
    ],
)
def test_inbox_card_leads_with_assigned_artwork(
    tmp_path: Path, kind: str, draft: dict[str, str], leading: str
) -> None:
    def artwork(identifier: str, *, size: float = 16) -> ft.Image | None:
        if identifier != leading:
            return None
        return ft.Image(src="synthetic.png", width=size, semantics_label=identifier)

    with closing(_configured_store(tmp_path)) as store:
        values = draft_of(kind, account="Assets:Pocket", **draft)
        _record(store, "movement", Evaluation("pending", "Rule", values))
        inbox, _bridge, _review = _inbox(store)
        inbox.entity_icon = artwork
        inbox.render()
        card = _cards(inbox)[0]
        images = [item for item in walk_card(card) if isinstance(item, ft.Image)]
        # The same artwork is not repeated beside the entity's name in the route.
        assert [(image.semantics_label, image.width) for image in images] == [(leading, 25.92)]
        assert card.on_click is None


def test_rule_preview_shows_the_assigned_artwork(tmp_path: Path) -> None:
    def artwork(identifier: str, *, size: float = 16) -> ft.Image | None:
        if not identifier.startswith("Expenses:"):
            return None
        return ft.Image(src="synthetic.png", width=size, semantics_label=identifier)

    with closing(rule_store(tmp_path / "n.sqlite")) as store:
        editor = _synthetic(store, entity_icon=artwork)
        _complete(editor)
        editor._run_test()
        images = [
            item for item in _controls(_part(editor, "preview")) if isinstance(item, ft.Image)
        ]
        assert [image.semantics_label for image in images] == ["Expenses:Food:Groceries"]


@pytest.mark.parametrize("with_name", [True, False])
def test_source_widens_unless_an_amount_shares_the_route_line(with_name: bool) -> None:
    def artwork(identifier: str, *, size: float = 16) -> ft.Image | None:
        return ft.Image(src="synthetic.png", width=size) if identifier == "Assets:Pocket" else None

    values = draft_of("expense", account="Assets:Pocket", category="Expenses:Snacks")
    shown = block({**values, **({"description": "Note"} if with_name else {})}, entity_icon=artwork)
    route = next(
        item
        for item in walk(shown)
        if isinstance(item, ft.Row)
        and len(item.controls) == 2
        and isinstance(item.controls[1], ft.Row)
        and any(
            isinstance(child, ft.Text) and child.value == "→" for child in item.controls[1].controls
        )
    )
    source, destination = route.controls
    assert (source.expand, destination.expand) == ((2, 3) if with_name else (1, 2))


def test_a_note_adds_one_small_line_and_none_leaves_the_row_alone() -> None:
    def shown(note: str) -> list[str]:
        row = operation_row(
            name="Name", amount=ft.Text("1.00 EUR"), route=Route("A", "B"), note=note
        )
        return [item.value or "" for item in walk(row) if isinstance(item, ft.Text)]

    assert shown("Calculated") == [*shown(""), "Calculated"]
