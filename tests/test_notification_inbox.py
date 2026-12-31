import asyncio
import inspect
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import replace
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import msgpack
import pytest
from flet.messaging.protocol import configure_encode_object_for_msgpack
from flet.messaging.session import Session

import app.infrastructure.notification_store as notification_store
import app.ui.finance as finance_ui
import app.ui.notification_inbox as notification_inbox
import app.ui.notification_recent as notification_recent
from app.domain.ledger import Account, Category, Ledger, LedgerError, Posting, Transaction
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.ai import MODELS, AIService, AISettings, Capability
from app.infrastructure.notification_import import CheckResult, preview_recent_re_evaluation
from app.infrastructure.notification_store import (
    Evaluation,
    IncomingNotification,
    NotificationStore,
    Outcome,
    QueueItem,
)
from app.infrastructure.notifications_android import (
    AndroidNotifications,
    NotificationAccess,
    NotificationApp,
    NotificationBridgeError,
    NotificationReading,
)
from app.infrastructure.preferences import DesktopPreferences
from app.localization import translate
from app.ui.finance import FinanceView
from app.ui.notification_cards import (
    CardContext,
    duplicate_reason,
    local_moment,
    reposted_label,
)
from app.ui.notification_duplicates import NotificationDuplicateSheet
from app.ui.notification_feedback import check_summary
from app.ui.notification_inbox import NotificationInbox, NotificationRecentPreview
from app.ui.notification_old_history import NotificationOldHistory


def _inbox(
    store: NotificationStore,
    *,
    on_ai: Callable[[QueueItem], Awaitable[None]] | None = None,
    on_ai_settings: Callable[[], Awaitable[None]] | None = None,
) -> tuple[NotificationInbox, MagicMock, MagicMock]:
    bridge = MagicMock(spec=AndroidNotifications)
    bridge.active = AsyncMock(
        return_value=(IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),)
    )

    # None, the default, reports no shade, so a check removes nothing from Processed.
    bridge.shown = None

    async def read(selected: tuple[str, ...]) -> NotificationReading:
        return NotificationReading(await bridge.active(selected), shown=bridge.shown)

    bridge.read = AsyncMock(side_effect=read)
    review = MagicMock()
    page = MagicMock()
    page.overlay = []
    inbox = NotificationInbox(
        lambda key, **values: key,
        bridge,
        store,
        page=page,
        journal=lambda: None,
        on_review=review,
        on_rules=lambda item: None,
        on_recovery=lambda item: None,
        on_apply_rules=lambda item: None,
        on_split=lambda item: None,
        on_settings=lambda: None,
        on_changed=lambda: None,
        on_ai=on_ai,
        on_ai_settings=on_ai_settings,
        minimum_check_seconds=0,
        now=lambda: 101,
        today=lambda: date(2026, 11, 23),
    )
    inbox.access = lambda: NotificationAccess(True, True)
    inbox.render()
    return inbox, bridge, review


def _walk(control: ft.Control):
    yield control
    if isinstance(
        control,
        ft.Container
        | ft.SelectionArea
        | ft.ContextMenu
        | ft.MergeSemantics
        | ft.Semantics
        | ft.SafeArea,
    ):
        if control.content is not None:
            yield from _walk(control.content)
    elif isinstance(control, ft.Column | ft.Row | ft.ListView):
        for child in control.controls:
            yield from _walk(child)


def _buttons(
    control: ft.Control, label: str
) -> list[ft.Button | ft.TextButton | ft.OutlinedButton]:
    return [
        child
        for child in _walk(control)
        if isinstance(child, ft.Button | ft.TextButton | ft.OutlinedButton)
        and child.content == label
    ]


def _banners(inbox: NotificationInbox) -> list[str]:
    return [
        control.data
        for control in inbox.content.controls
        if isinstance(control, ft.Container) and isinstance(control.data, str)
    ]


def _banner(inbox: NotificationInbox, key: str) -> ft.Container:
    return next(
        control
        for control in inbox.content.controls
        if isinstance(control, ft.Container) and control.data == key
    )


def _banner_buttons(inbox: NotificationInbox, key: str) -> list[ft.TextButton]:
    return [child for child in _walk(_banner(inbox, key)) if isinstance(child, ft.TextButton)]


def _snackbars(inbox: NotificationInbox) -> list[ft.SnackBar]:
    return [control for control in inbox.page.overlay if isinstance(control, ft.SnackBar)]


def _message(bar: ft.SnackBar) -> str:
    assert isinstance(bar.content, ft.Text) and bar.content.value is not None
    return bar.content.value


def _dismiss(bar: ft.SnackBar) -> None:
    """What the client reports once a snackbar has closed, for whatever reason."""
    bar.open = False
    handler = bar.on_dismiss
    assert handler is not None
    cast(Callable[[], None], handler)()


def _tab(inbox: NotificationInbox, tab: notification_inbox.InboxTab) -> tuple[str, str | None]:
    """A tab's label and the count in its pill, if the pill is shown."""
    pill = inbox.tab_counts[tab]
    assert isinstance(pill.content, ft.Text)
    label = inbox.tab_labels[tab].value
    assert label is not None
    return label, pill.content.value if pill.visible else None


def _tagged(control: ft.Control, tag: str) -> bool:
    return isinstance(control.data, tuple) and control.data[0] == tag


def _sections(inbox: NotificationInbox) -> list[tuple[str, int]]:
    """Each section heading's title key and count, in screen order."""
    result: list[tuple[str, int]] = []
    for control in inbox.content.controls:
        if isinstance(control, ft.Container) and _tagged(control, "section"):
            _title, count = [child.value for child in _walk(control) if isinstance(child, ft.Text)]
            result.append((cast(tuple, control.data)[1], int(count or 0)))
    return result


def _accept_all(inbox: NotificationInbox) -> list[ft.TextButton]:
    return [
        child
        for control in inbox.content.controls
        for child in _walk(control)
        if isinstance(child, ft.TextButton) and child.icon == ft.Icons.DONE_ALL
    ]


def _skip_buttons(control: ft.Control) -> list[ft.Button | ft.TextButton | ft.OutlinedButton]:
    return _buttons(control, "notification_inbox_skip")


def _cards(inbox: NotificationInbox) -> list[ft.Container]:
    """Notification cards and processed rows, in screen order."""
    return [
        control
        for control in inbox.content.controls
        if isinstance(control, ft.Container) and isinstance(control.data, QueueItem)
    ]


def _card(inbox: NotificationInbox, key: str) -> ft.Container:
    return next(card for card in _cards(inbox) if cast(QueueItem, card.data).key == key)


def _texts(control: ft.Control) -> list[str]:
    return [
        child.value
        for child in _walk(control)
        if isinstance(child, ft.Text) and child.value is not None
    ]


def _icons(control: ft.Control) -> list[ft.IconData]:
    return [cast(ft.IconData, child.icon) for child in _walk(control) if isinstance(child, ft.Icon)]


def _menu(card: ft.Control) -> list[ft.PopupMenuItem]:
    return [
        item
        for child in _walk(card)
        if isinstance(child, ft.PopupMenuButton)
        for item in child.items
    ]


def _menu_entry(item: ft.PopupMenuItem) -> tuple[ft.IconData, str]:
    """A menu entry's icon and label; the label must be able to wrap."""
    row = item.content
    assert isinstance(row, ft.Row)
    icon, label = row.controls
    assert isinstance(icon, ft.Icon) and isinstance(label, ft.Text)
    assert label.expand is True and label.value is not None
    return cast(ft.IconData, icon.icon), label.value


def _menu_labels(card: ft.Control) -> list[str]:
    return [_menu_entry(item)[1] for item in _menu(card)]


def _actions(card: ft.Container) -> list[tuple[str, str, ft.IconData | None, bool]]:
    """Label, button type, icon and disabled state of each button in a card's action row."""
    assert isinstance(card.content, ft.Column)
    return [
        (
            cast(str, button.content),
            type(button).__name__,
            cast(ft.IconData | None, button.icon),
            button.disabled,
        )
        for button in _walk(card.content.controls[-1])
        if isinstance(button, ft.Button | ft.TextButton | ft.OutlinedButton)
    ]


def _click(control: ft.BaseControl) -> None:
    handler = getattr(control, "on_click", None)
    assert handler is not None
    cast(Callable[[ft.Event], object], handler)(ft.Event(name="click", control=control))


def _shown_discard_dialog(inbox: NotificationInbox) -> tuple[ft.AlertDialog, ft.TextButton]:
    """Return the last confirmation and its body button that discards without saving."""
    dialog = cast(MagicMock, inbox.page).show_dialog.call_args.args[0]
    assert isinstance(dialog, ft.AlertDialog) and isinstance(dialog.content, ft.Column)
    discard = dialog.content.controls[-1]
    assert isinstance(discard, ft.TextButton)
    assert discard.content == "notification_discard_confirm"
    return dialog, discard


def _dialog_texts(dialog: ft.AlertDialog) -> list[str]:
    assert dialog.content is not None
    return [control.value for control in _walk(dialog.content) if isinstance(control, ft.Text)]


def test_only_the_list_scrolls_below_the_fixed_app_bar_and_tabs(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        inbox, _bridge, _review = _inbox(store)
        outer = inbox.control
        # The outer container fills the screen; the column inside it is bounded and centred.
        assert outer.expand and outer.alignment == ft.Alignment.TOP_CENTER
        frame = outer.content
        assert isinstance(frame, ft.Container) and isinstance(frame.content, ft.Column)
        assert frame.max_width == notification_inbox.MAX_INBOX_WIDTH
        assert frame.content.controls == [
            inbox.app_bar,
            inbox.tabs,
            inbox.progress,
            inbox.content,
        ]
        assert isinstance(inbox.content, ft.ListView) and inbox.content.expand
        assert not frame.content.scroll and not inbox.tab_bar.scrollable
    finally:
        store.close()


def _record(store: NotificationStore, key: str, evaluation: Evaluation, *, now: int = 100) -> None:
    store.intake(
        IncomingNotification("bank.app", key, 100, "v1", "Bank", key),
        now=now,
        source="manual",
        evaluate=lambda _: evaluation,
    )


def _record_uncertain(store: NotificationStore, key: str, *, now: int = 100) -> None:
    """A reused notification key with a new post time cannot be told from a repeat."""
    intake = IncomingNotification("bank.app", key, 99, "v1", "Bank", key)
    store.intake(intake, now=now - 1, source="manual", evaluate=lambda _: Evaluation("unmatched"))
    store.skip(next(item for item in store.items(("unmatched",)) if item.key == key).id)
    _record(store, key, Evaluation("unmatched"), now=now)
    assert any(item.key == key for item in store.items(("uncertain",)))


def test_sections_follow_triage_order_with_their_counts(tmp_path: Path) -> None:
    store = _configured_store(tmp_path)
    try:
        _record(
            store, "unresolved", Evaluation("pending", "Purchase", draft={"amount": "7"}), now=100
        )
        _record(
            store, "purchase", Evaluation("pending", "Purchase", draft={"amount": "5"}), now=101
        )
        _record(store, "unknown", Evaluation("unmatched"), now=102)
        _record_uncertain(store, "maybe", now=111)
        _record(store, "noise", Evaluation("ignored", "Promotions"), now=112)
        unresolved = next(item for item in store.items(("pending",)) if item.key == "unresolved")
        store.begin_import(unresolved.id, journal_id="a" * 64)
        inbox, _bridge, _review = _inbox(store)
        assert _sections(inbox) == [
            ("notification_inbox_section_attention", 1),
            ("notification_inbox_section_suggested", 1),
            ("notification_inbox_section_ignored", 1),
            ("notification_inbox_status_unmatched", 2),
        ]
        texts = [
            child.value
            for control in inbox.content.controls
            for child in _walk(control)
            if isinstance(child, ft.Text)
            and child.value in {"unknown", "maybe", "noise", "purchase"}
        ]
        # Unmatched and uncertain share a section, newest first.
        assert texts == ["purchase", "noise", "maybe", "unknown"]
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", "5")
    finally:
        store.close()


@pytest.mark.parametrize("ignored", [0, 1, 2, 5])
def test_accept_all_appears_only_from_two_ignored_notifications(
    tmp_path: Path, ignored: int
) -> None:
    store = _configured_store(tmp_path)
    try:
        _record_uncertain(store, "maybe")
        _record(store, "unknown", Evaluation("unmatched"))
        for number in range(ignored):
            _record(store, f"noise {number}", Evaluation("ignored", "Promotions"))
        inbox, _bridge, _review = _inbox(store)
        titles = [title for title, _count in _sections(inbox)]
        assert ("notification_inbox_section_ignored" in titles) == bool(ignored)
        buttons = _accept_all(inbox)
        assert len(buttons) == (1 if ignored >= 2 else 0)
        if buttons:
            assert buttons[0].content == "notification_inbox_accept_all"
            assert sorted(item.key for item in buttons[0].data) == [
                f"noise {number}" for number in range(ignored)
            ]
    finally:
        store.close()


def _spy_on_writes(store: NotificationStore, monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    writes = MagicMock(wraps=store.skip)
    monkeypatch.setattr(store, "skip", writes)
    return writes


def _undo(bar: ft.SnackBar) -> None:
    """What the client reports when Undo is pressed: the action, then the dismissal."""
    handler = bar.on_action
    assert handler is not None
    cast(Callable[[], None], handler)()
    _dismiss(bar)


def _keys(inbox: NotificationInbox) -> list[str]:
    return [cast(QueueItem, card.data).key for card in _cards(inbox)]


@pytest.mark.parametrize(
    ("evaluation", "button", "message"),
    [
        (Evaluation("ignored", "Promotions"), "accept", "notification_inbox_accepted"),
        (Evaluation("unmatched"), "skip", "notification_inbox_skipped"),
    ],
)
def test_accepted_or_skipped_sample_leaves_at_once_and_is_written_after_undo_expires(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    evaluation: Evaluation,
    button: str,
    message: str,
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", evaluation)
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        changed = MagicMock()
        inbox.on_changed = changed
        item = _cards(inbox)[0].data

        _click(_buttons(_cards(inbox)[0], f"notification_inbox_{button}")[0])

        assert not _cards(inbox)
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", None)
        changed.assert_called_once_with()
        writes.assert_not_called()
        assert store.count((item.status,)) == 1
        bar = _snackbars(inbox)[-1]
        assert _message(bar) == message and bar.open
        assert bar.action == "notification_inbox_undo"
        # Without this, Flutter keeps a snackbar that has an action open for good.
        assert bar.persist is False
        assert bar.duration == ft.Duration(seconds=5)

        _dismiss(bar)

        writes.assert_called_once_with(
            item.id,
            snapshot=item.review_snapshot,
            decision="accepted" if button == "accept" else "skipped",
            now=101,
            rule_id=None,
        )
        assert store.count(("skipped",)) == 1
        assert not _cards(inbox) and not _banners(inbox) and not _snackbars(inbox)
        _dismiss(bar)
        writes.assert_called_once()


def test_nothing_is_written_if_the_app_ends_while_undo_is_offered(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as reopened:
        assert [item.body for item in reopened.items(("ignored",))] == ["noise"]
        assert reopened.count(("skipped",)) == 0


@pytest.mark.parametrize("batch", [False, True])
def test_undo_restores_cards_and_never_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch: bool
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        for number in range(3):
            _record(store, f"noise {number}", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        before = _keys(inbox)
        _click(
            _accept_all(inbox)[0]
            if batch
            else _buttons(_cards(inbox)[0], "notification_inbox_accept")[0]
        )
        bar = _snackbars(inbox)[-1]

        _undo(bar)

        assert _keys(inbox) == before
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", "3")
        assert not inbox.snackbar.held_ids and not _snackbars(inbox)
        # Nothing that happens afterwards may remember the abandoned write.
        _dismiss(bar)
        inbox.snackbar.show("synthetic")
        inbox.leave()
        writes.assert_not_called()
        assert store.count(("ignored",)) == 3


def test_accept_all_holds_the_batch_behind_one_undo_and_writes_each_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        for number in range(3):
            _record(store, f"noise {number}", Evaluation("ignored", "Promotions"))
        _record(store, "unknown", Evaluation("unmatched"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        items = _accept_all(inbox)[0].data

        _click(_accept_all(inbox)[0])

        assert _keys(inbox) == ["unknown"]
        assert [title for title, _count in _sections(inbox)] == [
            "notification_inbox_status_unmatched"
        ]
        assert len(_snackbars(inbox)) == 1
        assert _message(_snackbars(inbox)[0]) == (
            "3 notifications accepted. Android notifications are left as they are."
        )
        writes.assert_not_called()
        _dismiss(_snackbars(inbox)[0])
        assert sorted(
            (call.args[0], call.kwargs["snapshot"]) for call in writes.call_args_list
        ) == (sorted((item.id, item.review_snapshot) for item in items))
        assert store.count(("skipped",)) == 3 and store.count(("unmatched",)) == 1


@pytest.mark.parametrize(
    ("error", "banner_key"),
    [
        (notification_store.NotificationStoreError("changed"), "notification_inbox_changed"),
        (sqlite3.OperationalError("unavailable"), "notification_inbox_storage_error"),
    ],
)
def test_failed_held_write_brings_the_card_back_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception, banner_key: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        for number in range(3):
            _record(store, f"noise {number}", Evaluation("ignored", "Promotions"))
        skip = store.skip

        def failing(item_id: int, *, snapshot: str | None = None, **decision: object) -> None:
            if next(i for i in store.items(("ignored",)) if i.id == item_id).key == "noise 1":
                raise error
            skip(item_id, snapshot=snapshot)

        writes = MagicMock(side_effect=failing)
        monkeypatch.setattr(store, "skip", writes)
        inbox, _bridge, _review = _inbox(store)

        _click(_accept_all(inbox)[0])
        _dismiss(_snackbars(inbox)[-1])

        # One failure neither stops the rest of the batch nor hides its own card.
        assert writes.call_count == 3
        assert store.count(("skipped",)) == 2
        assert _keys(inbox) == ["noise 1"]
        # The stored sample has no rule behind it, so it would now be sorted differently.
        assert _banners(inbox) == [banner_key, "notification_recent_available"]
        assert not inbox.snackbar.held_ids


def test_held_write_is_refused_when_the_notification_changed_meanwhile(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        store.intake(
            IncomingNotification("bank.app", "noise", 100, "v2", "Bank", "new text"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("ignored", "Promotions"),
        )

        _dismiss(_snackbars(inbox)[-1])

        assert _banners(inbox) == ["notification_inbox_changed", "notification_recent_available"]
        assert "new text" in _texts(_cards(inbox)[0])
        assert store.count(("ignored",)) == 1


def test_another_offer_first_writes_what_is_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "first", Evaluation("ignored", "Promotions"))
        _record(store, "second", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        first, second = (_card(inbox, key).data for key in ("first", "second"))

        _click(_buttons(_card(inbox, "first"), "notification_inbox_accept")[0])
        replaced = _snackbars(inbox)[-1]
        _click(_buttons(_card(inbox, "second"), "notification_inbox_accept")[0])

        writes.assert_called_once_with(
            first.id,
            snapshot=first.review_snapshot,
            decision="accepted",
            now=101,
            rule_id=None,
        )
        assert inbox.snackbar.held_ids == {second.id}
        assert not _cards(inbox)
        # The client reports the replaced snackbar as dismissed; its work is done.
        _dismiss(replaced)
        writes.assert_called_once()
        assert inbox.snackbar.held_ids == {second.id}


@pytest.mark.parametrize("ending", ["expired", "undone"])
def test_a_result_waits_until_the_pending_undo_has_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        offered = _snackbars(inbox)[-1]

        inbox.snackbar.show("older")
        inbox.snackbar.show("latest")

        # The offer is neither replaced, closed, shortened nor written early.
        assert _snackbars(inbox) == [offered] and offered.open
        assert offered.duration == ft.Duration(seconds=5)
        assert offered.action == "notification_inbox_undo"
        assert inbox.snackbar.held_ids and not _cards(inbox)
        writes.assert_not_called()

        if ending == "undone":
            _undo(offered)
        else:
            _dismiss(offered)

        assert writes.call_count == (ending == "expired")
        assert [_message(bar) for bar in _snackbars(inbox)] == ["latest"]
        assert _snackbars(inbox)[-1].action is None
        _dismiss(_snackbars(inbox)[-1])
        assert not _snackbars(inbox)


def test_a_waiting_result_is_dropped_when_the_inbox_is_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        offered = _snackbars(inbox)[-1]
        inbox.snackbar.show("synthetic")

        inbox.leave()
        _dismiss(offered)

        writes.assert_called_once()
        assert not _snackbars(inbox)


def _inbox_view(inbox: NotificationInbox, monkeypatch: pytest.MonkeyPatch) -> FinanceView:
    page = MagicMock(spec=ft.Page)
    page.platform, page.web, page.width = ft.PagePlatform.ANDROID, False, 390
    page._dialogs = MagicMock(controls=[])
    monkeypatch.setattr(FinanceView, "page", property(lambda _: page))
    view = FinanceView()
    view.language = "en"
    view.notification_supported = view.notification_opted_in = True
    view.notification_inbox = inbox
    view.notification_inbox_open = True
    view.current_screen = "transactions"
    return view


@pytest.mark.parametrize("backup", ["backups/synthetic", None])
def test_a_save_in_the_inbox_is_reported_once_in_its_snackbar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backup: str | None
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        view = _inbox_view(inbox, monkeypatch)

        view._saved(backup)

        text = view.tr("saved_backup" if backup else "saved_new")
        assert not view.message_status.visible
        assert [_message(bar) for bar in _snackbars(inbox)] == [text]
        view._refresh_labels()
        assert not view.message_status.visible and len(_snackbars(inbox)) == 1
        # Elsewhere the status line keeps showing it, and nothing new pops up.
        view.current_screen = "home"
        view._refresh_labels()
        assert view.message_status.visible and view.message.value == text
        view._saved(backup)
        assert view.message_status.visible and len(_snackbars(inbox)) == 1


def test_a_save_in_the_inbox_leaves_a_pending_undo_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        view = _inbox_view(inbox, monkeypatch)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        offered = _snackbars(inbox)[-1]

        view._saved("backups/synthetic")

        assert _snackbars(inbox) == [offered] and offered.open
        writes.assert_not_called()
        _undo(offered)
        writes.assert_not_called()
        assert store.count(("ignored",)) == 1
        assert [_message(bar) for bar in _snackbars(inbox)] == [view.tr("saved_backup")]


@pytest.mark.parametrize(
    "key", ["backups_saved_warning", "error_timeout", "notification_state_error", ""]
)
def test_problems_stay_visible_above_the_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        view = _inbox_view(inbox, monkeypatch)
        if key == "backups_saved_warning":
            view.journal = MagicMock()
            view.journal.storage.cleanup_error = True
            view._saved("backups/synthetic")
        elif key:
            view._set_message(key)
        else:
            view._set_error(LedgerError("crud_stale"))

        assert view.message_status.visible
        assert view.message_icon.icon == ft.Icons.ERROR_OUTLINE
        assert not _snackbars(inbox)


def test_ai_actions_appear_once_ai_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Credentials:
        def __init__(self) -> None:
            self.present: set[str] = set()
            self.failing = False

        async def contains_key(self, key: str) -> bool:
            if self.failing:
                raise OSError("synthetic")
            return key in self.present

        async def get(self, key: str) -> str | None:
            raise AssertionError("Availability must not read the key.")

        async def set(self, key: str, value: str) -> None:
            self.present.add(key)

        async def remove(self, key: str) -> None:
            self.present.discard(key)

    async def scenario() -> None:
        credentials = Credentials()
        preferences = DesktopPreferences(tmp_path / "settings.json")
        settings = AISettings(preferences, credentials)
        model = MODELS[Capability.NOTIFICATION_RULE][0]
        discover = AsyncMock(side_effect=AssertionError("Opening setup must stay local."))
        monkeypatch.setattr(AIService, "discover_provider_models", discover)

        async def open_settings() -> None:
            await view._open_notification_ai_settings()

        with closing(_configured_store(tmp_path)) as store:
            _record(store, "unknown", Evaluation("unmatched"))
            draft = AsyncMock()
            inbox, _bridge, _review = _inbox(store, on_ai=draft, on_ai_settings=open_settings)
            view = _inbox_view(inbox, monkeypatch)
            view.preferences, view._ai_settings = preferences, settings
            view.notification_store = store
            inbox.ai_ready = lambda: view.notification_ai_ready
            editors: list[finance_ui.NotificationRuleEditor] = []
            monkeypatch.setattr(
                finance_ui.NotificationRuleEditor, "open", lambda self: editors.append(self)
            )
            item = store.items(("unmatched",))[0]

            async def shown() -> bool:
                await view._refresh_notification_ai()
                view._notification_rule_editor(item)
                menu = _menu_labels(_card(inbox, "unknown"))
                editor = editors[-1]
                expected = (
                    "notification_inbox_ai_short"
                    if view.notification_ai_ready
                    else "notification_rule_ai_setup_title"
                )
                assert menu == [expected]
                assert editor.ai_callout.visible == view.notification_ai_ready
                assert editor.ai_hint.visible == (not view.notification_ai_ready)
                assert not editor.ai_again.visible and not editor.ai_drafted
                return view.notification_ai_ready

            inbox.render()
            assert not await shown()
            await settings.select(Capability.NOTIFICATION_RULE, model.id)
            assert not await shown()
            await settings.save_key(model.provider, "synthetic-key")
            assert await shown()
            await settings.select(Capability.NOTIFICATION_RULE, "")
            assert not await shown()
            (setup,) = _menu(_card(inbox, "unknown"))
            assert _menu_entry(setup)[0] == ft.Icons.SETTINGS
            assert setup.on_click is not None
            await cast(Callable[[ft.Event], Awaitable[None]], setup.on_click)(
                ft.Event(name="click", control=setup)
            )
            discover.assert_not_awaited()
            draft.assert_not_awaited()
            page = cast(MagicMock, view.page)
            dialog = page.show_dialog.call_args.args[0]
            assert dialog.title == view.tr("ai_settings")
            assert dialog.form.controls[0].value == view.tr("notification_rule_ai_setup_text")
            await settings.select(Capability.NOTIFICATION_RULE, model.id)
            assert await shown()
            view._notification_rule_editor(
                item, draft=Rule("Draft", "bank.app", "ignore", body=Pattern("Paid"))
            )
            assert editors[-1].ai_drafted and editors[-1].ai_again.visible
            credentials.failing = True
            assert not await shown()
            assert "availability check failed (code=ai_settings_error)" in caplog.text

    asyncio.run(scenario())


def test_leaving_writes_once_and_closes_the_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        bar = _snackbars(inbox)[-1]

        inbox.leave()

        assert not bar.open
        writes.assert_called_once()
        _undo(bar)
        inbox.leave()
        writes.assert_called_once()
        assert store.count(("skipped",)) == 1


def test_repeated_clicks_hold_a_notification_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        button = _buttons(_cards(inbox)[0], "notification_inbox_accept")[0]

        _click(button)
        _click(button)

        assert len(_snackbars(inbox)) == 1
        writes.assert_not_called()
        _dismiss(_snackbars(inbox)[0])
        writes.assert_called_once()
        assert not _banners(inbox)


def test_rendering_and_the_change_count_leave_a_held_notification_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        _record(store, "unknown", Evaluation("unmatched"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        _click(_buttons(_card(inbox, "noise"), "notification_inbox_accept")[0])
        # With no matching rule any more, the held card would otherwise count as changing.
        assert "notification_recent_available" not in _banners(inbox)
        inbox.render()
        for index in (1, 0):
            inbox._select_tab(MagicMock(control=MagicMock(selected_index=index)))

        assert _keys(inbox) == ["unknown"]
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", "1")
        writes.assert_not_called()
        assert [item.rule_name for item in store.items(("ignored",))] == ["Promotions"]
        _dismiss(_snackbars(inbox)[-1])
        writes.assert_called_once()


def test_re_evaluation_preview_writes_the_held_notification_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, _bridge, _review = _inbox(store)
        opened = MagicMock()
        monkeypatch.setattr(NotificationRecentPreview, "open", opened)
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])

        inbox._re_evaluate(MagicMock())

        writes.assert_called_once()
        opened.assert_not_called()
        assert store.count(("skipped",)) == 1
        assert _message(_snackbars(inbox)[-1]) == "notification_recent_empty"


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_check_during_undo_writes_first_and_never_revives_the_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, bridge, _review = _inbox(store)

        async def visible(selected: object) -> tuple[IncomingNotification, ...]:
            # Undo stays on offer while the device is still being read.
            writes.assert_not_called()
            inbox.render()
            assert not _cards(inbox)
            return (IncomingNotification("bank.app", "noise", 100, version, "Bank", "noise"),)

        bridge.active.side_effect = visible
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])
        offered = _snackbars(inbox)[-1]

        asyncio.run(inbox._check(MagicMock()))

        writes.assert_called_once()
        assert not _cards(inbox) and not _banners(inbox)
        assert store.count(("skipped",)) == 1
        assert store.count(("ignored", "unmatched", "uncertain")) == 0
        _dismiss(offered)
        writes.assert_called_once()


def test_failed_check_keeps_undo_on_offer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        writes = _spy_on_writes(store, monkeypatch)
        inbox, bridge, _review = _inbox(store)
        bridge.active.side_effect = NotificationBridgeError("access_required")
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])

        asyncio.run(inbox._check(MagicMock()))

        writes.assert_not_called()
        assert not _cards(inbox)
        assert _banners(inbox) == ["notification_inbox_access_error"]
        _undo(_snackbars(inbox)[-1])
        assert _keys(inbox) == ["noise"]
        writes.assert_not_called()


def test_refusal_while_checking_stays_visible_after_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        monkeypatch.setattr(
            store,
            "skip",
            MagicMock(side_effect=notification_store.NotificationStoreError("changed")),
        )
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = ()
        _click(_buttons(_cards(inbox)[0], "notification_inbox_accept")[0])

        asyncio.run(inbox._check(MagicMock()))

        assert _banners(inbox) == ["notification_inbox_changed", "notification_recent_available"]
        assert _keys(inbox) == ["noise"]


def test_inbox_only_checks_on_command_and_counts_pending(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule(
                "Purchase",
                "bank.app",
                "suggest",
                body=Pattern("Paid {amount} EUR"),
                mapping=TransactionMapping(amount=Value("amount", captured=True)),
            ),
        )
        inbox, bridge, review = _inbox(store)
        bridge.active.assert_not_awaited()
        assert inbox.pending_count() == 0
        asyncio.run(inbox._check(MagicMock()))
        assert inbox.pending_count() == 1
        assert store.last_checked() == 101
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        inbox._review(event)
        review.assert_called_once_with(event.control.data)
        assert inbox.pending_count() == 1
        asyncio.run(inbox._check(MagicMock()))
        assert inbox.pending_count() == 1
        inbox._discard(event.control.data)
        assert inbox.pending_count() == 0
        assert len(store.items(("skipped",))) == 1
    finally:
        store.close()


def test_inbox_check_surfaces_unmatched_notifications_as_unprocessed(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
        )
        inbox.tab = "processed"

        asyncio.run(inbox._check(MagicMock()))

        assert inbox.tab == "unprocessed"
        assert list(inbox.tab_items) == ["unprocessed", "processed"]
        assert inbox.tabs.length == 2
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", "1")
        assert _tab(inbox, "processed") == ("notification_inbox_tab_processed", None)
        assert inbox.tabs.selected_index == 0
        assert store.count(("unmatched",)) == 1
        card = _cards(inbox)[0]
        assert card.border is None and card.border_radius == 12
        assert card.bgcolor == ft.Colors.SURFACE_CONTAINER_LOW and card.on_click is None
    finally:
        store.close()


def _purchase_rule(name: str = "Purchase") -> Rule:
    return Rule(
        name,
        "bank.app",
        "suggest",
        body=Pattern("Paid {amount} EUR"),
        mapping=TransactionMapping(amount=Value("amount", captured=True)),
    )


def _sample(store: NotificationStore, key: str, body: str) -> None:
    store.intake(
        IncomingNotification("bank.app", key, 100, "v1", "Bank", body),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation("unmatched"),
    )


def _recent_message(inbox: NotificationInbox) -> str:
    return _texts(_banner(inbox, "notification_recent_available"))[0]


@pytest.mark.parametrize(
    ("rule", "outcome"),
    [
        (_purchase_rule(), "pending"),
        (Rule("Noise", "bank.app", "ignore", body=Pattern("Paid {x} EUR")), "ignored"),
    ],
)
def test_a_saved_rule_changes_a_sample_only_after_the_preview_is_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rule: Rule, outcome: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "first", "Paid 5 EUR")
        _sample(store, "second", "Paid 6 EUR")
        inbox, bridge, _review = _inbox(store)
        assert "notification_recent_available" not in _banners(inbox)
        store.save_rule("rule", rule)
        previews: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda entry: previews.append(entry))
        bridge.active.return_value = ()
        marker = store.change_marker()

        inbox.render()
        assert "2 recent notifications" in _recent_message(inbox)
        assert store.change_marker() == marker
        asyncio.run(inbox._check(MagicMock()))
        assert store.count(("unmatched",)) == 2
        review, _not_now = _banner_buttons(inbox, "notification_recent_available")
        _click(review)
        assert len(previews) == 1 and store.count(("unmatched",)) == 2
        asyncio.run(previews[0]._confirm(MagicMock()))

        assert store.count((outcome,)) == 2
        assert "notification_recent_available" not in _banners(inbox)
        assert _message(_snackbars(inbox)[-1]) == "notification_recent_applied"
        assert bool(_accept_all(inbox)) is (outcome == "ignored")


def test_a_check_evaluates_new_notifications_but_replays_no_rules(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "old", "Paid 5 EUR")
        store.save_rule("purchase", _purchase_rule())
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = (
            IncomingNotification("bank.app", "new", 100, "v1", "Bank", "Paid 7 EUR"),
        )

        asyncio.run(inbox._check(MagicMock()))

        assert [item.key for item in store.items(("pending",))] == ["new"]
        assert [item.key for item in store.items(("unmatched",))] == ["old"]
        assert "1 recent notification " in _recent_message(inbox)


def test_a_suggestion_being_edited_is_never_re_evaluated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.save_rule("purchase", _purchase_rule())
        draft: dict[str, object] = {"amount": "5"}
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Purchase", draft),
        )
        store.set_editing(store.items(("pending",))[0].id, True)
        store.save_rule("purchase", Rule("Noise", "bank.app", "ignore", body=Pattern("{x}")))
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = ()
        opened = MagicMock()
        monkeypatch.setattr(NotificationRecentPreview, "open", opened)

        asyncio.run(inbox._check(MagicMock()))
        assert "notification_recent_available" not in _banners(inbox)
        inbox._re_evaluate(MagicMock())

        opened.assert_not_called()
        (item,) = store.items(("pending",))
        assert item.draft == draft and item.stale_rule
        assert "notification_inbox_stale_rule" in _texts(_cards(inbox)[0])


@pytest.mark.parametrize("status", ["pending", "ignored"])
def test_cards_never_name_a_rule_that_no_longer_exists(tmp_path: Path, status: str) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.save_rule("purchase", _purchase_rule())
        outcome: Outcome = "ignored" if status == "ignored" else "pending"
        draft: dict[str, object] | None = {} if status == "pending" else None
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(outcome, "Purchase", draft),
        )
        inbox, _bridge, _review = _inbox(store)

        def shown() -> bool:
            inbox.render()
            return any("Purchase" in str(text) for text in _texts(inbox.content))

        assert shown()
        store.delete_rule("purchase")
        assert not shown()


def test_not_now_hides_the_notice_until_a_sample_joins_or_its_outcome_changes(
    tmp_path: Path,
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "paid", "Paid 5 EUR")
        _sample(store, "sent", "Sent 5 EUR")
        store.save_rule("purchase", _purchase_rule())
        inbox, _bridge, _review = _inbox(store)

        def shown() -> bool:
            inbox.render()
            return "notification_recent_available" in _banners(inbox)

        def hide() -> None:
            _click(_banner_buttons(inbox, "notification_recent_available")[1])

        hide()
        assert not shown()
        store.record_check(101, ("bank.app",))  # A write that changes no proposal.
        assert not shown()

        store.save_rule("transfer", Rule("Sent", "bank.app", "ignore", body=Pattern("Sent {x}")))
        assert shown()  # Another sample would change.
        hide()
        store.delete_rule("transfer")
        assert not shown()  # Samples merely leaving are no news.

        store.save_rule("purchase", _purchase_rule("Renamed"))
        assert shown()  # The same sample, a different proposal.
        assert store.count(("unmatched",)) == 2


def test_the_change_notice_belongs_to_a_configured_unprocessed_tab(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "paid", "Paid 5 EUR")
        store.save_rule("purchase", _purchase_rule())
        inbox, _bridge, _review = _inbox(store)

        inbox.busy = True
        inbox.render()
        assert all(
            button.disabled for button in _banner_buttons(inbox, "notification_recent_available")
        )
        inbox.busy = False
        inbox.tab = "processed"
        inbox.render()
        assert "notification_recent_available" not in _banners(inbox)
        inbox.tab = "unprocessed"
        store.set_mode("off")
        inbox.render()
        assert "notification_recent_available" not in _banners(inbox)


@pytest.mark.parametrize(
    "error",
    [notification_store.NotificationStoreError("clock"), sqlite3.OperationalError("locked")],
)
def test_a_failed_change_count_shows_no_notice_and_logs_no_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "paid", "Paid 5 EUR")
        store.save_rule("purchase", _purchase_rule("Private rule name"))
        monkeypatch.setattr(
            notification_inbox, "recent_outcome_changes", MagicMock(side_effect=error)
        )

        inbox, _bridge, _review = _inbox(store)

        assert _banners(inbox) == [] and inbox.failure is None
        assert _keys(inbox) == ["paid"]
        assert "Recent notification count" in caplog.text
        assert "Paid 5 EUR" not in caplog.text and "Private rule name" not in caplog.text


def test_the_change_count_is_matched_again_only_after_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _sample(store, "paid", "Paid 5 EUR")
        count = MagicMock(wraps=notification_inbox.recent_outcome_changes)
        monkeypatch.setattr(notification_inbox, "recent_outcome_changes", count)
        inbox, _bridge, _review = _inbox(store)

        inbox.render()
        inbox.render()
        assert count.call_count == 1
        store.save_rule("purchase", _purchase_rule())
        inbox.render()
        inbox.render()
        assert count.call_count == 2


def test_pending_card_is_compact_named_and_leads_with_the_signed_amount(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.save_rule("card", _purchase_rule("Card purchase"))
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", " Example Bank ", " Paid 299 "),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                rule_name="Card purchase",
                draft={
                    "kind": "expense",
                    "amount": "299.00",
                    "currency": "UAH",
                    "fee": "2.50",
                    "fee_currency": "UAH",
                    "fee_mode": "added",
                    "account": "Assets:Bank:Main",
                    "category": "Expenses:Subscriptions",
                    "payee": "Video club",
                    "description": "Monthly plan",
                },
            ),
        )
        inbox, _bridge, _review = _inbox(store)
        journal = MagicMock()
        journal.ready = True
        journal.ledger = Ledger(
            accounts=(Account("Assets:Bank:Main", "Main card", ("UAH",), date(2020, 1, 1)),),
            categories=(Category("Expenses:Subscriptions", "Підписки", date(2020, 1, 1)),),
        )
        inbox.journal = lambda: journal
        inbox.apps = lambda: (
            NotificationApp("bank.app", "Example Bank", b"\x89PNG\r\n\x1a\nimage"),
        )
        inbox.render()

        card = _cards(inbox)[0]
        assert card.border is None and card.border_radius == 12 and card.on_click is None
        controls = list(_walk(card))
        app_images = [control for control in controls if isinstance(control, ft.Image)]
        assert len(app_images) == 1 and app_images[0].width == 24
        texts = _texts(card)
        assert " Example Bank " not in texts and " Paid 299 " not in texts
        # The header already names the app, so a title repeating it is left out.
        assert texts.count("Example Bank") == 1 and "Paid 299" in texts
        amount = next(
            control
            for control in controls
            if isinstance(control, ft.Text) and control.value == "−299.00 UAH"
        )
        assert amount.size == 14 and amount.color is None
        # Names only: the ledger path would repeat what the name already says.
        assert "Main card → Підписки" in texts
        assert not any("Assets:" in value or "Expenses:" in value for value in texts)
        assert "transfer_fee: 2.50 UAH" in texts
        # The description names the operation, as its row will; the payee follows.
        assert texts.index("Monthly plan") < texts.index("Video club")
        rule_row = next(
            control
            for control in controls
            if isinstance(control, ft.Row)
            and any(
                isinstance(child, ft.Text) and child.value == "notification_inbox_rule_label"
                for child in control.controls
            )
        )
        rule_name = rule_row.controls[2]
        assert isinstance(rule_name, ft.Text) and rule_name.value == "Card purchase"
        assert rule_name.weight == ft.FontWeight.W_600
        source = next(control for control in controls if isinstance(control, ft.SelectionArea))
        assert _texts(source) == ["Paid 299"]
        assert not any(isinstance(control, ft.IconButton) for control in controls)
        assert _actions(card) == [
            ("notification_inbox_skip", "TextButton", None, False),
            ("notification_inbox_review_short", "FilledButton", ft.Icons.FACT_CHECK, False),
        ]


@pytest.mark.parametrize(
    ("kind", "shown", "route", "colored"),
    [
        ("expense", "−12.40 EUR", ("—", "→", "notification_rule_category"), False),
        ("income", "+12.40 EUR", ("notification_rule_category", "→", "—"), True),
        ("transfer", "12.40 EUR", ("— → —",), False),
        (None, "12.40 EUR", None, False),
    ],
)
def test_pending_amount_sign_colour_and_spoken_type_follow_the_kind(
    tmp_path: Path, kind: str | None, shown: str, route: tuple[str, ...] | None, colored: bool
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        draft: dict[str, object] = {"kind": kind, "amount": "12.40", "currency": "EUR"}
        _record(store, "movement", Evaluation("pending", "Rule", draft))
        inbox, _bridge, _review = _inbox(store)
        card = _cards(inbox)[0]
        amount = next(
            control
            for control in _walk(card)
            if isinstance(control, ft.Text) and control.value == shown
        )
        # Spending is never painted as an error; the sign carries the meaning.
        assert amount.color == (ft.Colors.PRIMARY if colored else None)
        # No direction arrow is drawn; a screen reader still hears the type.
        assert amount.semantics_label == (f"kind_{kind}, {shown}" if kind else None)
        arrows = {ft.Icons.NORTH_EAST, ft.Icons.SOUTH_WEST, ft.Icons.SWAP_HORIZ}
        assert not arrows & set(_icons(card))
        texts = _texts(card)
        if route is None:
            assert "→" not in texts
        else:
            assert all(value in texts for value in route)


def test_transfer_names_both_accounts_and_the_received_amount(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        draft: dict[str, object] = {
            "kind": "transfer",
            "amount": "200",
            "currency": "EUR",
            "account": "Assets:Main",
            "destination": "Assets:Savings",
            "destination_amount": "215.50",
            "fee": "0.00",
            "fee_currency": "EUR",
        }
        _record(store, "transfer", Evaluation("pending", "Savings", draft))
        inbox, _bridge, _review = _inbox(store)
        journal = MagicMock(ready=True)
        journal.ledger = Ledger(
            accounts=(
                Account("Assets:Main", "Main card", ("EUR",), date(2020, 1, 1)),
                Account("Assets:Savings", "Savings pot", ("USD",), date(2020, 1, 1)),
            )
        )
        inbox.journal = lambda: journal
        inbox.render()
        card = _cards(inbox)[0]
        texts = _texts(card)
        # An exchange leads with what arrives; what leaves ends the route line.
        assert texts.index("215.50 USD") < texts.index("Main card") < texts.index("Savings pot")
        assert texts[texts.index("Savings pot") + 1] == "−200.00 EUR"
        assert "kind_transfer" in texts
        # A zero fee is not worth a line.
        assert not any(value.startswith("transfer_fee") for value in texts)


@pytest.mark.parametrize(
    ("draft", "booked"),
    [
        ({}, None),
        ({"date": "same", "time": "same"}, None),
        ({"date": "same"}, None),
        ({"date": "2020-03-04", "time": "same"}, "03/04/2020 · same"),
        ({"date": "same", "time": "23:58:30"}, "same · 23:58:30"),
        ({"date": "2020-03-04"}, "03/04/2020"),
    ],
)
def test_booked_line_appears_only_when_the_day_or_minute_differs(
    tmp_path: Path, draft: dict[str, str], booked: str | None
) -> None:
    moment = local_moment(100)
    same = {"date": moment.date().isoformat(), "time": f"{moment:%H:%M}"}
    values: dict[str, object] = {
        key: same[key] if value == "same" else value for key, value in draft.items()
    }
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "dated", Evaluation("pending", "Rule", {"amount": "5", **values}))
        inbox, _bridge, _review = _inbox(store)
        inbox.tr = lambda key, **kwargs: f"{key}|{kwargs['date']}" if "date" in kwargs else key
        inbox.render()
        lines = [v for v in _texts(_cards(inbox)[0]) if v.startswith("notification_inbox_booked")]
        if booked is None:
            assert not lines
            assert ft.Icons.SCHEDULE not in _icons(_cards(inbox)[0])
            return
        expected = booked.replace("same · ", f"{moment:%m/%d/%Y} · ").replace(
            " · same", f" · {moment:%H:%M}"
        )
        assert lines == [f"notification_inbox_booked|{expected}"]


@pytest.mark.parametrize("errors", [[], [["category", "unknown"]]])
def test_suggestion_shows_missing_fields_inline_and_leads_to_completing_them(
    tmp_path: Path, errors: list[list[str]]
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        draft: dict[str, object] = {"amount": "5", "errors": errors}
        _record(store, "candidate", Evaluation("pending", "Rule", draft))
        inbox, _bridge, review = _inbox(store)
        card = _cards(inbox)[0]
        missing = [
            control
            for control in _walk(card)
            if isinstance(control, ft.Text)
            and "notification_rule_category" in (control.value or "")
        ]
        assert len(missing) == len(errors)
        assert all(control.color == ft.Colors.ERROR for control in missing)
        assert (ft.Icons.ERROR_OUTLINE in _icons(card)) == bool(errors)
        # The former red banner is gone: nothing but buttons and menus is tappable.
        assert not [
            control
            for control in _walk(card)
            if isinstance(control, ft.Container)
            and (control.on_click is not None or control.bgcolor == ft.Colors.ERROR_CONTAINER)
        ]
        label = "notification_inbox_complete_short" if errors else "notification_inbox_review_short"
        icon = ft.Icons.EDIT_NOTE if errors else ft.Icons.FACT_CHECK
        assert _actions(card)[-1] == (label, "FilledButton", icon, False)
        _click(_buttons(card, label)[0])
        review.assert_called_once_with(card.data)


def test_skipping_a_suggestion_asks_before_anything_is_written(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "candidate", Evaluation("pending", "Rule", {"amount": "5", "errors": []}))
        inbox, _bridge, review = _inbox(store)
        _click(_skip_buttons(_cards(inbox)[0])[0])
        discard = _shown_discard_dialog(inbox)[1]
        assert store.count(("pending",)) == 1 and not inbox.snackbar.held_ids
        _click(discard)
        assert store.count(("skipped",)) == 1
        assert _message(_snackbars(inbox)[-1]) == "notification_inbox_marked_processed"
        assert _snackbars(inbox)[-1].action is None
        review.assert_not_called()


def test_suggestion_flags_explain_what_changed_and_what_expires(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "candidate", Evaluation("pending", "Rule", {"amount": "5"}))
        inbox, _bridge, _review = _inbox(store)
        card = _cards(inbox)[0]
        assert "notification_inbox_expiring" not in _texts(card)
        inbox.now = lambda: 100 + notification_store.PENDING_AGE - notification_store.DAY
        store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern("nothing")))
        inbox.render()
        card = _cards(inbox)[0]
        texts = _texts(card)
        assert "notification_inbox_stale_rule" in texts
        assert "notification_inbox_expiring" in texts
        assert {ft.Icons.UPDATE, ft.Icons.HOURGLASS_BOTTOM} <= set(_icons(card))


@pytest.mark.parametrize("ai", [True, False])
def test_card_menu_offers_ai_only_when_it_is_available(tmp_path: Path, ai: bool) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "candidate", Evaluation("pending", "Rule", {"amount": "5"}))
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        _record(store, "unknown", Evaluation("unmatched"))
        on_ai = AsyncMock()
        inbox, _bridge, _review = _inbox(store, on_ai=on_ai if ai else None)

        def menu(key: str) -> list[str]:
            return _menu_labels(_card(inbox, key))

        drafted = ["notification_inbox_ai_short"] if ai else []
        assert menu("candidate") == drafted
        assert menu("unknown") == drafted
        assert menu("noise") == ["notification_inbox_rule", *drafted]
        buttons = [
            control
            for control in _walk(_card(inbox, "noise"))
            if isinstance(control, ft.PopupMenuButton)
        ]
        assert len(buttons) == 1 and buttons[0].icon == ft.Icons.MORE_VERT
        assert buttons[0].tooltip == "item_actions"
        # A header with nothing to offer shows no menu at all.
        assert (
            bool([c for c in _walk(_card(inbox, "candidate")) if isinstance(c, ft.PopupMenuButton)])
            == ai
        )
        if ai:
            item = _menu(_card(inbox, "unknown"))[0]
            assert _menu_entry(item)[0] == ft.Icons.AUTO_AWESOME
            asyncio.run(inbox._ai(ft.Event(name="click", control=item)))
            on_ai.assert_awaited_once_with(_card(inbox, "unknown").data)


def _every_card_state(store: NotificationStore) -> None:
    """One notification for each row of the design's card state table that keeps its text."""
    suggestion = Evaluation(
        "pending", "Purchase", draft={"amount": "5", "errors": []}, journal_id="a" * 64
    )
    store.save_rule("declined", _purchase_rule("Declined"))
    _record(store, "saving", suggestion, now=100)
    _record(store, "suggested", suggestion, now=100)
    _record(store, "declined", Evaluation("ignored", "Declined"), now=100)
    _record(store, "other", Evaluation("unmatched"), now=100)
    _record_uncertain(store, "maybe", now=101)
    saving = next(item for item in store.items(("pending",)) if item.key == "saving")
    store.begin_import(saving.id, journal_id="a" * 64)


def test_each_card_state_offers_exactly_its_own_actions(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _every_card_state(store)
        rules, recover, apply_rules = MagicMock(), MagicMock(), MagicMock()
        inbox, _bridge, review = _inbox(store, on_ai=AsyncMock(), on_ai_settings=AsyncMock())
        inbox.on_rules, inbox.on_recovery = rules, recover
        inbox.on_apply_rules = apply_rules
        skip = ("notification_inbox_skip", "TextButton", None, False)
        create = ("notification_inbox_rule", "FilledTonalButton", ft.Icons.POST_ADD, False)
        ai = "notification_inbox_ai_short"
        apply = (
            "notification_inbox_apply_rules",
            "FilledTonalButton",
            ft.Icons.PLAYLIST_ADD_CHECK,
            False,
        )
        expected = {
            "saving": (
                [("notification_inbox_recover_short", "FilledButton", ft.Icons.HISTORY, False)],
                [],
            ),
            "suggested": (
                [
                    skip,
                    ("notification_inbox_review_short", "FilledButton", ft.Icons.FACT_CHECK, False),
                ],
                [ai],
            ),
            "declined": (
                [("notification_inbox_accept", "FilledTonalButton", ft.Icons.DONE, False)],
                ["notification_inbox_rule", ai],
            ),
            "other": ([skip, create], [ai]),
            "maybe": ([skip, apply], ["notification_inbox_rule", ai]),
        }
        assert sorted(card.data.key for card in _cards(inbox)) == sorted(expected)
        for key, (actions, menu) in expected.items():
            card = _card(inbox, key)
            assert _actions(card) == actions, key
            assert _menu_labels(card) == menu, key
            assert card.on_click is None, key
            # Only the saving card is outlined as something that went wrong.
            assert card.border == (
                ft.Border.all(2, ft.Colors.ERROR) if key == "saving" else None
            ), key
            assert card.bgcolor == ft.Colors.SURFACE_CONTAINER_LOW
        assert "notification_inbox_status_saving" in _texts(_card(inbox, "saving"))
        assert ft.Icons.SYNC_PROBLEM in _icons(_card(inbox, "saving"))
        assert "notification_inbox_reposted_skipped" in _texts(_card(inbox, "maybe"))
        assert "notification_inbox_changed_source" not in _texts(_card(inbox, "maybe"))
        declined = _card(inbox, "declined")
        assert "Declined" in _texts(declined)
        assert "notification_inbox_rule_label" not in _texts(declined)
        assert ft.Icons.VISIBILITY_OFF_OUTLINED in _icons(declined)

        def lines(key: str) -> int | None:
            area = next(c for c in _walk(_card(inbox, key)) if isinstance(c, ft.SelectionArea))
            return next(
                c for c in _walk(area) if isinstance(c, ft.Text) and c.value == key
            ).max_lines

        assert [lines(key) for key in ("suggested", "declined", "other")] == [2, 2, 4]
        _click(_buttons(_card(inbox, "saving"), "notification_inbox_recover_short")[0])
        recover.assert_called_once_with(_card(inbox, "saving").data)
        _click(_buttons(_card(inbox, "other"), "notification_inbox_rule")[0])
        _click(_menu(_card(inbox, "declined"))[0])
        _click(_menu(_card(inbox, "maybe"))[0])
        assert [call.args[0].key for call in rules.call_args_list] == ["other", "declined", "maybe"]
        _click(_buttons(_card(inbox, "maybe"), "notification_inbox_apply_rules")[0])
        apply_rules.assert_called_once_with(_card(inbox, "maybe").data)
        review.assert_not_called()
        inbox.ai_ready = lambda: False
        inbox.render()
        for key, (_, menu) in expected.items():
            assert _menu_labels(_card(inbox, key)) == [
                "notification_rule_ai_setup_title" if label == ai else label for label in menu
            ]


def test_unselected_app_and_missing_text_leave_only_skipping(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "declined", Evaluation("ignored", "Declined"))
        inbox, _bridge, _review = _inbox(store, on_ai=AsyncMock())
        item = store.items(("ignored",))[0]
        context = CardContext({}, frozenset(), None)
        # Deselecting an app erases its text, so these states are built by hand.
        unselected = inbox.cards.card(item, context)
        assert _actions(unselected) == [
            ("notification_inbox_skip", "TextButton", None, False),
            ("notification_inbox_rule", "FilledTonalButton", ft.Icons.POST_ADD, True),
        ]
        assert "notification_inbox_not_selected" in _texts(unselected)
        textless = inbox.cards.card(
            replace(item, title=None, body=None), CardContext({}, frozenset({"bank.app"}), None)
        )
        assert _actions(textless) == [("notification_inbox_skip", "TextButton", None, False)]
        assert "notification_inbox_body_unavailable" in _texts(textless)
        for card in (unselected, textless):
            assert not _menu(card)
            assert ft.Icons.INFO_OUTLINE in _icons(card)
        titled = inbox.cards.card(
            replace(item, body=None), CardContext({}, frozenset({"bank.app"}), None)
        )
        assert "notification_inbox_body_unavailable" in _texts(titled)
        assert _actions(titled)[0][0] == "notification_inbox_accept"


@pytest.mark.parametrize(
    ("status", "icon", "menu"),
    [
        # Without a recorded transaction the import undo is shown but disabled.
        ("imported", ft.Icons.TASK_ALT, [("undo_import", True), ("delete", False)]),
        ("skipped", ft.Icons.REMOVE_DONE, [("undo", False), ("delete", False)]),
        ("expired", ft.Icons.HOURGLASS_DISABLED, [("delete", False)]),
        ("cleared", ft.Icons.DELETE_SWEEP_OUTLINED, [("delete", False)]),
    ],
)
def test_processed_row_offers_its_actions_on_tap(
    tmp_path: Path, status: str, icon: ft.IconData, menu: list[tuple[str, bool]]
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "done", Evaluation("ignored", "Declined"))
        inbox, _bridge, _review = _inbox(store)
        item = replace(store.items(("ignored",))[0], status=status, title=None, body=None)
        header, row = inbox.cards.processed_rows((item,), CardContext({}, frozenset(), None))
        assert isinstance(header, ft.Container) and isinstance(row, ft.Container)
        target = next(c for c in _walk(row) if isinstance(c, ft.Container) and c.on_click)
        assert target.ink and target.clip_behavior == ft.ClipBehavior.HARD_EDGE
        context = next(c for c in _walk(row) if isinstance(c, ft.ContextMenu))
        offered = []
        for entry in cast(list[ft.PopupMenuItem], context.items):
            texts = _texts(cast(ft.Control, entry.content))
            offered.append((texts[0].removeprefix("notification_processed_"), entry.disabled))
        assert offered == menu
        mark = next(c for c in _walk(row) if isinstance(c, ft.Icon) and c.icon == icon)
        assert mark.semantics_label == f"notification_inbox_status_{status}"
        assert f"notification_inbox_status_{status} · Declined" in _texts(row)
        assert "bank.app" in _texts(row) and f"{local_moment(100):%H:%M}" in _texts(row)
        assert row.border == ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT))


def test_processed_rows_are_grouped_by_the_notification_day(tmp_path: Path) -> None:
    day = notification_store.DAY
    now = 40 * day + 12 * 3600
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "done", Evaluation("ignored", "Declined"))
        inbox, _bridge, _review = _inbox(store)
        inbox.now = lambda: now
        item = replace(store.items(("ignored",))[0], status="skipped", rule_name=None)
        posted = (now - 5 * day, now, now - day, now - 60)
        items = tuple(replace(item, id=index, posted=value) for index, value in enumerate(posted))
        rows = inbox.cards.processed_rows(items, CardContext({}, frozenset(), None))
        labels = [
            _texts(row)[0]
            for row in rows
            if isinstance(row, ft.Container) and isinstance(row.data, tuple)
        ]
        older = local_moment(now - 5 * day).date()
        assert labels == [
            "notification_inbox_today",
            "notification_inbox_yesterday",
            f"{older:%m/%d/%Y}",
        ]
        ids = [
            row.data.id
            for row in rows
            if isinstance(row, ft.Container) and isinstance(row.data, QueueItem)
        ]
        assert ids == [1, 3, 2, 0]
        assert "notification_inbox_status_skipped" in _texts(cast(ft.Control, rows[1]))


def test_inbox_card_drops_blank_lines_from_notification_text(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification(
                "bank.app",
                "key",
                100,
                "v1",
                "Example Bank online\n\nPurchase done",
                "Reference 729\n\nSum 299 EUR\n",
            ),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        inbox, _bridge, _review = _inbox(store)

        texts = _texts(_cards(inbox)[0])
        assert "Example Bank online\nPurchase done" in texts
        assert "Reference 729\nSum 299 EUR" in texts
        assert all("\n\n" not in value for value in texts if isinstance(value, str))
    finally:
        store.close()


def test_inbox_card_source_text_reserves_no_empty_lines_and_stays_selectable(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        inbox, _bridge, _review = _inbox(store)

        area = next(
            control for control in _walk(_cards(inbox)[0]) if isinstance(control, ft.SelectionArea)
        )
        texts = [control for control in _walk(area) if isinstance(control, ft.Text)]

        assert [(text.value, text.max_lines) for text in texts] == [("Bank", 1), ("Paid", 4)]
        # Flet's selectable text always occupies max_lines, drawing empty lines in the card.
        assert not any(text.selectable for text in texts)


def test_inbox_has_operations_back_action(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        inbox, _bridge, _review = _inbox(store)
        operations = MagicMock()
        inbox.on_operations = operations
        _click(inbox.operations)
        operations.assert_called_once_with()
        assert inbox.operations.icon == ft.Icons.ARROW_BACK
        assert inbox.operations.tooltip == "nav_transactions"
    finally:
        store.close()


def test_pending_duplicate_row_opens_sheet_before_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", " Paid "),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Card purchase",
                {
                    "amount": "299.00",
                    "currency": "UAH",
                    "account": "Assets:Bank:UAH",
                    "date": "2026-11-28",
                    "time": "23:52",
                },
            ),
        )
        transaction = Transaction(
            "journal-entry",
            date(2026, 11, 28),
            "2026-11-28T00:00:00",
            "YouTube",
            "Subscription",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=False,
        )
        journal = MagicMock()
        journal.ready = True
        journal.ledger = Ledger(
            accounts=(Account("Assets:Bank:UAH", "Main account", ("UAH",), date(2020, 1, 1)),),
            transactions=(transaction,),
        )
        inbox, _bridge, _review = _inbox(store)
        inbox.journal = lambda: journal
        inbox.render()
        card = _cards(inbox)[0]
        content = list(_walk(card))
        duplicate_rows = [
            control
            for control in content
            if isinstance(control, ft.Container) and isinstance(control.data, tuple)
        ]
        assert len(duplicate_rows) == 1
        opened = MagicMock()
        monkeypatch.setattr(
            notification_inbox.NotificationDuplicateSheet,
            "open",
            opened,
        )
        row = duplicate_rows[0]
        assert row.ink and row.clip_behavior == ft.ClipBehavior.ANTI_ALIAS
        assert ft.Icons.CONTENT_COPY in _icons(row) and ft.Icons.CHEVRON_RIGHT in _icons(row)
        _click(_buttons(card, "notification_inbox_review_short")[0])
        opened.assert_called_once()
        _click(_skip_buttons(card)[0])
        assert opened.call_count == 2
        _review.assert_not_called()
        cast(MagicMock, inbox.page).show_dialog.assert_not_called()
        assert store.count(("pending",)) == 1
    finally:
        store.close()


def test_duplicate_sheet_reports_the_choice(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                draft={"amount": "299.00", "currency": "UAH"},
            ),
        )
        item = store.items(("pending",))[0]
        transaction = Transaction(
            "journal-entry",
            date(2026, 11, 28),
            "2026-11-28T00:00:00",
            "YouTube",
            "",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=False,
        )
        another = Transaction(
            "other-entry",
            date(2026, 11, 28),
            "2026-11-28T23:52:00",
            "YouTube Premium",
            "Subscription renewal",
            (
                Posting("Assets:Bank:UAH", Decimal("-299"), "UAH"),
                Posting("Expenses:Subscriptions", Decimal("299"), "UAH"),
            ),
            "expense",
            has_time=True,
        )
        ledger = Ledger(
            accounts=(Account("Assets:Bank:UAH", "Main account", ("UAH",), date(2020, 1, 1)),),
            transactions=(transaction, another),
        )
        matches = notification_inbox.notification_duplicates(
            ledger,
            {"date": "2026-11-28", "amount": "299", "currency": "UAH"},
        )
        page = MagicMock(spec=ft.Page)
        reviewed = MagicMock()
        entered = MagicMock()
        sheet = NotificationDuplicateSheet(
            page,
            lambda key, **values: key,
            item,
            matches,
            {"Assets:Bank:UAH": "Main account"},
            language=lambda: "uk",
            on_review=reviewed,
            on_entered=entered,
        )
        # Marking as entered must say the Android notification is not touched.
        assert "notification_duplicate_source_stays" in [
            control.value for control in _walk(sheet.sheet.content) if isinstance(control, ft.Text)
        ]
        single = NotificationDuplicateSheet(
            page,
            lambda key, **values: key,
            item,
            matches[:1],
            {"Assets:Bank:UAH": "Main account"},
            language=lambda: "uk",
            on_review=reviewed,
            on_entered=entered,
        )
        assert (
            len(
                [
                    control
                    for control in _walk(single.sheet.content)
                    if isinstance(control, ft.Container)
                    and control.bgcolor == ft.Colors.SURFACE_CONTAINER
                    and isinstance(control.content, ft.Column)
                ]
            )
            == 1
        )
        text = [
            control.value for control in _walk(sheet.sheet.content) if isinstance(control, ft.Text)
        ]
        assert any("notification_duplicate_no_time" in (value or "") for value in text)
        candidate_cards = [
            control
            for control in _walk(sheet.sheet.content)
            if isinstance(control, ft.Container)
            and control.bgcolor == ft.Colors.SURFACE_CONTAINER
            and isinstance(control.content, ft.Column)
        ]
        assert len(candidate_cards) == 2
        titles = [
            next(control.value for control in _walk(card) if isinstance(control, ft.Text))
            for card in candidate_cards
        ]
        # The heading an operation row uses: description first, payee only as a fallback.
        assert titles == ["YouTube", "Subscription renewal"]
        _click(_buttons(sheet.sheet.content, "notification_duplicate_mark_entered")[0])
        entered.assert_called_once_with(item)
        page.pop_dialog.assert_called_once()
        # A second tap while the sheet is leaving does nothing.
        _click(_buttons(sheet.sheet.content, "notification_duplicate_import_separate")[0])
        reviewed.assert_not_called()
        page.pop_dialog.assert_called_once()

        _click(_buttons(single.sheet.content, "notification_duplicate_import_separate")[0])
        reviewed.assert_called_once_with(item)
    finally:
        store.close()


def test_duplicate_sheet_dates_other_days_and_names_transfers(tmp_path: Path) -> None:
    transfer = Transaction(
        "transfer",
        date(2026, 11, 27),
        "2026-11-27T00:00:00",
        "",
        "",
        (
            Posting("Assets:Cash", Decimal("-5"), "EUR"),
            Posting("Assets:Savings", Decimal("5"), "EUR"),
        ),
        "transfer",
    )
    ledger = Ledger(
        accounts=(
            Account("Assets:Cash", "Cash", ("EUR",), date(2020, 1, 1)),
            Account("Assets:Savings", "Savings", ("EUR",), date(2020, 1, 1)),
        ),
        transactions=(
            transfer,
            replace(transfer, id="later", date=date(2026, 11, 29)),
        ),
    )
    # Through the card and its Review button, as the inbox finds the matches.
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _, sheet, _ = _duplicate_sheet_inbox(
            store,
            draft={"date": "2026-11-28", "amount": "5", "currency": "EUR"},
            ledger=ledger,
        )
    text = [
        control.value or ""
        for control in _walk(sheet.sheet.content)
        if isinstance(control, ft.Text)
    ]

    assert text.count("kind_transfer") == 2
    assert sum("Cash → " in value and "Savings" in value for value in text) == 2
    assert "11/27/2026 · notification_duplicate_no_time" in text
    assert "11/29/2026 · notification_duplicate_no_time" in text
    assert "notification_duplicate_amount · notification_duplicate_day_earlier" in text
    assert "notification_duplicate_amount · notification_duplicate_day_later" in text


_EXAMPLE_LEDGER = Ledger(
    accounts=(Account("Assets:Example", "Example", ("EUR",), date(2020, 1, 1)),),
    transactions=(
        Transaction(
            "entry",
            date(2026, 1, 1),
            "2026-01-01T10:00:00",
            "Example Store",
            "",
            (
                Posting("Assets:Example", Decimal("-100"), "EUR"),
                Posting("Expenses:Example", Decimal("100"), "EUR"),
            ),
            "expense",
        ),
    ),
)


def _duplicate_sheet_inbox(
    store: NotificationStore,
    *,
    draft: dict[str, object] | None = None,
    ledger: Ledger = _EXAMPLE_LEDGER,
) -> tuple[NotificationInbox, NotificationDuplicateSheet, MagicMock]:
    """An inbox with one suggestion and the sheet its Review button opens."""
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation(
            "pending", draft=draft or {"date": "2026-01-01", "amount": "100", "currency": "EUR"}
        ),
    )
    journal = MagicMock()
    journal.ready = True
    journal.ledger = ledger
    inbox, _bridge, review = _inbox(store)
    inbox.journal = lambda: journal
    inbox.render()
    _click(_buttons(_cards(inbox)[0], "notification_inbox_review_short")[0])
    show = cast(MagicMock, inbox.page).show_dialog
    show.assert_called_once()
    bottom_sheet = show.call_args.args[0]
    sheet = cast(Any, _buttons(bottom_sheet.content, "crud_cancel")[0].on_click).__self__
    return inbox, sheet, review


def _real_page_inbox(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> tuple[NotificationInbox, Session, MagicMock, list[ft.BaseControl]]:
    """The suggestion of ``_duplicate_sheet_inbox`` on a Flet page that runs its own dialog
    stack, so closing and dismissal go through Flet rather than a mock.

    Snackbars stay on the first page's overlay, which is returned last.
    """
    inbox, sheet, review = _duplicate_sheet_inbox(store)
    sheet._close()
    overlay = inbox.page.overlay
    connection = MagicMock()
    encode = configure_encode_object_for_msgpack(ft.BaseControl)
    connection.send_message.side_effect = lambda message: msgpack.packb(message, default=encode)
    session = Session(connection)
    session.page.platform = ft.PagePlatform.ANDROID
    msgpack.packb(session.get_page_patch(), default=encode)
    session.connection.loop = asyncio.get_running_loop()
    monkeypatch.setattr(inbox, "page", session.page)
    inbox.render()
    return inbox, session, review, overlay


def _sheets(page: ft.Page) -> list[ft.BottomSheet]:
    return [dialog for dialog in page._dialogs.controls if isinstance(dialog, ft.BottomSheet)]


def _bar_messages(overlay: list[ft.BaseControl]) -> list[str]:
    return [_message(control) for control in overlay if isinstance(control, ft.SnackBar)]


@pytest.mark.parametrize("route", ["cancel", "back", "swipe"])
def test_leaving_the_duplicate_sheet_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    async def scenario() -> None:
        with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
            inbox, session, review, overlay = _real_page_inbox(store, monkeypatch)
            before = store.items(("pending",), with_content=True)
            _click(_buttons(_cards(inbox)[0], "notification_inbox_review_short")[0])
            (sheet,) = _sheets(session.page)
            assert sheet.open

            if route == "cancel":
                _click(_buttons(sheet.content, "crud_cancel")[0])
            elif route == "back":
                monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
                root = MagicMock(spec=ft.View)
                await FinanceView()._system_back(MagicMock(control=root))
                root.confirm_pop.assert_awaited_once_with(False)
            # Flutter reports the sheet gone; a swipe or an outside tap reports only this.
            sheet.open = False
            await session.dispatch_event(sheet._i, "dismiss", None)

            assert _sheets(session.page) == []
            inbox.leave()
            assert store.items(("pending",), with_content=True) == before
            assert _bar_messages(overlay) == []
            review.assert_not_called()
            # The card still offers the choice.
            _click(_buttons(_cards(inbox)[0], "notification_inbox_review_short")[0])
            assert [sheet.open for sheet in _sheets(session.page)] == [True]

    asyncio.run(scenario())


def test_a_second_tap_does_not_stack_another_duplicate_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
            inbox, session, review, overlay = _real_page_inbox(store, monkeypatch)
            card = _cards(inbox)[0]
            _click(_buttons(card, "notification_inbox_review_short")[0])
            # Both taps arrive before the first sheet is drawn.
            _click(_buttons(card, "notification_inbox_review_short")[0])
            _click(next(row for row in _walk(card) if isinstance(row.data, tuple)))

            (sheet,) = _sheets(session.page)
            _click(_buttons(sheet.content, "notification_duplicate_mark_entered")[0])
            _click(_buttons(sheet.content, "notification_duplicate_import_separate")[0])

            assert _bar_messages(overlay) == ["notification_inbox_entered"]
            review.assert_not_called()

    asyncio.run(scenario())


def test_duplicate_sheet_scrolls_only_the_matches(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        _, sheet, _ = _duplicate_sheet_inbox(store)
    columns = [control for control in _walk(sheet.sheet.content) if isinstance(control, ft.Column)]
    (matches,) = [column for column in columns if column.scroll is not None]
    outer = next(column for column in columns if matches in column.controls)

    # A short list leaves the sheet short; a long one scrolls under fixed actions.
    assert outer.tight and matches.expand and matches.expand_loose
    actions = [
        button
        for key in (
            "notification_duplicate_mark_entered",
            "notification_duplicate_import_separate",
            "crud_cancel",
        )
        for button in _buttons(sheet.sheet.content, key)
    ]
    assert len(actions) == 3
    assert not any(button in list(_walk(matches)) for button in actions)


def test_skip_on_a_possible_duplicate_offers_skip_with_confirmation(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        inbox, from_review, _ = _duplicate_sheet_inbox(store)
        assert _skip_buttons(from_review.sheet.content) == []
        from_review._close()

        _click(_skip_buttons(_cards(inbox)[0])[0])
        sheet = cast(MagicMock, inbox.page).show_dialog.call_args.args[0]
        assert isinstance(sheet, ft.BottomSheet)
        before = store.items(("pending",), with_content=True)

        _click(_skip_buttons(sheet.content)[0])

        # Nothing is erased until the usual confirmation.
        assert store.items(("pending",), with_content=True) == before
        _dialog, discard = _shown_discard_dialog(inbox)
        _click(discard)
        (item,) = store.items(("skipped",))
        assert item.decision == "skipped"


@pytest.mark.parametrize("undone", [True, False], ids=["undo", "expire"])
def test_marking_as_entered_waits_behind_undo(tmp_path: Path, undone: bool) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        inbox, sheet, review = _duplicate_sheet_inbox(store)
        before = store.items(("pending",), with_content=True)

        _click(_buttons(sheet.sheet.content, "notification_duplicate_mark_entered")[0])

        bar = _snackbars(inbox)[-1]
        assert _message(bar) == "notification_inbox_entered"
        assert bar.action == "notification_inbox_undo"
        assert _cards(inbox) == []
        assert store.items(("pending",), with_content=True) == before
        if undone:
            _undo(bar)
        _dismiss(bar)

        if undone:
            assert store.items(("pending",), with_content=True) == before
            assert len(_cards(inbox)) == 1
        else:
            (item,) = store.items(("skipped",))
            assert (item.decision, item.body, item.draft) == ("entered", None, None)
        review.assert_not_called()


def test_inbox_reports_access_failure_and_stale_skip(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule(
            "purchase",
            Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid {amount} EUR")),
        )
        inbox, bridge, _review = _inbox(store)
        asyncio.run(inbox._check(MagicMock()))
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key", 100, "v2", "Bank", "Paid 6 EUR"),
        )
        asyncio.run(inbox._check(MagicMock()))
        inbox._discard(event.control.data)
        assert inbox.pending_count() == 1
        assert _banners(inbox) == ["notification_inbox_changed"]
        bridge.active.side_effect = NotificationBridgeError("access_required")
        asyncio.run(inbox._check(MagicMock()))
        assert _banners(inbox) == ["notification_inbox_access_error"]
        assert store.last_checked() == 101
    finally:
        store.close()


def test_caught_notification_can_be_marked_processed(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Purchase",
                draft={"amount": "5", "errors": []},
            ),
        )
        inbox, _bridge, review = _inbox(store)

        _click(_skip_buttons(inbox.content)[0])

        assert store.count(("pending",)) == 1
        dialog, discard = _shown_discard_dialog(inbox)
        texts = _dialog_texts(dialog)
        assert "notification_discard_ready" in texts
        assert "notification_discard_incomplete" not in texts
        assert "notification_discard_erase" in texts
        submit = dialog.actions[-1]
        assert isinstance(submit, ft.TextButton)
        assert submit.content == "notification_inbox_review"

        _click(discard)

        assert store.count(("pending",)) == 0
        assert store.count(("skipped",)) == 1
        assert _message(_snackbars(inbox)[-1]) == "notification_inbox_marked_processed"
        review.assert_not_called()


def _incomplete_suggestion(store: NotificationStore, version: str = "v1") -> None:
    store.intake(
        IncomingNotification("bank.app", "key", 100, version, "Bank", f"Paid 5 EUR {version}"),
        now=101,
        source="manual",
        evaluate=lambda _: Evaluation(
            "pending",
            "Purchase",
            {"amount": "5.00", "currency": "EUR", "errors": [("category", "Required for import.")]},
        ),
    )


@pytest.mark.parametrize("choice", ["cancel", "review", "discard"])
def test_marking_incomplete_suggestion_processed_asks_first(tmp_path: Path, choice: str) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _incomplete_suggestion(store)
        inbox, _bridge, review = _inbox(store)
        inbox.tr = lambda key, **values: f"{key} {values}" if values else key
        inbox.render()
        page = cast(MagicMock, inbox.page)

        _click(_skip_buttons(inbox.content)[0])

        assert store.count(("pending",)) == 1
        dialog, discard = _shown_discard_dialog(inbox)
        assert dialog.modal
        texts = _dialog_texts(dialog)
        assert "notification_discard_incomplete" in texts
        assert "• notification_rule_category: notification_rule_error_required" in texts
        assert "notification_discard_amount {'amount': '5.00 EUR'}" in texts
        cancel, submit = dialog.actions
        assert isinstance(cancel, ft.TextButton) and isinstance(submit, ft.TextButton)
        assert submit.content == "notification_inbox_complete"

        _click({"cancel": cancel, "review": submit, "discard": discard}[choice])

        page.pop_dialog.assert_called_once_with()
        assert store.count(("skipped",)) == (1 if choice == "discard" else 0)
        assert store.count(("pending",)) == (0 if choice == "discard" else 1)
        assert review.call_count == (1 if choice == "review" else 0)

        # A second event for the closed dialog, such as a doubled Enter, does nothing.
        _click(discard)
        _click(submit)

        page.pop_dialog.assert_called_once_with()
        assert store.count(("skipped",)) == (1 if choice == "discard" else 0)
        assert review.call_count == (1 if choice == "review" else 0)


def test_confirming_a_changed_suggestion_keeps_it(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        _incomplete_suggestion(store)
        inbox, _bridge, _review = _inbox(store)
        _click(_skip_buttons(inbox.content)[0])
        _dialog, discard = _shown_discard_dialog(inbox)
        _incomplete_suggestion(store, "v2")

        _click(discard)

        assert store.count(("pending",)) == 1
        assert store.count(("skipped",)) == 0
        assert _banners(inbox) == ["notification_inbox_changed"]


def test_unprocessed_tab_lists_suggestions_above_newer_samples(tmp_path: Path) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        suggestion = Evaluation("pending", "Purchase", draft={"amount": "5"})
        for key, now, evaluation in (
            ("done", 101, Evaluation("unmatched")),
            ("older suggestion", 102, suggestion),
            ("newer suggestion", 103, suggestion),
            ("older sample", 104, Evaluation("unmatched")),
            ("newer sample", 105, Evaluation("ignored", "Declined")),
        ):
            store.intake(
                IncomingNotification("bank.app", key, 100, "v1", "Bank", key),
                now=now,
                source="manual",
                evaluate=lambda _, result=evaluation: result,
            )
        store.skip(next(item for item in store.items(("unmatched",)) if item.key == "done").id)
        inbox, _bridge, _review = _inbox(store)

        def bodies() -> list[str]:
            keys = {"done", "older suggestion", "newer suggestion", "older sample", "newer sample"}
            return [
                control.value
                for card in inbox.content.controls
                for control in _walk(card)
                if isinstance(control, ft.Text) and control.value in keys
            ]

        assert bodies() == ["newer suggestion", "older suggestion", "newer sample", "older sample"]
        assert _tab(inbox, "unprocessed") == ("notification_inbox_tab_unprocessed", "4")
        assert _tab(inbox, "processed") == ("notification_inbox_tab_processed", "1")
        assert inbox.pending_count() == 2

        inbox._select_tab(MagicMock(control=MagicMock(selected_index=1)))

        assert inbox.tab == "processed"
        assert [card.data.key for card in _cards(inbox)] == ["done"]


def _empty(inbox: NotificationInbox) -> tuple[ft.IconData, list[str], ft.Button | None]:
    """The only control of an empty tab: its icon, title and line, and its next step."""
    (control,) = inbox.content.controls
    assert isinstance(control, ft.Container) and _tagged(control, "empty")
    assert control.on_click is None
    icon = next(child for child in _walk(control) if isinstance(child, ft.Icon))
    assert icon.size == 48
    buttons = [child for child in _walk(control) if isinstance(child, ft.Button)]
    assert len(buttons) <= 1
    return cast(ft.IconData, icon.icon), _texts(control), buttons[0] if buttons else None


@pytest.mark.parametrize(
    ("mode", "apps", "icon", "texts", "button"),
    [
        (
            "manual",
            True,
            ft.Icons.DONE_ALL,
            ["notification_inbox_caught_up", "notification_inbox_empty_unprocessed"],
            ("notification_inbox_check", "FilledTonalButton", ft.Icons.REFRESH),
        ),
        (
            "background",
            True,
            ft.Icons.NOTIFICATIONS_ACTIVE,
            ["notification_inbox_caught_up", "notification_inbox_waiting"],
            None,
        ),
        (
            "off",
            True,
            ft.Icons.NOTIFICATIONS_OFF,
            ["notification_inbox_setup_title", "notification_inbox_setup"],
            ("notification_inbox_settings", "FilledButton", ft.Icons.TUNE),
        ),
        (
            "manual",
            False,
            ft.Icons.NOTIFICATIONS_OFF,
            ["notification_inbox_setup_title", "notification_inbox_setup"],
            ("notification_inbox_settings", "FilledButton", ft.Icons.TUNE),
        ),
    ],
)
def test_empty_tabs_explain_themselves_and_offer_the_next_step(
    tmp_path: Path,
    mode: notification_store.Mode,
    apps: bool,
    icon: ft.IconData,
    texts: list[str],
    button: tuple[str, str, ft.IconData] | None,
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode(mode)
        if apps:
            store.set_app_selected("bank.app", True)
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = ()
        settings = MagicMock()
        inbox.on_settings = settings

        shown, lines, action = _empty(inbox)

        assert (shown, lines) == (icon, texts)
        if button is None:
            assert action is None
        else:
            assert action is not None and not action.disabled
            assert (action.content, type(action).__name__, action.icon) == button
            if button[0] == "notification_inbox_check":
                assert action.on_click == inbox._check
            else:
                _click(action)
                settings.assert_called_once_with()
        inbox.tab = "processed"
        inbox.focus_available()
        inbox.render()
        assert inbox.tab == "processed"
        assert _empty(inbox) == (
            ft.Icons.HISTORY,
            ["notification_inbox_processed_title", "notification_inbox_empty_processed"],
            None,
        )


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_manual_check_shows_progress_until_it_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "unknown", Evaluation("unmatched"))
        inbox, bridge, _review = _inbox(store)
        assert not inbox.progress.visible and not inbox.spinner.visible
        seen: list[str] = []

        def progressing(moment: str) -> None:
            assert inbox.progress.visible and inbox.progress.value is None
            assert inbox.spinner.visible and not inbox.check.visible
            assert inbox.subtitle.value == "notification_inbox_checking"
            # Cards stay usable while the device is read.
            assert not _skip_buttons(_cards(inbox)[0])[0].disabled
            assert not _snackbars(inbox)
            seen.append(moment)

        async def visible(selected: object) -> tuple[IncomingNotification, ...]:
            progressing("reading")
            if outcome == "failure":
                raise NotificationBridgeError("access_required")
            return ()

        waits: list[float] = []

        async def wait(seconds: float) -> None:
            progressing("lingering")
            waits.append(seconds)

        bridge.active.side_effect = visible
        monkeypatch.setattr(notification_inbox.asyncio, "sleep", wait)
        inbox.minimum_check_seconds = 30

        asyncio.run(inbox._check(MagicMock()))

        # Progress outlasts a check that would otherwise only flicker.
        assert seen == ["reading", "lingering"]
        assert len(waits) == 1 and 29 < waits[0] <= 30
        assert not inbox.progress.visible and not inbox.spinner.visible and inbox.check.visible
        assert bool(_snackbars(inbox)) == (outcome == "success")


def test_progress_has_a_visible_minimum_duration_by_default() -> None:
    parameters = inspect.signature(NotificationInbox).parameters
    assert parameters["minimum_check_seconds"].default == notification_inbox.MINIMUM_CHECK_SECONDS
    assert notification_inbox.MINIMUM_CHECK_SECONDS >= 0.5


def test_mark_processed_reports_storage_failure_without_removing_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        inbox, _bridge, _review = _inbox(store)
        event = MagicMock()
        event.control.data = store.items(("pending",))[0]
        monkeypatch.setattr(
            store, "skip", MagicMock(side_effect=sqlite3.OperationalError("storage unavailable"))
        )
        inbox._discard(event.control.data)
        assert _banners(inbox) == ["notification_inbox_storage_error"]
        assert len(_cards(inbox)) == 1
        assert store.count(("pending",)) == 1
    finally:
        store.close()


def test_expiry_notice_can_be_acknowledged_without_clearing_new_expiries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "first", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        store.prune(101 + 30 * notification_store.DAY)
        inbox, _bridge, _review = _inbox(store)
        button = _banner_buttons(inbox, "notification_inbox_expired")[0]
        assert button.data == 1
        event = MagicMock()
        event.control = button
        store.intake(
            IncomingNotification(
                "bank.app", "second", 101 + 30 * notification_store.DAY, "v1", "Bank", "Paid"
            ),
            now=101 + 30 * notification_store.DAY,
            source="manual",
            evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
        )
        store.prune(101 + 60 * notification_store.DAY)
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 2
        assert _banners(inbox) == [
            "notification_inbox_expired_changed",
            "notification_inbox_expired",
        ]
        button = _banner_buttons(inbox, "notification_inbox_expired")[0]
        assert button.data == 2
        event.control = button
        monkeypatch.setattr(
            store,
            "acknowledge_expired",
            MagicMock(side_effect=sqlite3.OperationalError("storage unavailable")),
        )
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 2
        assert "notification_inbox_storage_error" in _banners(inbox)
        monkeypatch.undo()
        inbox._acknowledge_expired(event)
        assert store.expired_count() == 0
        assert _banners(inbox) == []
    finally:
        store.close()


def test_inbox_shows_notification_time_mapped_fields_and_validation_errors(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.save_rule("purchase", _purchase_rule())
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", None, "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation(
                "pending",
                "Purchase",
                {
                    "amount": "5",
                    "currency": "EUR",
                    "errors": [("account", "Required for import.")],
                },
            ),
        )
        inbox, _bridge, _review = _inbox(store)
        inbox.tr = lambda key, **values: f"{key} {values}" if values else key
        inbox.render()
        text = _texts(_cards(inbox)[0])
        assert "notification_inbox_rule_label" in text
        assert "Purchase" in text
        assert f"{local_moment(100):%H:%M}" in text
        assert "notification_inbox_title_unavailable" not in text
        assert "Paid 5 EUR" in text and "5.00 EUR" in text
        assert any("notification_rule_error_required" in value for value in text)
        store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern("Paid")))
        inbox.render()
        assert "notification_inbox_stale_rule" in _texts(_cards(inbox)[0])
    finally:
        store.close()


def test_recent_re_evaluation_requires_preview_and_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "recent", 100, "v1", "Bank", "Paid 5 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.intake(
            IncomingNotification("bank.app", "pending", 100, "v1", "Bank", "Paid 6 EUR"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Old", {"amount": "6"}),
        )
        store.save_rule(
            "purchase",
            Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid {amount} EUR")),
        )
        inbox, bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        assert len(opened) == 1
        assert len(opened[0].previews) == 1
        assert "Purchase" in _texts(opened[0].form)
        assert [
            control.data for control in _walk(opened[0].form) if _tagged(control, "change")
        ] == [("change", "new")]
        assert store.count(("unmatched",)) == 1
        assert store.count(("pending",)) == 1
        bridge.active.assert_not_awaited()
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert store.count(("unmatched",)) == 0
        assert store.count(("pending",)) == 2
        assert next(item for item in store.items(("pending",)) if item.key == "pending").draft == {
            "amount": "6"
        }
        assert _message(_snackbars(inbox)[-1]) == "notification_recent_applied"
    finally:
        store.close()


def test_recent_re_evaluation_refuses_stale_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Paid")))
        inbox, bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        store.save_rule("other", Rule("Other", "bank.app", "ignore", body=Pattern("Paid")))
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_recent_failed"
        # Shown above the list, so a long preview cannot hide why nothing changed.
        controls = opened[0].form.controls
        assert opened[0].status.visible
        assert controls.index(opened[0].status) < next(
            index for index, control in enumerate(controls) if _tagged(control, "recent_group")
        )
        assert store.count(("unmatched",)) == 1
        bridge.active.assert_not_awaited()
    finally:
        store.close()


def test_recent_re_evaluation_reports_capacity_and_journal_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.intake(
            IncomingNotification("bank.app", "recent", 100, "v1", "Bank", "Paid"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.intake(
            IncomingNotification("bank.app", "pending", 100, "v1", "Bank", "Existing"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("pending", "Old", {"amount": "6"}),
        )
        store.save_rule("new", Rule("New", "bank.app", "suggest", body=Pattern("Paid")))
        inbox, _bridge, _review = _inbox(store)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_inbox_capacity"
        assert store.count(("unmatched",)) == 1
        current_journal = MagicMock(ready=True, source="changed")
        opened[0].journal = lambda: current_journal
        monkeypatch.setattr(notification_recent, "journal_identity", lambda _: "a" * 64)
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert opened[0].status.value == "notification_recent_failed"
        assert store.count(("unmatched",)) == 1
    finally:
        store.close()


def _recent_store(
    tmp_path: Path, samples: tuple[tuple[str, str, str | None, str], ...], rules: tuple[Rule, ...]
) -> NotificationStore:
    """Samples as (key, status, rule name, body), then the rules that now apply."""
    store = _configured_store(tmp_path)
    for key, status, rule_name, body in samples:
        store.intake(
            IncomingNotification("bank.app", key, 100, "v1", "Bank", body),
            now=101,
            source="manual",
            evaluate=lambda _, status=status, rule_name=rule_name: Evaluation(
                cast(Outcome, status), rule_name
            ),
        )
    for index, rule in enumerate(rules):
        store.save_rule(f"rule-{index}", rule)
    return store


def _recent_view(
    store: NotificationStore, *, ledger: Ledger | None = None
) -> NotificationRecentPreview:
    journal = MagicMock(ready=True, ledger=ledger) if ledger is not None else None
    return NotificationRecentPreview(
        MagicMock(),
        lambda key, **values: key,
        store,
        preview_recent_re_evaluation(store, ledger, now=101, today=date(2026, 11, 23)),
        now=lambda: 101,
        journal=lambda: journal,
        journal_snapshot=None,
        on_applied=lambda: None,
        apps={"bank.app": NotificationApp("bank.app", "Example Bank")},
    )


def _tagged_in(control: ft.Control, tag: str) -> list[ft.Control]:
    return [child for child in _walk(control) if _tagged(child, tag)]


def _summary(view: NotificationRecentPreview) -> list[str]:
    (summary,) = _tagged_in(view.form, "summary")
    return _texts(summary)


_IGNORE_PROMO = Rule("Noise", "bank.app", "ignore", body=Pattern("Promo {x}"))


@pytest.mark.parametrize(
    ("status", "rule_name", "rules", "kind"),
    [
        ("unmatched", None, (_purchase_rule(),), "new"),
        ("ignored", "Old", (_purchase_rule(),), "instead"),
        ("unmatched", None, (_IGNORE_PROMO,), "ignored"),
        ("ignored", "Old", (), "unmatched"),
        ("ignored", "Old", (_IGNORE_PROMO,), "rule"),
    ],
    ids=["new", "instead", "ignored", "unmatched", "rule"],
)
def test_recent_preview_states_each_kind_of_change(
    tmp_path: Path, status: str, rule_name: str | None, rules: tuple[Rule, ...], kind: str
) -> None:
    body = "Promo 1" if rules == (_IGNORE_PROMO,) else "Paid 5 EUR"
    with closing(_recent_store(tmp_path, (("key", status, rule_name, body),), rules)) as store:
        view = _recent_view(store)
        (card,) = _tagged_in(view.form, "recent_card")
        (section,) = _tagged_in(view.form, "rule_only") or [None]
        texts = _texts(card)

        assert cast(tuple, card.data)[2] == kind
        assert ("notification_recent_before" in texts) is (rule_name is not None)
        assert ("notification_recent_before_plain" in texts) is (rule_name is None)
        assert "Paid 5 EUR" in texts or "Promo 1" in texts
        if kind == "rule":
            assert section is not None and card in list(_walk(section))
            assert not _tagged_in(card, "change")
            assert _texts(section)[:2] == [
                "notification_recent_rule_only_title",
                "notification_recent_rule_only_help",
            ]
            assert _summary(view) == ["1 keeps its result and only gets a new rule"]
        else:
            assert section is None
            (label,) = _tagged_in(card, "change")
            assert _texts(label) == [f"notification_recent_change_{kind}"]
            assert len(_icons(label)) == 1
            assert _summary(view) == ["1 notification gets a new result"]


def test_recent_preview_groups_changes_under_the_rule_that_applies(tmp_path: Path) -> None:
    samples = (
        ("a", "unmatched", None, "Paid 5 EUR"),
        ("b", "unmatched", None, "Paid 6 EUR"),
        ("c", "unmatched", None, "Promo 1"),
        ("d", "ignored", "Old", "Statement ready"),
        ("e", "ignored", "Old", "Promo 2"),
    )
    with closing(_recent_store(tmp_path, samples, (_purchase_rule(), _IGNORE_PROMO))) as store:
        view = _recent_view(store)
        controls = view.form.controls
        groups = [control.data for control in controls if _tagged(control, "recent_group")]

        # Suggestions, then ignored, then no rule; renamed ones come last on their own.
        assert groups == [
            ("recent_group", "bank.app", "pending", "Purchase"),
            ("recent_group", "bank.app", "ignored", "Noise"),
            ("recent_group", "bank.app", "unmatched", None),
        ]
        assert _tagged(controls[-1], "rule_only")
        renamed = [child.data for child in _tagged_in(controls[-1], "recent_group")]
        assert renamed == [("recent_group", "bank.app", "ignored", "Noise")]
        purchase = next(control for control in controls if _tagged(control, "recent_group"))
        assert "2" in _texts(purchase) and len(_tagged_in(purchase, "recent_card")) == 2
        assert _summary(view) == [
            "4 notifications get a new result",
            "1 keeps its result and only gets a new rule",
        ]
        # Not tappable: the cards neither react nor look like buttons.
        assert not any(
            isinstance(child, ft.Container) and (child.on_click is not None or child.ink)
            for child in _walk(view.form)
        )
        quotes = [
            text
            for area in _walk(view.form)
            if isinstance(area, ft.SelectionArea)
            for text in _walk(area.content)
            if isinstance(text, ft.Text)
        ]
        assert {text.value for text in quotes} >= {"Paid 5 EUR", "Statement ready"}
        assert all(text.max_lines is None for text in quotes)


def test_recent_preview_names_the_app_when_several_share_a_rule_name(tmp_path: Path) -> None:
    with closing(_recent_store(tmp_path, (("a", "unmatched", None, "Promo 1"),), ())) as store:
        store.set_app_selected("other.app", True)
        store.intake(
            IncomingNotification("other.app", "b", 100, "v1", "Other", "Promo 2"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        store.save_rule("bank", _IGNORE_PROMO)
        store.save_rule("other", replace(_IGNORE_PROMO, app_id="other.app"))
        view = _recent_view(store)
        groups = [control for control in view.form.controls if _tagged(control, "recent_group")]

        assert sorted(cast(tuple, group.data)[1] for group in groups) == ["bank.app", "other.app"]
        texts = [text for group in groups for text in _texts(group)]
        assert "Example Bank · notification_rule_outcome_ignore" in texts
        assert "other.app · notification_rule_outcome_ignore" in texts


def test_recent_preview_shows_the_whole_suggestion_with_each_problem(tmp_path: Path) -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(Account("Assets:Bank:Card", "Everyday card", ("UAH",), opened),),
        categories=(Category("Expenses:Food", "Food", opened),),
    )
    rule = Rule(
        "Card purchase",
        "bank.app",
        "suggest",
        body=Pattern("Paid {amount} EUR at {payee}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("EUR"),
            account=Value("Assets:Bank:Card"),
            payee=Value("payee", captured=True),
        ),
    )
    payee = "Example Electronics Store, branch 12, terminal 00000000, card *0000"
    sample = (("a", "unmatched", None, f"Paid 5 EUR at {payee}"),)
    with closing(_recent_store(tmp_path, sample, (rule,))) as store:
        view = _recent_view(store, ledger=ledger)
        (suggestion,) = _tagged_in(view.form, "suggestion")
        texts = [text for text in _walk(suggestion) if isinstance(text, ft.Text)]
        problems = {cast(tuple, control.data)[0] for control in _tagged_in(suggestion, "todo")}
        problems |= {cast(tuple, control.data)[0] for control in _tagged_in(suggestion, "mistake")}

        assert problems == {"todo", "mistake"}
        assert not any("Assets:Bank:Card" in (text.value or "") for text in texts)
        shown = [text for text in texts if text.value in (payee, "Everyday card")]
        assert len(shown) == 2
        assert all(
            text.max_lines is None and text.overflow == ft.TextOverflow.CLIP for text in shown
        )


def test_recent_notice_counts_only_changed_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = (("renamed", "ignored", "Old", "Promo 1"),)
    with closing(_recent_store(tmp_path, samples, (_IGNORE_PROMO,))) as store:
        inbox, _bridge, _review = _inbox(store)
        # Sorted the same under a new rule: no news, but the preview still offers it.
        assert "notification_recent_available" not in _banners(inbox)
        opened: list[NotificationRecentPreview] = []
        monkeypatch.setattr(NotificationRecentPreview, "open", lambda view: opened.append(view))
        inbox._re_evaluate(MagicMock())
        assert [
            cast(tuple, card.data)[2] for card in _tagged_in(opened[0].form, "recent_card")
        ] == ["rule"]
        asyncio.run(opened[0]._confirm(MagicMock()))
        assert store.items(("ignored",))[0].rule_name == "Noise"

        _sample(store, "fresh", "Paid 5 EUR")
        store.save_rule("purchase", _purchase_rule())
        store.save_rule("rule-0", replace(_IGNORE_PROMO, name="Promos"))
        inbox.render()
        assert "1 recent notification" in _recent_message(inbox)


def test_inbox_shows_large_queues_without_pagination(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        for index in range(21):
            store.intake(
                IncomingNotification("bank.app", str(index), 100, "v1", "Bank", "Paid"),
                now=101,
                source="manual",
                evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
            )
        inbox, _bridge, _review = _inbox(store)
        assert inbox.pending_count() == 21
        assert len(_cards(inbox)) == 21
    finally:
        store.close()


def test_old_history_checks_only_on_request_and_recovers_one_selected_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.reset_history(100)
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = (
            IncomingNotification("bank.app", "key:0", 90, "v1", "Bank", "Paid 5 EUR"),
            IncomingNotification(
                "bank.app", "key:1", 80, "v2", "Bank\n\n", "Reference 729\n\nSum 6 EUR"
            ),
        )
        opened: list[NotificationOldHistory] = []
        monkeypatch.setattr(NotificationOldHistory, "open", lambda view: opened.append(view))
        bridge.active.assert_not_awaited()
        inbox.tab = "processed"
        asyncio.run(inbox._old_history(MagicMock()))
        assert bridge.active.await_count == 1
        assert len(opened) == 1
        assert store.count(("unmatched",)) == 0
        view = opened[0]
        assert len(view.selection.options) == 2
        asyncio.run(view._confirm(MagicMock()))
        assert store.count(("unmatched",)) == 0
        view.selection.value = "0"
        view._selected(MagicMock())
        assert view.sample.value == "Bank\nPaid 5 EUR"
        view.acknowledge.value = True
        view._changed(MagicMock())
        assert not view.confirm.disabled
        asyncio.run(view._confirm(MagicMock()))
        assert store.count(("unmatched",)) == 1
        assert inbox.tab == "unprocessed"
        assert _message(_snackbars(inbox)[-1]) == "notification_old_recovered"
        asyncio.run(inbox._old_history(MagicMock()))
        assert len(opened) == 2
        remaining = opened[1]
        assert len(remaining.selection.options) == 1
        remaining.selection.value = "0"
        remaining._selected(MagicMock())
        assert remaining.sample.value == "Bank\nReference 729\nSum 6 EUR"
        remaining.acknowledge.value = True
        remaining._changed(MagicMock())
        asyncio.run(remaining._confirm(MagicMock()))
        assert store.count(("unmatched",)) == 2
        assert [item.origin for item in store.items(("unmatched",))] == ["recovered"] * 2
        assert all("notification_inbox_recovered_note" in _texts(card) for card in _cards(inbox))
        asyncio.run(inbox._old_history(MagicMock()))
        assert _message(_snackbars(inbox)[-1]) == "notification_old_empty"
    finally:
        store.close()


def test_a_check_that_leaves_older_notifications_out_offers_to_review_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.reset_history(100)
        inbox, bridge, _review = _inbox(store)
        inbox.language = lambda: "en"
        bridge.active.return_value = (
            IncomingNotification("bank.app", "old", 90, "v1", "Bank", "Paid 5 EUR"),
        )
        opened: list[NotificationOldHistory] = []
        monkeypatch.setattr(NotificationOldHistory, "open", lambda view: opened.append(view))
        cast(MagicMock, inbox.page).run_task.side_effect = lambda task: asyncio.run(task())

        asyncio.run(inbox._check(MagicMock()))

        (bar,) = _snackbars(inbox)
        assert "1 older notification in Android was not added" in _message(bar)
        assert bar.action == "notification_recent_review" and bar.on_action is not None
        cast(Callable[[], None], bar.on_action)()
        assert len(opened) == 1 and len(opened[0].candidates) == 1


def test_check_now_from_another_screen_offers_review_of_new_items(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        inbox.language = lambda: "en"
        opened = MagicMock()

        asyncio.run(inbox.check_now(open_inbox=opened))

        (bar,) = _snackbars(inbox)
        assert "1 new notification imported" in _message(bar)
        assert bar.action == "notification_inbox_review_short" and bar.on_action is not None
        cast(Callable[[], None], bar.on_action)()
        opened.assert_called_once_with()


def test_check_now_from_another_screen_prefers_reviewing_older_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.reset_history(100)
        inbox, bridge, _review = _inbox(store)
        opened: list[NotificationOldHistory] = []
        monkeypatch.setattr(NotificationOldHistory, "open", lambda view: opened.append(view))
        cast(MagicMock, inbox.page).run_task.side_effect = lambda task: asyncio.run(task())
        bridge.active.return_value = (
            IncomingNotification("bank.app", "old", 90, "v1", "Bank", "Paid 5 EUR"),
        )

        asyncio.run(inbox.check_now(open_inbox=MagicMock()))

        (bar,) = _snackbars(inbox)
        assert bar.action == "notification_recent_review" and bar.on_action is not None
        cast(Callable[[], None], bar.on_action)()
        assert len(opened) == 1


def test_check_now_with_nothing_new_has_no_action(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        bridge.active.return_value = ()

        asyncio.run(inbox.check_now(open_inbox=MagicMock()))

        (bar,) = _snackbars(inbox)
        assert bar.action is None


def test_check_now_from_another_screen_announces_a_failure_with_settings(
    tmp_path: Path,
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        settings = MagicMock()
        inbox.on_settings = settings
        bridge.active.side_effect = NotificationBridgeError("access_required")

        asyncio.run(inbox.check_now(open_inbox=MagicMock()))

        (bar,) = _snackbars(inbox)
        assert _message(bar) == "notification_inbox_access_error"
        assert bar.action == "nav_settings" and bar.on_action is not None
        cast(Callable[[], None], bar.on_action)()
        settings.assert_called_once_with()
        assert _banners(inbox) == ["notification_inbox_access_error"]


def test_check_status_matches_the_app_bar_subtitle(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        assert inbox.configured()
        assert inbox.check_status() == inbox.subtitle.value == "notification_inbox_never_checked"
        bridge.active.return_value = ()

        asyncio.run(inbox._check(MagicMock()))

        assert inbox.check_status() == inbox.subtitle.value == "notification_inbox_checked_today"


def test_old_history_names_apps_rather_than_package_ids(tmp_path: Path) -> None:
    candidates = (IncomingNotification("bank.app", "key", 100, "v1", "Bank", "Paid"),)
    view = NotificationOldHistory(
        MagicMock(),
        lambda key, **values: key,
        candidates,
        recover=MagicMock(),
        on_recovered=MagicMock(),
        app_name=lambda app_id: "My Bank",
    )
    (option,) = view.selection.options
    assert option.text is not None and option.text.startswith("My Bank · ")


def test_old_history_requires_fresh_source_selection_and_pages_results(tmp_path: Path) -> None:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        store.reset_history(100)
        candidates = tuple(
            IncomingNotification("bank.app", str(i), 100, "v1", "Bank", "Paid") for i in range(21)
        )
        view = NotificationOldHistory(
            MagicMock(),
            lambda key, **values: key,
            candidates,
            recover=lambda item: store.recover_old(
                item,
                now=101,
                confirm_possible_duplicate=True,
                evaluate=lambda _: Evaluation("unmatched"),
            ),
            on_recovered=MagicMock(),
        )
        assert len(view.selection.options) == 20
        view.selection.value = "0"
        view._selected(MagicMock())
        view.acknowledge.value = True
        view._next(MagicMock())
        assert len(view.selection.options) == 1
        assert view.selection.value is None and not view.acknowledge.value
        view.selection.value = "20"
        view._selected(MagicMock())
        view.acknowledge.value = True
        store.set_app_selected("bank.app", False)
        asyncio.run(view._confirm(MagicMock()))
        assert view.status.value == "notification_old_failed"
        assert store.count(("unmatched", "uncertain")) == 0
        view.recover = MagicMock(side_effect=notification_store.NotificationCapacityError("full"))
        asyncio.run(view._confirm(MagicMock()))
        assert view.status.value == "notification_inbox_capacity"
    finally:
        store.close()


def _configured_store(
    tmp_path: Path, mode: notification_store.Mode = "manual"
) -> NotificationStore:
    store = NotificationStore(tmp_path / "notifications.sqlite")
    store.set_mode(mode)
    store.set_app_selected("bank.app", True)
    return store


def test_app_bar_offers_check_and_a_menu_with_the_rare_actions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        settings = MagicMock()
        inbox.on_settings = settings

        assert inbox.title.value == "notification_inbox_short_title"
        assert inbox.check.icon == ft.Icons.REFRESH
        assert inbox.check.tooltip == "notification_inbox_check"
        assert inbox.check.on_click == inbox._check
        assert inbox.menu.icon == ft.Icons.MORE_HORIZ and inbox.menu.tooltip == "nav_more"
        assert [(*_menu_entry(item), item.on_click) for item in inbox.menu.items] == [
            (ft.Icons.TUNE, "notification_inbox_settings", inbox._settings),
            (ft.Icons.RESTORE, "notification_inbox_menu_older", inbox._old_history),
            (ft.Icons.MANAGE_HISTORY, "notification_inbox_menu_reapply", inbox._re_evaluate),
        ]
        assert not any(item.disabled for item in (inbox.check, *inbox.menu.items))
        _click(inbox.settings)
        settings.assert_called_once_with()


@pytest.mark.parametrize(("mode", "selected"), [("off", True), ("manual", False)])
def test_app_bar_disables_reading_actions_until_import_is_set_up(
    tmp_path: Path, mode: notification_store.Mode, selected: bool
) -> None:
    with closing(NotificationStore(tmp_path / "notifications.sqlite")) as store:
        store.set_mode(mode)
        if selected:
            store.set_app_selected("bank.app", True)
        inbox, _bridge, _review = _inbox(store)

        assert inbox.check.disabled and inbox.old_history.disabled
        assert not inbox.settings.disabled and not inbox.re_evaluate.disabled
        assert inbox.subtitle.value == "notification_inbox_not_set_up"


def test_app_bar_shows_a_spinner_and_disables_actions_while_busy(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        seen: list[tuple[object, ...]] = []

        async def active(selected: tuple[str, ...]) -> tuple[IncomingNotification, ...]:
            seen.append(
                (
                    inbox.spinner.visible,
                    inbox.check.visible,
                    inbox.subtitle.value,
                    [item.disabled for item in inbox.menu.items],
                )
            )
            return ()

        bridge.active = AsyncMock(side_effect=active)
        asyncio.run(inbox._check(MagicMock()))

        assert seen == [(True, False, "notification_inbox_checking", [True, True, True])]
        assert not inbox.spinner.visible and inbox.check.visible


@pytest.mark.parametrize(
    ("age", "key"),
    [
        (0, "notification_inbox_checked_today"),
        (1, "notification_inbox_checked_yesterday"),
        (9, "notification_inbox_checked_on"),
    ],
)
def test_app_bar_subtitle_tells_when_the_last_check_ran(tmp_path: Path, age: int, key: str) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        assert inbox.subtitle.value == "notification_inbox_never_checked"
        checked = 40 * notification_store.DAY
        store.record_check(checked, store.selected_apps())
        inbox.now = lambda: checked + age * notification_store.DAY
        inbox.tr = lambda name, **values: f"{name} {sorted(values)}"

        inbox.render()

        assert inbox.subtitle.value.startswith(f"{key} ")


@pytest.mark.parametrize(
    ("error", "banner_key"),
    [
        (NotificationBridgeError("access_required"), "notification_inbox_access_error"),
        (ValueError("refused"), "notification_inbox_check_error"),
        (sqlite3.OperationalError("unavailable"), "notification_inbox_check_error"),
    ],
)
def test_failed_check_stays_as_a_banner_with_retry_and_settings(
    tmp_path: Path, error: Exception, banner_key: str
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, bridge, _review = _inbox(store)
        bridge.active.side_effect = error

        asyncio.run(inbox._check(MagicMock()))

        assert _banners(inbox) == [banner_key]
        assert not _snackbars(inbox)
        assert inbox.subtitle.value == "notification_inbox_check_failed"
        settings, retry = _banner_buttons(inbox, banner_key)
        assert (settings.content, retry.content) == ("nav_settings", "notification_inbox_retry")
        assert settings.on_click == inbox._settings and retry.on_click == inbox._check
        bridge.active.side_effect = None
        bridge.active.return_value = ()

        asyncio.run(inbox._check(MagicMock()))

        assert not _banners(inbox)
        assert len(_snackbars(inbox)) == 1


def test_first_access_read_in_flight_shows_no_banner(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        inbox.access = lambda: None
        inbox.access_loaded = lambda: False

        inbox.render()

        assert _banners(inbox) == []
        # A finished read that still has no status must stay visible and actionable.
        inbox.access_loaded = lambda: True
        inbox.render()
        assert _banners(inbox) == ["notification_settings_access_unknown"]
        settings = _banner_buttons(inbox, "notification_settings_access_unknown")
        assert [button.on_click for button in settings] == [inbox._settings]


@pytest.mark.parametrize(
    ("access", "failed", "banner_key"),
    [
        (None, True, "notification_settings_bridge_error"),
        (None, False, "notification_settings_access_unknown"),
        (NotificationAccess(False, False), False, "notification_settings_access_required"),
        (NotificationAccess(True, False), False, "notification_settings_disconnected"),
        (NotificationAccess(True, True), False, None),
    ],
)
def test_missing_access_is_a_banner_leading_to_settings(
    tmp_path: Path, access: NotificationAccess | None, failed: bool, banner_key: str | None
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        inbox.access = lambda: access
        inbox.access_failed = lambda: failed

        inbox.render()

        assert _banners(inbox) == ([banner_key] if banner_key else [])
        if banner_key:
            assert [button.on_click for button in _banner_buttons(inbox, banner_key)] == [
                inbox._settings
            ]


@pytest.mark.parametrize(
    ("language", "result", "expected"),
    [
        ("en", CheckResult(), "No new notifications."),
        ("en", CheckResult(recorded=1), "1 new notification imported."),
        (
            "en",
            CheckResult(recorded=2, updated=1, changed=1, duplicates=4, capacity=1),
            "2 new notifications imported. 2 notifications changed. "
            "1 notification not added: the review queue is full.",
        ),
        (
            "en",
            CheckResult(skipped=1),
            "No new notifications. 1 notification skipped: its text is too large.",
        ),
        (
            "en",
            CheckResult(recorded=1, skipped=3),
            "1 new notification imported. 3 notifications skipped: their text is too large.",
        ),
        (
            "ru",
            CheckResult(skipped=2),
            "Новых уведомлений нет. Пропущены 2 уведомления: их текст слишком большой.",
        ),
        (
            "uk",
            CheckResult(skipped=5),
            "Нових сповіщень немає. Пропущено 5 сповіщень: їхній текст завеликий.",
        ),
        ("ru", CheckResult(), "Новых уведомлений нет."),
        ("ru", CheckResult(recorded=21), "Импортировано 21 новое уведомление."),
        (
            "ru",
            CheckResult(recorded=2, changed=5, capacity=22),
            "Импортировано 2 новых уведомления. Изменилось 5 уведомлений. "
            "Не добавлены 22 уведомления: очередь проверки заполнена.",
        ),
        (
            "ru",
            CheckResult(recorded=11, updated=1),
            "Импортировано 11 новых уведомлений. Изменилось 1 уведомление.",
        ),
        ("uk", CheckResult(duplicates=3, excluded=2), "Нових сповіщень немає."),
        ("uk", CheckResult(recorded=1), "Імпортовано 1 нове сповіщення."),
        (
            "uk",
            CheckResult(recorded=3, changed=2, capacity=5),
            "Імпортовано 3 нові сповіщення. Змінилися 2 сповіщення. "
            "Не додано 5 сповіщень: черга перевірки заповнена.",
        ),
        ("uk", CheckResult(recorded=12), "Імпортовано 12 нових сповіщень."),
        (
            "en",
            CheckResult(older=1),
            "No new notifications. 1 older notification in Android was not added; "
            "you may have handled it already.",
        ),
        (
            "ru",
            CheckResult(recorded=1, older=3),
            "Импортировано 1 новое уведомление. 3 старых уведомления в Android не добавлено: "
            "возможно, вы их уже обработали.",
        ),
        (
            "uk",
            CheckResult(older=5),
            "Нових сповіщень немає. 5 старіших сповіщень в Android не додано: "
            "можливо, ви їх вже опрацювали.",
        ),
        (
            "uk",
            CheckResult(changed=1, capacity=1),
            "Нових сповіщень немає. Змінилося 1 сповіщення. "
            "Не додано 1 сповіщення: черга перевірки заповнена.",
        ),
    ],
)
def test_check_summary_is_worded_and_pluralised_in_each_language(
    language: str, result: CheckResult, expected: str
) -> None:
    assert check_summary(language, result) == expected


def test_completed_check_reports_its_counts_and_keeps_a_capacity_banner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_configured_store(tmp_path)) as store:
        store.save_rule("purchase", Rule("Purchase", "bank.app", "suggest", body=Pattern("Paid")))
        inbox, bridge, _review = _inbox(store)
        inbox.language = lambda: "en"
        bridge.active.return_value = (
            IncomingNotification("bank.app", "first", 100, "v1", "Bank", "Paid"),
            IncomingNotification("bank.app", "second", 100, "v1", "Bank", "Paid"),
        )
        monkeypatch.setattr(notification_store, "MAX_PENDING", 1)

        asyncio.run(inbox._check(MagicMock()))

        assert _message(_snackbars(inbox)[-1]) == (
            "1 new notification imported. 1 notification not added: the review queue is full."
        )
        assert _banners(inbox) == ["notification_inbox_capacity"]
        assert not _banner_buttons(inbox, "notification_inbox_capacity")
        bridge.active.return_value = ()

        asyncio.run(inbox._check(MagicMock()))

        assert _message(_snackbars(inbox)[-1]) == "No new notifications."
        assert not _banners(inbox)


def test_uncertain_card_offers_apply_rules(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record_uncertain(store, "maybe", now=101)
        inbox, _bridge, _review = _inbox(store)
        assert _actions(_card(inbox, "maybe")) == [
            ("notification_inbox_skip", "TextButton", None, False),
            (
                "notification_inbox_apply_rules",
                "FilledTonalButton",
                ft.Icons.PLAYLIST_ADD_CHECK,
                False,
            ),
        ]


def _post(
    store: NotificationStore,
    key: str,
    posted: int,
    evaluation: Evaluation,
    *,
    body: str | None = None,
    now: int = 101,
) -> None:
    store.intake(
        IncomingNotification("bank.app", key, posted, body or key, "Bank", body or key),
        now=now,
        source="manual",
        evaluate=lambda _: evaluation,
    )


def _repost_rows(card: ft.Control) -> list[ft.Container]:
    return [
        child
        for child in _walk(card)
        if isinstance(child, ft.Container) and ft.Icons.REPEAT in _icons(child) and child.ink
    ]


def test_linked_reposts_show_one_tappable_row_where_money_may_be_involved(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        outcomes = {
            "suggested": Evaluation("pending", "Rule", {"amount": "5"}),
            "unknown": Evaluation("unmatched"),
            "declined": Evaluation("ignored", "Declined"),
        }
        _record_uncertain(store, "maybe", now=101)
        # An identical later post of the possible duplicate is linked to it.
        store.intake(
            IncomingNotification("bank.app", "maybe", 101, "v1", "Bank", "maybe"),
            now=101,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
        for key, outcome in outcomes.items():
            _post(store, key, 99, outcome)
            _post(store, key, 100, outcome)
        split = MagicMock()
        inbox, _bridge, _review = _inbox(store)
        inbox.on_split = split

        assert len(_cards(inbox)) == 4
        assert _repost_rows(_card(inbox, "declined")) == []
        for key in ("suggested", "unknown", "maybe"):
            (row,) = _repost_rows(_card(inbox, key))
            assert row.data == _card(inbox, key).data
            assert row.on_click == inbox._split
            assert row.clip_behavior == ft.ClipBehavior.ANTI_ALIAS and row.border_radius == 8
            assert row.bgcolor == ft.Colors.SURFACE_CONTAINER_HIGHEST
            assert "notification_inbox_posted_again" in _texts(row)
            assert _card(inbox, key).on_click is None
        _click(_repost_rows(_card(inbox, "unknown"))[0])
        split.assert_called_once_with(_card(inbox, "unknown").data)

        # Without a selected source there is nothing to split, so nothing to tap.
        store.set_app_selected("bank.app", False)
        inbox.render()
        card = _card(inbox, "suggested")
        assert _repost_rows(card) == []
        assert "notification_inbox_posted_again" in _texts(card)


@pytest.mark.parametrize("action", ["_apply_rules", "_split"])
def test_card_previews_write_a_held_undo_first(tmp_path: Path, action: str) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "noise", Evaluation("ignored", "Promotions"))
        _record(store, "unknown", Evaluation("unmatched"))
        inbox, _bridge, _review = _inbox(store)
        opened: list[int] = []
        inbox.on_apply_rules = inbox.on_split = lambda item: opened.append(
            store.count(("skipped",))
        )
        noise = _card(inbox, "noise").data
        _click(_buttons(_card(inbox, "unknown"), "notification_inbox_skip")[0])
        assert store.count(("skipped",)) == 0

        getattr(inbox, action)(MagicMock(control=MagicMock(data=noise)))

        assert opened == [1]


def test_notes_name_what_a_later_arrival_followed(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        suggestion = Evaluation("pending", "Rule", {"amount": "5"})
        _post(store, "reused", 99, suggestion, body="first")
        _post(store, "reused", 100, suggestion, body="second")
        _post(store, "again", 99, suggestion)
        store.skip(next(item for item in store.items(("pending",)) if item.key == "again").id)
        _post(store, "again", 100, Evaluation("ignored", "Declined"))
        inbox, _bridge, _review = _inbox(store)
        cards = {card.data.body: card for card in _cards(inbox)}

        notes = ("notification_inbox_replaced", "notification_inbox_same_text")
        shown = {
            body: [text for text in _texts(card) if text in notes] for body, card in cards.items()
        }

        assert shown == {
            "first": [],
            "second": ["notification_inbox_replaced"],
            "again": ["notification_inbox_same_text"],
        }
        assert ft.Icons.SWAP_HORIZ in _icons(cards["second"])
        assert ft.Icons.REPEAT in _icons(cards["again"])


def _uncertain_item(**values) -> QueueItem:
    item = QueueItem(
        1,
        "bank.app",
        "key",
        100,
        100_000,
        101,
        "uncertain",
        None,
        "Bank",
        "Paid",
        None,
        False,
        None,
        "v1",
        "",
        "",
        False,
    )
    return replace(item, **values)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, "notification_inbox_uncertain"),
        ({"origin": "reposted"}, "notification_inbox_reposted_unknown"),
        ({"origin": "recovered"}, "notification_inbox_recovered_note"),
        (
            {"origin": "recovered", "previous_posted": 99},
            "notification_inbox_recovered_seen",
        ),
        *(
            (
                {
                    "origin": "reposted",
                    "previous_posted": 99,
                    "previous_status": status,
                    "previous_same_text": True,
                },
                f"notification_inbox_reposted_{status}",
            )
            for status in ("imported", "skipped", "expired", "cleared", "saving")
        ),
        # Out of order: other text, or an earlier record still open.
        (
            {"origin": "reposted", "previous_posted": 99, "previous_status": "imported"},
            "notification_inbox_reposted_unknown",
        ),
        (
            {
                "origin": "reposted",
                "previous_posted": 99,
                "previous_status": "pending",
                "previous_same_text": True,
            },
            "notification_inbox_reposted_unknown",
        ),
    ],
)
def test_possible_duplicate_names_its_reason(values: dict, expected: str) -> None:
    item = _uncertain_item(**values)
    assert duplicate_reason(lambda key, **_: key, "en", item, 101) == expected


def test_every_reason_and_repost_wording_exists_in_each_language() -> None:
    day = 24 * 60 * 60
    now = 20 * day + day // 2
    for language in ("en", "uk", "ru"):
        tr = partial(translate, language)

        for status in ("imported", "skipped", "expired", "cleared", "saving"):
            item = _uncertain_item(
                origin="reposted",
                previous_posted=now,
                previous_status=status,
                previous_same_text=True,
            )
            assert "{" not in duplicate_reason(tr, language, item, now)
        for count in (1, 2, 5, 21):
            for seconds in (now, now - day, now - 5 * day):
                item = _uncertain_item(repost_count=count, last_repost_millis=seconds * 1000)
                label = reposted_label(tr, language, item, now)
                assert "{" not in label and (count == 1 or str(count) in label)


def test_repost_wording_says_at_only_before_a_bare_clock() -> None:
    day = 24 * 60 * 60
    now = 20 * day + day // 2

    def label(count: int, seconds: int) -> str:
        item = _uncertain_item(repost_count=count, last_repost_millis=seconds * 1000)
        return reposted_label(lambda key, **values: translate("en", key, **values), "en", item, now)

    clock = f"{local_moment(now):%H:%M}"
    assert label(1, now) == f"Posted again at {clock}"
    assert label(3, now) == f"Posted again 3 times, last at {clock}"
    assert label(1, now - day) == f"Posted again: Yesterday {clock}"
    assert label(2, now - day) == f"Posted again 2 times, last: Yesterday {clock}"


def _processed_note(inbox: NotificationInbox) -> list[ft.Control]:
    return [control for control in inbox.content.controls if control.data == "processed_note"]


def test_check_removes_processed_rows_whose_notification_left_android(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        for key in ("kept", "swiped"):
            _record(store, key, Evaluation("unmatched"))
            store.skip(next(item for item in store.items(("unmatched",)) if item.key == key).id)
        inbox, bridge, _review = _inbox(store)
        inbox.tab = "processed"
        inbox.render()
        assert len(_cards(inbox)) == 2 and _tab(inbox, "processed")[1] == "2"
        bridge.active.return_value = ()
        bridge.shown = frozenset({("bank.app", "kept", 100_000)})

        asyncio.run(inbox._check(MagicMock()))

        assert [cast(QueueItem, card.data).key for card in _cards(inbox)] == ["kept"]
        assert _tab(inbox, "processed")[1] == "1"

        bridge.shown = frozenset()
        asyncio.run(inbox._check(MagicMock()))

        assert _cards(inbox) == [] and _tab(inbox, "processed")[1] is None
        assert _empty(inbox)[1] == [
            "notification_inbox_processed_title",
            "notification_inbox_empty_processed",
        ]
        assert _processed_note(inbox) == []


def test_processed_note_explains_the_list_without_being_tappable(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        _record(store, "unknown", Evaluation("unmatched"))
        inbox, _bridge, _review = _inbox(store)
        assert _processed_note(inbox) == []
        inbox.tab = "processed"
        inbox.render()
        assert _processed_note(inbox) == []

        store.skip(store.items(("unmatched",))[0].id)
        inbox.render()

        (note,) = _processed_note(inbox)
        assert inbox.content.controls.index(note) < inbox.content.controls.index(_cards(inbox)[0])
        assert isinstance(note, ft.Container)
        assert note.on_click is None and note.ink is False and note.bgcolor is None
        assert [child.value for child in _walk(note) if isinstance(child, ft.Text)] == [
            "notification_processed_shade_note"
        ]
        inbox.tab = "unprocessed"
        inbox.render()
        assert _processed_note(inbox) == []


def test_waiting_cards_are_listed_by_notification_time_not_by_when_first_seen(
    tmp_path: Path,
) -> None:
    with closing(NotificationStore(tmp_path / "state.sqlite")) as store:
        store.set_mode("manual")
        store.set_app_selected("bank.app", True)
        # The older notification reaches this install second.
        for first_seen, key, posted in ((101, "later", 90), (102, "earlier", 80)):
            store.intake(
                IncomingNotification("bank.app", key, posted, "v1", "Bank", "Paid"),
                now=first_seen,
                source="manual",
                evaluate=lambda _: Evaluation("unmatched"),
            )

        inbox, _, _ = _inbox(store)

        assert [cast(QueueItem, card.data).key for card in _cards(inbox)] == ["later", "earlier"]


def test_menu_takes_the_app_entries_below_its_own(tmp_path: Path) -> None:
    with closing(_configured_store(tmp_path)) as store:
        inbox, _bridge, _review = _inbox(store)
        own = [inbox.settings, inbox.old_history, inbox.re_evaluate]
        assert inbox.menu.items == own and inbox.menu.icon == ft.Icons.MORE_HORIZ
        # Import settings must not look like the app's Settings below it.
        assert _menu_entry(inbox.settings)[0] == ft.Icons.TUNE
        entry = ft.PopupMenuItem(data="accounts")
        inbox.set_more([entry], None)
        assert inbox.menu.items == [*own, inbox.more_divider, entry]
        assert inbox.more == [entry]
        dot = ft.Badge(small_size=8)
        inbox.set_more([entry], dot)
        assert isinstance(inbox.menu.icon, ft.Icon) and inbox.menu.icon.badge is dot
        inbox.set_more([], None)
        assert inbox.menu.items == own and inbox.menu.icon == ft.Icons.MORE_HORIZ
