"""First-run setup assistant: folder, accounts, categories, review and finish.

The assistant owns its draft and screens only. Folder access, journal writes,
preferences and navigation stay with the host view.
"""

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import Protocol

import flet as ft
from babel.core import UnknownLocaleError
from babel.numbers import get_currency_name

from app.domain.journals import JournalRef
from app.domain.ledger import LedgerError, currency_code, display_name, money
from app.domain.setup import (
    COUNTED_STEPS,
    DRAFT_STEPS,
    DraftAccount,
    DraftCategory,
    FolderFinding,
    SetupInvalid,
    SetupIssue,
    SetupPlan,
    SetupState,
    SetupStatus,
    SetupStep,
    build_setup,
    candidate_digest,
    chosen_counts,
    default_draft,
    item_name,
    resume_step,
    validate_setup,
)
from app.domain.setup_presets import preset_label_key
from app.domain.storage import ConflictError
from app.journal import Journal
from app.localization import LANGUAGES, localized_error, translate, translate_plural
from app.ui.datetime_fields import DateTimeFields
from app.ui.dialogs import EditorDialog, show_dialog
from app.ui.fields import FieldSurface

logger = logging.getLogger(__name__)

PANEL_WIDTH = 600
NO_FEE_CATEGORY = "none"


class SetupHost(Protocol):
    """What the assistant needs from the application view."""

    @property
    def page(self) -> ft.Page: ...
    @property
    def language(self) -> str: ...
    @property
    def journal(self) -> Journal | None: ...
    @property
    def notification_supported(self) -> bool: ...
    @property
    def notification_opted_in(self) -> bool: ...
    def tr(self, key: str, **values: object) -> str: ...
    def setup_language_choice(self) -> str: ...
    async def setup_set_language(self, value: str) -> None: ...
    def setup_android(self) -> bool: ...
    def setup_compact(self) -> bool: ...
    def setup_today(self) -> date: ...
    def setup_timestamp(self) -> str: ...
    def setup_zones(self) -> tuple[str, str | None]: ...
    def setup_folder_name(self) -> str: ...
    def setup_journal_name(self) -> str: ...
    async def setup_pick(self, intent: str) -> JournalRef | None: ...
    async def setup_open(self, ref: JournalRef) -> str | None: ...
    async def setup_folder_state(self) -> tuple[FolderFinding, str]: ...
    async def setup_reload(self) -> None: ...
    async def setup_create(self, candidate: str, expected_source: str) -> None: ...
    async def setup_publish_fees(self, branches: tuple[str, ...], default: str) -> bool: ...
    async def setup_save(self, state: SetupState) -> bool: ...
    async def setup_set_notification_import(self, enabled: bool) -> None: ...
    def setup_close(self, destination: str) -> None: ...
    def setup_redraw(self) -> None: ...


class SetupWizard(ft.Container):
    def __init__(self, host: SetupHost, state: SetupState, *, currency: str | None) -> None:
        super().__init__(expand=True)
        self.host = host
        self.currency = currency
        self.state = state
        self.step = state.step
        self.draft = state.draft or default_draft(currency)
        self.finding: FolderFinding | None = None
        self.problem = ""
        self.intent: str | None = None
        self.notice = ""
        self.error = ""
        self.uncertain = False
        self.busy = False
        self.records = False
        self.save_failed = False
        self.fees_failed = False
        self.return_to_review = False
        self.show_categories = False
        self.issues: tuple[SetupIssue, ...] = ()
        self.notifications = host.notification_opted_in
        self.width_value: float | None = None
        self.compact = True
        self.created: tuple[int, int] = (0, 0)
        self.main_currency = ft.TextField(
            value=self.draft.main_currency,
            capitalization=ft.TextCapitalization.CHARACTERS,
            width=200,
            on_change=self._currency_typed,
            on_blur=self._currency_committed,
            on_submit=self._currency_committed,
        )
        # Kept, so that drawing the step again leaves the field as the client has it.
        self.main_currency_box = FieldSurface(self.main_currency)
        self.start_field: DateTimeFields | None = None
        self.group_counts: dict[bool, ft.Text] = {}
        self.fee_block = ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.header = ft.Column(spacing=8)
        self.body = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        self.actions = ft.Row(spacing=8)
        self.action_divider = ft.Divider(height=1)
        self.action_bar = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=8), content=self.actions
        )
        self.frame = ft.Column(
            expand=True,
            spacing=0,
            controls=[
                ft.Container(
                    padding=ft.Padding.only(left=20, right=20, top=16, bottom=8),
                    content=self.header,
                ),
                ft.Column(
                    expand=True,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Container(
                            padding=ft.Padding.symmetric(horizontal=20, vertical=8),
                            content=self.body,
                        )
                    ],
                ),
                self.action_divider,
                self.action_bar,
            ],
        )
        self.content = self.frame

    def tr(self, key: str, **values: object) -> str:
        return self.host.tr(key, **values)

    def label(self, key: str) -> str:
        return translate(self.host.language, preset_label_key(key))

    # Lifecycle -----------------------------------------------------------------

    async def start(self) -> None:
        """Classify the current folder and continue where an earlier run stopped."""
        journal = self.host.journal
        if journal is not None:
            await self._classify()
        source = journal.source if journal is not None and journal.ready else None
        step, discarded = resume_step(self.state, source)
        recovered = step == SetupStep.EXTRAS and self.state.step in DRAFT_STEPS
        if discarded:
            self.notice = self.tr("setup_draft_discarded")
            self.draft = default_draft(self.currency)
        if step in DRAFT_STEPS and self.finding not in {FolderFinding.NEW, FolderFinding.TRACES}:
            step = SetupStep.FOLDER
        if recovered:
            await self._publish_recovered_fees()
        if step == SetupStep.EXTRAS and not self.host.setup_android():
            step = SetupStep.DONE
        if step in {SetupStep.EXTRAS, SetupStep.DONE}:
            self.records = self.state.candidate is None and bool(source)
            self.created = self._journal_counts()
        self.step = step
        self.state = replace(self.state, step=step, draft=self.draft, candidate=None)
        self.render()

    def apply_layout(self, width: float | None, compact: bool) -> None:
        self.width_value = width
        self.compact = compact
        if compact:
            self.content = self.frame
            self.frame.expand = True
            self.padding = None
            return
        panel = ft.Container(
            width=min(PANEL_WIDTH, max(320, (width or PANEL_WIDTH) - 48)),
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=self.frame,
        )
        self.padding = ft.Padding.symmetric(vertical=24)
        self.content = ft.Row([panel], alignment=ft.MainAxisAlignment.CENTER)

    def relabel(self) -> None:
        if self.start_field is not None:
            self.start_field.set_language(self.host.language)
            self.start_field.occurred.label = self.tr("setup_start_date")
        self.render()

    def back(self) -> bool:
        """Android Back: returns False to let the system handle it."""
        if self.busy:
            return True
        if self.step == SetupStep.FOLDER:
            if not self.state.manual:
                return False
            self.host.page.run_task(self._leave)
            return True
        if self.step in {SetupStep.EXTRAS, SetupStep.DONE}:
            self.host.page.run_task(self._finish, "home")
            return True
        self.host.page.run_task(self._go_back)
        return True

    # Rendering -----------------------------------------------------------------

    def render(self) -> None:
        renderers: dict[SetupStep, Callable[[], None]] = {
            SetupStep.FOLDER: self._render_folder,
            SetupStep.ACCOUNTS: self._render_accounts,
            SetupStep.CATEGORIES: self._render_categories,
            SetupStep.REVIEW: self._render_review,
            SetupStep.EXTRAS: self._render_extras,
            SetupStep.DONE: self._render_done,
        }
        self.group_counts = {}
        renderers[self.step]()
        self._render_header()
        if self.save_failed:
            self.body.controls.insert(
                0, ft.Text(self.tr("setup_save_failed"), color=ft.Colors.ERROR, size=12)
            )

    def _render_header(self) -> None:
        titles = {
            SetupStep.FOLDER: "setup_title_folder",
            SetupStep.ACCOUNTS: "setup_title_accounts",
            SetupStep.CATEGORIES: "setup_title_categories",
            SetupStep.REVIEW: "setup_title_review",
            SetupStep.EXTRAS: "setup_title_extras",
            SetupStep.DONE: "setup_title_done",
        }
        title = ft.Text(self.tr(titles[self.step]), size=22, weight=ft.FontWeight.W_600)
        controls: list[ft.Control] = [title]
        if self.step in DRAFT_STEPS:
            controls = [
                ft.Row(
                    [
                        ft.Container(content=title, expand=True),
                        self._button("setup_skip_all", self._skip_all_clicked),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
        if self.step == SetupStep.FOLDER:
            controls = [
                ft.Row(
                    [
                        ft.Container(content=title, expand=True),
                        FieldSurface(
                            ft.Dropdown(
                                width=150,
                                value=self.host.setup_language_choice(),
                                options=[
                                    ft.DropdownOption(
                                        key="system", text=self.tr("language_system")
                                    ),
                                    *[
                                        ft.DropdownOption(
                                            key=code, text=translate(code, "language_name")
                                        )
                                        for code in LANGUAGES
                                    ],
                                ],
                                tooltip=self.tr("language"),
                                on_select=self._language_selected,
                            )
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                )
            ]
        if self.step in COUNTED_STEPS:
            number = COUNTED_STEPS.index(self.step) + 1
            text = self.tr("setup_step", number=number, total=len(COUNTED_STEPS))
            controls += [
                ft.Text(text, size=13, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.ProgressBar(
                    value=number / len(COUNTED_STEPS),
                    semantics_label=self.tr(titles[self.step]),
                    semantics_value=text,
                    border_radius=4,
                ),
            ]
        self.header.controls = controls

    def _button(
        self, key: str, handler: Callable[[ft.Event], object], *, primary: bool = False
    ) -> ft.Control:
        if primary:
            return ft.FilledButton(self.tr(key), on_click=handler, disabled=self.busy)
        return ft.TextButton(self.tr(key), on_click=handler, disabled=self.busy)

    def _set_actions(self, left: list[ft.Control], right: list[ft.Control]) -> None:
        self.actions.controls = [*left, ft.Container(expand=True), *right]
        self.action_divider.visible = self.action_bar.visible = bool(left or right)

    def _notice(
        self, text: str, *, icon: ft.IconData, color: ft.ColorValue | None = None
    ) -> ft.Row:
        return ft.Row(
            [
                ft.Icon(icon, color=color or ft.Colors.PRIMARY, size=22),
                ft.Text(text, expand=True, selectable=True),
            ],
            vertical_alignment=ft.CrossAxisAlignment.START,
        )

    def _folder_tile(self, intent: str, icon: ft.IconData) -> ft.Card:
        return ft.Card(
            elevation=0,
            margin=0,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            shape=ft.RoundedRectangleBorder(radius=12),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=ft.ListTile(
                leading=ft.Icon(icon, color=ft.Colors.PRIMARY),
                title=ft.Text(self.tr(f"setup_{intent}_records")),
                subtitle=ft.Text(self.tr(f"setup_{intent}_records_help")),
                data=intent,
                on_click=self._pick_clicked,
                disabled=self.busy,
                shape=ft.RoundedRectangleBorder(radius=12),
                min_height=72,
            ),
        )

    def _render_folder(self) -> None:
        folder = self.host.setup_folder_name()
        rule = "setup_folder_rule_android" if self.host.setup_android() else "setup_folder_rule"
        controls: list[ft.Control] = []
        if self.notice:
            controls.append(self._notice(self.notice, icon=ft.Icons.INFO_OUTLINE))
        controls.append(ft.Text(self.tr("setup_folder_intro")))
        right: list[ft.Control] = []
        left: list[ft.Control] = [self._button("setup_skip_all", self._skip_all_clicked)]
        if self.finding is None:
            controls += [
                self._folder_tile("new", ft.Icons.CREATE_NEW_FOLDER_OUTLINED),
                self._folder_tile("existing", ft.Icons.FOLDER_OPEN_OUTLINED),
                self._notice(self.tr(rule), icon=ft.Icons.INFO_OUTLINE),
            ]
            if self.busy:
                controls.append(ft.ProgressBar())
            self._set_actions(left, right)
            self.body.controls = controls
            return
        change = ft.TextButton(
            self.tr("setup_change_folder"),
            icon=ft.Icons.FOLDER_OPEN_OUTLINED,
            data=self.intent or "new",
            on_click=self._pick_clicked,
            disabled=self.busy,
        )
        if self.finding == FolderFinding.NEW:
            key = "setup_folder_unexpected" if self.intent == "existing" else "setup_folder_new"
            controls.append(
                self._notice(self.tr(key, folder=folder), icon=ft.Icons.CHECK_CIRCLE_OUTLINE)
            )
            right.append(
                self._button(
                    "setup_start_here" if self.intent == "existing" else "setup_next",
                    self._new_records_clicked,
                    primary=True,
                )
            )
        elif self.finding == FolderFinding.RECORDS:
            controls += [
                self._notice(
                    self.tr("setup_folder_records", folder=folder),
                    icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
                ),
                ft.Text(self._records_summary()),
                ft.Text(self.tr("setup_folder_records_body")),
            ]
            right.append(
                self._button("setup_open_records", self._open_records_clicked, primary=True)
            )
        elif self.finding == FolderFinding.TRACES:
            controls.append(
                self._notice(
                    self.tr("setup_folder_traces"),
                    icon=ft.Icons.WARNING_AMBER,
                    color=ft.Colors.ERROR,
                )
            )
            controls.append(
                ft.Row(
                    [self._button("setup_create_here", self._new_records_clicked)],
                    alignment=ft.MainAxisAlignment.START,
                )
            )
            right.append(self._button("setup_check_again", self._check_again_clicked, primary=True))
        else:
            controls += [
                self._notice(
                    self.tr("setup_folder_problem"),
                    icon=ft.Icons.ERROR_OUTLINE,
                    color=ft.Colors.ERROR,
                ),
                ft.Text(self.problem, selectable=True, size=13),
            ]
            right.append(self._button("setup_open_app", self._open_app_clicked, primary=True))
        controls.append(ft.Row([change], alignment=ft.MainAxisAlignment.START))
        if self.busy:
            controls.append(ft.ProgressBar())
        self.body.controls = controls
        self._set_actions(left, right)

    def _records_summary(self) -> str:
        journal = self.host.journal
        if journal is None:
            return ""
        ledger = journal.ledger
        return " · ".join(
            translate_plural(
                self.host.language, f"setup_count_{kind}", f"setup_count_{kind}.plural", count
            )
            for kind, count in (
                ("accounts", len(ledger.accounts)),
                ("categories", len(ledger.categories)),
                ("transactions", len(ledger.transactions)),
            )
        )

    def _issue_text(self, field: str, index: int) -> str | None:
        for issue in self.issues:
            if issue.field == field and issue.index == index:
                if issue.problem == "duplicate":
                    return self.tr(
                        "setup_issue_duplicate_account"
                        if field == "accounts"
                        else "setup_issue_duplicate_category"
                    )
                return self.tr(f"setup_issue_{issue.problem}")
        return None

    def _currency_hint(self, code: str) -> str | None:
        try:
            currency = currency_code(code)
            name = get_currency_name(currency, locale=self.host.language)
        except (LedgerError, UnknownLocaleError, ValueError):
            return None
        return None if name == currency else name

    @staticmethod
    def _check_row(
        checkbox: ft.Checkbox, name: str, detail: ft.Text | None, edit: ft.IconButton | None
    ) -> ft.Control:
        """A whole-row checkbox; its edit button stays a separate, separately announced target."""
        tile = ft.MergeSemantics(
            content=ft.ListTile(
                leading=checkbox,
                title=ft.Text(name),
                subtitle=detail,
                toggle_inputs=True,
                content_padding=ft.Padding.only(left=4, right=8),
                shape=ft.RoundedRectangleBorder(radius=8),
            )
        )
        if edit is None:
            return tile
        return ft.Row(
            [ft.Container(content=tile, expand=True), edit],
            spacing=0,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )

    def _render_accounts(self) -> None:
        self.main_currency.label = self.tr("setup_main_currency")
        self.main_currency.value = self.draft.main_currency
        self.main_currency.helper = self._currency_hint(self.draft.main_currency or "")
        self.main_currency.error = (
            self.tr("setup_issue_currency")
            if any(issue.field == "main_currency" for issue in self.issues)
            else None
        )
        rows: list[ft.Control] = []
        for index, account in enumerate(self.draft.accounts):
            currency = self.draft.account_currency(account)
            issue = self._issue_text("accounts", index)
            if issue:
                detail = ft.Text(issue, color=ft.Colors.ERROR)
            else:
                if account.balance.strip():
                    amount = account.balance.strip()
                    value = (
                        self.tr("setup_account_owes", amount=amount)
                        if account.liability
                        else amount
                    )
                else:
                    value = self.tr(
                        "setup_account_owe" if account.liability else "setup_account_no_balance"
                    )
                detail = ft.Text(f"{currency} · {value}" if currency else value)
            name = item_name(account, self.label)
            rows.append(
                self._check_row(
                    ft.Checkbox(value=account.selected, data=index, on_change=self._account_ticked),
                    name,
                    detail,
                    ft.IconButton(
                        icon=ft.Icon(
                            ft.Icons.EDIT_OUTLINED,
                            semantics_label=self.tr("setup_edit_named", name=name),
                        ),
                        tooltip=self.tr("setup_edit_named", name=name),
                        data=index,
                        on_click=self._edit_account_clicked,
                    ),
                )
            )
        self.body.controls = [
            ft.Text(self.tr("setup_accounts_intro")),
            self.main_currency_box,
            ft.Column(rows, spacing=0),
            ft.Row(
                [
                    ft.TextButton(
                        self.tr("setup_add_account"),
                        icon=ft.Icons.ADD,
                        on_click=self._add_account_clicked,
                    )
                ]
            ),
        ]
        self._set_actions(
            [self._button("setup_back", self._back_clicked)],
            [
                self._button("setup_skip", self._skip_clicked),
                self._button(self._next_key(), self._next_clicked, primary=True),
            ],
        )

    def _next_key(self) -> str:
        return "setup_to_review" if self.return_to_review else "setup_next"

    def _group_title(self, income: bool) -> str:
        items = [
            item
            for item in self.draft.categories
            if item.income == income and (self.draft.recommended or item.preset is None)
        ]
        return self.tr(
            "setup_income_group" if income else "setup_spending_group",
            chosen=sum(item.selected for item in items),
            total=len(items),
        )

    def _refresh_fee_block(self) -> None:
        """One picker for the fee category; hidden while no spending category is chosen."""
        chosen = [
            (index, item) for index, item in self.draft.chosen_categories() if not item.income
        ]
        self.fee_block.visible = bool(chosen)
        if not chosen:
            self.fee_block.controls = []
            return
        picked = self.draft.chosen_fee_category()
        self.fee_block.controls = [
            ft.Text(self.tr("setup_fee_title"), size=16, weight=ft.FontWeight.W_500),
            ft.Row(
                [
                    FieldSurface(
                        ft.Dropdown(
                            expand=True,
                            label=self.tr("setup_fee_label"),
                            value=NO_FEE_CATEGORY if picked is None else str(picked),
                            options=[
                                *(
                                    ft.DropdownOption(
                                        key=str(index), text=item_name(item, self.label)
                                    )
                                    for index, item in chosen
                                ),
                                ft.DropdownOption(
                                    key=NO_FEE_CATEGORY, text=self.tr("setup_fee_none")
                                ),
                            ],
                            on_select=self._fee_selected,
                        )
                    )
                ]
            ),
            ft.Text(self.tr("setup_fee_help"), size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ]

    def _render_categories(self) -> None:
        mode = ft.SegmentedButton(
            segments=[
                ft.Segment(
                    value="recommended", label=ft.Text(self.tr("setup_categories_recommended"))
                ),
                ft.Segment(value="empty", label=ft.Text(self.tr("setup_categories_empty"))),
            ],
            selected={"recommended" if self.draft.recommended else "empty"},
            on_change=self._category_mode_changed,
        )
        controls: list[ft.Control] = [
            ft.Row([ft.Card(content=mode)]),
            ft.Text(
                self.tr(
                    "setup_categories_intro"
                    if self.draft.recommended
                    else "setup_categories_empty_intro"
                )
            ),
        ]
        for income in (False, True):
            count = ft.Text(
                self._group_title(income), size=16, weight=ft.FontWeight.W_500, expand=True
            )
            self.group_counts[income] = count
            items = [
                (index, item)
                for index, item in enumerate(self.draft.categories)
                if item.income == income and (self.draft.recommended or item.preset is None)
            ]
            all_selected = bool(items) and all(item.selected for _index, item in items)
            header: list[ft.Control] = [count]
            if items:
                header.append(
                    ft.TextButton(
                        self.tr("setup_untick_all" if all_selected else "setup_tick_all"),
                        data=(income, not all_selected),
                        on_click=self._tick_group_clicked,
                    )
                )
            rows: list[ft.Control] = []
            for index, item in items:
                issue = self._issue_text("categories", index)
                name = item_name(item, self.label)
                rows.append(
                    self._check_row(
                        ft.Checkbox(
                            value=item.selected, data=index, on_change=self._category_ticked
                        ),
                        name,
                        ft.Text(issue, color=ft.Colors.ERROR) if issue else None,
                        None
                        if item.preset
                        else ft.IconButton(
                            icon=ft.Icon(
                                ft.Icons.EDIT_OUTLINED,
                                semantics_label=self.tr("setup_edit_named", name=name),
                            ),
                            tooltip=self.tr("setup_edit_named", name=name),
                            data=index,
                            on_click=self._edit_category_clicked,
                        ),
                    )
                )
            controls += [
                ft.Row(header, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Column(rows, spacing=0),
                ft.Row(
                    [
                        ft.TextButton(
                            self.tr("setup_add_income" if income else "setup_add_spending"),
                            icon=ft.Icons.ADD,
                            data=income,
                            on_click=self._add_category_clicked,
                        )
                    ]
                ),
            ]
            if not income:
                self._refresh_fee_block()
                controls.append(self.fee_block)
        self.body.controls = controls
        self._set_actions(
            [self._button("setup_back", self._back_clicked)],
            [
                self._button("setup_skip", self._skip_clicked),
                self._button(self._next_key(), self._next_clicked, primary=True),
            ],
        )

    def _review_section(self, title: str, lines: list[str], step: SetupStep) -> ft.Control:
        return ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(title, size=16, weight=ft.FontWeight.W_500, expand=True),
                        ft.TextButton(
                            self.tr("setup_edit"), data=step, on_click=self._edit_step_clicked
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                *[ft.Text(line) for line in lines],
            ],
            spacing=4,
        )

    def _render_review(self) -> None:
        accounts = [item for _index, item in self.draft.chosen_accounts()]
        categories = [item for _index, item in self.draft.chosen_categories()]
        account_lines = [
            " · ".join(
                part
                for part in (
                    item_name(item, self.label),
                    self.draft.account_currency(item),
                    (
                        self.tr("setup_account_owes", amount=item.balance.strip())
                        if item.liability
                        else item.balance.strip()
                    )
                    if item.balance.strip()
                    else "",
                )
                if part
            )
            for item in accounts
        ] or [self.tr("setup_review_none")]
        _accounts, spending, income = chosen_counts(self.draft)
        category_lines = (
            [self.tr("setup_review_categories_summary", spending=spending, income=income)]
            if categories
            else [self.tr("setup_review_none")]
        )
        if categories:
            fee = self.draft.chosen_fee_category()
            category_lines.append(
                self.tr("setup_review_fees", name=item_name(self.draft.categories[fee], self.label))
                if fee is not None
                else self.tr("setup_review_fees_none")
            )
        toggle: list[ft.Control] = []
        if categories:
            toggle.append(
                ft.Row(
                    [
                        ft.TextButton(
                            self.tr("setup_hide" if self.show_categories else "setup_show"),
                            icon=ft.Icons.EXPAND_LESS
                            if self.show_categories
                            else ft.Icons.EXPAND_MORE,
                            on_click=self._toggle_categories_clicked,
                        )
                    ]
                )
            )
            if self.show_categories:
                toggle.append(
                    ft.Text(", ".join(item_name(item, self.label) for item in categories))
                )
        if self.start_field is None:
            zone, device_zone = self.host.setup_zones()
            self.start_field = DateTimeFields(
                self.host.language,
                zone,
                self.draft.start or self.host.setup_today(),
                device_zone=device_zone,
                compact=True,
                show_accounting_date=True,
            )
            self.start_field.occurred.label = self.tr("setup_start_date")
        controls: list[ft.Control] = [
            ft.Text(self.tr("setup_review_target", folder=self.host.setup_folder_name())),
            self._review_section(
                self.tr("setup_review_accounts", count=len(accounts)),
                account_lines,
                SetupStep.ACCOUNTS,
            ),
            self._review_section(
                self.tr("setup_review_categories", count=len(categories)),
                category_lines,
                SetupStep.CATEGORIES,
            ),
            *toggle,
        ]
        empty = not accounts and not categories
        if not empty:
            controls += [self.start_field, ft.Text(self.tr("setup_start_help"), size=12)]
        controls.append(ft.Text(self.tr("setup_review_notice")))
        if self.busy:
            controls.append(
                ft.Row([ft.ProgressRing(width=20, height=20), ft.Text(self.tr("setup_creating"))])
            )
        if self.error:
            controls.append(
                self._notice(self.error, icon=ft.Icons.ERROR_OUTLINE, color=ft.Colors.ERROR)
            )
        self.body.controls = controls
        if self.uncertain:
            primary = self._button(
                "setup_check_continue", self._check_continue_clicked, primary=True
            )
        else:
            primary = self._button(
                "setup_continue_empty" if empty else "setup_create",
                self._create_clicked,
                primary=True,
            )
        self._set_actions([self._button("setup_back", self._back_clicked)], [primary])

    def _fees_notice(self) -> list[ft.Control]:
        if not self.fees_failed:
            return []
        return [
            self._notice(
                self.tr("setup_fees_not_saved"), icon=ft.Icons.ERROR_OUTLINE, color=ft.Colors.ERROR
            )
        ]

    def _render_extras(self) -> None:
        switch = ft.Switch(value=self.notifications, on_change=self._notifications_changed)
        self.body.controls = [
            *self._fees_notice(),
            ft.MergeSemantics(
                content=ft.ListTile(
                    title=ft.Text(self.tr("setup_notifications_title")),
                    subtitle=ft.Text(self.tr("setup_notifications_experimental")),
                    trailing=switch,
                    toggle_inputs=True,
                    content_padding=0,
                    shape=ft.RoundedRectangleBorder(radius=8),
                )
            ),
            ft.Text(self.tr("setup_notifications_body")),
            ft.Divider(),
            ft.Text(self.tr("setup_ai_title"), size=16, weight=ft.FontWeight.W_500),
            ft.Text(self.tr("setup_ai_body")),
        ]
        self._set_actions([], [self._button("setup_next", self._extras_next_clicked, primary=True)])

    def _journal_counts(self) -> tuple[int, int]:
        journal = self.host.journal
        if journal is None or not journal.ready:
            return 0, 0
        return len(journal.ledger.accounts), len(journal.ledger.categories)

    def _render_done(self) -> None:
        accounts, categories = self.created
        if self.records:
            summary = self.tr("setup_done_records")
        elif accounts or categories:
            summary = self.tr(
                "setup_done_created",
                name=self.host.setup_journal_name(),
                accounts=translate_plural(
                    self.host.language,
                    "setup_count_accounts",
                    "setup_count_accounts.plural",
                    accounts,
                ),
                categories=translate_plural(
                    self.host.language,
                    "setup_count_categories",
                    "setup_count_categories.plural",
                    categories,
                ),
            )
        else:
            summary = self.tr("setup_done_nothing")
        journal = self.host.journal
        can_add = journal is not None and journal.ready and bool(journal.ledger.accounts)
        buttons: list[ft.Control] = []
        if can_add:
            buttons.append(
                ft.FilledButton(
                    self.tr("setup_add_first"),
                    icon=ft.Icons.ADD,
                    data="transaction",
                    on_click=self._finish_clicked,
                )
            )
        elif journal is not None and journal.ready:
            buttons.append(
                ft.FilledButton(
                    self.tr("setup_go_accounts"), data="accounts", on_click=self._finish_clicked
                )
            )
        if self.host.setup_android() and self.host.notification_opted_in:
            buttons.append(
                ft.OutlinedButton(
                    self.tr("setup_notifications_setup"),
                    data="notifications",
                    on_click=self._finish_clicked,
                )
            )
        buttons.append(
            ft.OutlinedButton(self.tr("setup_go_home"), data="home", on_click=self._finish_clicked)
        )
        self.body.controls = [
            ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=48, color=ft.Colors.PRIMARY),
            ft.Text(summary),
            *self._fees_notice(),
            ft.Column(buttons, spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            ft.Text(
                self.tr("setup_done_hint_compact" if self.compact else "setup_done_hint_wide"),
                size=13,
                color=ft.Colors.ON_SURFACE_VARIANT,
            ),
        ]
        self._set_actions([], [])

    # State ---------------------------------------------------------------------

    async def _save(self) -> None:
        self.state = replace(
            self.state,
            step=self.step,
            draft=self.draft if self.state.status == SetupStatus.IN_PROGRESS else None,
        )
        self.save_failed = not await self.host.setup_save(self.state)

    async def _move(self, step: SetupStep) -> None:
        if step == SetupStep.EXTRAS and not self.host.setup_android():
            step = SetupStep.DONE
        self.step = step
        self.issues = ()
        self.error = ""
        await self._save()
        self.render()
        self.host.setup_redraw()

    async def _classify(self) -> None:
        self.finding, self.problem = await self.host.setup_folder_state()

    def _capture_start(self) -> bool:
        if self.start_field is None:
            return True
        try:
            start = date.fromisoformat(self.start_field.values()[0])
        except (LedgerError, ValueError):
            self.start_field.occurred.error = self.tr("setup_start_date_invalid")
            return False
        self.start_field.occurred.error = None
        self.draft = replace(self.draft, start=start)
        return True

    # Folder handlers -------------------------------------------------------------

    async def _pick_clicked(self, event: ft.Event) -> None:
        intent = event.control.data
        self.intent = intent if isinstance(intent, str) else "new"
        self.busy = True
        self.render()
        self.host.setup_redraw()
        try:
            ref = await self.host.setup_pick(self.intent)
            if ref is not None:
                self.notice = ""
                problem = await self.host.setup_open(ref)
                await self._classify()
                if problem:
                    self.finding, self.problem = FolderFinding.PROBLEM, problem
                await self._save()
        finally:
            self.busy = False
            self.render()
            self.host.setup_redraw()

    async def _new_records_clicked(self, event: ft.Event) -> None:
        journal = self.host.journal
        if journal is None or not journal.ready or journal.source:
            await self._classify()
            self.render()
            self.host.setup_redraw()
            return
        self.records = False
        await self._move(SetupStep.ACCOUNTS)

    async def _open_records_clicked(self, event: ft.Event) -> None:
        self.records = True
        self.created = self._journal_counts()
        await self._move(SetupStep.EXTRAS)

    async def _check_again_clicked(self, event: ft.Event) -> None:
        self.busy = True
        self.render()
        self.host.setup_redraw()
        try:
            await self.host.setup_reload()
            await self._classify()
        finally:
            self.busy = False
            self.render()
            self.host.setup_redraw()

    async def _open_app_clicked(self, event: ft.Event) -> None:
        await self._finish("home", status=SetupStatus.DISMISSED)

    async def _language_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if isinstance(value, str):
            await self.host.setup_set_language(value)

    # Draft handlers ----------------------------------------------------------------

    def _currency_typed(self, event: ft.Event[ft.TextField]) -> None:
        value = (event.control.value or "").strip().upper()
        self.draft = replace(self.draft, main_currency=value)
        self.main_currency.helper = self._currency_hint(value)
        self.main_currency.error = None
        self.host.setup_redraw()

    async def _currency_committed(self, event: ft.Event[ft.TextField]) -> None:
        if self.step != SetupStep.ACCOUNTS:
            return
        await self._save()
        self.render()
        self.host.setup_redraw()

    async def _account_ticked(self, event: ft.Event[ft.Checkbox]) -> None:
        index = event.control.data
        assert isinstance(index, int)
        accounts = list(self.draft.accounts)
        accounts[index] = replace(accounts[index], selected=bool(event.control.value))
        self.draft = replace(self.draft, accounts=tuple(accounts))
        await self._save()

    async def _category_ticked(self, event: ft.Event[ft.Checkbox]) -> None:
        index = event.control.data
        assert isinstance(index, int)
        categories = list(self.draft.categories)
        categories[index] = replace(categories[index], selected=bool(event.control.value))
        self.draft = replace(self.draft, categories=tuple(categories))
        income = categories[index].income
        if income in self.group_counts:
            self.group_counts[income].value = self._group_title(income)
        if not income:
            self._refresh_fee_block()
        self.host.setup_redraw()
        await self._save()

    async def _fee_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        self.draft = self.draft.with_fee_category(
            int(value) if value and value != NO_FEE_CATEGORY else None
        )
        await self._save()

    async def _tick_group_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        income, selected = event.control.data
        self.draft = replace(
            self.draft,
            categories=tuple(
                replace(item, selected=selected)
                if item.income == income and (self.draft.recommended or item.preset is None)
                else item
                for item in self.draft.categories
            ),
        )
        await self._save()
        self.render()
        self.host.setup_redraw()

    async def _category_mode_changed(self, event: ft.Event[ft.SegmentedButton]) -> None:
        selected = event.control.selected
        self.draft = replace(self.draft, recommended="empty" not in selected)
        await self._save()
        self.render()
        self.host.setup_redraw()

    async def _toggle_categories_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        self.show_categories = not self.show_categories
        self.render()
        self.host.setup_redraw()

    async def _notifications_changed(self, event: ft.Event[ft.Switch]) -> None:
        self.notifications = bool(event.control.value)

    def _edit_account_clicked(self, event: ft.Event[ft.IconButton]) -> None:
        index = event.control.data
        assert isinstance(index, int)
        self._account_dialog(index)

    def _add_account_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        self._account_dialog(None)

    def _account_dialog(self, index: int | None) -> None:
        item = self.draft.accounts[index] if index is not None else DraftAccount()
        name = ft.TextField(
            label=self.tr("setup_name"),
            value=item_name(item, self.label),
            capitalization=ft.TextCapitalization.SENTENCES,
        )
        kind = ft.RadioGroup(
            value="owe" if item.liability else "have",
            content=ft.Row(
                [
                    ft.Radio(value="have", label=self.tr("setup_account_have")),
                    ft.Radio(value="owe", label=self.tr("setup_account_owe_choice")),
                ],
                wrap=True,
            ),
        )
        currency = ft.TextField(
            label=self.tr("currency"),
            value=self.draft.account_currency(item),
            capitalization=ft.TextCapitalization.CHARACTERS,
        )
        balance = ft.TextField(
            value=item.balance,
            keyboard_type=ft.KeyboardType.NUMBER,
            hint_text="0.00",
        )

        def balance_label() -> None:
            balance.label = self.tr(
                "setup_account_owed_balance" if kind.value == "owe" else "setup_account_balance"
            )

        def kind_changed(event: ft.Event[ft.RadioGroup]) -> None:
            balance_label()
            self.host.setup_redraw()

        kind.on_change = kind_changed
        balance_label()

        def close(event: ft.Event[ft.TextButton] | None = None) -> None:
            self.host.page.pop_dialog()

        async def done(event: ft.Event[ft.TextButton]) -> None:
            entered = (name.value or "").strip()
            code = (currency.value or "").strip().upper()
            amount = (balance.value or "").strip()
            valid = True
            for field, check, value in (
                (name, display_name, entered),
                (currency, currency_code, code),
            ):
                try:
                    check(value)
                    field.error = None
                except LedgerError:
                    field.error = self.tr(
                        "setup_issue_name" if field is name else "setup_issue_currency"
                    )
                    valid = False
            try:
                if amount:
                    money(amount)
                balance.error = None
            except LedgerError:
                balance.error = self.tr("setup_issue_balance")
                valid = False
            if not valid:
                self.host.setup_redraw()
                return
            untouched = item.preset is not None and entered == item_name(item, self.label)
            updated = replace(
                item,
                name="" if untouched else entered,
                currency=None if code == self.draft.main_currency.strip().upper() else code,
                liability=kind.value == "owe",
                balance=amount,
                selected=True,
            )
            accounts = list(self.draft.accounts)
            if index is None:
                accounts.append(updated)
            else:
                accounts[index] = updated
            self.draft = replace(self.draft, accounts=tuple(accounts))
            self.issues = ()
            close()
            await self._save()
            self.render()
            self.host.setup_redraw()

        show_dialog(
            self.host.page,
            EditorDialog(
                self.tr("setup_account_new") if index is None else item_name(item, self.label),
                ft.Column(
                    [FieldSurface(name), kind, FieldSurface(currency), FieldSurface(balance)],
                    spacing=12,
                    tight=True,
                ),
                [
                    ft.TextButton(self.tr("crud_cancel"), on_click=close),
                    ft.TextButton(self.tr("setup_done"), on_click=done),
                ],
                compact=self.host.setup_compact,
                cancel_on_back=close,
            ),
        )

    def _edit_category_clicked(self, event: ft.Event[ft.IconButton]) -> None:
        index = event.control.data
        assert isinstance(index, int)
        item = self.draft.categories[index]
        self._category_dialog(item.income, index)

    def _add_category_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        self._category_dialog(bool(event.control.data), None)

    def _category_dialog(self, income: bool, index: int | None) -> None:
        item = self.draft.categories[index] if index is not None else DraftCategory(income=income)
        name = ft.TextField(
            label=self.tr("setup_name"),
            value=item_name(item, self.label),
            capitalization=ft.TextCapitalization.SENTENCES,
        )

        def close(event: ft.Event[ft.TextButton] | None = None) -> None:
            self.host.page.pop_dialog()

        async def done(event: ft.Event[ft.TextButton]) -> None:
            entered = (name.value or "").strip()
            try:
                display_name(entered)
            except LedgerError:
                name.error = self.tr("setup_issue_name")
                self.host.setup_redraw()
                return
            categories = list(self.draft.categories)
            updated = replace(item, name=entered, selected=True)
            if index is None:
                categories.append(updated)
            else:
                categories[index] = updated
            self.draft = replace(self.draft, categories=tuple(categories))
            self.issues = ()
            close()
            await self._save()
            self.render()
            self.host.setup_redraw()

        title = "setup_category_new_income" if income else "setup_category_new_spending"
        show_dialog(
            self.host.page,
            EditorDialog(
                self.tr(title) if index is None else item_name(item, self.label),
                ft.Column([FieldSurface(name)], spacing=12, tight=True),
                [
                    ft.TextButton(self.tr("crud_cancel"), on_click=close),
                    ft.TextButton(self.tr("setup_done"), on_click=done),
                ],
                compact=self.host.setup_compact,
                cancel_on_back=close,
            ),
        )

    # Navigation handlers -------------------------------------------------------------

    async def _go_back(self) -> None:
        if self.step == SetupStep.REVIEW:
            self._capture_start()
        previous = {
            SetupStep.ACCOUNTS: SetupStep.FOLDER,
            SetupStep.CATEGORIES: SetupStep.ACCOUNTS,
            SetupStep.REVIEW: SetupStep.CATEGORIES,
        }
        self.return_to_review = False
        await self._move(previous.get(self.step, SetupStep.FOLDER))

    async def _back_clicked(self, event: ft.Event) -> None:
        await self._go_back()

    def _step_issues(self) -> tuple[SetupIssue, ...]:
        fields = (
            {"accounts", "main_currency"} if self.step == SetupStep.ACCOUNTS else {"categories"}
        )
        return tuple(
            issue for issue in validate_setup(self.draft, self.label) if issue.field in fields
        )

    async def _next_clicked(self, event: ft.Event) -> None:
        if self.step == SetupStep.ACCOUNTS:
            self.draft = replace(self.draft, accounts_skipped=False)
        self.issues = self._step_issues()
        if self.issues:
            self.render()
            self.host.setup_redraw()
            return
        following = SetupStep.CATEGORIES if self.step == SetupStep.ACCOUNTS else SetupStep.REVIEW
        if self.return_to_review:
            following, self.return_to_review = SetupStep.REVIEW, False
        await self._move(following)

    async def _skip_clicked(self, event: ft.Event) -> None:
        if self.step == SetupStep.ACCOUNTS:
            self.draft = replace(self.draft, accounts_skipped=True)
            following = SetupStep.CATEGORIES
        else:
            self.draft = replace(
                self.draft,
                recommended=False,
                categories=tuple(
                    replace(item, selected=False) if item.preset is None else item
                    for item in self.draft.categories
                ),
            )
            following = SetupStep.REVIEW
        if self.return_to_review:
            following, self.return_to_review = SetupStep.REVIEW, False
        await self._move(following)

    async def _edit_step_clicked(self, event: ft.Event[ft.TextButton]) -> None:
        step = event.control.data
        assert isinstance(step, SetupStep)
        self._capture_start()
        self.return_to_review = True
        await self._move(step)

    def _skip_all_clicked(self, event: ft.Event) -> None:
        if self.step not in DRAFT_STEPS:
            self.host.page.run_task(self._leave)
            return

        def stay(event: ft.Event[ft.TextButton]) -> None:
            self.host.page.pop_dialog()

        async def leave(event: ft.Event[ft.TextButton]) -> None:
            self.host.page.pop_dialog()
            await self._leave()

        show_dialog(
            self.host.page,
            ft.AlertDialog(
                modal=True,
                title=ft.Text(self.tr("setup_leave_title")),
                content=ft.Text(self.tr("setup_leave_body")),
                actions=[
                    ft.TextButton(self.tr("setup_stay"), on_click=stay),
                    ft.TextButton(self.tr("setup_leave"), on_click=leave),
                ],
            ),
        )

    async def _leave(self) -> None:
        await self._finish(
            "settings" if self.state.manual else "home", status=SetupStatus.DISMISSED
        )

    async def _finish(self, destination: str, *, status: SetupStatus = SetupStatus.DONE) -> None:
        self.state = self.state.finished(status)
        self.save_failed = not await self.host.setup_save(self.state)
        self.host.setup_close(destination)

    async def _finish_clicked(self, event: ft.Event) -> None:
        destination = event.control.data
        assert isinstance(destination, str)
        await self._finish(destination)

    async def _extras_next_clicked(self, event: ft.Event) -> None:
        if self.notifications != self.host.notification_opted_in:
            await self.host.setup_set_notification_import(self.notifications)
        await self._move(SetupStep.DONE)

    # Create -------------------------------------------------------------------------

    def _first_issue_step(self, issues: tuple[SetupIssue, ...]) -> SetupStep:
        if any(issue.field in {"accounts", "main_currency"} for issue in issues):
            return SetupStep.ACCOUNTS
        return SetupStep.CATEGORIES

    async def _create_clicked(self, event: ft.Event) -> None:
        journal = self.host.journal
        if self.busy:
            return
        if not self._capture_start():
            self.host.setup_redraw()
            return
        self.error = ""
        self.fees_failed = False
        try:
            plan = build_setup(self.draft, self.label, today=self.host.setup_today())
        except SetupInvalid as exc:
            self.return_to_review = True
            await self._move(self._first_issue_step(exc.issues))
            self.issues = exc.issues
            self.render()
            self.host.setup_redraw()
            return
        except LedgerError as exc:
            self.error = localized_error(self.host.language, exc)
            self.render()
            self.host.setup_redraw()
            return
        if plan.empty:
            self.created = (0, 0)
            await self._advance_after_create()
            return
        if journal is None or not journal.ready:
            await self._recheck(self.tr("setup_folder_changed"))
            return
        source = journal.source
        try:
            candidate = journal.setup_text(plan, self.host.setup_timestamp())
        except LedgerError:
            await self._recheck(self.tr("setup_folder_changed"))
            return
        self.state = replace(self.state, candidate=candidate_digest(candidate))
        await self._save()
        self.busy = True
        self.render()
        self.host.setup_redraw()
        try:
            await self.host.setup_create(candidate, source)
        except (ConflictError, LedgerError):
            logger.warning("Setup journal was not written: the folder changed")
            self.busy = False
            await self._recheck(self.tr("setup_folder_changed"))
            return
        except Exception as exc:
            # The host has reported and logged the failure; the outcome may be unknown.
            logger.warning("Setup journal save failed or is uncertain (%s)", type(exc).__name__)
            self.busy = False
            self.uncertain = True
            self.error = self.tr(
                "setup_create_failed", reason=localized_error(self.host.language, exc)
            )
            self.render()
            self.host.setup_redraw()
            return
        self.busy = False
        self.created = (len(plan.accounts), len(plan.categories))
        await self._publish_fees(plan)
        await self._advance_after_create()

    async def _publish_fees(self, plan: SetupPlan) -> None:
        """Share the chosen fee categories once the journal is written; never fails setup."""
        if plan.fee_categories and plan.default_fee is not None:
            self.fees_failed = not await self.host.setup_publish_fees(
                plan.fee_categories, plan.default_fee
            )

    async def _publish_recovered_fees(self) -> None:
        """The journal was found written after an interruption: its draft is still here."""
        if self.state.draft is None:
            return
        try:
            plan = build_setup(self.draft, self.label, today=self.host.setup_today())
        except LedgerError:
            logger.warning("Fee categories of a recovered setup could not be planned")
            self.fees_failed = self.draft.chosen_fee_category() is not None
            return
        await self._publish_fees(plan)

    async def _advance_after_create(self) -> None:
        self.records = False
        self.uncertain = False
        self.error = ""
        self.state = replace(self.state, candidate=None)
        self.draft = default_draft(self.currency)
        await self._move(SetupStep.EXTRAS)

    async def _recheck(self, notice: str) -> None:
        """The journal is no longer empty: never write, show what the folder holds now."""
        await self.host.setup_reload()
        await self._classify()
        if self.finding in {FolderFinding.NEW, FolderFinding.TRACES}:
            self.uncertain = False
            self.render()
            self.host.setup_redraw()
            return
        self.notice = notice
        self.draft = default_draft(self.currency)
        self.state = replace(self.state, candidate=None)
        await self._move(SetupStep.FOLDER)

    async def _check_continue_clicked(self, event: ft.Event) -> None:
        self.busy = True
        self.render()
        self.host.setup_redraw()
        try:
            await self.host.setup_reload()
        finally:
            self.busy = False
        journal = self.host.journal
        source = journal.source if journal is not None and journal.ready else None
        if source and self.state.candidate and candidate_digest(source) == self.state.candidate:
            self.created = self._journal_counts()
            self.fees_failed = False
            await self._publish_recovered_fees()
            await self._advance_after_create()
            return
        if source == "":
            self.uncertain = False
            self.error = ""
            self.render()
            self.host.setup_redraw()
            return
        if source is None:
            self.error = self.tr("setup_check_failed")
            self.render()
            self.host.setup_redraw()
            return
        await self._recheck(self.tr("setup_folder_changed"))
