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
from form_controls import click_async

from app.domain.notification_rules import Pattern, Rule
from app.domain.notification_sharing import CONFLICT_PREFIX
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.notification_import import dismiss_notification, rules_evaluator
from app.infrastructure.notification_share_files import DIRECTORY, DesktopSharingFiles
from app.infrastructure.notification_store import IncomingNotification, NotificationStore
from app.infrastructure.notifications_android import AndroidNotifications
from app.journal import FILENAME
from app.notification_sharing import NotificationSharing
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
    sharing = NotificationSharing(store, now=lambda: NOW)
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
        on_open_transactions=lambda: None,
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


def test_combine_preview_shows_the_order_and_shares_only_on_confirmation(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:
        first, second = _sharing(a, tmp_path), _sharing(b, tmp_path)

        async def scenario() -> None:
            a.save_rule("one", _rule("Cards"))
            await first.sync()
            await first.combine(first.combine_plan().token)
            b.save_rule("two", _rule("Salary"))
            await second.sync()
            panel, page = _panel(b, second)
            assert panel.sharing_state.value == "notification_sharing_not_combined"
            assert panel.combine.visible

            panel.open_combine()
            dialog = page.show_dialog.call_args.args[0]
            texts = _texts(dialog.content)
            assert texts.index("Cards") < texts.index("Salary")
            assert "notification_combine_source_shared" in texts
            assert "notification_combine_source_local" in texts
            assert "notification_combine_folder_note" in texts
            cancel, confirm = dialog.actions
            assert len(list((tmp_path / "data" / DIRECTORY).iterdir())) == 1

            await click_async(confirm)
            panel.render()
            assert [entry.rule.name for entry in b.rules(APP)] == ["Cards", "Salary"]
            assert panel.sharing_state.value == "notification_sharing_current"
            assert not panel.combine.visible
            assert len(list((tmp_path / "data" / DIRECTORY).iterdir())) == 2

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


def test_inbox_offers_combining_and_names_the_other_install(tmp_path: Path) -> None:
    with closing(_store(tmp_path, "a")) as a, closing(_store(tmp_path, "b")) as b:
        first, second = _sharing(a, tmp_path), _sharing(b, tmp_path)
        combine = MagicMock()

        async def scenario() -> None:
            await first.sync()
            _record(a)
            dismiss_notification(a, a.items(("unmatched",))[0], "skipped", now=NOW)
            await first.sync()
            b.save_rule("two", _rule("Salary"))
            await second.sync()
            inbox = _inbox(b, second, combine)
            assert "notification_sharing_not_combined" in _texts(inbox.content)
            inbox.tab = "processed"
            inbox.render()
            assert "notification_processed_elsewhere:TextMoney" in _texts(inbox.content)

            # The other install made the decision, so deleting it waits for Combine.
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
