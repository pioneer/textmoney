"""Which journal a notification targets, on its card, in its review and on a mismatch."""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from finance_saf import FinanceSaf

import app.infrastructure.notification_import as notification_import
import app.ui.finance as finance_ui
from app.domain.ledger import EPOCH, Account, Ledger, LedgerError, Posting, Transaction
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_import import journal_identity, preview_re_evaluation
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationJournalMismatch,
    NotificationStore,
    QueueItem,
)
from app.infrastructure.notifications_android import AndroidNotifications
from app.journal import FILENAME, Journal
from app.notification_sharing import NotificationSharing, SharingStatus
from app.ui.datetime_fields import DateTimeFields
from app.ui.finance import FinanceView
from app.ui.notification_inbox import NotificationInbox

NOW = 1_800_000_000
TODAY = date(2027, 1, 20)
HERE = "a" * 64
THERE = "b" * 64
DRAFT: dict[str, object] = dict.fromkeys(
    ("destination", "destination_amount", "payee", "description")
) | {
    "kind": "expense",
    "amount": "5",
    "currency": "EUR",
    "account": "Assets:Cash",
    "category": "Expenses:Food",
    "date": "2027-01-15",
    "time": "12:00",
    "errors": [],
}


def _walk(control: ft.Control) -> Iterator[ft.Control]:
    yield control
    content = getattr(control, "content", None)
    if isinstance(content, ft.Control):
        yield from _walk(content)
    for child in getattr(control, "controls", None) or []:
        yield from _walk(child)


def _text(control: ft.Text) -> str:
    return control.value or "".join(span.text or "" for span in control.spans or [])


def _texts(control: ft.Control) -> list[str]:
    return [_text(child) for child in _walk(control) if isinstance(child, ft.Text)]


def _record(
    store: NotificationStore, key: str, journal_id: str | None = None, *, status: str = "pending"
) -> None:
    store.intake(
        IncomingNotification("bank.app", key, NOW, "v1", "Bank", "Paid 5 EUR"),
        now=NOW + 1,
        source="manual",
        evaluate=lambda _: (
            Evaluation("pending", "Purchase", DRAFT, journal_id)
            if status == "pending"
            else Evaluation("ignored" if status == "ignored" else "unmatched")
        ),
    )


def _item(store: NotificationStore, key: str = "key") -> QueueItem:
    return next(
        item
        for item in store.items(("pending", "saving", "ignored", "unmatched"))
        if item.key == key
    )


@contextmanager
def _store(tmp_path: Path) -> Iterator[NotificationStore]:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        yield store
    finally:
        store.close()


def _android_journal(uri: str = "content://synthetic/tree/one") -> Journal:
    journal = Journal(AndroidFolder(MagicMock(spec=FinanceSaf), uri, FILENAME))
    journal.ready = True
    journal.ledger = Ledger(
        accounts=(Account("Assets:Cash", "Pocket", "EUR", EPOCH),),
        transactions=(
            Transaction(
                "1",
                date(2027, 1, 15),
                "",
                "",
                "Lunch",
                (
                    Posting("Assets:Cash", Decimal("-5"), "EUR"),
                    Posting("Expenses:Food", Decimal("5"), "EUR"),
                ),
                "expense",
            ),
        ),
    )
    return journal


def _inbox(
    store: NotificationStore,
    journal: Journal | None,
    *,
    label: str | None = None,
    on_review: Callable[[QueueItem], None] | None = None,
) -> NotificationInbox:
    page = MagicMock()
    page.overlay = []
    return NotificationInbox(
        lambda key, **values: " ".join([key, *(str(value) for value in values.values())]),
        MagicMock(spec=AndroidNotifications),
        store,
        page=page,
        journal=lambda: journal,
        journal_label=lambda: label,
        on_review=on_review or MagicMock(),
        on_rules=MagicMock(),
        on_recovery=MagicMock(),
        on_apply_rules=MagicMock(),
        on_split=MagicMock(),
        on_settings=MagicMock(),
        on_changed=MagicMock(),
        now=lambda: NOW + 5,
    )


def _card(inbox: NotificationInbox, key: str = "key") -> ft.Container:
    return next(
        control
        for control in inbox.content.controls
        if isinstance(control, ft.Container)
        and isinstance(control.data, QueueItem)
        and control.data.key == key
    )


def _journal_row(card: ft.Container) -> ft.Row | None:
    for control in _walk(card):
        if isinstance(control, ft.MergeSemantics):
            assert isinstance(control.content, ft.Row)
            return control.content
    return None


def _line(card: ft.Container) -> tuple[str, bool]:
    """The journal line's value and whether it warns."""
    row = _journal_row(card)
    assert row is not None
    _icon, label, value = row.controls
    assert isinstance(label, ft.Text) and isinstance(value, ft.Text)
    assert label.value == "notification_journal_label"
    return _text(value), value.color == label.color == ft.Colors.ERROR


def _button(control: ft.Control, label: str) -> ft.Button | ft.TextButton:
    return next(
        child
        for child in _walk(control)
        if isinstance(child, ft.Button | ft.TextButton) and child.content == label
    )


def _click(control: ft.BaseControl) -> object:
    handler = getattr(control, "on_click", None)
    assert handler is not None
    return handler(ft.Event(name="click", control=control))


async def _click_async(control: ft.BaseControl) -> None:
    result = _click(control)
    if inspect.isawaitable(result):
        await result


def test_cards_name_the_journal_only_when_it_is_not_the_open_one(tmp_path: Path) -> None:
    journal = _android_journal()
    here = journal_identity(journal)
    with _store(tmp_path) as store:
        _record(store, "mine", here)
        _record(store, "theirs", THERE)
        _record(store, "free")
        store.remember_journal(THERE, "Savings", now=NOW)
        inbox = _inbox(store, journal, label="Household")

        assert _journal_row(_card(inbox, "mine")) is None
        assert _journal_row(_card(inbox, "free")) is None
        assert _line(_card(inbox, "theirs")) == ("notification_journal_not_open Savings", True)

        closed = _inbox(store, None)
        assert _line(_card(closed, "theirs")) == ("Savings", False)
        assert _line(_card(closed, "mine")) == ("notification_journal_unknown", False)


def test_cards_say_when_a_journal_name_is_unknown(tmp_path: Path) -> None:
    journal = _android_journal()
    with _store(tmp_path) as store:
        _record(store, "theirs", THERE)
        inbox = _inbox(store, journal)

        assert _line(_card(inbox, "theirs")) == (
            "notification_journal_not_open notification_journal_unknown",
            True,
        )


def test_opening_the_inbox_shows_suggestions_under_the_current_rules(tmp_path: Path) -> None:
    journal = _android_journal()
    with _store(tmp_path) as store:
        _record(store, "key", journal_identity(journal))
        store.save_rule(
            "new",
            Rule(
                "Renamed purchase",
                "bank.app",
                "suggest",
                body=Pattern.parse("Paid {amount} EUR"),
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        inbox = _inbox(store, journal)
        assert _item(store).stale_rule
        assert "notification_inbox_stale_rule" in _texts(_card(inbox))

        inbox.focus_available()
        inbox.render()

        item = _item(store)
        assert item.rule_name == "Renamed purchase" and not item.stale_rule
        texts = _texts(_card(inbox))
        assert "Renamed purchase" in texts
        assert "notification_inbox_stale_rule" not in texts


def test_only_suggestions_and_unresolved_saves_have_a_journal_line(tmp_path: Path) -> None:
    with _store(tmp_path) as store:
        _record(store, "ignored", status="ignored")
        _record(store, "unmatched", status="unmatched")
        _record(store, "saving", THERE)
        store.begin_import(_item(store, "saving").id, journal_id=THERE)
        inbox = _inbox(store, _android_journal())

        assert _journal_row(_card(inbox, "ignored")) is None
        assert _journal_row(_card(inbox, "unmatched")) is None
        assert _line(_card(inbox, "saving"))[1]


def test_a_card_for_another_journal_borrows_nothing_from_the_open_one(tmp_path: Path) -> None:
    journal = _android_journal()
    with _store(tmp_path) as store:
        _record(store, "mine", journal_identity(journal))
        _record(store, "theirs", THERE)
        reviewed = MagicMock()
        inbox = _inbox(store, journal, on_review=reviewed)
        mine, theirs = _card(inbox, "mine"), _card(inbox, "theirs")
        duplicate = "notification_duplicate_possible"

        assert duplicate in _texts(mine) and any("Pocket" in text for text in _texts(mine))
        assert duplicate not in _texts(theirs)
        assert not any("Pocket" in text for text in _texts(theirs))

        _click(_button(theirs, "notification_inbox_skip"))
        dialog = cast(MagicMock, inbox.page).show_dialog.call_args.args[0]
        assert isinstance(dialog, ft.AlertDialog) and dialog.content is not None
        assert "notification_discard_erase" in _texts(dialog.content)

        # Review goes straight to the view, which explains the mismatch.
        _click(_button(theirs, "notification_inbox_review_short"))
        reviewed.assert_called_once_with(_item(store, "theirs"))


@dataclass
class Harness:
    view: FinanceView
    page: MagicMock
    journal: Journal
    store: NotificationStore
    inbox: NotificationInbox

    @property
    def dialog(self) -> ft.AlertDialog:
        return self.page.show_dialog.call_args.args[0]

    @property
    def actions(self) -> list[str]:
        return [str(getattr(action, "content", "")) for action in self.dialog.actions]

    @property
    def texts(self) -> list[str]:
        assert self.dialog.content is not None
        return _texts(self.dialog.content)

    def action(self, key: str) -> ft.TextButton:
        found = next(
            action
            for action in self.dialog.actions
            if isinstance(action, ft.TextButton) and action.content == self.view.tr(key)
        )
        return found

    async def press(self, key: str) -> None:
        await _click_async(self.action(key))


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: Callable[[Harness], Awaitable[None]],
    *,
    journal_id: str | None = HERE,
) -> None:
    async def run() -> None:
        journal = Journal(DesktopFolder(str(tmp_path), FILENAME), today=lambda: TODAY)
        await journal.load()
        await journal.create_account("Cash", "Cash", "EUR", "100", opened=EPOCH)
        await journal.create_category("Food", "Food", opened=EPOCH)
        page = MagicMock(spec=ft.Page)
        page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
        monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
        monkeypatch.setattr(DateTimeFields, "page", property(lambda _: page))
        monkeypatch.setattr(notification_import, "journal_identity", lambda _: HERE)
        monkeypatch.setattr(finance_ui, "journal_identity", lambda _: HERE)
        view = FinanceView()
        view.language = "en"
        view.journal = journal
        view.journal_label = "Household"
        view._refresh()
        with _store(tmp_path) as store:
            _record(store, "key", journal_id)
            inbox = _inbox(store, journal, label="Household", on_review=view._notification_review)
            view.notification_store = store
            view.notification_inbox = inbox
            await scenario(Harness(view, page, journal, store, inbox))

    asyncio.run(run())


@pytest.mark.parametrize("journal_id", [HERE, None])
def test_the_review_names_the_journal_save_writes_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_id: str | None
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.view._notification_review(_item(opened.store))
        assert "Saves to journal Household" in opened.texts
        # Opening, and cancelling, leaves an unassigned draft unassigned.
        assert _item(opened.store).journal_id == journal_id

        opened.view.notification_reviews.clear()
        opened.view.journal_label = None
        opened.view._notification_review(_item(opened.store))
        assert "Saves to the open journal" in opened.texts

    _run(tmp_path, monkeypatch, scenario, journal_id=journal_id)


def test_review_of_another_journals_suggestion_explains_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.store.remember_journal(THERE, "Savings", now=NOW)
        item = _item(opened.store)
        marker = opened.store.change_marker()

        opened.view._notification_review(item)

        assert opened.dialog.title == "Suggestion for another journal"
        assert opened.texts[0] == (
            "This suggestion was prepared for the journal in the data folder “Savings”. "
            "The open journal is in the data folder “Household”."
        )
        assert len(opened.texts) == 2
        assert opened.actions == ["Cancel", "Choose data folder", "Use open journal"]
        assert opened.view.message_key != "notification_state_error"
        assert not opened.view.notification_reviews

        await opened.press("crud_cancel")
        assert opened.store.change_marker() == marker and _item(opened.store) == item

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


@pytest.mark.parametrize(
    ("target", "current", "expected"),
    [
        ("Household", "Household", "These are different folders with the same name."),
        (None, None, "a folder used earlier. The open journal is in the folder chosen in"),
    ],
)
def test_mismatch_wording_for_equal_and_unknown_folder_names(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str | None,
    current: str | None,
    expected: str,
) -> None:
    async def scenario(opened: Harness) -> None:
        if target is not None:
            opened.store.remember_journal(THERE, target, now=NOW)
        opened.view.journal_label = current
        opened.view._notification_review(_item(opened.store))
        assert any(expected in text for text in opened.texts)

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_using_the_open_journal_retargets_and_starts_the_review_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        item = _item(opened.store)
        stale = finance_ui.NotificationReview(
            opened.store, item, snapshot="0" * 64, journal_id=THERE
        )
        opened.view.notification_reviews[item.id] = stale
        opened.view._notification_review(item)

        await opened.press("notification_journal_use_open")

        retargeted = _item(opened.store)
        assert retargeted.journal_id == HERE and retargeted.draft == item.draft
        assert opened.view.notification_reviews[item.id] is not stale
        assert "Saves to journal Household" in opened.texts

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_using_the_open_journal_is_refused_when_the_suggestion_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.view._notification_review(_item(opened.store))
        opened.store.set_editing(_item(opened.store).id, True)
        shown = opened.page.show_dialog.call_count

        await opened.press("notification_journal_use_open")

        assert opened.inbox.failure == "notification_inbox_changed"
        assert _item(opened.store).journal_id == THERE
        assert opened.view.message_key != "notification_state_error"
        assert opened.page.show_dialog.call_count == shown

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_an_unloaded_journal_never_takes_over_a_suggestion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.view._notification_review(_item(opened.store))
        opened.journal.ready = False

        await opened.press("notification_journal_use_open")

        assert _item(opened.store).journal_id == THERE
        assert opened.view.error_message is not None

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_choosing_a_data_folder_uses_the_settings_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        choose = AsyncMock()
        opened.view._choose_folder = choose
        opened.view._notification_review(_item(opened.store))

        await opened.press("select_folder")
        # A second tap on the leaving dialog does nothing more.
        await opened.press("select_folder")

        choose.assert_awaited_once_with()
        assert _item(opened.store).journal_id == THERE

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_an_unresolved_save_elsewhere_is_never_retargeted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.store.begin_import(_item(opened.store).id, journal_id=THERE)

        opened.view._notification_recovery(_item(opened.store))

        assert opened.dialog.title == "Unresolved save in another journal"
        assert opened.actions == ["Cancel", "Choose data folder"]
        assert opened.view.message_key != "notification_state_error"
        assert _item(opened.store).status == "saving"

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


def test_a_review_remembered_for_another_journal_starts_afresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        item = _item(opened.store)
        opened.view._notification_review(item)
        first = opened.view.notification_reviews[item.id]
        opened.view._notification_review(_item(opened.store))
        assert opened.view.notification_reviews[item.id] is first

        monkeypatch.setattr(finance_ui, "journal_identity", lambda _: THERE)
        opened.view._notification_review(_item(opened.store))

        second = opened.view.notification_reviews[item.id]
        assert second is not first and second.journal_id == THERE and second.state is None

    _run(tmp_path, monkeypatch, scenario, journal_id=None)


@pytest.mark.parametrize("typed", [False, True])
def test_cancelling_a_review_keeps_it_only_when_something_was_typed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, typed: bool
) -> None:
    async def scenario(opened: Harness) -> None:
        item = _item(opened.store)
        opened.view._notification_review(item)
        if typed:
            assert opened.dialog.content is not None
            description = next(
                control
                for control in _walk(opened.dialog.content)
                if isinstance(control, ft.TextField) and control.data == "description"
            )
            description.value = "Typed"

        await opened.press("crud_cancel")

        assert (item.id in opened.view.notification_reviews) is typed

    _run(tmp_path, monkeypatch, scenario, journal_id=None)


def test_a_refused_save_binds_the_draft_and_the_same_form_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = finance_ui.save_reviewed_notification
    refusals = [True]

    async def refuse_once(store, item_id, journal, save, *, snapshot, **shared):
        async def refused() -> str | None:
            raise LedgerError("synthetic refusal")

        attempt = refused if refusals and refusals.pop() else save
        return await real(store, item_id, journal, attempt, snapshot=snapshot, **shared)

    monkeypatch.setattr(finance_ui, "save_reviewed_notification", refuse_once)

    async def scenario(opened: Harness) -> None:
        opened.view._notification_review(_item(opened.store))
        submit = opened.dialog.actions[-1]

        await _click_async(submit)
        refused = _item(opened.store)
        assert (refused.status, refused.journal_id) == ("pending", HERE)

        await _click_async(submit)
        assert opened.store.count(("imported",)) == 1
        assert len(opened.journal.ledger.transactions) == 2

    _run(tmp_path, monkeypatch, scenario, journal_id=None)


def test_incomplete_shared_history_needs_a_tick_before_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        sharing = MagicMock(spec=NotificationSharing)
        sharing.status = SharingStatus(attached=True, problem="unreadable")
        sharing.sync = AsyncMock(return_value=sharing.status)
        sharing.pending.return_value = False
        sharing.files = None
        opened.view.notification_sharing = sharing
        opened.view._notification_review(_item(opened.store))
        assert opened.dialog.content is not None
        tick = next(
            control
            for control in _walk(opened.dialog.content)
            if isinstance(control, ft.Checkbox)
            and control.label == opened.view.tr("notification_sharing_acknowledge")
        )
        assert tick.visible and not tick.value
        save = opened.dialog.actions[-1]

        await _click_async(save)
        assert _item(opened.store).status == "pending"
        assert len(opened.journal.ledger.transactions) == 1

        # The refusal is explained on top of the form, which stays as it was.
        tick.value = True
        await _click_async(save)
        assert opened.store.count(("imported",)) == 1
        assert len(opened.journal.ledger.transactions) == 2

    _run(tmp_path, monkeypatch, scenario)


def test_a_preview_against_another_journal_is_a_mismatch(tmp_path: Path) -> None:
    with _store(tmp_path) as store:
        _record(store, "key", THERE)
        with pytest.raises(NotificationJournalMismatch):
            preview_re_evaluation(store, _item(store), None, today=TODAY, journal_id=HERE)


def test_a_mismatch_found_elsewhere_has_its_own_message_and_no_reload_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.view._error(NotificationJournalMismatch("synthetic"), notify=True)

        assert opened.view.message_key == "notification_journal_mismatch"
        assert opened.view.message_status.visible
        content = opened.dialog.content
        assert isinstance(content, ft.Text)
        assert content.value == opened.view.tr("notification_journal_mismatch")

    _run(tmp_path, monkeypatch, scenario)


def test_review_without_a_journal_still_asks_for_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(opened: Harness) -> None:
        opened.view.journal = None
        opened.view._notification_review(_item(opened.store))
        assert opened.view.error_message == "Select a folder first."

    _run(tmp_path, monkeypatch, scenario, journal_id=THERE)


@pytest.mark.parametrize("named", [True, False])
def test_attaching_remembers_the_folder_name_and_survives_its_absence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    named: bool,
) -> None:
    uri = "content://synthetic/tree/PrivateFolder"

    async def call(method: str, **arguments: object) -> object:
        if method == "name":
            if named:
                return {"ok": True, "value": "PrivateFolder"}
            return {"ok": False, "error": f"No access to {uri}"}
        return {"ok": True, "value": True}

    async def run() -> None:
        monkeypatch.setattr(finance_ui.Journal, "load", AsyncMock())
        monkeypatch.setattr(finance_ui.time, "time", lambda: NOW)
        view = FinanceView()
        view.bridge = MagicMock(spec=FinanceSaf)
        view.bridge.call = AsyncMock(side_effect=call)
        for step in (
            "_load_shared_defaults",
            "_load_icons",
            "_apply_default_fee",
            "_scan_conflict_copies",
        ):
            setattr(view, step, AsyncMock())
        view.journal_label = "Previous"
        with _store(tmp_path) as store:
            view.notification_store = store
            await view._attach(uri)
            assert view.journal is not None
            assert view.journal_label == ("PrivateFolder" if named else None)
            _record(store, "key", journal_identity(view.journal))
            assert _item(store).journal_label == view.journal_label

    with caplog.at_level(logging.DEBUG):
        asyncio.run(run())
    assert "PrivateFolder" not in caplog.text
    assert ("Journal folder name unavailable" in caplog.text) is not named
