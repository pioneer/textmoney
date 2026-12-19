"""The shared defaults summary reads by name and follows the code setting."""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock

import flet as ft
import pytest
from test_shared_defaults import view_at

from app.infrastructure.preferences import FeePreferences
from app.journal import FILENAME
from app.localization import LANGUAGES, translate
from app.ui.finance import FinanceView

SOURCE = """option "operating_currency" "USD"
2000-01-01 open Assets:Bank:Example USD
  name: "Everyday card"
2000-01-01 open Assets:North:Wallet USD
  name: "Wallet"
2000-01-01 open Assets:South:Wallet USD
  name: "Wallet"
2000-01-01 open Expenses:Services
  name: "Banking services"
2000-01-01 open Expenses:Services:Charges
  name: "Card charges"
2000-01-01 open Expenses:Travel:Charges
  name: "Card charges"
2000-01-01 open Expenses:Old
  name: "Retired fees"
  textmoney-active: FALSE
"""
FEES = FeePreferences(("Expenses:Services",), "Expenses:Services:Charges")
CODE_ROOTS = ("Assets:", "Expenses:", "Liabilities:")


def lines(control: ft.Control | None) -> Iterator[str]:
    if isinstance(control, ft.Text):
        yield (control.value or "") + "".join(span.text or "" for span in control.spans or ())
        return
    for child in (getattr(control, "content", None), *(getattr(control, "controls", None) or ())):
        if isinstance(child, ft.Control):
            yield from lines(child)


def publish(directory: Path, group: str, value: object) -> None:
    """Write a revision without parents, which conflicts with an existing different head."""
    data = json.dumps({"version": 1, "changes": {group: {"parents": [], "value": value}}}).encode()
    folder = directory / "textmoney-settings"
    folder.mkdir(exist_ok=True)
    (folder / f"{sha256(data).hexdigest()}.json").write_bytes(data)


def fee_value(preferences: FeePreferences) -> object:
    return json.loads(preferences.serialize())


def summary_lines(view: FinanceView) -> list[str]:
    content = view._shared_summary_content()
    assert content is not None
    return list(lines(content))


async def view_of(
    directory: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    account: str | None = "Assets:Bank:Example",
    fees: FeePreferences = FEES,
    show_codes: bool = False,
) -> tuple[FinanceView, MagicMock]:
    (directory / FILENAME).write_text(SOURCE)
    publish(directory, "account", account)
    publish(directory, "commission", fee_value(fees))
    publish(directory, "show_codes", show_codes)
    return await view_at(directory, monkeypatch)


@pytest.mark.parametrize("show_codes", [False, True])
def test_summary_names_the_values_and_shows_codes_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(tmp_path, monkeypatch, show_codes=show_codes)
        shown = summary_lines(view)
        names = ("Everyday card (USD)", "Card charges", "Banking services")
        codes = ("Assets:Bank:Example", "Expenses:Services:Charges", "Expenses:Services")
        for name, code in zip(names, codes, strict=True):
            line = next(line for line in shown if line.startswith(name))
            if show_codes:
                assert line == f"{name} ({code})"
        if not show_codes:
            assert not any(root in line for line in shown for root in CODE_ROOTS)
            # Equal names are told apart by their place in the hierarchy.
            assert "Card charges (Banking services)" in shown
        assert view.tr("shared_settings_now") not in lines(view.settings_screen)

    asyncio.run(scenario())


def test_toggling_codes_and_renaming_update_the_summary_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(tmp_path, monkeypatch)
        event = MagicMock()
        event.control.value = True
        await view._show_codes_changed(event)
        assert "Everyday card (USD) (Assets:Bank:Example)" in summary_lines(view)
        event.control.value = False
        await view._show_codes_changed(event)
        assert "Everyday card (USD)" in summary_lines(view)
        journal = tmp_path / FILENAME
        journal.write_text(journal.read_text().replace("Everyday card", "Daily card"))
        assert view.journal
        await view.journal.load()
        view._refresh()
        assert "Daily card (USD)" in summary_lines(view)

    asyncio.run(scenario())


def test_summary_reports_nothing_published_and_no_default_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        (tmp_path / FILENAME).write_text(SOURCE)
        view, _ = await view_at(tmp_path, monkeypatch)
        unpublished = view.tr("shared_settings_unpublished")
        assert summary_lines(view).count(unpublished) == 2
        await view._save_default_account(MagicMock())
        shown = summary_lines(view)
        assert view.tr("default_account_none") in shown and shown.count(unpublished) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("show_codes", [False, True])
def test_missing_and_inactive_references_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(
            tmp_path,
            monkeypatch,
            account="Assets:Gone:Savings",
            fees=FeePreferences(("Expenses:Old", "Expenses:Lost"), "Expenses:Lost:Fee"),
            show_codes=show_codes,
        )
        shown = summary_lines(view)
        for name, code in (
            ("Savings", "Assets:Gone:Savings"),
            ("Fee", "Expenses:Lost:Fee"),
            ("Retired fees", "Expenses:Old"),
            ("Lost", "Expenses:Lost"),
        ):
            expected = view.tr("default_account_unavailable_choice", identifier=name)
            assert (f"{expected} ({code})" if show_codes else expected) in shown

    asyncio.run(scenario())


def test_closed_references_are_reported_like_inactive_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(tmp_path, monkeypatch)
        assert view.journal
        ledger = view.journal.ledger
        closed = date(2020, 1, 1)
        view.journal.ledger = replace(
            ledger,
            accounts=tuple(
                replace(a, closed=closed) if a.id == "Assets:Bank:Example" else a
                for a in ledger.accounts
            ),
            categories=tuple(
                replace(c, closed=closed) if c.id == "Expenses:Services:Charges" else c
                for c in ledger.categories
            ),
        )
        shown = summary_lines(view)
        for name in ("Everyday card (USD)", "Card charges"):
            expected = view.tr("default_account_unavailable_choice", identifier=name)
            assert any(line.startswith(expected) for line in shown), name

    asyncio.run(scenario())


@pytest.mark.parametrize("branch", ["Expenses", "Expenses:Bank-Fees"])
def test_undeclared_built_in_fee_category_is_not_reported_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(
            tmp_path, monkeypatch, fees=FeePreferences((branch,), "Expenses:Bank-Fees")
        )
        shown = summary_lines(view)
        assert view.tr("transfer_bank_fees") in shown
        if branch == "Expenses":
            assert view.tr("fee_categories_all") in shown
        assert not any("unavailable" in line for line in shown)

    asyncio.run(scenario())


@pytest.mark.parametrize("show_codes", [False, True])
def test_conflicting_values_stay_distinct_in_summary_and_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        (tmp_path / FILENAME).write_text(SOURCE)
        publish(tmp_path, "account", "Assets:North:Wallet")
        publish(tmp_path, "account", "Assets:South:Wallet")
        publish(tmp_path, "commission", fee_value(FEES))
        publish(
            tmp_path,
            "commission",
            fee_value(FeePreferences(("Expenses:Travel",), "Expenses:Travel:Charges")),
        )
        publish(tmp_path, "show_codes", show_codes)
        view, page = await view_at(tmp_path, monkeypatch)
        assert view.shared_review.visible
        shown = summary_lines(view)
        suffixes = (
            ("Assets:North:Wallet", "Assets:South:Wallet") if show_codes else ("North", "South")
        )
        assert all(f"Wallet (USD) ({suffix})" in shown for suffix in suffixes)
        suffixes = (
            ("Expenses:Services:Charges", "Expenses:Travel:Charges")
            if show_codes
            else ("Banking services", "Travel")
        )
        assert all(f"Card charges ({suffix})" in shown for suffix in suffixes)
        assert shown.count(view.tr("shared_settings_conflict_choices")) == 2
        await view._review_shared_defaults(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        reviewed = list(lines(dialog.content))
        assert reviewed[: len(shown)] == shown
        if not show_codes:
            assert not any(root in line for line in reviewed for root in CODE_ROOTS)

    asyncio.run(scenario())


def test_summary_is_unavailable_without_a_loaded_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(tmp_path, monkeypatch)
        view.journal = None
        view._refresh()
        assert view._shared_summary_content() is None

    asyncio.run(scenario())


@pytest.mark.parametrize("language", LANGUAGES)
def test_summary_values_wrap_in_every_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(tmp_path, monkeypatch)
        view.language = language
        view._refresh()
        content = view._shared_summary_content()
        assert content is not None
        assert translate(language, "shared_settings_now") in lines(content)
        stack: list[ft.Control] = [content]
        while stack:
            control = stack.pop()
            if isinstance(control, ft.Text):
                assert control.max_lines is None
                assert control.no_wrap is not True
            if isinstance(control, ft.Row):
                assert any(getattr(child, "expand", None) for child in control.controls)
            content = getattr(control, "content", None)
            if isinstance(content, ft.Control):
                stack.append(content)
            stack.extend(getattr(control, "controls", None) or ())

    asyncio.run(scenario())


def test_summary_says_when_no_default_fee_category_is_chosen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = await view_of(
            tmp_path, monkeypatch, fees=FeePreferences(("Expenses:Services",), None)
        )
        shown = summary_lines(view)
        assert view.tr("default_fee_none") in shown
        assert "Banking services" in shown

    asyncio.run(scenario())
