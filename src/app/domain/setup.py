"""First-run setup: draft choices, the journal plan they produce, and resume rules.

Nothing here performs I/O. The draft and progress are kept on the device only;
the journal receives standard declarations and opening balances, nothing else.
"""

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum

from babel.numbers import get_territory_currencies

from app.domain.code_suggestions import suggest_account_code, suggest_category_code
from app.domain.ledger import (
    ADJUSTMENTS,
    EPOCH,
    EQUITY,
    ZERO,
    Account,
    Category,
    LedgerError,
    account_path,
    currency_code,
    display_name,
    money,
)
from app.domain.setup_presets import (
    ACCOUNT_PRESETS,
    CATEGORY_PRESETS,
    PRESET_ACCOUNTS,
    PRESET_CATEGORIES,
)
from app.domain.storage import digest

STATE_VERSION = 1


class SetupStep(StrEnum):
    FOLDER = "folder"
    ACCOUNTS = "accounts"
    CATEGORIES = "categories"
    REVIEW = "review"
    EXTRAS = "extras"
    DONE = "done"


DRAFT_STEPS = (SetupStep.ACCOUNTS, SetupStep.CATEGORIES, SetupStep.REVIEW)
COUNTED_STEPS = (SetupStep.FOLDER, *DRAFT_STEPS)


class SetupStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    DONE = "done"
    DISMISSED = "dismissed"


class FolderFinding(StrEnum):
    NEW = "new"
    RECORDS = "records"
    TRACES = "traces"
    PROBLEM = "problem"


@dataclass(frozen=True)
class DraftAccount:
    preset: str | None = None
    name: str = ""
    currency: str | None = None
    liability: bool = False
    balance: str = ""
    selected: bool = True


@dataclass(frozen=True)
class DraftCategory:
    preset: str | None = None
    name: str = ""
    income: bool = False
    selected: bool = True
    fee: bool = False


@dataclass(frozen=True)
class SetupDraft:
    main_currency: str = ""
    accounts: tuple[DraftAccount, ...] = ()
    categories: tuple[DraftCategory, ...] = ()
    accounts_skipped: bool = False
    recommended: bool = True
    start: date | None = None

    def account_currency(self, account: DraftAccount) -> str:
        return (account.currency or self.main_currency).strip().upper()

    def chosen_accounts(self) -> tuple[tuple[int, DraftAccount], ...]:
        if self.accounts_skipped:
            return ()
        return tuple((index, item) for index, item in enumerate(self.accounts) if item.selected)

    def chosen_categories(self) -> tuple[tuple[int, DraftCategory], ...]:
        return tuple(
            (index, item)
            for index, item in enumerate(self.categories)
            if item.selected and (self.recommended or item.preset is None)
        )

    def chosen_fee_category(self) -> int | None:
        """The category for fees, if it is a chosen spending category.

        At most one category carries the flag. An unchosen category is never the
        fee category, though its flag is kept so that ticking it again restores it.
        """
        for index, item in self.chosen_categories():
            if item.fee and not item.income:
                return index
        return None

    def with_fee_category(self, index: int | None) -> "SetupDraft":
        """Mark only the category at ``index`` as the fee category; None clears it."""
        return replace(
            self,
            categories=tuple(
                replace(item, fee=position == index)
                for position, item in enumerate(self.categories)
            ),
        )


def default_draft(main_currency: str | None) -> SetupDraft:
    return SetupDraft(
        main_currency=main_currency or "",
        accounts=tuple(
            DraftAccount(preset.key, liability=preset.liability, selected=preset.selected)
            for preset in PRESET_ACCOUNTS
        ),
        categories=tuple(
            DraftCategory(
                preset.key, income=preset.income, selected=preset.selected, fee=preset.fee
            )
            for preset in PRESET_CATEGORIES
        ),
    )


def region_currency(regions: Sequence[str | None], today: date) -> str | None:
    """The legal tender of the first device region that has exactly one valid code."""
    for region in regions:
        if not region or not re.fullmatch(r"[A-Za-z]{2}|[0-9]{3}", region):
            continue
        try:
            currencies = get_territory_currencies(region.upper(), today, tender=True)
        except (LookupError, ValueError):
            continue
        for currency in currencies:
            if re.fullmatch("[A-Z]{3}", currency):
                return currency
    return None


@dataclass(frozen=True)
class SetupIssue:
    """A problem with one draft entry: `field` is accounts, categories or main_currency."""

    field: str
    index: int
    problem: str


def item_name(item: DraftAccount | DraftCategory, label: Callable[[str], str]) -> str:
    if item.name.strip():
        return item.name.strip()
    return label(item.preset) if item.preset else ""


def validate_setup(draft: SetupDraft, label: Callable[[str], str]) -> tuple[SetupIssue, ...]:
    issues: list[SetupIssue] = []
    accounts = draft.chosen_accounts()
    if any(item.currency is None for _index, item in accounts):
        try:
            currency_code(draft.main_currency)
        except LedgerError:
            issues.append(SetupIssue("main_currency", -1, "currency"))
    seen: dict[tuple[str, str], int] = {}
    for index, item in accounts:
        problem = None
        try:
            name = display_name(item_name(item, label))
        except LedgerError:
            problem, name = "name", ""
        if problem is None and item.currency is not None:
            try:
                currency_code(item.currency)
            except LedgerError:
                problem = "currency"
        if problem is None and item.balance.strip():
            try:
                money(item.balance)
            except LedgerError:
                problem = "balance"
        if problem is None:
            key = (name.casefold(), draft.account_currency(item))
            if key in seen:
                problem = "duplicate"
            seen.setdefault(key, index)
        if problem:
            issues.append(SetupIssue("accounts", index, problem))
    names: set[tuple[str, bool]] = set()
    for index, item in draft.chosen_categories():
        try:
            name = display_name(item_name(item, label))
        except LedgerError:
            issues.append(SetupIssue("categories", index, "name"))
            continue
        key = (name.casefold(), item.income)
        if key in names:
            issues.append(SetupIssue("categories", index, "duplicate"))
        names.add(key)
    return tuple(issues)


class SetupInvalid(LedgerError):
    def __init__(self, issues: tuple[SetupIssue, ...]) -> None:
        super().__init__("setup_invalid")
        self.issues = issues


@dataclass(frozen=True)
class SetupPlan:
    start: date
    currencies: tuple[str, ...]
    accounts: tuple[tuple[Account, Decimal], ...]
    categories: tuple[Category, ...]
    fee_categories: tuple[str, ...] = ()
    default_fee: str | None = None

    @property
    def empty(self) -> bool:
        return not self.accounts and not self.categories


def _unique(code: str, taken: set[str]) -> str:
    if code not in taken:
        return code
    parts = code.split(":")
    position = len(parts) - 2 if len(parts) > 2 and re.fullmatch("[A-Z]{3}", parts[-1]) else -1
    base = parts[position]
    number = 2
    while True:
        parts[position] = f"{base}-{number}"
        candidate = ":".join(parts)
        if candidate not in taken:
            return candidate
        number += 1


def _valid(code: str, root: str) -> bool:
    try:
        return account_path(code, root) == code
    except LedgerError:
        return False


def build_setup(draft: SetupDraft, label: Callable[[str], str], *, today: date) -> SetupPlan:
    issues = validate_setup(draft, label)
    if issues:
        raise SetupInvalid(issues)
    start = draft.start or today
    if not EPOCH <= start <= today:
        raise LedgerError("setup_start_date_invalid")
    taken = {EQUITY, ADJUSTMENTS}
    accounts = draft.chosen_accounts()
    categories = draft.chosen_categories()
    codes: dict[tuple[str, int], str] = {}
    # Presets keep their canonical codes; custom entries are suggested around them.
    for index, item in accounts:
        preset = ACCOUNT_PRESETS.get(item.preset or "")
        if preset is not None:
            root = "Liabilities" if item.liability else "Assets"
            code = _unique(f"{root}:{preset.path}:{draft.account_currency(item)}", taken)
            codes["accounts", index] = code
            taken.add(code)
    for index, item in categories:
        preset = CATEGORY_PRESETS.get(item.preset or "")
        if preset is not None and preset.income == item.income:
            code = _unique(preset.code, taken)
            codes["categories", index] = code
            taken.add(code)
    for index, item in accounts:
        if ("accounts", index) in codes:
            continue
        root = "Liabilities" if item.liability else "Assets"
        currency = draft.account_currency(item)
        code = suggest_account_code(
            item_name(item, label), root, currency, tuple(sorted(taken))
        ).recommended.code
        if not _valid(code, root):
            code = f"{root}:Account:{currency}"
        codes["accounts", index] = code = _unique(code, taken)
        taken.add(code)
    for index, item in categories:
        if ("categories", index) in codes:
            continue
        root = "Income" if item.income else "Expenses"
        code = suggest_category_code(
            item_name(item, label), root, tuple(sorted(taken))
        ).recommended.code
        if not _valid(code, root):
            code = f"{root}:Category"
        codes["categories", index] = code = _unique(code, taken)
        taken.add(code)
    planned_accounts = tuple(
        (
            Account(
                codes["accounts", index],
                display_name(item_name(item, label)),
                (currency_code(draft.account_currency(item)),),
                start,
            ),
            money(item.balance) if item.balance.strip() else ZERO,
        )
        for index, item in accounts
    )
    currencies: list[str] = []
    used = [currency for account, _balance in planned_accounts for currency in account.currencies]
    try:
        main = currency_code(draft.main_currency)
    except LedgerError:
        main = None
    if main is not None and (main in used or not used) and (accounts or categories):
        currencies.append(main)
    currencies.extend(currency for currency in used if currency not in currencies)
    fee_index = draft.chosen_fee_category()
    fees = (codes["categories", fee_index],) if fee_index is not None else ()
    return SetupPlan(
        start,
        tuple(currencies),
        planned_accounts,
        tuple(
            Category(codes["categories", index], display_name(item_name(item, label)), start)
            for index, item in categories
        ),
        fees,
        fees[0] if fees else None,
    )


def classify_folder(source: str | None, *, traces: bool) -> FolderFinding:
    """Only a missing or zero-byte journal has nothing to protect."""
    if source is None:
        return FolderFinding.PROBLEM
    if source:
        return FolderFinding.RECORDS
    return FolderFinding.TRACES if traces else FolderFinding.NEW


def candidate_digest(text: str) -> str:
    value = digest(text.encode("utf-8"))
    assert value is not None
    return value


@dataclass(frozen=True)
class SetupState:
    status: SetupStatus
    step: SetupStep = SetupStep.FOLDER
    draft: SetupDraft | None = None
    candidate: str | None = None
    manual: bool = False

    def finished(self, status: SetupStatus) -> "SetupState":
        return replace(self, status=status, draft=None, candidate=None)


def should_start(state: SetupState | None, *, has_folder: bool) -> bool:
    if state is None:
        return not has_folder
    return state.status == SetupStatus.IN_PROGRESS


def resume_step(state: SetupState, source: str | None) -> tuple[SetupStep, bool]:
    """Where an interrupted assistant continues, and whether its draft was dropped."""
    if state.step in DRAFT_STEPS:
        if source == "":
            return state.step, False
        if source and state.candidate and candidate_digest(source) == state.candidate:
            return SetupStep.EXTRAS, False
        return SetupStep.FOLDER, source is not None
    return state.step, False


def _encode_draft(draft: SetupDraft) -> dict[str, object]:
    return {
        "main_currency": draft.main_currency,
        "start": draft.start.isoformat() if draft.start else None,
        "accounts_skipped": draft.accounts_skipped,
        "recommended": draft.recommended,
        "accounts": [
            {
                "preset": item.preset,
                "name": item.name,
                "currency": item.currency,
                "liability": item.liability,
                "balance": item.balance,
                "selected": item.selected,
            }
            for item in draft.accounts
        ],
        "categories": [
            {
                "preset": item.preset,
                "name": item.name,
                "income": item.income,
                "selected": item.selected,
                "fee": item.fee,
            }
            for item in draft.categories
        ],
    }


def encode_state(state: SetupState) -> str:
    return json.dumps(
        {
            "version": STATE_VERSION,
            "status": state.status.value,
            "step": state.step.value,
            "manual": state.manual,
            "candidate": state.candidate,
            "draft": _encode_draft(state.draft) if state.draft is not None else None,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _text(value: object, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError("text")
    return value


def _flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError("flag")
    return value


def _items(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or len(value) > 200:
        raise ValueError("items")
    if not all(isinstance(item, dict) for item in value):
        raise ValueError("item")
    return value


def _decode_draft(value: object) -> SetupDraft:
    if not isinstance(value, dict):
        raise ValueError("draft")
    start = _text(value.get("start"), optional=True)
    accounts = []
    for item in _items(value.get("accounts")):
        preset = _text(item.get("preset"), optional=True)
        if preset is not None and preset not in ACCOUNT_PRESETS:
            raise ValueError("preset")
        accounts.append(
            DraftAccount(
                preset,
                _text(item.get("name")) or "",
                _text(item.get("currency"), optional=True),
                _flag(item.get("liability")),
                _text(item.get("balance")) or "",
                _flag(item.get("selected")),
            )
        )
    categories = []
    for item in _items(value.get("categories")):
        preset = _text(item.get("preset"), optional=True)
        if preset is not None and preset not in CATEGORY_PRESETS:
            raise ValueError("preset")
        # A draft saved before fee choices existed takes its fee flag from the preset.
        fee = item["fee"] if "fee" in item else CATEGORY_PRESETS[preset].fee if preset else False
        categories.append(
            DraftCategory(
                preset,
                _text(item.get("name")) or "",
                _flag(item.get("income")),
                _flag(item.get("selected")),
                _flag(fee),
            )
        )
    return SetupDraft(
        _text(value.get("main_currency")) or "",
        tuple(accounts),
        _single_fee(categories),
        _flag(value.get("accounts_skipped")),
        _flag(value.get("recommended")),
        date.fromisoformat(start) if start else None,
    )


def _single_fee(categories: list[DraftCategory]) -> tuple[DraftCategory, ...]:
    """Keep one fee flag: Bank fees if flagged, else the first one, as drafts may hold several."""
    flagged = [index for index, item in enumerate(categories) if item.fee]
    keep = next((i for i in flagged if categories[i].preset == "bank_fees"), None)
    if keep is None and flagged:
        keep = flagged[0]
    return tuple(replace(item, fee=index == keep) for index, item in enumerate(categories))


class SetupStateInvalid(ValueError):
    """The stored setup progress cannot be read; callers treat it as absent."""


def decode_state(value: object) -> SetupState | None:
    """A stored state, or None when it is absent; unreadable values raise."""
    if value is None:
        return None
    try:
        if not isinstance(value, str):
            raise ValueError("type")
        data = json.loads(value)
        if not isinstance(data, dict) or data.get("version") != STATE_VERSION:
            raise ValueError("version")
        candidate = _text(data.get("candidate"), optional=True)
        if candidate is not None and not re.fullmatch("[0-9a-f]{64}", candidate):
            raise ValueError("candidate")
        draft = data.get("draft")
        return SetupState(
            SetupStatus(data.get("status")),
            SetupStep(data.get("step")),
            None if draft is None else _decode_draft(draft),
            candidate,
            _flag(data.get("manual")),
        )
    except (ValueError, TypeError):
        raise SetupStateInvalid from None


def chosen_counts(draft: SetupDraft) -> tuple[int, int, int]:
    """Accounts, spending categories and income categories that would be created."""
    categories = [item for _index, item in draft.chosen_categories()]
    return (
        len(draft.chosen_accounts()),
        sum(not item.income for item in categories),
        sum(item.income for item in categories),
    )
