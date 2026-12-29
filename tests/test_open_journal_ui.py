"""Choosing, remembering and losing journals with names of their own."""

import asyncio
import base64
import inspect
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from finance_saf import FinanceSaf
from flet.controls.device_info import DeviceInfo
from form_controls import click_async

from app.domain.journals import (
    JournalList,
    JournalRef,
    backup_prefix,
    decode_journals,
    document_hash,
    encode_journals,
    has_journal_extension,
)
from app.domain.recovery import SaveRecord
from app.domain.storage import digest
from app.infrastructure.notification_import import journal_identity
from app.infrastructure.preferences import DesktopPreferences, PreferencesError
from app.journal import FILENAME
from app.localization import translate
from app.ui.finance import FOLDER_KEY, JOURNALS_KEY, FinanceView

GOOD = (
    "1970-01-01 open Assets:Zebrawood EUR\n"
    "1970-01-01 open Expenses:Quokka\n"
    '2026-01-02 * "Narwhal"\n'
    "  Assets:Zebrawood  -1.00 EUR\n"
    "  Expenses:Quokka    1.00 EUR\n"
)
OTHER = "1970-01-01 open Assets:Okapi EUR\n"
BROKEN = "1970-01-01 open Assets:Cash EUR\n2026-02-01 close Assets:Cash\n"


def label(key: str, **values: object) -> str:
    return translate("en", key, **values)


def walk(root: Any) -> Iterator[ft.Control]:
    stack = [root]
    seen: set[int] = set()
    while stack:
        control = stack.pop(0)
        if not isinstance(control, ft.BaseControl) or id(control) in seen:
            continue
        seen.add(id(control))
        yield control  # type: ignore[misc]
        for name in ("title", "subtitle", "content", "trailing", "leading", "controls", "actions"):
            value = getattr(control, name, None)
            stack += value if isinstance(value, list) else [value]


def texts(root: Any) -> str:
    found = []
    for control in walk(root):
        for name in ("value", "content", "title", "subtitle", "label"):
            value = getattr(control, name, None)
            if isinstance(value, str):
                found.append(value)
    return "\n".join(found)


class App:
    """A mounted finance view with real preferences and a page that only records."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, android: bool = False
    ) -> None:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
        page = MagicMock(spec=ft.Page)
        page.width = 390
        page.platform = ft.PagePlatform.ANDROID if android else ft.PagePlatform.LINUX
        page.web = False
        page._dialogs = MagicMock(controls=[])
        page.locale_configuration = ft.LocaleConfiguration()
        page.get_device_info = AsyncMock(
            return_value=DeviceInfo(locales=[ft.Locale(language_code="en")])
        )
        self.dialogs: list[ft.AlertDialog] = []
        page.show_dialog.side_effect = self.dialogs.append
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(ft, "SharedPreferences", DesktopPreferences)
        self.page = page
        self.monkeypatch = monkeypatch
        self.phone = Phone() if android else None
        self.view = self.new_view()

    def new_view(self) -> FinanceView:
        view = FinanceView()
        view._sync_system_zone = AsyncMock()
        if self.phone is not None:
            view.bridge = self.phone.bridge
            view.system_zone = "UTC"
        view.preferences = DesktopPreferences()
        view.startup_complete = True
        view._apply_layout(390)
        return view

    async def restart(self) -> FinanceView:
        view = FinanceView()
        view._sync_system_zone = AsyncMock()
        if self.phone is not None:
            view.bridge = self.phone.bridge
            view.system_zone = "UTC"
            monkeypatch_bridge = MagicMock(return_value=self.phone.bridge)
            self.monkeypatch.setattr("app.ui.finance.FinanceSaf", monkeypatch_bridge)
        self.monkeypatch.setattr(asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await view._lifecycle()
        self.view = view
        return view

    @property
    def dialog(self) -> ft.AlertDialog:
        return self.dialogs[-1]

    def button(self, key: str) -> ft.TextButton:
        for action in self.dialog.actions:
            button = action if isinstance(action, ft.TextButton) else action.content  # type: ignore[attr-defined]
            if button.content == label(key):
                return button
        raise AssertionError(f"No {key} button")

    async def press(self, key: str) -> None:
        button = self.button(key)
        assert button.on_click is not None
        result = button.on_click(MagicMock())  # type: ignore[call-arg,arg-type,misc]
        if inspect.isawaitable(result):
            await result

    async def tap(self, title: str) -> None:
        """Tap the popup's row with this title."""
        for control in walk(self.dialog):
            if isinstance(control, ft.ListTile) and texts(control.title) == title:
                await click_async(control)  # type: ignore[arg-type]
                return
        raise AssertionError(f"No row {title!r} in {texts(self.dialog)!r}")

    async def popup(self) -> None:
        await click_async(self.view.select_button)

    def title(self) -> str:
        return str(self.dialog.title)

    async def saved(self) -> JournalList:
        return decode_journals(await DesktopPreferences().get(JOURNALS_KEY))

    @property
    def open_name(self) -> str:
        journal = self.view.journal
        assert journal is not None and journal.ready, self.view.message.value
        return journal.storage.folder.filename  # type: ignore[attr-defined]


class Desktop(App):
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.home = tmp_path / "home"
        self.books = tmp_path / "books"
        for folder, name, text in (
            (self.home, FILENAME, GOOD),
            (self.books, "books.beancount", OTHER),
        ):
            folder.mkdir()
            (folder / name).write_text(text, encoding="utf-8", newline="")

    def picks(self, path: Path | None) -> None:
        """The next file the system's dialog returns."""
        ref = None if path is None else JournalRef(str(path.parent), path.name)
        self.view._pick_file = AsyncMock(return_value=ref)

    def picks_folder(self, path: Path | None) -> None:
        self.view._pick_folder = AsyncMock(return_value=None if path is None else str(path))

    async def open_file(self, path: Path) -> None:
        self.picks(path)
        await self.popup()
        await self.tap(label("journal_open_file"))

    async def open_home(self) -> None:
        self.picks_folder(self.home)
        await self.popup()
        await self.tap(label("journal_new_in_folder"))


@pytest.fixture
def desktop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desktop:
    return Desktop(tmp_path, monkeypatch)


def test_an_upgrade_opens_the_remembered_folder_and_keeps_it_in_the_new_list(
    desktop: Desktop,
) -> None:
    async def scenario() -> None:
        await DesktopPreferences().set(FOLDER_KEY, str(desktop.home))
        view = await desktop.restart()
        assert desktop.open_name == FILENAME
        assert (await desktop.saved()).journals == (
            JournalRef(str(desktop.home), FILENAME, known=True),
        )
        assert view.select_button.content == label("journal_open_another")
        assert await DesktopPreferences().get(FOLDER_KEY) == str(desktop.home)

    asyncio.run(scenario())


def test_an_upgrade_with_no_journal_yet_still_starts_a_new_one(desktop: Desktop) -> None:
    async def scenario() -> None:
        (desktop.home / FILENAME).unlink()
        await DesktopPreferences().set(FOLDER_KEY, str(desktop.home))
        view = await desktop.restart()
        assert view.lost is None and desktop.open_name == FILENAME
        assert not (desktop.home / FILENAME).exists()

        await view._action(
            lambda: view._require_journal().create_account("Cash", "Cash", "EUR", "")  # type: ignore[arg-type,return-value]
        )
        # Once saved it counts as a journal that is never started anew.
        assert (await desktop.saved()).journals[0].known

    asyncio.run(scenario())


def test_a_chosen_file_is_shown_in_settings_and_opens_after_a_restart(
    desktop: Desktop, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        await desktop.open_file(desktop.books / "books.beancount")
        view = desktop.view
        assert desktop.open_name == "books.beancount"
        view._navigate("settings")
        assert label("storage_filename", name="books.beancount") in texts(view.settings_screen)
        assert [item.filename for item in (await desktop.saved()).journals] == [
            "books.beancount",
            FILENAME,
        ]
        await desktop.restart()
        assert desktop.open_name == "books.beancount"

    with caplog.at_level(logging.DEBUG, logger="app"):
        asyncio.run(scenario())
    assert "books" not in caplog.text


def test_cancelling_the_popup_or_the_file_dialog_changes_nothing(desktop: Desktop) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        journal = desktop.view.journal
        before = await desktop.saved()
        desktop.picks(None)
        await desktop.popup()
        await desktop.press("crud_cancel")
        await desktop.popup()
        await desktop.tap(label("journal_open_file"))
        assert desktop.view.journal is journal and await desktop.saved() == before

    asyncio.run(scenario())


def test_the_list_switches_between_journals_and_forgets_without_deleting(
    desktop: Desktop,
) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        await desktop.open_file(desktop.books / "books.beancount")
        await desktop.popup()
        rows = [item for item in walk(desktop.dialog) if isinstance(item, ft.ListTile)]
        open_row, other = rows[:2]
        assert open_row.selected and open_row.trailing is None
        assert isinstance(other.trailing, ft.IconButton)
        assert other.trailing.tooltip == label("journal_forget")

        await desktop.tap(FILENAME)
        assert desktop.open_name == FILENAME

        await desktop.popup()
        forget = next(
            item
            for item in walk(desktop.dialog)
            if isinstance(item, ft.IconButton) and item.tooltip == label("journal_forget")
        )
        assert forget.on_click is not None
        await forget.on_click(MagicMock())  # type: ignore[arg-type,misc]
        assert [item.filename for item in (await desktop.saved()).journals] == [FILENAME]
        assert (desktop.books / "books.beancount").read_text(encoding="utf-8") == OTHER

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        (f"books-20260101T000000000000Z-{'a' * 32}-committed.beancount", "error_journal_backup"),
        ("storage-test.beancount", "error_journal_name"),
        ("books.txt", "error_journal_name"),
        ("link.beancount", None),
    ],
)
def test_a_refused_choice_says_why_and_keeps_the_open_journal(
    desktop: Desktop, name: str, reason: str | None
) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        journal = desktop.view.journal
        before = await desktop.saved()
        path = desktop.books / name
        if reason is None:
            path.symlink_to(desktop.books / "books.beancount")
        else:
            path.write_text(OTHER, encoding="utf-8")
        await desktop.open_file(path)
        assert desktop.view.journal is journal and journal is not None and journal.ready
        assert await desktop.saved() == before
        assert str(desktop.title()) == label("action_failed")
        if reason is not None:
            assert label(reason) in texts(desktop.dialog.content)

    asyncio.run(scenario())


def test_an_empty_file_opens_and_the_first_save_writes_to_it(desktop: Desktop) -> None:
    async def scenario() -> None:
        empty = desktop.books / "new.bean"
        empty.write_bytes(b"")
        await desktop.open_file(empty)
        assert desktop.open_name == "new.bean"
        view = desktop.view
        await view._action(
            lambda: view._require_journal().create_account("Cash", "Cash", "EUR", "")  # type: ignore[arg-type,return-value]
        )
        assert "Assets:Cash" in empty.read_text(encoding="utf-8")
        assert not (desktop.books / FILENAME).exists()

    asyncio.run(scenario())


def test_an_unreadable_file_shows_the_refused_view_with_its_own_name(desktop: Desktop) -> None:
    async def scenario() -> None:
        broken = desktop.books / "broken.beancount"
        broken.write_text(BROKEN, encoding="utf-8")
        await desktop.open_file(broken)
        view = desktop.view
        assert view.screen_host.content is view.refused_view
        assert "broken.beancount" in texts(view.refused_view)
        assert (await desktop.saved()).journals[0].filename == "broken.beancount"
        assert broken.read_text(encoding="utf-8") == BROKEN

    asyncio.run(scenario())


def assert_lost(view: FinanceView, name: str) -> None:
    assert view.screen_host.content is view.lost_view, view.message.value
    assert view.lost_view.heading.value == label("journal_lost_title", name=name)
    assert view.page.floating_action_button is None
    assert not view.header_actions.visible and not view.message_status.visible


def test_a_journal_missing_at_start_is_not_replaced_by_a_new_one(desktop: Desktop) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        (desktop.home / FILENAME).rename(desktop.home / "renamed.beancount")
        view = await desktop.restart()
        assert_lost(view, FILENAME)
        assert not (desktop.home / FILENAME).exists()
        view._navigate("settings")
        shown = texts(view.settings_screen)
        assert label("storage_filename", name=FILENAME) in shown
        assert desktop.home.as_posix() in shown and label("no_folder") not in shown

        await click_async(view.reload_button)
        assert not (desktop.home / FILENAME).exists()
        view._navigate("home")
        assert_lost(view, FILENAME)

        (desktop.home / "renamed.beancount").rename(desktop.home / FILENAME)
        await click_async(view.lost_view.retry_button)  # type: ignore[arg-type]
        assert desktop.open_name == FILENAME
        assert view.screen_host.content is view.home_screen

    asyncio.run(scenario())


@pytest.mark.parametrize("gone", ["file", "folder"])
def test_a_journal_that_disappears_while_open_shows_the_view_and_saves_nothing(
    desktop: Desktop, gone: str
) -> None:
    async def scenario() -> None:
        await desktop.open_file(desktop.books / "books.beancount")
        view = desktop.view
        view._navigate("home")
        journal = view._require_journal()
        if gone == "file":
            (desktop.books / "books.beancount").unlink()
        else:
            desktop.books.rename(desktop.books.parent / "moved")

        # The poll loop's own handling of a failure.
        try:
            await view._poll_journal()
        except Exception as exc:
            journal.ready = journal.storage.loaded = False
            view._set_error(exc)
            await view._note_lost()
            view._refresh()

        assert_lost(view, "books.beancount")
        await view._action(
            lambda: journal.create_account("Cash", "Cash", "EUR", "")  # type: ignore[arg-type,return-value]
        )
        await view._poll_journal()
        assert not (desktop.books / "books.beancount").exists()

    asyncio.run(scenario())


@pytest.mark.parametrize("same", [True, False])
def test_find_it_reconnects_only_the_same_journal(desktop: Desktop, same: bool) -> None:
    async def scenario() -> None:
        await desktop.open_file(desktop.books / "books.beancount")
        old = (await desktop.saved()).journals[0]
        moved = desktop.books.parent / "moved"
        desktop.books.rename(moved)
        view = await desktop.restart()
        assert_lost(view, "books.beancount")

        desktop.picks(moved / "books.beancount")
        await click_async(view.lost_view.find_button)  # type: ignore[arg-type]
        assert str(desktop.title()) == label("journal_same_title")
        assert_lost(view, "books.beancount")
        await desktop.press("journal_same_yes" if same else "journal_same_no")

        assert desktop.open_name == "books.beancount"
        saved = await desktop.saved()
        new = saved.journals[0]
        assert new.location == str(moved)
        original = document_hash(old.location, old.filename)
        assert (saved.identity(new) == original) is same
        assert (old in saved.journals) is not same

    asyncio.run(scenario())


def test_cancelling_find_it_keeps_the_view_and_the_list(desktop: Desktop) -> None:
    async def scenario() -> None:
        await desktop.open_file(desktop.books / "books.beancount")
        before = await desktop.saved()
        (desktop.books / "books.beancount").rename(desktop.books / "trip.beancount")
        view = await desktop.restart()
        desktop.picks(desktop.books / "trip.beancount")
        await click_async(view.lost_view.find_button)  # type: ignore[arg-type]
        await desktop.press("crud_cancel")
        assert_lost(view, "books.beancount")
        assert await desktop.saved() == before

    asyncio.run(scenario())


def test_an_earlier_journal_that_is_gone_offers_find_it_and_keeps_the_open_one(
    desktop: Desktop,
) -> None:
    async def scenario() -> None:
        await desktop.open_file(desktop.books / "books.beancount")
        await desktop.open_home()
        journal = desktop.view.journal
        (desktop.books / "books.beancount").rename(desktop.books / "trip.beancount")
        await desktop.popup()
        await desktop.tap("books.beancount")
        assert str(desktop.title()) == label("journal_lost_title", name="books.beancount")
        assert desktop.view.journal is journal

        desktop.picks(desktop.books / "trip.beancount")
        await desktop.press("journal_find")
        await desktop.press("journal_same_yes")
        assert desktop.open_name == "trip.beancount"
        assert [item.filename for item in (await desktop.saved()).journals] == [
            "trip.beancount",
            FILENAME,
        ]

    asyncio.run(scenario())


def test_find_it_leading_to_a_listed_journal_opens_that_entry(desktop: Desktop) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        await desktop.open_file(desktop.books / "books.beancount")
        saved = await desktop.saved()
        (desktop.books / "books.beancount").unlink()
        view = await desktop.restart()
        shown = len(desktop.dialogs)
        desktop.picks(desktop.home / FILENAME)
        await click_async(view.lost_view.find_button)  # type: ignore[arg-type]
        assert len(desktop.dialogs) == shown and desktop.open_name == FILENAME
        after = await desktop.saved()
        assert after.moved == {} and len(after.journals) == len(saved.journals)

    asyncio.run(scenario())


def test_a_choice_that_cannot_be_remembered_is_open_and_says_so(desktop: Desktop) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        desktop.monkeypatch.setattr(
            DesktopPreferences, "set", AsyncMock(side_effect=PreferencesError("synthetic"))
        )
        await desktop.open_file(desktop.books / "books.beancount")
        assert desktop.open_name == "books.beancount"
        assert str(desktop.title()) == label("action_failed")

    asyncio.run(scenario())


def test_switching_with_an_open_form_saves_nothing_into_the_other_journal(
    desktop: Desktop,
) -> None:
    async def scenario() -> None:
        await desktop.open_home()
        view = desktop.view
        first = view._require_journal()
        view._new_transaction(MagicMock())
        form = desktop.dialog
        await desktop.open_file(desktop.books / "books.beancount")
        save = form.actions[-1].content  # type: ignore[attr-defined]
        await click_async(save)
        assert (desktop.books / "books.beancount").read_text(encoding="utf-8") == OTHER
        assert first.source == GOOD == (desktop.home / FILENAME).read_text(encoding="utf-8")

    asyncio.run(scenario())


def test_a_damaged_list_falls_back_to_the_old_folder(desktop: Desktop) -> None:
    async def scenario() -> None:
        await DesktopPreferences().set(FOLDER_KEY, str(desktop.home))
        await DesktopPreferences().set(JOURNALS_KEY, "not a list")
        await desktop.restart()
        assert desktop.open_name == FILENAME

    asyncio.run(scenario())


# Android ----------------------------------------------------------------------


def _encoded(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


class Phone:
    """Folders of documents behind the bridge's operations, as the Dart side keeps them."""

    def __init__(self) -> None:
        self.folders: dict[str, dict[str, bytes]] = {}
        self.picks: list[str | None] = []
        self.writes: list[str] = []
        self.bridge = MagicMock(spec=FinanceSaf)
        self.bridge.call = AsyncMock(side_effect=self.call)

    def add(self, folder: str, **files: str) -> str:
        uri = f"content://synthetic/tree/{folder}"
        self.folders[uri] = {
            name.replace("__", "."): text.encode("utf-8") for name, text in files.items()
        }
        return uri

    async def call(self, method: str, **args: Any) -> dict[str, object]:
        return {"ok": True, "value": self.execute(method, args)}

    def execute(self, method: str, args: dict[str, Any]) -> object:
        if method == "select":
            return self.picks.pop(0)
        if method == "timezone":
            return "UTC"
        uri = args["uri"]
        name = args.get("filename", "")
        files = self.folders.get(uri)
        if method == "status":
            return files is not None
        if method == "locate":
            if files is None:
                return "no_folder"
            return "found" if name in files else "no_file"
        assert files is not None, method
        if method == "name":
            return uri.rsplit("/", 1)[1]
        names = [item for item in files if "/" not in item and has_journal_extension(item)]
        if method == "list_journals":
            return names
        if method == "list_siblings":
            return [item for item in names if item != name]
        if method == "read":
            return _encoded(files.get(name))
        if method == "notifications_list":
            return []
        if method.endswith("_read"):
            return {}
        prefix = f"backups/{backup_prefix(name)}-"
        pending = sorted(
            item.removeprefix("backups/")
            for item in files
            if item.startswith(prefix) and item.endswith("-pending.beancount")
        )
        marker = files.get(f".{name}.recovery.json")
        if method == "recovery":
            record = None if marker is None else SaveRecord.decode(marker, backup_prefix(name))
            backup = None if record is None or record.backup is None else files.get(record.backup)
            return {
                "current": _encoded(files.get(name)),
                "marker": _encoded(marker),
                "pending": pending,
                "backup": _encoded(backup),
            }
        if method == "backup":
            files[f"backups/{args['name']}"] = base64.b64decode(args["data"])
            return f"backups/{args['name']}"
        if method == "accept_recovery":
            files[f".{name}.recovery.json"] = base64.b64decode(args["record"])
            return None
        raise AssertionError(f"Unexpected bridge operation: {method}")


class Android(App):
    phone: "Phone"

    async def browse(self, uri: str | None) -> None:
        self.phone.picks.append(uri)
        await self.popup()
        await self.tap(label("journal_open_from_folder"))


@pytest.fixture
def android(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Android:
    return Android(tmp_path, monkeypatch, android=True)


def test_android_asks_before_the_first_opening_and_cancel_writes_nothing(
    android: Android,
) -> None:
    async def scenario() -> None:
        phone = android.phone
        books = phone.add("Books", books__beancount=GOOD)
        await android.browse(books)
        assert str(android.title()) == label("journal_first_title", name="books.beancount")
        assert label("journal_first_body", count=1) in texts(android.dialog.content)
        await android.press("crud_cancel")
        assert android.view.journal is None
        assert set(phone.folders[books]) == {"books.beancount"}

        await android.browse(books)
        await android.press("journal_open_action")
        assert android.open_name == "books.beancount"
        files = phone.folders[books]
        assert files["books.beancount"] == GOOD.encode()
        (backup,) = [item for item in files if item.startswith("backups/")]
        assert backup.startswith("backups/books-") and files[backup] == GOOD.encode()
        record = SaveRecord.decode(files[".books.beancount.recovery.json"], "books")
        assert record.phase == "resolved" and record.candidate == digest(GOOD.encode())
        saved = await android.saved()
        assert saved.journals == (JournalRef(books, "books.beancount", "Books", True),)
        assert android.view._notification_label() == "Books/books.beancount"

        # The next start has its save record and asks nothing.
        shown = len(android.dialogs)
        await android.restart()
        assert android.open_name == "books.beancount" and len(android.dialogs) == shown

    asyncio.run(scenario())


def test_android_asks_which_journal_and_marks_conflict_copies(android: Android) -> None:
    async def scenario() -> None:
        books = android.phone.add("Books", house__beancount=GOOD, trip__bean=OTHER)
        android.phone.folders[books]["house (1).beancount"] = GOOD.encode()
        await android.browse(books)
        assert str(android.title()) == label("journal_choose_title")
        radios = [item for item in walk(android.dialog) if isinstance(item, ft.RadioGroup)]
        (group,) = radios
        names = [item.value for item in walk(group) if isinstance(item, ft.Radio)]
        assert names == ["house (1).beancount", "house.beancount", "trip.bean"]
        assert texts(android.dialog.content).count(label("journal_choose_copy")) == 1
        assert android.button("journal_open_action").disabled
        group.value = "trip.bean"
        await android.press("journal_open_action")
        await android.press("journal_open_action")  # the first-opening question
        assert android.open_name == "trip.bean"

    asyncio.run(scenario())


def test_android_opens_the_one_journal_beside_its_copies_and_lists_them(
    android: Android,
) -> None:
    async def scenario() -> None:
        books = android.phone.add("Books", house__beancount=GOOD)
        android.phone.folders[books]["house (1).beancount"] = GOOD.encode()
        await android.browse(books)
        await android.press("journal_open_action")
        assert android.open_name == "house.beancount"
        assert android.view.possible_conflict_copies == ["house (1).beancount"]

    asyncio.run(scenario())


def test_android_offers_to_start_a_journal_where_there_is_none(android: Android) -> None:
    async def scenario() -> None:
        empty = android.phone.add("Empty")
        await android.browse(empty)
        assert str(android.title()) == label("journal_none_title", folder="Empty")
        await android.press("journal_new_here")
        assert android.open_name == FILENAME
        assert android.phone.folders[empty] == {}

    asyncio.run(scenario())


def test_android_refuses_an_unreadable_file_without_a_recovery_review(android: Android) -> None:
    async def scenario() -> None:
        books = android.phone.add("Books", books__beancount=BROKEN)
        await android.browse(books)
        view = android.view
        assert view.screen_host.content is view.refused_view
        view._navigate("settings")
        assert label("recovery_review") not in [
            item.content
            for item in walk(view.settings_screen)
            if isinstance(item, ft.TextButton) and item.visible
        ]
        assert set(android.phone.folders[books]) == {"books.beancount"}

    asyncio.run(scenario())


async def choose(android: Android, name: str) -> None:
    """Pick in "Which journal?", as after a file rename."""
    (group,) = [item for item in walk(android.dialog) if isinstance(item, ft.RadioGroup)]
    group.value = name
    await android.press("journal_open_action")


async def open_android(android: Android, uri: str) -> None:
    await android.browse(uri)
    await android.press("journal_open_action")


@pytest.mark.parametrize("filename", ["books.beancount", "renamed.beancount"])
def test_android_follows_a_renamed_folder_only_after_find_it(
    android: Android, filename: str
) -> None:
    async def scenario() -> None:
        phone = android.phone
        books = phone.add("Books", books__beancount=GOOD)
        await open_android(android, books)
        identity = journal_identity(android.view._require_journal())
        assert identity == document_hash(books, "books.beancount")
        moved = phone.add("Money")
        phone.folders[moved] = phone.folders.pop(books)
        phone.folders[moved][filename] = phone.folders[moved].pop("books.beancount")

        view = await android.restart()
        assert_lost(view, "books.beancount")
        assert "Books" in (view.lost_view.location.value or "")

        phone.picks.append(moved)
        await click_async(view.lost_view.find_button)  # type: ignore[arg-type]
        if filename != "books.beancount":
            await choose(android, filename)
        assert label("journal_same_help") in texts(android.dialog.content)
        await android.press("journal_same_yes")
        if filename != "books.beancount":
            # A file with no save record of its own is confirmed once more.
            await android.press("journal_open_action")
        assert android.open_name == filename
        assert journal_identity(android.view._require_journal()) == identity

    asyncio.run(scenario())


def test_android_a_save_interrupted_before_a_rename_gets_the_full_review(
    android: Android,
) -> None:
    async def scenario() -> None:
        phone = android.phone
        books = phone.add("Books", books__beancount=GOOD)
        await open_android(android, books)
        files = phone.folders[books]
        record = SaveRecord(digest(GOOD.encode()), "0" * 64, None, "complete")
        name = f"books-20260101T000000000000Z-{'a' * 32}-pending.beancount"
        files[f"backups/{name}"] = GOOD.encode()
        files[".books.beancount.recovery.json"] = SaveRecord(
            record.previous, record.candidate, f"backups/{name}"
        ).encode()
        files["renamed.beancount"] = files.pop("books.beancount")

        view = await android.restart()
        phone.picks.append(books)
        await click_async(view.lost_view.find_button)  # type: ignore[arg-type]
        await choose(android, "renamed.beancount")
        await android.press("journal_same_yes")
        journal = view._require_journal()
        assert not journal.ready and journal.storage.recovery is not None
        assert view.message.value == view.tr("recovery_required")
        assert ".renamed.beancount.recovery.json" not in files
        assert (await android.saved()).journals[0].filename == "renamed.beancount"

    asyncio.run(scenario())


def test_android_new_journal_in_a_folder_starts_again_after_a_deletion(
    android: Android,
) -> None:
    async def scenario() -> None:
        books = android.phone.add("Books", textmoney__beancount=GOOD)
        await open_android(android, books)
        android.phone.folders[books].clear()
        android.phone.picks.append(books)
        await android.popup()
        await android.tap(label("journal_new_in_folder"))
        assert android.view.lost is None and android.open_name == FILENAME
        assert android.view._require_journal().source == ""

    asyncio.run(scenario())


def test_the_remembered_list_is_stored_in_one_preference(desktop: Desktop) -> None:
    async def scenario() -> None:
        journals = JournalList((JournalRef(str(desktop.books), "books.beancount", known=True),))
        await DesktopPreferences().set(JOURNALS_KEY, encode_journals(journals))
        await desktop.restart()
        assert desktop.open_name == "books.beancount"

    asyncio.run(scenario())


# Setup assistant --------------------------------------------------------------


async def until(dialogs: list[ft.AlertDialog], count: int) -> None:
    for _ in range(1000):
        if len(dialogs) >= count:
            return
        await asyncio.sleep(0.001)
    raise AssertionError("No popup appeared")


def test_setup_opens_an_existing_file_under_another_name(desktop: Desktop) -> None:
    async def scenario() -> None:
        view = desktop.view
        desktop.picks(None)
        assert await view.setup_pick("existing") is None
        desktop.picks(desktop.books / "books.beancount")
        ref = await view.setup_pick("existing")
        assert ref == JournalRef(str(desktop.books), "books.beancount")
        assert ref is not None and await view.setup_open(ref) is None
        assert view.setup_journal_name() == "books.beancount"

        # A new journal is textmoney.beancount in a folder, whatever else is there.
        desktop.picks_folder(desktop.books)
        new = await view.setup_pick("new")
        assert new == JournalRef(str(desktop.books), FILENAME)

    asyncio.run(scenario())


@pytest.mark.parametrize("answer", ["journal_open_action", "crud_cancel"])
def test_setup_asks_which_journal_and_before_its_first_opening(
    android: Android, answer: str
) -> None:
    async def scenario() -> None:
        books = android.phone.add("Books", house__beancount=GOOD, trip__bean=OTHER)
        view = android.view
        android.phone.picks.append(books)
        picking = asyncio.create_task(view.setup_pick("existing"))
        await until(android.dialogs, 1)
        await choose(android, "trip.bean")
        await until(android.dialogs, 2)
        assert str(android.title()) == label("journal_first_title", name="trip.bean")
        await android.press(answer)
        ref = await picking
        written = set(android.phone.folders[books]) - {"house.beancount", "trip.bean"}
        if answer == "crud_cancel":
            assert ref is None and not written
        else:
            assert ref == JournalRef(books, "trip.bean", "Books")
            assert ".trip.bean.recovery.json" in written
            assert ref is not None and await view.setup_open(ref) is None
            assert android.open_name == "trip.bean"

    asyncio.run(scenario())


@pytest.mark.parametrize("dialog", ["which", "first"])
def test_setup_leaving_a_popup_with_back_chooses_nothing(android: Android, dialog: str) -> None:
    async def scenario() -> None:
        files = {"house__beancount": GOOD}
        if dialog == "which":
            files["trip__beancount"] = OTHER
        android.phone.picks.append(android.phone.add("Books", **files))
        picking = asyncio.create_task(android.view.setup_pick("existing"))
        await until(android.dialogs, 1)
        assert android.dialog.on_dismiss is not None
        android.dialog.on_dismiss(MagicMock())  # type: ignore[arg-type,call-arg]
        assert await picking is None

    asyncio.run(scenario())


def test_setup_finds_no_records_in_a_folder_without_a_journal(android: Android) -> None:
    async def scenario() -> None:
        empty = android.phone.add("Empty")
        android.phone.picks.append(empty)
        ref = await android.view.setup_pick("existing")
        assert ref == JournalRef(empty, FILENAME, "Empty")

    asyncio.run(scenario())


def test_setup_opens_an_empty_existing_file_as_an_empty_journal(desktop: Desktop) -> None:
    async def scenario() -> None:
        empty = desktop.books / "empty.beancount"
        empty.write_bytes(b"")
        desktop.picks(empty)
        ref = await desktop.view.setup_pick("existing")
        assert ref is not None and await desktop.view.setup_open(ref) is None
        assert desktop.view.journal is not None and desktop.view.journal.ready
        assert not desktop.view.journal.ledger.accounts and empty.read_bytes() == b""

    asyncio.run(scenario())
