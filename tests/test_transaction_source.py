"""One transaction as Beancount text: reading, drafting, previewing and saving. Synthetic data."""

import asyncio
import logging
from datetime import date
from pathlib import Path

import pytest
from beancount import loader

from app.domain.ledger import BANK_FEES, LedgerError
from app.domain.storage import ConflictError
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal, TransactionTextRefused

TODAY = date(2026, 6, 1)
STAMP = "2026-01-02T08:15:00"
ENGINES = [
    False,
    pytest.param(
        True,
        marks=pytest.mark.skipif(
            new_engine_status() != "available", reason="needs the new accounting engine"
        ),
    ),
]
CAFE = (
    '2026-01-02 * "Cafe" "Synthetic coffee" #trip ^bill\n'
    '  time: "08:15"\n'
    "  Expenses:Food  4.50 EUR\n"
    '    note: "kept"\n'
    "  ; indented comment\n"
    "  Assets:Cash  -4.50 EUR"
)
SHOP = '2026-01-03 * "Shop" "Second"\n  Expenses:Food  2.00 EUR\n  Assets:Cash  -2.00 EUR'
MOVE = '2026-01-04 * "Move"\n  Assets:Bank  10.00 EUR\n  Assets:Cash  -10.00 EUR'
HEAD = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Assets:Bank EUR\n"
    "2026-01-01 open Expenses:Food\n"
    "2026-01-01 open Income:Pay\n"
    "2026-01-01 open Equity:Opening-Balances\n"
    '2026-01-01 * "Opening"\n  Assets:Cash  100.00 EUR\n  Equity:Opening-Balances  -100.00 EUR\n'
    "\n"
)
FUTURE = '2026-09-01 * "Later" "Not yet"\n  Expenses:Food  3.00 EUR\n  Assets:Cash  -3.00 EUR'
PRECISE = '2026-01-05 * "Small" "Fraction"\n  Expenses:Food  0.125 EUR\n  Assets:Cash  -0.125 EUR'
BODY = f"; above the cafe\n{CAFE}\n; column zero after\n\n{SHOP}\n\n{MOVE}\n"
SOURCE = HEAD + BODY


async def opened(
    directory: Path, engine: bool, source: str = SOURCE, newline: str = "\n"
) -> Journal:
    (directory / FILENAME).write_bytes(source.replace("\n", newline).encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME),
        today=lambda: TODAY,
        reader=reader_factory(engine),
    )
    await journal.load()
    return journal


def identifier(journal: Journal, narration: str) -> str:
    return next(t.id for t in journal.ledger.transactions if t.narration == narration)


def files(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file()}


def official_errors(source: str) -> list[object]:
    return list(loader.load_string(source)[1])


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_text_of_a_transaction_is_its_own_lines(
    tmp_path: Path, engine: bool, newline: str
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine, newline=newline)
        cafe = await journal.transaction_source(identifier(journal, "Synthetic coffee"))
        assert cafe.text == CAFE
        # Its comment above it is not part of its text, and its line is the date line.
        assert cafe.line == SOURCE.split("\n").index(CAFE.split("\n")[0]) + 1
        assert cafe.identifier.endswith(f"line-{cafe.line - 1}")
        assert cafe.form
        assert (await journal.transaction_source(identifier(journal, "Second"))).text == SHOP
        assert (await journal.transaction_source(identifier(journal, "Move"))).form

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_transaction_without_text_or_unknown_is_refused(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        with pytest.raises(LedgerError, match="crud_missing"):
            await journal.transaction_source("source-99-line-1")

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_saving_the_text_changes_only_that_transaction(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        changed = CAFE.replace("4.50", "5.25").replace("Synthetic coffee", "Bigger coffee")
        before = files(tmp_path)

        backup = await journal.save_transaction_text(key, changed, journal.source)

        assert backup is not None
        assert (tmp_path / FILENAME).read_text() == SOURCE.replace(CAFE, changed)
        assert (tmp_path / backup).read_bytes() == before[FILENAME]
        assert official_errors(journal.source) == []
        again = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: TODAY,
            reader=reader_factory(engine),
        )
        await again.load()
        assert again.ledger.transactions == journal.ledger.transactions
        assert journal.ledger.transactions_by_id[key].narration == "Bigger coffee"

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_saving_keeps_a_crlf_journal_crlf(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine, newline="\r\n")
        key = identifier(journal, "Synthetic coffee")
        await journal.save_transaction_text(key, CAFE.replace("4.50", "6.00"), journal.source)
        assert (tmp_path / FILENAME).read_bytes() == (
            SOURCE.replace(CAFE, CAFE.replace("4.50", "6.00")).replace("\n", "\r\n").encode()
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_surrounding_blank_lines_and_the_text_with_crlf_are_ignored(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Second")
        typed = "\r\n\r\n" + SHOP.replace("2.00", "2.50").replace("\n", "\r\n") + "\r\n\r\n  \n"
        await journal.save_transaction_text(key, typed, journal.source)
        assert journal.source == SOURCE.replace(SHOP, SHOP.replace("2.00", "2.50"))

    asyncio.run(scenario())


REFUSED = {
    "empty": ("  \n\n", "source_empty", None),
    "two": (f"{CAFE}\n{SHOP}", "source_one_transaction", None),
    "directive": ("2026-02-01 open Assets:Spare EUR", "source_one_transaction", None),
    "comment-before": (f"; note\n{CAFE}", "source_one_transaction", None),
    "comment-after": (f"{CAFE}\n; note", "source_one_transaction", None),
    "syntax": (CAFE.replace("Assets:Cash  -4.50 EUR", "Assets:Cash  oops"), "syntax", 6),
    "undeclared": (CAFE.replace("Assets:Cash", "Assets:Nowhere"), "accounting", 1),
}


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
@pytest.mark.parametrize("case", list(REFUSED))
def test_a_refused_text_writes_nothing(tmp_path: Path, engine: bool, case: str) -> None:
    text, reason, line = REFUSED[case]

    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        before = files(tmp_path)
        with pytest.raises(TransactionTextRefused) as refused:
            await journal.save_transaction_text(key, text, journal.source)
        assert files(tmp_path) == before
        assert journal.source == SOURCE
        if reason in {"source_empty", "source_one_transaction"}:
            assert str(refused.value) == reason
        assert refused.value.entry_line == line
        # The same text is refused while it is only being drafted.
        with pytest.raises(TransactionTextRefused) as drafted:
            await journal.transaction_draft(key, text, journal.source)
        assert drafted.value.entry_line == line
        assert files(tmp_path) == before

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_syntax_error_is_found_without_the_journal(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        await journal.check_transaction_text(CAFE)
        with pytest.raises(TransactionTextRefused) as refused:
            await journal.check_transaction_text(CAFE.replace("4.50 EUR", "x EUR"))
        assert refused.value.entry_line == 3
        # An undeclared account is for the whole-journal check, not this one.
        await journal.check_transaction_text(CAFE.replace("Assets:Cash", "Assets:Nowhere"))

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_changed_journal_is_a_conflict(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Second")
        before = files(tmp_path)
        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.save_transaction_text(key, SHOP, journal.source + "\n")
        with pytest.raises(ConflictError, match="crud_stale"):
            await journal.transaction_draft(key, SHOP, journal.source + "\n")
        assert files(tmp_path) == before

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_draft_says_whether_the_form_can_show_it(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        before = files(tmp_path)

        simple = await journal.transaction_draft(
            key, CAFE.replace("4.50", "7.00").replace(" ^bill", ""), journal.source
        )
        assert simple.form_error is None
        assert simple.transaction.id == key
        assert simple.transaction.postings[0].amount == 7
        assert simple.base_source == SOURCE
        assert simple.candidate == SOURCE.replace(
            CAFE, CAFE.replace("4.50", "7.00").replace(" ^bill", "")
        )

        kind = await journal.transaction_draft(
            key,
            CAFE.replace("Expenses:Food  4.50", "Assets:Bank  4.50"),
            journal.source,
        )
        assert kind.form_error == "source_form_kind_changed"
        assert files(tmp_path) == before

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_draft_that_changes_the_kind_is_flagged(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        income = CAFE.replace("Expenses:Food  4.50", "Income:Pay  -4.50").replace(
            "Assets:Cash  -4.50", "Assets:Cash  4.50"
        )
        draft = await journal.transaction_draft(key, income, journal.source)
        assert draft.form_error == "source_form_kind_changed"

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_preview_gives_the_text_a_form_save_would_write(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        before = files(tmp_path)
        preview = journal.preview()

        arguments = (
            key, "Assets:Cash", "Expenses:Food", "9.99", "Cafe", "2026-01-02", STAMP,
            "Renamed", preview.source,
        )  # fmt: skip
        assert await preview.edit_transaction(*arguments) is None

        assert files(tmp_path) == before
        assert journal.source == SOURCE
        assert "Renamed" in preview.text and "9.99 EUR" in preview.text
        # The text is what the real edit then writes, with the same arguments.
        await journal.edit_transaction(*arguments[:-1], journal.source)
        assert (await journal.transaction_source(key)).text == preview.text

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_preview_of_a_transfer(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Move")
        preview = journal.preview()
        arguments = (
            "Assets:Cash", "Assets:Bank", "12.00", "0", BANK_FEES, "added", "2026-01-04", STAMP,
            "Moved", "",
        )  # fmt: skip
        await preview.save_transfer(*arguments, preview.source, identifier=key)
        await journal.save_transfer(*arguments, journal.source, identifier=key)
        assert (await journal.transaction_source(key)).text == preview.text
        assert "12.00 EUR" in preview.text

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_preview_over_a_draft_keeps_what_the_form_does_not_show(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        typed = CAFE.replace("#trip", "#trip #extra").replace('"kept"', '"typed"')
        draft = await journal.transaction_draft(key, typed, journal.source)
        assert draft.form_error is None

        preview = journal.preview(draft)
        await preview.edit_transaction(
            key, "Assets:Cash", "Expenses:Food", "8.00", "Cafe", "2026-01-02", STAMP,
            "Synthetic coffee", preview.source,
        )  # fmt: skip

        assert preview.text == typed.replace("4.50", "8.00")
        # Writing it is a plain text save against the journal the draft was made from.
        await journal.save_transaction_text(key, preview.text, draft.base_source)
        assert journal.source == SOURCE.replace(CAFE, typed.replace("4.50", "8.00"))

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_preview_that_would_add_a_category_is_refused(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        preview = journal.preview()
        with pytest.raises(LedgerError, match="source_form_adds"):
            await preview.edit_transaction(
                key, "Assets:Cash", "Expenses:Food", "9.99", "Cafe", "2026-01-02", STAMP,
                "Renamed", preview.source, fee="1.00",
            )  # fmt: skip

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_a_preview_never_touches_storage(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        before = files(tmp_path)
        preview = journal.preview()
        for call in (
            preview.storage.folder.read,
            preview.storage.folder.status,
            preview.load,
        ):
            with pytest.raises(RuntimeError, match="never touches storage"):
                await call()
        with pytest.raises(RuntimeError):
            await journal.preview().add_expense(
                "Assets:Cash", "Expenses:Food", "1", "Cafe", "2026-01-02"
            )
        assert files(tmp_path) == before

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_refusals_do_not_log_the_text(
    tmp_path: Path, engine: bool, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        key = identifier(journal, "Synthetic coffee")
        secret = CAFE.replace("Synthetic coffee", "Private narration").replace(
            "Assets:Cash  -4.50 EUR", "Assets:Cash  oops"
        )
        with caplog.at_level(logging.DEBUG), pytest.raises(TransactionTextRefused):
            await journal.save_transaction_text(key, secret, journal.source)
        with caplog.at_level(logging.DEBUG), pytest.raises(TransactionTextRefused):
            await journal.transaction_draft(key, secret, journal.source)

    asyncio.run(scenario())
    assert "Private narration" not in caplog.text


@pytest.mark.skipif(new_engine_status() != "available", reason="needs the new accounting engine")
def test_what_the_form_cannot_show_is_text_only(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, True, SOURCE + "\n" + FUTURE + "\n\n" + PRECISE + "\n")
        for narration in ("Not yet", "Fraction"):
            assert not (await journal.transaction_source(identifier(journal, narration))).form

        # Such a transaction is still saved as text.
        later = identifier(journal, "Not yet")
        await journal.save_transaction_text(later, FUTURE.replace("3.00", "3.50"), journal.source)
        small = identifier(journal, "Fraction")
        await journal.save_transaction_text(
            small, PRECISE.replace("0.125", "0.250"), journal.source
        )
        assert "3.50 EUR" in journal.source and "0.250 EUR" in journal.source
        assert official_errors(journal.source) == []

        key = identifier(journal, "Synthetic coffee")
        for text in (
            CAFE.replace("2026-01-02", "2026-09-02"),
            CAFE.replace("4.50", "4.125"),
        ):
            draft = await journal.transaction_draft(key, text, journal.source)
            assert draft.form_error == "source_form_unavailable", text
            assert draft.transaction.id == key

    asyncio.run(scenario())


@pytest.mark.skipif(new_engine_status() != "available", reason="needs the new accounting engine")
def test_a_calculated_pad_has_no_text(tmp_path: Path) -> None:
    source = (
        SOURCE
        + "\n2026-01-05 pad Assets:Cash Equity:Opening-Balances\n"
        + "2026-01-06 balance Assets:Cash 150.00 EUR\n"
    )

    async def scenario() -> None:
        journal = await opened(tmp_path, True, source)
        padding = next(t for t in journal.ledger.transactions if t.kind == "padding")
        with pytest.raises(LedgerError, match="crud_transaction_readonly"):
            await journal.transaction_source(padding.id)
        with pytest.raises(LedgerError, match="crud_transaction_readonly"):
            await journal.save_transaction_text(padding.id, SHOP, journal.source)

    asyncio.run(scenario())
