import asyncio
import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from journal_fixtures import flat_balances

from app.domain.ledger import BANK_FEES, EQUITY, LedgerError, account_path
from app.domain.setup import (
    DraftAccount,
    DraftCategory,
    FolderFinding,
    SetupDraft,
    SetupInvalid,
    SetupPlan,
    SetupState,
    SetupStateInvalid,
    SetupStatus,
    SetupStep,
    build_setup,
    candidate_digest,
    classify_folder,
    decode_state,
    default_draft,
    encode_state,
    region_currency,
    resume_step,
    should_start,
    validate_setup,
)
from app.domain.setup_presets import PRESET_ACCOUNTS, PRESET_CATEGORIES, preset_label_key
from app.domain.storage import ConflictError
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.localization import LANGUAGES, translate

TODAY = date(2026, 3, 14)
STAMP = "2026-03-14T09:30:00+02:00"


def label(key: str) -> str:
    return translate("en", preset_label_key(key))


def draft(**changes: Any) -> SetupDraft:
    return replace(default_draft("UAH"), **changes)


def test_presets_have_valid_unique_codes_and_distinct_names_in_every_language() -> None:
    codes = [preset.code for preset in PRESET_CATEGORIES]
    codes += [preset.code("UAH") for preset in PRESET_ACCOUNTS]
    assert len(codes) == len(set(codes))
    for code in codes:
        root = code.split(":", 1)[0]
        assert account_path(code, root) == code
    assert BANK_FEES in codes
    for language in LANGUAGES:
        names = [
            (preset.income, translate(language, preset_label_key(preset.key)).casefold())
            for preset in PRESET_CATEGORIES
        ]
        assert len(names) == len(set(names)), language
        assert all(name for _income, name in names)


@pytest.mark.parametrize(
    ("regions", "expected"),
    [(("UA",), "UAH"), (("", "US"), "USD"), (("XX", "de"), "EUR"), ((), None), (("1",), None)],
)
def test_region_currency_uses_first_known_device_region(
    regions: tuple[str, ...], expected: str | None
) -> None:
    assert region_currency(regions, TODAY) == expected


def test_plan_orders_currencies_keeps_preset_codes_and_suffixes_collisions() -> None:
    accounts = (
        DraftAccount("cash", name="Wallet"),
        DraftAccount("card", balance="1250.50"),
        DraftAccount("credit_card", liability=True, balance="300"),
        DraftAccount(None, name="Cash", currency="UAH"),
        DraftAccount(None, name="Savings", currency="EUR", selected=False),
        DraftAccount(None, name="Dollar cash", currency="USD"),
    )
    categories = (
        *default_draft("UAH").categories,
        DraftCategory(None, name="Groceries market"),
        DraftCategory(None, name="Bonus", income=True),
    )
    plan = build_setup(draft(accounts=accounts, categories=categories), label, today=TODAY)
    assert plan.currencies == ("UAH", "USD")
    assert [account.id for account, _balance in plan.accounts] == [
        "Assets:Cash:UAH",
        "Assets:Bank:Card:UAH",
        "Liabilities:Credit-Card:UAH",
        "Assets:Cash-2:UAH",
        "Assets:Cash:USD",
    ]
    assert plan.accounts[0][0].name == "Wallet"
    assert plan.accounts[1][1] == Decimal("1250.50")
    ids = [category.id for category in plan.categories]
    assert "Expenses:Car" not in ids
    assert {"Expenses:Bank-Fees", "Income:Salary", "Income:Bonus"} <= set(ids)
    assert all(category.opened == TODAY for category in plan.categories)


def test_plan_without_accounts_keeps_the_chosen_main_currency() -> None:
    plan = build_setup(draft(accounts_skipped=True), label, today=TODAY)
    assert plan.currencies == ("UAH",)
    assert plan.accounts == ()
    empty = build_setup(draft(accounts_skipped=True, recommended=False), label, today=TODAY)
    assert empty.empty
    assert empty.currencies == ()


def test_validation_reports_problems_by_entry() -> None:
    accounts = (
        DraftAccount("cash"),
        DraftAccount(None, name="Cash"),
        DraftAccount(None, name="Card", balance="12.345"),
        DraftAccount(None, name="Euro", currency="EU"),
        DraftAccount(None, name=" ", selected=True),
    )
    categories = (DraftCategory("groceries"), DraftCategory(None, name="groceries"))
    issues = validate_setup(
        draft(main_currency="", accounts=accounts, categories=categories, recommended=True),
        label,
    )
    problems = {(issue.field, issue.index, issue.problem) for issue in issues}
    assert ("main_currency", -1, "currency") in problems
    assert ("accounts", 2, "balance") in problems
    assert ("accounts", 3, "currency") in problems
    assert ("accounts", 4, "name") in problems
    assert ("categories", 1, "duplicate") in problems
    fixed = draft(accounts=accounts[:2], categories=categories)
    duplicates = {
        (issue.field, issue.index, issue.problem) for issue in validate_setup(fixed, label)
    }
    assert ("accounts", 1, "duplicate") in duplicates
    with pytest.raises(SetupInvalid):
        build_setup(fixed, label, today=TODAY)


@pytest.mark.parametrize("start", [date(1969, 12, 31), date(2026, 3, 15)])
def test_start_date_must_be_between_epoch_and_today(start: date) -> None:
    with pytest.raises(LedgerError, match="setup_start_date_invalid"):
        build_setup(draft(start=start), label, today=TODAY)


@pytest.mark.parametrize(
    ("source", "traces", "expected"),
    [
        (None, False, FolderFinding.PROBLEM),
        ("", False, FolderFinding.NEW),
        ("", True, FolderFinding.TRACES),
        ("; comment only\n", False, FolderFinding.RECORDS),
    ],
)
def test_only_missing_or_zero_byte_journals_are_new(
    source: str | None, traces: bool, expected: FolderFinding
) -> None:
    assert classify_folder(source, traces=traces) == expected


@pytest.mark.parametrize(
    ("state", "has_folder", "expected"),
    [
        (None, False, True),
        (None, True, False),
        (SetupState(SetupStatus.IN_PROGRESS), True, True),
        (SetupState(SetupStatus.DONE), False, False),
        (SetupState(SetupStatus.DISMISSED), False, False),
    ],
)
def test_assistant_starts_only_for_fresh_installs_or_unfinished_runs(
    state: SetupState | None, has_folder: bool, expected: bool
) -> None:
    assert should_start(state, has_folder=has_folder) is expected


WRITTEN = 'option "operating_currency" "UAH"\n'


@pytest.mark.parametrize(
    ("step", "candidate", "source", "expected"),
    [
        (SetupStep.FOLDER, None, None, (SetupStep.FOLDER, False)),
        (SetupStep.ACCOUNTS, None, "", (SetupStep.ACCOUNTS, False)),
        (SetupStep.REVIEW, candidate_digest(WRITTEN), "", (SetupStep.REVIEW, False)),
        (SetupStep.REVIEW, candidate_digest(WRITTEN), WRITTEN, (SetupStep.EXTRAS, False)),
        (SetupStep.REVIEW, candidate_digest(WRITTEN), WRITTEN + "\n", (SetupStep.FOLDER, True)),
        (SetupStep.CATEGORIES, None, None, (SetupStep.FOLDER, False)),
        (SetupStep.DONE, None, WRITTEN, (SetupStep.DONE, False)),
    ],
)
def test_resume_never_reapplies_a_draft_over_records(
    step: SetupStep, candidate: str | None, source: str | None, expected: tuple[SetupStep, bool]
) -> None:
    state = SetupState(SetupStatus.IN_PROGRESS, step, default_draft("UAH"), candidate)
    assert resume_step(state, source) == expected


def test_state_round_trips_and_rejects_unreadable_values() -> None:
    state = SetupState(
        SetupStatus.IN_PROGRESS,
        SetupStep.REVIEW,
        draft(start=TODAY, accounts=(DraftAccount(None, "Готівка", "USD", balance="5"),)),
        candidate_digest(WRITTEN),
        manual=True,
    )
    assert decode_state(encode_state(state)) == state
    assert decode_state(None) is None
    for value in ("{", "[]", '{"version": 2}', 7, encode_state(state).replace("review", "x")):
        with pytest.raises(SetupStateInvalid):
            decode_state(value)


def test_only_bank_fees_is_the_fee_category_in_the_default_draft() -> None:
    assert [preset.key for preset in PRESET_CATEGORIES if preset.fee] == ["bank_fees"]
    initial = default_draft("UAH")
    assert [item.preset for item in initial.categories if item.fee] == ["bank_fees"]
    fee = initial.chosen_fee_category()
    assert fee is not None and initial.categories[fee].preset == "bank_fees"


def test_fee_category_is_none_for_unchosen_and_income_categories() -> None:
    categories = (
        DraftCategory("groceries"),
        DraftCategory("bank_fees", fee=True, selected=False),
        DraftCategory("salary", income=True, fee=True, selected=True),
        DraftCategory("transport"),
    )
    unchosen = draft(categories=categories)
    assert unchosen.chosen_fee_category() is None
    # The flag survives unticking, so ticking the category again restores the choice.
    assert categories[1].fee
    ticked = draft(categories=(categories[0], replace(categories[1], selected=True)))
    assert ticked.chosen_fee_category() == 1
    # Preset categories are not offered, so not the fee category, once the list starts empty.
    assert replace(ticked, recommended=False).chosen_fee_category() is None
    custom = draft(categories=(DraftCategory(None, name="Card charges", fee=True),))
    assert replace(custom, recommended=False).chosen_fee_category() == 0


def test_with_fee_category_keeps_a_single_flag() -> None:
    chosen = draft(
        categories=(
            DraftCategory("groceries"),
            DraftCategory("bank_fees", fee=True),
            DraftCategory(None, name="Card charges"),
        )
    )
    moved = chosen.with_fee_category(2)
    assert [item.fee for item in moved.categories] == [False, False, True]
    assert moved.chosen_fee_category() == 2
    cleared = moved.with_fee_category(None)
    assert not any(item.fee for item in cleared.categories)
    assert cleared.chosen_fee_category() is None
    # A choice that is later unticked keeps its flag and comes back with the tick.
    unticked = replace(
        moved,
        categories=tuple(
            replace(item, selected=False) if index == 2 else item
            for index, item in enumerate(moved.categories)
        ),
    )
    assert unticked.chosen_fee_category() is None and unticked.categories[2].fee


def test_plan_publishes_the_one_fee_category_as_branch_and_default() -> None:
    plan = build_setup(
        draft(
            categories=(
                DraftCategory("groceries"),
                DraftCategory(None, name="Card charges", fee=True),
                DraftCategory("bank_fees"),
            )
        ),
        label,
        today=TODAY,
    )
    assert plan.fee_categories == ("Expenses:Card-Charges",)
    assert plan.default_fee == "Expenses:Card-Charges"
    none = build_setup(draft(categories=(DraftCategory("groceries"),)), label, today=TODAY)
    assert none.fee_categories == () and none.default_fee is None
    default = build_setup(default_draft("UAH"), label, today=TODAY)
    assert default.fee_categories == (BANK_FEES,) and default.default_fee == BANK_FEES
    cleared = build_setup(default_draft("UAH").with_fee_category(None), label, today=TODAY)
    assert cleared.fee_categories == () and cleared.default_fee is None


def test_fee_choice_is_saved_with_the_draft_and_old_drafts_keep_bank_fees() -> None:
    chosen = draft(
        categories=(
            DraftCategory("groceries", fee=True),
            DraftCategory("bank_fees"),
            DraftCategory(None, name="Card charges"),
        )
    )
    state = SetupState(SetupStatus.IN_PROGRESS, SetupStep.CATEGORIES, chosen)
    assert decode_state(encode_state(state)) == state
    payload = json.loads(
        encode_state(
            SetupState(SetupStatus.IN_PROGRESS, SetupStep.CATEGORIES, default_draft("UAH"))
        )
    )
    for item in payload["draft"]["categories"]:
        del item["fee"]
    old = decode_state(json.dumps(payload))
    assert old is not None and old.draft is not None
    assert [item.preset for item in old.draft.categories if item.fee] == ["bank_fees"]
    payload["draft"]["categories"][0]["fee"] = "yes"
    with pytest.raises(SetupStateInvalid):
        decode_state(json.dumps(payload))


def test_a_draft_with_several_fee_flags_keeps_bank_fees_else_the_first() -> None:
    def decoded(*categories: DraftCategory) -> SetupDraft:
        state = SetupState(
            SetupStatus.IN_PROGRESS, SetupStep.CATEGORIES, draft(categories=categories)
        )
        # Saved by an earlier version, which allowed several fee flags.
        payload = json.loads(encode_state(state))
        restored = decode_state(json.dumps(payload))
        assert restored is not None and restored.draft is not None
        return restored.draft

    several = decoded(
        DraftCategory(None, name="Card charges", fee=True),
        DraftCategory("bank_fees", fee=True),
        DraftCategory("transport", fee=True),
    )
    assert [item.fee for item in several.categories] == [False, True, False]
    first = decoded(
        DraftCategory("groceries"),
        DraftCategory("transport", fee=True),
        DraftCategory(None, name="Card charges", fee=True),
    )
    assert [item.fee for item in first.categories] == [False, True, False]
    assert not any(item.fee for item in decoded(DraftCategory("groceries")).categories)


def run_journal(tmp_path: Path, initial: bytes | None = None) -> Journal:
    if initial is not None:
        (tmp_path / FILENAME).write_bytes(initial)
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
    asyncio.run(journal.load())
    return journal


def small_plan() -> SetupPlan:
    return build_setup(
        draft(
            accounts=(
                DraftAccount("cash", balance="100"),
                DraftAccount("credit_card", liability=True, balance="40"),
            ),
            categories=(DraftCategory("groceries"), DraftCategory("salary", income=True)),
        ),
        label,
        today=TODAY,
    )


EXPECTED = """option "operating_currency" "UAH"

2026-03-14 open Assets:Cash:UAH UAH
    name: "Cash"
2026-03-14 open Liabilities:Credit-Card:UAH UAH
    name: "Credit card"
2026-03-14 open Equity:Opening-Balances

2026-03-14 open Expenses:Groceries
    name: "Groceries"
2026-03-14 open Income:Salary
    name: "Salary"

2026-03-14 * "Opening balance"
    time: "09:30"
    Assets:Cash:UAH 100 UAH
    Equity:Opening-Balances -100 UAH

2026-03-14 * "Opening balance"
    time: "09:30"
    Liabilities:Credit-Card:UAH -40 UAH
    Equity:Opening-Balances 40 UAH
"""


@pytest.mark.parametrize("initial", [None, b""])
def test_setup_writes_one_standard_journal_over_missing_or_empty_file(
    tmp_path: Path, initial: bytes | None
) -> None:
    journal = run_journal(tmp_path, initial)
    text = journal.setup_text(small_plan(), STAMP)
    assert text == EXPECTED
    asyncio.run(journal.create_setup(text, ""))
    assert (tmp_path / FILENAME).read_text(encoding="utf-8") == EXPECTED
    reloaded = run_journal(tmp_path)
    balances = flat_balances(reloaded.ledger.balances(today=TODAY))
    assert balances["Liabilities:Credit-Card:UAH"] == Decimal("-40")
    assert reloaded.ledger.operating_currencies == ("UAH",)
    assert EQUITY in {entry for entry in reloaded.source.split() if entry.startswith("Equity")}
    with pytest.raises(LedgerError, match="setup_journal_not_empty"):
        asyncio.run(reloaded.create_setup(text, reloaded.source))
    assert (tmp_path / FILENAME).read_text(encoding="utf-8") == EXPECTED


@pytest.mark.parametrize("existing", [b"; comment only\n", b"\n", EXPECTED.encode()])
def test_setup_never_touches_existing_records(tmp_path: Path, existing: bytes) -> None:
    journal = run_journal(tmp_path, existing)
    with pytest.raises(LedgerError, match="setup_journal_not_empty"):
        journal.setup_text(small_plan(), STAMP)
    with pytest.raises(LedgerError, match="setup_journal_not_empty"):
        asyncio.run(journal.create_setup(EXPECTED, journal.source))
    assert (tmp_path / FILENAME).read_bytes() == existing
    assert not (tmp_path / "backups").exists()


def test_setup_refuses_a_journal_that_appeared_after_loading(tmp_path: Path) -> None:
    journal = run_journal(tmp_path)
    text = journal.setup_text(small_plan(), STAMP)
    synced = b'option "operating_currency" "EUR"\n'
    (tmp_path / FILENAME).write_bytes(synced)
    with pytest.raises(ConflictError):
        asyncio.run(journal.create_setup(text, ""))
    assert (tmp_path / FILENAME).read_bytes() == synced
