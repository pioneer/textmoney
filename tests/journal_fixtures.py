"""Reload intentional source edits used by lossless-edit fixtures."""

from collections.abc import Callable

from autobean_refactor import models

from app.infrastructure.beancount_journal import render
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
