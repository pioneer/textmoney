"""Shared display names and ambiguity rules for entity dropdown options."""

from collections import defaultdict

from app.domain.ledger import Ledger


def entity_display_name(identifier: str, name: str) -> str:
    return name if name and name != identifier else identifier.rsplit(":", 1)[-1]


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
) -> list[tuple[str, str, bool]]:
    """Active categories in hierarchy order, retaining a selected category."""
    categories = sorted(
        (
            category
            for category in ledger.categories
            if (root is None or category.id.startswith(root) or category.id == selected)
            and (ledger.category_active(category.id) or category.id == selected)
        ),
        key=lambda category: category.id.split(":"),
    )
    labels = [
        (category.id, entity_display_name(category.id, category.name)) for category in categories
    ]
    ambiguous = ambiguous_identifiers(labels)
    return [(identifier, label, identifier in ambiguous) for identifier, label in labels]
