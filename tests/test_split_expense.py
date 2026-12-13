"""Expenses split into category lines: recognition, building, journal editing and links."""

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
    FeeRule,
    Ledger,
    LedgerError,
    Posting,
    Transaction,
    lines_remaining,
    reconcile_lines,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal

DAY = "2026-01-10"
STAMP = "2026-01-10T12:34:56"
FOOD, HOME, CAFE, TAXI = (f"Expenses:{name}" for name in ("Food", "Home", "Cafe", "Taxi"))
NARROW = FeeRule((BANK_FEES, "Expenses:Other-Fees"), BANK_FEES)


def ledger(*, accounts: tuple[Account, ...] | None = None) -> Ledger:
    return Ledger(
        accounts=accounts or (Account("Assets:Cash", "Cash", "USD", EPOCH),),
        categories=tuple(
            Category(identifier, identifier, EPOCH)
            for identifier in (FOOD, HOME, CAFE, TAXI, BANK_FEES, "Expenses:Other-Fees")
        ),
    )


def entry(*postings: Posting) -> Transaction:
    return Transaction(
        "synthetic",
        date(2026, 1, 10),
        STAMP,
        "",
        "Synthetic",
        postings,
        "expense",
    )


def usd(account: str, amount: str) -> Posting:
    return Posting(account, Decimal(amount), "USD")


# -- recognition -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("postings", "rule", "lines", "fee"),
    [
        # One line, with and without a fee.
        ([(FOOD, "5"), ("Assets:Cash", "-5")], FeeRule(), [FOOD], None),
        ([(FOOD, "5"), ("Assets:Cash", "-6"), (BANK_FEES, "1")], FeeRule(), [FOOD], BANK_FEES),
        # Two lines whose last is not a fee category.
        ([(FOOD, "3"), (HOME, "2"), ("Assets:Cash", "-5")], FeeRule(), [FOOD, HOME], None),
        # Two lines and a fee, three lines and a fee.
        (
            [(FOOD, "3"), (HOME, "2"), ("Assets:Cash", "-6"), (BANK_FEES, "1")],
            FeeRule(),
            [FOOD, HOME],
            BANK_FEES,
        ),
        (
            [(FOOD, "3"), (HOME, "2"), (CAFE, "1"), ("Assets:Cash", "-7"), (BANK_FEES, "1")],
            FeeRule(),
            [FOOD, HOME, CAFE],
            BANK_FEES,
        ),
        # A fee category that is not the last expense posting is an ordinary line.
        (
            [(BANK_FEES, "1"), (FOOD, "4"), ("Assets:Cash", "-5")],
            FeeRule(),
            [BANK_FEES, FOOD],
            None,
        ),
        # A plain bank charge is one category line, not a fee without a purchase.
        ([(BANK_FEES, "5"), ("Assets:Cash", "-5")], FeeRule(), [BANK_FEES], None),
        # The account may come first or in the middle.
        ([("Assets:Cash", "-5"), (FOOD, "3"), (HOME, "2")], FeeRule(), [FOOD, HOME], None),
        ([(FOOD, "3"), ("Assets:Cash", "-5"), (HOME, "2")], FeeRule(), [FOOD, HOME], None),
        # Unnarrowed branches: only the default counts. Another category is a line.
        (
            [(FOOD, "3"), ("Assets:Cash", "-4"), ("Expenses:Other-Fees", "1")],
            FeeRule(),
            [FOOD, "Expenses:Other-Fees"],
            None,
        ),
        # No default and unnarrowed branches: nothing is a fee.
        (
            [(FOOD, "3"), ("Assets:Cash", "-4"), (BANK_FEES, "1")],
            FeeRule(default=None),
            [FOOD, BANK_FEES],
            None,
        ),
        # Narrowed branches: any category inside them counts.
        (
            [(FOOD, "3"), ("Assets:Cash", "-4"), ("Expenses:Other-Fees", "1")],
            NARROW,
            [FOOD],
            "Expenses:Other-Fees",
        ),
        # A zero-valued retained line stays a line and does not carry the amount.
        (
            [(FOOD, "5"), (HOME, "0"), ("Assets:Cash", "-5")],
            FeeRule(),
            [FOOD, HOME],
            None,
        ),
    ],
)
def test_expense_recognition_matrix(
    postings: list[tuple[str, str]], rule: FeeRule, lines: list[str], fee: str | None
) -> None:
    details = ledger().cashflow_details(entry(*(usd(a, v) for a, v in postings)), rule)
    assert details.kind == "expense"
    assert [line.account for line in details.lines] == lines
    assert (details.commission.account if details.commission else None) == fee
    assert details.amount == sum((line.amount for line in details.lines), Decimal(0))
    assert details.category.account == next(
        line.account for line in details.lines if line.amount != 0
    )


@pytest.mark.parametrize(
    "postings",
    [
        # A negative expense line.
        [(FOOD, "7"), (HOME, "-2"), ("Assets:Cash", "-5")],
        # A non-expense counterpart.
        [(FOOD, "3"), ("Income:Salary", "2"), ("Assets:Cash", "-5")],
    ],
)
def test_unsupported_expense_shapes_stay_readonly(postings: list[tuple[str, str]]) -> None:
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(entry(*(usd(a, v) for a, v in postings)))


def test_two_currencies_and_prices_stay_readonly() -> None:
    mixed = entry(usd(FOOD, "3"), Posting(HOME, Decimal("2"), "EUR"), usd("Assets:Cash", "-5"))
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(mixed)
    priced = entry(
        usd(FOOD, "3"),
        Posting(HOME, Decimal("2"), "USD", unit_price=Decimal("1"), price_currency="EUR"),
        usd("Assets:Cash", "-5"),
    )
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(priced)


def test_income_keeps_one_category_and_an_optional_fee() -> None:
    details = ledger().cashflow_details(
        entry(usd("Assets:Cash", "5"), usd("Income:Salary", "-6"), usd(BANK_FEES, "1"))
    )
    assert details.kind == "income" and len(details.lines) == 1 and details.fee == 1
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(
            entry(
                usd("Assets:Cash", "5"),
                usd("Income:Salary", "-3"),
                usd("Income:Other", "-2"),
            )
        )


# -- building ----------------------------------------------------------------------------


def build(lines: list[ExpenseLine], fee: str = "0", **extra: object) -> Transaction:
    return ledger().expense_lines(
        "Assets:Cash",
        lines,
        "",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        today=date(2026, 3, 1),
        fee=Decimal(fee),
        **extra,  # type: ignore[arg-type]
    )


def test_postings_are_lines_then_account_then_fee() -> None:
    transaction = build([ExpenseLine(HOME, Decimal("2")), ExpenseLine(FOOD, Decimal("3"))], "1")
    assert [(p.account, p.amount) for p in transaction.postings] == [
        (HOME, 2),
        (FOOD, 3),
        ("Assets:Cash", -6),
        (BANK_FEES, 1),
    ]


def test_single_line_matches_the_classic_builder() -> None:
    classic = ledger().expense(
        "Assets:Cash",
        FOOD,
        Decimal("5"),
        "",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        today=date(2026, 3, 1),
        fee=Decimal("1"),
    )
    assert build([ExpenseLine(FOOD, Decimal("5"))], "1") == classic


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([], "Expense amount must be greater than zero."),
        ([ExpenseLine(FOOD, Decimal("0"))], "Expense amount must be greater than zero."),
        ([ExpenseLine(FOOD, Decimal("-1"))], "Expense amount must be greater than zero."),
        ([ExpenseLine(FOOD, Decimal("1.001"))], "at most 2 decimals"),
        (
            [ExpenseLine(FOOD, Decimal("1")), ExpenseLine(FOOD, Decimal("2"))],
            "split_duplicate",
        ),
        ([ExpenseLine("Expenses:Missing", Decimal("1"))], "explicitly created"),
        ([ExpenseLine("Income:Salary", Decimal("1"))], "explicitly created"),
    ],
)
def test_invalid_lines_are_refused(lines: list[ExpenseLine], message: str) -> None:
    with pytest.raises(LedgerError, match=message):
        build(lines)


def test_inactive_category_and_negative_fee_are_refused() -> None:
    base = ledger()
    inactive = Ledger(
        accounts=base.accounts,
        categories=(Category(FOOD, "Food", EPOCH, active=False), Category(HOME, "Home", EPOCH)),
    )
    with pytest.raises(LedgerError, match="crud_inactive"):
        inactive.expense_lines(
            "Assets:Cash",
            [ExpenseLine(FOOD, Decimal("1"))],
            "",
            date(2026, 1, 10),
            datetime.fromisoformat(STAMP),
            "x",
            today=date(2026, 3, 1),
        )
    with pytest.raises(LedgerError, match="commission_amount"):
        build([ExpenseLine(FOOD, Decimal("1"))], "-1")


def test_remaining_amount_counts_the_fee_inside_the_total() -> None:
    assert lines_remaining(Decimal("502"), Decimal("2"), [Decimal("320"), Decimal("167.5")]) == (
        Decimal("12.5")
    )
    assert lines_remaining(Decimal("10"), Decimal("0"), []) == 10
    assert lines_remaining(Decimal("10"), Decimal("0"), [Decimal("11")]) == -1


# -- reconciliation ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "reuse", "removed"),
    [
        (["a", "b"], ["a", "b"], (0, 1), ()),
        (["a", "b"], ["b", "a"], (1, 0), ()),
        (["a"], ["a", "c"], (0, None), ()),
        (["a", "b", "c"], ["a", "c"], (0, 2), (1,)),
        # A changed category keeps its line by position.
        (["a", "b"], ["a", "x"], (0, 1), ()),
        (["a", "b"], ["x", "b"], (0, 1), ()),
        (["a", "b", "c"], ["c", "x"], (2, 0), (1,)),
        ([], ["a"], (None,), ()),
        (["a", "a"], ["a", "a"], (0, 1), ()),
    ],
)
def test_reconcile_lines(
    old: list[str], new: list[str], reuse: tuple[int | None, ...], removed: tuple[int, ...]
) -> None:
    plan = reconcile_lines(old, new)
    assert (plan.reuse, plan.removed) == (reuse, removed)


# -- journal -----------------------------------------------------------------------------


async def seeded(path: Path) -> Journal:
    journal = Journal(DesktopFolder(str(path), FILENAME), today=lambda: date(2026, 3, 1))
    await journal.load()
    await journal.create_account("Cash", "Synthetic cash", "USD", opened=EPOCH)
    await journal.create_account("Euro", "Synthetic euro", "EUR", opened=EPOCH)
    for name in ("Food", "Home", "Cafe", "Taxi"):
        await journal.create_category(name, f"Synthetic {name}", opened=EPOCH)
    await journal.create_category("Other-Fees", "Synthetic fees", opened=EPOCH)
    return journal


async def add(
    journal: Journal,
    lines: list[tuple[str, str]],
    total: str,
    *,
    fee: str = "0",
    fee_category: str = BANK_FEES,
) -> Transaction:
    await journal.add_expense(
        "Assets:Cash",
        "",
        total,
        "",
        DAY,
        "Synthetic split",
        STAMP,
        fee=fee,
        fee_category=fee_category,
        lines=lines,
    )
    return journal.ledger.transactions[-1]


async def edit(
    journal: Journal,
    transaction: Transaction,
    lines: list[tuple[str, str]] | None,
    total: str,
    *,
    fee: str | None = None,
    fee_category: str | None = None,
    account: str = "Assets:Cash",
    category: str = "",
) -> None:
    await journal.edit_transaction(
        transaction.id,
        account,
        category,
        total,
        "",
        DAY,
        STAMP,
        transaction.narration,
        journal.source,
        fee=fee,
        fee_category=fee_category,
        lines=lines,
    )


def posting_lines(journal: Journal) -> list[str]:
    """The last entry's posting lines as written, trimmed of indentation."""
    entry = next(
        block for block in reversed(journal.source.rstrip().split("\n\n")) if ' * "' in block
    )
    return [
        " ".join(line.split())
        for line in entry.splitlines()
        if line.strip().split(" ")[0].split(":")[0] in {"Assets", "Expenses"}
    ]


def test_split_is_written_as_native_postings_in_form_order(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(CAFE, "12.50"), (FOOD, "320"), (HOME, "167.50")], "500")
        assert transaction.kind == "expense"
        assert posting_lines(journal) == [
            "Expenses:Cafe 12.50 USD",
            "Expenses:Food 320 USD",
            "Expenses:Home 167.50 USD",
            "Assets:Cash -500.00 USD",
        ]
        assert "textmoney-" not in journal.source
        assert not loader.load_string(journal.source)[1]
        await journal.load()
        assert [p.account for p in journal.ledger.transactions[-1].postings][:3] == [
            CAFE,
            FOOD,
            HOME,
        ]

    asyncio.run(scenario())


def test_fee_is_inside_the_total_and_written_last(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        await add(journal, [(FOOD, "3"), (HOME, "2")], "6", fee="1")
        assert posting_lines(journal) == [
            "Expenses:Food 3 USD",
            "Expenses:Home 2 USD",
            "Assets:Cash -6 USD",
            "Expenses:Bank-Fees 1 USD",
        ]
        details = journal.ledger.cashflow_details(journal.ledger.transactions[-1])
        assert details.fee == 1 and details.amount == 5
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


@pytest.mark.parametrize("fee", ["0", "1"])
def test_lines_that_do_not_add_up_to_the_total_are_refused(tmp_path: Path, fee: str) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        before = journal.source
        with pytest.raises(LedgerError, match="split_unassigned"):
            await add(journal, [(FOOD, "3"), (HOME, "2")], "5.50", fee=fee)
        assert journal.source == before

    asyncio.run(scenario())


def test_edit_changes_amounts_and_reorders_postings(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2")], "5")
        await edit(journal, transaction, [(HOME, "1"), (FOOD, "4")], "5")
        assert posting_lines(journal) == [
            "Expenses:Home 1 USD",
            "Expenses:Food 4 USD",
            "Assets:Cash -5 USD",
        ]
        await journal.load()
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_unchanged_edit_produces_identical_source(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2")], "6", fee="1")
        before = journal.source
        await edit(journal, transaction, [(FOOD, "3"), (HOME, "2")], "6", fee="1")
        assert journal.source == before

    asyncio.run(scenario())


def test_hand_written_order_survives_an_unchanged_edit(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        text = journal.source + (
            f'\n{DAY} * "Hand written"\n  time: "10:00"\n'
            "  Assets:Cash -5 USD\n  Expenses:Food 3 USD ; keep\n  Expenses:Home 2 USD\n"
        )
        (tmp_path / FILENAME).write_text(text, newline="")
        await review_external_fixture(journal)
        transaction = journal.ledger.transactions[-1]
        assert transaction.kind == "expense"
        await journal.edit_transaction(
            transaction.id,
            "Assets:Cash",
            "",
            "5",
            "",
            DAY,
            "2026-01-10T10:00:00",
            "Hand written",
            journal.source,
            lines=[(FOOD, "3"), (HOME, "2")],
        )
        assert posting_lines(journal) == [
            "Assets:Cash -5 USD",
            "Expenses:Food 3 USD ; keep",
            "Expenses:Home 2 USD",
        ]

    asyncio.run(scenario())


def test_new_line_follows_the_last_line_and_new_fee_goes_last(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2")], "5")
        await edit(
            journal,
            transaction,
            [(FOOD, "3"), (HOME, "2"), (CAFE, "1")],
            "7",
            fee="1",
            fee_category=BANK_FEES,
        )
        lines = posting_lines(journal)
        assert [line.split()[0] for line in lines] == [
            FOOD,
            HOME,
            CAFE,
            "Assets:Cash",
            BANK_FEES,
        ]
        assert "Expenses:Bank-Fees" in {c.id for c in journal.ledger.categories}
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_annotated_removed_line_stays_at_zero_and_plain_one_disappears(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2"), (CAFE, "1")], "6")
        text = journal.source.replace(
            "Expenses:Home 2 USD", 'Expenses:Home 2.00 USD ; receipt\n    kept: "yes"'
        )
        (tmp_path / FILENAME).write_text(text, newline="")
        await review_external_fixture(journal)
        await edit(journal, transaction, [(FOOD, "5")], "5")
        lines = posting_lines(journal)
        assert "Expenses:Cafe" not in " ".join(lines)
        assert any(
            line.startswith("Expenses:Home 0 USD ; receipt") or "Home 0" in line for line in lines
        )
        assert 'kept: "yes"' in journal.source
        assert not loader.load_string(journal.source)[1]
        # The zero line is hidden from the editor and survives a later save.
        saved = journal.ledger.transactions[-1]
        details = journal.ledger.cashflow_details(saved)
        assert [line.account for line in details.visible_lines] == [FOOD]
        await edit(journal, saved, [(FOOD, "4")], "4")
        assert 'kept: "yes"' in journal.source

    asyncio.run(scenario())


def test_collapsing_to_one_category_matches_a_plain_purchase(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2")], "6", fee="1")
        await edit(journal, transaction, None, "6", category=HOME, fee="1")
        details = journal.ledger.cashflow_details(journal.ledger.transactions[-1])
        assert [line.account for line in details.lines] == [HOME]
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_edit_uses_the_rule_the_form_opened_with(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(
            journal, [(FOOD, "3")], "4", fee="1", fee_category="Expenses:Other-Fees"
        )
        # Under the default rule the fee is a second line, under a narrowed one it is the fee.
        assert [line.account for line in journal.ledger.cashflow_details(transaction).lines] == [
            FOOD,
            "Expenses:Other-Fees",
        ]
        await edit(journal, transaction, [(FOOD, "3"), ("Expenses:Other-Fees", "1")], "4")
        assert len(journal.ledger.transactions[-1].postings) == 3
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


def test_reimbursement_may_reference_any_line_category(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        transaction = await add(journal, [(FOOD, "3"), (HOME, "2")], "5")
        for category in (HOME, FOOD):
            await journal.add_incoming(
                "Assets:Cash",
                category,
                "1",
                "",
                DAY,
                "reimbursement",
                "Refund",
                STAMP,
                related_expense=transaction.id,
                expected_source=journal.source,
            )
        with pytest.raises(LedgerError, match="incoming_reference"):
            await journal.add_incoming(
                "Assets:Cash",
                CAFE,
                "1",
                "",
                DAY,
                "reimbursement",
                "Refund",
                STAMP,
                related_expense=transaction.id,
                expected_source=journal.source,
            )
        await journal.load()
        assert {t.related_expense for t in journal.ledger.transactions[1:]} == {transaction.id}

    asyncio.run(scenario())


def test_hand_written_split_is_an_expense_not_external(tmp_path: Path) -> None:
    async def scenario() -> None:
        journal = await seeded(tmp_path)
        text = journal.source + (
            f'\n{DAY} * "Hand written"\n  time: "10:00"\n'
            "  Expenses:Food 3 USD\n  Expenses:Home 2 USD\n  Assets:Cash -5 USD\n"
        )
        (tmp_path / FILENAME).write_text(text, newline="")
        await review_external_fixture(journal)
        transaction = journal.ledger.transactions[-1]
        assert transaction.kind == "expense"
        assert journal.expense_for_edit(transaction.id) == transaction

    asyncio.run(scenario())
