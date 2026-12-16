"""Issue #104, experiment 4: source-preserving edits on TextMoney's real editing workflows.

Every workflow runs TextMoney's own ``Journal`` operation on a synthetic journal. That gives the
journal text the app writes today. The same change is then replayed on the *original bytes* with
the experiment's ``SpanEditor`` (the directives that differ, as byte spans), and checked against:

* official Beancount (no errors, same balances per account and currency),
* the current and the experimental codecs (all three build the same domain ``Ledger``),
* the original bytes (every line outside the edited directives survives, in order, LF and CRLF),
* the engine (no problem is introduced; stale references rebase by content or are refused).

``SpanEditor`` output is not required to equal the current ``Journal`` bytes: where it does not,
that is recorded, and known problems of the current editor are documented, not copied. Skipped
unless the experiment is built (``uv run inv ledgermill-build``). Synthetic data only.
"""

import asyncio
import difflib
import json
import os
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from beancount import loader
from beancount.core import data
from journal_fixtures import decorate_transaction

from app.domain.ledger import ADJUSTMENTS, BANK_FEES, LedgerError
from app.infrastructure.beancount_journal import JournalCodec, transaction_time
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from experiments.ledgermill.tools.binding import import_binding

binding: Any = import_binding()
pytestmark = pytest.mark.skipif(binding is None, reason="run `uv run inv ledgermill-build` first")
codec_module: Any = import_binding("textmoney_ledgermill.codec")
rows_module: Any = import_binding("textmoney_ledgermill.codec_rows")
editing: Any = import_binding("textmoney_ledgermill.editing")

TODAY = date(2026, 3, 1)
OPENED = date(2026, 1, 1)
BALANCE_DATE = date(2026, 1, 2)
STAMP = "2026-01-05T12:00:00+02:00"
REPORT = os.environ.get("LEDGERMILL_EDITING_REPORT")
RECORDS: list[dict[str, Any]] = []


def today() -> date:
    return TODAY


# ---------------------------------------------------------------- oracles and helpers


def bean_errors(text: str) -> list[object]:
    return list(loader.load_string(text)[1])


def bean_balances(text: str) -> dict[tuple[str, str], Decimal]:
    entries, errors, _ = loader.load_string(text)
    assert not errors, errors
    totals: dict[tuple[str, str], Decimal] = {}
    for entry in entries:
        if isinstance(entry, data.Transaction):
            for posting in entry.postings:
                units = posting.units
                assert units is not None and units.number is not None
                key = (posting.account, units.currency)
                totals[key] = totals.get(key, Decimal(0)) + units.number
    return {key: value for key, value in totals.items() if value}


def domain_ledgers(text: str) -> tuple[Any, Any, Any]:
    """The current, baseline-binding and Rust-rows codecs' ledgers; all must agree."""
    current = JournalCodec(today=today).parse(text)
    baseline = codec_module.LedgermillCodec(today=today).parse(text)
    fast = rows_module.LedgermillRowsCodec(today=today)
    rows = fast.parse(text)
    assert fast.last_path == "fast", fast.last_path
    return current, baseline, rows


def ledger_balances(ledger: Any) -> dict[tuple[str, str], Decimal]:
    totals: dict[tuple[str, str], Decimal] = {}
    for transaction in ledger.transactions:
        for posting in transaction.postings:
            key = (posting.account, posting.currency)
            totals[key] = totals.get(key, Decimal(0)) + posting.amount
    return {key: value for key, value in totals.items() if value}


def convert_newlines(text: str, newline: str) -> bytes:
    return text.replace("\r\n", "\n").replace("\n", newline).encode("utf-8")


# ---------------------------------------------------------------- the replay harness


class Replay:
    """The result of applying a ``Journal`` change to the original bytes with ``SpanEditor``."""

    def __init__(self, before: bytes, after: bytes, touched: list[tuple[int, int]]) -> None:
        self.before, self.after, self.touched = before, after, touched
        self.introduced: list[object] = []
        self.operations: list[str] = []


def replay(
    root: Path, before: str, after: str, *, newline: str = "\n", light: bool = True
) -> Replay:
    """Apply what changed between two journal texts as span edits, in order, validating each."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / FILENAME
    original = convert_newlines(before, newline)
    path.write_bytes(original)
    editor = editing.SpanEditor.open(root, [FILENAME], light=light, rows=light)
    old = editor.directives(FILENAME)
    new = editing.SpanEditor({FILENAME: convert_newlines(after, newline)}).directives(FILENAME)
    matcher = difflib.SequenceMatcher(
        None, [r.region for r in old], [r.region for r in new], autojunk=False
    )
    result = Replay(original, b"", [])
    shift = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        result.touched += [(old[i].start, old[i].end) for i in range(i1, i2)]
        texts = [new[j].region for j in range(j1, j2)]
        paired = min(i2 - i1, len(texts))
        for k in range(paired):
            ref = editor.directives(FILENAME)[i1 + shift + k]
            outcome = editor.replace(ref, texts[k])
            result.introduced += outcome.introduced
            editor.commit(outcome)
            result.operations.append(f"replace {ref.kind}")
        for _ in range(paired, i2 - i1):
            ref = editor.directives(FILENAME)[i1 + shift + paired]
            outcome = editor.replace(ref, None)
            result.introduced += outcome.introduced
            editor.commit(outcome)
            result.operations.append(f"delete {ref.kind}")
        for k in range(paired, len(texts)):
            refs = editor.directives(FILENAME)
            at = i1 + shift + k - 1
            anchor = refs[at] if 0 <= at < len(refs) - 1 else None
            outcome = editor.insert(FILENAME, texts[k], after=anchor)
            result.introduced += outcome.introduced
            editor.commit(outcome)
            result.operations.append("insert")
        shift += len(texts) - (i2 - i1)
    result.after = path.read_bytes()
    assert editor.reload() == []
    return result


def untouched_lines_survive(result: Replay) -> None:
    """Every line of the original outside the edited directives is still there, in order."""
    before = result.before.splitlines(keepends=True)
    after = result.after.splitlines(keepends=True)
    starts = [0]
    for line in before:
        starts.append(starts[-1] + len(line))
    edited = {
        index
        for index in range(len(before))
        if any(start < starts[index + 1] and starts[index] < end for start, end in result.touched)
    }
    matched: set[int] = set()
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    for block in matcher.get_matching_blocks():
        matched.update(range(block.a, block.a + block.size))
    lost = [index for index in range(len(before)) if index not in edited | matched]
    assert not lost, f"lines changed outside the edited directives: {[before[i] for i in lost]}"


# ---------------------------------------------------------------- production workflows

BASE = "Assets:Bank"


def journal_in(directory: Path) -> Journal:
    return Journal(DesktopFolder(str(directory), FILENAME), today=today)


async def base_journal(directory: Path) -> Journal:
    journal = journal_in(directory)
    await journal.load()
    await journal.create_account(
        "Bank", "Bank", "UAH", "1000", opened=OPENED, opening_date=BALANCE_DATE
    )
    await journal.create_account("Cash", "Cash", "UAH", opened=OPENED)
    await journal.create_account(
        "Euro", "Euro", "EUR", "50", opened=OPENED, opening_date=BALANCE_DATE
    )
    await journal.create_category("Food", "Food", opened=OPENED)
    await journal.create_category("Transport", "Transport", opened=OPENED)
    await journal.create_category("Work:Salary", "Salary", root="Income", opened=OPENED)
    await journal.add_expense(BASE, "Expenses:Food", "30", "Shop", "2026-01-05", "Groceries", STAMP)
    await journal.add_expense(
        "Assets:Cash", "Expenses:Transport", "12.50", "Bus", "2026-01-06", "Ticket", STAMP
    )
    return journal


def named(journal: Journal, narration: str) -> Any:
    return next(t for t in journal.ledger.transactions if t.narration == narration)


async def decorated_journal(directory: Path) -> Journal:
    """The base journal where one expense carries a comment, metadata, a tag and a link."""
    journal = await base_journal(directory)
    target = named(journal, "Groceries")
    time = transaction_time(target.timestamp)
    text = decorate_transaction(
        journal,
        target.id,
        lambda rendered: rendered.replace(
            '"Shop" "Groceries"', '"Shop" "Groceries" #weekly ^receipt-7'
        ).replace(
            f'  time: "{time}"',
            f'  time: "{time}"\n  receipt: "Synthetic"\n  ; keep this transaction comment',
        ),
    )
    text += '\n2026-01-09 event "synthetic" "kept as is"\n; a trailing column-0 comment\n'
    (directory / FILENAME).write_text(text, newline="")
    await journal.load()
    return journal


Operation = Callable[[Journal], Awaitable[object]]


async def edit_amount_and_date(journal: Journal) -> None:
    target = named(journal, "Groceries")
    await journal.edit_transaction(
        target.id, BASE, "Expenses:Food", "45.20", "Shop", "2026-01-07", STAMP, "Groceries",
        journal.source,
    )  # fmt: skip


async def change_category_and_account(journal: Journal) -> None:
    target = named(journal, "Ticket")
    await journal.edit_transaction(
        target.id, BASE, "Expenses:Food", "12.50", "Bus", "2026-01-06", STAMP, "Ticket",
        journal.source,
    )  # fmt: skip


async def split_expense(journal: Journal) -> None:
    await journal.add_expense(
        BASE, "Expenses:Food", "30", "Market", "2026-01-08", "Split", STAMP,
        lines=[("Expenses:Food", "20"), ("Expenses:Transport", "10")],
    )  # fmt: skip


async def split_income(journal: Journal) -> None:
    await journal.create_category("Work:Bonus", "Bonus", root="Income", opened=OPENED)
    await journal.add_incoming(
        BASE, "Income:Work:Salary", "100", "Employer", "2026-01-08", "income", "Pay split", STAMP,
        lines=[("Income:Work:Salary", "60"), ("Income:Work:Bonus", "40")],
    )  # fmt: skip


async def transfer_same_currency(journal: Journal) -> None:
    await journal.save_transfer(
        BASE, "Assets:Cash", "100", "0", BANK_FEES, "added", "2026-01-08", STAMP, "Move", "",
        journal.source,
    )  # fmt: skip


async def transfer_cross_currency(journal: Journal) -> None:
    await journal.save_transfer(
        BASE, "Assets:Euro", "100", "0", BANK_FEES, "added", "2026-01-08", STAMP, "Exchange", "",
        journal.source, destination_amount="2.40",
    )  # fmt: skip


async def transfer_with_fee(journal: Journal) -> None:
    await journal.save_transfer(
        BASE, "Assets:Cash", "100", "1.50", BANK_FEES, "added", "2026-01-08", STAMP, "Move+fee", "",
        journal.source,
    )  # fmt: skip


async def reimbursement(journal: Journal) -> None:
    expense = named(journal, "Groceries")
    await journal.add_incoming(
        BASE, "Expenses:Food", "10", "Friend", "2026-01-09", "reimbursement", "Share", STAMP,
        related_expense=expense.id,
    )  # fmt: skip


async def adjustment(journal: Journal) -> None:
    await journal.add_incoming(
        "Assets:Cash", ADJUSTMENTS, "5", "", "2026-01-09", "adjustment", "Fix", STAMP
    )


async def opening_balance(journal: Journal) -> None:
    await journal.create_account(
        "Savings", "Savings", "UAH", "250", opened=OPENED, opening_date=BALANCE_DATE
    )


async def open_account(journal: Journal) -> None:
    await journal.create_account("Wallet", "Wallet", "UAH", opened=date(2026, 1, 3))


async def deactivate_account(journal: Journal) -> None:
    await journal.edit_account("Assets:Cash", "Cash", None, False, journal.source)


async def rename_account_and_opening(journal: Journal) -> None:
    await journal.edit_account(BASE, "Main bank", "1500", True, journal.source)


async def budget_create(journal: Journal) -> None:
    await journal.save_budget(
        "Expenses:Food", date(2026, 1, 1), "monthly", "300", "UAH", journal.source
    )


async def budget_edit(journal: Journal) -> None:
    await budget_create(journal)
    identifier = journal.ledger.budgets[0].id
    await journal.save_budget(
        "Expenses:Food", date(2026, 1, 1), "weekly", "80", "UAH", journal.source,
        identifier=identifier,
    )  # fmt: skip


async def budget_delete(journal: Journal) -> None:
    await budget_create(journal)
    await journal.delete_budget(journal.ledger.budgets[0].id, journal.source)


async def delete_transaction(journal: Journal) -> None:
    await journal.delete_transaction(named(journal, "Ticket").id, journal.source)


async def delete_unused_category(journal: Journal) -> None:
    await journal.create_category("Spare", "Spare", opened=OPENED)
    await journal.delete_category("Expenses:Spare", journal.source)


async def set_operating_currencies(journal: Journal) -> None:
    await journal.set_operating_currencies("UAH EUR", journal.source)


async def edit_decorated(journal: Journal) -> None:
    await edit_amount_and_date(journal)


async def delete_decorated(journal: Journal) -> None:
    await journal.delete_transaction(named(journal, "Groceries").id, journal.source)


WORKFLOWS: dict[str, tuple[Callable[[Path], Awaitable[Journal]], Operation]] = {
    "edit amount and date": (base_journal, edit_amount_and_date),
    "change category and account": (base_journal, change_category_and_account),
    "split expense": (base_journal, split_expense),
    "split income": (base_journal, split_income),
    "same-currency transfer": (base_journal, transfer_same_currency),
    "cross-currency transfer": (base_journal, transfer_cross_currency),
    "transfer with fee": (base_journal, transfer_with_fee),
    "reimbursement": (base_journal, reimbursement),
    "adjustment": (base_journal, adjustment),
    "opening balance with a new account": (base_journal, opening_balance),
    "open an account": (base_journal, open_account),
    "deactivate an account (textmoney-active)": (base_journal, deactivate_account),
    "rename account and change its opening balance": (base_journal, rename_account_and_opening),
    "create a budget": (base_journal, budget_create),
    "edit a budget": (base_journal, budget_edit),
    "delete a budget": (base_journal, budget_delete),
    "delete a transaction": (base_journal, delete_transaction),
    "delete an unused category": (base_journal, delete_unused_category),
    "set operating currencies": (base_journal, set_operating_currencies),
    "edit a transaction with comment, tag, link and metadata": (decorated_journal, edit_decorated),
    "delete a transaction with comment, tag, link and metadata": (
        decorated_journal,
        delete_decorated,
    ),
}


def production(tmp_path: Path, name: str) -> tuple[str, str]:
    """The journal text before and after TextMoney's own operation."""
    setup, operation = WORKFLOWS[name]
    tmp_path.mkdir(parents=True, exist_ok=True)

    async def scenario() -> tuple[str, str]:
        journal = await setup(tmp_path)
        before = journal.source
        await operation(journal)
        return before, journal.source

    return asyncio.run(scenario())


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("name", list(WORKFLOWS))
def test_workflow_replayed_as_span_edits(tmp_path: Path, name: str, newline: str) -> None:
    before, after = _produce(tmp_path, name)
    assert not bean_errors(before), "the starting journal must be valid"
    result = replay(tmp_path / "span", before, after, newline=newline)
    produced = result.after.decode("utf-8")
    # No problem is introduced, and the engine and Beancount accept the result.
    assert result.introduced == []
    assert bean_errors(produced.replace("\r\n", "\n")) == [], name
    # Bytes outside the edited directives are untouched; line endings never change.
    untouched_lines_survive(result)
    if newline == "\r\n":
        assert b"\n" not in result.after.replace(b"\r\n", b"")
    # Accounting: the three codecs agree, and the balances equal Beancount's and today's.
    normalised = produced.replace("\r\n", "\n")
    current, baseline, rows = domain_ledgers(normalised)
    assert current == baseline == rows
    assert ledger_balances(rows) == bean_balances(normalised)
    assert not bean_errors(after), "the current editor's output must be valid Beancount"
    expected = domain_ledgers(after)[0]
    assert ledger_balances(rows) == ledger_balances(expected)
    # The domain model of the result equals what TextMoney's own editor produced.
    assert [t.narration for t in rows.transactions] == [t.narration for t in expected.transactions]
    assert rows.accounts == expected.accounts and rows.budgets == expected.budgets
    RECORDS.append(
        {
            "workflow": name,
            "newline": "crlf" if newline == "\r\n" else "lf",
            "operations": result.operations,
            "bytes_equal_to_current_editor": normalised == after,
            "beancount_clean": True,
        }
    )


def _produce(tmp_path: Path, name: str) -> tuple[str, str]:
    return production(tmp_path / "production", name)


def test_decorated_transaction_keeps_comment_tag_link_and_metadata(tmp_path: Path) -> None:
    before, after = _produce(tmp_path, "edit a transaction with comment, tag, link and metadata")
    result = replay(tmp_path / "span", before, after)
    text = result.after.decode()
    kept_lines = (
        "#weekly",
        "^receipt-7",
        'receipt: "Synthetic"',
        "; keep this transaction comment",
        '2026-01-09 event "synthetic" "kept as is"',
        "; a trailing column-0 comment",
    )
    for kept in kept_lines:
        assert kept in text, kept
    assert "45.20 UAH" in text and "Expenses:Food 30 UAH" not in text
    # Deleting it keeps the comments (moved to column 0): the journal stays valid Beancount.
    before, after = _produce(
        tmp_path / "again", "delete a transaction with comment, tag, link and metadata"
    )
    result = replay(tmp_path / "span-delete", before, after)
    kept = result.after.decode()
    assert "; keep this transaction comment" in kept and "Groceries" not in kept
    assert bean_errors(kept) == []
    assert JournalCodec(today=today).parse(kept) == rows_module.LedgermillRowsCodec(
        today=today
    ).parse(kept)


# ---------------------------------------------------------------- repeated, stale and refused edits


def test_repeated_edits_stay_valid_and_exact(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    (root / FILENAME).write_bytes(before.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True, rows=True)
    original = before.encode()
    amount = "30"
    for step in range(1, 7):
        ref = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
        new_amount = f"{30 + step}"
        outcome = editor.replace(ref, ref.region.replace(f"{amount} UAH", f"{new_amount} UAH"))
        assert outcome.introduced == ()
        editor.commit(outcome)
        amount = new_amount
        current = (root / FILENAME).read_bytes()
        assert bean_errors(current.decode()) == []
        # Everything before and after the one directive is still the original bytes.
        assert current[: ref.start] == original[: ref.start]
        assert current.endswith(original[ref.end :])
    ledger = rows_module.LedgermillRowsCodec(today=today).convert(
        editor.loaded, editor.files[FILENAME].decode()
    )
    assert (
        next(t for t in ledger.transactions if t.narration == "Groceries").postings[0].amount == 36
    )
    # Delete, then add the same directive back: the file is the original apart from separators.
    ref = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    editor.commit(editor.replace(ref, None))
    assert b"Groceries" not in (root / FILENAME).read_bytes()
    editor.commit(editor.insert(FILENAME, ref.region.replace("36 UAH", "30 UAH")))
    restored = (root / FILENAME).read_bytes().splitlines()
    assert all(line in restored for line in original.splitlines())


def test_stale_reference_after_an_outside_change(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    path = root / FILENAME
    path.write_bytes(before.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    target = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    # 1. An unrelated outside change: the directive is found again by its bytes, and edited.
    path.write_bytes(path.read_bytes() + b'\n2026-02-01 event "outside" "added elsewhere"\n')
    assert editor.reload() == [FILENAME]
    editor.commit(editor.replace(target, target.region.replace("30 UAH", "31 UAH")))
    assert b"added elsewhere" in path.read_bytes() and b"31 UAH" in path.read_bytes()
    # 2. The outside change touched the directive itself: refused, nothing is written.
    stale = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    path.write_bytes(path.read_bytes().replace(b"31 UAH", b"99 UAH"))
    snapshot = path.read_bytes()
    editor.reload()
    with pytest.raises(editing.ConflictError):
        editor.replace(stale, stale.region.replace("31 UAH", "32 UAH"))
    assert path.read_bytes() == snapshot
    # 3. The directive now exists twice: ambiguous, refused.
    current = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    path.write_bytes(path.read_bytes() + b"\n" + current.region.encode())
    editor.reload()
    with pytest.raises(editing.ConflictError):
        editor.replace(current, current.region.replace("99 UAH", "98 UAH"))


def test_change_between_validation_and_write_is_refused(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "delete a transaction")
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    path = root / FILENAME
    path.write_bytes(before.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    ref = next(r for r in editor.directives(FILENAME) if '"Ticket"' in r.region)
    outcome = editor.replace(ref, None)
    path.write_bytes(path.read_bytes() + b"; written by another app\n")
    changed = path.read_bytes()
    with pytest.raises(editing.ConflictError):
        editor.commit(outcome)
    assert path.read_bytes() == changed and b"Ticket" in changed


REFUSED: dict[str, Callable[[str], str]] = {
    "unbalanced": lambda region: region.replace("-30 UAH", "-31 UAH"),
    "unknown account": lambda region: region.replace("Expenses:Food", "Expenses:Missing"),
    "wrong currency for the account": lambda region: region.replace("30 UAH", "30 USD"),
    "broken syntax": lambda region: region.replace('"Shop"', '"Shop'),
    "date before the account opens": lambda region: region.replace("2026-01-05", "2025-12-01"),
}


@pytest.mark.parametrize("problem", list(REFUSED))
def test_edits_that_break_accounting_are_refused_without_writing(
    tmp_path: Path, problem: str
) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    path = root / FILENAME
    path.write_bytes(before.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    assert editor.baseline == []
    ref = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    broken = REFUSED[problem](ref.region)
    assert broken != ref.region
    with pytest.raises(editing.EditError):
        editor.replace(ref, broken)
    assert path.read_bytes() == before.encode()


def test_native_close_is_valid_beancount_but_refused_by_the_textmoney_codec(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "open an account")
    root = tmp_path
    (root / FILENAME).write_bytes(before.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    outcome = editor.insert(FILENAME, "2026-02-01 close Assets:Cash")
    editor.commit(outcome)
    text = (root / FILENAME).read_text()
    assert bean_errors(text) == []
    with pytest.raises(LedgerError, match="Unsupported accounting semantics"):
        JournalCodec(today=today).parse(text)
    with pytest.raises(LedgerError, match="Unsupported accounting semantics"):
        rows_module.LedgermillRowsCodec(today=today).parse(text)
    # A posting after the close is an engine error, so the edit that adds it is refused.
    with pytest.raises(editing.EditError):
        editor.insert(
            FILENAME,
            '2026-03-01 * "After close"\n  Expenses:Food 1.00 UAH\n  Assets:Cash -1.00 UAH',
        )


def test_comments_whitespace_encoding_and_missing_final_newline_survive(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    messy = (
        "﻿"  # byte order mark
        + before.replace('"Ticket"', '"Квиток 🚌"')
        + "\n\n   \n\t; tab-indented comment line\n"
        + '2026-02-01 event "x" "no final newline"'
    )
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    path = root / FILENAME
    path.write_bytes(messy.encode("utf-8"))
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    ref = next(r for r in editor.directives(FILENAME) if '"Groceries"' in r.region)
    editor.commit(editor.replace(ref, ref.region.replace("30 UAH", "30.10 UAH")))
    after = path.read_bytes()
    assert after.startswith("﻿".encode()) and "Квиток 🚌".encode() in after
    assert after.endswith(b'"no final newline"') and b"\n\n   \n\t; tab-indented" in after
    assert after.replace(b"30.10 UAH", b"30 UAH") == messy.encode("utf-8")


def test_mixed_line_endings_new_text_follows_the_dominant_ending(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    mixed = before.replace("\n", "\r\n", 1)  # one CRLF line in an otherwise LF file
    root = tmp_path / "span"
    root.mkdir(exist_ok=True)
    path = root / FILENAME
    path.write_bytes(mixed.encode())
    editor = editing.SpanEditor.open(root, [FILENAME], light=True)
    editor.commit(
        editor.insert(
            FILENAME, '2026-01-20 * "Late"\n  Expenses:Food 1.00 UAH\n  Assets:Bank -1.00 UAH'
        )
    )
    inserted = path.read_bytes()[len(mixed.encode()) :]
    assert b"\r" not in inserted and inserted.count(b"\n") >= 3


def test_multiple_files_edit_only_the_named_one(tmp_path: Path) -> None:
    before, _ = _produce(tmp_path, "edit amount and date")
    root = tmp_path / "span"
    root.mkdir()
    (root / "main.beancount").write_bytes(before.replace("\n", "\r\n").encode())
    (root / "part.beancount").write_bytes(b'; part\n2026-01-01 event "p" "included file"\n')
    editor = editing.SpanEditor.open(root, ["main.beancount", "part.beancount"], light=True)
    part_before = (root / "part.beancount").read_bytes()
    ref = next(r for r in editor.directives("main.beancount") if '"Groceries"' in r.region)
    editor.commit(editor.replace(ref, ref.region.replace("30 UAH", "31 UAH")))
    assert (root / "part.beancount").read_bytes() == part_before


PLAIN_NAMES = ["journal.txt", "journal.journal", "journal", "JOURNAL.TXT"]
PLAIN_BASE = (
    "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Equity:Opening-Balances\n"
    '2026-01-02 * "Opening"\n  Assets:Cash 10 EUR\n  Equity:Opening-Balances -10 EUR\n'
)


@pytest.mark.parametrize("name", PLAIN_NAMES)
def test_the_file_name_does_not_switch_validation_off_for_edits(tmp_path: Path, name: str) -> None:
    # Ledgermill reads only `.beancount` and `.bean` files with Beancount's rules and passes any
    # other name through a lax parser; the binding forces Beancount for every name, so an edit
    # that Beancount would refuse is refused for a `.txt` journal too, and a valid one is kept.
    (tmp_path / name).write_bytes(PLAIN_BASE.encode())
    editor = editing.SpanEditor.open(tmp_path, [name], light=True)
    assert editor.baseline == []
    opening = "  Equity:Opening-Balances"
    refused = {
        "account never opened": '2026-01-03 * "x"\n  Assets:Cash 1 EUR\n  Expenses:Nope -1 EUR',
        "used before it opens": f'2025-01-03 * "x"\n  Assets:Cash 1 EUR\n{opening} -1 EUR',
        "currency not allowed": f'2026-01-03 * "x"\n  Assets:Cash 1 USD\n{opening} -1 USD',
        "failed balance assertion": "2026-01-05 balance Assets:Cash 99 EUR",
    }
    for problem, text in refused.items():
        with pytest.raises(editing.EditError, match=f"at {name}:"):
            editor.insert(name, text)
        assert (tmp_path / name).read_bytes() == PLAIN_BASE.encode(), problem
    good = editor.insert(name, "2026-01-05 balance Assets:Cash 10 EUR")
    editor.commit(good)
    assert bean_errors((tmp_path / name).read_text()) == []


@pytest.mark.parametrize("name", PLAIN_NAMES)
def test_findings_of_a_journal_with_any_name_report_that_name(tmp_path: Path, name: str) -> None:
    broken = PLAIN_BASE + "2026-01-05 balance Assets:Cash 99 EUR\n"
    (tmp_path / name).write_bytes(broken.encode())
    editor = editing.SpanEditor.open(tmp_path, [name])
    assert [(item.code, item.file) for item in editor.baseline] == [("assertion-failed", name)]
    # The problem was already there, so an unrelated edit is allowed; the same file also needs
    # no `.beancount` name to be located by the editor.
    ref = next(r for r in editor.directives(name) if r.kind == "transaction")
    editor.commit(editor.replace(ref, ref.region.replace('"Opening"', '"Opening balance"')))
    assert b"Opening balance" in (tmp_path / name).read_bytes()


# ---------------------------------------------------------------- discrepancies, documented


DISCREPANCIES = {
    "indented comment after a column-0 comment": (
        "2026-01-01 open Assets:Cash UAH\n; column-0 comment\n  ; indented comment after it\n"
    ),
    "note before the account opens": (
        '2026-01-01 note Assets:Cash "early"\n2026-01-02 open Assets:Cash UAH\n'
    ),
    "total price that does not balance": (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Assets:Usd USD\n"
        '2026-01-02 * "x"\n  Assets:Cash -90 EUR @@ 100 USD\n  Assets:Usd 90 USD\n'
    ),
}


@pytest.mark.parametrize("name", list(DISCREPANCIES))
def test_documented_discrepancies_ledgermill_agrees_with_beancount(name: str) -> None:
    """The current engine is laxer than bean-check here; Ledgermill is not. Not production bugs
    fixed by this experiment: the current engine's answer is recorded, not asserted."""
    text = DISCREPANCIES[name]
    assert bean_errors(text), "Beancount rejects it"
    with pytest.raises(LedgerError):
        codec_module.LedgermillCodec(today=today).parse(text)
    try:
        JournalCodec(today=today).parse(text)
        current = "accepted"
    except LedgerError as exc:
        current = f"refused: {exc}"
    RECORDS.append({"discrepancy": name, "current_engine": current})


def test_span_delete_moves_an_inner_comment_to_column_zero_like_the_current_delete(
    tmp_path: Path,
) -> None:
    """Both deletes keep an inner comment at column 0, so the journal stays valid."""
    text = (
        "2026-01-01 open Assets:Cash UAH\n2026-01-01 open Expenses:Food\n\n"
        '2026-01-02 * "Lunch"\n  time: "12:00"\n  ; inner comment\n'
        "  Expenses:Food 5.00 UAH\n  Assets:Cash -5.00 UAH\n\n"
        '2026-01-03 event "x" "after"\n'
    )
    assert bean_errors(text) == []
    (tmp_path / FILENAME).write_text(text)
    editor = editing.SpanEditor.open(tmp_path, [FILENAME], light=True)
    ref = next(r for r in editor.directives(FILENAME) if r.kind == "transaction")
    editor.commit(editor.replace(ref, None))
    result = (tmp_path / FILENAME).read_text()
    assert "\n; inner comment\n" in result and "Lunch" not in result
    assert bean_errors(result) == []


@pytest.fixture(scope="module", autouse=True)
def write_report() -> Any:
    yield
    if REPORT and RECORDS:
        Path(REPORT).write_text(json.dumps(RECORDS, indent=2), encoding="utf-8")
