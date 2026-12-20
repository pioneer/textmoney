from datetime import date

from app.domain.ledger import Account, Category, Ledger
from app.ui.entity_labels import (
    category_choices,
    choice_suffixes,
    entity_display_name,
    ledger_names,
)

ROOTS = {
    "root_assets": "Assets",
    "root_liabilities": "Liabilities",
    "root_expenses": "Expenses",
}


def tr(key: str) -> str:
    return ROOTS[key]


def suffixes(
    labels: dict[str, str],
    names: dict[str, str] | None = None,
    *,
    show_codes: bool = False,
) -> dict[str, str]:
    return choice_suffixes(
        labels,
        labels,
        names or {},
        tr,
        show_codes=show_codes,
        ambiguous=[key for key, label in labels.items() if list(labels.values()).count(label) > 1],
    )


def test_hidden_codes_use_the_nearest_distinguishing_parent_name() -> None:
    labels = {"Assets:Bank:Card": "Card", "Assets:Wallet:Card": "Card", "Assets:Cash": "Cash"}
    names = {"Assets:Bank": "Основний банк"}

    assert suffixes(labels, names) == {
        "Assets:Bank:Card": "Основний банк",
        "Assets:Wallet:Card": "Wallet",
    }


def test_hidden_codes_widen_the_path_until_items_differ() -> None:
    labels = {"Assets:A:Bank:Card": "Card", "Assets:B:Bank:Card": "Card"}

    assert suffixes(labels) == {
        "Assets:A:Bank:Card": "A › Bank",
        "Assets:B:Bank:Card": "B › Bank",
    }


def test_roots_are_localised_when_they_are_the_only_difference() -> None:
    labels = {"Assets:Card": "Card", "Liabilities:Card": "Card"}

    assert suffixes(labels) == {
        "Assets:Card": "Assets",
        "Liabilities:Card": "Liabilities",
    }


def test_identical_hierarchy_falls_back_to_numbers_never_to_codes() -> None:
    labels = {"Expenses:Food": "Food", "Expenses:Food-Other": "Food", "Expenses:Fun": "Fun"}

    assert suffixes(labels) == {"Expenses:Food": "#1", "Expenses:Food-Other": "#2"}


def test_enabled_codes_follow_every_item_not_only_collisions() -> None:
    labels = {"Expenses:Food": "Food", "Expenses:Fun": "Fun"}

    assert suffixes(labels, show_codes=True) == {key: key for key in labels}


def test_names_come_from_the_ledger_with_the_last_segment_as_fallback() -> None:
    ledger = Ledger(
        accounts=(Account("Assets:Bank:Card", "Основна картка", ("UAH",), date(2020, 1, 1)),),
        categories=(Category("Expenses:Food", "Food", date(2020, 1, 1)),),
    )

    assert ledger_names(ledger) == {
        "Assets:Bank:Card": "Основна картка",
        "Expenses:Food": "Food",
    }
    assert entity_display_name("Assets:Bank:Card", "") == "Card"


def test_category_choices_leave_out_a_category_closed_before_the_day() -> None:
    ledger = Ledger(
        categories=(
            Category("Expenses:Food", "Food", date(2026, 1, 1)),
            Category("Expenses:Gone", "Gone", date(2026, 1, 1), closed=date(2026, 3, 1)),
            Category("Expenses:Later", "Later", date(2026, 1, 1), closed=date(2026, 12, 1)),
        )
    )

    def ids(day: date, selected: str | None = None) -> list[str]:
        return [
            identifier
            for identifier, _, _ in category_choices(ledger, selected=selected, today=day)
        ]

    assert ids(date(2026, 3, 1)) == ["Expenses:Food", "Expenses:Gone", "Expenses:Later"]
    assert ids(date(2026, 3, 2)) == ["Expenses:Food", "Expenses:Later"]
    # A selected category stays, so that an existing rule is not silently changed.
    assert ids(date(2026, 3, 2), "Expenses:Gone") == [
        "Expenses:Food",
        "Expenses:Gone",
        "Expenses:Later",
    ]
