"""What the sharing state looks like and which actions it offers."""

import asyncio
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import pytest
from form_controls import click, click_async

from app.domain.ledger import Ledger
from app.domain.notification_rules import Pattern, Rule
from app.domain.notification_sharing import CONFLICT_PREFIX
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_import import dismiss_notification, rules_evaluator
from app.infrastructure.notification_share_files import DIRECTORY, DesktopSharingFiles
from app.infrastructure.notification_store import IncomingNotification, NotificationStore
from app.infrastructure.notifications_android import AndroidNotifications
from app.journal import FILENAME
from app.notification_sharing import NotificationSharing
from app.ui import notification_inbox
from app.ui.notification_inbox import NotificationInbox
from app.ui.notification_settings import NotificationSettingsPanel

APP = "bank.app"
SCOPE = "a" * 64
NOW = 10_000_000
TODAY = date(2026, 11, 23)
READING = IncomingNotification(APP, "key", NOW - 10, "v1", "Bank", "Paid 5", (NOW - 10) * 1000)


def _store(tmp_path: Path, name: str) -> NotificationStore:
    store = NotificationStore(tmp_path / f"{name}.sqlite")
    store.replica.set_label("TextMoney" if name == "a" else "TextMoney Dev")
    store.set_mode("manual")
    store.set_app_selected(APP, True)
    return store


def _sharing(store: NotificationStore, tmp_path: Path) -> NotificationSharing:
    folder = tmp_path / "data"
    folder.mkdir(exist_ok=True)
    sharing = NotificationSharing(store, phone="f" * 16, now=lambda: NOW)
    sharing.attach(SCOPE, DesktopSharingFiles(DesktopFolder(str(folder), FILENAME)))
    return sharing


def _page() -> MagicMock:
    page = MagicMock(spec=ft.Page)
    page.platform = ft.PagePlatform.ANDROID
    page.show_dialog.side_effect = lambda dialog: setattr(dialog, "open", True)
    return page


def _panel(
    store: NotificationStore, sharing: NotificationSharing
) -> tuple[NotificationSettingsPanel, MagicMock]:
    page = _page()
    panel = NotificationSettingsPanel(
        page,
        lambda key, **values: key,
        MagicMock(spec=AndroidNotifications),
        store,
        ledger=lambda: None,
        today=lambda: TODAY,
        on_changed=lambda: None,
        on_open_inbox=lambda: None,
        sharing=sharing,
        on_sync=AsyncMock(),
        now=lambda: NOW,
    )
    return panel, page


def _inbox(
    store: NotificationStore, sharing: NotificationSharing, combine: Callable[[], None]
) -> NotificationInbox:
    return NotificationInbox(
        lambda key, **values: f"{key}:{values['name']}" if "name" in values else key,
        MagicMock(spec=AndroidNotifications),
        store,
        page=_page(),
        journal=lambda: None,
        on_review=MagicMock(),
        on_rules=MagicMock(),
        on_recovery=MagicMock(),
        on_apply_rules=MagicMock(),
        on_split=MagicMock(),
        on_settings=MagicMock(),
        on_changed=lambda: None,
        now=lambda: NOW,
        sharing=sharing,
        on_combine=combine,
    )


def _texts(control: object) -> list[str]:
    found: list[str] = []
    if isinstance(control, ft.Text) and control.value:
        found.append(control.value)
    for name in ("controls", "content", "title", "actions", "spans"):
        child = getattr(control, name, None)
        if isinstance(child, str):
            found.append(child)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(_texts(item))
    return found


def _rule(name: str) -> Rule:
    return Rule(name, APP, "ignore", body=Pattern.parse(f"{name} {{rest}}"), enabled=True)


def _record(store: NotificationStore) -> None:
    store.intake(
        READING,
        now=NOW,
        source="manual",
        evaluate=rules_evaluator(store, None, today=TODAY, journal_id=SCOPE),
    )


def _published(tmp_path: Path) -> int:
    return len(list((tmp_path / "data" / DIRECTORY).glob("*.json")))


async def _differing(
    a: NotificationStore, b: NotificationStore, tmp_path: Path, *names: str
) -> tuple[NotificationSharing, NotificationSharing]:
    """A shares "Cards"; B holds the named rules and has looked at the folder."""
    first, second = _sharing(a, tmp_path), _sharing(b, tmp_path)
    a.save_rule("one", _rule("Cards"))
    await first.sync()
    for number, name in enumerate(names):
        b.save_rule(f"own{number}", _rule(name))
    await second.sync()
    return first, second


@pytest.mark.parametrize("identical", [False, True])
def test_merge_confirmation_is_short_and_shares_only_on_merge(
    tmp_path: Path, identical: bool
) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:

        async def scenario() -> None:
            names = ("Cards", "Salary") if identical else ("Salary",)
            _, second = await _differing(a, b, tmp_path, *names)
            panel, page = _panel(b, second)
            panel.render()
            assert panel.sharing_state.value == "notification_sharing_not_combined"
            assert panel.combine.visible
            assert panel.combine.content == "notification_combine_review"

            panel.open_combine()
            dialog = page.show_dialog.call_args.args[0]
            body = _texts(dialog.content)[0]
            assert body.startswith("This data folder already has 1 shared rule. ")
            assert "1 rule from this device will be added after the shared ones." in body
            assert ("1 identical rule is kept once." in body) is identical
            assert "notification_combine_history_note" in body
            assert "notification_combine_after" in body
            cancel, _ = dialog.actions
            click(cancel)
            page.pop_dialog.assert_called_once_with()
            assert _published(tmp_path) == 1 and not b.replica.joined

            panel.open_combine()
            _, confirm = page.show_dialog.call_args.args[0].actions
            await click_async(confirm)
            panel.render()
            assert [entry.rule.name for entry in b.rules(APP)] == ["Cards", "Salary"]
            assert not panel.sharing_section.visible
            assert not panel.combine.visible
            assert page.pop_dialog.call_count == 2
            assert _published(tmp_path) == 2

        asyncio.run(scenario())


def test_merge_confirmation_refuses_rules_changed_while_it_is_open(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:

        async def scenario() -> None:
            _, second = await _differing(a, b, tmp_path, "Salary")
            panel, page = _panel(b, second)
            panel.open_combine()
            dialog = page.show_dialog.call_args.args[0]
            b.save_rule("later", _rule("Refund"))
            cancel, confirm = dialog.actions

            await click_async(confirm)

            error = dialog.content.controls[-1]
            assert error.visible and error.value == "notification_combine_failed"
            assert not cancel.disabled
            page.pop_dialog.assert_not_called()
            assert _published(tmp_path) == 1 and not b.replica.joined

        asyncio.run(scenario())


def _merge_actions(control: object) -> list[ft.TextButton]:
    if isinstance(control, ft.TextButton):
        return [control] if control.content == "notification_combine_review" else []
    found: list[ft.TextButton] = []
    for name in ("controls", "content"):
        child = getattr(control, name, None)
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                found.extend(_merge_actions(item))
    return found


def test_inbox_offers_merging_different_rules_and_waits_for_readable_files(
    tmp_path: Path,
) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:
        combine = MagicMock()

        async def scenario() -> None:
            a.save_rule("one", _rule("Cards"))
            b.save_rule("two", _rule("Salary"))
            first, second = _sharing(a, tmp_path), _sharing(b, tmp_path)
            # The first app shares its rules by itself and is asked nothing.
            await first.sync()
            assert "notification_sharing_not_combined" not in _texts(
                _inbox(a, first, combine).content
            )

            await second.sync()
            inbox = _inbox(b, second, combine)
            assert "notification_sharing_not_combined" in _texts(inbox.content)
            [action] = _merge_actions(inbox.content)
            assert not action.disabled
            click(action)
            combine.assert_called_once_with()

            (tmp_path / "data" / DIRECTORY / "half.json").write_text("{")
            await second.sync()
            inbox.render()
            [action] = _merge_actions(inbox.content)
            assert action.disabled

        asyncio.run(scenario())


def test_settings_marks_a_kept_version_and_rules_of_unselected_apps(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as store:
        sharing = _sharing(store, tmp_path)
        store.save_rule(CONFLICT_PREFIX + "x", replace(_rule("Old"), enabled=False))
        panel, _ = _panel(store, sharing)
        panel.render()
        assert "notification_sharing_conflict_copy" in _texts(panel.rules)

        store.set_app_selected(APP, False)
        panel.render()
        assert "notification_sharing_unmonitored" in _texts(panel.rules)


def test_inbox_offers_merging_and_names_the_other_install(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:
        first, second = _sharing(a, tmp_path), _sharing(b, tmp_path)
        combine = MagicMock()

        async def scenario() -> None:
            await first.sync()
            _record(a)
            dismiss_notification(a, a.items(("unmatched",))[0], "skipped", now=NOW)
            a.save_rule("one", _rule("Cards"))
            await first.sync()
            b.save_rule("two", _rule("Salary"))
            await second.sync()
            inbox = _inbox(b, second, combine)
            assert "notification_sharing_not_combined" in _texts(inbox.content)
            inbox.tab = "processed"
            inbox.render()
            assert "notification_processed_elsewhere:TextMoney" not in _texts(inbox.content)

            # The other install made the decision, so deleting it waits for the merge.
            item = b.items(("skipped",))[0]
            inbox.processed.delete(item)
            dialog = cast(MagicMock, inbox.page).show_dialog.call_args.args[0]
            assert "notification_undo_refused_combine" in _texts(dialog.content)
            assert b.items(("skipped",))

        asyncio.run(scenario())


def test_inbox_warns_about_unreadable_shared_files(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as store:
        sharing = _sharing(store, tmp_path)
        (tmp_path / "data" / DIRECTORY).mkdir()
        (tmp_path / "data" / DIRECTORY / "half.json").write_text("{")

        async def scenario() -> None:
            await sharing.sync()
            inbox = _inbox(store, sharing, MagicMock())
            assert "notification_sharing_problem_unreadable" in _texts(inbox.content)

        asyncio.run(scenario())


def test_inbox_sorts_what_waits_by_the_open_folders_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(_store(tmp_path, "a")) as store:

        async def scenario() -> None:
            sharing = _sharing(store, tmp_path)
            store.save_rule("one", _rule("Paid"))
            await sharing.sync()
            _record(store)
            assert [item.status for item in store.items(("ignored", "unmatched", "pending"))] == [
                "ignored"
            ]
            empty = tmp_path / "empty"
            empty.mkdir()
            sharing.attach("b" * 64, DesktopSharingFiles(DesktopFolder(str(empty), FILENAME)))
            await sharing.sync()
            monkeypatch.setattr(notification_inbox, "journal_identity", lambda _: "b" * 64)
            journal = MagicMock(ready=True, ledger=Ledger())
            journal.today.return_value = TODAY
            inbox = _inbox(store, sharing, MagicMock())
            inbox.journal = lambda: journal

            inbox.focus_available()

            assert [item.status for item in store.items(("ignored", "unmatched", "pending"))] == [
                "unmatched"
            ]

        asyncio.run(scenario())
