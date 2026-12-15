"""Issue #104 Ledgermill experiment: binding, codec parity and span editing.

Skipped unless the experiment was built with ``uv run inv ledgermill-build``; the binding is
never a TextMoney dependency. Synthetic journals only.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from beancount import loader

from app.domain.ledger import LedgerError
from app.infrastructure.beancount_journal import JournalCodec
from experiments.ledgermill.tools.binding import import_binding

binding: Any = import_binding()
pytestmark = pytest.mark.skipif(binding is None, reason="run `uv run inv ledgermill-build` first")
codec_module: Any = import_binding("textmoney_ledgermill.codec")
editing: Any = import_binding("textmoney_ledgermill.editing")

TODAY = date(2026, 12, 15)
FIXTURES = Path(__file__).parent / "fixtures"
HEAD = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Гаманець"
2026-01-01 open Assets:Bank EUR
2026-01-01 open Expenses:Food
2026-01-01 open Equity:Opening-Balances

; a column-0 comment that belongs to nobody
2026-01-02 * "Café" "Croissant ☕" #trip ^receipt-1
  time: "09:00"
  user-key: "kept"
  Expenses:Food  2.50 EUR ; posting comment
  Assets:Cash   -2.50 EUR
  ; trailing indented comment

2026-01-03 custom "unknown-extension" "kept" 1.5 EUR
2026-01-04 * "Shop"
  Expenses:Food  (10.00 / 4) EUR
  Assets:Bank
"""


def parse_both(text: str) -> tuple[object, object]:
    results = []
    for codec in (
        JournalCodec(today=lambda: TODAY),
        codec_module.LedgermillCodec(today=lambda: TODAY),
    ):
        try:
            results.append(codec.parse(text))
        except LedgerError as exc:
            results.append(type(exc))
    return results[0], results[1]


def test_numbers_are_exact_strings_and_expressions_use_beancount_context() -> None:
    assert binding.number("=( 10 / 3 )") == Decimal("3.333333333333333333333333333")
    assert binding.number("=( - ( 1.10 + 2 ) )") == Decimal("-3.10")
    assert binding.number("4212.50").as_tuple().exponent == -2
    loaded = binding.load_text(HEAD)
    rows = loaded.postings()
    assert all(isinstance(row[3], str) for row in rows)
    assert binding.balances(rows)[("Assets:Bank", "EUR")] == Decimal("-2.50")


def test_syntax_pass_reports_byte_spans_metadata_tags_and_links_in_source_order() -> None:
    data = HEAD.encode()
    syntax = binding.load_text(HEAD).syntax(0)
    transaction = next(d for d in syntax["directives"] if d["kind"] == "transaction")
    assert data[transaction["span"][0] :].startswith('2026-01-02 * "Café"'.encode())
    assert transaction["tags"] == ["trip"] and transaction["links"] == ["receipt-1"]
    assert list(transaction["meta"]) == ["time", "user-key"]
    posting = transaction["postings"][0]
    assert data[posting["span"][0] : posting["span"][1]] == b"Expenses:Food  2.50 EUR"


def test_parser_panic_and_bom_become_explicit_results_not_crashes() -> None:
    crashed = binding.load_text('2026-01-01 * "x"\n  Assets:Cash (1 / 0) EUR\n  Assets:Bank\n')
    assert not crashed.syntax(0)["ok"]
    with_bom = binding.load_text("﻿" + HEAD).syntax(0)
    assert with_bom["ok"]
    first = with_bom["directives"][0]
    assert ("﻿" + HEAD).encode()[first["span"][0] :].startswith(b"2026-01-01 open")


def test_engine_panic_becomes_an_error_finding_not_an_exception() -> None:
    # Found by mutation fuzzing: the parser fork panics on a non-ASCII currency in an option.
    loaded = binding.load_text('option "operating_currency" "\ufeffEUR"\n')
    assert [finding["code"] for finding in binding.errors(loaded.findings())][:1] == [
        "engine-panic"
    ]
    assert loaded.postings() == []
    with pytest.raises(LedgerError):
        codec_module.LedgermillCodec(today=lambda: TODAY).parse(
            'option "operating_currency" "\ufeffEUR"\n'
        )


def long_expression(terms: int) -> str:
    chain = "+".join(["1"] * terms)
    return (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Assets:Bank EUR\n"
        f'2026-01-02 * "c"\n  Assets:Cash ({chain}) EUR\n  Assets:Bank\n'
    )


def test_a_deep_expression_does_not_overflow_the_syntax_pass() -> None:
    # Found by fuzzing: a flat chain of about 9,000 terms overflowed the 2 MiB stack of the thread
    # the syntax pass ran on and killed the process with SIGSEGV. The pass now has a 64 MiB stack.
    loaded = binding.load_text(long_expression(20_000))
    assert loaded.syntax(0)["ok"]
    assert binding.errors(loaded.findings()) == []


def test_a_line_over_the_limit_is_refused_explicitly_and_identically() -> None:
    # About 600 KB of `1+1+...` crashed the 64 MiB stack; lines over 256 KiB are refused instead.
    text = long_expression(150_000)
    loaded = binding.load_text(text)
    codes = [finding["code"] for finding in binding.errors(loaded.findings())]
    assert codes == ["input-refused"]
    assert not loaded.syntax(0)["ok"]
    reference, rows, path = both_ways(text)
    assert reference == rows and reference[0] == "refused"
    assert path.startswith("reference")
    detail = binding.load_text(text).syntax(0)["errors"][0][0]
    assert "262144" in detail and "refused" in detail
    assert binding.parse_syntax(text).syntax(0)["ok"] is False


def test_codec_matches_current_codec_on_compatibility_fixture() -> None:
    current, candidate = parse_both((FIXTURES / "compatibility.beancount").read_text())
    assert candidate == current


@pytest.mark.parametrize(
    "addition",
    [
        "2026-01-05 balance Assets:Cash 0 EUR\n",
        'plugin "beancount.plugins.auto_accounts"\n',
        '2026-01-05 * "Unbalanced"\n  Expenses:Food 1 EUR\n  Assets:Cash -2 EUR\n',
        '2026-01-05 * "Before open"\n  Expenses:Later 1 EUR\n  Assets:Cash\n'
        "2026-02-01 open Expenses:Later\n",
    ],
    ids=["balance", "plugin", "unbalanced", "account-not-open"],
)
def test_codec_refuses_what_textmoney_or_the_engine_cannot_trust(addition: str) -> None:
    source = (FIXTURES / "compatibility.beancount").read_text() + "\n" + addition
    with pytest.raises(LedgerError):
        codec_module.LedgermillCodec(today=lambda: TODAY).parse(source)


@pytest.fixture
def journal(tmp_path: Path) -> Path:
    path = tmp_path / "textmoney.beancount"
    path.write_bytes(HEAD.encode())
    return path


def unchanged_outside(before: bytes, after: bytes, start: int, end: int, new_length: int) -> bool:
    return before[:start] == after[:start] and before[end:] == after[start + new_length :]


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_edit_rewrites_only_the_directive_region(tmp_path: Path, newline: str) -> None:
    path = tmp_path / "textmoney.beancount"
    before = HEAD.replace("\n", newline).encode()
    path.write_bytes(before)
    editor = editing.SpanEditor.open(tmp_path, [path.name])
    ref = next(r for r in editor.directives(path.name) if "Croissant" in r.region)

    def rename(entry: Any) -> None:
        entry.narration = "Пиріжок 🥐"

    outcome = editor.edit(ref, rename)
    assert editor.commit(outcome) == [path.name]
    after = path.read_bytes()
    new_length = len(after) - (len(before) - (ref.end - ref.start))
    assert unchanged_outside(before, after, ref.start, ref.end, new_length)
    new_region = after[ref.start : ref.start + new_length]
    assert "Пиріжок 🥐".encode() in new_region and b"user-key" in new_region
    assert b"; trailing indented comment" in new_region and b"^receipt-1" in new_region
    if newline == "\r\n":
        assert b"\n" not in after.replace(b"\r\n", b"")
    assert not loader.load_string(after.decode())[1]


def test_delete_keeps_comments_valid_and_insert_appends(journal: Path) -> None:
    editor = editing.SpanEditor.open(journal.parent, [journal.name])
    before = journal.read_bytes()
    ref = next(r for r in editor.directives(journal.name) if "Croissant" in r.region)
    outcome = editor.replace(ref, None)
    editor.commit(outcome)
    after = journal.read_bytes()
    assert b"Croissant" not in after
    assert b"\n; posting comment\n; trailing indented comment\n" in after
    assert after[: ref.start] == before[: ref.start] and after.endswith(before[ref.end :])
    assert not loader.load_string(after.decode())[1]
    outcome = editor.insert(
        journal.name, '2026-01-06 * "New"\n  Expenses:Food 1 EUR\n  Assets:Cash'
    )
    editor.commit(outcome)
    assert journal.read_bytes().startswith(after)


def test_cost_inferred_and_unknown_directives_survive_unrelated_edits(journal: Path) -> None:
    journal.write_bytes(
        HEAD.encode()
        + b"2026-01-05 open Assets:Broker SYNA\n2026-01-05 open Income:Gains\n"
        + b'2026-01-06 * "Buy"\n  Assets:Broker 2 SYNA {10.00 EUR}\n  Assets:Bank\n'
    )
    editor = editing.SpanEditor.open(journal.parent, [journal.name])
    before = journal.read_bytes()
    ref = next(r for r in editor.directives(journal.name) if '"Shop"' in r.region)
    outcome = editor.replace(ref, ref.region.replace('"Shop"', '"Market"'))
    editor.commit(outcome)
    after = journal.read_bytes()
    assert after.replace(b'"Market"', b'"Shop"') == before
    assert b'custom "unknown-extension"' in after and b"{10.00 EUR}" in after


def test_new_errors_are_refused_but_existing_ones_do_not_block_corrections(journal: Path) -> None:
    journal.write_bytes(
        HEAD.encode() + b'2026-01-07 * "Broken"\n  Expenses:Food 1 EUR\n  Assets:Cash -2 EUR\n'
    )
    editor = editing.SpanEditor.open(journal.parent, [journal.name])
    assert [finding.code for finding in editor.baseline] == ["unbalanced-transaction"]
    shop = next(r for r in editor.directives(journal.name) if '"Shop"' in r.region)
    editor.commit(editor.replace(shop, shop.region.replace('"Shop"', '"Market"')))
    broken = next(r for r in editor.directives(journal.name) if '"Broken"' in r.region)
    with pytest.raises(editing.EditError, match="unbalanced-transaction|account-not-open"):
        editor.replace(broken, broken.region.replace("Expenses:Food", "Expenses:Missing"))
    fixed = editor.replace(broken, broken.region.replace("-2 EUR", "-1 EUR"))
    assert [finding.code for finding in fixed.resolved] == ["unbalanced-transaction"]
    editor.commit(fixed)
    assert editor.baseline == []


def test_outside_changes_rebase_by_content_or_conflict(journal: Path) -> None:
    editor = editing.SpanEditor.open(journal.parent, [journal.name])
    ref = next(r for r in editor.directives(journal.name) if '"Shop"' in r.region)
    journal.write_bytes("; синхронізовано ззовні\n".encode() + journal.read_bytes())
    assert editor.reload() == [journal.name]
    moved = editor.replace(ref, ref.region.replace('"Shop"', '"Market"'))
    editor.commit(moved)
    assert journal.read_bytes().startswith("; синхронізовано ззовні\n".encode())
    stale = next(r for r in editor.directives(journal.name) if '"Market"' in r.region)
    journal.write_bytes(journal.read_bytes().replace(b'"Market"', b'"Elsewhere"'))
    with pytest.raises(editing.ConflictError):
        editor.commit(editor.replace(stale, stale.region.replace('"Market"', '"Again"')))
    editor.reload()
    with pytest.raises(editing.ConflictError):
        editor.replace(stale, stale.region.replace('"Market"', '"Again"'))


def test_failed_write_leaves_the_journal_untouched(
    journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = editing.SpanEditor.open(journal.parent, [journal.name])
    before = journal.read_bytes()
    ref = next(r for r in editor.directives(journal.name) if '"Shop"' in r.region)
    outcome = editor.replace(ref, ref.region.replace('"Shop"', '"Market"'))

    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(editing.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        editor.commit(outcome)
    assert journal.read_bytes() == before
    assert [p.name for p in journal.parent.iterdir()] == [journal.name]


# ---------------------------------------------------------------- variant E: Rust-built rows

rows_module: Any = import_binding("textmoney_ledgermill.codec_rows")

ROWS_JOURNAL = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
2026-01-01 open Assets:Bank EUR
2026-01-01 open Assets:Usd USD
2026-01-01 open Expenses:Food
2026-01-01 open Income:Pay
2026-01-01 open Equity:Opening-Balances

2026-01-02 * "Opening"
  Assets:Cash  100.00 EUR
  Equity:Opening-Balances  -100.00 EUR

2026-01-04 * "Later in the file, earlier by date" ^l1
  Expenses:Food  3.5 EUR
  Assets:Cash  -3.5 EUR

; comment above a transaction
; and another
2026-01-03 * "Shop" "Eggs" #a #b ^l1
  time: "07:05:09"
  note: 12.345 USD
  Expenses:Food  2.50 EUR
    tag: 7.1 CAD
  Assets:Cash   -2.50 EUR

2026-01-05 * "Salary"
  Assets:Bank  1000.000 EUR
  Income:Pay  -1000.000 EUR

2026-01-06 * "Exchange"
  Assets:Bank  -10.00 EUR @ 1.1050 USD
  Assets:Usd  11.05 USD

2026-01-07 * "Total price"
  Assets:Bank  -10.00 EUR @@ 11.00 USD
  Assets:Usd  11.00 USD
"""


def both_ways(text: str) -> tuple[Any, Any, str]:
    """Reference and rows codec outcomes (a ``Ledger`` or the refusal text) and the path taken."""
    results = []
    fast = rows_module.LedgermillRowsCodec(today=lambda: TODAY)
    for codec in (codec_module.LedgermillCodec(today=lambda: TODAY), fast):
        try:
            results.append(codec.parse(text))
        except LedgerError as exc:
            results.append(("refused", str(exc)))
    return results[0], results[1], fast.last_path


def test_rows_codec_equals_the_reference_exactly_and_takes_the_fast_path() -> None:
    reference, rows, path = both_ways(ROWS_JOURNAL)
    assert path == "fast"
    assert rows == reference
    # Equal is not enough: the same digits, exponents and signs, field by field.
    assert repr(rows) == repr(reference)
    assert [t.id for t in rows.transactions] == [t.id for t in reference.transactions]
    comment_line = ROWS_JOURNAL.splitlines().index("; comment above a transaction") + 1
    eggs = next(t for t in rows.transactions if t.narration == "Eggs")
    assert eggs.id.endswith(f"-line-{comment_line}")  # the id counts from the comment lines
    assert rows.currency_precisions == reference.currency_precisions
    current = JournalCodec(today=lambda: TODAY).parse(ROWS_JOURNAL)
    assert rows == current


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_rows_codec_equals_the_reference_on_crlf_and_the_compat_fixture(newline: str) -> None:
    for text in (ROWS_JOURNAL, (FIXTURES / "compatibility.beancount").read_text()):
        reference, rows, _ = both_ways(text.replace("\n", newline))
        assert repr(rows) == repr(reference)


@pytest.mark.parametrize(
    "addition",
    [
        '2026-01-08 * "Expression"\n  Expenses:Food  (10.00 / 4) EUR\n  Assets:Cash\n',
        '2026-01-08 * "Negated"\n  Expenses:Food  -(1 + 2) EUR\n  Assets:Cash  3 EUR\n',
        '2026-01-08 * "Zero"\n  Expenses:Food  -0.00 EUR\n  Assets:Cash  0.00 EUR\n',
        '2026-01-08 * "Long"\n  Expenses:Food  1234567890123456789012345678.90 EUR\n  Assets:Cash\n',  # noqa: E501
        '2026-01-08 * "Longer than the context"\n  Assets:Cash  -12345678901234567890123456789012.5 EUR\n  Assets:Bank  12345678901234567890123456789012.5 EUR\n',  # noqa: E501
        '2026-01-08 * "Bad time"\n  time: "25:00"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        '2026-01-08 * "Time kind"\n  time: 12\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        '2026-01-08 * "Inference"\n  Expenses:Food 1 EUR\n  Assets:Cash\n',
        '2026-01-08 * "Cost"\n  Assets:Usd 1 EUR {2 USD}\n  Assets:Cash\n',
        '2026-01-08 * "Four letters"\n  Assets:Cash 1 EURO\n  Assets:Bank\n',
        '2026-01-08 * "Duplicate meta"\n  a: 1\n  a: 2\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',  # noqa: E501
        '2026-01-08 * "Unbalanced"\n  Expenses:Food 1 EUR\n  Assets:Cash -2 EUR\n',
        '2026-01-08 * "Not open"\n  Expenses:Nope 1 EUR\n  Assets:Cash -1 EUR\n',
        "2026-01-08 balance Assets:Cash 96.5 EUR\n",
        "2026-01-08 close Assets:Usd\n",
        '2026-01-08 query "q" "SELECT 1"\n',
        '2026-13-45 * "Bad date"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n',
        'option "title" "x"\noption "operating_currency" "﻿EUR"\n',
        'plugin "beancount.plugins.auto_accounts"\n',
        '2026-01-08 custom "budget" Expenses:Food "monthly" 300 EUR\n',
        "2026-01-08 price EUR 1.1 USD\n2026-01-08 commodity EUR\n  precision: 3\n",
    ],
    ids=lambda text: text.splitlines()[0][:40],
)
def test_rows_codec_answers_exactly_like_the_reference_on_every_construct(addition: str) -> None:
    """Fast path where it is exact, the reference's own answer (or refusal) everywhere else."""
    reference, rows, path = both_ways(ROWS_JOURNAL + "\n" + addition)
    if isinstance(reference, tuple):
        assert rows == reference  # the same refusal text
    else:
        assert repr(rows) == repr(reference)
    assert path == "fast" or path.startswith("reference ("), path


def test_rows_codec_falls_back_visibly_and_never_silently() -> None:
    expression = (
        ROWS_JOURNAL
        + '\n2026-01-08 * "E"\n  Expenses:Food (10.00 / 4) EUR\n  Assets:Cash -2.50 EUR\n'
    )
    codec = rows_module.LedgermillRowsCodec(today=lambda: TODAY)
    codec.parse(expression)
    assert codec.last_path.startswith("reference (") and "expression" in (
        binding.load_text(expression, "textmoney.beancount", rows=True).irregular or ""
    )
    codec.parse(ROWS_JOURNAL)
    assert codec.last_path == "fast"


def test_rows_panic_and_engine_panic_are_contained_for_the_rows_path() -> None:
    for text in (
        'option "operating_currency" "﻿EUR"\n',
        '2026-01-01 * "x"\n  Assets:Cash (1 / 0) EUR\n  Assets:Bank\n',
    ):
        loaded = binding.load_text(text, "textmoney.beancount", rows=True)
        assert loaded.rows is None and loaded.irregular
        reference, rows, _ = both_ways(text)
        assert isinstance(rows, tuple) and rows == reference


def test_rows_timings_and_light_calls_agree_with_the_full_syntax_tree() -> None:
    loaded = binding.load_text(ROWS_JOURNAL, "textmoney.beancount", rows=True)
    assert [name for name, _ in loaded.timings()] == ["parse", "rows", "materialise"]
    syntax = loaded.syntax(0)
    assert loaded.syntax_status(0) == (True, [])
    assert loaded.spans(0) == [(d["kind"], d["line"], d["span"][0]) for d in syntax["directives"]]
    broken = binding.load_text('2026-01-01 * "x\n', "textmoney.beancount")
    ok, errors = broken.syntax_status(0)
    assert not ok and errors == [tuple(e) for e in broken.syntax(0)["errors"]]


def test_rows_numbers_are_decimal_text_never_floats() -> None:
    loaded = binding.load_text(ROWS_JOURNAL, "textmoney.beancount", rows=True)
    assert loaded.rows is not None
    for row in loaded.rows["transactions"]:
        for posting in row[5]:
            assert isinstance(posting[1], Decimal)
            assert all(
                value is None or isinstance(value, Decimal) for value in (posting[3], posting[5])
            )
    assert not any(
        isinstance(value, float)
        for row in loaded.rows["transactions"]
        for posting in row[5]
        for value in posting
    )


@pytest.mark.parametrize("year", ["0000", "0001"])
def test_a_date_the_engine_accepts_but_python_cannot_hold_is_a_refusal(year: str) -> None:
    # Found by fuzzing: `0000-01-01` made both codecs raise a bare ValueError ("year 0 is out of
    # range") instead of the LedgerError every other refusal uses. Year 1 is the first valid year.
    text = f"{year}-01-01 open Assets:Cash EUR\n"
    reference, rows, _ = both_ways(text)
    if year == "0000":
        assert reference == rows and reference[0] == "refused"
    else:
        assert reference == rows and not isinstance(reference, tuple)


def test_syntax_errors_come_back_in_source_order_every_time() -> None:
    # Found by fuzzing: two unbalanced `pushtag` lines were reported in hash order, so the first
    # error (and the line the codecs name) changed from run to run on identical input.
    text = HEAD + "pushtag #t\npushtag #u\n"
    first_lines = set()
    for _ in range(60):
        errors = binding.load_text(text).syntax(0)["errors"]
        assert [e[1] for e in errors] == sorted(e[1] for e in errors)
        first_lines.add(errors[0][3])
    assert len(first_lines) == 1


def test_running_the_passes_one_after_the_other_gives_the_same_result() -> None:
    # `parallel=False` exists because the Android emulator ran the two passes 3x slower side by
    # side than one after the other; the answer must not depend on the schedule.
    parallel, sequential = (
        rows_module.LedgermillRowsCodec(today=lambda: TODAY),
        rows_module.LedgermillRowsCodec(today=lambda: TODAY, parallel=False),
    )
    text = ROWS_JOURNAL
    assert parallel.parse(text) == sequential.parse(text)
    assert parallel.last_path == sequential.last_path == "fast"
    first, second = binding.load_text(text), binding.load_text(text, parallel=False)
    assert first.syntax(0) == second.syntax(0) and first.findings() == second.findings()
    assert first.rows == second.rows
