"""Incomes split into category lines: recognition, building, journal editing."""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader
from journal_fixtures import review_external_fixture

from app.domain.ledger import (
    BANK_FEES,
    EPOCH,
    Account,
    Category,
    ExpenseLine,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    lines_remaining,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal

DAY = "2026-01-10"
STAMP = "2026-01-10T12:34:56"
SALARY, BONUS, GIFT = "Income:Salary", "Income:Bonus", "Income:Gift"
CASH = "Assets:Cash"


def ledger(*, inactive: tuple[str, ...] = ()) -> Ledger:
    return Ledger(
        accounts=(Account(CASH, "Cash", "USD", EPOCH),),
        categories=tuple(
            Category(identifier, identifier, EPOCH, identifier not in inactive)
            for identifier in (SALARY, BONUS, GIFT, BANK_FEES, "Expenses:Food")
        ),
    )


def entry(*postings: Posting) -> Transaction:
    return Transaction("synthetic", date(2026, 1, 10), STAMP, "", "Synthetic", postings, "income")


def usd(account: str, amount: str) -> Posting:
    return Posting(account, Decimal(amount), "USD")


def line(category: str, amount: str) -> ExpenseLine:
    return ExpenseLine(category, Decimal(amount))


# -- recognition -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("postings", "lines", "fee"),
    [
        # One line, with and without a fee: unchanged.
        ([(CASH, "5"), (SALARY, "-5")], [SALARY], None),
        ([(CASH, "5"), (SALARY, "-6"), (BANK_FEES, "1")], [SALARY], BANK_FEES),
        # Several lines, with and without a fee.
        ([(CASH, "5"), (SALARY, "-3"), (BONUS, "-2")], [SALARY, BONUS], None),
        (
            [(CASH, "2950"), (SALARY, "-2500"), (BONUS, "-500"), (BANK_FEES, "50")],
            [SALARY, BONUS],
            BANK_FEES,
        ),
        # The fee may stand anywhere, and so may the account.
        (
            [(BANK_FEES, "1"), (SALARY, "-3"), (CASH, "5"), (BONUS, "-3")],
            [SALARY, BONUS],
            BANK_FEES,
        ),
        ([(SALARY, "-3"), (BONUS, "-2"), (CASH, "5")], [SALARY, BONUS], None),
        # A zero line is a retained annotation carrier, not a category.
        ([(CASH, "5"), (SALARY, "-5"), (BONUS, "0")], [SALARY, BONUS], None),
        ([(CASH, "5"), (BONUS, "0"), (SALARY, "-5")], [BONUS, SALARY], None),
        # Any expense category is a fee, whatever the fee settings say.
        ([(CASH, "5"), (SALARY, "-6"), ("Expenses:Food", "1")], [SALARY], "Expenses:Food"),
    ],
)
def test_income_recognition_matrix(
    postings: list[tuple[str, str]], lines: list[str], fee: str | None
) -> None:
    details = ledger().cashflow_details(entry(*(usd(a, v) for a, v in postings)))
    assert details.kind == "income"
    assert [item.account for item in details.lines] == lines
    assert (details.commission.account if details.commission else None) == fee
    assert details.account.account == CASH and details.amount == details.account.amount
    assert details.category.account == next(
        item.account for item in details.lines if item.amount != 0
    )
    assert all(item.amount != 0 for item in details.visible_lines)


@pytest.mark.parametrize(
    "postings",
    [
        # Two fees.
        [(CASH, "5"), (SALARY, "-7"), (BANK_FEES, "1"), ("Expenses:Food", "1")],
        # A refund with an income: another shape (#121, #122).
        [(CASH, "5"), (SALARY, "-7"), ("Expenses:Food", "-2")],
        [(CASH, "5"), ("Expenses:Food", "-5")],
        # A positive income line.
        [(CASH, "5"), (SALARY, "-7"), (BONUS, "2")],
        # Nothing but zero lines.
        [(CASH, "5"), (SALARY, "0"), (BANK_FEES, "5")],
        # Another kind of counterpart.
        [(CASH, "5"), (SALARY, "-3"), ("Equity:Other", "-2")],
    ],
)
def test_other_income_shapes_stay_readonly(postings: list[tuple[str, str]]) -> None:
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(entry(*(usd(a, v) for a, v in postings)))


# -- building ----------------------------------------------------------------------------


def build(lines: list[ExpenseLine], fee: str = "0", **extra: object) -> Transaction:
    options: dict[str, object] = {"today": date(2026, 3, 1), "fee": Decimal(fee), **extra}
    return ledger(inactive=tuple(options.pop("inactive", ()))).income_lines(  # type: ignore[arg-type]
        CASH,
        lines,
        "",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        **options,  # type: ignore[arg-type]
    )


def test_postings_are_account_then_lines_then_fee() -> None:
    transaction = build([line(BONUS, "500"), line(SALARY, "2500")], "50")
    assert transaction.kind == "income"
    assert [(p.account, p.amount) for p in transaction.postings] == [
        (CASH, Decimal("2950")),
        (BONUS, Decimal("-500")),
        (SALARY, Decimal("-2500")),
        (BANK_FEES, Decimal("50")),
    ]


@pytest.mark.parametrize("fee", ["0", "1"])
@pytest.mark.parametrize("mode", ["added", "deducted"])
def test_single_line_matches_the_classic_builder(fee: str, mode: str) -> None:
    classic = ledger().incoming(
        CASH,
        SALARY,
        Decimal("10"),
        "Payer",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        "income",
        today=date(2026, 3, 1),
        fee=Decimal(fee),
        fee_mode=mode,
    )
    principal = Decimal("10") + Decimal(fee) if mode == "added" else Decimal("10")
    built = ledger().income_lines(
        CASH,
        [line(SALARY, str(principal))],
        "Payer",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        today=date(2026, 3, 1),
        fee=Decimal(fee),
    )
    credit = principal - Decimal(fee)
    assert classic == built
    assert [(p.account, p.amount) for p in classic.postings][:2] == [
        (CASH, credit),
        (SALARY, -principal),
    ]


@pytest.mark.parametrize(
    ("lines", "fee", "message", "extra"),
    [
        ([], "0", "incoming_category", {}),
        ([line(SALARY, "0")], "0", "incoming_amount", {}),
        ([line(SALARY, "-1")], "0", "incoming_amount", {}),
        ([line(SALARY, "1"), line(SALARY, "2")], "0", "split_duplicate", {}),
        ([line("Expenses:Food", "1")], "0", "incoming_category", {}),
        ([line("Income:Unknown", "1")], "0", "incoming_category", {}),
        ([line(SALARY, "1"), line(BONUS, "1")], "0", "incoming_category", {"inactive": (BONUS,)}),
        # The fee must leave something to arrive.
        ([line(SALARY, "5")], "5", "commission_amount", {}),
        ([line(SALARY, "5")], "6", "commission_amount", {}),
        ([line(SALARY, "5")], "-1", "commission_amount", {}),
        ([line(SALARY, "5")], "1", "incoming_category", {"fee_category": SALARY}),
        ([line(SALARY, "5")], "1", "incoming_category", {"inactive": (BANK_FEES,)}),
    ],
)
def test_invalid_income_lines_are_refused(
    lines: list[ExpenseLine], fee: str, message: str, extra: dict[str, object]
) -> None:
    with pytest.raises(LedgerError, match=message):
        build(lines, fee, **extra)


def test_account_and_date_are_checked() -> None:
    day, stamp = date(2026, 1, 10), datetime.fromisoformat(STAMP)
    with pytest.raises(LedgerError, match="incoming_choose_account"):
        ledger().income_lines("Assets:None", [line(SALARY, "1")], "", day, stamp, "x")
    with pytest.raises(LedgerError, match="incoming_date"):
        ledger().income_lines(
            CASH, [line(SALARY, "1")], "", date(2026, 4, 1), stamp, "x", today=date(2026, 3, 1)
        )


def test_remaining_amount_adds_the_fee_to_the_total() -> None:
    amounts = [Decimal("2500"), Decimal("400")]
    assert lines_remaining(Decimal("2950"), Decimal("50"), amounts, "income") == 100
    assert lines_remaining(Decimal("2950"), Decimal("0"), amounts, "income") == 50
    assert lines_remaining(Decimal("2950"), Decimal("50"), [Decimal("3001")], "income") == -1
    # An expense total already holds its fee.
    assert lines_remaining(Decimal("2950"), Decimal("50"), amounts, "expense") == 0


# -- journal -----------------------------------------------------------------------------


async def seeded(path: Path) -> Journal:
    journal = Journal(DesktopFolder(str(path), FILENAME), today=lambda: date(2026, 3, 1))
    await journal.load()
    await journal.create_account("Cash", "Synthetic cash", "USD", opened=EPOCH)
    for name in ("Salary", "Bonus", "Gift"):
        await journal.create_category(name, f"Synthetic {name}", root="Income", opened=EPOCH)
    await journal.create_category("Food", "Synthetic food", opened=EPOCH)
    await journal.create_category("Other-Fees", "Synthetic fees", opened=EPOCH)
    await journal.create_category("Bank-Fees", "Synthetic bank fees", opened=EPOCH)
    return journal


async def add(
    journal: Journal,
    lines: list[tuple[str, str]] | None,
    total: str,
    *,
    fee: str = "0",
    kind: str = "income",
    category: str = "",
    **extra: object,
) -> Transaction:
    await journal.add_incoming(
        CASH,
        category,
        total,
        "",
        DAY,
        kind,
        "Synthetic pay",
        STAMP,
        fee=fee,
        lines=lines,
        **extra,  # type: ignore[arg-type]
    )
    return journal.ledger.transactions[-1]


async def edit(
    journal: Journal,
    transaction: Transaction,
    lines: list[tuple[str, str]] | None,
    total: str,
    *,
    fee: str | None = None,
    category: str = "",
) -> None:
    await journal.edit_transaction(
        transaction.id,
        CASH,
        category,
        total,
        "",
        DAY,
        STAMP,
        transaction.narration,
        journal.source,
        fee=fee,
        lines=lines,
    )


def posting_lines(journal: Journal) -> list[str]:
    """The last entry's posting lines as written, trimmed of indentation."""
    block = next(
        block for block in reversed(journal.source.rstrip().split("\n\n")) if ' * "' in block
    )
    return [
        " ".join(text.split())
        for text in block.splitlines()
        if text.strip().split(" ")[0].split(":")[0] in {"Assets", "Income", "Expenses"}
    ]


def written(path: Path, journal: Journal, entry_text: str) -> str:
    (path / FILENAME).write_text(journal.source + entry_text, newline="")
    return journal.source


def test_split_income_is_written_as_native_postings_in_form_order(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "2500"), (BONUS, "500")], "2950", fee="50")
        assert transaction.kind == "income"
        assert posting_lines(journal) == [
            "Assets:Cash 2950 USD",
            "Income:Salary -2500 USD",
            "Income:Bonus -500 USD",
            "Expenses:Bank-Fees 50 USD",
        ]
        assert "textmoney-" not in journal.source
        assert not loader.load_string(journal.source)[1]
        await journal.load()
        saved = journal.ledger.transactions[-1]
        assert saved.kind == "income"
        details = journal.ledger.cashflow_details(saved)
        assert [p.account for p in details.lines] == [SALARY, BONUS]
        assert details.fee == 50 and details.amount == 2950

    asyncio.run(scenario())


def test_a_one_line_income_is_written_as_before(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        await add(journal, None, "100", fee="5", category=SALARY, fee_mode="deducted")
        assert posting_lines(journal) == [
            "Assets:Cash 95 USD",
            "Income:Salary -100 USD",
            "Expenses:Bank-Fees 5 USD",
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize("fee", ["0", "50"])
def test_lines_that_do_not_add_up_are_refused(tmp_path: Path, fee: str) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        before = journal.source
        # Without a fee the lines equal the total, with one they equal total plus fee.
        wrong = "2950" if fee == "0" else "3000"
        with pytest.raises(LedgerError, match="split_unassigned"):
            await add(journal, [(SALARY, "2500"), (BONUS, "500")], wrong, fee=fee)
        assert journal.source == before

    asyncio.run(scenario())


def test_lines_are_only_for_a_plain_income(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        before = journal.source
        for kind in ("reimbursement", "adjustment"):
            with pytest.raises(LedgerError, match="incoming_category"):
                await add(journal, [(SALARY, "1"), (BONUS, "1")], "2", kind=kind)
        assert journal.source == before

    asyncio.run(scenario())


def test_a_multi_line_income_is_classified_as_income(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        text = (
            f'\n{DAY} * "Hand written"\n  time: "10:00"\n'
            "  Income:Salary -2500 USD\n  Expenses:Bank-Fees 50 USD\n"
            "  Income:Bonus -500 USD\n  Assets:Cash 2950 USD\n"
        )
        (tmp_path / FILENAME).write_text(journal.source + text, newline="")
        await review_external_fixture(journal)
        transaction = journal.ledger.transactions[-1]
        assert transaction.kind == "income"
        assert journal.transaction_for_edit(transaction.id) == transaction

    asyncio.run(scenario())


def test_edit_changes_amounts_and_reorders_postings(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2")], "5")
        await edit(journal, transaction, [(BONUS, "1"), (SALARY, "4")], "5")
        assert posting_lines(journal) == [
            "Assets:Cash 5 USD",
            "Income:Bonus -1 USD",
            "Income:Salary -4 USD",
        ]
        await journal.load()
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_unchanged_edit_produces_identical_source(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2")], "4", fee="1")
        before = journal.source
        await edit(journal, transaction, [(SALARY, "3"), (BONUS, "2")], "4", fee="1")
        assert journal.source == before

    asyncio.run(scenario())


def test_hand_written_order_and_metadata_survive_an_edit(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        text = (
            f'\n{DAY} * "Hand written"\n  time: "10:00"\n  note: "keep"\n'
            "  Expenses:Bank-Fees 1 USD ; fee note\n"
            "  Income:Salary -3 USD ; first\n    tag: 1\n"
            "  Assets:Cash 4 USD\n"
            "  Income:Bonus -2 USD\n"
        )
        written(tmp_path, journal, text)
        await review_external_fixture(journal)
        transaction = journal.ledger.transactions[-1]
        await edit(journal, transaction, [(SALARY, "4"), (BONUS, "1")], "4", fee="1")
        assert posting_lines(journal) == [
            "Expenses:Bank-Fees 1 USD ; fee note",
            "Income:Salary -4 USD ; first",
            "Assets:Cash 4 USD",
            "Income:Bonus -1 USD",
        ]
        assert 'note: "keep"' in journal.source and "tag: 1" in journal.source
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_new_line_follows_the_last_line_and_new_fee_goes_last(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2")], "5")
        await edit(
            journal,
            transaction,
            [(SALARY, "3"), (BONUS, "2"), (GIFT, "1")],
            "5",
            fee="1",
        )
        lines = posting_lines(journal)
        assert [item.split()[0] for item in lines] == [
            CASH,
            SALARY,
            BONUS,
            GIFT,
            BANK_FEES,
        ]
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_fee_can_be_added_and_removed_by_an_edit(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2")], "5")
        await edit(journal, transaction, [(SALARY, "3"), (BONUS, "2")], "4", fee="1")
        assert posting_lines(journal)[-1] == "Expenses:Bank-Fees 1 USD"
        await edit(
            journal, journal.ledger.transactions[-1], [(SALARY, "3"), (BONUS, "2")], "5", fee="0"
        )
        assert len(posting_lines(journal)) == 3
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_annotated_removed_line_stays_at_zero_and_plain_one_disappears(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2"), (GIFT, "1")], "6")
        text = journal.source.replace(
            "Income:Bonus -2 USD", 'Income:Bonus -2.00 USD ; receipt\n    kept: "yes"'
        )
        (tmp_path / FILENAME).write_text(text, newline="")
        await review_external_fixture(journal)
        await edit(journal, transaction, [(SALARY, "5")], "5")
        lines = posting_lines(journal)
        assert "Income:Gift" not in " ".join(lines)
        assert any(item.startswith("Income:Bonus 0") and "receipt" in item for item in lines)
        assert 'kept: "yes"' in journal.source
        assert not loader.load_string(journal.source)[1]
        # The zero line is hidden from the editor and survives a later save.
        saved = journal.ledger.transactions[-1]
        details = journal.ledger.cashflow_details(saved)
        assert saved.kind == "income"
        assert [item.account for item in details.visible_lines] == [SALARY]
        await edit(journal, saved, [(SALARY, "4")], "4")
        assert 'kept: "yes"' in journal.source

    asyncio.run(scenario())


def test_collapsing_to_one_category_matches_a_plain_income(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(SALARY, "3"), (BONUS, "2")], "4", fee="1")
        await edit(journal, transaction, None, "4", category=BONUS, fee="1")
        details = journal.ledger.cashflow_details(journal.ledger.transactions[-1])
        assert [item.account for item in details.lines] == [BONUS]
        assert details.account.amount == 4 and details.fee == 1
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_a_one_line_income_can_be_split_by_an_edit(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, None, "5", category=SALARY)
        await edit(journal, transaction, [(SALARY, "3"), (BONUS, "2")], "5")
        assert posting_lines(journal) == [
            "Assets:Cash 5 USD",
            "Income:Salary -3 USD",
            "Income:Bonus -2 USD",
        ]

    asyncio.run(scenario())


def test_lines_cannot_edit_a_reimbursement(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        receipt = await add(
            journal, None, "5", kind="adjustment", category="Equity:Balance-Adjustments"
        )
        before = journal.source
        with pytest.raises(LedgerError, match="crud_transaction_readonly"):
            await edit(journal, receipt, [(SALARY, "3"), (BONUS, "2")], "5")
        assert journal.source == before

    asyncio.run(scenario())
