"""The icon sample chooser: category and account trees, search and fixed choices."""

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from flet.messaging.session import Session
from form_controls import click, click_async
from icon_sample_controls import (
    choose_sample,
    dismissed,
    open_chooser,
    sample_rows,
    switch_tab,
)
from test_ai import FakeCredentials
from test_daily_summary import texts, walk
from test_dialog_keyboard import finance_session, press
from test_icon_pictures import encode, logo
from test_icon_ui import generated_raster, store_at
from test_icons import asset, raster

import app.ui.icons as icon_ui
from app.domain.ledger import EPOCH
from app.icons import normalize_image
from app.infrastructure.ai import AISettings, Capability, GeneratedImage, Provider
from app.infrastructure.preferences import DesktopPreferences
from app.ui.dialogs import show_dialog
from app.ui.icon_samples import IconReference, IconSampleDialog
from app.ui.icons import IconPicker, IconTarget

PICTURED = (
    IconReference("Home", "Expenses:Home", asset("Home")),
    IconReference("Garden", "Expenses:Home:Garden", asset("Garden")),
    IconReference("Repairs", "Expenses:Home:Repairs", asset("Repairs"), active=False),
    IconReference("Leisure", "Expenses:Leisure"),
    IconReference("Cycling", "Expenses:Leisure:Cycling", asset("Cycling")),
    IconReference("Travel", "Expenses:Travel"),
    IconReference("Garden harvest", "Income:Harvest", asset("Harvest")),
    IconReference("Garden purse", "Assets:Cash:Purse", asset("Purse")),
    IconReference("Piggy bank", "Assets:Piggy", asset("Piggy")),
    IconReference("Loan", "Liabilities:Loan", asset("Loan")),
)
GARDEN = "assigned:Expenses:Home:Garden"
PURSE = "assigned:Assets:Cash:Purse"


async def opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    edited: str = "Expenses:Home:Repairs",
    category: bool = True,
    items: tuple[IconReference, ...] = PICTURED,
    width: int = 390,
    platform: ft.PagePlatform = ft.PagePlatform.ANDROID,
    language: str = "en",
    current: bool = False,
    **options: object,
) -> tuple[Session, IconPicker]:
    session, _view, _journal = await finance_session(tmp_path, monkeypatch)
    session.page.platform = platform
    session.page.width = width
    picker = IconPicker(
        session.page,
        language,
        asset("Opening") if current else None,
        AsyncMock(),
        reference_icons=items,
        target=IconTarget("Edited", edited, category),
        **options,  # type: ignore[arg-type]
    )
    show_dialog(session.page, picker)
    return session, picker


def tree(dialog: IconSampleDialog) -> list[tuple[int, str, str]]:
    """The open rows as (depth, name, kind), the way the tree reads on screen."""
    rows: list[tuple[int, str, str]] = []

    def visit(control: ft.Control, depth: int) -> None:
        if isinstance(control, ft.Card):
            assert control.content is not None
            visit(control.content, depth)
        elif isinstance(control, ft.ExpansionTile):
            title = control.title
            assert isinstance(title, ft.Control)
            kind = "group"
            if isinstance(title, ft.MergeSemantics):
                title, kind = branch_surface(title), "sample"
            rows.append((depth, texts(title)[0], kind))
            if control.expanded:
                for child in control.controls or []:
                    visit(child, depth + 1)
        elif isinstance(control, ft.ListTile):
            assert isinstance(control.title, ft.Control)
            rows.append((depth, texts(control.title)[0], "sample"))
        else:
            assert isinstance(control, ft.Text)
            rows.append((depth, control.value or "", "text"))

    for control in dialog.listing.controls:
        visit(control, 0)
    return rows


def branch_surface(title: ft.Control) -> ft.Container:
    """The tappable box naming a branch that has its own icon."""
    assert isinstance(title, ft.MergeSemantics)
    semantics = title.content
    assert isinstance(semantics, ft.Semantics) and semantics.button
    assert isinstance(semantics.content, ft.Container)
    return semantics.content


def branch(dialog: IconSampleDialog, identifier: str) -> ft.ExpansionTile:
    return next(
        control
        for control in walk(dialog.listing)
        if isinstance(control, ft.ExpansionTile) and control.data == identifier
    )


async def type_query(session: Session, dialog: IconSampleDialog, query: str) -> None:
    dialog.search.value = query
    await session.dispatch_event(dialog.search._i, "change", query)


def shown_text(dialog: IconSampleDialog) -> str:
    parts: list[str] = []
    for control in walk(dialog):
        if isinstance(control, ft.Text):
            parts.append(control.value or "")
        tooltip = getattr(control, "tooltip", None)
        if isinstance(tooltip, str):
            parts.append(tooltip)
    return "\n".join(parts)


def test_expense_category_opens_its_branch_with_other_roots_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        dialog = await open_chooser(session, picker)
        assert dialog.tab == 0 and dialog.tabs.selected_index == 0
        # Leisure has no icon but leads to one; Travel leads nowhere and is left out.
        assert tree(dialog) == [
            (0, "Expenses", "group"),
            (1, "Home", "sample"),
            (2, "Garden", "sample"),
            (2, "Repairs", "sample"),
            (1, "Leisure", "group"),
            (0, "Income", "group"),
        ]
        assert "Inactive" in texts(branch(dialog, "Expenses:Home"))
        leisure = branch(dialog, "Expenses:Leisure")
        assert isinstance(leisure.title, ft.Container) and leisure.title.on_click is None
        # The account tree is one tab away, with both roots open.
        await switch_tab(session, dialog, 1)
        assert tree(dialog) == [
            (0, "Own money / cash", "group"),
            (1, "Cash", "group"),
            (1, "Piggy bank", "sample"),
            (0, "Loan / credit", "group"),
            (1, "Loan", "sample"),
        ]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("edited", "category", "tab", "expanded"),
    [
        ("Income:Harvest", True, 0, {"Expenses": False, "Income": True}),
        ("Expenses:Home", True, 0, {"Expenses": True, "Income": False}),
        ("Assets:Cash:Purse", False, 1, {"Assets": True, "Liabilities": False}),
        ("Liabilities:Loan", False, 1, {"Assets": False, "Liabilities": True}),
        ("", True, 0, {"Expenses": True, "Income": True}),
        ("", False, 1, {"Assets": True, "Liabilities": True}),
    ],
)
def test_default_tab_and_roots_follow_what_is_edited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    edited: str,
    category: bool,
    tab: int,
    expanded: dict[str, bool],
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch, edited=edited, category=category)
        dialog = await open_chooser(session, picker)
        assert dialog.tab == tab
        assert {root: branch(dialog, root).expanded for root in expanded} == expanded
        if edited == "Assets:Cash:Purse":
            assert branch(dialog, "Assets:Cash").expanded

    asyncio.run(scenario())


def test_chosen_sample_reopens_its_tab_and_branch_and_is_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        await choose_sample(session, picker, PURSE)
        assert picker.reference_key == PURSE
        assert picker.sample_name.value == "Garden purse"
        assert picker.sample_path.value == "Accounts › Own money / cash › Cash"
        assert picker.sample_path.visible
        assert picker.reference_preview is not None
        assert picker.sample_preview.content is picker.reference_preview
        dialog = await open_chooser(session, picker)
        assert dialog.tab == 1 and branch(dialog, "Assets:Cash").expanded
        marked = [
            control
            for control in walk(dialog.listing)
            if isinstance(control, ft.ListTile) and control.selected
        ]
        assert [row.data for row in marked] == [PURSE]
        highlight = next(c for c in walk(dialog.listing) if isinstance(c, ft.Card))
        assert highlight.content is marked[0]
        assert highlight.clip_behavior == ft.ClipBehavior.ANTI_ALIAS

    asyncio.run(scenario())


def test_parent_with_an_icon_is_chosen_by_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        await choose_sample(session, picker, "assigned:Expenses:Home")
        assert picker.reference == PICTURED[0].asset
        assert picker.sample_path.value == "Categories › Expenses"
        dialog = await open_chooser(session, picker)
        title = branch(dialog, "Expenses:Home").title
        assert isinstance(title, ft.Control)
        surface = branch_surface(title)
        assert surface.ink and surface.bgcolor == ft.Colors.SECONDARY_CONTAINER
        assert isinstance(title, ft.MergeSemantics)
        assert isinstance(title.content, ft.Semantics) and title.content.selected

    asyncio.run(scenario())


def test_browsing_expansion_survives_tabs_and_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        dialog = await open_chooser(session, picker)
        await session.dispatch_event(branch(dialog, "Income")._i, "change", True)
        await session.dispatch_event(branch(dialog, "Expenses:Home")._i, "change", False)
        before = {"Income": True, "Expenses:Home": False}
        await switch_tab(session, dialog, 1)
        await type_query(session, dialog, "garden")
        # Collapsing inside results does not rewrite the browsing layout.
        await session.dispatch_event(branch(dialog, "Expenses")._i, "change", False)
        click(dialog.clear)
        assert dialog.tab == 1 and dialog.search.value == ""
        await switch_tab(session, dialog, 0)
        assert {key: branch(dialog, key).expanded for key in before} == before
        assert branch(dialog, "Expenses").expanded

    asyncio.run(scenario())


@pytest.mark.parametrize(("category", "first"), [(True, 0), (False, 1)])
def test_search_covers_both_trees_with_the_edited_kind_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, category: bool, first: int
) -> None:
    async def scenario() -> None:
        edited = "Expenses:Travel" if category else "Assets:Piggy"
        session, picker = await opened(tmp_path, monkeypatch, edited=edited, category=category)
        dialog = await open_chooser(session, picker)
        assert dialog.search.suffix_icon is None
        await type_query(session, dialog, "  GARDEN ")
        assert not dialog.fixed.visible and not dialog.tabs.visible
        assert dialog.search.suffix_icon is dialog.clear
        categories = [
            (0, "Categories (2)", "text"),
            (0, "Expenses", "group"),
            (1, "Home", "sample"),
            (2, "Garden", "sample"),
            (0, "Income", "group"),
            (1, "Garden harvest", "sample"),
        ]
        accounts = [
            (0, "Accounts (1)", "text"),
            (0, "Own money / cash", "group"),
            (1, "Cash", "group"),
            (2, "Garden purse", "sample"),
        ]
        sections = (categories, accounts)
        assert tree(dialog) == sections[first] + sections[1 - first]
        click(dialog.clear)
        assert dialog.fixed.visible and dialog.tabs.visible

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("query", "names"),
    [
        # A parent's name finds what is below it, with or without its own icon.
        ("leisure", ["Cycling"]),
        ("home", ["Home", "Garden", "Repairs"]),
        # Account levels without a name of their own are found by what they show.
        ("cash", ["Garden purse"]),
        # Codes are never matched: neither full paths nor hidden segments of named entries.
        ("expenses:home", []),
        ("harvest", ["Garden harvest"]),
        ("piggy bank", ["Piggy bank"]),
        ("travel", []),
    ],
)
def test_search_matches_displayed_names_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str, names: list[str]
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        dialog = await open_chooser(session, picker)
        await type_query(session, dialog, query)
        samples = [name for _, name, kind in tree(dialog) if kind == "sample"]
        if query == "home":
            assert samples == names
        else:
            assert sorted(samples) == sorted(names)
        if not names:
            assert tree(dialog) == [(0, "No matches.", "text")]

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_chooser_never_shows_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    async def scenario() -> None:
        items = (
            IconReference("Alpha", "Expenses:Zz-Code", asset()),
            IconReference("Beta", "Assets:Qq-Code", asset()),
        )
        session, picker = await opened(
            tmp_path, monkeypatch, items=items, edited="Expenses:Other", language=language
        )
        dialog = await open_chooser(session, picker)
        seen = shown_text(dialog)
        await switch_tab(session, dialog, 1)
        seen += shown_text(dialog)
        await type_query(session, dialog, "a")
        seen += shown_text(dialog)
        assert "Alpha" in seen and "Beta" in seen
        assert all(code not in seen for code in ("Code", "Expenses:", "Assets:"))
        # Untranslated keys would show up verbatim.
        assert "icon_sample" not in seen and "ui." not in seen
        click(dialog.clear)
        await switch_tab(session, dialog, 1)
        await session.dispatch_event(
            sample_rows(dialog)["assigned:Assets:Qq-Code"]._i, "click", None
        )
        await dismissed(session, dialog)
        assert picker.sample_name.value == "Beta"
        assert "Qq" not in f"{picker.sample_name.value}{picker.sample_path.value}"

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_empty_trees_say_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str) -> None:
    async def scenario() -> None:
        session, picker = await opened(
            tmp_path, monkeypatch, items=(PICTURED[-1],), language=language
        )
        dialog = await open_chooser(session, picker)
        assert tree(dialog) == [(0, dialog.tr("icon_sample_no_category_icons"), "text")]
        assert not dialog.tr("icon_sample_no_category_icons").startswith("icon_sample")
        await session.dispatch_event(dialog.cancel._i, "click", None)
        await dismissed(session, dialog)
        session.page.pop_dialog()
        session, picker = await opened(
            tmp_path / "other", monkeypatch, items=(PICTURED[0],), category=False, edited=""
        )
        dialog = await open_chooser(session, picker)
        assert tree(dialog) == [(0, dialog.tr("icon_sample_no_account_icons"), "text")]

    (tmp_path / "other").mkdir()
    asyncio.run(scenario())


@pytest.mark.parametrize("current", [False, True])
def test_edited_entry_with_an_opening_icon_is_offered_only_as_that_fixed_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, current: bool
) -> None:
    async def scenario() -> None:
        session, picker = await opened(
            tmp_path, monkeypatch, edited="Expenses:Home", current=current
        )
        dialog = await open_chooser(session, picker)
        rows = sample_rows(dialog)
        assert list(rows)[:2] == ["none", "picture"]
        assert ("opening" in rows) == current
        assert ("assigned:Expenses:Home" in rows) != current
        # It still holds its children.
        assert isinstance(branch(dialog, "Expenses:Home"), ft.ExpansionTile)
        assert GARDEN in rows
        if current:
            await session.dispatch_event(rows["opening"]._i, "click", None)
            await dismissed(session, dialog)
            assert picker.reference == picker.opening
            assert picker.sample_name.value == picker.tr("icon_ai_reference_opening")
            assert not picker.sample_path.visible

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.ANDROID])
@pytest.mark.parametrize("width", [390, 599, 600, 1200])
def test_chooser_is_full_screen_on_phones_and_a_popup_on_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform, width: int
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch, width=width, platform=platform)
        dialog = await open_chooser(session, picker)
        compact = width <= 599
        assert dialog.modal and not dialog.scrollable
        assert dialog.inset_padding == (0 if compact else None)
        assert dialog.form.width == (width if compact else 420)
        assert dialog.form.height == (float("inf") if compact else 560)
        assert dialog.form.scroll == ft.ScrollMode.AUTO
        assert len(dialog.actions) == 1
        height = 48 if compact else 40
        assert all(
            row.min_height == height
            for row in sample_rows(dialog).values()
            if isinstance(row, ft.ListTile)
        )
        assert branch(dialog, "Expenses").min_tile_height == height
        # Phones keep the keyboard closed until the search field is tapped.
        assert dialog.search.autofocus == (platform == ft.PagePlatform.LINUX)
        assert dialog.search.shift_enter == (platform == ft.PagePlatform.LINUX)
        # Every offered row reacts to taps through its native ripple.
        assert all(row.on_click is not None for row in sample_rows(dialog).values())
        assert picker.ai_reference.on_click is not None

    asyncio.run(scenario())


def test_desktop_keys_keep_search_open_and_escape_cancels_only_the_chooser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(
            tmp_path, monkeypatch, width=1200, platform=ft.PagePlatform.LINUX
        )
        picker.ai_prompt.value = "Synthetic description"
        dialog = await open_chooser(session, picker)
        await session.dispatch_event(dialog.search._i, "focus", None)
        await press(session, "Enter")
        assert dialog.open
        await press(session, "Escape")
        assert not dialog.open and picker.open
        assert picker.reference_key == "none"
        assert picker.ai_prompt.value == "Synthetic description"

    asyncio.run(scenario())


@pytest.mark.parametrize("platform", [ft.PagePlatform.LINUX, ft.PagePlatform.ANDROID])
def test_system_back_closes_only_the_chooser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: ft.PagePlatform
) -> None:
    async def scenario() -> None:
        session, view, _journal = await finance_session(tmp_path, monkeypatch)
        session.page.platform = platform
        session.page.width = 390
        picker = IconPicker(session.page, "en", asset(), AsyncMock(), reference_icons=PICTURED)
        show_dialog(session.page, picker)
        await choose_sample(session, picker, GARDEN)
        picker.ai_prompt.value = "Synthetic description"
        draft = asset("Candidate")
        picker._select(draft)
        dialog = await open_chooser(session, picker)
        root = MagicMock(spec=ft.View)
        await view._system_back(MagicMock(control=root))
        root.confirm_pop.assert_awaited_once_with(False)
        assert not dialog.open and picker.open
        assert picker.reference_key == GARDEN and picker.selected is draft
        assert picker.ai_prompt.value == "Synthetic description"
        await dismissed(session, dialog)
        # The next Back reaches the picker itself.
        await view._system_back(MagicMock(control=root))
        assert not picker.open

    asyncio.run(scenario())


def test_repeated_taps_open_one_chooser_and_apply_one_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        dialog = await open_chooser(session, picker)
        await session.dispatch_event(picker.ai_reference._i, "click", None)
        assert session.page._dialogs.controls[-1] is dialog
        row = sample_rows(dialog)[GARDEN]
        await session.dispatch_event(row._i, "click", None)
        await session.dispatch_event(row._i, "click", None)
        click(dialog.cancel)
        assert picker.open and picker.reference_key == GARDEN

    asyncio.run(scenario())


@pytest.mark.parametrize("files", ["chosen", "cancelled"])
def test_own_picture_row_closes_the_chooser_then_opens_the_file_picker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: str
) -> None:
    async def scenario() -> None:
        session, picker = await opened(tmp_path, monkeypatch)
        await choose_sample(session, picker, GARDEN)
        data = encode(logo())
        seen: list[bool] = []

        async def pick_files(_self: ft.FilePicker, **_options: object) -> list[ft.FilePickerFile]:
            assert picker.sample_dialog is not None
            seen.append(picker.sample_dialog.open)
            if files == "cancelled":
                return []
            return [ft.FilePickerFile(id=1, name="synthetic.png", size=len(data), bytes=data)]

        monkeypatch.setattr(ft.FilePicker, "pick_files", pick_files)
        await choose_sample(session, picker, "picture")
        assert seen == [False]
        if files == "cancelled":
            assert picker.reference_key == GARDEN and picker.sample_name.value == "Garden"
        else:
            assert picker.reference_key == "picture" and picker.picture_tiles.visible
            assert picker.sample_name.value == picker.tr("icon_ai_reference_picture")
            assert not picker.sample_path.visible

    asyncio.run(scenario())


@pytest.mark.parametrize("vector", [True, False])
@pytest.mark.parametrize(
    ("platform", "side"), [(ft.PagePlatform.ANDROID, 48), (ft.PagePlatform.LINUX, 40)]
)
def test_choosing_a_sample_sends_nothing_until_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    vector: bool,
    platform: ft.PagePlatform,
    side: int,
) -> None:
    async def scenario() -> None:
        settings = AISettings(DesktopPreferences(tmp_path / "ai.json"), FakeCredentials())
        await settings.save_key(Provider.OPENAI, "test-key")
        await settings.select(Capability.GENERATE, "openai:gpt-image-2.5-flare")
        sample = asset("Sample")
        if not vector:
            sample = replace(sample, data=normalize_image(raster())[0], monochrome=False)
        capture = AsyncMock(return_value=generated_raster())
        monkeypatch.setattr(ft.Screenshot, "capture", capture)
        service = MagicMock()
        service.generate_image = AsyncMock(
            return_value=GeneratedImage(generated_raster(), "image/png")
        )
        monkeypatch.setattr(icon_ui, "AIService", lambda _: service)
        session, picker = await opened(
            tmp_path,
            monkeypatch,
            items=(IconReference("Sample name", "Expenses:Secret-Code", sample),),
            platform=platform,
            ai_settings=lambda: settings,
        )
        monkeypatch.setattr(picker.body, "scroll_to", AsyncMock())
        assert picker.ai_load_task is not None
        await asyncio.wrap_future(picker.ai_load_task)
        await choose_sample(session, picker, "assigned:Expenses:Secret-Code")
        service.generate_image.assert_not_called()
        capture.assert_not_awaited()
        # Vector samples are captured from the preview, at the former dropdown's size.
        assert picker.reference_preview is not None
        image = picker.reference_preview.content
        assert isinstance(image, ft.Image) and image.width == image.height == side
        assert picker.sample_preview.width == picker.sample_preview.height == side
        picker.ai_prompt.value = "Add a mark"
        await click_async(picker.ai_generate)
        args, kwargs = service.generate_image.await_args
        assert "Sample name" not in args[0] and "Secret-Code" not in args[0]
        assert capture.await_count == int(vector)
        if not vector:
            assert kwargs["reference_image"] == sample.data

    asyncio.run(scenario())


def test_journal_entries_reach_the_trees_without_changing_stored_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        session, view, journal = await finance_session(tmp_path, monkeypatch)
        await journal.create_category("Expenses:Food:Fruit", "Fruit", opened=EPOCH)
        view.icons = store_at(tmp_path)
        await view.icons.load()
        await view.icons.assign("Expenses:Food:Fruit", asset("Fruit"), ())
        records, source = dict(view.icons.records), journal.source
        view._open_icon_picker(journal, "Assets:Bank")
        picker = session.page._dialogs.controls[-1]
        assert isinstance(picker, IconPicker)
        await choose_sample(session, picker, "assigned:Expenses:Food:Fruit")
        # The parent has no icon, so only its journal name can label the level.
        assert picker.sample_path.value == "Categories › Expenses › Food"
        assert view.icons.records == records and journal.source == source

    asyncio.run(scenario())
