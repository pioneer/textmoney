"""Entries found by the reader's line positions. Synthetic journals only."""

import logging
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest
from autobean_refactor import models

from app.domain.ledger import LedgerError
from app.infrastructure.beancount_journal import JournalCodec, entry_text, replace_directive
from app.infrastructure.engines import new_engine_status, reader_factory
from app.infrastructure.journal_files import JournalText
from app.infrastructure.journal_rules import SourceIndex
from app.infrastructure.source_edits import SourceEdits
from tools import perf_journal

TODAY = date(2026, 12, 15)
FIXTURE = Path(__file__).parent / "fixtures" / "compatibility.beancount"
HEAD = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Food:Lunch
2026-01-01 open Expenses:Spare
"""
# Comments above, inside and after entries, a heading, a multi-line narration, no final newline.
WRITTEN = """; leading comment
option "title" "Synthetic"
option "operating_currency" "EUR"

* Accounts
2026-01-01 open Assets:Cash EUR
  name: "Cash"
; above the category
; and more
2026-01-01 open Expenses:Food
2026-01-01 open Expenses:Spare

2026-01-01 custom "budget" Expenses:Food "monthly" 100.00 EUR
  ; inside the budget

* Operations
; above the transaction
2026-01-02 * "Shop" "two
lines" ; header note
  ; inside
  Expenses:Food  1 EUR
  Assets:Cash  -1 EUR
  ; last line of the entry
2026-01-03 * "Directly after"
  Expenses:Food  2 EUR
  Assets:Cash  -2 EUR
; trailing comment

; a separate comment block

2026-01-04 * "Last"
  Expenses:Food  3 EUR
  Assets:Cash  -3 EUR"""
ENGINES = [
    False,
    pytest.param(
        True,
        marks=pytest.mark.skipif(
            new_engine_status() != "available", reason="needs the new accounting engine"
        ),
    ),
]


def codec() -> JournalCodec:
    return JournalCodec(today=lambda: TODAY)


def edits_of(source: str, index: SourceIndex | None = None) -> SourceEdits:
    reader = codec()
    return SourceEdits(JournalText.single(source), index or reader.read(source)[1], reader.parser)


def whole_document_entries(source: str) -> list[models.RawTreeModel]:
    return [
        entry
        for entry in codec().document(source).raw_directives
        if not isinstance(entry, (models.BlockComment, models.IgnoredLine))
    ]


@pytest.mark.skipif(new_engine_status() != "available", reason="needs the new accounting engine")
@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("source", ["compatibility", "tiny", "realistic", "written"])
def test_both_readers_record_the_same_positions(source: str, newline: str) -> None:
    text = {
        "compatibility": lambda: FIXTURE.read_text(encoding="utf-8"),
        "tiny": lambda: perf_journal.build("tiny", date(2026, 12, 1))[0],
        "realistic": lambda: perf_journal.build("realistic", date(2026, 12, 1))[0],
        "written": lambda: WRITTEN,
    }[source]().replace("\n", newline)

    old = reader_factory(False)(lambda: TODAY).read(text)
    new = reader_factory(True)(lambda: TODAY).read(text)

    assert new[1] == old[1]
    assert new[0] == old[0]
    assert len(old[1].transactions) == len(old[0].transactions)


@pytest.mark.parametrize("engine", ENGINES, ids=["codec", "ledgermill"])
def test_positions_of_a_written_journal(engine: bool) -> None:
    index = reader_factory(engine)(lambda: TODAY).read(WRITTEN)[1]
    lines = WRITTEN.split("\n")

    assert [key for key, _line in index.options] == ["title", "operating_currency"]
    assert all(lines[line - 1].startswith("option") for _key, line in index.options)
    assert sorted(index.declarations) == ["Assets:Cash", "Expenses:Food", "Expenses:Spare"]
    assert all(account in lines[line - 1] for account, line in index.declarations.items())
    assert all('custom "budget"' in lines[line - 1] for line in index.budgets)
    assert [lines[line - 1][:10] for line in index.transactions] == [
        "2026-01-02",
        "2026-01-03",
        "2026-01-04",
    ]
    assert len(index.headers) == 2 + 3 + 1 + 3


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize(
    "source",
    [
        WRITTEN,
        WRITTEN + "\n\n\n",
        # Indented comments above an entry, which only the established reader accepts.
        HEAD + "\n  ; indented\n2026-01-02 open Assets:Other EUR\n  ; own\n",
        HEAD + "\n; column 0\n\n  ; indented\n    ; deeper\n2026-01-02 open Assets:Other EUR\n",
        HEAD + 'option "title" "x"\n  ; indented\n2026-01-02 open Assets:Other EUR\n',
        HEAD + "  ; belongs above\n2026-01-02 open Assets:Other EUR\n",
        HEAD + "  ; belongs above\n; column 0\n  ; either\n2026-01-02 open Assets:Other EUR\n",
    ],
    ids=["written", "blank-end", "indented", "mixed", "after-option", "previous", "between"],
)
def test_deleting_any_entry_matches_a_whole_document_splice(source: str, newline: str) -> None:
    text = source.replace("\n", newline)
    index = codec().read(text)[1]
    entries = whole_document_entries(text)
    assert len(entries) == len(index.headers)

    for position, whole in enumerate(entries):
        reader = codec()
        edits = SourceEdits(JournalText.single(text), index, reader.parser)
        _found, entry = edits._entry(index.headers[position], "directive")
        edits.change(entry, None)
        assert edits.result().source == replace_directive(text, whole, None), position


def test_changes_and_appends_are_applied_to_the_original_positions() -> None:
    edits = edits_of(WRITTEN)
    first = edits.declaration("Assets:Cash")
    last = edits.declaration("Expenses:Spare")
    assert edits.declaration("Assets:Cash") is first
    edits.change(last, None)
    edits.change(first, lambda: first.meta.__setitem__("name", "A much longer name"))
    edits.append("2026-01-05 open Assets:New EUR")

    assert edits.result().source == (
        WRITTEN.replace('name: "Cash"', 'name: "A much longer name"').replace(
            "2026-01-01 open Expenses:Spare", ""
        )
        + "\n\n2026-01-05 open Assets:New EUR\n"
    )


def test_nothing_changed_returns_the_source() -> None:
    edits = edits_of(WRITTEN)
    edits.declaration("Assets:Cash")

    assert edits.result().source == WRITTEN


@pytest.mark.parametrize(
    "identifier", ["", "source", "source-x-line-1", "other-0-line-1", "source-9-line-1"]
)
def test_an_unknown_transaction_is_read_only(identifier: str) -> None:
    ledger = codec().parse(WRITTEN)

    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        edits_of(WRITTEN).transaction(identifier, ledger.transactions[0])


def test_unknown_accounts_and_budgets_are_missing() -> None:
    with pytest.raises(LedgerError, match="crud_missing"):
        edits_of(WRITTEN).declaration("Assets:Nothing")
    for identifier in ("budget-line-1", "budget-line-x", "other"):
        with pytest.raises(LedgerError, match="crud_missing"):
            edits_of(WRITTEN).budget(identifier)


@pytest.mark.parametrize("shift", ["one-line", "next-entry", "another-kind"])
def test_an_index_out_of_step_refuses_without_logging_the_journal(
    shift: str, caplog: pytest.LogCaptureFixture
) -> None:
    ledger, index = codec().read(WRITTEN)
    first, second, third = index.transactions
    lines = {
        "one-line": (first + 1, second, third),
        "next-entry": (second, third, third),
        "another-kind": (index.declarations["Assets:Cash"], second, third),
    }[shift]
    edits = edits_of(WRITTEN, replace(index, transactions=lines))

    with caplog.at_level(logging.WARNING), pytest.raises(LedgerError, match="crud_lossless"):
        edits.transaction(ledger.transactions[0].id, ledger.transactions[0])

    assert [record.levelname for record in caplog.records] == ["WARNING"]
    for private in ("Shop", "Assets", "Expenses", "lines", "note"):
        assert private not in caplog.text
    assert edits.result().source == WRITTEN


def test_a_changed_posting_is_not_the_expected_transaction() -> None:
    ledger, index = codec().read(WRITTEN)
    changed = WRITTEN.replace("Expenses:Food  1 EUR", "Expenses:Spare  1 EUR")

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits_of(changed, index).transaction(ledger.transactions[0].id, ledger.transactions[0])


def test_text_that_does_not_parse_on_its_own_is_refused() -> None:
    # A column-0 `;` line inside a multi-line string, directly above an entry.
    source = (
        HEAD
        + '2026-01-02 open Assets:Other EUR\n  about: "x\n; y"\n2026-01-03 open Assets:Next EUR\n'
    )

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits_of(source).declaration("Assets:Other")


def test_a_second_change_to_one_entry_is_refused() -> None:
    edits = edits_of(WRITTEN)
    entry = edits.declaration("Assets:Cash")
    edits.change(entry, None)

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.change(entry, None)


@pytest.mark.parametrize(
    ("addition", "referenced"),
    [
        ('2026-01-02 custom "budget" Expenses:Spare "monthly" 1 EUR\n', True),
        ('2026-01-02 custom "budget" "Expenses:Spare" "monthly" 1 EUR\n', True),
        ('2026-01-02 note Expenses:Spare "kept"\n', True),
        ('2026-01-02 custom "other" Expenses:Spare\n', True),
        ('option "title" "Expenses:Spare"\n', True),
        ('2026-01-02 * "Expenses:Spare"\n  Assets:Cash 0 EUR\n  Assets:Cash 0 EUR\n', True),
        (
            '2026-01-02 * "x"\n  about: Expenses:Spare\n  Assets:Cash 0 EUR\n  Assets:Cash 0 EUR\n',
            True,
        ),
        ("; Expenses:Spare\n", False),
        ('2026-01-02 * "x" ; Expenses:Spare\n  Assets:Cash 0 EUR\n  Assets:Cash 0 EUR\n', False),
        (
            '2026-01-02 * "About Expenses:Spare today"\n  Assets:Cash 0 EUR\n  Assets:Cash 0 EUR\n',
            False,
        ),
        ("2026-01-02 open Expenses:Spare:Sub\n", False),
        ("", False),
    ],
)
def test_referenced_counts_accounts_and_strings_only(addition: str, referenced: bool) -> None:
    for source in (HEAD + addition, addition + HEAD):
        edits = edits_of(source)
        entry = edits.declaration("Expenses:Spare")

        assert edits.referenced("Expenses:Spare", entry) is referenced


def test_declared_looks_in_the_index_and_parses_nothing() -> None:
    class Unused:
        def parse(self, *args: object) -> None:
            raise AssertionError("nothing needs parsing")

    reader = codec()
    edits = SourceEdits(JournalText.single(WRITTEN), reader.read(WRITTEN)[1], Unused())  # type: ignore[arg-type]

    assert edits.declared("Expenses:Food")
    assert not edits.declared("Expenses:Missing")
    assert not edits.declared("Expenses")
    assert edits.source == WRITTEN


def test_mentioning_gives_each_entry_once_in_file_order() -> None:
    source = (
        HEAD
        + "; Expenses:Spare above the note\n"
        + '2026-01-02 note Assets:Cash "kept" ; Expenses:Spare\n'
        + '2026-01-03 * "Expenses:Spare" ; Expenses:Spare\n'
        + "  about: Expenses:Spare\n"
        + "  Expenses:Spare  1 EUR\n"
        + "  Assets:Cash  -1 EUR\n"
        + '2026-01-04 note Assets:Cash "Expenses:Food"\n'
    )
    edits = edits_of(source)

    found = edits.mentioning("Expenses:Spare")

    assert [type(entry) for entry in found] == [models.Open, models.Note, models.Transaction]
    assert found[0] is edits.declaration("Expenses:Spare")
    assert len({id(entry) for entry in found}) == 3
    assert edits.mentioning("Expenses:Spare") == found
    assert edits.mentioning("Nothing:Here") == []
    # Entries given out by `mentioning` are accepted by `change`.
    edits.change(found[1], None)
    assert "2026-01-02 note" not in edits.result().source


def test_a_hit_in_comments_before_the_first_entry_gives_nothing() -> None:
    edits = edits_of("; Expenses:Spare\n\n" + HEAD)

    found = edits.mentioning("Expenses:Spare")

    assert [type(entry) for entry in found] == [models.Open]
    assert found[0] is edits.declaration("Expenses:Spare")


def test_a_head_that_holds_an_entry_is_out_of_step(caplog: pytest.LogCaptureFixture) -> None:
    source = '; Expenses:Spare\noption "title" "Synthetic"\n' + HEAD
    _ledger, index = codec().read(source)
    edits = edits_of(source, replace(index, headers=index.headers[1:]))

    with caplog.at_level(logging.WARNING), pytest.raises(LedgerError, match="crud_lossless"):
        edits.mentioning("Expenses:Spare")

    assert [record.levelname for record in caplog.records] == ["WARNING"]
    for private in ("Expenses", "Synthetic", "title"):
        assert private not in caplog.text


def test_mentioning_refuses_text_that_does_not_parse_on_its_own() -> None:
    source = (
        HEAD
        + '2026-01-02 open Assets:Other EUR\n  about: "x\n; y"\n2026-01-03 open Assets:Next EUR\n'
    )

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits_of(source).mentioning("Assets:Other")


def test_an_entry_from_another_edit_is_refused() -> None:
    edits = edits_of(WRITTEN)
    foreign = edits_of(WRITTEN).declaration("Assets:Cash")

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.change(foreign, None)
    assert edits.result().source == WRITTEN


def written_transaction(edits: SourceEdits, source: str, number: int) -> models.Transaction:
    ledger, _index = codec().read(source)
    return edits.transaction(ledger.transactions[number].id, ledger.transactions[number])


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_replacing_an_entry_changes_only_its_own_text(newline: str) -> None:
    source = WRITTEN.replace("\n", newline)
    edits = edits_of(source)
    entry = written_transaction(edits, source, 0)

    edits.replace(entry, '2026-01-02 * "Shop"\n  Expenses:Food  5 EUR\n  Assets:Cash  -5 EUR')

    old = '2026-01-02 * "Shop" "two\nlines" ; header note\n  ; inside\n  Expenses:Food  1 EUR\n'
    old += "  Assets:Cash  -1 EUR\n  ; last line of the entry"
    new = '2026-01-02 * "Shop"\n  Expenses:Food  5 EUR\n  Assets:Cash  -5 EUR'
    assert edits.result().source == source.replace(
        old.replace("\n", newline), new.replace("\n", newline)
    )
    # The comment above it, the next entries and the trailing comments are as they were.
    assert "; above the transaction" + newline in edits.result().source
    assert edits.result().source.endswith(source[source.index("2026-01-03") :])


def test_replacing_an_entry_keeps_the_comments_around_it() -> None:
    edits = edits_of(WRITTEN)
    second = written_transaction(edits, WRITTEN, 1)

    edits.replace(second, '2026-01-03 * "Changed"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR')

    assert edits.result().source == WRITTEN.replace('"Directly after"', '"Changed"')


def test_the_own_text_leaves_out_comments_at_column_zero() -> None:
    edits = edits_of(WRITTEN)
    entries = [written_transaction(edits, WRITTEN, number) for number in range(3)]

    assert [entry_text(entry) for entry in entries] == [
        '2026-01-02 * "Shop" "two\nlines" ; header note\n  ; inside\n  Expenses:Food  1 EUR\n'
        "  Assets:Cash  -1 EUR\n  ; last line of the entry",
        '2026-01-03 * "Directly after"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR',
        '2026-01-04 * "Last"\n  Expenses:Food  3 EUR\n  Assets:Cash  -3 EUR',
    ]


def test_replacing_with_the_same_text_returns_the_source() -> None:
    edits = edits_of(WRITTEN)
    entry = written_transaction(edits, WRITTEN, 0)

    edits.replace(entry, entry_text(entry))

    assert edits.result().source == WRITTEN


def test_an_entry_is_replaced_once_and_only_by_its_own_edits() -> None:
    edits = edits_of(WRITTEN)
    entry = written_transaction(edits, WRITTEN, 0)
    edits.replace(entry, entry_text(entry))
    foreign = written_transaction(edits_of(WRITTEN), WRITTEN, 1)

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.replace(entry, entry_text(entry))
    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.change(entry, None)
    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.replace(foreign, "x")


def test_the_text_of_a_changed_entry_and_what_is_added() -> None:
    edits = edits_of(WRITTEN)
    first = written_transaction(edits, WRITTEN, 0)
    second = written_transaction(edits, WRITTEN, 1)
    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.entry_text(first)

    edits.change(second, lambda: setattr(second, "narration", "Renamed"))
    edits.replace(first, '2026-01-02 * "New"\n  Expenses:Food  1 EUR\n  Assets:Cash  -1 EUR')

    assert edits.entry_text(second) == (
        '2026-01-03 * "Renamed"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR'
    )
    assert edits.entry_text(first).startswith('2026-01-02 * "New"')
    assert not edits.appended
    edits.append("2026-01-05 open Assets:New EUR")
    assert edits.appended


FULL = (
    HEAD
    + '2026-01-02 * "Shop"\n  Expenses:Food  1 EUR ; note\n  Assets:Cash  -1 EUR\n'
    + '2026-01-03 * "Last"\n  Expenses:Food  2 EUR\n  Assets:Cash  -2 EUR\n'
)


def left_out_edits(source: str, filled: dict[int, tuple[int, ...]]) -> tuple[SourceEdits, str]:
    """Edits of `source`, where the last transaction leaves amounts out, and its identity."""
    ledger, index = codec().read(FULL)
    return edits_of(source, replace(index, filled=filled)), ledger.transactions[1].id


def test_a_left_out_line_is_the_posting_it_stands_for() -> None:
    source = FULL.replace("Assets:Cash  -2 EUR", "Assets:Cash")
    ledger = codec().read(FULL)[0]
    edits, identity = left_out_edits(source, {1: (0, 1)})

    entry = edits.transaction(identity, ledger.transactions[1])

    assert [node.account for node in edits.postings(identity, entry)] == [
        "Expenses:Food",
        "Assets:Cash",
    ]


def test_a_line_worked_out_as_zero_is_not_one_of_the_postings() -> None:
    source = FULL.replace("  Assets:Cash  -2 EUR\n", "  Assets:Cash  -2 EUR\n  Expenses:Spare\n")
    ledger = codec().read(FULL)[0]
    edits, identity = left_out_edits(source, {1: (0, 1)})

    entry = edits.transaction(identity, ledger.transactions[1])

    assert [node.account for node in edits.postings(identity, entry)] == [
        "Expenses:Food",
        "Assets:Cash",
    ]
    assert len(entry.postings) == 3


def test_without_a_record_of_left_out_amounts_every_line_is_a_posting() -> None:
    source = FULL.replace("Assets:Cash  -2 EUR", "Assets:Cash")
    ledger = codec().read(FULL)[0]
    edits = edits_of(source, codec().read(FULL)[1])

    # The index of a journal without left-out amounts cannot match a line without a currency.
    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.transaction(ledger.transactions[1].id, ledger.transactions[1])
    plain = edits_of(FULL)
    entry = plain.transaction(ledger.transactions[1].id, ledger.transactions[1])
    assert [node.account for node in plain.postings(ledger.transactions[1].id, entry)] == [
        "Expenses:Food",
        "Assets:Cash",
    ]


@pytest.mark.parametrize(
    "filled",
    [
        {1: (0, 2)},  # a written line is not there
        {1: (0, 1, 1)},  # more postings than the transaction has
        {1: (1, 0)},  # the postings of another account
        {1: (0,)},  # fewer postings than the transaction has
        {1: (0, 0)},  # a line written in full cannot stand for two postings
    ],
    ids=["missing-line", "too-many", "swapped", "too-few", "repeated-written-line"],
)
def test_origins_that_do_not_fit_the_text_are_refused(filled: dict[int, tuple[int, ...]]) -> None:
    ledger = codec().read(FULL)[0]
    edits, identity = left_out_edits(FULL, filled)

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.transaction(identity, ledger.transactions[1])


SAME = (
    HEAD
    + '2026-01-03 * "Same"\n  Expenses:Food  2 EUR\n  Expenses:Food  -1 EUR\n'
    + "  Assets:Cash  -1 EUR\n"
)


@pytest.mark.parametrize(
    ("filled", "found"),
    [((0, 1, 2), True), ((0, 0, 2), False), ((1, 1, 2), False)],
    ids=["each-once", "first-twice", "second-twice"],
)
def test_a_line_written_in_full_is_one_posting_exactly(
    filled: tuple[int, ...], found: bool
) -> None:
    ledger, index = codec().read(SAME)
    edits = edits_of(
        SAME.replace("Assets:Cash  -1 EUR", "Assets:Cash"), replace(index, filled={0: filled})
    )
    identity = ledger.transactions[0].id

    if found:
        edits.transaction(identity, ledger.transactions[0])
    else:
        with pytest.raises(LedgerError, match="crud_lossless"):
            edits.transaction(identity, ledger.transactions[0])


def test_a_written_currency_must_be_the_postings_currency() -> None:
    ledger = codec().read(FULL)[0]
    edits, identity = left_out_edits(
        FULL.replace("Assets:Cash  -2 EUR", "Assets:Cash USD"), {1: (0, 1)}
    )

    with pytest.raises(LedgerError, match="crud_lossless"):
        edits.transaction(identity, ledger.transactions[1])
