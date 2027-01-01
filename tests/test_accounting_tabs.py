import asyncio
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import assert_deletion_title, change, click, field_of, unwrapped
from journal_fixtures import flat_balances

from app.domain.ledger import EPOCH, LedgerError
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.localization import date_input
from app.ui.datetime_fields import DateTimeFields
from app.ui.dialogs import EditorDialog
from app.ui.finance import FinanceView
from app.ui.layout import HoverRow
from app.ui.tree_style import CategoryMenuAnchor


def select_management_screen(view: FinanceView, index: int) -> None:
    view._navigate("categories" if index else "accounts")


def setup_view(monkeypatch: pytest.MonkeyPatch) -> tuple[FinanceView, MagicMock]:
    page = MagicMock(spec=ft.Page)
    page.width = 390
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    return FinanceView(), page


@pytest.mark.parametrize("width", [390, 1366])
@pytest.mark.parametrize("index", [0, 1])
def test_navigation_opens_standalone_management_screen(
    monkeypatch: pytest.MonkeyPatch, width: int, index: int
) -> None:
    view, page = setup_view(monkeypatch)
    page.width = width
    select_management_screen(view, 1 - index)
    view._navigate("home")
    screen = "categories" if index else "accounts"
    view._navigate(screen)
    assert view.current_screen == screen
    assert view.screen_host.content is getattr(view, f"{screen}_screen")
    assert not hasattr(view, "accounting_tabs")


@pytest.mark.parametrize("width", [390, 1366])
@pytest.mark.parametrize("index", [0, 1])
def test_management_navigation_matches_direct_and_sidebar_entry(
    monkeypatch: pytest.MonkeyPatch, width: int, index: int
) -> None:
    view, page = setup_view(monkeypatch)
    page.width = width
    select_management_screen(view, index)
    for entry in ("plain", "sidebar"):
        view._navigate("home")
        if entry == "plain" or width == 390:
            view._navigate("categories" if index else "accounts")
        else:
            view.nav_rail.selected_index = 4 + index
            view._rail_changed(MagicMock(control=view.nav_rail))
        assert view.current_screen == ("categories" if index else "accounts")
        assert view.screen_host.content is getattr(view, f"{view.current_screen}_screen")


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_standalone_management_screens_reuse_panels_and_localized_titles(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    view, _ = setup_view(monkeypatch)
    assert view.accounts_screen.controls == [view.accounts_panel]
    assert view.categories_screen.controls == [view.categories_panel]
    select_management_screen(view, 1)
    for width in [390, 800, 1366]:
        view.language = language
        view._refresh()
        view._apply_layout(width)
        view._navigate("settings")
        view._navigate("categories")
        assert view.screen_host.content is view.categories_screen
        assert view.page_title.value == view.tr("categories_title")
        assert view.accounts_panel.width == view.categories_panel.width
        for panel, button, listing in [
            (view.accounts_panel, view.account_save, view.account_list),
            (view.categories_panel, view.category_save, view.category_list),
        ]:
            assert panel.padding is None and panel.border_radius is None
            assert panel.border is None
            assert isinstance(panel.content, ft.Column)
            toolbar, content = panel.content.controls
            assert isinstance(toolbar, ft.Container)
            assert toolbar.alignment == ft.Alignment.CENTER_RIGHT
            toolbar = toolbar.content
            assert isinstance(toolbar, ft.Row) and toolbar.alignment == ft.MainAxisAlignment.END
            assert toolbar.controls == [button] and toolbar.wrap
            assert content is listing
            assert button.disabled
    select_management_screen(view, 0)
    assert view.screen_host.content is view.accounts_screen
    assert view.page_title.value == view.tr("accounts_title")


def test_welcome_create_account_link_opens_accounts_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view, _ = setup_view(monkeypatch)
    select_management_screen(view, 1)
    view._go_accounts(MagicMock())
    assert view.current_screen == "accounts"
    assert view.screen_host.content is view.accounts_screen


@pytest.mark.parametrize(
    ("platform", "preview"),
    [
        (ft.PagePlatform.ANDROID, False),
        (ft.PagePlatform.IOS, False),
        (ft.PagePlatform.LINUX, False),
        (ft.PagePlatform.WINDOWS, False),
        (ft.PagePlatform.MACOS, False),
        (ft.PagePlatform.LINUX, True),
    ],
)
def test_home_balance_card_width_matches_accounts_only_on_compact_mobile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, preview: bool
) -> None:
    async def scenario() -> None:
        page = MagicMock(spec=ft.Page, width=390)
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view = FinanceView(mobile_preview=preview)
        page.platform = platform
        page.web = False
        page.views = [MagicMock(spec=ft.View)]
        view.startup_complete = True
        view.did_mount()
        mobile = preview or platform in {ft.PagePlatform.ANDROID, ft.PagePlatform.IOS}
        assert view.desktop_navigation is not mobile
        if preview:
            assert page.views[0].on_confirm_pop != view._system_back
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_account("Cash", "Wallet", "USD", "25", opened=EPOCH)
        await journal.create_account("Euro", "Euro wallet", "EUR", "50", opened=EPOCH)
        view.journal = journal
        source = journal.source
        view._refresh()

        for width in (390, 320, 800, 1366, 390):
            page.width = width
            view._apply_layout(width)
            for refresh in (False, True):
                if refresh:
                    view._refresh()
                expected_width = width - 40 if width < 600 and mobile else 250
                assert len(view.home_balances.controls) == 2
                for home, accounts in zip(
                    view.home_balances.controls, view.account_list.controls, strict=True
                ):
                    assert isinstance(home, ft.Container)
                    assert isinstance(accounts, ft.Container)
                    assert home.width == expected_width
                    assert accounts.width is None
                    assert home.padding == 16 and accounts.padding == 8
                    assert home.border == accounts.border
                    assert home.border_radius == accounts.border_radius == 12
                if expected_width != 250:
                    assert expected_width == view.accounts_panel.width
        assert journal.source == source

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [320, 800, 1366])
@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_currency_groups_preserve_account_rows_and_actions_after_edit_and_reload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int, language: str
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        page.width = width
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_account("Zulu", "Zulu", "USD", opened=EPOCH)
        await journal.create_account("Alpha", "Alpha", "USD", opened=EPOCH)
        await journal.create_account(
            "Credit", "Credit", "EUR", "20", root="Liabilities", opened=EPOCH
        )
        await journal.edit_account("Assets:Zulu", "Zulu", None, False, journal.source)
        await journal.set_operating_currencies("USD EUR", journal.source)
        view.journal = journal
        view.language = language
        view._navigate("accounts")
        view._apply_layout(width)
        source = journal.source

        def check_rows(expected_usd: list[str]) -> None:
            assert view.journal is not None
            view._refresh()
            assert view.accounts_panel_content.controls[-1] is view.account_list
            assert not view.account_save.disabled
            identifiers = []
            for group, expected in zip(
                view.account_list.controls,
                [expected_usd, ["Liabilities:Credit"]],
                strict=True,
            ):
                assert isinstance(group, ft.Container) and group.width is None
                assert group.padding == 8 and group.border_radius == 12
                assert isinstance(group.content, ft.Column)
                heading, listing = group.content.controls
                assert isinstance(heading, ft.Container)
                assert heading.padding == ft.Padding(left=8, top=8, right=8)
                heading = heading.content
                assert isinstance(heading, ft.Text)
                currency = "EUR" if expected == ["Liabilities:Credit"] else "USD"
                assert heading.value == view.tr("currency_group", currency=currency)
                assert isinstance(listing, ft.Column)
                assert listing.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
                for row, identifier in zip(listing.controls, expected, strict=True):
                    assert isinstance(row, HoverRow) and isinstance(row.content, ft.Container)
                    assert row.border_radius == 8
                    assert row.content.padding == ft.Padding.symmetric(horizontal=8)
                    line = row.content.content
                    assert isinstance(line, ft.Row)
                    labels, operations, check, edit, remove = line.controls
                    assert isinstance(labels, ft.Column)
                    account = next(a for a in view.journal.ledger.accounts if a.id == identifier)
                    texts = [label.value for label in labels.controls if isinstance(label, ft.Text)]
                    assert texts[0] == account.name
                    assert (view.tr("crud_inactive_label") in texts) == (not account.active)
                    assert texts[-1] == view._account_balance_text(
                        identifier,
                        flat_balances(view.journal.ledger.balances())[identifier],
                        account.currencies[0],
                    )
                    for button, handler in (
                        (operations, view._show_entity_operations),
                        (edit, view._edit_entity),
                        (remove, view._delete_entity),
                    ):
                        assert isinstance(button, ft.IconButton)
                        assert button.data == ("account", identifier)
                        assert button.on_click == handler
                    # The new engine, on by default, can compare the row with the real balance.
                    assert isinstance(check, ft.IconButton)
                    assert check.icon == ft.Icons.FACT_CHECK_OUTLINED
                    assert check.tooltip == view.tr("balance_check_action")
                    identifiers.append(identifier)
            assert set(identifiers) == {a.id for a in view.journal.ledger.accounts}
            assert len(identifiers) == len(set(identifiers))

        check_rows(["Assets:Alpha", "Assets:Zulu"])
        assert journal.source == source == (tmp_path / FILENAME).read_text()
        await journal.edit_account("Assets:Zulu", "Aardvark", None, False, journal.source)
        check_rows(["Assets:Zulu", "Assets:Alpha"])
        view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await view.journal.load()
        check_rows(["Assets:Zulu", "Assets:Alpha"])

    asyncio.run(scenario())


def open_creation(view: FinanceView, page: MagicMock, category: bool) -> ft.AlertDialog:
    if category:
        view._create_category(MagicMock())
        view.category_root.value = "Income"
        view.category_id.value = "Work:Salary"
        view.category_name.value = "Salary"
    else:
        view._create_account(MagicMock())
        view.account_root.value = "Liabilities"
        view._account_type_changed(MagicMock())
        view.account_id.value = "Credit"
        view.account_name.value = "Credit card"
        view.currency.value = "UAH"
        view.opening.value = "200"
        assert view.opening.label == view.tr("transfer_owed")
    dialog = page.show_dialog.call_args.args[0]
    assert isinstance(dialog, ft.AlertDialog)
    assert dialog.modal and not dialog.scrollable
    assert isinstance(dialog.content, ft.Column)
    assert dialog.content.scroll == ft.ScrollMode.AUTO
    assert dialog.content.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
    return dialog


async def submit(dialog: ft.AlertDialog) -> None:
    button = dialog.actions[-1]
    assert isinstance(button, ft.TextButton) and button.on_click is not None
    await cast(Callable[[object], Awaitable[None]], button.on_click)(MagicMock())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize("width", [390, 800, 1366])
def test_account_creation_fields_have_matching_widths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, width: int
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        view.language = language
        view._refresh()
        view._apply_layout(width)
        view._create_account(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        assert isinstance(dialog.content, ft.Column)
        assert dialog.content.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
        account_type_row = dialog.content.controls[0]
        assert isinstance(account_type_row, ft.Row)
        assert [field_of(c) for c in account_type_row.controls] == [view.account_root]
        assert view.account_root.expand is True
        assert account_type_row.width is None and not account_type_row.wrap
        alternatives = view.account_suggestion_alternatives
        assert not alternatives.visible
        view.account_name.value = "Synthetic bank"
        view._account_attributes_changed(MagicMock())
        assert alternatives.visible and alternatives.options
        alternatives_row = next(
            control
            for control in dialog.content.controls
            if isinstance(control, ft.Row)
            and [field_of(c) for c in control.controls] == [alternatives]
        )
        assert alternatives.expand is True and alternatives.width is None
        assert alternatives_row.width is None and not alternatives_row.wrap
        selected = alternatives.options[0].key
        alternatives.value = selected
        view._account_suggestion_selected(MagicMock(control=alternatives))
        assert view.account_id.value == selected and view.account_code_manual
        view.account_name.value = ""
        view._account_attributes_changed(MagicMock())
        assert not alternatives.visible
        fields = [
            view.account_name,
            view.account_id,
            view.currency,
            view.opening,
            *(
                control
                for control in dialog.content.controls
                if isinstance(control, DateTimeFields)
            ),
        ]
        assert len(fields) == 6
        assert all(field.width == view.account_name.width == 320 for field in fields)

    asyncio.run(scenario())


@pytest.mark.parametrize("language,width", [("en", 1366), ("uk", 390), ("ru", 800)])
def test_category_creation_dropdowns_fill_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, width: int
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        view.language = language
        view._refresh()
        view._apply_layout(width)
        view._create_category(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        assert isinstance(dialog.content, ft.Column)
        assert dialog.content.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
        for dropdown in (view.category_root, view.category_parent):
            row = next(
                control
                for control in dialog.content.controls
                if isinstance(control, ft.Row)
                and (
                    [field_of(c) for c in control.controls] == [dropdown]
                    or (
                        len(control.controls) == 1
                        and isinstance(unwrapped(control.controls[0]), CategoryMenuAnchor)
                        and field_of(control.controls[0]) is dropdown
                    )
                )
            )
            assert row.width is None and not row.wrap
            assert dropdown.expand is True and dropdown.width is None
            if dropdown is view.category_parent and width <= 599:
                assert isinstance(unwrapped(row.controls[0]), CategoryMenuAnchor)
                assert dropdown.menu_height == 672
            else:
                assert field_of(row.controls[0]) is dropdown

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("language,width", [("en", 1366), ("uk", 390), ("ru", 800)])
def test_entity_edit_codes_are_fully_visible_and_fields_fill_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, language: str, width: int
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food", opened=EPOCH)
        await journal.create_account("Cash", "Cash", "UAH", opened=EPOCH)
        view.journal = journal
        view.language = language
        view._refresh()
        view._apply_layout(width)
        item = journal.ledger.categories[0] if category else journal.ledger.accounts[0]
        before = journal.source
        view._edit_entity(
            MagicMock(control=ft.IconButton(data=("category" if category else "account", item.id)))
        )
        dialog = page.show_dialog.call_args.args[0]
        assert isinstance(dialog.content, ft.Column)
        code = next(
            control
            for control in dialog.content.controls
            if isinstance(control, ft.Text) and control.value == item.id
        )
        assert code.selectable
        assert code.size is None and code.color is None
        assert code.max_lines is None and not code.no_wrap
        assert code.weight == ft.FontWeight.BOLD
        assert dialog.content.horizontal_alignment == ft.CrossAxisAlignment.STRETCH
        name = next(
            control
            for control in map(field_of, dialog.content.controls)
            if isinstance(control, ft.TextField)
            and control.label == view.tr("category_name" if category else "account_name")
        )
        assert name.width is None and name.value == item.name
        if not category:
            opening = next(
                control
                for control in map(field_of, dialog.content.controls)
                if isinstance(control, ft.TextField) and control.label == view.tr("opening_balance")
            )
            assert opening.width is None
            when = next(
                control
                for control in dialog.content.controls
                if isinstance(control, DateTimeFields)
            )
            assert when.occurred.expand is True
            date_row = when.controls[0]
            assert isinstance(date_row, ft.Row) and date_row.width is None
        else:
            when = next(
                control
                for control in dialog.content.controls
                if isinstance(control, DateTimeFields)
            )
            assert when.occurred.value == date_input(item.opened, language)
            assert when.occurred.label == view.tr("category_available_date")
        view._dismiss(MagicMock())
        assert journal.source == before

    asyncio.run(scenario())


def test_category_edit_saves_availability_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food", opened=EPOCH)
        view.journal = journal
        view._edit_entity(MagicMock(control=ft.IconButton(data=("category", "Expenses:Food"))))

        dialog = page.show_dialog.call_args.args[0]
        effective = next(
            control for control in dialog.content.controls if isinstance(control, DateTimeFields)
        )
        opened = date(2000, 1, 1)
        effective.occurred.value = date_input(opened, view.language)
        await submit(dialog)

        assert journal.ledger.categories[0].opened == opened
        assert "2000-01-01 open Expenses:Food" in journal.source

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kind,reason",
    [
        ("account", "opening"),
        ("account", "history"),
        ("category", "history"),
        ("category", "children"),
        ("category", "both"),
    ],
)
@pytest.mark.parametrize(
    "language,title",
    [("en", "Cannot delete"), ("uk", "Неможливо видалити"), ("ru", "Невозможно удалить")],
)
@pytest.mark.parametrize("edit", [False, True])
def test_protected_delete_explains_the_reason_before_explicit_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    reason: str,
    language: str,
    title: str,
    edit: bool,
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_account(
            "Cash",
            "Cash",
            "UAH",
            "100" if reason == "opening" else "",
            opened=EPOCH,
            opening_date=EPOCH,
        )
        await journal.create_category("Food", "Food", opened=EPOCH)
        if reason in {"history", "both"}:
            await journal.add_expense("Assets:Cash", "Expenses:Food", "10", "", "2026-10-18")
        if reason in {"children", "both"}:
            await journal.create_category("Food:Meals", "Meals", opened=EPOCH)
        view.journal = journal
        view.language = language
        identifier = "Expenses:Food" if kind == "category" else "Assets:Cash"
        original = journal.source
        backups = set((tmp_path / "backups").iterdir())
        view._delete_entity(MagicMock(control=ft.IconButton(data=(kind, identifier))))
        dialog = page.show_dialog.call_args.args[0]
        assert_deletion_title(dialog, title)
        assert dialog.modal and dialog.scrollable
        assert isinstance(dialog.content, ft.Column)
        assert all(isinstance(control, ft.Text) for control in dialog.content.controls)
        code = dialog.content.controls[0]
        assert isinstance(code, ft.Text)
        assert code.value == identifier
        assert code.size == 12 and code.color == ft.Colors.OUTLINE
        text = [c.value for c in dialog.content.controls if isinstance(c, ft.Text)]
        assert identifier in text
        assert (view.tr("crud_has_history") in text) == (reason in {"opening", "history", "both"})
        assert (view.tr("crud_children") in text) == (reason in {"children", "both"})
        assert [button.content for button in dialog.actions] == [
            view.tr("crud_cancel"),
            view.tr("crud_edit"),
        ]
        page.show_dialog.assert_called_once()
        click(dialog.actions[1 if edit else 0])
        page.pop_dialog.assert_called_once()
        if edit:
            editor = page.show_dialog.call_args.args[0]
            assert editor is not dialog and editor.title == view.tr("crud_edit")
            assert isinstance(editor.content, ft.Column)
            active = next(c for c in editor.content.controls if isinstance(c, ft.Checkbox))
            assert active.value is True
        else:
            page.show_dialog.assert_called_once()
        assert journal.source == original == (tmp_path / FILENAME).read_text()
        assert set((tmp_path / "backups").iterdir()) == backups

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_unused_entity_still_gets_a_real_delete_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, cancel: bool
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_account("Cash", "Cash", "UAH", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        view.journal = journal
        identifier = "Expenses:Food" if category else "Assets:Cash"
        original = journal.source
        view._delete_entity(
            MagicMock(
                control=ft.IconButton(data=("category" if category else "account", identifier))
            )
        )
        dialog = page.show_dialog.call_args.args[0]
        assert_deletion_title(dialog, view.tr("crud_confirm"))
        assert dialog.actions[-1].content == view.tr("crud_delete")
        assert isinstance(dialog.content, ft.Column)
        code = next(
            item
            for item in dialog.content.controls
            if isinstance(item, ft.Text) and item.value == identifier
        )
        assert code.selectable and code.size == 12 and code.color == ft.Colors.OUTLINE
        if cancel:
            click(dialog.actions[0])
            assert journal.source == original
        else:
            await submit(dialog)
            items = journal.ledger.categories if category else journal.ledger.accounts
            assert all(item.id != identifier for item in items)
            assert any(p.read_text() == original for p in (tmp_path / "backups").iterdir())
        page.pop_dialog.assert_called_once()
        assert view.error_message is None

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
def test_creation_dialog_saves_and_clears_only_submitted_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        view._refresh()
        assert not view.account_save.disabled and not view.category_save.disabled
        dialog = open_creation(view, page, category)
        assert isinstance(dialog.content, ft.Column)
        content = dialog.content
        date_fields = [
            control for control in content.controls if isinstance(control, DateTimeFields)
        ]
        assert len(date_fields) == (1 if category else 2)
        chosen_date = date(2026, 1, 10)
        if category:
            date_fields[0].occurred.value = date_input(chosen_date, view.language)
        else:
            date_fields[0].occurred.value = date_input(EPOCH, view.language)
            date_fields[1].occurred.value = date_input(chosen_date, view.language)
        if category:
            view.account_name.value = "Other account draft"
        else:
            view.category_name.value = "Other category draft"
        view._refresh()
        view._apply_layout(390)
        await submit(dialog)
        assert view.error_message is None
        page.pop_dialog.assert_called_once()
        if category:
            assert any(c.id == "Income:Work:Salary" for c in journal.ledger.categories)
            assert (
                next(c for c in journal.ledger.categories if c.id == "Income:Work:Salary").opened
                == chosen_date
            )
            assert view.category_id.value == view.category_name.value == ""
            assert view.account_name.value == "Other account draft"
        else:
            assert journal.ledger.accounts[0].id == "Liabilities:Credit"
            assert journal.ledger.accounts[0].opened == EPOCH
            assert journal.ledger.transactions[0].date == chosen_date
            assert flat_balances(journal.ledger.balances())["Liabilities:Credit"] == -200
            assert view.account_id.value == view.account_name.value == view.opening.value == ""
            assert view.category_name.value == "Other category draft"
        assert (tmp_path / FILENAME).read_text() == journal.source

    asyncio.run(scenario())


def test_account_suggestion_tracks_attributes_and_respects_manual_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_account("Monobank:UAH", "Монобанк гривнева", "UAH")
        view.journal = journal
        view._create_account(MagicMock())
        assert view.account_suggestion_regenerate.disabled
        view.account_name.value = "Монобанк, доларова картка"
        view.currency.value = "USD"
        view._account_attributes_changed(MagicMock())
        assert view.account_id.value == "Assets:Monobank:USD"
        assert view.account_suggestion_status.value == view.tr("code_suggestion_status")
        assert view.account_suggestion_regenerate.disabled

        view.account_root.value = "Liabilities"
        view._account_attributes_changed(MagicMock())
        assert view.account_id.value == "Liabilities:Loans:Monobank:USD"
        view.account_root.value = "Assets"
        view._account_attributes_changed(MagicMock())

        view.account_id.value = "Assets:Cash:USD"
        view._account_code_changed(MagicMock())
        view.account_name.value = "ПриватБанк картка"
        view.currency.value = "EUR"
        view._account_attributes_changed(MagicMock())
        assert view.account_id.value == "Assets:Cash:USD"
        assert view.account_suggestion_status.value == view.tr("code_suggestion_manual")
        assert not view.account_suggestion_regenerate.disabled

        view._regenerate_account_suggestion(MagicMock())
        assert view.account_id.value == "Assets:Bank:Privatbank:EUR"
        assert not view.account_code_manual
        assert view.account_suggestion_regenerate.disabled

    asyncio.run(scenario())


def test_category_suggestion_tracks_parent_and_manual_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _ = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food")
        await journal.create_category("Transport", "Transport")
        view.journal = journal
        view._create_category(MagicMock())
        assert view.category_suggestion_regenerate.disabled
        view.category_parent.value = "Expenses:Food"
        view.category_name.value = "Кафе"
        view._category_attributes_changed(MagicMock())
        assert view.category_id.value == "Expenses:Food:Cafe"
        assert view.category_suggestion_regenerate.disabled

        view.category_root.value = "Income"
        view._category_type_changed(MagicMock())
        assert view.category_id.value == "Income:Cafe"
        view.category_root.value = "Expenses"
        view._category_type_changed(MagicMock())
        view.category_parent.value = "Expenses:Food"
        view._category_attributes_changed(MagicMock())

        view.category_id.value = "Expenses:Food:Dining"
        view._category_code_changed(MagicMock())
        view.category_parent.value = "Expenses:Transport"
        view._category_attributes_changed(MagicMock())
        assert view.category_id.value == "Expenses:Food:Dining"
        assert view.category_suggestion_status.value == view.tr("code_suggestion_invalid")
        assert not view.category_suggestion_regenerate.disabled

        view._regenerate_category_suggestion(MagicMock())
        assert view.category_id.value == "Expenses:Transport:Cafe"
        assert not view.category_code_manual
        assert view.category_suggestion_regenerate.disabled

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("failure", ["storage", "validation", "source", "journal"])
def test_creation_failure_keeps_draft_and_does_not_close_dialog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, failure: str
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        dialog = open_creation(view, page, category)
        if failure == "storage":
            monkeypatch.setattr(
                journal,
                "create_category" if category else "create_account",
                AsyncMock(side_effect=OSError("synthetic write failure")),
            )
        elif failure == "validation":
            (view.category_id if category else view.account_id).value = "invalid path!"
        elif failure == "source":
            await journal.create_category("External", "External")
        else:
            view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
            await view.journal.load()
        original = journal.source
        previous_status = view.message.value
        await submit(dialog)
        assert page.show_dialog.call_count == 2
        if failure == "validation":
            error = page.show_dialog.call_args.args[0]
            assert isinstance(error.content, ft.Text) and error.content.value
            assert view.message.value == previous_status
        else:
            assert view.error_message or view.message_key == "error_unexpected"
        assert journal.source == original
        page.pop_dialog.assert_not_called()
        assert (view.category_name if category else view.account_name).value == (
            "Salary" if category else "Credit card"
        )
        assert not dialog.actions[-1].disabled
        assert isinstance(dialog.content, ft.Column)
        restore = (
            view.category_suggestion_regenerate if category else view.account_suggestion_regenerate
        )
        assert restore.disabled
        assert all(
            not control.disabled for control in dialog.content.controls if control != restore
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
@pytest.mark.parametrize("manual", [False, True])
def test_restore_suggested_code_relevance_survives_failed_save_and_reopening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, manual: bool
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = view.journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        create = view._create_category if category else view._create_account
        update = view._category_attributes_changed if category else view._account_attributes_changed
        code_changed = view._category_code_changed if category else view._account_code_changed
        choose = (
            view._category_suggestion_selected if category else view._account_suggestion_selected
        )
        name = view.category_name if category else view.account_name
        code = view.category_id if category else view.account_id
        restore = (
            view.category_suggestion_regenerate if category else view.account_suggestion_regenerate
        )
        alternatives = (
            view.category_suggestion_alternatives
            if category
            else view.account_suggestion_alternatives
        )
        create(MagicMock())
        assert restore.disabled
        code.value = "Expenses:Manual" if category else "Assets:Manual"
        code_changed(MagicMock())
        assert restore.disabled
        name.value = "Продукти" if category else "Synthetic bank"
        update(MagicMock())
        assert not restore.disabled
        click(restore)
        assert restore.disabled
        assert alternatives.options
        alternatives.value = alternatives.options[0].key
        choose(MagicMock(control=alternatives))
        assert not restore.disabled
        if not manual:
            click(restore)
        assert restore.disabled is not manual
        expected = code.value
        name.value = " "
        update(MagicMock())
        assert restore.disabled
        name.value = "Продукти" if category else "Synthetic bank"
        update(MagicMock())
        assert restore.disabled is not manual
        dialog = page.show_dialog.call_args.args[0]
        before = journal.source
        monkeypatch.setattr(
            journal,
            "create_category" if category else "create_account",
            AsyncMock(side_effect=LedgerError("crud_code_invalid")),
        )
        await submit(dialog)
        assert restore.disabled is not manual
        assert code.value == expected
        assert journal.source == before
        page.pop_dialog.assert_not_called()
        view._dismiss(MagicMock())
        assert journal.ready
        assert name.value and name.value.strip()
        create(MagicMock())
        assert restore.disabled is not manual
        assert code.value == expected

    asyncio.run(scenario())


@pytest.mark.parametrize("category", [False, True])
def test_cancel_preserves_creation_draft_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        view.journal = journal
        original = journal.source
        dialog = open_creation(view, page, category)
        view._dismiss(MagicMock())
        page.pop_dialog.assert_called_once()
        assert journal.source == original
        assert not (tmp_path / FILENAME).exists()
        (view._create_category if category else view._create_account)(MagicMock())
        assert (view.category_name if category else view.account_name).value == (
            "Salary" if category else "Credit card"
        )
        assert page.show_dialog.call_args.args[0] is not dialog

    asyncio.run(scenario())


def open_subcategory(
    view: FinanceView, page: MagicMock, parent: str
) -> tuple[EditorDialog, dict[str, ft.Control]]:
    """The form that a category's own Add subcategory opens, and its fields."""
    assert view.journal is not None
    item = next(item for item in view.journal.ledger.categories if item.id == parent)
    (button,) = view._add_subcategory_actions(item)
    assert isinstance(button, ft.IconButton)
    click(button)
    dialog = page.show_dialog.call_args.args[0]
    assert isinstance(dialog, EditorDialog)
    fields: dict[str, ft.Control] = {}
    for control in dialog.form.controls:
        for child in control.controls if isinstance(control, ft.Row) else [control]:
            child = child.dropdown if isinstance(child, CategoryMenuAnchor) else child
            child = field_of(child)
            if isinstance(child, (ft.TextField, ft.Dropdown)) and child.data:
                fields[str(child.data)] = child
    return dialog, fields


@pytest.mark.parametrize("root", ["Expenses", "Income"])
def test_add_subcategory_fills_in_the_parent_and_adds_one_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root: str
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food", root=root)
        view.journal = journal
        original = journal.source
        dialog, fields = open_subcategory(view, page, f"{root}:Food")
        parent = fields["quick_category_parent"]
        name, code = fields["quick_category_name"], fields["quick_category_path"]
        assert isinstance(parent, ft.Dropdown) and parent.value == f"{root}:Food"
        assert isinstance(name, ft.TextField) and isinstance(code, ft.TextField)
        assert not name.value and not code.value
        heading = dialog.form.controls[0]
        assert isinstance(heading, ft.Text)
        assert heading.value == view.tr("kind_income" if root == "Income" else "kind_expense")
        name.value = "Snacks"
        change(name)
        assert code.value == f"{root}:Food:Snacks"
        assert journal.source == original
        await submit(dialog)
        page.pop_dialog.assert_called_once()
        added = [line for line in journal.source.splitlines() if line not in original.splitlines()]
        assert [line for line in added if " open " in line] == [
            next(line for line in added if f"open {root}:Food:Snacks" in line)
        ]
        assert view.error_message is None

    asyncio.run(scenario())


def test_add_subcategory_keeps_the_unfinished_create_category_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food")
        view.journal = journal
        original = journal.source
        open_creation(view, page, True)
        # A typed code stays; an untouched one follows the name.
        view._category_code_changed(MagicMock())
        view._dismiss(MagicMock())
        _, fields = open_subcategory(view, page, "Expenses:Food")
        name = fields["quick_category_name"]
        assert isinstance(name, ft.TextField)
        name.value = "Snacks"
        change(name)
        view._dismiss(MagicMock())
        view._create_category(MagicMock())
        assert view.category_root.value == "Income"
        assert view.category_id.value == "Work:Salary"
        assert view.category_name.value == "Salary"
        assert journal.source == original
        assert (tmp_path / FILENAME).read_text(newline="") == original

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["collision", "storage"])
def test_refused_subcategory_keeps_its_form_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    async def scenario() -> None:
        view, page = setup_view(monkeypatch)
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
        await journal.load()
        await journal.create_category("Food", "Food")
        await journal.create_category("Food:Snacks", "Snacks")
        view.journal = journal
        original = journal.source
        dialog, fields = open_subcategory(view, page, "Expenses:Food")
        name, code = fields["quick_category_name"], fields["quick_category_path"]
        assert isinstance(name, ft.TextField) and isinstance(code, ft.TextField)
        name.value = "Snacks again"
        change(name)
        if failure == "collision":
            code.value = "Expenses:Food:Snacks"
            change(code)
        else:
            monkeypatch.setattr(
                journal,
                "create_category",
                AsyncMock(side_effect=OSError("synthetic write failure")),
            )
        typed = code.value
        await submit(dialog)
        page.pop_dialog.assert_not_called()
        assert page.show_dialog.call_count == 2
        message = page.show_dialog.call_args.args[0]
        assert isinstance(message.content, ft.Text) and message.content.value
        assert (name.value, code.value) == ("Snacks again", typed)
        assert not dialog.actions[-1].disabled
        if failure == "collision":
            assert view.error_message is None
        else:
            assert view.error_message or view.message_key == "error_unexpected"
        assert journal.source == original
        assert (tmp_path / FILENAME).read_text(newline="") == original

    asyncio.run(scenario())


def test_add_subcategory_refuses_a_parent_that_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    view, page = setup_view(monkeypatch)
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME))
    asyncio.run(journal.load())
    view.journal = journal
    view._add_subcategory(MagicMock(control=MagicMock(data=("category", "Expenses:Gone"))))
    message = page.show_dialog.call_args.args[0]
    assert not isinstance(message, EditorDialog)
    page.show_dialog.assert_called_once()
