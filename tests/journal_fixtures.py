"""Reload intentional source edits used by lossless-edit fixtures."""

from collections.abc import Callable, Mapping
from decimal import Decimal

from autobean_refactor import models

from app.domain.category_migration import CategoryMigration, migrated_category
from app.domain.ledger import LedgerError, account_path
from app.infrastructure.beancount_journal import parse_budget, render
from app.journal import Journal


def source_transaction(document: models.File, identifier: str) -> models.Transaction:
    """The transaction a `source-<index>-line-<n>` id names in a whole document."""
    entries = [e for e in document.raw_directives if isinstance(e, models.Transaction)]
    return entries[int(identifier.split("-")[1])]


def decorate_transaction(journal: Journal, identifier: str, transform: Callable[[str], str]) -> str:
    entry = source_transaction(journal.codec.document(journal.source), identifier)
    before = render(entry)
    position = entry.token_store.get_position(entry.first_token)
    start = sum(len(line) for line in journal.source.splitlines(keepends=True)[: position.line])
    start += position.column
    return journal.source[:start] + transform(before) + journal.source[start + len(before) :]


async def review_external_fixture(journal: Journal) -> None:
    await journal.load()


def whole_document_migration(
    document: models.File, original: str, target: str
) -> CategoryMigration:
    """The category move as it worked before #133: one parsed whole document.

    Kept as the oracle the entry-by-entry move is compared with. Not used by the app.
    """
    source = render(document)
    root = original.split(":")[0]
    declarations = {
        entry.account: entry for entry in document.raw_directives if isinstance(entry, models.Open)
    }
    if root not in {"Expenses", "Income"} or original not in declarations:
        raise LedgerError("crud_missing")
    if (
        account_path(target, root) != target
        or target.split(":")[0] != root
        or target == original
        or target.startswith(original + ":")
    ):
        raise LedgerError("category_migration_target_invalid")
    parent = target.rsplit(":", 1)[0]
    if parent != root and (
        parent not in declarations or declarations[parent].meta.get("textmoney-active") is False
    ):
        raise LedgerError("category_migration_target_invalid")
    account_tokens = [token for token in document.tokens if isinstance(token, models.Account)]
    quoted_budgets = [
        value
        for entry in document.raw_directives
        if isinstance(entry, models.Custom) and entry.type == "budget"
        for value in entry.raw_values[:1]
        if isinstance(value, models.EscapedString)
    ]
    identifiers = {token.value for token in (*account_tokens, *quoted_budgets)}
    if any(
        (identifier == target or identifier.startswith(target + ":"))
        and migrated_category(identifier, original, target) == identifier
        for identifier in identifiers
    ):
        raise LedgerError("category_migration_collision")
    counts = {"categories": 0, "transactions": 0, "budgets": 0}
    for entry in document.raw_directives:
        if isinstance(entry, models.Open):
            counts["categories"] += (
                migrated_category(entry.account, original, target) != entry.account
            )
        elif isinstance(entry, models.Transaction):
            counts["transactions"] += any(
                migrated_category(token.value, original, target) != token.value
                for token in entry.tokens
                if isinstance(token, models.Account)
            )
        elif isinstance(entry, models.Custom) and entry.type == "budget":
            account = parse_budget(entry).account
            counts["budgets"] += migrated_category(account, original, target) != account
    references = 0
    for token in (*account_tokens, *quoted_budgets):
        updated = migrated_category(token.value, original, target)
        if updated != token.value:
            token.value = updated
            references += 1
    return CategoryMigration(
        original,
        target,
        source,
        render(document),
        counts["categories"],
        counts["transactions"],
        counts["budgets"],
        references,
    )


def flat_balances(balances: Mapping[str, Mapping[str, Decimal]]) -> dict[str, Decimal]:
    """Balances of one-currency accounts, one amount each, for tests that never mix currencies."""
    assert all(len(held) <= 1 for held in balances.values()), "an account holds several currencies"
    return {account: next(iter(held.values()), Decimal(0)) for account, held in balances.items()}
