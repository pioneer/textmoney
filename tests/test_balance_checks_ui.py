"""Balance checks in the screens: actions, captions, the warning line and the dialog.

Synthetic journals only; the new accounting engine reads them, as the feature needs.
"""

import asyncio
from collections.abc import Iterator
from dataclasses import fields
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock

import flet as ft
import msgpack
import pytest
from flet.messaging.protocol import configure_encode_object_for_msgpack
from flet.messaging.session import Session

from app.domain.balance_checks import BalanceCheck
from app.domain.ledger import Account
from app.domain.operations import OperationScope
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import new_engine_status, reader_factory
from app.journal import FILENAME, Journal
from app.localization import date_input, format_amount, format_date, format_signed_amount
from app.ui.balance_checks import BalanceCheckDialog
from app.ui.dialogs import EditorDialog
from app.ui.finance import FinanceView

pytestmark = pytest.mark.skipif(
    new_engine_status() != "available", reason="needs the new accounting engine"
)

TODAY = date(2026, 1, 31)
SOURCE = """option "operating_currency" "EUR"
2026-01-01 open Assets:Cash EUR
  name: "Cash"
2026-01-01 open Liabilities:Card EUR
  name: "Card"
2026-01-01 open Equity:Opening-Balances
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-02 * "Opening"
  Assets:Cash  100.00 EUR
  Equity:Opening-Balances  -100.00 EUR
2026-01-10 * "Lunch"
  Expenses:Food  10.00 EUR
  Assets:Cash  -10.00 EUR
2026-01-12 * "Card spend"
  Expenses:Food  50.00 EUR
  Liabilities:Card  -50.00 EUR
"""
# The end of 10 January: 90.00 in the wallet.
PASSING = "2026-01-11 balance Assets:Cash 90.00 EUR\n"
FAILING = "2026-01-20 balance Assets:Cash 95.00 EUR\n"


def walk(control: ft.Control) -> Iterator[ft.Control]:
    yield control
    for field in fields(control):
        if field.metadata.get("skip") or field.name.startswith("_"):
            continue
        value = getattr(control, field.name)
        if isinstance(value, ft.Control):
            yield from walk(value)
        elif isinstance(value, (list, tuple)):
            for child in value:
                if isinstance(child, ft.Control):
                    yield from walk(child)


def texts(control: ft.Control) -> list[str]:
    return [child.value or "" for child in walk(control) if isinstance(child, ft.Text)]


def buttons(control: ft.Control) -> list[ft.IconButton]:
    return [child for child in walk(control) if isinstance(child, ft.IconButton)]


async def opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: str = "",
    *,
    engine: bool = True,
    platform: ft.PagePlatform = ft.PagePlatform.LINUX,
    width: int = 1366,
) -> tuple[FinanceView, MagicMock, Journal]:
    page = MagicMock(spec=ft.Page)
    page.width = width
    page.platform = platform
    page.web = False
    page._dialogs = MagicMock(controls=[])
    page.views = [MagicMock(spec=ft.View)]
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    monkeypatch.setattr(FinanceView, "_today", lambda _: TODAY)
    monkeypatch.setattr(FinanceView, "_start_visit_at_top", lambda _: None)
    view = FinanceView()
    view.startup_complete = True
    view.new_engine_enabled = engine
    view.new_engine_status = "available"
    view.did_mount()
    view._apply_layout(width)
    (tmp_path / FILENAME).write_text(SOURCE + extra, encoding="utf-8")
    view.journal = Journal(
        DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY, reader=reader_factory(engine)
    )
    await view.journal.load()
    view._refresh()
    return view, page, view.journal


def account(journal: Journal, identifier: str = "Assets:Cash") -> Account:
    return next(item for item in journal.ledger.accounts if item.id == identifier)


def dialog_for(
    view: FinanceView, journal: Journal, identifier: str = "Assets:Cash"
) -> BalanceCheckDialog:
    item = account(journal, identifier)
    return BalanceCheckDialog(
        view, journal, item, item.name, currency=item.currencies[0], compact=lambda: False
    )


def typed(dialog: BalanceCheckDialog, day: date | None, amount: str) -> None:
    if day is not None:
        dialog.day.occurred.value = date_input(day, dialog.host.language)
    dialog.amount.value = amount
    dialog._changed()


def stored(path: Path) -> str:
    return (path / FILENAME).read_text(encoding="utf-8")


def rows(dialog: BalanceCheckDialog) -> list[ft.Control]:
    return dialog.earlier.controls[1:]


# --- Actions -----------------------------------------------------------------------------------


def test_check_balance_is_an_account_action_with_the_new_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        label = view.tr("balance_check_action")

        for identifier in ("Assets:Cash", "Liabilities:Card"):
            actions = view._entity_actions(account(journal, identifier))
            tooltips = [cast(ft.IconButton, action).tooltip for action in actions]
            assert tooltips == [
                view.tr("show_operations"),
                label,
                view.tr("crud_edit"),
                view.tr("crud_delete"),
            ]
        category = next(item for item in journal.ledger.categories if item.id == "Expenses:Food")
        assert label not in [
            cast(ft.IconButton, action).tooltip for action in view._entity_actions(category)
        ]

    asyncio.run(scenario())


def test_check_balance_is_not_offered_without_the_new_engine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch=monkeypatch, engine=False)
        label = view.tr("balance_check_action")
        actions = view._entity_actions(account(journal))
        assert label not in [cast(ft.IconButton, action).tooltip for action in actions]
        assert not any(label in texts(group) for group in view.account_list.controls)

    asyncio.run(scenario())


def test_the_mobile_menu_offers_check_balance_for_accounts_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(
            tmp_path, monkeypatch, platform=ft.PagePlatform.ANDROID, width=390
        )
        assert view._mobile_item_actions
        card = view._entity_card(account(journal), Decimal("90"))
        menu = next(child for child in walk(card) if isinstance(child, ft.ContextMenu))
        labels = [
            next(t.value for t in walk(item.content) if isinstance(t, ft.Text))
            for item in menu.items[1:]
            if isinstance(item.content, ft.Control)
        ]
        assert labels == [
            view.tr("show_operations"),
            view.tr("balance_check_action"),
            view.tr("crud_edit"),
            view.tr("crud_delete"),
        ]
        assert not buttons(card)

    asyncio.run(scenario())


def test_the_action_opens_the_dialog_for_that_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        action = next(
            cast(ft.IconButton, a)
            for a in view._entity_actions(account(journal))
            if cast(ft.IconButton, a).tooltip == view.tr("balance_check_action")
        )

        action.on_click(MagicMock(control=action))  # type: ignore[misc]

        dialog = page.show_dialog.call_args.args[0]
        assert isinstance(dialog, EditorDialog)
        assert dialog.title == view.tr("balance_check_title", account="Cash")

    asyncio.run(scenario())


# --- Account rows and the warning line ----------------------------------------------------------


def caption_of(view: FinanceView, name: str) -> list[ft.Text]:
    for group in view.account_list.controls:
        for row in walk(group):
            if isinstance(row, ft.Column) and any(
                isinstance(c, ft.Text) and c.value == name for c in row.controls
            ):
                return [c for c in row.controls if isinstance(c, ft.Text)]
    raise AssertionError(name)


def test_an_account_row_shows_its_last_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch, "\n" + PASSING)

        card = caption_of(view, "Cash")
        passed = view.tr("balance_check_passed_caption", date=format_date(date(2026, 1, 10), "en"))
        assert [t.value for t in card][-1] == passed
        assert card[-1].color is None
        assert view.check_warning.visible is False

    asyncio.run(scenario())


def test_a_failing_check_is_shown_in_the_error_colour_with_its_difference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch, "\n" + PASSING + FAILING)

        last = caption_of(view, "Cash")[-1]

        # The wallet holds 90.00, the check says 95.00: the real balance is 5.00 above.
        assert last.value == view.tr(
            "balance_check_failed_caption",
            date=format_date(date(2026, 1, 19), "en"),
            difference=format_signed_amount(Decimal("5.00"), "en", "EUR"),
        )
        assert last.color == ft.Colors.ERROR

    asyncio.run(scenario())


def test_the_warning_line_names_one_failing_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch, "\n" + FAILING)

        assert view.check_warning.visible
        assert view.check_warning.value == view.tr(
            "balance_check_failing_one",
            name="Cash",
            date=format_date(date(2026, 1, 19), "en"),
            difference=format_signed_amount(Decimal("5.00"), "en", "EUR"),
        )
        assert view.check_warning.color == ft.Colors.ERROR

    asyncio.run(scenario())


def test_the_warning_line_names_several_accounts_and_categories_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        extra = (
            "\n"
            + FAILING
            + "2026-01-21 balance Assets:Cash 1.00 EUR\n"
            + "2026-01-21 balance Liabilities:Card 0.00 EUR\n"
            + "2026-01-22 balance Expenses:Food 0.00 EUR\n"
        )
        view, _, _ = await opened(tmp_path, monkeypatch, extra)

        assert view.check_warning.value == view.tr(
            "balance_check_failing_many", names="Cash, Card, Food"
        )

    asyncio.run(scenario())


def test_a_passing_journal_has_no_warning_and_a_failing_check_on_a_category_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING)
        assert not view.check_warning.visible and view.check_warning.value == ""
        assert journal.ledger.balance_checks

        view, _, journal = await opened(
            tmp_path, monkeypatch, "\n2026-01-22 balance Expenses:Food 0.00 EUR\n"
        )
        assert view.check_warning.visible
        assert "Food" in view.check_warning.value

    asyncio.run(scenario())


# --- The dialog ---------------------------------------------------------------------------------


def test_the_dialog_starts_on_today_with_the_note_about_later_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)

        dialog = dialog_for(view, journal)

        assert dialog.day.occurred.value == date_input(TODAY, "en")
        assert dialog.day.occurred.label == view.tr("balance_check_day")
        assert dialog.amount.label == view.tr("balance_check_actual")
        assert dialog.today_note.visible
        assert dialog.today_note.value == view.tr("balance_check_today_note")
        assert dialog.calculated.value == view.tr(
            "balance_check_calculated", amount=format_amount(Decimal("90"), "en", "EUR")
        )
        assert dialog.submit.disabled
        assert not dialog.status.visible

    asyncio.run(scenario())


def test_a_matching_amount_says_so_and_allows_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)

        typed(dialog, date(2026, 1, 10), "90")

        assert dialog.status.visible
        assert dialog.status_text.value == view.tr("balance_check_matches")
        assert dialog.status_icon.color == ft.Colors.PRIMARY
        assert not dialog.submit.disabled
        assert not dialog.find.visible and not dialog.show_transactions.visible
        assert not dialog.today_note.visible

    asyncio.run(scenario())


def test_a_difference_is_shown_and_blocks_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)

        typed(dialog, date(2026, 1, 10), "80.5")

        assert dialog.status_text.value == view.tr(
            "balance_check_difference",
            difference=format_signed_amount(Decimal("-9.50"), "en", "EUR"),
        )
        assert dialog.status_text.color == ft.Colors.ERROR
        assert dialog.submit.disabled
        assert dialog.find.visible and dialog.show_transactions.visible
        assert dialog.find.value == view.tr("balance_check_find")

    asyncio.run(scenario())


def test_the_figure_follows_the_picked_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)

        typed(dialog, date(2026, 1, 9), "100")
        assert dialog.status_text.value == view.tr("balance_check_matches")
        typed(dialog, date(2026, 1, 10), "100")
        assert dialog.submit.disabled
        typed(dialog, date(2026, 1, 1), "0")
        assert not dialog.submit.disabled

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("day", "text", "field", "key"),
    [
        (date(2025, 12, 31), "0", "day", "balance_check_date"),
        (date(2026, 2, 1), "90", "day", "balance_check_date"),
        (date(2026, 1, 10), "abc", "amount", "balance_check_amount"),
        (date(2026, 1, 10), "1.234", "amount", "balance_check_amount"),
        (date(2026, 1, 10), "-", "amount", "balance_check_amount"),
    ],
)
def test_a_bad_day_or_amount_is_an_error_on_its_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: date, text: str, field: str, key: str
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)

        typed(dialog, day, text)

        shown = dialog.day.occurred if field == "day" else dialog.amount
        assert shown.error == view.tr(key)
        assert dialog.submit.disabled
        other = dialog.amount if field == "day" else dialog.day.occurred
        assert other.error is None

    asyncio.run(scenario())


def test_an_unparsable_day_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)
        dialog.day.occurred.value = "soon"
        typed(dialog, None, "90")
        assert dialog.day.occurred.error == view.tr("balance_check_date")
        assert dialog.submit.disabled and not dialog.calculated.visible

    asyncio.run(scenario())


def test_a_debt_is_typed_as_the_amount_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal, "Liabilities:Card")

        assert dialog.amount.label == view.tr("balance_check_actual_debt")
        typed(dialog, TODAY, "50")
        assert dialog.calculated.value == view.tr(
            "balance_check_calculated_debt", amount=format_amount(Decimal("50"), "en", "EUR")
        )
        assert not dialog.submit.disabled
        typed(dialog, TODAY, "40")
        # The real debt is 10.00 below what the journal holds: actual minus TextMoney's.
        assert dialog.status_text.value == view.tr(
            "balance_check_difference",
            difference=format_signed_amount(Decimal("-10.00"), "en", "EUR"),
        )
        assert dialog.submit.disabled

    asyncio.run(scenario())


def test_show_transactions_opens_the_account_up_to_that_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        navigate = MagicMock()
        monkeypatch.setattr(view, "_navigate", navigate)
        dialog = dialog_for(view, journal)
        typed(dialog, date(2026, 1, 10), "80")

        dialog.show_transactions.on_click(MagicMock())  # type: ignore[misc]

        page.pop_dialog.assert_called_once()
        (screen,) = navigate.call_args.args
        location = navigate.call_args.kwargs["operations"]
        assert screen == "transactions"
        assert location.account == "Assets:Cash"
        assert location.scope == OperationScope(end=date(2026, 1, 10))
        assert stored(tmp_path) == SOURCE

    asyncio.run(scenario())


def test_saving_writes_the_check_closes_the_dialog_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)
        typed(dialog, date(2026, 1, 10), "90")

        await dialog.submit.on_click(MagicMock())  # type: ignore[misc]

        assert stored(tmp_path).endswith("\n" + PASSING)
        page.pop_dialog.assert_called()
        assert view.message_key in {"saved_backup", "saved_new"}
        assert view.message_icon.icon == ft.Icons.CHECK_CIRCLE_OUTLINE
        (check,) = journal.ledger.balance_checks
        assert not check.failed

    asyncio.run(scenario())


def test_saving_a_check_for_today_is_dated_tomorrow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)
        typed(dialog, None, "90")

        await dialog.submit.on_click(MagicMock())  # type: ignore[misc]

        assert stored(tmp_path).endswith("2026-02-01 balance Assets:Cash 90.00 EUR\n")

    asyncio.run(scenario())


def test_a_new_check_for_a_day_that_has_one_says_it_replaces_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(
            tmp_path, monkeypatch, "\n2026-01-11 balance Assets:Cash 90.01 ~ 0.05 EUR\n"
        )
        dialog = dialog_for(view, journal)

        typed(dialog, date(2026, 1, 10), "90")
        assert dialog.replaces_note.visible
        assert dialog.replaces_note.value == view.tr(
            "balance_check_replaces", date=format_date(date(2026, 1, 10), "en")
        )

        await dialog.submit.on_click(MagicMock())  # type: ignore[misc]

        assert stored(tmp_path).endswith("2026-01-11 balance Assets:Cash 90.00 ~ 0.05 EUR\n")
        assert len(journal.ledger.balance_checks) == 1
        typed(dialog, date(2026, 1, 9), "100")
        assert not dialog.replaces_note.visible

    asyncio.run(scenario())


def test_a_day_with_several_checks_cannot_take_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING + PASSING)
        dialog = dialog_for(view, journal)

        typed(dialog, date(2026, 1, 10), "90")

        assert dialog.day.occurred.error == view.tr("balance_check_taken")
        assert dialog.submit.disabled

    asyncio.run(scenario())


def test_a_refused_save_keeps_the_dialog_and_reports_the_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch)
        dialog = dialog_for(view, journal)
        typed(dialog, date(2026, 1, 10), "90")
        # Another entry arrives from elsewhere before the user confirms.
        (tmp_path / FILENAME).write_text(SOURCE + "\n; moved\n", encoding="utf-8")
        await journal.load()
        errors: list[Exception] = []
        monkeypatch.setattr(view, "_error", lambda exc, *a, **k: errors.append(exc))

        await dialog.submit.on_click(MagicMock())  # type: ignore[misc]

        assert [str(error) for error in errors] == ["crud_stale"]
        page.pop_dialog.assert_not_called()
        assert "balance" not in stored(tmp_path)
        assert not dialog.cancel.disabled

    asyncio.run(scenario())


# --- Earlier checks --------------------------------------------------------------------------


def many_checks(count: int) -> str:
    return "\n" + "".join(
        f"2026-01-{day:02} balance Assets:Cash {'90.00' if day <= 12 else '95.00'} EUR\n"
        for day in range(11, 11 + count)
    )


def test_earlier_checks_are_listed_newest_first_five_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, many_checks(9))
        dialog = dialog_for(view, journal)

        assert dialog.earlier.controls[0].value == view.tr("balance_check_earlier")  # type: ignore[attr-defined]
        assert len(rows(dialog)) == 5
        assert texts(rows(dialog)[0])[0] == view.tr(
            "balance_check_end_of", date=format_date(date(2026, 1, 18), "en")
        )
        assert dialog.more.visible

        dialog._show_more(MagicMock())

        assert len(rows(dialog)) == 9 and not dialog.more.visible

    asyncio.run(scenario())


def test_a_row_shows_the_amount_and_whether_it_matches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING + FAILING)
        dialog = dialog_for(view, journal)

        failing, passing = rows(dialog)

        assert texts(failing)[1:] == [
            format_amount(Decimal("95"), "en", "EUR"),
            view.tr(
                "balance_check_difference",
                difference=format_signed_amount(Decimal("5.00"), "en", "EUR"),
            ),
        ]
        assert any(isinstance(t, ft.Text) and t.color == ft.Colors.ERROR for t in walk(failing))
        assert texts(passing)[1:] == [
            format_amount(Decimal("90"), "en", "EUR"),
            view.tr("balance_check_matches"),
        ]
        assert not any(isinstance(t, ft.Text) and t.color == ft.Colors.ERROR for t in walk(passing))

    asyncio.run(scenario())


def test_a_row_has_native_change_and_delete_buttons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING)
        dialog = dialog_for(view, journal)

        change, delete = buttons(rows(dialog)[0])

        assert change.tooltip == view.tr("balance_check_change")
        assert delete.tooltip == view.tr("crud_delete")
        assert change.on_click is not None and delete.on_click is not None
        assert not any(isinstance(c, ft.Container) and c.on_click for c in walk(rows(dialog)[0]))

    asyncio.run(scenario())


def test_a_liability_row_shows_the_debt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(
            tmp_path, monkeypatch, "\n2026-01-13 balance Liabilities:Card -50.00 EUR\n"
        )
        dialog = dialog_for(view, journal, "Liabilities:Card")

        assert texts(rows(dialog)[0])[1] == format_amount(Decimal("50"), "en", "EUR")

    asyncio.run(scenario())


def test_change_fills_the_fields_and_saves_that_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(
            tmp_path, monkeypatch, "\n2026-01-20 balance Assets:Cash 90.00 EUR ; kept\n"
        )
        dialog = dialog_for(view, journal)
        change = buttons(rows(dialog)[0])[0]

        change.on_click(MagicMock(control=change))  # type: ignore[misc]

        assert dialog.dialog.title == view.tr("balance_check_change_title", account="Cash")
        assert dialog.day.occurred.value == date_input(date(2026, 1, 19), "en")
        assert dialog.amount.value == "90.00"
        assert not dialog.submit.disabled
        typed(dialog, date(2026, 1, 10), "90.00")
        assert not dialog.replaces_note.visible

        await dialog.submit.on_click(MagicMock())  # type: ignore[misc]

        assert stored(tmp_path).endswith("2026-01-11 balance Assets:Cash 90.00 EUR ; kept\n")
        assert len(journal.ledger.balance_checks) == 1
        page.pop_dialog.assert_called()

    asyncio.run(scenario())


def test_changing_onto_a_day_another_check_holds_is_refused_in_the_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING + FAILING)
        dialog = dialog_for(view, journal)
        change = buttons(rows(dialog)[0])[0]
        change.on_click(MagicMock(control=change))  # type: ignore[misc]

        typed(dialog, date(2026, 1, 10), "90")

        assert dialog.day.occurred.error == view.tr("balance_check_taken")
        assert dialog.submit.disabled

    asyncio.run(scenario())


def test_deleting_asks_first_then_removes_only_that_line_and_updates_the_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING + FAILING)
        dialog = dialog_for(view, journal)
        delete = buttons(rows(dialog)[1])[1]

        delete.on_click(MagicMock(control=delete))  # type: ignore[misc]

        confirm = page.show_dialog.call_args.args[0]
        assert confirm.title.controls[1].value == view.tr(
            "balance_check_delete", date=format_date(date(2026, 1, 10), "en")
        )
        assert texts(confirm.content)[0] == view.tr("balance_check_delete_body")
        assert "balance Assets:Cash 90.00" in stored(tmp_path)

        await confirm.actions[1].content.on_click(MagicMock())

        assert PASSING not in stored(tmp_path)
        assert FAILING in stored(tmp_path)
        assert len(rows(dialog)) == 1
        assert dialog.source == journal.source

    asyncio.run(scenario())


def test_cancelling_the_confirmation_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await opened(tmp_path, monkeypatch, "\n" + PASSING)
        dialog = dialog_for(view, journal)
        delete = buttons(rows(dialog)[0])[1]
        delete.on_click(MagicMock(control=delete))  # type: ignore[misc]
        confirm = page.show_dialog.call_args.args[0]

        confirm.actions[0].content.on_click(MagicMock())

        assert stored(tmp_path) == SOURCE + "\n" + PASSING

    asyncio.run(scenario())


# --- Desktop keyboard ------------------------------------------------------------------------


def keyboard_session() -> Session:
    connection = MagicMock()
    encode = configure_encode_object_for_msgpack(ft.BaseControl)
    connection.send_message.side_effect = lambda message: msgpack.packb(message, default=encode)
    session = Session(connection)
    session.page.platform = ft.PagePlatform.LINUX
    msgpack.packb(session.get_page_patch(), default=encode)
    return session


def test_on_the_desktop_enter_saves_only_when_the_check_matches_and_escape_cancels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session = keyboard_session()
        session.page.width = 1200
        monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
        monkeypatch.setattr(FinanceView, "_today", lambda _: TODAY)
        monkeypatch.setattr(FinanceView, "_start_visit_at_top", lambda _: None)
        view = FinanceView()
        view.startup_complete = True
        view.new_engine_enabled, view.new_engine_status = True, "available"
        (tmp_path / FILENAME).write_text(SOURCE, encoding="utf-8")
        view.journal = Journal(
            DesktopFolder(str(tmp_path), FILENAME),
            today=lambda: TODAY,
            reader=reader_factory(True),
        )
        await view.journal.load()
        view._refresh()
        item = account(view.journal)
        shown = BalanceCheckDialog(
            view, view.journal, item, item.name, currency=item.currencies[0], compact=lambda: False
        )
        shown.open()
        assert session.page._dialogs.controls[-1] is shown.dialog
        listener = shown.dialog.content
        assert isinstance(listener, ft.KeyboardListener)

        async def press(key: str) -> None:
            await session.dispatch_event(listener._i, "key_down", {"key": key})

        await session.dispatch_event(shown.amount._i, "focus", None)
        assert shown.amount.autofocus
        shown.amount.value = "12"
        shown._changed()
        await press("Enter")
        assert stored(tmp_path) == SOURCE
        assert shown.dialog.open

        shown.amount.value = "90"
        shown._changed()
        await press("Enter")
        assert stored(tmp_path).endswith("2026-02-01 balance Assets:Cash 90.00 EUR\n")

        again = BalanceCheckDialog(
            view, view.journal, item, item.name, currency=item.currencies[0], compact=lambda: False
        )
        again.open()
        await session.dispatch_event(
            again.dialog.content._i,  # type: ignore[union-attr]
            "key_down",
            {"key": "Escape"},
        )
        assert not again.dialog.open

    asyncio.run(scenario())


# --- The status line --------------------------------------------------------------------------


def failing_check(account_id: str, calculated: str, amount: str, day: date) -> BalanceCheck:
    return BalanceCheck(
        "balance-line-90",
        account_id,
        day,
        Decimal(amount),
        "EUR",
        None,
        Decimal(calculated),
        Decimal(calculated) - Decimal(amount),
    )


def test_a_save_that_breaks_a_check_says_which_and_by_how_much(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        journal.new_check_failures = (
            failing_check("Assets:Cash", "88.00", "90.00", date(2026, 1, 11)),
        )

        view._saved("backup")

        expected = view.tr(
            "saved_check_failed_one",
            name="Cash",
            date=format_date(date(2026, 1, 10), "en"),
            difference=format_signed_amount(Decimal("2.00"), "en", "EUR"),
        )
        assert view.message.value == expected
        assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE
        assert view.message_status.visible

    asyncio.run(scenario())


def test_a_save_that_breaks_several_checks_names_the_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        journal.new_check_failures = (
            failing_check("Assets:Cash", "88.00", "90.00", date(2026, 1, 11)),
            failing_check("Assets:Cash", "87.00", "90.00", date(2026, 1, 12)),
            failing_check("Liabilities:Card", "-40.00", "-50.00", date(2026, 1, 12)),
        )

        view._saved(None)

        assert view.message.value == view.tr("saved_check_failed_many", names="Cash, Card")
        assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE

    asyncio.run(scenario())


def test_a_plain_save_keeps_its_usual_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await opened(tmp_path, monkeypatch)

        view._saved("backup")

        assert view.message.value == view.tr("saved_backup")
        assert view.message_icon.icon == ft.Icons.CHECK_CIRCLE_OUTLINE

    asyncio.run(scenario())


def test_the_status_message_is_rendered_again_in_another_language(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        journal.new_check_failures = (
            failing_check("Assets:Cash", "88.00", "90.00", date(2026, 1, 11)),
        )
        view._saved("backup")
        english = view.message.value

        view.language = "uk"
        view._refresh_message()

        assert view.message.value != english
        assert view.message.value == view.tr(
            "saved_check_failed_one",
            name="Cash",
            date=format_date(date(2026, 1, 10), "uk"),
            difference=format_signed_amount(Decimal("2.00"), "uk", "EUR"),
        )

    asyncio.run(scenario())


def test_a_later_error_does_not_keep_the_old_message_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await opened(tmp_path, monkeypatch)
        journal.new_check_failures = (
            failing_check("Assets:Cash", "88.00", "90.00", date(2026, 1, 11)),
        )
        view._saved("backup")

        view._set_error(TimeoutError())
        view._refresh_message()

        assert view.message.value == view.tr("error_timeout")

    asyncio.run(scenario())
