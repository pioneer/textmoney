import asyncio
from dataclasses import fields
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest

from app.domain.journals import JournalRef
from app.domain.setup import (
    FolderFinding,
    SetupState,
    SetupStatus,
    SetupStep,
    build_setup,
    candidate_digest,
    classify_folder,
    item_name,
)
from app.domain.setup_presets import preset_label_key
from app.infrastructure.desktop_storage import DesktopFolder
from app.journal import FILENAME, Journal
from app.localization import translate
from app.ui.setup_wizard import NO_FEE_CATEGORY as NO_FEE
from app.ui.setup_wizard import SetupWizard

if TYPE_CHECKING:
    from app.ui.finance import FinanceView

TODAY = date(2026, 3, 14)


class Host:
    def __init__(self, folder: Path, *, android: bool = False) -> None:
        self.page = MagicMock(spec=ft.Page)
        self.page._dialogs = MagicMock(controls=[])
        self.language = "en"
        self.journal: Journal | None = None
        self.notification_supported = android
        self.notification_opted_in = False
        self.folder = folder
        self.saved: list[SetupState] = []
        self.closed: list[str] = []
        self.saved_before_write: SetupState | None = None
        self.writes = 0
        self.fees: list[tuple[tuple[str, ...], str]] = []
        self.fees_saved = True
        self.create_error: Exception | None = None

    def tr(self, key: str, **values: object) -> str:
        return translate(self.language, key, **values)

    def setup_language_choice(self) -> str:
        return self.language

    async def setup_set_language(self, value: str) -> None:
        self.language = value

    def setup_android(self) -> bool:
        return self.notification_supported

    def setup_compact(self) -> bool:
        return True

    def setup_today(self) -> date:
        return TODAY

    def setup_timestamp(self) -> str:
        return "2026-03-14T09:30:00+02:00"

    def setup_zones(self) -> tuple[str, str | None]:
        return "system", "system"

    def setup_folder_name(self) -> str:
        return "Records"

    def setup_journal_name(self) -> str:
        return FILENAME

    async def setup_pick(self, intent: str) -> JournalRef | None:
        return JournalRef(str(self.folder), FILENAME)

    async def setup_open(self, ref: JournalRef) -> str | None:
        self.journal = Journal(DesktopFolder(ref.location, ref.filename), today=lambda: TODAY)
        await self.journal.load()
        return None

    async def setup_folder_state(self) -> tuple[FolderFinding, str]:
        journal = self.journal
        if journal is None or not journal.ready:
            return FolderFinding.PROBLEM, "problem"
        return classify_folder(journal.source, traces=False), ""

    async def setup_reload(self) -> None:
        assert self.journal is not None
        await self.journal.load()

    async def setup_create(self, candidate: str, expected_source: str) -> None:
        assert self.journal is not None
        self.saved_before_write = self.saved[-1]
        self.writes += 1
        if self.create_error is not None:
            raise self.create_error
        await self.journal.create_setup(candidate, expected_source)

    async def setup_publish_fees(self, branches: tuple[str, ...], default: str) -> bool:
        self.fees.append((branches, default))
        return self.fees_saved

    async def setup_save(self, state: SetupState) -> bool:
        self.saved.append(state)
        return True

    async def setup_set_notification_import(self, enabled: bool) -> None:
        self.notification_opted_in = enabled

    def setup_close(self, destination: str) -> None:
        self.closed.append(destination)

    def setup_redraw(self) -> None:
        pass


def walk(root: ft.BaseControl) -> list[ft.BaseControl]:
    found: list[ft.BaseControl] = []
    stack: list[Any] = [root]
    seen: set[int] = set()
    while stack:
        control = stack.pop()
        if id(control) in seen:
            continue
        seen.add(id(control))
        found.append(control)
        for field in fields(control):
            if field.name.startswith("_"):
                continue
            value = getattr(control, field.name, None)
            if isinstance(value, ft.BaseControl):
                stack.append(value)
            elif isinstance(value, (list, tuple)):
                stack.extend(item for item in value if isinstance(item, ft.BaseControl))
    return found


def button(wizard: SetupWizard, text: str) -> ft.Control:
    matches = [
        control
        for control in walk(wizard)
        if isinstance(control, (ft.TextButton, ft.FilledButton, ft.OutlinedButton))
        and control.content == text
    ]
    assert len(matches) == 1, text
    return matches[0]


async def click(control: ft.Control) -> None:
    handler = control.on_click  # type: ignore[attr-defined]
    result = handler(SimpleNamespace(control=control))
    if asyncio.iscoroutine(result):
        await result


def tile(wizard: SetupWizard, intent: str = "new") -> ft.ListTile:
    return next(
        control
        for control in walk(wizard)
        if isinstance(control, ft.ListTile) and control.data == intent
    )


def texts(wizard: SetupWizard) -> str:
    return "\n".join(
        str(control.value)
        for control in walk(wizard)
        if isinstance(control, ft.Text) and control.value
    )


def tr(key: str, **values: object) -> str:
    return translate("en", key, **values)


def start(host: Host, state: SetupState | None = None) -> SetupWizard:
    wizard = SetupWizard(host, state or SetupState(SetupStatus.IN_PROGRESS), currency="UAH")
    asyncio.run(wizard.start())
    return wizard


def test_new_records_flow_writes_once_and_hands_over_to_first_transaction(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        tiles = [control for control in walk(wizard) if isinstance(control, ft.ListTile)]
        assert len(tiles) == 2 and all(tile.on_click is not None for tile in tiles)
        cards = [
            control
            for control in walk(wizard)
            if isinstance(control, ft.Card) and isinstance(control.content, ft.ListTile)
        ]
        assert len(cards) == 2
        assert all(card.clip_behavior == ft.ClipBehavior.ANTI_ALIAS for card in cards)
        await click(tile(wizard))
        assert wizard.finding == FolderFinding.NEW
        await click(button(wizard, tr("setup_next")))
        assert wizard.step == SetupStep.ACCOUNTS
        rows = [control for control in walk(wizard) if isinstance(control, ft.ListTile)]
        assert rows and all(row.toggle_inputs for row in rows)
        assert all(isinstance(row.leading, ft.Checkbox) for row in rows)
        assert all(row.trailing is None for row in rows)
        edits = [c for c in walk(wizard) if isinstance(c, ft.IconButton) and c.data is not None]
        assert len(edits) == len(rows)
        assert all(
            not any(edit in walk(merged) for edit in edits)
            for merged in walk(wizard)
            if isinstance(merged, ft.MergeSemantics)
        )
        await click(button(wizard, tr("setup_next")))
        assert wizard.step == SetupStep.CATEGORIES
        await click(button(wizard, tr("setup_next")))
        assert wizard.step == SetupStep.REVIEW
        assert not (tmp_path / FILENAME).exists()
        await click(button(wizard, tr("setup_create")))
        assert host.writes == 1
        assert host.saved_before_write is not None
        written = (tmp_path / FILENAME).read_text(encoding="utf-8")
        assert host.saved_before_write.candidate == candidate_digest(written)
        assert wizard.step == SetupStep.DONE
        assert host.saved[-1].candidate is None
        assert "Assets:Cash:UAH" in written and "Expenses:Groceries" in written
        assert host.fees == [(("Expenses:Bank-Fees",), "Expenses:Bank-Fees")]
        assert tr("setup_fees_not_saved") not in texts(wizard)
        await click(button(wizard, tr("setup_add_first")))
        assert host.closed == ["transaction"]
        assert host.saved[-1].status == SetupStatus.DONE
        assert host.saved[-1].draft is None

    asyncio.run(scenario())


def test_existing_records_are_opened_without_any_write(tmp_path: Path) -> None:
    journal = tmp_path / FILENAME
    journal.write_text('option "operating_currency" "EUR"\n', encoding="utf-8")
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard, "existing"))
        assert wizard.finding == FolderFinding.RECORDS
        assert tr("setup_folder_records_body") in texts(wizard)
        await click(button(wizard, tr("setup_open_records")))
        assert wizard.step == SetupStep.DONE
        assert tr("setup_done_records") in texts(wizard)

    asyncio.run(scenario())
    assert journal.read_text(encoding="utf-8") == 'option "operating_currency" "EUR"\n'
    assert host.writes == 0


def test_journal_arriving_before_create_discards_the_draft_without_writing(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard))
        for _ in range(3):
            await click(button(wizard, tr("setup_next")))
        synced = 'option "operating_currency" "EUR"\n'
        (tmp_path / FILENAME).write_text(synced, encoding="utf-8")
        await click(button(wizard, tr("setup_create")))
        assert (tmp_path / FILENAME).read_text(encoding="utf-8") == synced
        assert wizard.step == SetupStep.FOLDER
        assert wizard.finding == FolderFinding.RECORDS
        assert tr("setup_folder_changed") in texts(wizard)

    asyncio.run(scenario())


def test_resume_after_an_interrupted_save_recognises_the_written_journal(
    tmp_path: Path,
) -> None:
    written = 'option "operating_currency" "UAH"\n'
    # Bytes, not text mode: Windows would translate the newline to CRLF.
    (tmp_path / FILENAME).write_bytes(written.encode("utf-8"))
    host = Host(tmp_path)
    asyncio.run(host.setup_open(JournalRef(str(tmp_path), FILENAME)))
    state = SetupState(SetupStatus.IN_PROGRESS, SetupStep.REVIEW, None, candidate_digest(written))
    wizard = start(host, state)
    assert wizard.step == SetupStep.DONE
    assert not wizard.records
    assert host.writes == 0


def test_resume_does_not_recognise_a_journal_whose_line_endings_differ(tmp_path: Path) -> None:
    written = 'option "operating_currency" "UAH"\n'
    crlf = written.replace("\n", "\r\n").encode("utf-8")
    (tmp_path / FILENAME).write_bytes(crlf)
    host = Host(tmp_path)
    asyncio.run(host.setup_open(JournalRef(str(tmp_path), FILENAME)))
    state = SetupState(SetupStatus.IN_PROGRESS, SetupStep.REVIEW, None, candidate_digest(written))
    wizard = start(host, state)
    assert wizard.step == SetupStep.FOLDER
    assert (tmp_path / FILENAME).read_bytes() == crlf
    assert host.writes == 0


def test_resume_with_an_empty_journal_keeps_the_saved_step_and_draft(tmp_path: Path) -> None:
    host = Host(tmp_path)
    asyncio.run(host.setup_open(JournalRef(str(tmp_path), FILENAME)))
    first = start(host)
    accounts = tuple(item for item in first.draft.accounts)
    state = SetupState(SetupStatus.IN_PROGRESS, SetupStep.CATEGORIES, first.draft)
    wizard = start(host, state)
    assert wizard.step == SetupStep.CATEGORIES
    assert wizard.draft.accounts == accounts


def test_skip_setup_asks_before_dropping_a_draft(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard))
        await click(button(wizard, tr("setup_next")))
        await click(button(wizard, tr("setup_skip_all")))
        dialog = host.page.show_dialog.call_args.args[0]
        assert isinstance(dialog, ft.AlertDialog)
        stay, leave = dialog.actions
        await click(stay)
        assert host.closed == []
        await click(leave)
        assert host.closed == ["home"]
        assert host.saved[-1].status == SetupStatus.DISMISSED

    asyncio.run(scenario())


@pytest.mark.parametrize("manual", [False, True])
def test_android_back_on_first_step_leaves_only_a_requested_run(
    tmp_path: Path, manual: bool
) -> None:
    host = Host(tmp_path, android=True)
    host.page.run_task = lambda handler, *args: asyncio.run(handler(*args))
    wizard = start(host, SetupState(SetupStatus.IN_PROGRESS, manual=manual))
    assert wizard.back() is manual
    assert host.closed == (["settings"] if manual else [])


def test_android_back_returns_to_the_previous_step(tmp_path: Path) -> None:
    host = Host(tmp_path, android=True)
    host.page.run_task = lambda handler, *args: asyncio.run(handler(*args))
    wizard = start(host)
    asyncio.run(click(tile(wizard)))
    asyncio.run(click(button(wizard, tr("setup_next"))))
    assert wizard.back() is True
    assert wizard.step == SetupStep.FOLDER


def test_untouched_preset_names_follow_the_language(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard))
        await click(button(wizard, tr("setup_next")))
        assert tr("setup_preset_cash") in texts(wizard)
        host.language = "uk"
        wizard.relabel()
        assert translate("uk", "setup_preset_cash") in texts(wizard)

    asyncio.run(scenario())


def test_extras_on_android_turn_on_notification_import_only_when_chosen(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path, android=True)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard))
        await click(button(wizard, tr("setup_next")))
        await click(button(wizard, tr("setup_skip")))
        await click(button(wizard, tr("setup_skip")))
        await click(button(wizard, tr("setup_continue_empty")))
        assert wizard.step == SetupStep.EXTRAS
        assert host.writes == 0
        switch = next(c for c in walk(wizard) if isinstance(c, ft.Switch))
        assert switch.value is False
        switch.value = True
        await wizard._notifications_changed(SimpleNamespace(control=switch))  # type: ignore[arg-type]
        await click(button(wizard, tr("setup_next")))
        assert host.notification_opted_in is True
        assert wizard.step == SetupStep.DONE

    asyncio.run(scenario())
    assert not (tmp_path / FILENAME).exists()


def test_invalid_account_is_shown_on_its_row(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)

    async def scenario() -> None:
        await click(tile(wizard))
        await click(button(wizard, tr("setup_next")))
        wizard.main_currency.value = "U1"
        wizard._currency_typed(SimpleNamespace(control=wizard.main_currency))  # type: ignore[arg-type]
        await click(button(wizard, tr("setup_next")))
        assert wizard.step == SetupStep.ACCOUNTS
        assert wizard.main_currency.error == tr("setup_issue_currency")

    asyncio.run(scenario())


def test_wide_layout_uses_a_bounded_panel(tmp_path: Path) -> None:
    wizard = start(Host(tmp_path))
    wizard.apply_layout(1366, compact=False)
    assert isinstance(wizard.content, ft.Row)
    panel = wizard.content.controls[0]
    assert isinstance(panel, ft.Container) and panel.width == 600
    wizard.apply_layout(390, compact=True)
    assert wizard.content is wizard.frame


def lifecycle_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, folder: Path | None
) -> tuple["FinanceView", MagicMock]:
    from flet.controls.device_info import DeviceInfo

    from app.infrastructure.preferences import DesktopPreferences
    from app.ui.finance import FinanceView

    async def scenario() -> tuple[FinanceView, MagicMock]:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
        if folder is not None:
            await DesktopPreferences().set("textmoney.folder.v1", str(folder))
        page = MagicMock(spec=ft.Page)
        page.width = 390
        page.platform = ft.PagePlatform.LINUX
        page.web = False
        page._dialogs = MagicMock(controls=[])
        page.locale_configuration = ft.LocaleConfiguration()
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en", country_code="UA")])
        )
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        view = FinanceView()
        view._sync_system_zone = AsyncMock()
        monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        return view, page

    return asyncio.run(scenario())


def test_fresh_install_opens_the_assistant_instead_of_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    view, page = lifecycle_view(tmp_path, monkeypatch, folder=None)
    assert view.setup is not None
    assert view.controls == [view.setup]
    assert page.bottom_appbar is None
    assert page.floating_action_button is None
    assert view.setup.draft.main_currency == "UAH"
    view.setup_close("home")
    assert view.setup is None
    assert view.body in view.controls
    assert page.bottom_appbar is view.navigation_bar


def test_existing_users_never_see_the_assistant_automatically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = tmp_path / "records"
    records.mkdir()
    view, page = lifecycle_view(tmp_path, monkeypatch, folder=records)
    assert view.setup is None
    assert page.bottom_appbar is view.navigation_bar
    asyncio.run(view._setup_requested(MagicMock()))
    assert view.setup is not None and view.setup.state.manual
    assert view.controls == [view.setup]
    assert view.setup.finding == FolderFinding.NEW


def categories_step(wizard: SetupWizard) -> None:
    async def go() -> None:
        await click(tile(wizard))
        await click(button(wizard, tr("setup_next")))
        await click(button(wizard, tr("setup_next")))

    asyncio.run(go())
    assert wizard.step == SetupStep.CATEGORIES


def preset_index(wizard: SetupWizard, preset: str) -> int:
    return next(i for i, item in enumerate(wizard.draft.categories) if item.preset == preset)


def tick(wizard: SetupWizard, handler: Any, index: int, value: bool) -> None:
    box = ft.Checkbox(value=value, data=index)
    asyncio.run(handler(SimpleNamespace(control=box)))


def fee_picker(wizard: SetupWizard) -> ft.Dropdown | None:
    return next((c for c in walk(wizard.fee_block) if isinstance(c, ft.Dropdown)), None)


def fee_options(wizard: SetupWizard) -> list[str]:
    picker = fee_picker(wizard)
    return [] if picker is None else [str(option.text) for option in picker.options]


def pick_fee(wizard: SetupWizard, key: str | None) -> None:
    picker = fee_picker(wizard)
    assert picker is not None
    picker.value = key
    asyncio.run(wizard._fee_selected(SimpleNamespace(control=picker)))  # type: ignore[arg-type]


def key_of(wizard: SetupWizard, preset: str) -> str:
    return str(preset_index(wizard, preset))


def test_fee_picker_offers_only_chosen_spending_categories_then_not_now(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    assert tr("setup_fee_title") in texts(wizard)
    assert tr("setup_fee_help") in texts(wizard)
    picker = fee_picker(wizard)
    assert picker is not None and picker.label == tr("setup_fee_label")
    assert picker.expand is True and picker.on_select is not None
    chosen = [(index, item) for index, item in wizard.draft.chosen_categories() if not item.income]
    assert [option.key for option in picker.options[:-1]] == [str(i) for i, _ in chosen]
    assert [option.text for option in picker.options[:-1]] == [
        item_name(item, wizard.label) for _, item in chosen
    ]
    assert picker.options[-1].text == tr("setup_fee_none")
    assert len(chosen) > 5
    assert picker.value == key_of(wizard, "bank_fees")
    # No checklist of fee rows any more.
    assert not [c for c in walk(wizard.fee_block) if isinstance(c, ft.Checkbox)]
    # The fee block sits between the spending and income groups.
    controls = wizard.body.controls
    assert controls.index(wizard.fee_block) < next(
        i
        for i, control in enumerate(controls)
        if isinstance(control, ft.Row)
        and any(
            isinstance(c, ft.Text) and c.value == wizard._group_title(True)
            for c in control.controls
        )
    )


def test_fee_picker_follows_the_chosen_spending_categories(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    cars = preset_index(wizard, "car")
    groceries = preset_index(wizard, "groceries")
    names = tr("setup_preset_car"), tr("setup_preset_groceries")
    assert names[0] not in fee_options(wizard)
    tick(wizard, wizard._category_ticked, cars, True)
    assert names[0] in fee_options(wizard)
    tick(wizard, wizard._category_ticked, groceries, False)
    assert names[1] not in fee_options(wizard)
    salary = tr("setup_preset_salary")
    tick(wizard, wizard._category_ticked, preset_index(wizard, "salary"), False)
    assert salary not in fee_options(wizard)
    group = next(
        control
        for control in walk(wizard)
        if isinstance(control, ft.TextButton) and control.data == (False, True)
    )
    asyncio.run(click(group))
    assert names[1] in fee_options(wizard) and salary not in fee_options(wizard)
    group = next(
        control
        for control in walk(wizard)
        if isinstance(control, ft.TextButton) and control.data == (False, False)
    )
    asyncio.run(click(group))
    assert fee_picker(wizard) is None
    assert wizard.fee_block.visible is False


def test_fee_picker_follows_the_category_mode(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    mode = next(c for c in walk(wizard) if isinstance(c, ft.SegmentedButton))
    mode.selected = {"empty"}
    asyncio.run(wizard._category_mode_changed(SimpleNamespace(control=mode)))  # type: ignore[arg-type]
    # Preset categories are not offered when starting empty, so neither is a fee choice.
    assert fee_picker(wizard) is None and wizard.fee_block.visible is False
    mode.selected = {"recommended"}
    asyncio.run(wizard._category_mode_changed(SimpleNamespace(control=mode)))  # type: ignore[arg-type]
    picker = fee_picker(wizard)
    assert picker is not None and picker.value == key_of(wizard, "bank_fees")


def test_unticking_the_fee_category_shows_not_now_and_ticking_it_again_restores_it(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    bank = preset_index(wizard, "bank_fees")
    tick(wizard, wizard._category_ticked, bank, False)
    picker = fee_picker(wizard)
    assert picker is not None and picker.value == NO_FEE
    assert tr("setup_preset_bank_fees") not in fee_options(wizard)
    tick(wizard, wizard._category_ticked, bank, True)
    picker = fee_picker(wizard)
    assert picker is not None and picker.value == str(bank)
    # Picking something else meanwhile wins over the restored choice.
    tick(wizard, wizard._category_ticked, bank, False)
    transport = preset_index(wizard, "transport")
    pick_fee(wizard, str(transport))
    tick(wizard, wizard._category_ticked, bank, True)
    picker = fee_picker(wizard)
    assert picker is not None and picker.value == str(transport)


def test_picking_a_fee_category_or_not_now_is_kept_in_the_saved_draft(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    transport = preset_index(wizard, "transport")
    saves = len(host.saved)
    pick_fee(wizard, str(transport))
    assert len(host.saved) == saves + 1
    saved = host.saved[-1].draft
    assert saved is not None and saved.categories[transport].fee
    assert [item.fee for item in saved.categories].count(True) == 1
    assert wizard.draft.chosen_fee_category() == transport
    pick_fee(wizard, NO_FEE)
    assert len(host.saved) == saves + 2
    saved = host.saved[-1].draft
    assert saved is not None and not any(item.fee for item in saved.categories)
    assert wizard.draft.chosen_fee_category() is None


def test_review_names_the_fee_category_or_says_to_choose_later(tmp_path: Path) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    categories_step(wizard)
    pick_fee(wizard, key_of(wizard, "transport"))
    asyncio.run(click(button(wizard, tr("setup_next"))))
    assert tr("setup_review_fees", name=tr("setup_preset_transport")) in texts(wizard)
    pick_fee(wizard, NO_FEE)
    wizard.render()
    assert tr("setup_review_fees_none") in texts(wizard)


def review_step(wizard: SetupWizard) -> None:
    categories_step(wizard)
    asyncio.run(click(button(wizard, tr("setup_next"))))
    assert wizard.step == SetupStep.REVIEW


@pytest.mark.parametrize("android", [True, False])
def test_failed_fee_publishing_does_not_fail_setup_and_is_explained(
    tmp_path: Path, android: bool
) -> None:
    host = Host(tmp_path, android=android)
    host.fees_saved = False
    wizard = start(host)
    review_step(wizard)
    asyncio.run(click(button(wizard, tr("setup_create"))))
    assert host.writes == 1 and len(host.fees) == 1
    assert (tmp_path / FILENAME).exists()
    assert wizard.step == (SetupStep.EXTRAS if android else SetupStep.DONE)
    assert tr("setup_fees_not_saved") in texts(wizard)
    if android:
        asyncio.run(click(button(wizard, tr("setup_next"))))
        assert wizard.step == SetupStep.DONE
        assert tr("setup_fees_not_saved") in texts(wizard)


def test_fees_are_not_published_without_fee_categories_or_a_written_journal(
    tmp_path: Path,
) -> None:
    none = Host(tmp_path / "none")
    none.folder.mkdir()
    wizard = start(none)
    categories_step(wizard)
    pick_fee(wizard, NO_FEE)
    asyncio.run(click(button(wizard, tr("setup_next"))))
    asyncio.run(click(button(wizard, tr("setup_create"))))
    assert none.writes == 1 and none.fees == []
    assert tr("setup_fees_not_saved") not in texts(wizard)

    empty = Host(tmp_path / "empty")
    empty.folder.mkdir()
    wizard = start(empty)
    asyncio.run(click(tile(wizard)))
    asyncio.run(click(button(wizard, tr("setup_next"))))
    asyncio.run(click(button(wizard, tr("setup_skip"))))
    asyncio.run(click(button(wizard, tr("setup_skip"))))
    asyncio.run(click(button(wizard, tr("setup_continue_empty"))))
    assert empty.writes == 0 and empty.fees == []

    failing = Host(tmp_path / "failing")
    failing.folder.mkdir()
    failing.create_error = OSError("Synthetic failure")
    wizard = start(failing)
    review_step(wizard)
    asyncio.run(click(button(wizard, tr("setup_create"))))
    assert failing.writes == 1 and failing.fees == []
    assert wizard.uncertain and wizard.step == SetupStep.REVIEW


def test_fees_are_published_when_an_interrupted_save_turns_out_to_be_written(
    tmp_path: Path,
) -> None:
    host = Host(tmp_path)
    wizard = start(host)
    review_step(wizard)
    host.create_error = OSError("Synthetic failure")
    asyncio.run(click(button(wizard, tr("setup_create"))))
    assert wizard.uncertain and host.fees == []
    assert host.journal is not None and host.saved_before_write is not None
    # The write did land after all: the folder now holds the candidate.
    host.create_error = None
    plan = build_setup(wizard.draft, wizard.label, today=TODAY)
    text = host.journal.setup_text(plan, host.setup_timestamp())
    assert wizard.state.candidate == candidate_digest(text)
    asyncio.run(host.journal.create_setup(text, host.journal.source))
    asyncio.run(click(button(wizard, tr("setup_check_continue"))))
    assert host.fees == [(("Expenses:Bank-Fees",), "Expenses:Bank-Fees")]
    assert wizard.step == SetupStep.DONE


def test_resume_publishes_the_saved_fee_choice_only_with_a_saved_draft(tmp_path: Path) -> None:
    first = Host(tmp_path / "a")
    first.folder.mkdir()
    chosen = start(first).draft
    transport = next(i for i, item in enumerate(chosen.categories) if item.preset == "transport")
    chosen = chosen.with_fee_category(transport)
    plan = build_setup(chosen, lambda key: translate("en", preset_label_key(key)), today=TODAY)
    host = Host(tmp_path / "b")
    host.folder.mkdir()
    asyncio.run(host.setup_open(JournalRef(str(host.folder), FILENAME)))
    assert host.journal is not None
    text = host.journal.setup_text(plan, host.setup_timestamp())
    (host.folder / FILENAME).write_bytes(text.encode("utf-8"))
    asyncio.run(host.setup_open(JournalRef(str(host.folder), FILENAME)))
    state = SetupState(SetupStatus.IN_PROGRESS, SetupStep.REVIEW, chosen, candidate_digest(text))
    wizard = start(host, state)
    assert wizard.step == SetupStep.DONE
    assert host.fees == [(("Expenses:Transport",), "Expenses:Transport")]
    assert host.writes == 0

    bare = Host(tmp_path / "c")
    bare.folder.mkdir()
    (bare.folder / FILENAME).write_bytes(text.encode("utf-8"))
    asyncio.run(bare.setup_open(JournalRef(str(bare.folder), FILENAME)))
    start(bare, SetupState(SetupStatus.IN_PROGRESS, SetupStep.REVIEW, None, candidate_digest(text)))
    assert bare.fees == []
