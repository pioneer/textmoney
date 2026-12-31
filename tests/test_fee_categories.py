import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.controls.device_info import DeviceInfo
from form_controls import category_content, change, click, click_async, field_of, transaction_form

from app.domain.ledger import BANK_FEES
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.journal_files import JournalText
from app.infrastructure.preferences import (
    DesktopPreferences,
    FeePreferences,
    PreferencesError,
    fee_category_in_branches,
)
from app.journal import FILENAME, Journal
from app.ui.finance import DEFAULT_FEE_KEY, FEE_CATEGORIES_KEY, FinanceView

BRANCH = "Expenses:Fees"
CHILD = "Expenses:Fees:Bank"
LEAF = "Expenses:Fees:Bank:Monthly"
SOURCE = """option "operating_currency" "USD"
2000-01-01 open Assets:Cash USD
2000-01-01 open Assets:Other USD
2000-01-01 open Expenses:Fees:Bank:Monthly
    name: "Monthly"
2000-01-01 open Expenses:Food
2000-01-01 open Expenses:Fees-Other
2000-01-01 open Expenses:Fees:Bank
    name: "Bank"
2000-01-01 open Expenses:Fees:Card
    name: "Card"
2000-01-01 open Expenses:Fees
    name: "Fees"
2000-01-01 open Income:Salary
"""


async def setup(
    path: Path, monkeypatch: pytest.MonkeyPatch, *, restricted: bool = True
) -> tuple[FinanceView, MagicMock, Journal]:
    (path / FILENAME).write_text(SOURCE, newline="")
    journal = Journal(DesktopFolder(str(path), FILENAME))
    await journal.load()
    page = MagicMock(spec=ft.Page)
    page.width = 1366
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.journal = journal
    view.preferences = DesktopPreferences(path / "preferences.json")
    await view._load_shared_defaults(reset=("account", "commission"))
    if restricted:
        assert view.shared_defaults
        await view.shared_defaults.save("commission", FeePreferences((BRANCH,), CHILD), ())
        await view._load_shared_defaults(reset=("commission",))
    view._refresh()
    return view, page, journal


def checkbox(view: FinanceView, identifier: str) -> ft.Checkbox:
    for container in view.fee_category_choices.controls:
        assert isinstance(container, ft.Container)
        control = container.content
        assert isinstance(control, ft.Checkbox)
        if control.data == identifier:
            return control
    raise AssertionError(identifier)


def select(view: FinanceView, identifier: str, enabled: bool) -> None:
    control = checkbox(view, identifier)
    assert not control.disabled
    control.value = enabled
    view._fee_branch_changed(MagicMock(control=control))


def test_fee_preferences_roundtrip_and_component_aware_descendants() -> None:
    setting = FeePreferences((BRANCH, BANK_FEES), CHILD)
    assert FeePreferences.parse(setting.serialize()) == setting
    assert fee_category_in_branches(BRANCH, setting.branches)
    assert fee_category_in_branches(LEAF, setting.branches)
    assert not fee_category_in_branches("Expenses:Fees-Other", setting.branches)
    assert not fee_category_in_branches("Income:Fees", setting.branches)


@pytest.mark.parametrize(
    "value",
    [
        "broken",
        "null",
        "[]",
        "{}",
        '{"branches": [], "default": "Expenses:Bank-Fees"}',
        '{"branches": ["Expenses:Fees"], "default": "Expenses:Food"}',
        '{"branches": ["Expenses"], "default": "Income:Salary"}',
        '{"branches": ["Expenses"], "default": "Expenses"}',
        '{"branches": [3], "default": "Expenses:Fees"}',
        '{"branches": ["Expenses:bad"], "default": "Expenses:bad"}',
        '{"branches": "Expenses", "default": "Expenses:Fees"}',
        '{"branches": ["Expenses"], "default": false}',
        '{"branches": ["Expenses"], "default": "Expenses:Fees", "extra": 1}',
    ],
)
def test_invalid_fee_preferences_are_explicit_errors(value: str) -> None:
    with pytest.raises(PreferencesError, match="fee_categories_invalid"):
        FeePreferences.parse(value)


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
@pytest.mark.parametrize("width", [390, 1366])
@pytest.mark.parametrize("kind", ["expense", "income", "transfer"])
def test_every_fee_selector_shows_hierarchy_and_only_configured_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, width: int, kind: str
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        view.language, page.width = language, width
        view._refresh()
        expected = [BRANCH, CHILD, LEAF, BRANCH + ":Card"]
        assert [o.key for o in view.default_fee.options] == ["", *expected]
        choices, options = view.fee_category_choices.controls, view.default_fee.options
        view._refresh()
        assert view.fee_category_choices.controls is choices
        assert view.default_fee.options is options
        assert [o.text for o in view.default_fee.options] == [
            view.tr("default_fee_none"),
            "Fees",
            "  Bank",
            "    Monthly",
            "  Card",
        ]
        assert all(checkbox(view, identifier).tooltip is None for identifier in expected)
        assert checkbox(view, BRANCH).value
        assert checkbox(view, LEAF).value and checkbox(view, LEAF).disabled
        assert not checkbox(view, "Expenses:Fees-Other").value
        view._new_transaction(MagicMock())
        form = transaction_form(page.show_dialog.call_args.args[0])
        form.sign.selected = {{"expense": "-", "income": "+", "transfer": "transfer"}[kind]}
        change(form.sign)
        form.fee_enabled.value = True
        change(form.fee_enabled)
        assert [(o.key, o.text) for o in form.fee_category.options] == [
            (o.key, o.text) for o in view.default_fee.options[1:]
        ]
        assert form.fee_category.value == CHILD and not form.fee_category.disabled
        assert journal.source == SOURCE

    asyncio.run(scenario())


@pytest.mark.parametrize("branch", [BRANCH, "Expenses:Processing"])
def test_inline_fee_category_enforces_branches_and_preserves_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: str
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        default = FeePreferences((branch,), branch)
        view.fee_preferences = default
        view._new_transaction(MagicMock())
        parent = page.show_dialog.call_args.args[0]
        form = transaction_form(parent)
        assert not form.fee_category.visible and not form.fee_category_create.visible
        form.account.value = "Assets:Cash"
        form.category.value = "Expenses:Food"
        form.amount.value = "20"
        form.description.value = "Draft"
        form.fee_enabled.value = True
        change(form.fee_enabled)
        form.fee.value = "3"
        assert form.fee_category.visible and form.fee_category_create.visible

        click(form.fee_category_create)
        child = page.show_dialog.call_args.args[0]
        assert isinstance(child, ft.AlertDialog) and isinstance(child.content, ft.Column)
        fields = {
            item.data: item
            for item in map(field_of, child.content.controls)
            if isinstance(item, ft.TextField)
        }
        path, name = fields["quick_category_path"], fields["quick_category_name"]
        name.value = "Service"
        change(name)
        proposed = path.value
        assert proposed == branch + ":Service"
        path.value = "Expenses:Fees-Other:Service"
        action = child.actions[-1]
        assert isinstance(action, ft.TextButton)
        await click_async(action)
        assert view.error_message == "fee_category_branch_required"
        page.pop_dialog.assert_not_called()
        assert journal.source == SOURCE
        assert form.category.value == "Expenses:Food"

        path.value = proposed
        await click_async(action)
        page.pop_dialog.assert_called_once()
        assert form.fee_category.value == proposed
        assert proposed in {item.key for item in form.fee_category.options}
        assert form.category.value == "Expenses:Food"
        assert (form.description.value, form.amount.value, form.fee.value) == ("Draft", "20", "3")
        assert not journal.ledger.transactions
        assert view.fee_preferences == default
        await click_async(parent.actions[-1])
        assert view.error_message is None
        transaction = journal.ledger.transactions[-1]
        details = journal.ledger.cashflow_details(transaction, default.rule())
        assert details.account.account == "Assets:Cash"
        assert details.category.account == "Expenses:Food"
        assert details.fee_category == proposed

    asyncio.run(scenario())


def test_inline_fee_category_explains_when_all_permitted_branches_are_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch)
        path = tmp_path / FILENAME
        path.write_text(
            SOURCE.replace('    name: "Fees"', '    name: "Fees"\n    textmoney-active: FALSE')
        )
        await journal.load()
        assert not journal.ledger.category_active(CHILD)
        view._new_transaction(MagicMock())
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        form.fee_enabled.value = True
        change(form.fee_enabled)
        assert form.fee_category.visible and not form.fee_category_create.visible
        notice = view.tr("fee_category_branch_required")
        assert form.advanced.controls is not None
        (advanced_content,) = form.advanced.controls
        assert isinstance(advanced_content, ft.Column)
        fee_fields = next(
            item
            for item in advanced_content.controls
            if isinstance(item, ft.Column) and form.fee_enabled in item.controls
        )
        assert any(
            isinstance(item, ft.Text) and item.value == notice and item.visible
            for item in fee_fields.controls
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("show_codes", [True, False])
def test_fee_selector_disambiguates_duplicate_names_without_exposing_checklist_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        view.show_codes = show_codes
        await journal.create_category("Fees:Card-Other", "Card")
        view.fee_branches_draft = (BRANCH,)
        view._render_fee_settings()

        duplicates = [
            option
            for option in view.default_fee.options
            if option.key in {"Expenses:Fees:Card", "Expenses:Fees:Card-Other"}
        ]
        assert [option.text for option in duplicates] == (
            ["  Card (Expenses:Fees:Card)", "  Card (Expenses:Fees:Card-Other)"]
            if show_codes
            else ["  Card (#1)", "  Card (#2)"]
        )
        for option in duplicates:
            label = category_content(option).content
            assert isinstance(label, ft.Text) and label.spans
            assert label.spans[0].style
            assert label.spans[0].style.color == ft.Colors.OUTLINE
        assert all(
            isinstance(container, ft.Container)
            and isinstance(container.content, ft.Checkbox)
            and container.content.tooltip is None
            for container in view.fee_category_choices.controls
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("show_codes", [True, False])
def test_unavailable_fee_choice_uses_name_when_known_and_code_only_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, show_codes: bool
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        view.show_codes = show_codes
        await journal.create_category("Old-Fee", "Old fee")
        await journal.edit_category("Expenses:Old-Fee", "Old fee", False, journal.source)
        view.fee_branches_draft = ("Expenses",)
        view.default_fee.value = "Expenses:Old-Fee"
        view._render_fee_settings()
        option = next(item for item in view.default_fee.options if item.key == "Expenses:Old-Fee")
        assert option.text == (
            "Old fee (unavailable) (Expenses:Old-Fee)" if show_codes else "Old fee (unavailable)"
        )
        assert option.content is not None

        view.default_fee.value = "Expenses:Missing"
        view._render_fee_settings()
        option = next(item for item in view.default_fee.options if item.key == "Expenses:Missing")
        assert option.text == (
            "Missing (Expenses:Missing) (unavailable)" if show_codes else "Missing (unavailable)"
        )

    asyncio.run(scenario())


def test_branch_settings_save_atomically_and_future_descendants_are_included(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        assert checkbox(view, "Expenses").value
        assert checkbox(view, BRANCH).disabled
        assert [o.key for o in view.default_fee.options] == [
            "",
            BANK_FEES,
            BRANCH,
            CHILD,
            LEAF,
            BRANCH + ":Card",
            "Expenses:Fees-Other",
            "Expenses:Food",
        ]
        assert [
            container.content.data
            for container in view.fee_category_choices.controls
            if isinstance(container, ft.Container) and isinstance(container.content, ft.Checkbox)
        ] == ["Expenses", *(o.key for o in view.default_fee.options[1:])]
        select(view, "Expenses", False)
        select(view, BRANCH, True)
        select(view, BANK_FEES, True)
        assert checkbox(view, CHILD).value and checkbox(view, CHILD).disabled
        view.default_fee.value = CHILD
        await view._save_default_fee(MagicMock())
        assert view.error_message is None
        assert journal.source == SOURCE and not (tmp_path / "backups").exists()
        settings = FeePreferences((BANK_FEES, BRANCH), CHILD)
        assert view.fee_preferences == settings
        assert view.preferences is not None
        assert view.shared_defaults and view.shared_defaults.values["commission"] == settings
        assert await view.preferences.get(FEE_CATEGORIES_KEY) is None
        assert await view.preferences.get(DEFAULT_FEE_KEY) is None
        await journal.create_category("Fees:New", "New")
        view._refresh()
        assert BRANCH + ":New" in {o.key for o in view.default_fee.options}
        assert BANK_FEES not in {c.id for c in journal.ledger.categories}
        assert "textmoney-" not in journal.source

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["false", "exception", "missing", "stale", "invalid"])
def test_failed_settings_keep_saved_policy_and_branch_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        before = view.fee_preferences
        select(view, "Expenses", False)
        select(view, BRANCH, True)
        view.default_fee.value = "Expenses:Food" if failure == "invalid" else CHILD
        preferences = MagicMock()
        preferences.set = AsyncMock(
            return_value=failure != "false",
            side_effect=OSError("Synthetic failure") if failure == "exception" else None,
        )
        assert view.shared_defaults
        if failure == "missing":
            view.shared_defaults = None
        elif failure in {"false", "exception"}:
            view.shared_defaults.files.create_record = AsyncMock(
                side_effect=OSError("Synthetic failure") if failure == "exception" else None
            )
        if failure == "stale":
            journal.files = JournalText.single(journal.source + "\n; external\n")
        source = journal.source
        await view._save_default_fee(MagicMock())
        assert view.error_message and journal.ready
        assert view.fee_preferences == before
        assert view.fee_branches_draft == (BRANCH,)
        assert journal.ledger.default_fee_category == before.default
        assert journal.source == source
        if failure in {"stale", "invalid"}:
            preferences.set.assert_not_awaited()

    asyncio.run(scenario())


def test_unsaved_branches_survive_poll_resize_and_language_changes_without_rebasing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch, restricted=False)
        select(view, "Expenses", False)
        select(view, BRANCH, True)
        view.default_fee.value = CHILD
        original_source = view.default_fee_source
        for width, language in [(390, "uk"), (1366, "ru"), (800, "en")]:
            page.width, view.language = width, language
            view._refresh()
            assert view.fee_branches_draft == (BRANCH,)
            assert view.default_fee.value == CHILD
            assert view.default_fee_source == original_source
        (tmp_path / FILENAME).write_text(SOURCE + "\n; external\n", newline="")
        await view._poll_journal()
        assert journal.source != original_source
        assert view.fee_branches_draft == (BRANCH,) and view.default_fee.value == CHILD
        assert view.default_fee_source == original_source
        await view._save_default_fee(MagicMock())
        assert view.error_message == "crud_stale"
        assert view.fee_preferences == FeePreferences()

    asyncio.run(scenario())


# An excluded fee category on an expense opens as a category line instead: see test_split_expense.
@pytest.mark.parametrize("kind", ["income", "transfer"])
@pytest.mark.parametrize("inactive", [False, True])
def test_saved_excluded_fee_is_still_editable_and_retains_hierarchy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, inactive: bool
) -> None:
    async def scenario() -> None:
        view, page, journal = await setup(tmp_path, monkeypatch, restricted=False)
        values = ("2026-01-10", "2026-01-10T12:00:00")
        if kind == "transfer":
            await journal.save_transfer(
                "Assets:Cash",
                "Assets:Other",
                "100",
                "5",
                LEAF,
                "added",
                *values,
                "Synthetic",
                "",
                journal.source,
            )
        elif kind == "expense":
            await journal.add_expense(
                "Assets:Cash",
                "Expenses:Food",
                "100",
                "",
                values[0],
                "Synthetic",
                values[1],
                fee="5",
                fee_category=LEAF,
            )
        else:
            await journal.add_incoming(
                "Assets:Cash",
                "Income:Salary",
                "100",
                "",
                values[0],
                "income",
                "Synthetic",
                values[1],
                fee="5",
                fee_category=LEAF,
            )
        if inactive:
            await journal.edit_category(LEAF, "Monthly", False, journal.source)
        view.fee_preferences = FeePreferences((BANK_FEES,), BANK_FEES)
        await view._apply_default_fee()
        view._refresh()
        saved = journal.ledger.transactions[-1]
        view._edit_transaction(MagicMock(control=ft.IconButton(data=saved.id)))
        dialog = page.show_dialog.call_args.args[0]
        form = transaction_form(dialog)
        assert form.fee_category.value == LEAF
        assert (
            LEAF,
            f"    {view.tr('default_account_unavailable_choice', identifier='Monthly')}",
        ) in [(o.key, o.text) for o in form.fee_category.options]
        form.description.value = "Edited synthetic"
        if inactive:
            form.fee_enabled.value = False
            change(form.fee_enabled)
        await click_async(dialog.actions[-1])
        assert view.error_message is None
        saved = journal.ledger.transactions[-1]
        assert (
            (len(saved.postings) == 2)
            if inactive
            else (any(p.account == LEAF and p.amount == 5 for p in saved.postings))
        )

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["legacy", "combined", "invalid"])
def test_startup_migrates_or_restores_fee_policy_without_journal_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    async def scenario() -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
        journal_path = tmp_path / "journal"
        journal_path.mkdir()
        (journal_path / FILENAME).write_text(SOURCE, newline="")
        preferences = DesktopPreferences()
        await preferences.set("textmoney.folder.v1", str(journal_path))
        await preferences.set(DEFAULT_FEE_KEY, "Expenses:Food")
        configured = FeePreferences((BRANCH,), CHILD)
        if mode != "legacy":
            await preferences.set(
                FEE_CATEGORIES_KEY, configured.serialize() if mode == "combined" else "{}"
            )
        page = MagicMock(spec=ft.Page)
        page.platform, page.width = ft.PagePlatform.LINUX, 390
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en")])
        )
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        view = FinanceView()
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        if mode == "invalid":
            assert view.error_message is None and view.journal and view.journal.ready
            assert view.legacy_defaults_invalid
        else:
            assert view.journal and view.journal.ready
            assert view.fee_preferences == FeePreferences()
            assert view.default_fee.value == (
                configured.default if mode == "combined" else "Expenses:Food"
            )
            assert not (journal_path / "textmoney-settings").exists()
            assert view.journal.source == SOURCE
            if mode == "combined":
                assert "Expenses:Food" not in {o.key for o in view.default_fee.options}
            persisted = await preferences.get(FEE_CATEGORIES_KEY)
            assert (
                (json.loads(persisted or "{}") == json.loads(configured.serialize()))
                if (mode == "combined")
                else persisted is None
            )
        assert (journal_path / FILENAME).read_text(newline="") == SOURCE

    asyncio.run(scenario())


def test_setup_publishes_chosen_fee_categories_once_and_never_over_existing_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        source = journal.source
        assert view.shared_defaults and "commission" not in view.shared_defaults.heads
        assert await view.setup_publish_fees((CHILD, BANK_FEES), CHILD) is True
        settings = FeePreferences((CHILD, BANK_FEES), CHILD)
        assert view.shared_defaults.values["commission"] == settings
        # Settings and new forms see it at once.
        assert view.fee_preferences == settings
        assert view.fee_branches_draft == settings.branches
        assert view.default_fee.value == CHILD
        assert journal.ledger.default_fee_category == CHILD
        assert journal.source == source and not (tmp_path / "backups").exists()
        records = sorted((tmp_path / "textmoney-settings").iterdir())
        assert len(records) == 1
        # A second run, such as a resumed setup, keeps what is already there.
        assert await view.setup_publish_fees((BANK_FEES,), BANK_FEES) is True
        assert view.shared_defaults.values["commission"] == settings
        assert sorted((tmp_path / "textmoney-settings").iterdir()) == records

    asyncio.run(scenario())


def test_setup_keeps_fee_settings_already_in_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await setup(tmp_path, monkeypatch)
        existing = view.fee_preferences
        assert existing == FeePreferences((BRANCH,), CHILD)
        before = sorted((tmp_path / "textmoney-settings").iterdir())
        assert await view.setup_publish_fees((BANK_FEES,), BANK_FEES) is True
        assert view.fee_preferences == existing
        assert sorted((tmp_path / "textmoney-settings").iterdir()) == before

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["write", "read", "unexpected"])
def test_setup_fee_publishing_failures_are_logged_and_reported_not_raised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch, restricted=False)
        source = journal.source
        assert view.shared_defaults
        if failure == "write":
            view.shared_defaults.files.create_record = AsyncMock(
                side_effect=OSError("Synthetic failure")
            )
        elif failure == "read":
            view.shared_defaults.files.read_records = AsyncMock(
                side_effect=TimeoutError("Synthetic failure")
            )
        else:
            monkeypatch.setattr(
                view, "_load_shared_defaults", AsyncMock(side_effect=RuntimeError("Synthetic"))
            )
        with caplog.at_level("ERROR"):
            assert await view.setup_publish_fees((CHILD, BANK_FEES), CHILD) is False
        assert any(
            "Setup fee categories were not saved" in record.getMessage()
            and record.exc_info is not None
            for record in caplog.records
        )
        assert CHILD not in caplog.text.split("Traceback")[0]
        assert journal.source == source and journal.ready

    asyncio.run(scenario())


def test_the_default_fee_category_is_optional() -> None:
    setting = FeePreferences((BRANCH,), None)
    assert setting.serialize() == json.dumps({"branches": (BRANCH,), "default": None})
    assert FeePreferences.parse(setting.serialize()) == setting
    assert setting.rule().default is None and setting.rule().is_fee(CHILD)
    # While the branches are not narrowed, no default means no fee line at all.
    assert not FeePreferences(("Expenses",), None).rule().is_fee(BANK_FEES)
    assert setting.migrate(BRANCH, "Expenses:Charges") == FeePreferences(
        ("Expenses:Charges",), None
    )
    with pytest.raises(PreferencesError, match="fee_categories_invalid"):
        FeePreferences((), None)
    with pytest.raises(PreferencesError, match="fee_categories_invalid"):
        FeePreferences(("Expenses:bad",), None)
    # A default that is given must still belong to the branches.
    with pytest.raises(PreferencesError, match="fee_categories_invalid"):
        FeePreferences((BRANCH,), "Expenses:Food")
    # Only the built-in fee default is replaced by nothing when the field is omitted.
    with pytest.raises(PreferencesError, match="fee_categories_invalid"):
        FeePreferences.parse('{"branches": ["Expenses"]}')


def test_settings_offer_and_save_no_default_fee_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, journal = await setup(tmp_path, monkeypatch)
        assert view.default_fee.options[0].key == ""
        assert view.default_fee.options[0].text == view.tr("default_fee_none")
        assert view.default_fee.value == CHILD
        view.default_fee.value = ""
        await view._save_default_fee(MagicMock())
        assert view.error_message is None
        none = FeePreferences((BRANCH,), None)
        assert view.fee_preferences == none
        assert view.shared_defaults and view.shared_defaults.values["commission"] == none
        assert view.default_fee.value == "" and view.default_fee_original == ""
        assert journal.ledger.default_fee_category == ""
        assert view.default_fee_category is None
        assert not view.default_fee_notice.visible
        # Reloading shows the saved choice instead of an unselected field.
        await view._load_shared_defaults(reset=("commission",))
        assert view.default_fee.value == ""
        # Changing the branches keeps "no default" instead of blanking the field.
        select(view, "Expenses:Food", True)
        assert view.default_fee.value == ""
        # A blank selector (as after a conflict) must be chosen before it can be saved.
        view.default_fee.value = None
        await view._save_default_fee(MagicMock())
        assert view.error_message and view.fee_preferences == none

    asyncio.run(scenario())


def test_a_chosen_default_is_dropped_from_the_selector_when_its_branch_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        view, _, _ = await setup(tmp_path, monkeypatch, restricted=False)
        select(view, "Expenses", False)
        select(view, BRANCH, True)
        view.default_fee.value = CHILD
        select(view, "Expenses:Food", True)
        assert view.default_fee.value == CHILD
        select(view, BRANCH, False)
        assert view.default_fee.value is None

    asyncio.run(scenario())
