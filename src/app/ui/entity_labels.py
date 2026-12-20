"""Shared display names and ambiguity rules for entity dropdown options."""

from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from datetime import date

from app.domain.ledger import Ledger

ROOT_KEYS = {
    "Assets": "root_assets",
    "Liabilities": "root_liabilities",
    "Equity": "root_equity",
    "Income": "root_income",
    "Expenses": "root_expenses",
}


def entity_display_name(identifier: str, name: str) -> str:
    return name if name and name != identifier else identifier.rsplit(":", 1)[-1]


def account_label(name: str, currencies: Collection[str]) -> str:
    """An account's name with the currencies it holds; none is shown for one that holds none."""
    return f"{name} ({', '.join(currencies)})" if currencies else name


def ambiguous_identifiers(labels: list[tuple[str, str]]) -> set[str]:
    """Identifiers whose name collides with another row under the same visible parent."""
    visible = {identifier for identifier, _ in labels}
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for identifier, label in labels:
        parts = identifier.split(":")
        ancestor = ""
        for length in range(len(parts) - 1, 0, -1):
            candidate = ":".join(parts[:length])
            if candidate in visible:
                ancestor = candidate
                break
        groups[(ancestor, label)].append(identifier)
    return {
        identifier
        for identifiers in groups.values()
        if len(identifiers) > 1
        for identifier in identifiers
    }


def category_choices(
    ledger: Ledger,
    *,
    root: str | None = None,
    selected: str | None = None,
    today: date,
) -> list[tuple[str, str, bool]]:
    """Categories open for new entries on ``today``, in hierarchy order, keeping a selected one."""
    categories = sorted(
        (
            category
            for category in ledger.categories
            if (root is None or category.id.startswith(root) or category.id == selected)
            and (ledger.category_usable(category.id, today) or category.id == selected)
        ),
        key=lambda category: category.id.split(":"),
    )
    labels = [
        (category.id, entity_display_name(category.id, category.name)) for category in categories
    ]
    ambiguous = ambiguous_identifiers(labels)
    return [(identifier, label, identifier in ambiguous) for identifier, label in labels]


def ledger_names(ledger: Ledger) -> dict[str, str]:
    """Display names of every declared account and category, keyed by code."""
    return {
        item.id: entity_display_name(item.id, item.name)
        for item in (*ledger.accounts, *ledger.categories)
    }


def equity_names(ledger: Ledger) -> dict[str, str]:
    """Display names of the read-only equity accounts, keyed by code.

    Kept apart from `ledger_names`: these accounts are named in transactions and checks, and
    are never offered as choices or listed as items.
    """
    return {item.id: entity_display_name(item.id, item.name) for item in ledger.equity_accounts}


def _ancestors(identifier: str, names: Mapping[str, str], tr: Callable[[str], str]) -> list[str]:
    """Display names of the parents, outermost first; undeclared parents use their segment."""
    parts = identifier.split(":")
    result = [tr(ROOT_KEYS[parts[0]]) if parts[0] in ROOT_KEYS else parts[0]]
    for length in range(2, len(parts)):
        path = ":".join(parts[:length])
        result.append(names.get(path) or parts[length - 1])
    return result


def choice_suffixes(
    identifiers: Collection[str],
    labels: Mapping[str, str],
    names: Mapping[str, str],
    tr: Callable[[str], str],
    *,
    show_codes: bool,
    ambiguous: Collection[str] = (),
) -> dict[str, str]:
    """Text that follows an item's display name in a selector, keyed by code.

    With codes on, every item is followed by its code. With codes off, only the
    colliding ``ambiguous`` items get a suffix: the fewest parent display names that
    tell them apart, then a number for items that are identical all the way up.
    """
    if show_codes:
        return {identifier: identifier for identifier in identifiers}
    groups: dict[str, list[str]] = defaultdict(list)
    for identifier in sorted(ambiguous, key=lambda value: value.split(":")):
        groups[labels[identifier]].append(identifier)
    suffixes: dict[str, str] = {}
    for members in groups.values():
        paths = {identifier: _ancestors(identifier, names, tr) for identifier in members}
        depth = max(len(path) for path in paths.values())
        trial: dict[str, str] = {}
        for length in range(1, depth + 1):
            trial = {
                identifier: " › ".join(path[max(0, len(path) - length) :])
                for identifier, path in paths.items()
            }
            if len(set(trial.values())) == len(trial):
                break
        counts: dict[str, int] = defaultdict(int)
        for identifier in members:
            counts[trial[identifier]] += 1
        seen: dict[str, int] = defaultdict(int)
        for identifier in members:
            text = trial[identifier]
            seen[text] += 1
            if counts[text] == 1:
                suffixes[identifier] = text
            elif len(counts) == 1:
                suffixes[identifier] = f"#{seen[text]}"
            else:
                suffixes[identifier] = f"{text} #{seen[text]}"
    return suffixes
