"""Notification queue cards and rows: presentation only, with handlers supplied by the inbox."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date

import flet as ft

from app.domain.ledger import Ledger
from app.domain.notification_duplicates import DuplicateMatch, notification_duplicates
from app.infrastructure.notification_store import DAY, PENDING_AGE, Outcome, QueueItem
from app.infrastructure.notifications_android import NotificationApp
from app.localization import format_date_compact, format_epoch_compact, translate_plural
from app.ui.layout import menu_item, tap_menu
from app.ui.notification_draft import draft_lines, info_line, local_moment
from app.ui.notification_journal import journal_line, targets_elsewhere
from app.ui.notification_rules import describe_draft_errors
from app.ui.notification_text import compact_notification_text
from app.ui.operation_summary import EntityIcon, no_entity_icon

logger = logging.getLogger(__name__)

# Notifications no rule turned into a transaction, and those no rule decided at all.
_SAMPLES = ("ignored", "unmatched", "uncertain")
_UNDECIDED = ("unmatched", "uncertain")
# A re-post of one of these has its own reason line on a possible duplicate.
_CLOSED = ("imported", "skipped", "expired", "cleared", "saving")
_RULE_ACTIONS: dict[str, str] = {
    "pending": "notification_rule_outcome_suggest",
    "ignored": "notification_rule_outcome_ignore",
}


def posted_label(translate: Callable[..., str], language: str, seconds: int, now: int) -> str:
    """A notification time: the clock alone today, otherwise with its day."""
    moment = local_moment(seconds)
    age = (local_moment(now).date() - moment.date()).days
    if age == 0:
        return f"{moment:%H:%M}"
    if age == 1:
        return translate("notification_inbox_yesterday_at", time=f"{moment:%H:%M}")
    return format_epoch_compact(seconds, language)


def reposted_label(translate: Callable[..., str], language: str, item: QueueItem, now: int) -> str:
    """How often, and when last, an identical re-post was linked to this record."""
    seconds = (item.last_repost_millis or 0) // 1000
    time = posted_label(translate, language, seconds, now)
    # "at" reads only before a bare clock, not before "Yesterday" or a date.
    suffix = "" if local_moment(seconds).date() == local_moment(now).date() else "_earlier"
    if item.repost_count == 1:
        return translate(f"notification_inbox_posted_again{suffix}", time=time)
    key = f"notification_inbox_posted_again_count{suffix}"
    return translate_plural(language, key, f"{key}.plural", item.repost_count, time=time)


def duplicate_reason(
    translate: Callable[..., str], language: str, item: QueueItem, now: int
) -> str:
    """Why a possible duplicate is one, as far as the retained records can say."""
    time = (
        None
        if item.previous_posted is None
        else posted_label(translate, language, item.previous_posted, now)
    )
    if item.origin == "recovered":
        if time is None:
            return translate("notification_inbox_recovered_note")
        return translate("notification_inbox_recovered_seen", time=time)
    if item.origin == "reposted":
        if time is not None and item.previous_same_text and item.previous_status in _CLOSED:
            return translate(f"notification_inbox_reposted_{item.previous_status}", time=time)
        return translate("notification_inbox_reposted_unknown")
    # Recorded before the reason was stored.
    return translate("notification_inbox_uncertain")


def app_icon(app: NotificationApp | None, source: str) -> ft.Control:
    """The source app's own icon, or a generic one."""
    if app is not None and app.icon is not None:
        return ft.Image(src=app.icon, width=24, height=24, border_radius=5, semantics_label=source)
    return ft.Icon(ft.Icons.APPS, size=24, color=ft.Colors.ON_SURFACE_VARIANT)


def source_quote(title: str, body: str, *, lines: int | None) -> ft.Control | None:
    """The captured text, selectable without making its card tappable.

    Selection comes from the surrounding SelectionArea: Flet's selectable
    text always occupies max_lines, which leaves empty lines in the card.
    `lines=None` shows the title and body in full.
    """
    clipped = ft.TextOverflow.CLIP if lines is None else ft.TextOverflow.ELLIPSIS
    content: list[ft.Control] = []
    if title:
        content.append(
            ft.Text(
                title,
                size=13,
                weight=ft.FontWeight.W_600,
                max_lines=None if lines is None else 1,
                overflow=clipped,
            )
        )
    if body:
        content.append(
            ft.Text(
                body,
                size=13,
                color=ft.Colors.ON_SURFACE_VARIANT,
                max_lines=lines,
                overflow=clipped,
            )
        )
    if not content:
        return None
    return ft.Container(
        content=ft.SelectionArea(content=ft.Column(content, spacing=0, tight=True)),
        padding=ft.Padding.only(left=10),
        border=ft.Border.only(left=ft.BorderSide(3, ft.Colors.OUTLINE_VARIANT)),
    )


def rule_heading(
    translate: Callable[..., str],
    name: str | None,
    outcome: Outcome,
    *,
    context: str | None = None,
) -> ft.Row:
    """The rule that decides a notification, prominent, with what it does underneath."""
    lines: list[ft.Control] = [
        ft.Text(
            name or translate("notification_no_rule"),
            size=16,
            weight=ft.FontWeight.W_600,
            italic=name is None,
        )
    ]
    action = _RULE_ACTIONS.get(outcome) if name is not None else None
    detail = translate(action) if action is not None else None
    if context and detail:
        detail = f"{context} · {detail}"
    elif context:
        detail = context
    if detail:
        lines.append(ft.Text(detail, size=12, color=ft.Colors.ON_SURFACE_VARIANT))
    return ft.Row(
        [
            ft.Icon(
                ft.Icons.RULE,
                size=20,
                color=ft.Colors.PRIMARY if name is not None else ft.Colors.ON_SURFACE_VARIANT,
            ),
            ft.Column(lines, spacing=0, tight=True, expand=True),
        ],
        spacing=8,
        vertical_alignment=ft.CrossAxisAlignment.START,
    )


@dataclass(frozen=True)
class CardHandlers:
    """Event handlers; each reads what it acts on from the event control's data."""

    review: Callable
    skip_suggestion: Callable
    skip: Callable
    accept: Callable
    rules: Callable
    ai: Callable | None
    ai_settings: Callable | None
    recover: Callable
    show_duplicates: Callable
    apply_rules: Callable
    split: Callable
    undo: Callable
    delete: Callable
    finish_undo: Callable
    menu_failed: Callable[[], None]


@dataclass(frozen=True)
class ImportLine:
    """What the journal says about an imported entry's transaction."""

    text: str
    found: bool = True


@dataclass(frozen=True)
class CardContext:
    """Facts shared by every card of one render."""

    apps: dict[str, NotificationApp]
    selected: frozenset[str]
    ledger: Ledger | None
    # Drafting replaces the setup entry when AI becomes configured.
    ai_ready: bool = True
    # Android app names and icons arrive after the first list render.
    apps_loaded: bool = True
    # The artwork assigned to accounts and categories, as operation rows show it.
    entity_icon: EntityIcon = no_entity_icon
    # The attached journal, to tell which notifications target another one.
    journal_id: str | None = None
    # By item id; absent while the journal cannot tell.
    imports: dict[int, ImportLine] = field(default_factory=dict)
    # The names an app's rules have now; an unprocessed card names no other rule.
    rule_names: Callable[[str], frozenset[str]] = lambda _: frozenset()

    def rule_name(self, item: QueueItem) -> str | None:
        """The rule a notification was sorted by, unless it was since renamed or deleted."""
        name = item.rule_name
        return name if name and name in self.rule_names(item.app_id) else None


class NotificationCards:
    def __init__(
        self,
        translate: Callable[..., str],
        handlers: CardHandlers,
        *,
        language: Callable[[], str],
        now: Callable[[], int],
    ) -> None:
        self.tr = translate
        self.handlers = handlers
        self.language = language
        self.now = now

    def section(self, title: str, count: int, action: ft.Control | None = None) -> ft.Container:
        """A triage group's heading, with the one action that covers all of it."""
        heading = ft.Row(
            [
                ft.Container(
                    ft.Text(
                        self.tr(title),
                        size=14,
                        weight=ft.FontWeight.W_600,
                        color=ft.Colors.PRIMARY,
                        max_lines=2,
                        overflow=ft.TextOverflow.ELLIPSIS,
                    ),
                    expand=True,
                    expand_loose=True,
                ),
                ft.Text(str(count), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=8,
            expand=True,
        )
        return ft.Container(
            ft.Row(
                [heading, *([action] if action is not None else [])],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=("section", title),
            height=48,
            padding=ft.Padding.only(left=4),
        )

    def card(self, item: QueueItem, context: CardContext) -> ft.Container:
        """An unprocessed notification with the actions that can resolve it.

        The card itself is not tappable; every action is a labelled control.
        """
        selected = item.app_id in context.selected
        app = context.apps.get(item.app_id)
        title = compact_notification_text(item.title)
        body = compact_notification_text(item.body)
        # Many apps title a notification with their own name, which the header shows.
        if body and app is not None and title.casefold() == app.name.strip().casefold():
            title = ""
        sample = item.status in _SAMPLES
        # The open journal's names and duplicates say nothing about another journal.
        elsewhere = targets_elsewhere(item, context.journal_id)
        # Without captured text nothing can be confirmed, mapped or drafted from it.
        textless = sample and item.title is None and item.body is None
        unselected = sample and not textless and not selected
        menu: list[ft.PopupMenuItem] = []
        if item.status in ("ignored", "uncertain") and not textless and not unselected:
            menu.append(
                self._menu_item(
                    ft.Icons.POST_ADD, "notification_inbox_rule", item, self.handlers.rules
                )
            )
        if (
            self.handlers.ai is not None
            and item.status != "saving"
            and selected
            and (item.title is not None or item.body is not None)
        ):
            if context.ai_ready:
                menu.append(
                    self._menu_item(
                        ft.Icons.AUTO_AWESOME, "notification_inbox_ai_short", item, self.handlers.ai
                    )
                )
            elif self.handlers.ai_settings is not None:
                menu.append(
                    self._menu_item(
                        ft.Icons.SETTINGS,
                        "notification_rule_ai_setup_title",
                        item,
                        self.handlers.ai_settings,
                    )
                )
        details: list[ft.Control] = []
        if item.status == "saving":
            details.append(
                info_line(
                    ft.Icons.SYNC_PROBLEM,
                    self.tr("notification_inbox_status_saving"),
                    color=ft.Colors.ERROR,
                    weight=ft.FontWeight.W_600,
                )
            )
        if item.status in ("pending", "saving"):
            if item.draft is not None:
                shown = (
                    replace(context, ledger=None, entity_icon=no_entity_icon)
                    if elsewhere
                    else context
                )
                details.extend(self._draft(item, shown))
            line = journal_line(self.tr, item, context.journal_id)
            if line is not None:
                details.append(line)
        details.extend(self._flags(item, textless=textless, unselected=unselected))
        if item.status == "pending" and context.ledger is not None and not elsewhere:
            duplicates = notification_duplicates(context.ledger, item.draft)
            if duplicates:
                details.append(self._duplicate_row(item, duplicates))
        # An ignored notification involves no money, so its re-posts need no attention.
        if item.status in ("pending", "unmatched", "uncertain") and item.repost_count:
            splittable = selected and (item.title is not None or item.body is not None)
            details.append(self._repost_row(item, splittable=splittable))
        if item.status != "saving":
            if item.body is None and not textless:
                details.append(
                    info_line(ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_body_unavailable"))
                )
            source = self._source(title, body, lines=4 if item.status in _UNDECIDED else 2)
            if source is not None:
                details.append(source)
        rule_name = context.rule_name(item)
        if item.status == "pending" and rule_name:
            details.append(self._rule(rule_name))
        actions = self._actions(item, rule_name, textless=textless, unselected=unselected)
        column: list[ft.Control] = [self._header(item, context, menu)]
        if details:
            column.append(
                ft.Container(
                    ft.Column(
                        details, spacing=6, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
                    ),
                    padding=ft.Padding.only(right=8),
                )
            )
        column.append(actions)
        saving = item.status == "saving"
        return ft.Container(
            content=ft.Column(
                column, spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
            ),
            data=item,
            margin=ft.Margin.only(bottom=8),
            padding=ft.Padding.only(left=12, top=4, right=4, bottom=4),
            border_radius=12,
            bgcolor=ft.Colors.SURFACE,
            border=ft.Border.all(
                2 if saving else 1, ft.Colors.ERROR if saving else ft.Colors.OUTLINE_VARIANT
            ),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def processed_rows(
        self, items: tuple[QueueItem, ...], context: CardContext
    ) -> list[ft.Control]:
        """Records grouped by the day their notification was posted.

        Processed content is erased by design. A tap offers what can still be done.
        """
        rows: list[ft.Control] = []
        today = local_moment(self.now()).date()
        current: date | None = None
        for item in sorted(items, key=lambda entry: (entry.posted, entry.id), reverse=True):
            moment = local_moment(item.posted)
            if moment.date() != current:
                current = moment.date()
                age = (today - current).days
                label = (
                    self.tr("notification_inbox_today")
                    if age == 0
                    else self.tr("notification_inbox_yesterday")
                    if age == 1
                    else format_date_compact(current, self.language())
                )
                rows.append(
                    ft.Container(
                        ft.Text(
                            label,
                            size=12,
                            weight=ft.FontWeight.W_600,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                        ),
                        data=("day", current),
                        padding=ft.Padding.only(left=4, top=12, bottom=4),
                    )
                )
            rows.append(self._processed_row(item, context, f"{moment:%H:%M}"))
        return rows

    def _processed_row(self, item: QueueItem, context: CardContext, clock: str) -> ft.Container:
        # Accepting, skipping and marking as entered are all stored as "skipped".
        outcomes = {
            "accepted": ft.Icons.DONE,
            "entered": ft.Icons.LIBRARY_ADD_CHECK_OUTLINED,
        }
        icons = {
            "imported": ft.Icons.TASK_ALT,
            "skipped": ft.Icons.REMOVE_DONE,
            "expired": ft.Icons.HOURGLASS_DISABLED,
            "cleared": ft.Icons.DELETE_SWEEP_OUTLINED,
        }
        decided = item.decision if item.status == "skipped" else None
        kind = decided if decided in outcomes else item.status
        status = self.tr(f"notification_inbox_status_{kind}")
        color = ft.Colors.PRIMARY if item.status == "imported" else ft.Colors.ON_SURFACE_VARIANT
        app = context.apps.get(item.app_id)
        source = app.name if app is not None else (item.app_id if context.apps_loaded else "")
        outcome = f"{status} · {item.rule_name}" if item.rule_name else status
        lines: list[ft.Control] = [
            ft.Text(
                source,
                size=14,
                weight=ft.FontWeight.W_500,
                max_lines=1,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Row(
                [
                    ft.Icon(
                        outcomes.get(kind, icons[item.status]),
                        size=16,
                        color=color,
                        semantics_label=status,
                    ),
                    ft.Text(outcome, size=12, color=color, expand=True),
                ],
                spacing=6,
            ),
        ]
        if item.status == "imported" and item.import_count > 1:
            lines.append(
                info_line(
                    ft.Icons.WARNING_AMBER,
                    self.tr("notification_processed_twice"),
                    color=ft.Colors.ERROR,
                )
            )
        if item.undoing:
            lines.append(
                info_line(
                    ft.Icons.SYNC_PROBLEM,
                    self.tr("notification_processed_unfinished"),
                    color=ft.Colors.ERROR,
                )
            )
        elif (imported := context.imports.get(item.id)) is not None:
            lines.append(
                ft.Text(imported.text, size=12)
                if imported.found
                else info_line(ft.Icons.LINK_OFF, imported.text)
            )
        row = ft.Row(
            [
                self._app_icon(app, source),
                ft.Column(lines, spacing=2, tight=True, expand=True),
                ft.Text(clock, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        return ft.Container(
            tap_menu(
                row,
                self.tr("item_actions", name=source or item.app_id),
                self._processed_menu(item),
                on_failed=self.handlers.menu_failed,
            ),
            data=item,
            border=ft.Border.only(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)),
        )

    def _processed_menu(self, item: QueueItem) -> list[ft.PopupMenuItem]:
        """What can still be done with this entry."""
        if item.undoing:
            return [
                self._menu_item(
                    ft.Icons.SYNC,
                    "notification_processed_finish_undo",
                    item,
                    self.handlers.finish_undo,
                )
            ]
        menu: list[ft.PopupMenuItem] = []
        if item.status == "skipped":
            menu.append(
                self._menu_item(
                    ft.Icons.UNDO, "notification_processed_undo", item, self.handlers.undo
                )
            )
        elif item.status == "imported" and item.transaction_fingerprint is not None:
            menu.append(
                self._menu_item(
                    ft.Icons.UNDO, "notification_processed_undo_import", item, self.handlers.undo
                )
            )
        elif item.status == "imported":
            # Said in place, so the missing action does not look like a fault.
            menu.append(
                ft.PopupMenuItem(
                    content=ft.Row(
                        [
                            ft.Icon(ft.Icons.UNDO),
                            ft.Column(
                                [
                                    ft.Text(self.tr("notification_processed_undo_import")),
                                    ft.Text(self.tr("notification_processed_unrecorded"), size=12),
                                ],
                                spacing=0,
                                tight=True,
                                expand=True,
                            ),
                        ],
                        spacing=12,
                    ),
                    disabled=True,
                )
            )
        menu.append(
            self._menu_item(
                ft.Icons.DELETE_OUTLINE,
                "notification_processed_delete",
                item,
                self.handlers.delete,
            )
        )
        return menu

    def _app_icon(self, app: NotificationApp | None, source: str) -> ft.Control:
        return app_icon(app, source)

    def _posted(self, seconds: int) -> str:
        return posted_label(self.tr, self.language(), seconds, self.now())

    def _header(
        self, item: QueueItem, context: CardContext, menu: list[ft.PopupMenuItem]
    ) -> ft.Control:
        app = context.apps.get(item.app_id)
        source = app.name if app is not None else (item.app_id if context.apps_loaded else "")
        controls: list[ft.Control] = [
            self._app_icon(app, source),
            ft.Text(
                source,
                size=14,
                weight=ft.FontWeight.W_600,
                max_lines=1,
                expand=True,
                overflow=ft.TextOverflow.ELLIPSIS,
            ),
            ft.Text(self._posted(item.posted), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ]
        if menu:
            controls.append(
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_VERT,
                    icon_size=20,
                    menu_position=ft.PopupMenuPosition.UNDER,
                    tooltip=self.tr("item_actions", name=source),
                    items=menu,
                )
            )
        return ft.Container(
            ft.Row(controls, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            height=48,
            padding=None if menu else ft.Padding.only(right=8),
        )

    def _menu_item(
        self, icon: ft.IconData, key: str, item: QueueItem, handler: Callable
    ) -> ft.PopupMenuItem:
        return menu_item(icon, self.tr(key), data=item, on_click=handler)

    def _draft(self, item: QueueItem, context: CardContext) -> list[ft.Control]:
        draft = item.draft or {}
        errors = describe_draft_errors(self.tr, draft) if item.status == "pending" else []
        return draft_lines(
            self.tr,
            self.language(),
            draft,
            context.ledger,
            posted=item.posted,
            entity_icon=context.entity_icon,
            problems=[
                info_line(
                    ft.Icons.ERROR_OUTLINE,
                    error,
                    color=ft.Colors.ERROR,
                    weight=ft.FontWeight.W_600,
                )
                for error in errors
            ],
        )

    def _flags(self, item: QueueItem, *, textless: bool, unselected: bool) -> list[ft.Control]:
        flags: list[ft.Control] = []
        if item.stale_rule:
            flags.append(
                info_line(
                    ft.Icons.UPDATE,
                    self.tr("notification_inbox_stale_rule"),
                    color=ft.Colors.TERTIARY,
                )
            )
        # A possible duplicate's own reason says more, and older versions flagged them all.
        if item.changed and item.status != "uncertain":
            flags.append(
                info_line(
                    ft.Icons.SYNC_PROBLEM,
                    self.tr("notification_inbox_changed_source"),
                    color=ft.Colors.TERTIARY,
                )
            )
        if item.status == "pending" and item.first_seen + PENDING_AGE - self.now() <= 7 * DAY:
            flags.append(
                info_line(
                    ft.Icons.HOURGLASS_BOTTOM,
                    self.tr("notification_inbox_expiring"),
                    color=ft.Colors.ERROR,
                )
            )
        if item.status == "uncertain":
            flags.append(
                info_line(
                    ft.Icons.WARNING_AMBER,
                    duplicate_reason(self.tr, self.language(), item, self.now()),
                    color=ft.Colors.TERTIARY,
                )
            )
        elif item.status in ("pending", "unmatched", "ignored"):
            note = self._origin_note(item)
            if note is not None:
                flags.append(note)
        if unselected:
            flags.append(
                info_line(ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_not_selected"))
            )
        if textless:
            flags.append(
                info_line(ft.Icons.INFO_OUTLINE, self.tr("notification_inbox_body_unavailable"))
            )
        return flags

    def _origin_note(self, item: QueueItem) -> ft.Control | None:
        """What a suggestion or sample that is not a plain first sighting follows."""
        if item.origin == "recovered":
            return info_line(
                ft.Icons.RESTORE,
                self.tr("notification_inbox_recovered_note"),
                color=ft.Colors.TERTIARY,
            )
        # A forgotten earlier record cannot be named.
        if item.origin != "reposted" or item.previous_posted is None:
            return None
        time = self._posted(item.previous_posted)
        if item.previous_same_text:
            return info_line(ft.Icons.REPEAT, self.tr("notification_inbox_same_text", time=time))
        # An out-of-order arrival replaced nothing.
        if item.previous_posted > item.posted:
            return None
        return info_line(ft.Icons.SWAP_HORIZ, self.tr("notification_inbox_replaced", time=time))

    def _repost_row(self, item: QueueItem, *, splittable: bool) -> ft.Control:
        """Linked re-posts; tapping offers to add one as a separate purchase."""
        label = reposted_label(self.tr, self.language(), item, self.now())
        if not splittable:
            return info_line(ft.Icons.REPEAT, label)
        color = ft.Colors.ON_SURFACE_VARIANT
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.REPEAT, size=20, color=color),
                    ft.Text(label, color=color, weight=ft.FontWeight.W_600, expand=True),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=color),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=item,
            on_click=self.handlers.split,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=14),
            border_radius=8,
            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGHEST,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _duplicate_row(self, item: QueueItem, matches: tuple[DuplicateMatch, ...]) -> ft.Container:
        color = ft.Colors.ON_TERTIARY_CONTAINER
        return ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.CONTENT_COPY, size=20, color=color),
                    ft.Text(
                        self.tr("notification_duplicate_possible"),
                        color=color,
                        weight=ft.FontWeight.W_600,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=color),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            data=(item, matches),
            on_click=self.handlers.show_duplicates,
            ink=True,
            padding=ft.Padding.symmetric(horizontal=10, vertical=14),
            border_radius=8,
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )

    def _source(self, title: str, body: str, *, lines: int) -> ft.Control | None:
        return source_quote(title, body, lines=lines)

    def _rule(self, name: str) -> ft.Row:
        color = ft.Colors.ON_SURFACE_VARIANT
        return ft.Row(
            [
                ft.Icon(ft.Icons.RULE, size=16, color=color),
                ft.Text(self.tr("notification_inbox_rule_label"), size=12, color=color),
                ft.Text(
                    name,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    max_lines=1,
                    expand=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=6,
        )

    def _actions(
        self, item: QueueItem, rule_name: str | None, *, textless: bool, unselected: bool
    ) -> ft.Row:
        """One end-aligned row: at most one prominent action beside a quiet one."""
        skip = ft.TextButton(
            self.tr("notification_inbox_skip"),
            data=item,
            on_click=self.handlers.skip,
        )
        controls: list[ft.Control]
        if item.status == "saving":
            controls = [
                ft.FilledButton(
                    self.tr("notification_inbox_recover_short"),
                    icon=ft.Icons.HISTORY,
                    data=item,
                    on_click=self.handlers.recover,
                )
            ]
        elif item.status == "pending":
            incomplete = bool(describe_draft_errors(self.tr, item.draft))
            skip.on_click = self.handlers.skip_suggestion
            controls = [
                skip,
                ft.FilledButton(
                    self.tr(
                        "notification_inbox_complete_short"
                        if incomplete
                        else "notification_inbox_review_short"
                    ),
                    icon=ft.Icons.EDIT_NOTE if incomplete else ft.Icons.FACT_CHECK,
                    data=item,
                    on_click=self.handlers.review,
                ),
            ]
        elif textless:
            controls = [skip]
        elif item.status == "uncertain":
            controls = [
                skip,
                ft.FilledTonalButton(
                    self.tr("notification_inbox_apply_rules"),
                    icon=ft.Icons.PLAYLIST_ADD_CHECK,
                    data=item,
                    on_click=self.handlers.apply_rules,
                    disabled=unselected,
                ),
            ]
        elif item.status == "ignored" and not unselected:
            return ft.Row(
                [
                    self._ignored_by(rule_name),
                    ft.FilledTonalButton(
                        self.tr("notification_inbox_accept"),
                        icon=ft.Icons.DONE,
                        data=item,
                        on_click=self.handlers.accept,
                    ),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )
        else:
            controls = [
                skip,
                ft.FilledTonalButton(
                    self.tr("notification_inbox_rule"),
                    icon=ft.Icons.POST_ADD,
                    data=item,
                    on_click=self.handlers.rules,
                    disabled=unselected,
                ),
            ]
        return ft.Row(
            controls,
            alignment=ft.MainAxisAlignment.END,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            wrap=True,
            spacing=8,
        )

    def _ignored_by(self, rule_name: str | None) -> ft.Control:
        status = self.tr("notification_inbox_status_ignored")
        return ft.Row(
            [
                ft.Icon(
                    ft.Icons.VISIBILITY_OFF_OUTLINED,
                    size=18,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                    semantics_label=status,
                ),
                ft.Text(
                    rule_name or status,
                    size=12,
                    weight=ft.FontWeight.W_600,
                    max_lines=2,
                    expand=True,
                    overflow=ft.TextOverflow.ELLIPSIS,
                ),
            ],
            spacing=6,
            expand=True,
        )
