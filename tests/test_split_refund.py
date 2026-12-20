"""Refunds split into category lines: recognition, building, journal adding and editing.

Synthetic journals only; the journal tests run with the established reader and the engine.
"""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from beancount import loader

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
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal

NEW_ENGINE = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)
ENGINES = pytest.mark.parametrize(
    "engine", [False, pytest.param(True, marks=NEW_ENGINE)], ids=["codec", "ledgermill"]
)

CASH = "Assets:Cash"
FOOD, HOME, TRAVEL = "Expenses:Groceries", "Expenses:Household", "Expenses:Travel"
SALARY = "Income:Salary"
STAMP = "2026-01-10T12:34:56"
TODAY = date(2026, 6, 1)


def ledger(*, inactive: tuple[str, ...] = ()) -> Ledger:
    return Ledger(
        accounts=(Account(CASH, "Cash", ("USD",), EPOCH),),
        categories=tuple(
            Category(identifier, identifier, EPOCH, identifier not in inactive)
            for identifier in (FOOD, HOME, TRAVEL, SALARY, BANK_FEES)
        ),
    )


def entry(*postings: Posting, kind: str = "reimbursement") -> Transaction:
    return Transaction("synthetic", date(2026, 1, 10), STAMP, "", "Synthetic", postings, kind)


def usd(account: str, amount: str) -> Posting:
    return Posting(account, Decimal(amount), "USD")


def line(category: str, amount: str) -> ExpenseLine:
    return ExpenseLine(category, Decimal(amount))


# -- recognition -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("postings", "lines"),
    [
        # One line: the refund shape that was always editable.
        ([(CASH, "5"), (FOOD, "-5")], [FOOD]),
        ([(CASH, "30"), (FOOD, "-20"), (HOME, "-10")], [FOOD, HOME]),
        ([(CASH, "6"), (TRAVEL, "-1"), (FOOD, "-2"), (HOME, "-3")], [TRAVEL, FOOD, HOME]),
        # The account may stand anywhere; the lines keep the journal's order.
        ([(HOME, "-10"), (CASH, "30"), (FOOD, "-20")], [HOME, FOOD]),
        ([(HOME, "-10"), (FOOD, "-20"), (CASH, "30")], [HOME, FOOD]),
        # A zero line is a retained annotation carrier.
        ([(CASH, "5"), (FOOD, "-5"), (HOME, "0")], [FOOD, HOME]),
        ([(CASH, "5"), (HOME, "0"), (FOOD, "-5")], [HOME, FOOD]),
    ],
)
def test_refund_lines_are_the_expense_postings_in_journal_order(
    postings: list[tuple[str, str]], lines: list[str]
) -> None:
    transaction = entry(*(usd(a, v) for a, v in postings))
    details = ledger().cashflow_details(transaction)
    assert details.kind == "reimbursement"
    assert [p.account for p in details.lines] == lines
    assert details.commission is None
    assert details.fee == 0
    assert details.amount == details.account.amount
    assert details.account.account == CASH


def test_the_first_visible_line_is_the_category() -> None:
    details = ledger().cashflow_details(entry(usd(CASH, "5"), usd(HOME, "0"), usd(FOOD, "-5")))
    assert details.category.account == FOOD
    assert [p.account for p in details.visible_lines] == [FOOD]


@pytest.mark.parametrize(
    "postings",
    [
        # A refund with a fee (a positive expense) is not supported.
        [(CASH, "5"), (FOOD, "-6"), (BANK_FEES, "1")],
        [(CASH, "5"), (FOOD, "-3"), (HOME, "-3"), (BANK_FEES, "1")],
        # A refund together with income is another shape (#122).
        [(CASH, "5"), (SALARY, "-7"), (FOOD, "-2")],
        [(CASH, "5"), (FOOD, "-5"), (SALARY, "0")],
        # Another kind of counterpart.
        [(CASH, "5"), (FOOD, "-3"), ("Equity:Other", "-2")],
        # Nothing refunded.
        [(CASH, "5"), (FOOD, "0"), (BANK_FEES, "5")],
    ],
)
def test_other_refund_shapes_stay_readonly(postings: list[tuple[str, str]]) -> None:
    with pytest.raises(LedgerError, match="crud_transaction_readonly"):
        ledger().cashflow_details(entry(*(usd(a, v) for a, v in postings)))


def test_a_positive_expense_next_to_income_lines_is_still_a_fee_income() -> None:
    details = ledger().cashflow_details(
        entry(usd(CASH, "5"), usd(SALARY, "-6"), usd(BANK_FEES, "1"), kind="income")
    )
    assert details.kind == "income"


# -- building ----------------------------------------------------------------------------


def build(lines: list[ExpenseLine], **extra: object) -> Transaction:
    options: dict[str, object] = {"today": date(2026, 3, 1), **extra}
    return ledger(inactive=tuple(options.pop("inactive", ()))).reimbursement_lines(  # type: ignore[arg-type]
        CASH,
        lines,
        "",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        **options,  # type: ignore[arg-type]
    )


def test_postings_are_account_then_lines_in_form_order() -> None:
    transaction = build([line(HOME, "10"), line(FOOD, "20")])
    assert transaction.kind == "reimbursement"
    assert [(p.account, p.amount) for p in transaction.postings] == [
        (CASH, Decimal("30")),
        (HOME, Decimal("-10")),
        (FOOD, Decimal("-20")),
    ]


def test_a_one_line_refund_matches_the_classic_builder() -> None:
    classic = ledger().incoming(
        CASH,
        FOOD,
        Decimal("10"),
        "Payer",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        "reimbursement",
        today=date(2026, 3, 1),
    )
    built = ledger().reimbursement_lines(
        CASH,
        [line(FOOD, "10")],
        "Payer",
        date(2026, 1, 10),
        datetime.fromisoformat(STAMP),
        "synthetic",
        today=date(2026, 3, 1),
    )
    assert classic == built
    assert [(p.account, p.amount) for p in classic.postings] == [
        (CASH, Decimal("10")),
        (FOOD, Decimal("-10")),
    ]


@pytest.mark.parametrize(
    ("lines", "message", "extra"),
    [
        ([], "incoming_category", {}),
        ([line(FOOD, "0")], "incoming_amount", {}),
        ([line(FOOD, "-1")], "incoming_amount", {}),
        ([line(FOOD, "1"), line(FOOD, "2")], "split_duplicate", {}),
        ([line(SALARY, "1")], "incoming_category", {}),
        ([line("Expenses:Unknown", "1")], "incoming_category", {}),
        ([line(FOOD, "1"), line(HOME, "1")], "incoming_category", {"inactive": (HOME,)}),
    ],
)
def test_invalid_refund_lines_are_refused(
    lines: list[ExpenseLine], message: str, extra: dict[str, object]
) -> None:
    with pytest.raises(LedgerError, match=message):
        build(lines, **extra)


def test_account_and_date_are_checked() -> None:
    day, stamp = date(2026, 1, 10), datetime.fromisoformat(STAMP)
    with pytest.raises(LedgerError, match="incoming_choose_account"):
        ledger().reimbursement_lines("Assets:None", [line(FOOD, "1")], "", day, stamp, "x")
    with pytest.raises(LedgerError, match="incoming_date"):
        ledger().reimbursement_lines(
            CASH, [line(FOOD, "1")], "", date(2026, 4, 1), stamp, "x", today=date(2026, 3, 1)
        )
    with pytest.raises(LedgerError, match="crud_inactive"):
        replace_inactive = Ledger(
            accounts=(Account(CASH, "Cash", ("USD",), EPOCH, False),),
            categories=ledger().categories,
        )
        replace_inactive.reimbursement_lines(CASH, [line(FOOD, "1")], "", day, stamp, "x")


def test_the_lines_of_a_refund_add_up_to_the_total() -> None:
    amounts = [Decimal("20"), Decimal("5")]
    assert lines_remaining(Decimal("30"), Decimal("0"), amounts, "reimbursement") == 5
    assert lines_remaining(Decimal("25"), Decimal("0"), amounts, "reimbursement") == 0
    assert lines_remaining(Decimal("24"), Decimal("0"), amounts, "reimbursement") == -1


# -- journals ----------------------------------------------------------------------------

JOURNAL = """option "operating_currency" "EUR"

2026-01-01 open Assets:Bank EUR
2026-01-01 open Assets:Usd USD
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Expenses:Groceries
2026-01-01 open Expenses:Household
2026-01-01 open Expenses:Travel
2026-01-01 open Expenses:Bank-Fees
2026-01-01 open Income:Pay

2026-01-02 * "Opening" "Opening balance"
  Assets:Bank  500.00 EUR
  Equity:Opening-Balances  -500.00 EUR

2026-02-01 * "Local market" "Shopping" ^trip
  time: "10:00"
  Assets:Bank  -30.00 EUR
  Expenses:Groceries  20.00 EUR
  Expenses:Household  10.00 EUR

2026-02-02 * "Rail" "Ticket" ^ticket
  time: "10:00"
  Assets:Bank  -9.00 EUR
  Expenses:Travel  9.00 EUR

2026-03-01 * "Local market" "Refund" ^trip
  time: "11:00"
  note: "keep"
  Assets:Bank  30.00 EUR
  Expenses:Groceries  -20.00 EUR ; first
  Expenses:Household  -10.00 EUR
"""

GROCERIES, HOUSEHOLD, TRIP = "Expenses:Groceries", "Expenses:Household", "Expenses:Travel"
BANK = "Assets:Bank"
DAY = "2026-03-05"
WHEN = "2026-03-05T12:00:00"


async def opened(directory: Path, engine: bool, text: str = JOURNAL) -> Journal:
    (directory / FILENAME).write_bytes(text.encode())
    journal = Journal(
        DesktopFolder(str(directory), FILENAME), today=lambda: TODAY, reader=reader_factory(engine)
    )
    await journal.load()
    return journal


def find(journal: Journal, narration: str, kind: str | None = None) -> Transaction:
    return next(
        t
        for t in journal.ledger.transactions
        if t.narration == narration and (kind is None or t.kind == kind)
    )


def entry_lines(journal: Journal, narration: str) -> list[str]:
    """The posting lines of the last entry with this narration, trimmed of indentation."""
    block = next(
        block
        for block in reversed(journal.source.rstrip().split("\n\n"))
        if f'"{narration}"' in block
    )
    return [
        " ".join(text.split())
        for text in block.splitlines()
        if text.strip().split(" ")[0].split(":")[0] in {"Assets", "Income", "Expenses"}
    ]


@ENGINES
def test_a_hand_written_split_refund_is_an_editable_reimbursement(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        assert refund.kind == "reimbursement"
        assert journal.transaction_for_edit(refund.id) == refund
        details = journal.ledger.cashflow_details(refund)
        assert [p.account for p in details.lines] == [GROCERIES, HOUSEHOLD]
        assert details.amount == 30

    asyncio.run(scenario())


@ENGINES
def test_a_split_refund_is_linked_to_the_split_expense_it_shares_a_link_with(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        assert refund.related_expense == find(journal, "Shopping").id

    asyncio.run(scenario())


@ENGINES
@pytest.mark.parametrize(
    "refund",
    [
        # A refund with a fee, or with income, is not supported.
        "  Assets:Bank  29.00 EUR\n  Expenses:Groceries  -20.00 EUR\n"
        "  Expenses:Household  -10.00 EUR\n  Expenses:Bank-Fees  1.00 EUR\n",
        "  Assets:Bank  30.00 EUR\n  Income:Pay  -20.00 EUR\n  Expenses:Household  -10.00 EUR\n",
    ],
    ids=["with-a-fee", "with-income"],
)
def test_unsupported_refund_shapes_stay_readonly(tmp_path: Path, engine: bool, refund: str) -> None:
    async def scenario() -> None:
        text = JOURNAL + f'\n2026-03-02 * "Odd" "Odd refund"\n  time: "09:00"\n{refund}'
        journal = await opened(tmp_path, engine, text)
        odd = find(journal, "Odd refund")
        assert odd.kind == "external"
        with pytest.raises(LedgerError, match="crud_transaction_readonly"):
            journal.transaction_for_edit(odd.id)

    asyncio.run(scenario())


async def add_refund(
    journal: Journal,
    lines: list[tuple[str, str]] | None,
    total: str,
    *,
    category: str = "",
    related: str | None = None,
    kind: str = "reimbursement",
    account: str = BANK,
    **extra: object,
) -> Transaction:
    await journal.add_incoming(
        account,
        category,
        total,
        "Local market",
        DAY,
        kind,
        "Synthetic refund",
        WHEN,
        related,
        lines=lines,
        **extra,  # type: ignore[arg-type]
    )
    return journal.ledger.transactions[-1]


@ENGINES
def test_a_split_refund_is_written_as_native_postings_in_form_order(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = await add_refund(journal, [(HOUSEHOLD, "10"), (GROCERIES, "20")], "30")
        assert refund.kind == "reimbursement"
        assert entry_lines(journal, "Synthetic refund") == [
            "Assets:Bank 30 EUR",
            "Expenses:Household -10 EUR",
            "Expenses:Groceries -20 EUR",
        ]
        assert "textmoney-" not in journal.source.split("Synthetic refund")[1]
        assert not loader.load_string(journal.source)[1]
        await journal.load()
        saved = journal.ledger.transactions[-1]
        assert saved.kind == "reimbursement"
        details = journal.ledger.cashflow_details(saved)
        assert [p.account for p in details.lines] == [HOUSEHOLD, GROCERIES]
        assert details.fee == 0 and details.amount == 30

    asyncio.run(scenario())


@ENGINES
def test_a_one_category_refund_is_written_exactly_as_before(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        await add_refund(journal, None, "7.50", category=GROCERIES)
        assert entry_lines(journal, "Synthetic refund") == [
            "Assets:Bank 7.50 EUR",
            "Expenses:Groceries -7.50 EUR",
        ]
        block = journal.source.rstrip().split("\n\n")[-1]
        assert block.splitlines()[0] == '2026-03-05 * "Local market" "Synthetic refund"'
        assert [line.split() for line in block.splitlines()[1:]] == [
            ["time:", '"12:00"'],
            ["Assets:Bank", "7.50", "EUR"],
            ["Expenses:Groceries", "-7.50", "EUR"],
        ]

    asyncio.run(scenario())


@ENGINES
def test_lines_that_do_not_add_up_or_carry_a_fee_are_refused(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        before = journal.source
        with pytest.raises(LedgerError, match="split_unassigned"):
            await add_refund(journal, [(GROCERIES, "20"), (HOUSEHOLD, "10")], "31")
        with pytest.raises(LedgerError, match="split_unassigned"):
            await add_refund(journal, [(GROCERIES, "20"), (HOUSEHOLD, "10")], "29")
        with pytest.raises(LedgerError, match="commission_amount"):
            await add_refund(journal, [(GROCERIES, "20"), (HOUSEHOLD, "10")], "30", fee="1")
        with pytest.raises(LedgerError, match="split_duplicate"):
            await add_refund(journal, [(GROCERIES, "20"), (GROCERIES, "10")], "30")
        assert journal.source == before

    asyncio.run(scenario())


@ENGINES
def test_lines_are_not_offered_for_a_balance_adjustment(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        before = journal.source
        with pytest.raises(LedgerError, match="incoming_category"):
            await add_refund(journal, [(GROCERIES, "1"), (HOUSEHOLD, "1")], "2", kind="adjustment")
        assert journal.source == before

    asyncio.run(scenario())


@ENGINES
def test_a_linked_split_refund_adds_the_link_to_both_entries(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        expense = find(journal, "Shopping")
        await add_refund(journal, [(GROCERIES, "5"), (HOUSEHOLD, "4")], "9", related=expense.id)
        refund = journal.ledger.transactions[-1]
        assert refund.related_expense == expense.id
        assert refund.links == expense.links == ("trip",)
        assert not loader.load_string(journal.source)[1]
        await journal.load()
        assert find(journal, "Synthetic refund").related_expense == expense.id

    asyncio.run(scenario())


@ENGINES
def test_a_linked_refund_may_use_only_the_expenses_categories(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        expense = find(journal, "Shopping")
        before = journal.source
        with pytest.raises(LedgerError, match="incoming_reference"):
            await add_refund(journal, [(GROCERIES, "5"), (TRIP, "4")], "9", related=expense.id)
        with pytest.raises(LedgerError, match="incoming_reference"):
            await add_refund(journal, None, "5", category=TRIP, related=expense.id)
        with pytest.raises(LedgerError, match="incoming_reference"):
            # A currency other than the expense's.
            await add_refund(
                journal,
                [(GROCERIES, "5"), (HOUSEHOLD, "4")],
                "9",
                related=expense.id,
                account="Assets:Usd",
            )
        with pytest.raises(LedgerError, match="incoming_reference"):
            await journal.add_incoming(
                BANK,
                "",
                "9",
                "",
                "2026-01-15",
                "reimbursement",
                "",
                WHEN,
                expense.id,
                lines=[(GROCERIES, "5"), (HOUSEHOLD, "4")],
            )
        assert journal.source == before

    asyncio.run(scenario())


@ENGINES
def test_the_linked_check_reads_the_expense_with_the_form_fee_rule(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        text = JOURNAL.replace(
            "  Expenses:Household  10.00 EUR\n\n2026-02-02",
            "  Expenses:Bank-Fees  10.00 EUR\n\n2026-02-02",
        )
        journal = await opened(tmp_path, engine, text)
        expense = find(journal, "Shopping")
        # By default the last posting is a fee, so it is not a refundable category.
        with pytest.raises(LedgerError, match="incoming_reference"):
            await add_refund(journal, [(GROCERIES, "5"), (BANK_FEES, "4")], "9", related=expense.id)
        narrowed = FeeRule(branches=("Expenses:Household",))
        added = await add_refund(
            journal,
            [(GROCERIES, "5"), (BANK_FEES, "4")],
            "9",
            related=expense.id,
            fees=narrowed,
        )
        assert [p.account for p in added.postings][1:] == [GROCERIES, BANK_FEES]

    asyncio.run(scenario())


async def edit_refund(
    journal: Journal,
    transaction: Transaction,
    lines: list[tuple[str, str]] | None,
    total: str,
    *,
    category: str = "",
    when: str | None = None,
    **extra: object,
) -> None:
    await journal.edit_transaction(
        transaction.id,
        BANK,
        category,
        total,
        "Local market",
        transaction.date.isoformat(),
        when or transaction.timestamp,
        transaction.narration,
        journal.source,
        lines=lines,
        **extra,  # type: ignore[arg-type]
    )


@ENGINES
def test_an_unchanged_save_leaves_the_source_untouched(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        before = journal.source
        await edit_refund(journal, refund, [(GROCERIES, "20"), (HOUSEHOLD, "10")], "30")
        assert journal.source == before

    asyncio.run(scenario())


@ENGINES
def test_editing_amounts_and_order_keeps_metadata_and_comments(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        await edit_refund(journal, refund, [(HOUSEHOLD, "12"), (GROCERIES, "18")], "30")
        assert entry_lines(journal, "Refund") == [
            "Assets:Bank 30.00 EUR",
            "Expenses:Household -12 EUR",
            "Expenses:Groceries -18 EUR ; first",
        ]
        assert 'note: "keep"' in journal.source
        assert not loader.load_string(journal.source)[1]
        await journal.load()
        assert find(journal, "Refund").related_expense == find(journal, "Shopping").id

    asyncio.run(scenario())


@ENGINES
def test_a_refund_can_gain_and_lose_lines(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        # The expense also paid for travel, so the linked refund may use it.
        text = JOURNAL.replace(
            "  Assets:Bank  -30.00 EUR\n  Expenses:Groceries  20.00 EUR\n",
            "  Assets:Bank  -32.00 EUR\n  Expenses:Travel  2.00 EUR\n"
            "  Expenses:Groceries  20.00 EUR\n",
        )
        journal = await opened(tmp_path, engine, text)
        refund = find(journal, "Refund")
        await edit_refund(journal, refund, [(GROCERIES, "20"), (HOUSEHOLD, "8"), (TRIP, "2")], "30")
        assert [line.split()[0] for line in entry_lines(journal, "Refund")] == [
            BANK,
            GROCERIES,
            HOUSEHOLD,
            TRIP,
        ]
        assert not loader.load_string(journal.source)[1]
        await edit_refund(journal, find(journal, "Refund"), [(HOUSEHOLD, "30")], "30")
        # The plain line is gone; the one with a comment stays at zero.
        assert [line.split()[:2] for line in entry_lines(journal, "Refund")] == [
            [BANK, "30.00"],
            [HOUSEHOLD, "-30"],
            [GROCERIES, "0"],
        ]
        assert 'note: "keep"' in journal.source

    asyncio.run(scenario())


@ENGINES
def test_a_removed_annotated_line_stays_at_zero(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        await edit_refund(journal, refund, [(HOUSEHOLD, "30")], "30")
        lines = entry_lines(journal, "Refund")
        assert any(item.startswith("Expenses:Groceries 0") and "first" in item for item in lines)
        saved = find(journal, "Refund")
        details = journal.ledger.cashflow_details(saved)
        assert saved.kind == "reimbursement"
        assert [p.account for p in details.visible_lines] == [HOUSEHOLD]
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


@ENGINES
def test_lines_that_do_not_add_up_change_nothing_on_edit(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        before = journal.source
        with pytest.raises(LedgerError, match="split_unassigned"):
            await edit_refund(journal, refund, [(GROCERIES, "20"), (HOUSEHOLD, "9")], "30")
        with pytest.raises(LedgerError, match="commission_amount"):
            await edit_refund(
                journal, refund, [(GROCERIES, "20"), (HOUSEHOLD, "10")], "30", fee="1"
            )
        assert journal.source == before

    asyncio.run(scenario())


@ENGINES
def test_a_one_line_refund_edit_writes_what_it_always_did(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        await add_refund(journal, None, "7.50", category=GROCERIES)
        added = journal.ledger.transactions[-1]
        await edit_refund(journal, added, None, "8", category=HOUSEHOLD)
        assert entry_lines(journal, "Synthetic refund") == [
            "Assets:Bank 8 EUR",
            "Expenses:Household -8 EUR",
        ]
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


@ENGINES
def test_a_one_line_refund_can_be_split_by_an_edit(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        await add_refund(journal, None, "9", category=GROCERIES)
        added = journal.ledger.transactions[-1]
        await edit_refund(journal, added, [(GROCERIES, "5"), (HOUSEHOLD, "4")], "9")
        assert entry_lines(journal, "Synthetic refund") == [
            "Assets:Bank 9 EUR",
            "Expenses:Groceries -5 EUR",
            "Expenses:Household -4 EUR",
        ]

    asyncio.run(scenario())


@ENGINES
def test_editing_a_linked_refund_offers_the_expenses_and_its_own_categories(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        refund = find(journal, "Refund")
        before = journal.source
        # A category the expense does not have is refused, with nothing written.
        with pytest.raises(LedgerError, match="incoming_reference"):
            await edit_refund(journal, refund, [(GROCERIES, "20"), (TRIP, "10")], "30")
        with pytest.raises(LedgerError, match="incoming_reference"):
            await edit_refund(journal, refund, None, "30", category=TRIP)
        assert journal.source == before
        await edit_refund(journal, refund, [(HOUSEHOLD, "25"), (GROCERIES, "5")], "30")
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())


@ENGINES
def test_a_linked_refund_keeps_a_category_it_already_had_outside_the_expense(
    tmp_path: Path, engine: bool
) -> None:
    async def scenario() -> None:
        # A hand-written refund that already refunds a category the expense never had.
        text = JOURNAL.replace(
            "  Expenses:Household  -10.00 EUR\n", "  Expenses:Travel  -10.00 EUR\n"
        ).replace(
            "Expenses:Groceries  -20.00 EUR ; first", "Expenses:Groceries  -20.00 EUR ; first"
        )
        journal = await opened(tmp_path, engine, text)
        refund = find(journal, "Refund")
        assert refund.related_expense == find(journal, "Shopping").id
        await edit_refund(journal, refund, [(GROCERIES, "21"), (TRIP, "9")], "30")
        assert not loader.load_string(journal.source)[1]
        # Another outside category is still refused.
        with pytest.raises(LedgerError, match="incoming_reference"):
            await edit_refund(
                journal,
                find(journal, "Refund"),
                [(GROCERIES, "21"), (BANK_FEES, "9")],
                "30",
            )

    asyncio.run(scenario())


@ENGINES
def test_an_unlinked_refund_may_use_any_expense_category(tmp_path: Path, engine: bool) -> None:
    async def scenario() -> None:
        journal = await opened(tmp_path, engine)
        added = await add_refund(journal, None, "9", category=GROCERIES)
        assert added.related_expense is None
        await edit_refund(journal, added, [(TRIP, "4"), (HOUSEHOLD, "5")], "9")
        assert not loader.load_string(journal.source)[1]

    asyncio.run(scenario())
