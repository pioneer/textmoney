"""Review changed recent outcomes, grouped by the rule that applies, before applying them."""

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Mapping
from typing import Literal

import flet as ft

from app.domain.ledger import Ledger
from app.infrastructure.notification_import import RecentRulePreview, journal_identity
from app.infrastructure.notification_store import (
    NotificationCapacityError,
    NotificationStore,
    NotificationStoreError,
    Outcome,
)
from app.infrastructure.notifications_android import NotificationApp
from app.journal import Journal
from app.localization import translate_plural
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.notification_cards import app_icon, posted_label, rule_heading, source_quote
from app.ui.notification_draft import draft_lines, info_line, problem_line
from app.ui.notification_rules import draft_problems
from app.ui.notification_text import compact_notification_text
from app.ui.operation_summary import EntityIcon, no_entity_icon

logger = logging.getLogger(__name__)

ChangeKind = Literal["new", "instead", "ignored", "unmatched", "rule"]
_KINDS: dict[tuple[str, str], ChangeKind] = {
    ("unmatched", "pending"): "new",
    ("ignored", "pending"): "instead",
    ("unmatched", "ignored"): "ignored",
    ("ignored", "unmatched"): "unmatched",
    ("ignored", "ignored"): "rule",
}
_SUGGESTED = (ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER)
_QUIET = (ft.Colors.SURFACE_CONTAINER_HIGHEST, ft.Colors.ON_SURFACE_VARIANT)
# Each label pairs an icon with its words, so colour is never the only difference.
_LABELS: dict[ChangeKind, tuple[str, ft.IconData, tuple[ft.ColorValue, ft.ColorValue]]] = {
    "new": ("notification_recent_change_new", ft.Icons.CHECK_CIRCLE_OUTLINE, _SUGGESTED),
    "instead": ("notification_recent_change_instead", ft.Icons.CHECK_CIRCLE_OUTLINE, _SUGGESTED),
    "ignored": ("notification_recent_change_ignored", ft.Icons.VISIBILITY_OFF_OUTLINED, _QUIET),
    "unmatched": (
        "notification_recent_change_unmatched",
        ft.Icons.HELP_OUTLINE,
        (ft.Colors.TERTIARY_CONTAINER, ft.Colors.ON_TERTIARY_CONTAINER),
    ),
}
# Suggestions first: they become work in the inbox.
_OUTCOME_ORDER: dict[str, int] = {"pending": 0, "ignored": 1, "unmatched": 2}
# Let the client lay out a new message before scrolling to it.
_LAYOUT_SECONDS = 0.15


def change_kind(before: str, after: Outcome) -> ChangeKind:
    """What applying the current rules does to a recent sample."""
    try:
        return _KINDS[(before, after)]
    except KeyError:
        raise ValueError("Unexpected recent notification change.") from None


class NotificationRecentPreview:
    """Review changed recent outcomes before applying them atomically.

    Changes are grouped under the rule that applies. Samples that keep their
    outcome and only get another rule follow in a section of their own.
    """

    def __init__(
        self,
        page: ft.Page,
        translate: Callable[..., str],
        store: NotificationStore,
        previews: tuple[RecentRulePreview, ...],
        *,
        now: Callable[[], int],
        language: Callable[[], str] = lambda: "en",
        journal: Callable[[], Journal | None],
        journal_snapshot: tuple[str, str] | None,
        on_applied: Callable[[], None],
        apps: Mapping[str, NotificationApp] | None = None,
        entity_icon: EntityIcon = no_entity_icon,
    ) -> None:
        self.page = page
        self.tr = translate
        self.store = store
        self.previews = previews
        self.now = now
        self.language = language
        self.journal = journal
        self.journal_snapshot = journal_snapshot
        self.on_applied = on_applied
        self.apps = apps or {}
        self.entity_icon = entity_icon
        current = journal()
        self.ledger: Ledger | None = (
            current.ledger if current is not None and current.ready else None
        )
        self.status = ft.Text(color=ft.Colors.ERROR, selectable=True, visible=False)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.confirm = ft.TextButton(self.tr("notification_recent_confirm"), on_click=self._confirm)
        kinds: dict[int, ChangeKind] = {
            entry.item.id: change_kind(entry.item.status, entry.preview.evaluation.outcome)
            for entry in previews
        }
        changing = [entry for entry in previews if kinds[entry.item.id] != "rule"]
        renamed = [entry for entry in previews if kinds[entry.item.id] == "rule"]
        self._multiple_apps = len({entry.item.app_id for entry in previews}) > 1
        details: list[ft.Control] = [
            ft.Text(
                self.tr("notification_recent_help"), size=12, color=ft.Colors.ON_SURFACE_VARIANT
            ),
            self._summary(len(changing), len(renamed)),
            self.status,
            *self._groups(changing, kinds),
        ]
        if renamed:
            details.append(self._rule_only_section(renamed, kinds))
        self.form = ft.Column(details, spacing=12)
        self.dialog: EditorDialog | None = None

    def _summary(self, changing: int, renamed: int) -> ft.Column:
        counts = (
            (changing, "notification_recent_outcomes"),
            (renamed, "notification_recent_rule_only"),
        )
        return ft.Column(
            [
                ft.Text(
                    translate_plural(self.language(), key, f"{key}.plural", count),
                    size=14,
                    weight=ft.FontWeight.W_600,
                )
                for count, key in counts
                if count
            ],
            spacing=2,
            data=("summary",),
        )

    def _groups(
        self, entries: list[RecentRulePreview], kinds: Mapping[int, ChangeKind]
    ) -> list[ft.Control]:
        """One group per applied rule; previews arrive newest first and keep that order."""
        groups: dict[tuple[str, Outcome, str | None], list[RecentRulePreview]] = {}
        for entry in entries:
            evaluation = entry.preview.evaluation
            key = (entry.item.app_id, evaluation.outcome, evaluation.rule_name)
            groups.setdefault(key, []).append(entry)
        ordered = sorted(groups.items(), key=lambda pair: _OUTCOME_ORDER[pair[0][1]])
        return [self._group(key, members, kinds) for key, members in ordered]

    def _group(
        self,
        key: tuple[str, Outcome, str | None],
        members: list[RecentRulePreview],
        kinds: Mapping[int, ChangeKind],
    ) -> ft.Column:
        app_id, outcome, rule_name = key
        context = self._app_name(app_id) if self._multiple_apps else None
        heading = ft.Container(
            ft.Row(
                [
                    ft.Container(
                        rule_heading(self.tr, rule_name, outcome, context=context),
                        expand=True,
                    ),
                    ft.Text(str(len(members)), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            padding=ft.Padding.only(left=4, top=8),
        )
        return ft.Column(
            [heading, *(self._card(entry, kinds[entry.item.id]) for entry in members)],
            spacing=8,
            data=("recent_group", app_id, outcome, rule_name),
        )

    def _rule_only_section(
        self, entries: list[RecentRulePreview], kinds: Mapping[int, ChangeKind]
    ) -> ft.Column:
        title = ft.Container(
            ft.Column(
                [
                    ft.Text(
                        self.tr("notification_recent_rule_only_title"),
                        size=14,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.PRIMARY,
                    ),
                    ft.Text(
                        self.tr("notification_recent_rule_only_help"),
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=2,
                tight=True,
            ),
            padding=ft.Padding.only(left=4, top=12),
            border=ft.Border.only(top=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
        )
        return ft.Column([title, *self._groups(entries, kinds)], spacing=8, data=("rule_only",))

    def _app_name(self, app_id: str) -> str:
        app = self.apps.get(app_id)
        return app.name if app is not None else app_id

    def _card(self, entry: RecentRulePreview, kind: ChangeKind) -> ft.Container:
        """One notification; not tappable, so it neither looks nor reacts like a button."""
        item = entry.item
        source = self._app_name(item.app_id)
        controls: list[ft.Control] = [
            ft.Row(
                [
                    app_icon(self.apps.get(item.app_id), source),
                    ft.Text(
                        source,
                        size=13,
                        weight=ft.FontWeight.W_600,
                        max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        expand=True,
                    ),
                    ft.Text(
                        posted_label(self.tr, self.language(), item.posted, self.now()),
                        size=12,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        ]
        if kind != "rule":
            controls.append(self._change(kind))
        controls.append(self._before(entry))
        title = compact_notification_text(item.title)
        body = compact_notification_text(item.body)
        # Many apps title a notification with their own name, which the header shows.
        if body and title.casefold() == source.strip().casefold():
            title = ""
        quote = source_quote(title, body, lines=None)
        if quote is not None:
            controls.append(quote)
        if entry.preview.evaluation.outcome == "pending":
            controls.append(self._suggestion(entry))
        return ft.Container(
            ft.Column(controls, spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            data=("recent_card", item.id, kind),
            padding=12,
            border_radius=12,
            border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            bgcolor=ft.Colors.SURFACE,
        )

    def _change(self, kind: ChangeKind) -> ft.Container:
        key, icon, (background, color) = _LABELS[kind]
        return ft.Container(
            ft.Row(
                [
                    ft.Icon(icon, size=18, color=color),
                    ft.Text(
                        self.tr(key), size=13, weight=ft.FontWeight.W_600, color=color, expand=True
                    ),
                ],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
            data=("change", kind),
            bgcolor=background,
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=8, vertical=6),
        )

    def _before(self, entry: RecentRulePreview) -> ft.Row:
        item = entry.item
        outcome = self.tr(f"notification_inbox_status_{item.status}")
        text = (
            self.tr("notification_recent_before", outcome=outcome, name=item.rule_name)
            if item.rule_name
            else self.tr("notification_recent_before_plain", outcome=outcome)
        )
        return info_line(ft.Icons.HISTORY, text)

    def _suggestion(self, entry: RecentRulePreview) -> ft.Container:
        """The suggested transaction in full, with each of its problems on its own line."""
        draft = entry.preview.evaluation.draft or {}
        lines = draft_lines(
            self.tr,
            self.language(),
            draft,
            self.ledger,
            posted=entry.item.posted,
            problems=[problem_line(self.tr, problem) for problem in draft_problems(self.tr, draft)],
            complete=True,
            entity_icon=self.entity_icon,
            max_lines=None,
        )
        return ft.Container(
            ft.Column(
                [
                    ft.Text(
                        self.tr("notification_rule_test_preview"),
                        size=12,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.ON_SURFACE_VARIANT,
                    ),
                    *lines,
                ],
                spacing=6,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            data=("suggestion",),
            padding=ft.Padding.symmetric(horizontal=10, vertical=8),
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER,
        )

    def open(self) -> EditorDialog:
        self.dialog = EditorDialog(
            self.tr("notification_recent_title"),
            self.form,
            [self.cancel, self.confirm],
            compact=lambda: (self.page.width or 600) <= 599,
            cancel_on_back=self._close,
        )
        show_dialog(self.page, self.dialog)
        return self.dialog

    def _close(self) -> None:
        self.page.pop_dialog()

    async def _cancel(self, event: ft.Event) -> None:
        self._close()

    async def _confirm(self, event: ft.Event) -> None:
        try:
            current = self.journal()
            snapshot = (
                (journal_identity(current), current.source)
                if current is not None and current.ready
                else None
            )
            if snapshot != self.journal_snapshot:
                raise NotificationStoreError("Selected journal changed; preview again.")
            self.store.apply_recent_evaluations(
                tuple(
                    (entry.item.id, entry.preview.snapshot, entry.preview.evaluation)
                    for entry in self.previews
                ),
                now=self.now(),
            )
        except NotificationCapacityError:
            logger.warning("Recent notification application exceeded pending capacity")
            await self._refused("notification_inbox_capacity")
        except (NotificationStoreError, ValueError):
            logger.warning("Recent notification application was refused")
            await self._refused("notification_recent_failed")
        except sqlite3.Error:
            logger.exception("Recent notification application storage failed")
            await self._refused("notification_recent_failed")
        else:
            self._close()
            self.on_applied()

    async def _refused(self, key: str) -> None:
        """Say why nothing was applied, where the user can see it after a long list."""
        self.status.value = self.tr(key)
        self.status.visible = True
        if self.dialog is None or self.dialog.parent is None:
            return
        self.dialog.update()
        await asyncio.sleep(_LAYOUT_SECONDS)
        try:
            await self.form.scroll_to(offset=0, duration=200)
        except (RuntimeError, TimeoutError):
            logger.warning("Recent notification failure was not scrolled into view", exc_info=True)
