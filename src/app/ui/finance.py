import asyncio
import inspect
import logging
import posixpath
import sqlite3
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from enum import StrEnum
from heapq import nlargest
from itertools import groupby
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4
from zoneinfo import available_timezones

import flet as ft
from browser_history_bridge import BrowserHistory
from finance_saf import FinanceSaf
from notification_bridge import NotificationBridge
from popup_keyboard import ScreenMenuBackScope

from app.config import APP_NAME
from app.domain.balance_checks import (
    BalanceCheck,
    caption_check,
    failing_checks,
)
from app.domain.category_migration import CategoryMigration, migrated_category
from app.domain.code_suggestions import (
    CodeCandidate,
    suggest_account_code,
    suggest_category_code,
    validate_account_code,
    validate_category_code,
)
from app.domain.journals import (
    EXTENSIONS,
    STORAGE_TEST,
    JournalList,
    JournalRef,
    conflict_copies,
    decode_journals,
    encode_journals,
    journal_candidates,
    notification_label,
    only_journal,
)
from app.domain.ledger import (
    ADJUSTMENTS,
    BANK_FEES,
    CURRENCY_REQUIRED,
    EPOCH,
    EQUITY,
    ZERO,
    Account,
    Category,
    JournalRefused,
    Ledger,
    LedgerError,
    OrdinaryBatchValidationError,
    OrdinaryTransactionDraft,
    Posting,
    Transaction,
    cashflow_amounts,
    draft_movements,
    exchange_values,
    money,
)
from app.domain.notification_review import Gap, ReviewForm, arrival_time, review_gaps
from app.domain.notification_rules import Draft as NotificationDraft
from app.domain.notification_rules import Rule as NotificationRule
from app.domain.notification_sharing import phone_key
from app.domain.operations import PAGE_SIZE, Focus, OperationScope, split_row, transaction_key
from app.domain.reporting import (
    AccountBalance,
    CategoryReport,
    CurrencyReport,
    PeriodReport,
    account_balances,
    categories_by_amount,
    currency_totals,
    period_bounds,
    period_report,
    shift_month,
)
from app.domain.setup import (
    FolderFinding,
    SetupState,
    SetupStateInvalid,
    SetupStatus,
    classify_folder,
    decode_state,
    encode_state,
    region_currency,
    should_start,
)
from app.domain.storage import ConflictError
from app.domain.updates import Platform
from app.icons import DISPLAY_SIZE, IconAsset, IconError, IconStore
from app.infrastructure.ai import AIError, AIService, AISettings, Capability
from app.infrastructure.android_storage import (
    AndroidFolder,
    folder_path,
    list_journals,
    unwrap,
)
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import (
    NewEngineStatus,
    ReaderFactory,
    new_engine_status,
    reader_factory,
)
from app.infrastructure.icon_cache import IconCacheError, IconFileCache, default_cache_root
from app.infrastructure.icon_files import AndroidIconFiles, DesktopIconFiles
from app.infrastructure.notification_import import (
    NotificationProcessedElsewhere,
    SharedHistoryIncomplete,
    journal_identity,
    matching_rule_id,
    read_review_draft,
    resort_waiting_notifications,
    save_reviewed_notification,
)
from app.infrastructure.notification_share_files import AndroidSharingFiles
from app.infrastructure.notification_store import (
    IncomingNotification,
    NotificationJournalMismatch,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)
from app.infrastructure.notifications_android import AndroidNotifications, NotificationBridgeError
from app.infrastructure.preferences import (
    DesktopPreferences,
    FeePreferences,
    PreferencesError,
    fee_category_in_branches,
    migrated_fee_branches,
    parse_default_account,
)
from app.infrastructure.record_files import AndroidRecordFiles, DesktopRecordFiles
from app.journal import (
    FILENAME,
    Journal,
    JournalRefusal,
    JournalSnapshotSession,
    PastedDuplicates,
    TransactionDraft,
    TransactionTextRefused,
    normalized_text,
)
from app.localization import (
    LANGUAGES,
    catalog_keys,
    date_input,
    format_amount,
    format_date,
    format_signed_amount,
    format_timestamp,
    localized_error,
    parse_date_input,
    system_language,
    translate,
    translate_plural,
)
from app.notification_sharing import NotificationSharing
from app.shared_defaults import POLICY as DEFAULTS_POLICY
from app.shared_defaults import DefaultValue, SharedDefaults, SharedDefaultsError
from app.storage import Folder, JournalMissing, Place, RecoveryRequired, StorageError
from app.timekeeping import local_datetime, named_zone
from app.ui.ai_settings import AISettingsPanel
from app.ui.balance_checks import BalanceCheckDialog
from app.ui.budgets import BudgetView
from app.ui.datetime_fields import DateTimeFields
from app.ui.dialogs import EDITOR_WIDTH, EditorDialog, deletion_title, show_dialog
from app.ui.entity_labels import (
    account_label,
    ambiguous_identifiers,
    choice_suffixes,
    entity_display_name,
    equity_names,
    ledger_names,
)
from app.ui.expense_lines import ExpenseLines
from app.ui.fields import (
    FIELD_HEIGHT,
    FieldSurface,
    field_height,
    field_of,
    pinned_field_height,
)
from app.ui.home_budgets import HomeBudgets, home_heading
from app.ui.icon_samples import IconReference
from app.ui.icons import (
    IconDraft,
    IconField,
    IconPicker,
    IconRemovalDialog,
    IconTarget,
    icon_image,
)
from app.ui.journal_picker import (
    JournalChoice,
    JournalPicker,
    confirm_first_open,
    confirm_same_journal,
    journal_not_found,
    no_journal_here,
)
from app.ui.journal_viewer import JournalViewer
from app.ui.layout import (
    HoverRow,
    action_toolbar,
    menu_key,
    month_navigation,
    settings_expander,
    settings_field,
    settings_section,
)
from app.ui.locales import flet_locale
from app.ui.lost_journal import LostJournalView
from app.ui.notification_ai import NotificationAIConsent
from app.ui.notification_apply import NotificationRuleApplication
from app.ui.notification_inbox import NotificationInbox
from app.ui.notification_journal import (
    NotificationJournalDialog,
    targets_elsewhere,
)
from app.ui.notification_marks import ReviewMarks
from app.ui.notification_recovery import NotificationRecovery
from app.ui.notification_rules import AIStarter, DraftCallback, NotificationRuleEditor
from app.ui.notification_settings import NotificationSettingsPanel
from app.ui.notification_text import compact_notification_text
from app.ui.operation_summary import (
    Route,
    amount_text,
    movement_amount,
    operation_row,
    transaction_title,
)
from app.ui.operations import OperationsLocation, OperationsView
from app.ui.palettes import DEFAULT_PALETTE, PALETTES
from app.ui.refused_journal import RefusedJournalView
from app.ui.setup_wizard import SetupWizard
from app.ui.shared_summary import summary_content, summary_panel
from app.ui.theme import (
    ROW_RADIUS,
    add_style,
    click_cursor,
    dark_theme,
    desktop_pointer,
    light_theme,
)
from app.ui.transaction_source import TransactionSourceView
from app.ui.tree_style import (
    TREE_MENU_ROW_HEIGHT,
    TREE_MOBILE_MENU_ROW_HEIGHT,
    TREE_ROW_HEIGHT,
    CategoryConnectorRow,
    CategoryMenuAnchor,
    CompactTree,
    category_menu_base_style,
    category_menu_options,
    compact_tree_leaf,
    compact_tree_tile,
)
from app.ui.updates import UpdatePanel
from app.version import packaged_release, release_identity

logger = logging.getLogger(__name__)
# The release package; the Dev build is a different app and must not be updated from a release.
RELEASE_PACKAGE = "com.pioneer.textmoney"
# Where versions before the list of journals kept their one folder; only read now.
FOLDER_KEY = "textmoney.folder.v1"
JOURNALS_KEY = "textmoney.journals.v1"
JOURNAL_MISSING = "The journal disappeared. Restore it before reloading; forms retained."
# The most changed lines the repair of leftover comments lists before "…and N more lines".
REPAIR_PREVIEW_LINES = 50
LANGUAGE_KEY = "textmoney.language.v1"
THEME_KEY = "textmoney.theme.v1"
COLOR_THEME_KEY = "textmoney.color-theme.v1"
MOTION_KEY = "textmoney.motion.v1"
TIMEZONE_KEY = "textmoney.timezone.v1"
# Logical pixels of form body before a wide-layout transaction editor scrolls.
TRANSACTION_BODY_HEIGHT = 760
# Keys the real-window UI tests find the transaction form's text fields by (`ui_tests/`).
TRANSACTION_DESCRIPTION_KEY = "transaction-description"
TRANSACTION_AMOUNT_KEY = "transaction-amount"
# Android gives UI tests no label of a text field, so these fields carry an identifier
# (their `resource-id`), which is neither shown nor announced.
TRANSACTION_ACCOUNT_IDENTIFIER = "transaction-account"
TRANSACTION_CATEGORY_IDENTIFIER = "transaction-category"
COLOR_THEME_IDENTIFIER = "color-theme"
SPECIAL_RECEIPT_IDENTIFIER = "special-receipt"
TRANSACTION_FEE_KEY = "transaction-fee"
TRANSACTION_CURRENCY_KEY = "transaction-currency"
TRANSACTION_RECEIVED_KEY = "transaction-received"
TRANSACTION_RECEIVED_CURRENCY_KEY = "transaction-received-currency"
# The name field of the category form over a screen or another form (`ui_tests/`).
QUICK_CATEGORY_NAME_KEY = "quick-category-name"
# The Form | Beancount switch of the transaction editor (`ui_tests/`).
TRANSACTION_VIEW_SWITCH_KEY = "transaction-view-switch"
TRANSACTION_FILE_KEY = "transaction-file"
BEANCOUNT_SECTION_KEY = "beancount-settings-section"
DEVICE_SECTION_KEY = "device-settings-section"


class NothingToSave(Exception):
    """Raised by an editor's save when its text is already the journal's: close, write nothing."""


def navigation_key(screen: str) -> str:
    """The key of a navigation button (bottom bar or rail); `more` is the overflow menu."""
    return f"navigation-{screen}"


BACKUP_CLEANUP_KEY = "textmoney.backup-cleanup.v1"
HOME_BUDGETS_KEY = "textmoney.home-budgets.v1"
# v1 held the opt-in choice of the test period; it is left alone and no longer read.
NEW_ENGINE_KEY = "textmoney.new-engine.v2"
NOTIFICATION_IMPORT_KEY = "textmoney.notification-import.v1"
SETUP_KEY = "textmoney.setup.v1"
DEFAULT_FEE_KEY = "textmoney.default-fee-category.v1"
DEFAULT_ACCOUNT_KEY = "textmoney.default-account.v1"
FEE_CATEGORIES_KEY = "textmoney.fee-categories.v1"
COMPACT_MAX_WIDTH = 599
MEDIUM_MAX_WIDTH = 1023
# Narrower content leaves too little room for a name, amount, share and button per column.
REPORT_TWO_COLUMN_MIN_WIDTH = 1000
RAIL_DESTINATIONS = (
    "home",
    "transactions",
    "budgets",
    "reports",
    "accounts",
    "categories",
    "settings",
)
# Screens that show journal data, replaced as a whole while the journal is refused.
DATA_SCREENS = frozenset(RAIL_DESTINATIONS) - {"settings"}


def mobile_destination_groups() -> tuple[tuple[str, ...], tuple[str, ...]]:
    destinations = tuple(screen for screen in RAIL_DESTINATIONS if screen != "settings")
    return destinations[:4], (*destinations[4:], "settings")


class ScreenClass(StrEnum):
    COMPACT = "compact"
    MEDIUM = "medium"
    EXPANDED = "expanded"


def screen_class(width: float | None) -> ScreenClass:
    if width is None or width <= 0 or width <= COMPACT_MAX_WIDTH:
        return ScreenClass.COMPACT
    if width <= MEDIUM_MAX_WIDTH:
        return ScreenClass.MEDIUM
    return ScreenClass.EXPANDED


@dataclass(frozen=True)
class NavigationVisit:
    screen: str
    operations: OperationsLocation | None = None
    notification_inbox: bool = False


@dataclass
class NotificationFormState:
    sign: list[str]
    special: str | None
    account: str | None
    category: str | None
    amount: str
    destination: str | None
    destination_amount: str
    currency: str
    description: str
    payee: str
    date: str
    time: str
    fee_enabled: bool
    fee: str
    fee_mode: str | None
    fee_category: str | None
    fee_currency: str | None
    reference: str | None
    category_values: dict[str, str | None]
    fee_drafts: dict[str, tuple[bool, str, str | None, str | None, str | None]]
    destination_currency: str | None = None
    # Category lines per type, the types that show them and each one's following line.
    lines_on: frozenset[str] = frozenset()
    line_drafts: dict[str, list[tuple[str | None, str]]] = dataclass_field(default_factory=dict)
    line_follow: dict[str, int | None] = dataclass_field(default_factory=dict)


@dataclass
class NotificationReview:
    store: NotificationStore
    item: QueueItem
    snapshot: str = ""
    state: NotificationFormState | None = None
    # The values the draft filled in, against which the user's edits are told apart.
    prefilled: dict[str, str | None] | None = None
    # The journal the review was opened against; its form state fits no other.
    journal_id: str | None = None


@dataclass
class BatchRow:
    when: DateTimeFields
    amount: ft.TextField
    description: ft.TextField
    account: ft.Dropdown
    category: ft.Dropdown
    override_payee: ft.Checkbox
    payee: ft.TextField
    title: ft.Text
    details_button: ft.TextButton
    remove_button: ft.IconButton
    details: ft.Column
    error: ft.Text
    container: ft.Column


def _cached_icon_sources(cache: IconFileCache, asset: IconAsset) -> tuple[str, ...]:
    layers = asset.adaptive_layers if asset.adaptive_layers is not None else (asset.data,)
    return tuple(cache.path_for(data) for data in layers)


def _cache_icon_files(
    cache: IconFileCache, assets: list[IconAsset]
) -> list[tuple[IconAsset, tuple[str, ...]]]:
    found = [(asset, _cached_icon_sources(cache, asset)) for asset in assets]
    cache.prune(path for _, sources in found for path in sources)
    return found


class MotionMode(StrEnum):
    SYSTEM = "system"
    REDUCED = "reduced"
    FULL = "full"


class FinanceView(ft.Row):
    def __init__(self, *, mobile_preview: bool = False) -> None:
        super().__init__(expand=True, spacing=0, alignment=ft.MainAxisAlignment.CENTER)
        self.journal: Journal | None = None
        self.journal_snapshots = JournalSnapshotSession(today=self._today)
        # The attached Android data folder's name, for notification suggestions.
        self.journal_label: str | None = None
        # Journals opened before, the one that opens at the next start first.
        self.journals = JournalList()
        # The journal behind `self.journal`, and the one that is not where it was.
        self.journal_ref: JournalRef | None = None
        self.lost: JournalRef | None = None
        self.icons: IconStore | None = None
        self.icon_revision = 0
        # Native clients read icons from these files; web keeps sending image data.
        self.icon_cache: IconFileCache | None = None
        self._icon_cache_checked = False
        self._icon_sources: dict[int, tuple[IconAsset, tuple[str, ...]]] = {}
        self.next_icon_poll = 0.0
        self._rendered_key: tuple[object, ...] | None = None
        self.icon_notice = ft.Text("", visible=False, color=ft.Colors.ERROR, selectable=True)
        self.preferences: ft.SharedPreferences | DesktopPreferences | None = None
        self._ai_settings: AISettings | None = None
        self.ai_panel = AISettingsPanel(
            self.tr,
            self.ai_settings,
            notification_rules=lambda: self.notification_available,
            on_changed=self._refresh_notification_ai,
        )
        self.bridge: FinanceSaf | None = None
        self.notification_store: NotificationStore | None = None
        self.notification_sharing: NotificationSharing | None = None
        # Tells the installs on this phone from those on other devices.
        self.phone_key: str | None = None
        self.notification_inbox: NotificationInbox | None = None
        self.notification_settings: NotificationSettingsPanel | None = None
        self.notification_supported = False
        self.notification_opted_in = False
        self.notification_ai_ready = False
        self.notification_preference_failed = False
        self.notification_heading = ft.Text(size=18)
        self.notification_toggle_label = ft.Text()
        self.notification_toggle = ft.Switch(on_change=self._notification_opt_in_changed)
        self.notification_toggle_tile = ft.ListTile(
            title=self.notification_toggle_label,
            trailing=self.notification_toggle,
            toggle_inputs=True,
            content_padding=0,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        self.notification_preference_error = ft.Text(color=ft.Colors.ERROR, visible=False)
        self.notification_details = ft.Column(visible=False, spacing=8)
        self.notification_section = settings_section(
            ft.Column(
                [
                    self.notification_heading,
                    ft.MergeSemantics(content=self.notification_toggle_tile),
                    self.notification_preference_error,
                    self.notification_details,
                ],
                spacing=8,
            )
        )
        self.notification_section.key = ft.ScrollKey("notification-settings-section")
        self.notification_section.on_size_change = self._reveal_notification_settings
        self.notification_settings_reveal = False
        self.updates: UpdatePanel | None = None
        self.updates_reveal = False
        self.updates_revealed = False
        self.update_check: Future[None] | None = None
        self.supported_abis: tuple[str, ...] = ()
        self.notification_initializing = False
        self.notification_failed = False
        self.notification_retry = ft.TextButton(on_click=self._retry_notification_setup)
        self.notification_inbox_open = False
        self.notification_reviews: dict[int, NotificationReview] = {}
        self.notification_ai_busy = False
        self.notification_import_button = ft.IconButton(
            icon=ft.Icons.MOVE_TO_INBOX_OUTLINED,
            on_click=self._open_notification_inbox,
            visible=False,
        )
        self.notification_checking = False
        self.notification_check_button = ft.IconButton(
            icon=ft.Icons.REFRESH, on_click=self._check_notifications, visible=False
        )
        self.notification_check_ring = ft.ProgressRing(width=24, height=24, stroke_width=3)
        # Takes the button's place, so the header never shifts while a check runs.
        self.notification_check_spinner = ft.Container(
            self.notification_check_ring,
            width=48,
            height=48,
            alignment=ft.Alignment.CENTER,
            visible=False,
        )
        banner_color = ft.Colors.ON_TERTIARY_CONTAINER
        self.notification_banner_text = ft.Text(
            color=banner_color, weight=ft.FontWeight.W_600, expand=True
        )
        self.notification_banner_action = ft.Text(color=banner_color, weight=ft.FontWeight.W_600)
        self.notification_banner = ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.MOVE_TO_INBOX_OUTLINED, size=22, color=banner_color),
                    self.notification_banner_text,
                    self.notification_banner_action,
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, size=18, color=banner_color),
                ],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            on_click=self._open_notification_inbox,
            ink=True,
            padding=ft.Padding.only(left=14, right=8, top=12, bottom=12),
            border_radius=12,
            bgcolor=ft.Colors.TERTIARY_CONTAINER,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            visible=False,
        )
        self.worker: Future[None] | None = None
        self.lock = asyncio.Lock()
        self.language = "en"
        self.manual_language = False
        self.system_language_name = "en"
        self.theme_name = "system"
        self.color_theme = DEFAULT_PALETTE
        self.motion_mode = MotionMode.SYSTEM
        self._motion_lock = asyncio.Lock()
        self._motion_service: ft.SemanticsService | None = None
        self._system_reduces_motion = False
        self._motion_query_failed = False
        self._reduced_motion = False
        self.category_menu_row_height = TREE_MENU_ROW_HEIGHT
        self.timezone_name = "system"
        self.auto_backup_cleanup = True
        self.show_home_budgets = True
        # The saved choice, on unless turned off; a build without a working engine keeps the
        # choice and reads with the established reader.
        self.new_engine_enabled = True
        self.new_engine_status: NewEngineStatus = new_engine_status()
        self.journal_snapshots.use_reader(self._journal_reader())
        self.show_codes = False
        # Made on the first copy: a service registers with the page when it is built.
        self._clipboard: ft.Clipboard | None = None
        self.default_account_id: str | None = None
        self.default_account_original: str | None = None
        self.shared_defaults: SharedDefaults | None = None
        self.shared_defaults_journal: Journal | None = None
        self.shared_defaults_error: str | None = None
        self.default_account_heads: tuple[str, ...] = ()
        self.default_fee_heads: tuple[str, ...] = ()
        self.legacy_default_account: str | None = None
        self.legacy_fee_preferences = FeePreferences()
        self.legacy_defaults_invalid = False
        self.shared_notice = ft.Text("", visible=False, color=ft.Colors.ERROR, selectable=True)
        self.shared_legacy_notice = ft.Text(size=12, visible=False)
        self.shared_review = ft.TextButton(on_click=self._review_shared_defaults)
        self.fee_preferences = FeePreferences()
        self.fee_branches_draft = self.fee_preferences.branches
        self.fee_branches_original = self.fee_preferences.branches
        self.possible_conflict_copies: list[str] = []
        self.sibling_scan_failed = False
        self.system_zone = "system"
        self.journal_viewer = JournalViewer(
            translate=self.tr,
            read=self.journal_snapshots.read,
            back=self._journal_viewer_back,
            recovery=self._review_recovery,
            report_error=lambda exc: self._error(exc, notify=True),
            update=self._journal_viewer_update,
        )
        self.refused_view = RefusedJournalView(
            translate=self.tr,
            reload=self._reload,
            open_another=self._choose_journal,
            repair=self._offer_comment_repair,
            plural=lambda singular, plural, count: translate_plural(
                self.language, singular, plural, count
            ),
            update=self._journal_viewer_update,
        )
        self.lost_view = LostJournalView(
            translate=self.tr,
            place=self._place,
            find=self._find_journal,
            open_another=self._choose_journal,
            retry=self._retry_journal,
        )
        # What stands in for the data screens, to notice when a view takes over or gives way.
        self._shown_block: JournalRefusal | JournalRef | None = None
        # Opening a folder stops at a journal that does not load; the rest is then still due.
        self._finish_due = False
        self.screen_class = ScreenClass.COMPACT
        self.current_screen = "home"
        self._history = [NavigationVisit("home")]
        self.history_index = 0
        self.desktop_navigation = False
        self._menu_focus_visible = False
        self._mobile_preview = mobile_preview
        self._mobile_item_actions = False
        self._desktop_pointer = False
        self.browser_routes: list[str] = []
        self._browser_route_prefix = uuid4().hex
        self._browser_route_sequence = 0
        self._browser_pending_routes: dict[str, asyncio.Event] = {}
        self._browser_route_lock = asyncio.Lock()
        self._browser_back_waiter: asyncio.Event | None = None
        self._browser_history: BrowserHistory | None = None
        self.message_key = "no_folder"
        self.message_values: dict[str, object] = {}
        self.error_message: str | None = None
        # The exception behind it: some messages take file names from it, in any language.
        self.error_cause: Exception | None = None
        self.diagnostics_visible = False
        self.startup_complete = False
        self.setup: SetupWizard | None = None
        self.device_regions: tuple[str, ...] = ()
        self.startup_spinner = ft.Container(
            expand=True,
            alignment=ft.Alignment.CENTER,
            content=ft.ProgressRing(),
        )

        self.message = ft.Text("", selectable=True, expand=True)
        self.message_icon = ft.Icon(
            ft.Icons.INFO_OUTLINE, size=18, color=ft.Colors.ON_SURFACE_VARIANT
        )
        self.message_status = ft.Row(
            [self.message_icon, self.message],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.folder_label = ft.Text("", selectable=True)
        self.access = ft.Text("")
        self.balance_warning = ft.Text("", color=ft.Colors.ERROR, visible=False)
        self.check_warning = ft.Text("", color=ft.Colors.ERROR, visible=False)
        self._account_checks: dict[str, tuple[BalanceCheck, ...]] = {}
        self.external_notice = ft.Column(spacing=4, visible=False)
        self.conflict_copy_notice = ft.Text("", selectable=True, visible=False)
        self.account_root = ft.Dropdown(
            value="Assets", expand=True, on_select=self._account_type_changed
        )
        self.default_fee = ft.Dropdown(expand=True, on_select=self._entity_dropdown_selected)
        self.default_fee_row = ft.Row([FieldSurface(self.default_fee)])
        self.default_account = ft.Dropdown(
            expand=True, value="", on_select=self._entity_dropdown_selected
        )
        self.default_account_save = ft.Button(on_click=self._save_default_account)
        self.default_account_notice = ft.Text("", visible=False)
        self.default_account_journal: Journal | None = None
        self.fee_category_choices = ft.Column(spacing=0)
        self.fee_choices_state: tuple[tuple[str, str, bool, bool], ...] = ()
        self.fee_category_settings = ft.ExpansionTile(
            title="", controls=[self.fee_category_choices], maintain_state=True
        )
        self.default_fee_save = ft.Button(on_click=self._save_default_fee)
        self.default_fee_notice = ft.Text("", visible=False)
        self.backup_cleanup = ft.Checkbox(value=True, on_change=self._backup_cleanup_changed)
        self.home_budgets_label = ft.Text()
        self.home_budgets_toggle = ft.Switch(
            label=self.home_budgets_label, value=True, on_change=self._home_budgets_changed
        )
        self.beancount_toggle_label = ft.Text()
        self.beancount_help = ft.Text(size=12)
        self.beancount_toggle = ft.Switch(on_change=self._beancount_changed)
        self.beancount_toggle_tile = ft.ListTile(
            title=self.beancount_toggle_label,
            subtitle=self.beancount_help,
            trailing=self.beancount_toggle,
            toggle_inputs=True,
            content_padding=0,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        self.backup_clean_button = ft.Button(on_click=self._preview_backup_cleanup)
        self.default_fee_source = ""
        self.default_fee_original: str | None = None
        self.default_fee_journal: Journal | None = None
        self.account_id = ft.TextField(width=320)
        self.account_name = ft.TextField(width=320, keyboard_type=ft.KeyboardType.NAME)
        self.currency = ft.TextField(width=320, value="UAH")
        self.opening = ft.TextField(width=320)
        self.category_id = ft.TextField(width=320)
        self.category_name = ft.TextField(width=320)
        self.category_root = ft.Dropdown(value="Expenses", expand=True)
        self.category_parent = ft.Dropdown(value="", expand=True)
        self.account_suggestion_status = ft.Text(size=12, color=ft.Colors.OUTLINE)
        self.category_suggestion_status = ft.Text(size=12, color=ft.Colors.OUTLINE)
        self.account_suggestion_alternatives = ft.Dropdown(
            expand=True,
            visible=False,
            on_select=self._account_suggestion_selected,
        )
        self.category_suggestion_alternatives = ft.Dropdown(
            expand=True,
            visible=False,
            on_select=self._category_suggestion_selected,
        )
        self.account_suggestion_regenerate = ft.TextButton(
            disabled=True, on_click=self._regenerate_account_suggestion
        )
        self.category_suggestion_regenerate = ft.TextButton(
            disabled=True, on_click=self._regenerate_category_suggestion
        )
        self.account_code_manual = False
        self.category_code_manual = False
        self.account_id.on_change = self._account_code_changed
        self.account_name.on_change = self._account_attributes_changed
        self.currency.on_change = self._account_attributes_changed
        self.category_id.on_change = self._category_code_changed
        self.category_name.on_change = self._category_attributes_changed
        self.category_parent.on_select = self._category_attributes_changed
        self.category_root.on_select = self._category_type_changed
        self.operating_currencies = ft.TextField(width=320, margin=ft.Margin.only(top=8))
        self.operating_surface = FieldSurface(self.operating_currencies)
        self.operating_save = ft.Button(on_click=self._save_operating_currencies)
        self.operating_cancel = ft.TextButton(on_click=self._reset_operating_currencies)
        self.journal_viewer_open = ft.TextButton(
            icon=ft.Icons.DESCRIPTION_OUTLINED, on_click=self._open_journal_viewer
        )
        self.new_engine_toggle_label = ft.Text()
        self.new_engine_help = ft.Text(size=12)
        self.new_engine_toggle = ft.Switch(on_change=self._new_engine_changed)
        self.new_engine_toggle_tile = ft.ListTile(
            title=self.new_engine_toggle_label,
            subtitle=self.new_engine_help,
            trailing=self.new_engine_toggle,
            toggle_inputs=True,
            content_padding=0,
            shape=ft.RoundedRectangleBorder(radius=8),
        )
        # The keyed sections are built once and only their texts and lists change afterwards.
        # A keyed container rebuilt around controls that live on makes Flet drop them: they
        # stay on screen, but their new values no longer reach Python.
        self.beancount_heading = ft.Text(size=18)
        self.beancount_section = settings_section(
            ft.Column(
                [
                    self.beancount_heading,
                    ft.MergeSemantics(content=self.beancount_toggle_tile),
                    self.journal_viewer_open,
                    ft.Divider(),
                    ft.MergeSemantics(content=self.new_engine_toggle_tile),
                ],
                spacing=12,
            )
        )
        self.beancount_section.key = ft.ScrollKey(BEANCOUNT_SECTION_KEY)
        self.about_content = ft.Column(spacing=12)
        self.about_section = settings_section(self.about_content)
        self.about_section.key = ft.ScrollKey("about-section")
        self.about_section.on_size_change = self._reveal_about
        self.ai_section = settings_expander(self.ai_panel.control)
        self.operating_source = ""
        self.operating_original = ""
        self.operating_journal: Journal | None = None
        self.account_list = ft.Column(
            spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.category_list = ft.Column(spacing=0)
        self.category_expansion: dict[str, bool] = {}
        self.operations = OperationsView(self)
        self.history = self.operations.history
        self.operations_pager_frame = ft.Container(content=self.operations.navigation[1])
        self.operations_account = ft.Dropdown(
            value="",
            expand=True,
            text_style=ft.TextStyle(size=16),
            on_select=self._operations_filter_changed,
        )
        self.operations_category = ft.Dropdown(
            value="",
            expand=True,
            text_style=ft.TextStyle(size=16),
            on_select=self._operations_filter_changed,
        )
        self.operations_category_row = ft.Row([FieldSurface(self.operations_category)])
        self.operations_filter_toggle = ft.IconButton(
            icon=ft.Icons.FILTER_LIST,
            on_click=self._toggle_operations_filters,
        )
        self.operations_filters = ft.Column(
            [
                ft.Row([FieldSurface(self.operations_account)]),
                self.operations_category_row,
                *self.operations.extra_filters,
            ],
            spacing=8,
            visible=False,
        )
        self.operations_totals_values = ft.Row(spacing=10, tight=True)
        self.operations_totals_label = ft.Text(
            size=14, color=ft.Colors.ON_TERTIARY_FIXED, no_wrap=True
        )
        self.operations_totals = ft.Container(
            visible=False,
            bgcolor=ft.Colors.TERTIARY_FIXED,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border_radius=12,
            content=ft.Row(
                [self.operations_totals_label, self.operations_totals_values],
                spacing=10,
                scroll=ft.ScrollMode.AUTO,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        today = self._today()
        self.report_period = ft.Dropdown(
            expand=True,
            value="current_month",
            on_select=self._report_period_changed,
        )
        self.report_month: date | None = None
        self.report_previous = ft.IconButton(
            icon=ft.Icons.CHEVRON_LEFT, on_click=self._report_previous_month
        )
        self.report_next = ft.IconButton(
            icon=ft.Icons.CHEVRON_RIGHT, on_click=self._report_next_month
        )
        self.report_month_label = ft.Text(
            text_align=ft.TextAlign.CENTER,
            size=16,
            weight=ft.FontWeight.W_500,
            color=ft.Colors.PRIMARY,
        )
        self.report_month_navigation = month_navigation(
            self.report_previous,
            ft.Row(
                [
                    ft.Icon(ft.Icons.CALENDAR_TODAY, size=16, color=ft.Colors.PRIMARY),
                    self.report_month_label,
                ],
                expand=True,
                spacing=8,
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            self.report_next,
        )
        self.report_start = DateTimeFields(
            self.language,
            self.system_zone,
            date(today.year, today.month, 1),
            compact=True,
            show_accounting_date=True,
        )
        self.report_end = DateTimeFields(
            self.language,
            self.system_zone,
            today,
            compact=True,
            show_accounting_date=True,
        )
        self.report_start.occurred.on_change = self._report_date_changed
        self.report_end.occurred.on_change = self._report_date_changed
        self.report_range = ft.Row(
            [self.report_start, self.report_end],
            wrap=True,
            spacing=12,
            run_spacing=8,
            visible=False,
        )
        self.report_error = ft.Text(color=ft.Colors.ERROR, visible=False)
        self.report_summary = ft.Column(
            spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.report_balances = ft.Column(
            spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        # Both frames keep clear of the floating button where there is one.
        self.report_balances_frame = ft.Container(content=self.report_balances)
        self.report_overview = ft.Column(
            spacing=16,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            controls=[
                ft.Row([FieldSurface(self.report_period)]),
                self.report_month_navigation,
                self.report_range,
                self.report_error,
                self.report_summary,
                self.report_balances_frame,
            ],
        )
        self._report_ledger: object | None = None
        self._report_range: tuple[date, date] | None = None
        self._report_data: PeriodReport | None = None
        self._report_balances: tuple[AccountBalance, ...] = ()
        self._report_two_columns_shown = False
        self.budgets = BudgetView(self)
        self.reports_screen = ft.Column([self.report_overview], spacing=16)
        self.budgets_screen = ft.Column([self.budgets], spacing=16)
        self.home_balances = ft.Row(
            wrap=True,
            spacing=12,
            run_spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START,
        )
        self.home_activity = ft.Column(spacing=0)
        self.home_budgets = HomeBudgets(self)
        self.home_transactions_open = ft.TextButton(on_click=self._home_transactions)
        self.home_accounts_open = ft.TextButton(on_click=self._home_accounts)
        self.accounts_panel_content = ft.Column(spacing=16)
        self.categories_panel_content = ft.Column(spacing=16)
        self.accounts_panel = ft.Container(
            content=self.accounts_panel_content,
        )
        self.categories_panel = CompactTree(self.categories_panel_content)
        self.account_save = ft.Button(
            icon=ft.Icons.ADD, width=240, height=48, on_click=self._create_account
        )
        self.category_save = ft.Button(
            icon=ft.Icons.ADD, width=240, height=48, on_click=self._create_category
        )
        self.fab_label = ft.Text(
            self.tr("add_transaction"),
            color=ft.Colors.ON_TERTIARY,
            size=14,
            weight=ft.FontWeight.W_500,
        )
        self.fab_surface = ft.Container(
            content=ft.Row(
                [ft.Icon(ft.Icons.ADD, color=ft.Colors.ON_TERTIARY), self.fab_label],
                tight=True,
                spacing=8,
            ),
            bgcolor=ft.Colors.TERTIARY,
            border_radius=16,
            padding=ft.Padding.symmetric(horizontal=16),
            height=56,
            # Keep the native button's ink/focus overlay visible through the fill.
            opacity=0.38,
        )
        self.fab = ft.FloatingActionButton(
            content=self.fab_surface,
            on_click=self._new_transaction,
            disabled=True,
        )
        # A desktop window has room for the action in its header, clear of the content.
        self.header_add = ft.Button(
            content=self.tr("add_transaction"),
            icon=ft.Icons.ADD,
            height=40,
            # A button's own elevation wins over the one in its style.
            elevation=0,
            visible=False,
            disabled=True,
            on_click=self._new_transaction,
            style=add_style(),
        )
        self.select_button = ft.Button(on_click=self._select)
        self.welcome_select_button = ft.Button(on_click=self._select)
        self.welcome_setup_button = ft.TextButton(
            icon=ft.Icons.CHECKLIST, on_click=self._setup_requested
        )
        self.setup_button = ft.TextButton(icon=ft.Icons.CHECKLIST, on_click=self._setup_requested)
        self.reload_button = ft.Button(on_click=self._reload)
        self.diagnostics_toggle = ft.TextButton(on_click=self._diagnostics)
        self.diagnostics = ft.Column(visible=False, spacing=12)
        self.language_choice = ft.Dropdown(
            expand=True,
            options=[],
            value="system",
            on_select=self._language_changed,
        )
        self.theme_choice = ft.Dropdown(
            expand=True,
            options=[],
            value=self.theme_name,
            on_select=self._theme_changed,
        )
        self.color_theme_choice = ft.Dropdown(
            expand=True,
            options=[],
            value=self.color_theme,
            on_select=self._color_theme_changed,
        )
        self.motion_value = ft.Text(expand=True)
        # As tall as the fields around it, which differs between phones and desktops.
        self.motion_box = ft.Container(
            padding=ft.Padding.symmetric(horizontal=12, vertical=10),
            height=FIELD_HEIGHT,
            content=ft.Row([self.motion_value, ft.Icon(ft.Icons.ARROW_DROP_DOWN)]),
        )
        self.motion_choice = ft.PopupMenuButton(
            border_radius=12,
            content=self.motion_box,
            items=[
                ft.PopupMenuItem(data=mode, on_click=self._motion_changed) for mode in MotionMode
            ],
        )
        # Give the menu's InkWell a local Material surface above the scrolling background.
        self.motion_field = ft.Card(
            content=self.motion_choice,
            expand=True,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        )
        self.timezone_choice = ft.Dropdown(
            expand=True,
            value="system",
            editable=True,
            enable_filter=True,
            options=[
                ft.DropdownOption(key="system", text=self.tr("timezone_system")),
                # The client shows the key when an option has no text; repeating each of
                # the ~600 names would add about 12 KB every time Settings is shown.
                *[ft.DropdownOption(key=name) for name in sorted(available_timezones())],
            ],
        )
        self.timezone_save = ft.Button(on_click=self._save_timezone)

        self.welcome_content = ft.Column(spacing=12)
        self.welcome = ft.Container(
            padding=20,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
            border_radius=16,
            content=self.welcome_content,
        )
        self.home_screen = ft.Column(spacing=20)
        self.transactions_screen = ft.Column(spacing=12)
        self.accounts_screen = ft.Column(spacing=16)
        self.categories_screen = ft.Column(spacing=16)
        self.settings_screen = ft.Column(
            spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        self.screen_host = ScreenMenuBackScope(expand=True, content=self.home_screen)

        self.page_title = ft.Text(size=25, weight=ft.FontWeight.W_600)
        version, build = release_identity()
        # Shown beside the title in Settings only.
        self.release_label = ft.Text(
            f"v{version} ({build})", size=12, color=ft.Colors.OUTLINE, visible=False
        )
        self.navigation_back = ft.IconButton(
            icon=ft.Icons.ARROW_BACK,
            on_click=self._back_clicked,
            visible=False,
        )
        self.navigation_forward = ft.IconButton(
            icon=ft.Icons.ARROW_FORWARD,
            on_click=self._forward_clicked,
            visible=False,
        )
        # "More" on a phone: at the end of the screen header, not in the bottom bar.
        self.overflow_menu = ft.PopupMenuButton(
            key=navigation_key("more"),
            padding=0,
            border_radius=24,
            menu_position=ft.PopupMenuPosition.UNDER,
        )
        self.more_semantics = ft.Semantics(content=self.overflow_menu, button=True)
        # One accessible node, so that Android reads the name with the button.
        self.more_slot = ft.MergeSemantics(content=self.more_semantics)
        self.header_titles = ft.Row(
            [self.page_title, self.release_label],
            expand=True,
            wrap=True,
            run_spacing=4,
        )
        self.header_actions = ft.Row(
            [
                self.notification_check_button,
                self.notification_check_spinner,
                self.notification_import_button,
                self.operations_filter_toggle,
            ],
            spacing=0,
            tight=True,
            visible=False,
        )
        self.nav_rail = ft.NavigationRail(
            min_width=78,
            min_extended_width=224,
            selected_index=0,
            on_change=self._rail_changed,
            destinations=[],
        )
        self.desktop_rail = ft.Column(spacing=0, tight=True, scroll=ft.ScrollMode.AUTO)
        self.desktop_rail_surface = ft.Container(
            bgcolor=ft.Colors.SECONDARY_FIXED,
            padding=ft.Padding.symmetric(horizontal=5),
            content=self.desktop_rail,
        )
        self.desktop_rail_divider = ft.VerticalDivider(width=1)
        self.desktop_rail_buttons: list[ft.TextButton] = []
        self.desktop_rail_semantics: list[ft.Semantics] = []
        self.bottom_buttons: list[ft.TextButton] = []
        self.bottom_semantics: list[ft.Semantics] = []
        self.bottom_items: list[tuple[ft.Container, ft.Icon, ft.Text]] = []
        self.navigation_row = ft.Row(spacing=0)
        # A phone's add button sits in the middle of the bar; only the button reacts to taps.
        self.bottom_add = ft.Container(
            key=navigation_key("add"),
            content=ft.Icon(ft.Icons.ADD, color=ft.Colors.ON_TERTIARY, size=28),
            width=60,
            height=48,
            alignment=ft.Alignment.CENTER,
            bgcolor=ft.Colors.TERTIARY,
            border_radius=16,
            ink=True,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            on_click=self._new_transaction,
        )
        self.bottom_add_semantics = ft.Semantics(button=True, content=self.bottom_add)
        self.bottom_add_slot = ft.Container(
            expand=1,
            height=80,
            alignment=ft.Alignment.CENTER,
            content=ft.MergeSemantics(content=self.bottom_add_semantics),
        )
        # A Flet height here also constrains the outer widget, leaving no room
        # for BottomAppBar's system-safe-area padding.
        self.navigation_bar = ft.BottomAppBar(
            content=self.navigation_row,
            padding=0,
            elevation=0,
        )
        self.screen_header = ft.Container(
            padding=ft.Padding.symmetric(horizontal=20, vertical=16),
            content=ft.Row(
                [
                    self.navigation_back,
                    self.navigation_forward,
                    self.header_titles,
                    self.header_actions,
                    self.header_add,
                    self.more_slot,
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )
        self.body = ft.Column(
            expand=True,
            spacing=0,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                self.screen_header,
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=20, vertical=8),
                    content=ft.Column(
                        [self.message_status, self.icon_notice, self.shared_notice], spacing=4
                    ),
                ),
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=20), content=self.balance_warning
                ),
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=20), content=self.check_warning
                ),
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=20), content=self.external_notice
                ),
                ft.Container(
                    padding=ft.Padding.symmetric(horizontal=20), content=self.conflict_copy_notice
                ),
                self._screen_frame(),
            ],
        )
        # What fills the window beside the menu: the body, under a fixed header on desktop.
        self.main: ft.Column = self.body
        self.controls.append(self.startup_spinner)
        self.forms = [
            self.account_id,
            self.account_root,
            self.account_name,
            self.currency,
            self.opening,
            self.category_parent,
            self.category_id,
            self.category_name,
            self.operating_currencies,
            self.default_fee,
            self.default_fee_save,
            self.default_account,
            self.default_account_save,
            self.fee_category_settings,
        ]
        self._refresh_labels()
        self._refresh()

    def did_mount(self) -> None:
        self.notification_supported = (
            self.page.platform == ft.PagePlatform.ANDROID and not self.page.web
        )
        self._desktop_pointer = desktop_pointer(self.page, mobile_preview=self._mobile_preview)
        if self._desktop_pointer:
            self._fix_header()
        self._set_fab_ready(not self.fab.disabled)
        self._mobile_item_actions = self._mobile_preview or self.page.platform in {
            ft.PagePlatform.ANDROID,
            ft.PagePlatform.IOS,
        }
        self.page.padding = 0
        self.page.on_resize = self._resized
        self.page.on_locale_change = self._host_locale_changed
        self.desktop_navigation = (
            not self._mobile_preview
            and not self.page.web
            and self.page.platform
            in {ft.PagePlatform.LINUX, ft.PagePlatform.WINDOWS, ft.PagePlatform.MACOS}
        )
        if self.desktop_navigation:
            self.page.on_keyboard_event = self._navigation_key
        self._style_menu_focus()
        if self.page.web:
            self._setup_browser_navigation()
        if self.page.platform == ft.PagePlatform.ANDROID and not self.page.web:
            self.screen_host.enabled = True
            self.screen_host.on_back = self._system_back
            self.page.on_app_lifecycle_state_change = self._notification_lifecycle_changed
        self.worker = self.page.run_task(self._lifecycle)
        self._apply_layout(self.page.width or self.page.window.width)
        self.page.update()

    def _fix_header(self) -> None:
        """Keep the header in view while the screen under it scrolls."""
        if self.main is not self.body:
            return
        # Done once, before the first layout: moving it later risks stale child updates.
        self.body.controls.remove(self.screen_header)
        self.main = ft.Column(
            [self.screen_header, self.body],
            expand=True,
            spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def _set_fab_ready(self, ready: bool) -> None:
        self.fab.disabled = self.header_add.disabled = not ready
        self.fab_surface.opacity = 0.9 if ready else 0.38
        self.fab.mouse_cursor = ft.MouseCursor.CLICK if ready and self._desktop_pointer else None
        # The bar keeps its button where the floating one is hidden: a refused journal disables it.
        usable = ready and self._blocked() is None
        self.bottom_add.disabled = not usable
        self.bottom_add.opacity = 1 if usable else 0.38

    def will_unmount(self) -> None:
        if self.page.on_keyboard_event == self._navigation_key:
            self.page.on_keyboard_event = None
        if self.page.web:
            self.page.on_route_change = None
        if self.page.platform == ft.PagePlatform.ANDROID and not self.page.web:
            self.screen_host.enabled = False
            self.screen_host.on_back = None
            if self.page.on_app_lifecycle_state_change == self._notification_lifecycle_changed:
                self.page.on_app_lifecycle_state_change = None
        self.budgets.cancel()
        self.home_budgets.cancel()
        if self.worker is not None:
            self.worker.cancel()
        if self.update_check is not None:
            self.update_check.cancel()

    def tr(self, key: str, **values: object) -> str:
        return translate(self.language, key, **values)

    @property
    def notification_available(self) -> bool:
        return self.notification_supported and self.notification_opted_in

    def ai_settings(self) -> AISettings:
        if self.page.web:
            raise AIError("ai_native_only")
        if self.preferences is None:
            raise AIError("ai_settings_error")
        if self._ai_settings is None:
            from flet_secure_storage import SecureStorage

            self._ai_settings = AISettings(self.preferences, SecureStorage())
        return self._ai_settings

    def _set_message(self, key: str, **values: object) -> None:
        """Show a status message. A value may be a function of no arguments, asked each time the
        message is drawn, so that a change of language is followed by what it formats."""
        self.message_key = key
        self.message_values = values
        self.error_message = None
        self._refresh_message()

    def _message_values(self) -> dict[str, object]:
        return {
            name: value() if callable(value) else value
            for name, value in self.message_values.items()
        }

    def _refresh_message(self) -> None:
        self.message.value = (
            localized_error(
                self.language,
                self.error_cause
                if self.error_cause is not None and str(self.error_cause) == self.error_message
                else self.error_message,
            )
            if self.error_message is not None
            else self.tr(self.message_key, **self._message_values())
        )
        problem = (
            self.error_message is not None
            or self.message_key.startswith("error_")
            or self.message_key
            in {
                "backups_saved_warning",
                "notification_journal_mismatch",
                "notification_state_error",
                "saved_check_failed_one",
                "saved_check_failed_many",
            }
        )
        if problem:
            self.message_icon.icon = ft.Icons.ERROR_OUTLINE
            self.message_icon.color = ft.Colors.ERROR
        elif self.message_key in {
            "journal_loaded",
            "journal_new",
            "external_reloaded",
            "reloaded",
            "comment_repair_done",
            "saved",
            "saved_backup",
            "saved_in_file",
            "saved_new",
            "timezone_saved",
            "backups_setting_saved",
            "backups_cleaned",
            "default_account_saved",
            "default_fee_saved",
        }:
            self.message_icon.icon = ft.Icons.CHECK_CIRCLE_OUTLINE
            self.message_icon.color = ft.Colors.PRIMARY
        else:
            self.message_icon.icon = ft.Icons.INFO_OUTLINE
            self.message_icon.color = ft.Colors.ON_SURFACE_VARIANT
        # The inbox has its own brief results; only what needs attention stays above it.
        refusal = self._refusal()
        # The view that replaces the screen already says this.
        repeated = self.current_screen in DATA_SCREENS and (
            (refusal is not None and self.error_message == str(refusal.error))
            or (self.lost is not None and self.error_message is not None)
        )
        self.message_status.visible = (
            bool(self.message.value) and not repeated and (problem or not self._inbox_shown())
        )

    def _set_error(self, exc: Exception) -> None:
        self.message_values = {}
        if isinstance(exc, NotificationJournalMismatch):
            self.message_key = "notification_journal_mismatch"
            self.error_message = None
            logger.warning("Notification targets another journal")
        elif isinstance(exc, NotificationStoreError):
            self.message_key = "notification_state_error"
            self.error_message = None
            logger.warning("Notification state operation refused (%s)", type(exc).__name__)
        elif isinstance(
            exc, (ConflictError, LedgerError, PreferencesError, StorageError, IconError)
        ):
            self.message_key = ""
            self.error_message = str(exc)
            self.error_cause = exc
            logger.warning("Journal operation refused (%s)", type(exc).__name__)
        elif isinstance(exc, TimeoutError):
            self.message_key = "error_timeout"
            self.error_message = None
            if self.journal is not None:
                self.journal.ready = False
                self.journal.storage.loaded = False
            logger.warning("Journal transport timed out")
        else:
            self.message_key = "error_unexpected"
            self.error_message = None
            if self.journal is not None:
                self.journal.ready = False
                self.journal.storage.loaded = False
            logger.exception("Unexpected journal operation failure")
        self._refresh_message()

    def _home_currency_controls(self) -> list[ft.Control]:
        return [
            ft.Divider(),
            ft.Text(self.tr("home_currencies_help")),
            self.operating_surface,
            ft.Text(self.tr("display_currency_codes"), size=12),
            action_toolbar(self.operating_cancel, self.operating_save),
        ]

    def _new_engine_used(self) -> bool:
        return self.new_engine_enabled and self.new_engine_status == "available"

    def _new_engine_place(self) -> str:
        """Where the engine switch is, in the words the user sees."""
        return " → ".join(
            self.tr(key) for key in ("nav_settings", "beancount_section", "new_engine_setting")
        )

    def _journal_reader(self) -> ReaderFactory:
        return reader_factory(self._new_engine_used())

    def _refresh_labels(self) -> None:
        self.account_root.label = self.tr("transfer_account_type")
        self.account_root.options = [
            ft.DropdownOption(key="Assets", text=self.tr("transfer_asset")),
            ft.DropdownOption(key="Liabilities", text=self.tr("transfer_liability")),
        ]
        self.default_fee.label = self.tr("transfer_default_fee")
        self.fee_category_settings.title = self.tr("fee_categories")
        self._render_fee_settings()
        self.default_fee_save.content = self.tr("crud_save")
        self.default_account.label = self.tr("default_account")
        self.default_account_save.content = self.tr("crud_save")
        self._render_default_account()
        self.page_title.value = self.tr(
            {
                "home": "nav_home",
                "transactions": "nav_transactions",
                "accounts": "accounts_title",
                "categories": "categories_title",
                "reports": "nav_reports",
                "budgets": "budget_title",
                "settings": "nav_settings",
                "journal": "journal_viewer_title",
            }[self.current_screen]
        )
        self._refresh_message()
        self.account_id.label = self.tr("account_code")
        self.account_id.hint_text = self.tr("account_code_hint")
        self.account_name.label = self.tr("account_name")
        self.currency.label = self.tr("currency")
        self.opening.label = self.tr(
            "transfer_owed" if self.account_root.value == "Liabilities" else "opening_balance"
        )
        self.category_id.label = self.tr("category_path")
        self.category_id.hint_text = self.tr("category_path_hint")
        self.category_name.label = self.tr("category_name")
        self.category_parent.label = self.tr("code_suggestion_parent")
        self.account_suggestion_alternatives.label = self.tr("code_suggestion_alternatives")
        self.category_suggestion_alternatives.label = self.tr("code_suggestion_alternatives")
        self.account_suggestion_regenerate.content = self.tr("code_suggestion_regenerate")
        self.category_suggestion_regenerate.content = self.tr("code_suggestion_regenerate")
        self.operating_currencies.label = self.tr("crud_operating")
        self.operating_save.content = self.tr("crud_save")
        self.operating_save.disabled = not (self.journal and self.journal.ready)
        self.operating_cancel.content = self.tr("crud_cancel")
        self.operating_cancel.disabled = self.operating_save.disabled
        self.journal_viewer_open.content = self.tr("journal_viewer_open")
        self.journal_viewer_open.visible = self.show_codes
        self.journal_viewer_open.disabled = not self.journal_snapshots.has_selection
        self.new_engine_toggle_label.value = self.tr("new_engine_setting")
        self.new_engine_help.value = self.tr(
            {
                "available": "new_engine_help",
                "missing": "new_engine_missing",
                "broken": "new_engine_broken",
            }[self.new_engine_status]
        )
        self.new_engine_toggle.value = self._new_engine_used()
        unavailable = self.new_engine_status != "available"
        self.new_engine_toggle.disabled = self.new_engine_toggle_tile.disabled = unavailable
        self.journal_viewer.render_labels()
        self.refused_view.render_labels()
        self.lost_view.render_labels()
        self.account_save.content = self.tr("create_account")
        self.category_save.content = self.tr("create_category")
        choose = self.tr("journal_open_another" if self.journal is not None else "journal_open")
        self.select_button.content = self.welcome_select_button.content = choose
        self.welcome_setup_button.content = self.tr("setup_home_link")
        self.setup_button.content = self.tr("setup_run")
        self.reload_button.content = self.tr("reload")
        self.language_choice.label = self.tr("language")
        self.language_choice.options = [
            ft.DropdownOption(key="system", text=self.tr("language_system")),
            *[
                ft.DropdownOption(key=code, text=translate(code, "language_name"))
                for code in LANGUAGES
            ],
        ]
        self.language_choice.value = self.language if self.manual_language else "system"
        self._shared_defaults_labels()
        self._sync_report_period()
        self.report_start.set_language(self.language)
        self.report_end.set_language(self.language)
        self.report_start.occurred.label = self.tr("report_start_date")
        self.report_end.occurred.label = self.tr("report_end_date")
        self.theme_choice.label = self.tr("appearance")
        self.theme_choice.options = [
            ft.DropdownOption(key="system", text=self.tr("theme_system")),
            ft.DropdownOption(key="light", text=self.tr("theme_light")),
            ft.DropdownOption(key="dark", text=self.tr("theme_dark")),
        ]
        self.theme_choice.value = self.theme_name
        self.color_theme_choice.label = self.tr("color_theme")
        self.color_theme_choice.options = [
            ft.DropdownOption(key=name, text=self.tr(f"color_theme_{name}")) for name in PALETTES
        ]
        self.color_theme_choice.value = self.color_theme
        self._sync_motion_choice()
        self.timezone_choice.label = self.tr("timezone")
        self.timezone_choice.options[0].text = self.tr("timezone_system")
        self.timezone_save.content = self.tr("crud_save")
        self.diagnostics_toggle.content = self.tr(
            "diagnostics_hide" if self.diagnostics_visible else "diagnostics_show"
        )
        self._build_navigation()
        self._build_screens()
        for button, key in (
            (self.home_transactions_open, "home_view_transactions"),
            (self.home_accounts_open, "home_view_accounts"),
        ):
            button.tooltip = self.tr(key)
        self.home_budgets.sync()
        self._build_home_layout()
        self.budgets.sync()
        if self.current_screen == "budgets":
            self.budgets.request_refresh()

    def _sync_operations_header(self, pending: int) -> None:
        operations = self.current_screen == "transactions"
        available = self.notification_available and self.notification_inbox is not None
        self.header_actions.visible = operations and self._blocked() is None
        self.notification_import_button.visible = available
        self.notification_import_button.tooltip = self.tr("notification_inbox_title")
        inbox = self.notification_inbox
        checking = self.notification_checking or bool(inbox and (inbox.busy or inbox.working))
        self.notification_check_button.visible = available and not checking
        self.notification_check_spinner.visible = available and checking
        self.notification_check_ring.semantics_label = self.tr("notification_inbox_checking")
        if available and inbox is not None:
            self.notification_check_button.tooltip = (
                f"{self.tr('notification_inbox_check')} · {inbox.check_status()}"
            )
        self.notification_banner.visible = available and pending > 0
        if pending:
            self.notification_banner_text.value = translate_plural(
                self.language,
                "notification_banner_pending",
                "notification_banner_pending.plural",
                pending,
            )
        self.notification_banner_action.value = self.tr("notification_inbox_review_short")
        self.release_label.visible = self.current_screen == "settings"
        # 48 dp icon buttons with 8 dp padding keep the header as tall as the text-only one.
        # On a phone every screen ends with "More", so all headers have that height.
        roomy = self._desktop_pointer and self.screen_class != ScreenClass.COMPACT
        # One height on every desktop screen, so the add button does not move between them.
        self.screen_header.height = 72 if roomy else None
        if roomy:
            self.screen_header.padding = ft.Padding.symmetric(horizontal=20)
        elif operations or self.screen_class == ScreenClass.COMPACT:
            self.screen_header.padding = ft.Padding.only(left=20, right=8, top=8, bottom=8)
        else:
            self.screen_header.padding = ft.Padding.symmetric(horizontal=20, vertical=16)

    def _build_navigation(self) -> None:
        bottom, overflow = mobile_destination_groups()
        pending = (
            self.notification_inbox.pending_count()
            if self.notification_available and self.notification_inbox is not None
            else 0
        )
        badge = ("99+" if pending > 99 else str(pending)) if pending else None
        # A quiet dot, not the count badge: a newer version is news, not a task.
        update_dot = (
            ft.Badge(small_size=8, bgcolor=ft.Colors.PRIMARY)
            if self.updates is not None and self.updates.available_update() is not None
            else None
        )
        self._sync_operations_header(pending)
        destinations = {
            "home": ("nav_home", ft.Icons.HOME_OUTLINED, ft.Icons.HOME),
            "transactions": (
                "nav_transactions",
                ft.Icons.RECEIPT_LONG_OUTLINED,
                ft.Icons.RECEIPT_LONG,
            ),
            "budgets": ("budget_title", ft.Icons.BAR_CHART_OUTLINED, ft.Icons.BAR_CHART),
            "accounts": (
                "accounts_title",
                ft.Icons.ACCOUNT_BALANCE_WALLET_OUTLINED,
                ft.Icons.ACCOUNT_BALANCE_WALLET,
            ),
            "categories": ("categories_title", ft.Icons.CATEGORY_OUTLINED, ft.Icons.CATEGORY),
            "reports": ("nav_reports", ft.Icons.INSIGHTS, ft.Icons.INSIGHTS),
            "settings": ("nav_settings", ft.Icons.SETTINGS_OUTLINED, ft.Icons.SETTINGS),
        }
        selected = self._compact_selected_index()
        if tuple(button.data for button in self.bottom_buttons) != bottom:
            self.bottom_buttons = []
            self.bottom_items = []
            for screen in bottom:
                label, icon, _selected_icon = destinations[screen]
                content, indicator, icon_control, label_control = self._bottom_item_content(
                    self.tr(label), icon
                )
                self.bottom_buttons.append(
                    ft.TextButton(
                        key=navigation_key(screen),
                        content=content,
                        data=screen,
                        height=80,
                        style=ft.ButtonStyle(
                            padding=0,
                            shape=ft.RoundedRectangleBorder(radius=0),
                            **self._menu_focus(),
                        ),
                        on_click=self._bottom_selected,
                    )
                )
                self.bottom_items.append((indicator, icon_control, label_control))
            self.bottom_semantics = [ft.Semantics(content=button) for button in self.bottom_buttons]
            # Announce each button and its selection as one accessible action.
            slots = [
                ft.Container(expand=1, content=ft.MergeSemantics(content=semantics))
                for semantics in self.bottom_semantics
            ]
            middle = len(slots) // 2
            self.navigation_row.controls = [*slots[:middle], self.bottom_add_slot, *slots[middle:]]
        add_label = self.tr("add_transaction")
        self.bottom_add.tooltip = ft.Tooltip(add_label, exclude_from_semantics=True)
        self.bottom_add_semantics.label = add_label
        for index, (button, semantics, screen, item) in enumerate(
            zip(self.bottom_buttons, self.bottom_semantics, bottom, self.bottom_items, strict=True)
        ):
            label, icon, selected_icon = destinations[screen]
            indicator, icon_control, label_control = item
            is_selected = index == selected
            semantics.selected = index == selected
            semantics.label = (
                f"{self.tr(label)}, {self.tr('notification_pending_count', count=pending)}"
                if screen == "transactions" and pending
                else None
            )
            button.tooltip = ft.Tooltip(self.tr(label), exclude_from_semantics=True)
            indicator.bgcolor = ft.Colors.PRIMARY_FIXED if is_selected else None
            icon_control.icon = selected_icon if is_selected else icon
            icon_control.badge = badge if screen == "transactions" else None
            icon_control.color = (
                ft.Colors.ON_PRIMARY_FIXED if is_selected else ft.Colors.ON_SECONDARY_FIXED
            )
            label_control.value = self.tr(label)
        self.nav_rail.destinations = [
            ft.NavigationRailDestination(
                label=(
                    ft.Semantics(
                        content=ft.Text(self.tr(label)),
                        label=f"{self.tr(label)}, "
                        f"{self.tr('notification_pending_count', count=pending)}",
                        exclude_semantics=True,
                    )
                    if screen == "transactions" and pending
                    else ft.Semantics(
                        content=ft.Text(self.tr(label)),
                        label=self.tr("update_label_available", label=self.tr(label)),
                        exclude_semantics=True,
                    )
                    if screen == "settings" and update_dot
                    else self.tr(label)
                ),
                icon=ft.Icon(
                    icon,
                    color=ft.Colors.ON_SECONDARY_FIXED,
                    badge=badge
                    if screen == "transactions"
                    else update_dot
                    if screen == "settings"
                    else None,
                ),
                selected_icon=ft.Container(
                    content=ft.Icon(
                        selected_icon,
                        color=ft.Colors.ON_PRIMARY_FIXED,
                        badge=badge
                        if screen == "transactions"
                        else update_dot
                        if screen == "settings"
                        else None,
                    ),
                    width=56,
                    height=32,
                    alignment=ft.Alignment.CENTER,
                    border_radius=16,
                    bgcolor=ft.Colors.PRIMARY_FIXED,
                ),
            )
            for screen in RAIL_DESTINATIONS
            for label, icon, selected_icon in [destinations[screen]]
        ]
        navigation_screen = self._navigation_screen()
        self.nav_rail.selected_index = RAIL_DESTINATIONS.index(navigation_screen)
        if self._desktop_pointer:
            if tuple(button.data for button in self.desktop_rail_buttons) != RAIL_DESTINATIONS:
                self.desktop_rail_buttons = [
                    ft.TextButton(
                        key=navigation_key(screen),
                        data=screen,
                        on_click=self._bottom_selected,
                        style=ft.ButtonStyle(
                            padding=0,
                            shape=ft.RoundedRectangleBorder(radius=24),
                            mouse_cursor=click_cursor(),
                            **self._menu_focus(),
                        ),
                    )
                    for screen in RAIL_DESTINATIONS
                ]
                self.desktop_rail_semantics = [
                    ft.Semantics(content=button, container=True)
                    for button in self.desktop_rail_buttons
                ]
                self.desktop_rail.controls = [
                    ft.MergeSemantics(content=semantics)
                    for semantics in self.desktop_rail_semantics
                ]
            expanded = self.screen_class == ScreenClass.EXPANDED
            self.desktop_rail.width = 224 if expanded else 78
            for button, semantics, screen in zip(
                self.desktop_rail_buttons,
                self.desktop_rail_semantics,
                RAIL_DESTINATIONS,
                strict=True,
            ):
                label, icon, selected_icon = destinations[screen]
                is_selected = screen == self._navigation_screen()
                indicator = ft.Container(
                    content=ft.Icon(
                        selected_icon if is_selected else icon,
                        badge=update_dot if screen == "settings" else None,
                        size=24,
                        color=(
                            ft.Colors.ON_PRIMARY_FIXED
                            if is_selected
                            else ft.Colors.ON_SECONDARY_FIXED
                        ),
                    ),
                    width=56,
                    height=32,
                    alignment=ft.Alignment.CENTER,
                    border_radius=16,
                    bgcolor=ft.Colors.PRIMARY_FIXED if is_selected else None,
                )
                text = ft.Text(
                    self.tr(label),
                    size=14 if expanded else 12,
                    color=ft.Colors.ON_SECONDARY_FIXED,
                    max_lines=1,
                    overflow=ft.TextOverflow.ELLIPSIS,
                    expand=expanded,
                )
                button.content = (
                    ft.Row(
                        [
                            ft.Container(
                                width=78, content=indicator, alignment=ft.Alignment.CENTER
                            ),
                            text,
                        ],
                        spacing=0,
                    )
                    if expanded
                    else ft.Column(
                        [indicator, text],
                        spacing=4,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        alignment=ft.MainAxisAlignment.CENTER,
                    )
                )
                button.width = 224 if expanded else 78
                button.height = 48 if expanded else 68
                button.tooltip = ft.Tooltip(self.tr(label), exclude_from_semantics=True)
                semantics.selected = is_selected
                semantics.label = (
                    self.tr("update_label_available", label=self.tr(label))
                    if screen == "settings" and update_dot
                    else None
                )
        compact = self.screen_class == ScreenClass.COMPACT
        menu_screens = {
            screen: (destinations[screen][0], destinations[screen][1]) for screen in overflow
        }
        self.overflow_menu.items = self._more_items(
            self.overflow_menu.items, menu_screens, update_dot
        )
        inbox = self.notification_inbox
        if inbox is not None:
            # The inbox replaces the screen header, so its own menu carries these entries.
            inbox.set_more(
                self._more_items(inbox.more, menu_screens, update_dot) if compact else [],
                update_dot if compact else None,
            )
        self.overflow_menu.tooltip = ft.Tooltip(self.tr("nav_more"), exclude_from_semantics=True)
        more_content = ft.Container(
            content=ft.Icon(
                ft.Icons.MORE_HORIZ, color=ft.Colors.ON_SURFACE_VARIANT, badge=update_dot
            ),
            width=48,
            height=48,
            alignment=ft.Alignment.CENTER,
        )
        self.overflow_menu.content = (
            ft.GestureDetector(content=more_content, mouse_cursor=ft.MouseCursor.CLICK)
            if self._desktop_pointer
            else more_content
        )
        self.more_semantics.selected = selected == len(bottom)
        # The button is an icon without text, so its name is always given here.
        self.more_semantics.label = (
            self.tr("update_label_available", label=self.tr("nav_more"))
            if update_dot
            else self.tr("nav_more")
        )
        self.overflow_menu.visible = compact and bool(overflow)
        self.more_semantics.visible = self.more_slot.visible = self.overflow_menu.visible
        desktop = self.desktop_navigation
        self.navigation_back.visible = desktop
        self.navigation_back.disabled = self.history_index == 0
        self.navigation_back.tooltip = self.tr("nav_back")
        self.navigation_forward.visible = desktop
        self.navigation_forward.disabled = self.history_index + 1 == len(self._history)
        self.navigation_forward.tooltip = self.tr("nav_forward")

    def _more_items(
        self,
        items: list[ft.PopupMenuItem],
        screens: dict[str, tuple[str, ft.IconData]],
        update_dot: ft.Badge | None,
    ) -> list[ft.PopupMenuItem]:
        """One menu's entries for `screens`, kept between builds.

        Each menu passes its own list: a control cannot be in two menus.
        """
        if tuple(item.data for item in items if item.data) != tuple(screens):
            items = []
            for screen in screens:
                if screen == "settings" and items:
                    items.append(ft.PopupMenuItem())
                items.append(ft.PopupMenuItem(data=screen, on_click=self._overflow_selected))
        for item in items:
            if isinstance(item.data, str):
                label, icon = screens[item.data]
                with_dot = item.data == "settings" and update_dot is not None
                item.content = (
                    ft.Semantics(
                        content=ft.Text(self.tr(label)),
                        label=self.tr("update_label_available", label=self.tr(label)),
                        exclude_semantics=True,
                    )
                    if with_dot
                    else self.tr(label)
                )
                item.icon = ft.Icon(icon, badge=update_dot) if with_dot else icon
        return items

    @staticmethod
    def _bottom_item_content(
        label: str, icon: ft.IconData
    ) -> tuple[ft.Column, ft.Container, ft.Icon, ft.Text]:
        icon_control = ft.Icon(icon, size=24)
        indicator = ft.Container(
            content=icon_control,
            width=64,
            height=32,
            alignment=ft.Alignment.CENTER,
            border_radius=16,
        )
        label_control = ft.Text(
            label,
            size=12,
            color=ft.Colors.ON_SECONDARY_FIXED,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        return (
            ft.Column(
                [indicator, label_control],
                height=80,
                spacing=4,
                alignment=ft.MainAxisAlignment.CENTER,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            indicator,
            icon_control,
            label_control,
        )

    def _build_screens(self) -> None:
        version, build = release_identity()
        self.welcome_content.controls = [
            ft.Text(self.tr("welcome_title"), size=22, weight=ft.FontWeight.W_600),
            ft.Text(self.tr("welcome_body"), selectable=True),
            ft.Text(self.tr("welcome_step")),
            self.welcome_select_button,
            self.welcome_setup_button,
            ft.TextButton(
                self.tr("create_account"),
                icon=ft.Icons.PERSON_ADD,
                on_click=self._go_accounts,
                disabled=not (self.journal and self.journal.ready),
            ),
        ]
        ready = self.journal is not None and self.journal.ready
        self.welcome.visible = not ready or not bool(self.journal and self.journal.ledger.accounts)
        self.home_screen.controls = [
            self.welcome,
            home_heading(
                self.tr("home_balances"),
                self.home_accounts_open,
                left_padding=12,
            ),
            self.home_balances,
            ft.Text(self.tr("home_recent"), size=21, weight=ft.FontWeight.W_600),
            self.home_activity,
        ]
        self.fab_label.value = self.header_add.content = self.tr("add_transaction")
        self._set_fab_ready(ready)
        self.transactions_screen.controls = [
            self.notification_banner,
            self.operations_filters,
            self.operations.chips,
            self.operations_totals,
            self.operations.summary_help,
            self.operations.navigation[0],
            self.history,
            self.operations.status,
            self.operations_pager_frame,
        ]
        inbox = self._open_inbox()
        if inbox is not None:
            inbox.render()
            self.transactions_screen.controls = [inbox.control]
        self.transactions_screen.expand = inbox is not None
        self.accounts_panel_content.controls = [
            action_toolbar(self.account_save),
            self.account_list,
        ]
        self.categories_panel_content.controls = [
            action_toolbar(self.category_save),
            self.category_list,
        ]
        self.accounts_screen.controls = [self.accounts_panel]
        self.categories_screen.controls = [self.categories_panel]
        self.category_root.label = self.tr("incoming_type")
        self.category_root.options = [
            ft.DropdownOption(key="Expenses", text=self.tr("kind_expense")),
            ft.DropdownOption(key="Income", text=self.tr("kind_income")),
        ]
        self._refresh_category_parent_options()
        folder_ready = self.journal is not None and self.journal.ready
        self.access.value = self.tr("access_ok") if folder_ready else self.tr("access_unchecked")
        self.folder_label.value = self._folder_text()
        filename = self._filename()
        # A file never saved here that cannot be read gets no recovery review: none could pass.
        state = self.journal.storage.recovery if self.journal is not None else None
        review = (
            state is not None
            and state.required
            and not (state.first_open and self._refusal() is not None)
        )
        if self.current_screen != "settings":
            self.ai_panel.clear_draft()
        self.ai_panel.render()
        self.beancount_heading.value = self.tr("beancount_section")
        self.about_content.controls = [
            ft.Text(self.tr("about"), size=18),
            ft.Text(self.tr("about_body")),
            ft.Text(f"{self.tr('app_version')}: {version} ({build})"),
            *self._update_controls(),
        ]
        device_section = settings_section(
            ft.Column(
                [
                    ft.Text(self.tr("device_settings"), size=18),
                    ft.Text(self.tr("language"), size=18),
                    settings_field(ft.Row([FieldSurface(self.language_choice)])),
                    ft.Text(self.tr("color_theme"), size=18),
                    settings_field(
                        ft.Row(
                            [
                                ft.Semantics(
                                    content=FieldSurface(self.color_theme_choice),
                                    identifier=COLOR_THEME_IDENTIFIER,
                                    expand=True,
                                )
                            ]
                        )
                    ),
                    ft.Text(self.tr("appearance"), size=18),
                    settings_field(ft.Row([FieldSurface(self.theme_choice)])),
                    ft.Text(self.tr("motion"), size=18),
                    settings_field(ft.Row([self.motion_field])),
                    ft.Text(self.tr("timezone"), size=18),
                    ft.Text(self.tr("timezone_help")),
                    settings_field(ft.Row([FieldSurface(self.timezone_choice)])),
                    action_toolbar(self.timezone_save),
                ],
                spacing=12,
            ),
        )
        device_section.key = ft.ScrollKey(DEVICE_SECTION_KEY)
        self.settings_screen.controls = [
            settings_section(
                ft.Column(
                    [
                        ft.Text(self.tr("storage_section"), size=18),
                        ft.Text(self.tr("storage_explanation")),
                        ft.Text(
                            self.tr("storage_filename", name=filename or ""),
                            visible=filename is not None,
                        ),
                        self.folder_label,
                        self.access,
                        action_toolbar(self.select_button, self.reload_button),
                        ft.Text(self.tr("setup_settings_help"), size=12),
                        action_toolbar(self.setup_button),
                        ft.TextButton(
                            self.tr("recovery_review"),
                            on_click=self._review_recovery,
                            visible=review,
                        ),
                        ft.Divider(),
                        ft.Text(self.tr("backups_title"), size=18),
                        self.backup_cleanup,
                        ft.Text(self.tr("backups_policy")),
                        ft.Text(self.tr("backups_protected"), size=12),
                        action_toolbar(self.backup_clean_button),
                    ],
                    spacing=12,
                ),
            ),
            device_section,
            settings_section(
                ft.Column(
                    [
                        ft.Text(self.tr("home_section"), size=18),
                        self.home_budgets_toggle,
                        *self._home_currency_controls(),
                    ],
                    spacing=12,
                ),
            ),
            settings_section(
                ft.Column(
                    [
                        ft.Text(self.tr("journal_defaults"), size=18),
                        self.shared_legacy_notice,
                        self.shared_review,
                        settings_field(ft.Row([FieldSurface(self.default_account)])),
                        ft.Text(self.tr("default_account_help"), size=12),
                        action_toolbar(self.default_account_save),
                        self.default_account_notice,
                        ft.Divider(),
                        self.fee_category_settings,
                        ft.Text(self.tr("fee_categories_help"), size=12),
                        settings_field(self.default_fee_row),
                        action_toolbar(self.default_fee_save),
                        self.default_fee_notice,
                    ],
                    spacing=12,
                ),
            ),
            self.about_section,
            self.ai_section,
            self.beancount_section,
            ft.Row([self.diagnostics_toggle]),
            self.diagnostics,
        ]
        if self.notification_supported:
            self.notification_heading.value = self.tr("notification_settings_title")
            self.notification_toggle_label.value = self.tr("notification_experimental_enable")
            self.notification_toggle.value = self.notification_opted_in
            self.notification_preference_error.value = self.tr("notification_experimental_error")
            self.notification_preference_error.visible = self.notification_preference_failed
            self.notification_details.visible = self.notification_opted_in
            if self.notification_settings is not None:
                self.notification_details.controls = [self.notification_settings.control]
            else:
                self.notification_retry.content = self.tr("notification_settings_refresh")
                self.notification_retry.disabled = self.notification_initializing
                self.notification_details.controls = [
                    ft.Text(
                        self.tr(
                            "notification_state_error" if self.notification_failed else "ai_loading"
                        )
                    ),
                    self.notification_retry,
                ]
            self.settings_screen.controls.insert(
                self.settings_screen.controls.index(self.about_section), self.notification_section
            )
        self.backup_cleanup.label = self.tr("backups_automatic")
        self.backup_cleanup.value = self.auto_backup_cleanup
        self.home_budgets_label.value = self.tr("home_budgets_show")
        self.home_budgets_toggle.value = self.show_home_budgets
        self.beancount_toggle_label.value = self.tr("beancount_setting")
        self.beancount_help.value = self.tr("beancount_help")
        self.beancount_toggle.value = self.show_codes
        self.beancount_toggle.disabled = self.beancount_toggle_tile.disabled = not folder_ready
        self.backup_clean_button.content = self.tr("backups_clean")
        self.backup_clean_button.disabled = not folder_ready
        screens = {
            "home": self.home_screen,
            "transactions": self.transactions_screen,
            "accounts": self.accounts_screen,
            "categories": self.categories_screen,
            "reports": self.reports_screen,
            "budgets": self.budgets_screen,
            "settings": self.settings_screen,
            "journal": self.journal_viewer,
        }
        content = screens[self.current_screen]
        refusal = self._refusal()
        if self.lost is None:
            self.lost_view.clear()
        if refusal is None or self.lost is not None:
            self.refused_view.clear()
        # Outside show(), which returns early for a refusal it already shows.
        self.refused_view.show_engine_hint(
            self._new_engine_place() if self._new_engine_used() else None
        )
        if self.current_screen in DATA_SCREENS:
            if self.lost is not None:
                self.lost_view.show(self.lost)
                content = self.lost_view
            elif refusal is not None:
                self.refused_view.show(refusal)
                content = self.refused_view
        self.screen_host.content = content

    def _open_inbox(self) -> NotificationInbox | None:
        """The notification inbox, while it stands in for the Transactions screen."""
        # A refused or lost journal takes the list's place; it returns after a successful reload.
        if self.notification_available and self.notification_inbox_open and self._blocked() is None:
            return self.notification_inbox
        return None

    def _refusal(self) -> JournalRefusal | None:
        return self.journal.refusal if self.journal is not None else None

    def _blocked(self) -> JournalRefusal | JournalRef | None:
        """Why the data screens cannot show the journal, if they cannot."""
        return self.lost or self._refusal()

    def _note_shown_block(self) -> bool:
        """Whether a view in place of the screens came, went or changed since the last call."""
        shown = self._blocked() if self.current_screen in DATA_SCREENS else None
        changed = shown is not self._shown_block
        self._shown_block = shown
        if changed and shown is not None and self.page:
            self.page.run_task(self.body.scroll_to, offset=0, duration=0)
        return changed

    def _inbox_shown(self) -> bool:
        return self.current_screen == "transactions" and self._open_inbox() is not None

    def _selected_index(self) -> int | None:
        screen = self._navigation_screen()
        if self.screen_class != ScreenClass.COMPACT:
            return RAIL_DESTINATIONS.index(screen)
        return self._compact_selected_index()

    def _compact_selected_index(self) -> int | None:
        bottom, overflow = mobile_destination_groups()
        screen = self._navigation_screen()
        if screen in overflow:
            return len(bottom)
        return bottom.index(screen) if screen in bottom else None

    def _navigation_screen(self) -> str:
        return "settings" if self.current_screen == "journal" else self.current_screen

    def _apply_layout(self, width: float | None) -> None:
        self.screen_class = screen_class(width)
        self.vertical_alignment = (
            ft.CrossAxisAlignment.STRETCH
            if self._desktop_pointer and self.screen_class != ScreenClass.COMPACT
            else ft.CrossAxisAlignment.CENTER
        )
        self._set_category_menu_row(self.operations_category_row, self.operations_category)
        self._set_category_menu_row(self.default_fee_row, self.default_fee)
        self.budgets.update_category_menu_layout()
        _bottom, overflow = mobile_destination_groups()
        secondary = self._navigation_screen() in overflow
        if not self.startup_complete or self.setup is not None:
            if self.setup is not None and self.startup_complete:
                self.setup.apply_layout(width, self.screen_class == ScreenClass.COMPACT)
                self.controls = [self.setup]
            else:
                self.controls = [self.startup_spinner]
            if self.page:
                self.page.bottom_appbar = None
                self.page.floating_action_button = None
            return
        if self.screen_class == ScreenClass.COMPACT:
            self.controls = [self.main]
            self.body.width = width
            if self.page:
                self.page.bottom_appbar = self.navigation_bar
            rail_width = 0
        else:
            expanded = self.screen_class == ScreenClass.EXPANDED
            rail_width = 236 if expanded else 90
            self.nav_rail.extended = expanded
            self.nav_rail.label_type = ft.NavigationRailLabelType.ALL if not expanded else None
            self.body.width = max(320, (width or 900) - rail_width)
            self.controls = (
                [self.desktop_rail_surface, self.desktop_rail_divider, self.main]
                if self._desktop_pointer
                else [
                    ft.Container(
                        bgcolor=ft.Colors.SECONDARY_FIXED,
                        padding=ft.Padding.symmetric(horizontal=5),
                        content=self.nav_rail,
                    ),
                    ft.VerticalDivider(width=1),
                    self.body,
                ]
            )
            if self.page:
                self.page.bottom_appbar = None
        available = max(0, (self.body.width or 390) - 40)
        self.home_budgets_label.width = min(300, max(80, available - 108))
        self.accounts_panel.width = self.categories_panel.width = available
        action_width = available if available < 560 else 240
        self.account_save.width = self.category_save.width = action_width
        self.budgets.add.width = self.budgets.history.width = action_width
        if self._desktop_pointer:
            # As high as the add button in the header.
            self.account_save.height = self.category_save.height = 40
            self.budgets.add.height = self.budgets.history.height = 40
        self._build_navigation()
        self.home_budgets.sync()
        self._build_home_layout()
        self._update_transaction_separators()
        # The inbox has its own app bar and scrolling list, which need the whole height.
        inbox_shown = self._inbox_shown()
        self.screen_header.visible = not inbox_shown
        self.body.scroll = None if inbox_shown else ft.ScrollMode.AUTO
        frame = self.body.controls[-1]
        assert isinstance(frame, ft.Container)
        frame.padding = self._screen_padding()
        # Room for the floating button, which only a wide touch screen has.
        compact = self.screen_class == ScreenClass.COMPACT
        clearance = None if compact or self._desktop_pointer else ft.Padding.only(bottom=96)
        self.report_balances_frame.padding = self.operations_pager_frame.padding = clearance
        self.screen_host.padding = (
            clearance if self.current_screen in {"home", "budgets"} or secondary else None
        )
        if self.current_screen == "reports" and (
            self._report_two_columns() != self._report_two_columns_shown
        ):
            self._render_reports()
        if self.page:
            self.motion_box.height = field_height(self.page.platform)
            self.fab_label.value = self.header_add.content = self.tr("add_transaction")
            self._set_fab_ready(bool(self.journal and self.journal.ready))
            adding = not (
                compact
                or inbox_shown
                or (self._blocked() is not None and self.current_screen in DATA_SCREENS)
            )
            self.header_add.visible = adding and self._desktop_pointer
            self.page.floating_action_button = (
                self.fab if adding and not self._desktop_pointer else None
            )

    def _build_home_layout(self) -> None:
        balance_width = (
            self.accounts_panel.width
            if self.screen_class == ScreenClass.COMPACT and self._mobile_item_actions
            else 250
        )
        for card in self.home_balances.controls:
            if isinstance(card, ft.Container):
                card.width = balance_width
        if self.screen_class == ScreenClass.EXPANDED:
            self.home_screen.controls = [
                self.welcome,
                ft.Row(
                    [
                        ft.Container(
                            expand=3,
                            content=ft.Column(
                                [
                                    home_heading(
                                        self.tr("home_balances"),
                                        self.home_accounts_open,
                                        left_padding=12,
                                    ),
                                    self.home_balances,
                                    self.home_budgets,
                                ],
                                spacing=12,
                            ),
                        ),
                        ft.Container(
                            expand=2,
                            content=ft.Column(
                                [
                                    home_heading(
                                        self.tr("home_recent"),
                                        self.home_transactions_open,
                                        left_padding=12,
                                    ),
                                    self.home_activity,
                                ],
                                spacing=12,
                            ),
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    spacing=24,
                ),
            ]
        elif self.current_screen == "home":
            self.home_screen.controls = [
                self.welcome,
                home_heading(
                    self.tr("home_balances"),
                    self.home_accounts_open,
                    left_padding=12,
                ),
                self.home_balances,
                home_heading(
                    self.tr("home_recent"),
                    self.home_transactions_open,
                    left_padding=12,
                ),
                self.home_activity,
                self.home_budgets,
            ]
        self.home_budgets.render()

    def _refresh_key(self) -> tuple[object, ...]:
        journal = self.journal
        ready = bool(journal and journal.ready)
        return (
            id(journal),
            id(journal.ledger) if journal else None,
            ready,
            journal.today() if journal and ready else None,
            self.language,
            self.icon_revision,
            self.default_account_id,
            self.fee_preferences,
            self.show_codes,
            self.lost,
        )

    def _leave_hidden_journal_viewer(self) -> None:
        if self.current_screen == "journal" and not self.show_codes:
            self.journal_viewer.clear()
            self._journal_viewer_back()

    def _refresh(self) -> None:
        self._refresh_external_notices()
        self._leave_hidden_journal_viewer()
        ready = self.journal is not None and self.journal.ready
        for control in (self.account_save, self.category_save):
            control.disabled = not ready
        self.reload_button.disabled = self.journal is None and self.lost is None
        self.operating_currencies.disabled = not ready
        self.default_fee.disabled = self.default_fee_save.disabled = not ready
        self.fee_category_settings.disabled = not ready
        self.balance_warning.visible = False
        self.balance_warning.value = ""
        self.check_warning.visible = False
        self.check_warning.value = ""
        self._account_checks = {}
        self._sync_operations_filters()
        if not ready or self.journal is None:
            self.account_list.controls = [ft.Text(self.tr("accounts_empty"))]
            self.category_list.controls = [ft.Text(self.tr("categories_empty"))]
            self.operations.sync()
            self.operations_totals.visible = False
            self.operations_totals_values.controls = []
            self.home_balances.controls = [ft.Text(self.tr("home_no_accounts"))]
            self.home_activity.controls = [ft.Text(self.tr("home_no_transactions"))]
            self._refresh_labels()
            self._render_reports()
            self._rendered_key = self._refresh_key()
            self._sync_blocked_frame()
            return

        ledger = self.journal.ledger
        warnings = ledger.balance_warnings(today=self.journal.today())
        self.balance_warning.visible = bool(warnings)
        self.balance_warning.value = (
            self.tr("transfer_negative")
            + " "
            + ", ".join(a.name for a in ledger.accounts if a.id in warnings)
        )
        self._refresh_checks(ledger)
        if self.default_fee_journal is not self.journal or (
            self.default_fee.value == self.default_fee_original
            and self.fee_branches_draft == self.fee_branches_original
        ):
            self.default_fee.value = self._default_fee_choice()
            self.default_fee_original = self.default_fee.value
            self.default_fee_journal = self.journal
            self.default_fee_source = self.journal.source
            self.fee_branches_draft = self.fee_preferences.branches
            self.fee_branches_original = self.fee_preferences.branches
        if (
            self.operating_journal is not self.journal
            or self.operating_currencies.value == self.operating_original
        ):
            self.operating_original = " ".join(ledger.operating_currencies)
            self.operating_currencies.value = self.operating_original
            self.operating_source = self.journal.source
            self.operating_journal = self.journal
        self._set_fab_ready(True)
        balances = ledger.balances(today=self.journal.today())
        today = self.journal.today()
        currency_order = {
            currency: index for index, currency in enumerate(ledger.operating_currencies)
        }

        def by_currency(
            accounts: Iterable[Account],
            keep: Callable[[Account, str], bool] = lambda account, currency: True,
        ) -> list[tuple[str, list[Account]]]:
            """An account is listed in each currency it holds, with that currency's balance."""
            grouped: dict[str, list[Account]] = defaultdict(list)
            for account in accounts:
                for currency in ledger.account_currencies(account.id):
                    if keep(account, currency):
                        grouped[currency].append(account)
            return [
                (currency, sorted(items, key=lambda account: (account.name, account.id)))
                for currency, items in sorted(
                    grouped.items(),
                    key=lambda item: (currency_order.get(item[0], len(currency_order)), item[0]),
                )
            ]

        currency_groups = by_currency(ledger.accounts)
        # A closed account with nothing left on it is history, as in Fava: Home leaves it out.
        home_groups = by_currency(
            ledger.accounts,
            lambda account, currency: (
                not (account.closed_by(today) and not balances[account.id].get(currency))
            ),
        )
        # Nothing is posted to these and none is declared, so there is no balance to show.
        no_currency = sorted(
            (a for a in ledger.accounts if not ledger.account_currencies(a.id)),
            key=lambda account: (account.name, account.id),
        )
        self.home_balances.controls = [
            ft.Container(
                width=250,
                padding=16,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border_radius=12,
                content=ft.Column(
                    [
                        ft.Text(self.tr("currency_group", currency=currency), size=16),
                        *[
                            ft.Column(
                                [
                                    self._entity_label(
                                        account.id,
                                        ft.Text(
                                            self._entity_display_name(account.id, account.name)
                                        ),
                                    ),
                                    *self._closed_caption(account),
                                    ft.Text(
                                        self._account_balance_text(
                                            account.id,
                                            balances[account.id].get(currency, ZERO),
                                            currency,
                                        ),
                                        text_align=ft.TextAlign.RIGHT,
                                    ),
                                ],
                                spacing=2,
                                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                            )
                            if account.id.startswith("Liabilities:")
                            else ft.Row(
                                [
                                    self._home_account_name(account),
                                    ft.Text(
                                        format_amount(
                                            balances[account.id].get(currency, ZERO),
                                            self.language,
                                            currency,
                                        )
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            )
                            for account in accounts
                        ],
                    ],
                    spacing=10,
                ),
            )
            for currency, accounts in home_groups
        ] or [ft.Text(self.tr("home_no_accounts"))]
        self._render_operations_totals(ledger, balances)
        names = {
            account.id: self._entity_display_name(account.id, account.name)
            for account in ledger.accounts
        }
        names.update(
            {
                category.id: self._entity_display_name(category.id, category.name)
                for category in ledger.categories
            }
        )
        names.update(equity_names(ledger))
        transactions = nlargest(
            5,
            ledger.transactions,
            key=self._transaction_sort_key,
        )
        self.operations.sync()
        self.home_activity.controls = self._transaction_groups(
            transactions[:5], names, compact=True
        ) or [ft.Text(self.tr("home_no_transactions"))]
        self._update_transaction_separators()
        self.account_list.controls = [
            ft.Container(
                padding=8,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border_radius=12,
                content=ft.Column(
                    [
                        self._account_group_title(self.tr("currency_group", currency=currency)),
                        ft.Column(
                            [
                                self._entity_card(
                                    account, balances[account.id].get(currency, ZERO), currency
                                )
                                for account in accounts
                            ],
                            spacing=4,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                    ],
                    spacing=10,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            )
            for currency, accounts in currency_groups
        ]
        if no_currency:
            self.account_list.controls.append(
                ft.Container(
                    padding=8,
                    bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                    border_radius=12,
                    content=ft.Column(
                        [
                            self._account_group_title(self.tr("no_currency_group")),
                            ft.Column(
                                [self._entity_card(account) for account in no_currency],
                                spacing=4,
                                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                            ),
                        ],
                        spacing=10,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                )
            )
        if not self.account_list.controls:
            self.account_list.controls = [ft.Text(self.tr("accounts_empty"))]
        self.category_list.controls = self._category_tree(ledger.categories)
        self._refresh_labels()
        self._build_home_layout()
        if self.current_screen == "reports":
            self._render_reports()
        self._rendered_key = self._refresh_key()
        self._sync_blocked_frame()

    def _sync_blocked_frame(self) -> None:
        """A fresh frame when a view in place of the screen comes or goes while it stays."""
        if not self._note_shown_block():
            return
        self._apply_layout((self.page.width or self.page.window.width) if self.page else 390)
        # As in `_show_screen`: Flet may otherwise apply stale child updates.
        self.body.controls[-1] = self._screen_frame()

    def _sync_operations_filters(self) -> None:
        ready = self.journal is not None and self.journal.ready
        ledger = self.journal.ledger if ready and self.journal else Ledger()
        self.operations_account.label = self.tr("budget_account")
        self.operations_category.label = self.tr("budget_category")
        for control, items, all_key in (
            (self.operations_account, ledger.accounts, "budget_all_accounts"),
            (self.operations_category, ledger.categories, "operations_all_categories"),
        ):
            identifiers = {item.id for item in items}
            if control is self.operations_category and self.operations.origin and control.value:
                # Undeclared or removed scoped categories must not broaden a drill-down.
                identifiers.add(control.value)
            if control.value not in identifiers:
                control.value = ""
            sorted_items = sorted(items, key=lambda item: item.id.split(":"))
            if control is self.operations_category:
                entities = [(item.id, item.name) for item in sorted_items]
                if control.value and control.value not in identifiers:
                    entities.append((control.value, control.value))
                    entities.sort(key=lambda item: item[0].split(":"))
                control.options = self._category_option_lines(
                    [
                        ft.DropdownOption(key="", text=self.tr(all_key)),
                        *self._category_form_options(entities),
                    ]
                )
            else:
                control.options = [
                    ft.DropdownOption(key="", text=self.tr(all_key)),
                    *self._account_options(
                        [item for item in sorted_items if isinstance(item, Account)],
                        include_currency=False,
                    ),
                ]
            control.leading_icon = self._entity_dropdown_icon(control.value or "")
            control.disabled = not ready
        self.operations_filter_toggle.tooltip = self.tr("operations_filters")
        self.operations_filter_toggle.selected = self.operations_filters.visible
        self.operations_filter_toggle.icon_color = (
            ft.Colors.PRIMARY
            if self.operations_account.value
            or self.operations_category.value
            or self.operations.scope != OperationScope()
            else None
        )

    def _operations_transactions(self, transactions: list[Transaction]) -> list[Transaction]:
        return list(self.operations.matching(transactions))

    def _operations_filter_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        if event.control is self.operations_category:
            self.operations.scope = replace(self.operations.scope, report_root="", unassigned=False)
        self._refresh()
        self.page.update()

    def _toggle_operations_filters(self, event: ft.Event[ft.IconButton]) -> None:
        self.operations_filters.visible = not self.operations_filters.visible
        self.operations_filter_toggle.selected = self.operations_filters.visible
        self.page.update()

    def _show_entity_operations(self, event: ft.Event[ft.IconButton]) -> None:
        kind, identifier, *rest = event.control.data
        self._navigate(
            "transactions",
            operations=OperationsLocation(
                account=identifier if kind == "account" else "",
                category=identifier if kind == "category" else "",
                scope=OperationScope(currency=rest[0]) if rest else OperationScope(),
            ),
        )

    def _open_scoped_operations(self, category: str, scope: OperationScope, *, origin: str) -> None:
        if self.journal is None or not self.journal.ready:
            self._error(LedgerError("crud_stale"), notify=True)
            return
        self._navigate(
            "transactions",
            operations=OperationsLocation(category=category, scope=scope, origin=origin),
        )

    def _sync_report_period(self) -> None:
        self.report_period.label = self.tr("report_period")
        self.report_period.options = [
            ft.DropdownOption(key="current_month", text=self.tr("report_current_month")),
            ft.DropdownOption(key="previous_month", text=self.tr("report_previous_month")),
            *(
                [
                    ft.DropdownOption(
                        key="month",
                        text=(
                            f"{self.tr(f'date_month_{self.report_month.month:02}')} "
                            f"{self.report_month.year}"
                        ),
                    )
                ]
                if self.report_month is not None
                else []
            ),
            ft.DropdownOption(key="current_year", text=self.tr("report_current_year")),
            ft.DropdownOption(key="custom", text=self.tr("report_custom_range")),
        ]
        self.report_previous.tooltip = self.tr("budget_previous")
        self.report_next.tooltip = self.tr("budget_next")
        self.report_month_navigation.visible = self.report_period.value in {
            "current_month",
            "previous_month",
            "month",
        }

    def _report_dates(self) -> tuple[date, date]:
        preset = self.report_period.value or "current_month"
        if preset == "custom":
            start = date.fromisoformat(self.report_start.values()[0])
            end = date.fromisoformat(self.report_end.values()[0])
            return start, end
        if preset == "month":
            if self.report_month is None:
                raise LedgerError("report_date_range")
            today = self._today()
            if self.report_month == today.replace(day=1):
                return period_bounds("current_month", today)
            return period_bounds("month", self.report_month)
        return period_bounds(preset, self._today())

    def _render_reports(self) -> None:
        self._sync_report_period()
        self.report_range.visible = self.report_period.value == "custom"
        self.report_error.visible = False
        self.report_error.value = ""
        try:
            start, end = self._report_dates()
            if end < start:
                raise LedgerError("report_date_range")
            if self.report_month_navigation.visible:
                self.report_month_label.value = (
                    f"{self.tr(f'date_month_{start.month:02}')} {start.year}"
                )
                self.report_previous.disabled = start == date.min
                self.report_next.disabled = start == date(9999, 12, 1)
        except LedgerError as exc:
            self.report_error.value = localized_error(self.language, exc)
            self.report_error.visible = True
            self.report_summary.controls = []
            self.report_balances.controls = []
            return

        if self.journal is None or not self.journal.ready:
            self.report_summary.controls = [ft.Text(self.tr("report_unavailable"))]
            self.report_balances.controls = []
            return

        ledger = self.journal.ledger
        if ledger is not self._report_ledger or (start, end) != self._report_range:
            self._report_data = period_report(ledger, start, end)
            self._report_balances = account_balances(ledger, start, end)
            self._report_ledger = ledger
            self._report_range = (start, end)
        report = self._report_data
        if report is None:
            raise RuntimeError("Report cache was not initialized.")
        two_columns = self._report_two_columns_shown = self._report_two_columns()
        self.report_balances.controls = self._report_balance_cards(
            self._report_balances, ledger.operating_currencies, two_columns
        )
        if not report.currencies:
            self.report_summary.controls = [ft.Text(self.tr("report_empty_period"))]
            return

        def metric(
            label_key: str, value: Decimal, currency: str, signed: bool = False
        ) -> ft.Control:
            return ft.Container(
                width=160,
                content=ft.Column(
                    [
                        ft.Text(self.tr(label_key), size=13),
                        ft.Text(
                            format_signed_amount(value, self.language, currency)
                            if signed
                            else format_amount(value, self.language, currency),
                            size=18,
                        ),
                    ],
                    spacing=4,
                ),
            )

        def category_section(
            title: str,
            categories: tuple[CategoryReport, ...],
            unassigned: tuple[tuple[str, Decimal], ...],
            currency: str,
            total: Decimal,
            root: str,
        ) -> ft.Column:
            def open_transactions(identifier: str | None, name: str) -> None:
                self._open_scoped_operations(
                    identifier or root,
                    OperationScope(
                        start=start,
                        end=end,
                        currency=currency,
                        report_root=root,
                        unassigned=identifier is None,
                    ),
                    origin="reports",
                )

            return self._report_category_section(
                title, categories, unassigned, currency, total, on_transactions=open_transactions
            )

        def category_block(item: CurrencyReport) -> ft.Control:
            expenses = category_section(
                "report_expense_categories",
                report.expense_categories,
                report.unassigned_expenses,
                item.currency,
                item.expenses,
                "Expenses",
            )
            income = category_section(
                "report_income_categories",
                report.income_categories,
                report.unassigned_income,
                item.currency,
                item.income,
                "Income",
            )
            if not two_columns:
                return ft.Column([expenses, ft.Divider(), income], spacing=12)
            expenses.col = income.col = 6
            return ft.ResponsiveRow(
                [expenses, income], spacing=32, vertical_alignment=ft.CrossAxisAlignment.START
            )

        self.report_summary.controls = [
            CompactTree(
                padding=16,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                border_radius=12,
                content=ft.Column(
                    [
                        ft.Text(self.tr("currency_group", currency=item.currency), size=18),
                        ft.Row(
                            [
                                metric("report_income", item.income, item.currency),
                                metric("report_expenses", item.expenses, item.currency),
                                metric("report_net", item.net, item.currency, signed=True),
                            ],
                            wrap=True,
                            spacing=12,
                            run_spacing=8,
                        ),
                        ft.Divider(),
                        category_block(item),
                    ],
                    spacing=12,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            )
            for item in report.currencies
        ]

    def _report_two_columns(self) -> bool:
        return (
            self.screen_class == ScreenClass.EXPANDED
            and (self.body.width or 0) >= REPORT_TWO_COLUMN_MIN_WIDTH
        )

    def _render_operations_totals(
        self, ledger: Ledger, balances: Mapping[str, Mapping[str, Decimal]]
    ) -> None:
        totals: dict[str, Decimal] = {}
        with localcontext() as context:
            context.prec = 50
            for account in ledger.accounts:
                for currency, amount in balances[account.id].items():
                    totals[currency] = totals.get(currency, Decimal("0")) + amount
        order = {currency: index for index, currency in enumerate(ledger.operating_currencies)}
        self.operations_totals_label.value = self.tr("operations_totals")
        self.operations_totals_values.controls = [
            ft.Text(
                format_amount(amount, self.language, currency),
                size=15,
                weight=ft.FontWeight.W_600,
                color=ft.Colors.ON_TERTIARY_FIXED,
                no_wrap=True,
            )
            for currency, amount in sorted(
                totals.items(), key=lambda pair: (order.get(pair[0], len(order)), pair[0])
            )
        ]
        self.operations_totals.visible = bool(totals)

    def _report_balance_cards(
        self,
        balances: tuple[AccountBalance, ...],
        operating: tuple[str, ...],
        two_columns: bool,
    ) -> list[ft.Control]:
        if not balances:
            return []
        grouped: dict[str, list[AccountBalance]] = defaultdict(list)
        for item in balances:
            grouped[item.currency].append(item)
        order = {currency: index for index, currency in enumerate(operating)}

        def row(item: AccountBalance) -> ft.Control:
            label = self._entity_label(
                item.identifier,
                ft.Text(
                    self._entity_display_name(item.identifier, item.name),
                    expand=True,
                ),
            )
            if status := self._status_label(item):
                label = ft.Column([label, status], spacing=0, expand=True)
            balance = ft.Text(
                self._account_balance_text(item.identifier, item.closing, item.currency),
                weight=ft.FontWeight.W_500,
                text_align=ft.TextAlign.RIGHT,
            )
            line = ft.Row([label, balance], alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
            if item.change == 0:
                return line
            detail = self.tr(
                "report_balance_detail",
                start=self._account_balance_text(item.identifier, item.opening, item.currency),
                change=format_signed_amount(item.change, self.language, item.currency),
            )
            return ft.Column(
                [line, ft.Text(detail, size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
                spacing=2,
            )

        return [
            ft.Text(self.tr("report_balances"), size=18, weight=ft.FontWeight.W_600),
            ft.ResponsiveRow(
                [
                    ft.Container(
                        col=6 if two_columns else 12,
                        padding=16,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border_radius=12,
                        content=ft.Column(
                            [
                                ft.Text(self.tr("currency_group", currency=currency), size=18),
                                *[row(item) for item in items],
                            ],
                            spacing=10,
                        ),
                    )
                    for currency, items in sorted(
                        grouped.items(), key=lambda pair: (order.get(pair[0], len(order)), pair[0])
                    )
                ],
                spacing=12,
                run_spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.START,
            ),
        ]

    def _report_category_section(
        self,
        title_key: str,
        categories: tuple[CategoryReport, ...],
        unassigned: tuple[tuple[str, Decimal], ...],
        currency: str,
        total: Decimal,
        *,
        stacked: bool = False,
        on_transactions: Callable[[str | None, str], None] | None = None,
    ) -> ft.Column:
        def percentage(amount: Decimal) -> str:
            if total == 0:
                return self.tr("report_percentage_unavailable")
            with localcontext() as context:
                context.prec = 50
                value = amount * 100 / total
            return f"{format_amount(value, self.language, places=2)}%"

        def category_line(
            label: ft.Control, amount: Decimal, identifier: str | None, name: str
        ) -> ft.Control:
            values: list[ft.Control] = [
                ft.Text(format_amount(amount, self.language, currency)),
                ft.Text(percentage(amount), width=72, text_align=ft.TextAlign.RIGHT),
            ]
            actions: list[ft.Control] = []
            if on_transactions is not None:
                callback = on_transactions
                actions.append(
                    ft.IconButton(
                        icon=ft.Icons.RECEIPT_LONG,
                        icon_size=20,
                        tooltip=f"{self.tr('show_operations')}: {name}",
                        on_click=lambda event: callback(identifier, name),
                    )
                )
            if not self._mobile_item_actions:
                values.extend(actions)
            if stacked:
                line: ft.Control = ft.Column(
                    [label, ft.Row(values, wrap=True, spacing=8, run_spacing=0)],
                    tight=True,
                    spacing=0,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                )
            else:
                label.expand = True
                line = ft.Row([label, *values], spacing=8)
            return (
                self._item_menu(line, name, actions)
                if actions and self._mobile_item_actions
                else line
            )

        def node(item: CategoryReport) -> ft.Control | None:
            children = [child for sub in item.children if (child := node(sub)) is not None]
            amount = item.amount(currency)
            if amount == 0 and not children:
                return None
            name = self._entity_display_name(item.identifier, item.name)
            label: ft.Control = self._entity_label(item.identifier, ft.Text(name))
            if status := self._status_label(item):
                label = ft.Column([label, status], spacing=0)
            title = category_line(label, amount, item.identifier, name)
            if children:
                return compact_tree_tile(ft.ExpansionTile(title=title, controls=children))
            return compact_tree_leaf(title)

        controls: list[ft.Control] = [
            ft.Text(self.tr(title_key), size=17, weight=ft.FontWeight.W_600)
        ]
        controls.extend(
            item
            for category in categories_by_amount(categories, currency)
            if (item := node(category)) is not None
        )
        unassigned_amount = dict(unassigned).get(currency, Decimal("0"))
        if unassigned_amount != 0:
            controls.append(
                compact_tree_leaf(
                    category_line(
                        ft.Text(self.tr("report_uncategorized")),
                        unassigned_amount,
                        None,
                        self.tr("report_uncategorized"),
                    )
                )
            )
        if len(controls) == 1:
            controls.append(ft.Text(self.tr("report_categories_empty")))
        return ft.Column(controls, spacing=0)

    def _report_period_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        self._render_reports()
        if self.page:
            self.page.update()

    def _report_step_month(self, offset: int) -> None:
        if not self.report_month_navigation.visible:
            return
        try:
            self.report_month = shift_month(self._report_dates()[0], offset)
        except LedgerError as exc:
            self.report_error.value = localized_error(self.language, exc)
            self.report_error.visible = True
        else:
            self.report_period.value = "month"
            self._render_reports()
        if self.page:
            self.page.update()

    def _report_previous_month(self, event: ft.Event[ft.IconButton]) -> None:
        self._report_step_month(-1)

    def _report_next_month(self, event: ft.Event[ft.IconButton]) -> None:
        self._report_step_month(1)

    def _report_date_changed(self, event: ft.Event[ft.TextField]) -> None:
        if self.report_period.value == "custom":
            self._render_reports()
            if self.page:
                self.page.update()

    def _category_label(self, identifier: str, name: str) -> str:
        depth = identifier.count(":") - 1
        label = f"{'  ' * depth}{name}"
        return f"{self.tr('kind_income')} · {label}" if identifier.startswith("Income:") else label

    def _category_tree(self, categories: tuple[Category, ...]) -> list[ft.Control]:
        items = {item.id: item for item in categories}
        children: dict[str, set[str]] = defaultdict(set)
        for item in categories:
            parts = item.id.split(":")
            for length in range(1, len(parts)):
                children[":".join(parts[:length])].add(":".join(parts[: length + 1]))

        def changed(event: ft.Event[ft.ExpansionTile]) -> None:
            self.category_expansion[str(event.control.data)] = event.data is True

        def node(identifier: str, continued: bool | None = None) -> ft.Control:
            item = items.get(identifier)
            root = identifier in {"Expenses", "Income"}
            title = (
                self.tr("categories_expenses" if identifier == "Expenses" else "categories_income")
                if root
                else self._entity_display_name(item.id, item.name)
                if item
                else identifier.rsplit(":", 1)[-1]
            )
            labels: list[ft.Control] = [
                ft.Text(title, size=14, weight=ft.FontWeight.W_600 if root else None)
            ]
            if item and self.show_codes:
                labels.append(self._code_caption(identifier))
            if item and (status := self._status_label(item)):
                labels.append(status)
            actions: list[ft.Control] = self._entity_actions(item) if item else []
            if root and not self._mobile_item_actions:
                # A top-level category; a heading has no tap menu on phones.
                actions = [self._add_subcategory_button(identifier, "create_category")]
            row: ft.Control = ft.Row(
                [
                    *self._entity_icon_controls(identifier),
                    ft.Column(labels, spacing=0, expand=True),
                    *([] if self._mobile_item_actions else actions),
                ],
                spacing=0,
            )
            if item and self._mobile_item_actions:
                # The menu wrapper must not make an expandable header taller than a leaf.
                row = self._item_menu(row, title, actions, min_height=TREE_ROW_HEIGHT)
            descendants = sorted(children.get(identifier, ()))
            control: ft.Control
            if descendants or root:
                tile = compact_tree_tile(
                    ft.ExpansionTile(
                        data=identifier,
                        title=row,
                        expanded=self.category_expansion.get(identifier, root),
                        on_change=changed,
                        controls=[
                            node(child, index < len(descendants) - 1)
                            for index, child in enumerate(descendants)
                        ]
                        or [ft.Text(self.tr("categories_empty"), size=12)],
                    )
                )
                tile.controls_padding = 0
                control = tile
            else:
                control = self._action_row(compact_tree_leaf(row, data=identifier))
            if continued is not None:
                return CategoryConnectorRow(
                    ft.Container(control, padding=ft.Padding.only(left=16)),
                    (continued,),
                    header_height=TREE_ROW_HEIGHT,
                )
            return control

        return [node("Expenses"), node("Income")]

    @staticmethod
    def _row_currency(item: Account | Category, currency: str) -> str:
        """The currency a row's actions are limited to; only where the account has no single one."""
        return currency if isinstance(item, Account) and item.single_currency is None else ""

    def _entity_actions(self, item: Account | Category, currency: str = "") -> list[ft.Control]:
        kind = "category" if isinstance(item, Category) else "account"
        limit = self._row_currency(item, currency)
        return [
            # First, so that the other icons stay where they are.
            *self._add_subcategory_actions(item),
            ft.IconButton(
                icon=ft.Icons.RECEIPT_LONG,
                tooltip=self.tr("show_operations"),
                data=(kind, item.id, limit) if limit else (kind, item.id),
                icon_size=20,
                on_click=self._show_entity_operations,
                style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT),
            ),
            *self._check_balance_actions(item, limit),
            ft.IconButton(
                icon=ft.Icons.EDIT_OUTLINED,
                tooltip=self.tr("crud_edit"),
                data=(kind, item.id),
                style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT)
                if kind == "category"
                else None,
                on_click=self._edit_entity,
            ),
            ft.IconButton(
                icon=ft.Icons.DELETE_OUTLINE,
                tooltip=self.tr("crud_delete"),
                data=(kind, item.id),
                style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT)
                if kind == "category"
                else None,
                on_click=self._delete_entity,
            ),
        ]

    def _add_subcategory_actions(self, item: Account | Category) -> list[ft.Control]:
        if not isinstance(item, Category):
            return []
        today = self.journal.today() if self.journal is not None else self._today()
        if not self._can_be_parent(item, today):
            return []
        return [self._add_subcategory_button(item.id, "add_subcategory")]

    def _add_subcategory_button(self, identifier: str, label: str) -> ft.IconButton:
        return ft.IconButton(
            icon=ft.Icons.ADD,
            tooltip=self.tr(label),
            data=("category", identifier),
            icon_size=20,
            on_click=self._add_subcategory,
            style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT),
        )

    def _add_subcategory(self, event: ft.Event[ft.IconButton]) -> None:
        """Open the category form under a row, or for a top-level category under a heading."""
        try:
            journal = self._require_journal()
            _, identifier = event.control.data
            root, _, path = identifier.partition(":")
            if path and not any(
                item.id == identifier and self._can_be_parent(item, journal.today())
                for item in journal.ledger.categories
            ):
                raise LedgerError("crud_missing")
            self._quick_category_dialog(
                journal,
                journal.source,
                None,
                roots=(root,),
                parent=identifier if path else None,
                editor=True,
                on_created=lambda created, _source: self._reveal_category(created),
            )
        except Exception as exc:
            self._error(exc, notify=True)

    def _reveal_category(self, identifier: str) -> None:
        """Open every parent of a new category, so that the list shows it."""
        parts = identifier.split(":")
        for length in range(1, len(parts)):
            self.category_expansion[":".join(parts[:length])] = True

    def _check_balance_actions(
        self, item: Account | Category, currency: str = ""
    ) -> list[ft.Control]:
        """Comparing with the real balance needs the engine that judges the checks."""
        if not isinstance(item, Account) or not self._new_engine_used():
            return []
        if self.journal is None or not self.journal.ready:
            return []
        if not self.journal.ledger.account_currencies(item.id):
            return []
        return [
            ft.IconButton(
                icon=ft.Icons.FACT_CHECK_OUTLINED,
                tooltip=self.tr("balance_check_action"),
                data=("account", item.id, currency) if currency else ("account", item.id),
                icon_size=20,
                on_click=self._check_balance,
                style=ft.ButtonStyle(visual_density=ft.VisualDensity.COMPACT),
            )
        ]

    def _check_balance(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            _, identifier, *rest = event.control.data
            account = next(
                (item for item in journal.ledger.accounts if item.id == identifier), None
            )
            if account is None:
                raise LedgerError("crud_missing")
            held = journal.ledger.account_currencies(account.id)
            currency = rest[0] if rest else held[0] if len(held) == 1 else ""
            if currency not in held:
                raise LedgerError(CURRENCY_REQUIRED)
            BalanceCheckDialog(
                self,
                journal,
                account,
                self._entity_display_name(account.id, account.name),
                currency=currency,
                compact=lambda: self.screen_class == ScreenClass.COMPACT,
            ).open()
        except LedgerError as exc:
            self._error(exc, notify=True)

    def _check_name(self, ledger: Ledger, identifier: str) -> str:
        for item in (*ledger.accounts, *ledger.categories, *ledger.equity_accounts):
            if item.id == identifier:
                return self._entity_display_name(item.id, item.name)
        return identifier

    def _check_difference(self, check: BalanceCheck) -> str:
        assert check.shown_difference is not None, "only a failing check has a difference"
        return format_signed_amount(check.shown_difference, self.language, check.currency)

    def _failing_checks_text(self, ledger: Ledger, failing: tuple[BalanceCheck, ...]) -> str:
        if len(failing) == 1:
            check = failing[0]
            return self.tr(
                "balance_check_failing_one",
                name=self._check_name(ledger, check.account),
                date=format_date(check.end_of, self.language),
                difference=self._check_difference(check),
            )
        return self.tr(
            "balance_check_failing_many",
            names=self._failing_names(ledger, failing),
        )

    def _failing_names(self, ledger: Ledger, failing: tuple[BalanceCheck, ...]) -> str:
        return ", ".join(
            dict.fromkeys(self._check_name(ledger, check.account) for check in failing)
        )

    def _refresh_checks(self, ledger: Ledger) -> None:
        """Group the checks by account for the rows; name the failing ones above every screen."""
        self._account_checks = self._grouped_checks(ledger)
        failing = failing_checks(ledger)
        self.check_warning.visible = bool(failing)
        self.check_warning.value = self._failing_checks_text(ledger, failing) if failing else ""

    @staticmethod
    def _grouped_checks(ledger: Ledger) -> dict[str, tuple[BalanceCheck, ...]]:
        grouped: dict[str, list[BalanceCheck]] = {}
        for check in ledger.balance_checks:
            grouped.setdefault(check.account, []).append(check)
        return {
            account: tuple(sorted(checks, key=lambda c: (c.date, c.line), reverse=True))
            for account, checks in grouped.items()
        }

    def _check_caption(self, item: Account, currency: str = "") -> ft.Text | None:
        checks = self._account_checks.get(item.id, ())
        if currency:
            checks = tuple(check for check in checks if check.currency == currency)
        check = caption_check(checks)
        if check is None:
            return None
        date_text = format_date(check.end_of, self.language)
        if check.failed:
            return ft.Text(
                self.tr(
                    "balance_check_failed_caption",
                    date=date_text,
                    difference=self._check_difference(check),
                ),
                size=12,
                color=ft.Colors.ERROR,
            )
        return ft.Text(self.tr("balance_check_passed_caption", date=date_text), size=12)

    def _account_balance_text(self, identifier: str, balance: Decimal, currency: str) -> str:
        if not identifier.startswith("Liabilities:"):
            return format_amount(balance, self.language, currency)
        return self.tr(
            "account_credit_balance" if balance > 0 else "account_debt_balance",
            amount=format_amount(-balance if balance < 0 else balance, self.language, currency),
        )

    def _action_row(
        self, content: ft.Control, *, padding: ft.PaddingValue | None = None
    ) -> HoverRow:
        return HoverRow(
            content,
            enabled=lambda: self.screen_class != ScreenClass.COMPACT,
            padding=padding,
        )

    def _item_menu_context(self) -> tuple[object, ...]:
        journal = self.journal
        return (
            id(journal),
            journal.source if journal else None,
            bool(journal and journal.ready),
            self.current_screen,
            self.history_index,
            self.operations.location(),
            id(self.operations.page),
            self.operations.busy,
            self.budgets.generation,
            self.budgets.month,
            self.budgets.category_id,
            self.budgets.currency.value,
            self.budgets.overspent.value,
            self.home_budgets.generation,
            self.home_budgets.cache_key,
            self._report_range,
            self.language,
            tuple(id(dialog) for dialog in self.page._dialogs.controls if dialog.open),
        )

    def _item_menu(
        self,
        content: ft.Control,
        name: str,
        actions: list[ft.Control],
        *,
        bgcolor: ft.ColorValue | None = None,
        min_height: int = 48,
    ) -> ft.ContextMenu:
        mark_open, cancel, claim = self._item_menu_guard()
        tap: ft.TapEvent[ft.Container] | None = None

        def pressed(event: ft.TapEvent[ft.Container]) -> None:
            nonlocal tap
            tap = event

        async def opening(event: ft.Event[ft.Container] | ft.Event[ft.Semantics]) -> None:
            nonlocal tap
            position = tap if isinstance(event.control, ft.Container) else None
            tap = None
            mark_open(event)
            try:
                await menu.open(
                    local_position=position.local_position if position else None,
                    global_position=position.global_position if position else None,
                )
            except Exception:
                cancel(event)
                logger.exception("Item menu could not be opened")
                # Nothing was written, so the journal stays usable.
                show_dialog(
                    self.page,
                    ft.AlertDialog(
                        modal=True,
                        title=self.tr("action_failed"),
                        actions=[
                            ft.TextButton(self.tr("notification_close"), on_click=self._dismiss)
                        ],
                    ),
                )

        menu = ft.ContextMenu(
            key=menu_key(),
            content=ft.MergeSemantics(
                content=ft.Semantics(
                    label=self.tr("item_actions", name=name),
                    button=True,
                    on_tap=opening,
                    content=ft.Container(
                        content,
                        min_height=min_height,
                        bgcolor=bgcolor,
                        border_radius=ROW_RADIUS,
                        ink=True,
                        clip_behavior=ft.ClipBehavior.HARD_EDGE,
                        on_tap_down=pressed,
                        on_click=opening,
                    ),
                ),
            ),
            secondary_trigger=None,
            tertiary_trigger=None,
            items=[
                ft.PopupMenuItem(content=name, disabled=True),
                *self._item_menu_items(actions, claim),
            ],
            on_dismiss=cancel,
        )
        return menu

    def _item_overflow(self, name: str, actions: list[ft.Control]) -> ft.PopupMenuButton:
        opening, cancel, claim = self._item_menu_guard()
        return ft.PopupMenuButton(
            icon=ft.Icons.MORE_VERT,
            icon_size=18,
            padding=4,
            tooltip=self.tr("item_actions", name=name),
            items=self._item_menu_items(actions, claim),
            on_open=opening,
            on_cancel=cancel,
        )

    def _item_menu_guard(
        self,
    ) -> tuple[Callable[[object], None], Callable[[object], None], Callable[[], bool]]:
        journal = self.journal
        source = journal.source if journal else None
        opened: tuple[object, ...] | None = None

        def opening(event: object) -> None:
            nonlocal opened
            opened = self._item_menu_context()

        def cancel(event: object) -> None:
            nonlocal opened
            opened = None

        def claim() -> bool:
            nonlocal opened
            current = (
                self.journal is journal
                and journal is not None
                and journal.ready
                and journal.source == source
                and opened is not None
                and opened == self._item_menu_context()
            )
            opened = None
            return current

        return opening, cancel, claim

    def _item_menu_items(
        self, actions: list[ft.Control], claim: Callable[[], bool]
    ) -> list[ft.PopupMenuItem]:
        def item(action: ft.Control) -> ft.PopupMenuItem:
            if isinstance(action, ft.Text):
                return ft.PopupMenuItem(content=action.value, disabled=True)
            if not isinstance(action, (ft.IconButton, ft.TextButton)) or action.on_click is None:
                raise ValueError("Item menus require labeled action buttons.")
            label = action.tooltip if isinstance(action, ft.IconButton) else action.content
            if not isinstance(label, str):
                raise ValueError("Item menu actions require text labels.")

            async def select(event: ft.Event[ft.PopupMenuItem]) -> None:
                try:
                    if not claim() or action.disabled or not action.visible:
                        raise LedgerError("crud_stale")
                    # Flutter pops the native menu before this event. Reuse the
                    # original button handler and payload without mounting it.
                    callback = cast(Callable[..., object], action.on_click)
                    result = callback(ft.Event(control=action, name="click", data=None))
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:
                    self._error(exc, notify=True)

            # Flet's native icon/content row does not constrain the label.
            icon = action.icon
            row: list[ft.Control] = []
            if icon is not None:
                row.append(icon if isinstance(icon, ft.Control) else ft.Icon(icon))
            row.append(ft.Text(label, expand=True))
            return ft.PopupMenuItem(
                content=ft.Row(row, spacing=8),
                data=action.data,
                disabled=action.disabled,
                on_click=select,
            )

        return [item(action) for action in actions]

    def _closed_caption(self, item: Account | Category) -> list[ft.Text]:
        return [status] if item.closed is not None and (status := self._status_label(item)) else []

    def _home_account_name(self, account: Account) -> ft.Control:
        label = self._entity_label(
            account.id,
            ft.Text(self._entity_display_name(account.id, account.name), expand=True),
        )
        caption = self._closed_caption(account)
        return ft.Column([label, *caption], spacing=0, expand=True) if caption else label

    def _status_label(
        self,
        item: Account | Category | CategoryReport | AccountBalance,
        size: int | None = 12,
    ) -> ft.Text | None:
        """ "Closed <date>" for an item with a `close`, else "Inactive" for one turned off."""
        if item.closed is not None:
            return ft.Text(
                self.tr("closed_label", date=format_date(item.closed, self.language)), size=size
            )
        if not getattr(item, "active", True):
            return ft.Text(self.tr("crud_inactive_label"), size=size)
        return None

    @staticmethod
    def _account_group_title(title: str) -> ft.Container:
        return ft.Container(ft.Text(title, size=16), padding=ft.Padding(left=8, top=8, right=8))

    def _entity_card(
        self, item: Account | Category, balance: Decimal | None = None, currency: str = ""
    ) -> ft.Control:
        """An account row shows the balance in ``currency``, the card it is listed in."""
        if isinstance(item, Account) and not currency:
            currency = item.single_currency or ""
        lines: list[ft.Control] = [
            ft.Text(self._entity_display_name(item.id, item.name), size=14),
        ]
        if self.show_codes:
            lines.append(self._code_caption(item.id))
        if status := self._status_label(item, None):
            lines.append(status)
        if isinstance(item, Account) and balance is not None:
            lines.append(ft.Text(self._account_balance_text(item.id, balance, currency), size=14))
        if (
            isinstance(item, Account)
            and (caption := self._check_caption(item, self._row_currency(item, currency)))
            is not None
        ):
            lines.append(caption)
        actions = self._entity_actions(item, currency)
        content: ft.Control = ft.Row(
            [
                *self._entity_icon_controls(item.id),
                ft.Column(lines, spacing=0, expand=True),
                *([] if self._mobile_item_actions else actions),
            ],
            spacing=0,
        )
        # Inside the menu, so that a tap's ripple covers the inset too.
        content = ft.Container(content, padding=ft.Padding.symmetric(horizontal=8))
        return self._action_row(
            padding=ft.Padding.symmetric(vertical=2),
            content=self._item_menu(content, item.name, actions)
            if self._mobile_item_actions
            else content,
        )

    def _entity_icon(
        self, identifier: str, *, size: float = DISPLAY_SIZE
    ) -> ft.Image | ft.Stack | None:
        asset = self.icons.assets.get(identifier) if self.icons is not None else None
        if asset is None:
            return None
        return icon_image(asset, size=size, sources=self._icon_sources_for(asset))

    def _icon_sources_for(self, asset: IconAsset) -> tuple[str, ...] | None:
        if self.icon_cache is None:
            return None
        known = self._icon_sources.get(id(asset))
        if known is not None and known[0] is asset:
            return known[1]
        try:
            sources = _cached_icon_sources(self.icon_cache, asset)
        except IconCacheError:
            self._disable_icon_cache()
            return None
        self._icon_sources[id(asset)] = (asset, sources)
        return sources

    def _disable_icon_cache(self) -> None:
        # Called from an except block, so the original failure keeps its traceback.
        logger.exception("Icon cache unavailable; icons are sent as image data instead")
        self.icon_cache = None
        self._icon_sources = {}

    async def _refresh_icon_cache(self) -> None:
        if self.icons is None:
            return
        if not self._icon_cache_checked:
            self._icon_cache_checked = True
            if not self.page.web:
                self.icon_cache = IconFileCache(default_cache_root())
        cache = self.icon_cache
        if cache is None:
            return
        assets = list(self.icons.assets.values())
        try:
            found = await asyncio.to_thread(_cache_icon_files, cache, assets)
        except IconCacheError:
            self._disable_icon_cache()
            return
        if self.icon_cache is cache:
            self._icon_sources = {id(asset): (asset, sources) for asset, sources in found}

    def _entity_dropdown_icon(self, identifier: str) -> ft.Container | None:
        image = self._entity_icon(identifier)
        if image is None:
            return None
        return ft.Container(
            content=image,
            width=24,
            height=24,
            padding=0,
            alignment=ft.Alignment.CENTER,
        )

    def _entity_icon_controls(self, identifier: str) -> list[ft.Control]:
        image = self._entity_icon(identifier)
        return [ft.Container(image, margin=ft.Margin.only(right=8))] if image else []

    def _entity_dropdown_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        event.control.leading_icon = self._entity_dropdown_icon(event.control.value or "")
        self.page.update()

    def _transaction_entity_dropdown_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        event.control.leading_icon = self._entity_dropdown_icon(event.control.value or "")
        self.page.update()

    def _entity_label(self, identifier: str, label: ft.Control) -> ft.Control:
        image = self._entity_icon(identifier)
        if image is None:
            return label
        expand = label.expand
        label.expand = True
        return ft.Row([image, label], spacing=8, expand=expand)

    def _choose_entity_icon(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            identifier = str(event.control.data)
            self._open_icon_picker(journal, identifier)
        except Exception as exc:
            self._error(exc, notify=True)

    def _reference_icons(self, journal: Journal) -> tuple[IconReference, ...]:
        store = self.icons
        if store is None or not store.loaded:
            return ()
        # Entries without an icon still name the branches of the sample trees.
        return tuple(
            IconReference(item.name, item.id, store.assets.get(item.id), item.active)
            for item in (*journal.ledger.categories, *journal.ledger.accounts)
        )

    def _open_icon_picker(
        self,
        journal: Journal,
        identifier: str,
        on_saved: Callable[[IconAsset | None], None] | None = None,
        *,
        remove: bool = False,
    ) -> None:
        store = self.icons
        if store is None or not store.loaded or not journal.ready:
            raise StorageError("icon_storage")
        expected = store.heads.get(identifier, ())
        item = next(
            (
                item
                for item in (*journal.ledger.accounts, *journal.ledger.categories)
                if item.id == identifier
            ),
            None,
        )

        async def save(asset: IconAsset | None) -> None:
            async with self.lock:
                if (
                    self.journal is not journal
                    or self.icons is not store
                    or not journal.ready
                    or identifier not in self._existing_identifiers(journal)
                ):
                    raise ConflictError("icon_stale")
                await store.assign(identifier, asset, expected)
                if on_saved is not None:
                    on_saved(asset)
                self.icon_revision += 1
                self.icon_notice.visible = bool(store.conflicts)
                self.icon_notice.value = self.tr("icon_conflicts") if store.conflicts else ""
                self.fee_choices_state = ()
                self._refresh()
                if self.current_screen == "budgets":
                    await self.budgets.refresh()

        show_dialog(
            self.page,
            IconRemovalDialog(self.page, self.language, save)
            if remove
            else IconPicker(
                self.page,
                self.language,
                store.assets.get(identifier),
                save,
                existing_icons=store.assets.values(),
                conflict=identifier in store.conflicts,
                ai_settings=self.ai_settings,
                reveal_duration=lambda: self.reveal_duration,
                reference_icons=self._reference_icons(journal),
                target=IconTarget(
                    item.name if item is not None else "",
                    identifier,
                    isinstance(item, Category)
                    if item is not None
                    else identifier.startswith(("Expenses:", "Income:")),
                ),
            ),
        )

    async def _assign_created_icon(
        self,
        journal: Journal,
        store: IconStore | None,
        draft: IconDraft,
        identifier: str,
        expected: tuple[str, ...],
    ) -> None:
        if draft.selected is None:
            return
        try:
            if self.journal is not journal or self.icons is not store or not journal.ready:
                raise ConflictError("icon_stale")
            if store is None or not store.loaded:
                raise IconError("icon_storage")
            await store.assign(identifier, draft.selected, expected)
        except (IconError, StorageError, TimeoutError, ConflictError) as exc:
            self.icon_notice.value = self.tr("icon_create_failed")
            self.icon_notice.visible = True
            logger.warning("Entity created; icon assignment failed (%s)", type(exc).__name__)
            raise IconError("icon_create_failed") from exc
        self.icon_revision += 1
        self.fee_choices_state = ()

    async def _load_icons(self) -> None:
        if self.icons is None:
            return
        try:
            if await self.icons.load():
                self.icon_revision += 1
                self.fee_choices_state = ()
            await self._refresh_icon_cache()
            self.icon_notice.value = self.tr("icon_conflicts") if self.icons.conflicts else ""
            self.icon_notice.visible = bool(self.icons.conflicts)
        except (IconError, StorageError, TimeoutError) as exc:
            logger.warning("Icon sidecar read failed (%s)", type(exc).__name__)
            self.icon_notice.value = (
                self.tr(str(exc)) if isinstance(exc, IconError) else self.tr("icon_storage")
            )
            self.icon_notice.visible = True

    def _require_shared_defaults(self) -> SharedDefaults:
        if (
            self.shared_defaults is None
            or self.shared_defaults_journal is not self.journal
            or not self.shared_defaults.loaded
            or self.shared_defaults_error is not None
        ):
            raise SharedDefaultsError(self.shared_defaults_error or "shared_settings_not_ready")
        return self.shared_defaults

    async def _load_shared_defaults(
        self, *, reset: tuple[str, ...] = (), seed: bool = False, read_records: bool = True
    ) -> None:
        journal = self.journal
        if journal is None or not journal.ready:
            return
        await self.budgets.load_order()
        if self.shared_defaults_journal is not journal:
            folder = journal.storage.folder
            if not isinstance(folder, (DesktopFolder, AndroidFolder)):
                raise SharedDefaultsError("shared_settings_storage")
            self.shared_defaults = SharedDefaults(
                AndroidRecordFiles(folder, DEFAULTS_POLICY, journal.storage.includes_own)
                if isinstance(folder, AndroidFolder)
                else DesktopRecordFiles(folder, DEFAULTS_POLICY, journal.storage.includes_own)
            )
            self.shared_defaults_journal = journal
            reset = ("account", "commission")
        store = self.shared_defaults
        if store is None:
            raise SharedDefaultsError("shared_settings_not_ready")
        account_clean = (self.default_account.value or None) == self.default_account_original
        fee_clean = (
            self.default_fee.value == self.default_fee_original
            and self.fee_branches_draft == self.fee_branches_original
        )
        try:
            if read_records:
                await store.load()
        except (PreferencesError, StorageError, TimeoutError) as exc:
            logger.exception("Shared defaults could not be read")
            self.shared_defaults_error = (
                str(exc) if isinstance(exc, SharedDefaultsError) else "shared_settings_storage"
            )
            if not store.loaded:
                self.show_codes = False
                self.default_account_id = None
                await journal.set_default_fee_category(None, journal.source)
            self._shared_defaults_labels()
            return
        self.shared_defaults_error = None
        self.show_codes = store.values.get("show_codes") is True
        account = store.values.get("account")
        self.default_account_id = account if isinstance(account, str) else None
        commission = store.values.get("commission")
        self.fee_preferences = (
            commission if isinstance(commission, FeePreferences) else FeePreferences()
        )
        await self._apply_default_fee()
        if account_clean or "account" in reset:
            self.default_account.value = self.default_account_id or ""
            self.default_account_original = self.default_account_id
            self.default_account_heads = store.heads.get("account", ())
            self.default_account_journal = journal
            if seed and "account" not in store.heads:
                self.default_account.value = self.legacy_default_account or ""
        if fee_clean or "commission" in reset:
            self.default_fee.value = self._default_fee_choice()
            self.default_fee_original = self.default_fee.value
            self.fee_branches_draft = self.fee_preferences.branches
            self.fee_branches_original = self.fee_preferences.branches
            self.default_fee_heads = store.heads.get("commission", ())
            self.default_fee_source = journal.source
            self.default_fee_journal = journal
            if seed and "commission" not in store.heads:
                self.fee_branches_draft = self.legacy_fee_preferences.branches
                self.default_fee.value = self.legacy_fee_preferences.default
        self._shared_defaults_labels()

    def _shared_summary_content(self) -> ft.Column | None:
        store, journal = self.shared_defaults, self.journal
        if (
            store is None
            or not store.loaded
            or journal is None
            or not journal.ready
            or self.shared_defaults_journal is not journal
        ):
            return None
        return summary_content(
            store,
            journal.ledger,
            self.tr,
            show_codes=self.show_codes,
            icon=self._entity_icon,
            today=journal.today(),
        )

    def _shared_defaults_labels(self) -> None:
        store = self.shared_defaults
        stale = False
        if store is not None and store.loaded:
            stale = self.default_account_heads != store.heads.get(
                "account", ()
            ) or self.default_fee_heads != store.heads.get("commission", ())
        content = self._shared_summary_content()
        self.shared_legacy_notice.value = self.tr("shared_settings_legacy_invalid")
        self.shared_legacy_notice.visible = bool(
            content is not None
            and store is not None
            and self.legacy_defaults_invalid
            and not {"account", "commission"} <= set(store.heads)
        )
        key = self.shared_defaults_error
        if key is None and store is not None and store.conflicts:
            key = "shared_settings_conflicts"
        if key is None and stale:
            key = "shared_settings_stale"
        self.shared_notice.value = self.tr(key) if key else ""
        self.shared_notice.visible = key is not None
        self.shared_review.content = self.tr("shared_settings_review")
        self.shared_review.visible = bool(stale or (store and store.conflicts))
        self.shared_review.disabled = self.shared_defaults_error is not None

    async def _review_shared_defaults(self, event: ft.Event[ft.TextButton]) -> None:
        async def review() -> None:
            journal = self._require_journal()
            await self._load_shared_defaults()
            store = self._require_shared_defaults()
            heads, source = dict(store.heads), journal.source
            panel = summary_panel(440)
            panel.content = self._shared_summary_content()

            async def accept(event: ft.Event[ft.TextButton]) -> None:
                async def acknowledge() -> None:
                    if self.journal is not journal or self.shared_defaults is not store:
                        raise ConflictError("crud_stale")
                    await store.load()
                    if store.heads != heads or journal.source != source:
                        raise ConflictError("shared_settings_stale")
                    self.default_account_heads = heads.get("account", ())
                    self.default_fee_heads = heads.get("commission", ())
                    self.default_fee_source = source
                    self.page.pop_dialog()

                await self._action(acknowledge)

            show_dialog(
                self.page,
                ft.AlertDialog(
                    title=ft.Text(self.tr("shared_settings_review")),
                    scrollable=True,
                    content=ft.Column(
                        [
                            panel,
                            ft.Text(self.tr("shared_settings_review_help")),
                        ],
                        tight=True,
                        width=440,
                    ),
                    actions=[
                        ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss),
                        ft.TextButton(self.tr("shared_settings_keep_draft"), on_click=accept),
                    ],
                ),
            )

        await self._action(review)

    async def _save_shared_default(
        self, group: str, value: DefaultValue, heads: tuple[str, ...]
    ) -> None:
        store = self._require_shared_defaults()
        try:
            await store.save(group, value, heads)
        except ConflictError:
            await self._load_shared_defaults()
            raise
        except (PreferencesError, StorageError, TimeoutError) as exc:
            logger.exception("Shared defaults save failed")
            self.shared_defaults_error = "shared_settings_write_uncertain"
            raise SharedDefaultsError("shared_settings_write_uncertain") from exc
        await self._load_shared_defaults(reset=(group,), read_records=False)

    def _update_transaction_separators(self) -> None:
        border = (
            ft.Border(bottom=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT))
            if self.screen_class == ScreenClass.EXPANDED
            else None
        )
        for control in self.history.controls:
            if (
                isinstance(control, ft.Container)
                and isinstance(control.content, ft.Row)
                and control.data != "transaction-date"
            ):
                control.border = border

    @staticmethod
    def _transaction_sort_key(transaction: Transaction) -> tuple[date, datetime, str]:
        return transaction_key(transaction)

    def _show_category_transactions(
        self,
        identifier: str | None,
        name: str,
        transactions: tuple[Transaction, ...],
        names: dict[str, str],
        *,
        scope: OperationScope | None = None,
        focus: Focus | None = None,
    ) -> None:
        listing = ft.Column(spacing=0)
        search = ft.TextField(label=self.tr("budget_search_transactions"))
        truncated = ft.Text(
            self.tr("operations_preview_truncated", limit=PAGE_SIZE), visible=False, size=12
        )
        journal = self.journal

        def render(event: ft.Event[ft.TextField] | None = None) -> None:
            query = (search.value or "").strip().casefold()
            matching = nlargest(
                PAGE_SIZE + 1,
                (
                    transaction
                    for transaction in transactions
                    if not query
                    or query in f"{transaction.payee} {transaction.narration}".casefold()
                ),
                key=self._transaction_sort_key,
            )
            truncated.visible = len(matching) > PAGE_SIZE
            listing.controls = self._transaction_groups(
                matching[:PAGE_SIZE], names, read_only=True, focus=focus
            ) or [ft.Text(self.tr("budget_no_matches"))]
            if event is not None:
                self.page.update()

        search.on_change = render
        render()
        display_name = (
            self._entity_display_name(identifier, name) if identifier is not None else name
        )
        label: ft.Control = ft.Text(display_name, selectable=True)
        if identifier is not None:
            label = self._entity_label(identifier, label)
        labels = [label]
        if scope is not None:
            labels.append(
                ft.Text(
                    f"{format_date(scope.start, self.language) if scope.start else ''}"
                    f" - {format_date(scope.end, self.language) if scope.end else ''}"
                    f" / {scope.currency or self.tr('budget_all_currencies')}",
                    size=12,
                )
            )
        labels.append(truncated)

        def open_operations(event: ft.Event[ft.TextButton]) -> None:
            if self.journal is not journal or journal is None or not journal.ready:
                self._error(LedgerError("crud_stale"), notify=True)
                return
            assert scope is not None
            self.page.pop_dialog()
            self._open_scoped_operations(
                identifier or "", replace(scope, query=search.value or ""), origin="budgets"
            )

        show_dialog(
            self.page,
            ft.AlertDialog(
                title=self.tr("budget_transactions"),
                scrollable=True,
                content=ft.Column(
                    [ft.Column(labels, tight=True), FieldSurface(search), listing],
                    tight=True,
                    width=420,
                ),
                actions=[
                    ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss),
                    *(
                        [ft.TextButton(self.tr("show_operations"), on_click=open_operations)]
                        if scope is not None
                        else []
                    ),
                ],
            ),
        )

    def _transaction_groups(
        self,
        transactions: list[Transaction],
        names: dict[str, str],
        compact: bool = False,
        *,
        read_only: bool = False,
        daily_summary: bool = False,
        daily_totals: dict[date, tuple[CurrencyReport, ...]] | None = None,
        focus: Focus | None = None,
    ) -> list[ft.Control]:
        controls: list[ft.Control] = []
        today = self.journal.today() if self.journal is not None else self._today()
        for day, entries in groupby(transactions, key=lambda item: item.date):
            controls.append(
                ft.Container(
                    data="transaction-date",
                    padding=ft.Padding.only(top=8, bottom=4),
                    alignment=ft.Alignment.CENTER,
                    content=ft.Row(
                        [
                            ft.Icon(
                                ft.Icons.CALENDAR_TODAY,
                                size=16,
                                color=ft.Colors.OUTLINE if day == EPOCH else None,
                            ),
                            ft.Text(
                                self.tr("initial_date")
                                if day == EPOCH
                                else self.tr("upcoming_day", date=format_date(day, self.language))
                                if day > today
                                else format_date(day, self.language),
                                size=14,
                                weight=ft.FontWeight.W_600,
                                color=ft.Colors.OUTLINE if day == EPOCH else None,
                            ),
                        ],
                        spacing=8,
                        alignment=ft.MainAxisAlignment.CENTER,
                    ),
                )
            )
            day_entries = tuple(entries)
            if daily_summary and self.journal is not None:
                controls.append(
                    self._daily_summary(
                        self.journal,
                        day,
                        day_entries,
                        totals=daily_totals.get(day) if daily_totals is not None else None,
                    )
                )
            controls.extend(
                self._transaction_card(item, names, compact, read_only=read_only, focus=focus)
                for item in day_entries
            )
        return controls

    def _daily_summary(
        self,
        journal: Journal,
        day: date,
        transactions: tuple[Transaction, ...],
        *,
        totals: tuple[CurrencyReport, ...] | None = None,
    ) -> ft.Container:
        if totals is None:
            totals = currency_totals(Ledger(transactions=transactions), day, day)
        button = ft.TextButton(
            data=day,
            expand=True,
            content=ft.Column(
                [
                    ft.Text(self.tr("daily_summary"), size=12),
                    self._daily_totals(totals),
                ],
                tight=True,
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            style=ft.ButtonStyle(
                padding=8,
                bgcolor=ft.Colors.TERTIARY_FIXED,
                color=ft.Colors.ON_TERTIARY_FIXED,
                shape=ft.RoundedRectangleBorder(radius=8),
                alignment=ft.Alignment.CENTER_LEFT,
                mouse_cursor=click_cursor() if self._desktop_pointer else None,
            ),
            on_click=lambda event: self._daily_report(journal, day),
        )
        return ft.Container(
            padding=ft.Padding.only(bottom=4),
            content=ft.Column([ft.Row([button])], spacing=0),
        )

    def _daily_totals(self, currencies: tuple[CurrencyReport, ...]) -> ft.Column:
        return ft.Column(
            [
                ft.Row(
                    [
                        ft.Text(
                            f"{self.tr('report_expenses')}: "
                            f"{format_amount(item.expenses, self.language, item.currency)}",
                            size=13,
                        ),
                        ft.Text(
                            f"{self.tr('report_income')}: "
                            f"{format_amount(item.income, self.language, item.currency)}",
                            size=13,
                        ),
                    ],
                    wrap=True,
                    spacing=16,
                    run_spacing=4,
                )
                for item in currencies
            ]
            or [ft.Text(self.tr("daily_no_cashflow"), size=13)],
            spacing=4,
            tight=True,
        )

    def _daily_report(self, journal: Journal, day: date) -> None:
        try:
            if self.journal is not journal:
                raise ConflictError("crud_stale")
            if not journal.ready:
                raise LedgerError("report_unavailable")
            report = period_report(
                journal.ledger,
                day,
                day,
                transactions=self.operations.matching(journal.ledger.transactions),
                postings=self.operations.focus(),
            )
            sections: list[ft.Control] = []
            for item in report.currencies:
                sections.extend(
                    [
                        ft.Divider(),
                        ft.Text(self.tr("currency_group", currency=item.currency), size=18),
                        self._report_category_section(
                            "report_expense_categories",
                            report.expense_categories,
                            report.unassigned_expenses,
                            item.currency,
                            item.expenses,
                            stacked=self.screen_class == ScreenClass.COMPACT,
                        ),
                        ft.Divider(),
                        self._report_category_section(
                            "report_income_categories",
                            report.income_categories,
                            report.unassigned_income,
                            item.currency,
                            item.income,
                            stacked=self.screen_class == ScreenClass.COMPACT,
                        ),
                    ]
                )
            show_dialog(
                self.page,
                ft.AlertDialog(
                    title=self.tr(
                        "daily_report",
                        day=self.tr("initial_date")
                        if day == EPOCH
                        else format_date(day, self.language),
                    ),
                    scrollable=True,
                    content=CompactTree(
                        content=ft.Column(
                            [
                                self._daily_totals(report.currencies),
                                ft.Text(self.tr("daily_report_help"), size=12),
                                *sections,
                            ],
                            tight=True,
                            width=520,
                            spacing=12,
                            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                        ),
                    ),
                    actions=[ft.TextButton(self.tr("daily_report_close"), on_click=self._dismiss)],
                ),
            )
        except Exception as exc:
            self._error(exc, notify=True)

    def _transaction_card(
        self,
        transaction: Transaction,
        names: dict[str, str],
        compact: bool = False,
        *,
        read_only: bool = False,
        focus: Focus | None = None,
    ) -> ft.Control:
        """One operation row; under a `focus` it shows only the part the focus accepts."""
        kind_key = {
            "opening": "kind_opening",
            "expense": "kind_expense",
            "income": "kind_income",
            "reimbursement": "kind_reimbursement",
            "adjustment": "kind_adjustment",
            "padding": "kind_padding",
        }.get(transaction.kind, "kind_external")
        padding = transaction.kind == "padding"
        # A payee names an operation that has no description.
        summary = transaction_title(transaction)
        display = (
            self.tr(kind_key)
            if transaction.kind in {"opening", "padding"}
            else summary or self.tr(kind_key)
        )
        outgoing = [p for p in transaction.postings if p.amount < 0]
        incoming = [p for p in transaction.postings if p.amount > 0]
        if (
            transaction.kind == "opening"
            and len(transaction.postings) == 2
            and all(p.amount == 0 for p in transaction.postings)
        ):
            outgoing = [p for p in transaction.postings if p.account.startswith("Equity:")]
            incoming = [
                p for p in transaction.postings if p.account.startswith(("Assets:", "Liabilities:"))
            ]
        simple = (
            len(transaction.postings) == 2
            and len(outgoing) == len(incoming) == 1
            and outgoing[0].currency == incoming[0].currency
            and -outgoing[0].amount == incoming[0].amount
        )
        transfer = None
        cashflow = None
        if transaction.kind in {"expense", "income", "reimbursement"} and self.journal is not None:
            try:
                cashflow = self.journal.ledger.cashflow_details(
                    transaction, self.fee_preferences.rule()
                )
            except LedgerError as exc:
                # A refund the editor cannot read, such as a priced one, is drawn as it always was.
                if transaction.kind != "reimbursement" or str(exc) != "crud_transaction_readonly":
                    raise
        if cashflow is not None:
            outgoing, incoming = (
                ([cashflow.account], [cashflow.category])
                if cashflow.kind == "expense"
                else ([cashflow.category], [cashflow.account])
            )
            simple = True
        if transaction.kind == "transfer" and self.journal is not None:
            try:
                transfer = self.journal.transfer_details(transaction)
            except LedgerError as exc:
                if str(exc) != "crud_transaction_readonly":
                    raise
            if transfer:
                outgoing, incoming = [transfer.source], [transfer.target]
                simple = True
        title = display
        source = target = ""
        source_identifier = target_identifier = ""
        if simple:
            source_identifier, target_identifier = outgoing[0].account, incoming[0].account
            source = self._entity_display_name(
                outgoing[0].account,
                names.get(
                    outgoing[0].account,
                    self.tr(
                        "kind_adjustment"
                        if transaction.kind == "adjustment"
                        or (padding and outgoing[0].account == ADJUSTMENTS)
                        else "kind_opening"
                        if transaction.kind == "opening" or outgoing[0].account == EQUITY
                        else "kind_external"
                    ),
                ),
            )
            target = self._entity_display_name(
                incoming[0].account,
                names.get(incoming[0].account, self._equity_label(incoming[0].account, padding)),
            )
            if transaction.kind == "opening":
                opened_account = next(
                    p.account
                    for p in transaction.postings
                    if p.account.startswith(("Assets:", "Liabilities:"))
                )
                source_identifier = next(
                    p.account for p in transaction.postings if p.account != opened_account
                )
                target_identifier = opened_account
                source = self.tr("kind_opening")
                target = self._entity_display_name(
                    opened_account,
                    names.get(opened_account, self.tr("kind_external")),
                )
            title = (
                f"{self.tr('kind_opening')} → {target}"
                if transaction.kind == "opening"
                else f"{source} → {target}"
            )
        leading_identifier = ""
        if simple:
            if padding:
                leading_identifier = transaction.postings[0].account
            elif transaction.kind in {"transfer", "opening"}:
                leading_identifier = target_identifier
            elif transaction.kind in {"expense", "income", "reimbursement"}:
                leading_identifier = next(
                    (
                        posting.account
                        for posting in (*outgoing, *incoming)
                        if posting.account.startswith(("Expenses:", "Income:"))
                    ),
                    "",
                )
        split = split_row(cashflow, focus) if cashflow is not None and simple else None
        stack: tuple[str, ...] = ()
        badge = ""
        total: str | None = None
        if split is not None and cashflow is not None:
            # Income and refunds are read from their category to the account, an expense the
            # other way round.
            inbound = cashflow.kind != "expense"
            if focus is None:
                if split.is_split:
                    stack = split.categories
                    if inbound:
                        source = self.tr("split_more", category=source, count=len(stack) - 1)
                    else:
                        target = self.tr("split_more", category=target, count=len(stack) - 1)
            elif split.matched:
                if (
                    cashflow.kind == "income"
                    and cashflow.commission
                    and split.matched == (cashflow.commission.account,)
                ):
                    # The fee part of an income is spending: the account pays the fee.
                    source_identifier, source = target_identifier, target
                    target_identifier = leading_identifier = split.matched[0]
                    target = self._entity_display_name(
                        target_identifier, names.get(target_identifier, self.tr("kind_external"))
                    )
                else:
                    leading_identifier = split.matched[0]
                    part = self._entity_display_name(
                        leading_identifier, names.get(leading_identifier, self.tr("kind_external"))
                    )
                    if len(split.matched) > 1:
                        part = self.tr("split_more", category=part, count=len(split.matched) - 1)
                    if inbound:
                        source_identifier, source = leading_identifier, part
                    else:
                        target_identifier, target = leading_identifier, part
                if split.is_split:
                    badge = self.tr("split_badge")
        exchange_amounts = (
            (
                format_amount(transfer.debited, self.language, transfer.source.currency),
                format_amount(transfer.target.amount, self.language, transfer.target.currency),
            )
            if transfer and transfer.exchange
            else None
        )
        has_summary = simple and transaction.kind not in {"opening", "padding"} and bool(summary)
        if simple:
            direction = cashflow.kind if cashflow else transaction.kind
            movement = abs(cashflow.account.amount) if cashflow else incoming[0].amount
            if cashflow is not None and split is not None and split.amount is not None:
                paid = movement_amount(
                    movement, self.language, cashflow.account.currency, direction
                )
                # A fee-only part of an income reads as spending.
                if split.amount:
                    if cashflow.kind != "reimbursement":
                        direction = "expense" if split.amount > 0 else "income"
                    movement = abs(split.amount)
                    if movement != abs(cashflow.account.amount):
                        total = self.tr("split_of_total", amount=paid)
            amount = amount_text(
                self.tr,
                exchange_amounts[1]
                if exchange_amounts is not None
                else movement_amount(movement, self.language, incoming[0].currency, direction),
                direction,
            )
        else:
            amount = ft.Text(self.tr("multiple_postings"), size=12)
        fee_details = transfer or cashflow
        fee_text = (
            f"{self.tr('transfer_fee')}: "
            f"{format_amount(fee_details.fee, self.language, fee_details.fee_currency)}"
            if fee_details and fee_details.fee
            else None
        )
        actions: list[ft.Control] = []
        if padding and not read_only:
            # Calculated by the engine from the file's `pad` and `balance` lines: only Details.
            actions = [
                ft.IconButton(
                    icon=ft.Icons.INFO_OUTLINE,
                    icon_size=20,
                    tooltip=self.tr("details"),
                    data=transaction.id,
                    on_click=self._edit_transaction,
                )
            ]
        elif not read_only:
            edit = ft.IconButton(
                icon=ft.Icons.EDIT_OUTLINED,
                icon_size=20,
                tooltip=self.tr("crud_edit"),
                data=transaction.id,
                on_click=self._edit_transaction,
            )
            delete = ft.IconButton(
                icon=ft.Icons.DELETE_OUTLINE,
                icon_size=20,
                tooltip=self.tr("crud_delete"),
                data=transaction.id,
                on_click=self._delete_transaction,
            )
            actions = [edit, delete]
            if (
                compact
                and not self._mobile_item_actions
                and self.journal is not None
                and not self.journal.storage.loaded
            ):
                edit.disabled = delete.disabled = True
            elif (compact or self._mobile_item_actions) and self.journal is not None:
                try:
                    self.journal.transaction_for_edit(transaction.id)
                except LedgerError as exc:
                    if str(exc) != "crud_transaction_readonly":
                        raise
                    if self._mobile_item_actions:
                        if transaction.kind != "opening":
                            edit.tooltip = self.tr("details")
                        delete.disabled = True
                    else:
                        actions = [edit]
                        if transaction.kind != "opening" or not self._can_edit_opening(
                            self.journal, transaction
                        ):
                            edit.tooltip = self.tr("details")
                            edit.icon = ft.Icons.INFO_OUTLINE
        inline_actions = [] if self._mobile_item_actions else actions
        if compact and inline_actions:
            inline_actions = [self._item_overflow(display, inline_actions)]
        content: ft.Control = operation_row(
            name=display if padding else summary if has_summary else "" if simple else title,
            amount=amount,
            route=Route(source, target, source_identifier, target_identifier) if simple else None,
            leading=leading_identifier,
            debited=f"−{exchange_amounts[0]}" if exchange_amounts is not None else None,
            exchange_name=self.tr("kind_transfer"),
            fee=fee_text,
            entity_icon=self._entity_icon,
            actions=inline_actions,
            leading_stack=stack,
            stack_label=self.tr(
                "split_stack_label",
                names=", ".join(
                    self._entity_display_name(item, names.get(item, item)) for item in stack
                ),
            )
            if stack
            else "",
            split_badge=badge,
            total=total,
            note=self.tr("padding_badge") if padding else "",
        )
        if self._mobile_item_actions and not read_only:
            content = self._item_menu(content, display, actions)
        container = ft.Container if read_only else self._action_row
        return container(
            padding=ft.Padding.symmetric(vertical=2),
            content=content,
        )

    async def _lifecycle(self) -> None:
        has_folder = True
        try:
            if self.page.platform in {
                ft.PagePlatform.LINUX,
                ft.PagePlatform.WINDOWS,
                ft.PagePlatform.MACOS,
            }:
                self.category_menu_row_height = TREE_MENU_ROW_HEIGHT
                self.preferences = DesktopPreferences()
            else:
                self.category_menu_row_height = TREE_MOBILE_MENU_ROW_HEIGHT
                self.preferences = ft.SharedPreferences()
            if self.page.platform == ft.PagePlatform.ANDROID:
                self.bridge = FinanceSaf()
            device = await self.page.get_device_info()
            if device is None:
                raise LedgerError("error_system_language")
            if isinstance(device, ft.AndroidDeviceInfo):
                self.phone_key = phone_key(device.manufacturer, device.model, device.name)
                self.supported_abis = tuple(device.supported_abis)
            self.system_language_name = system_language(
                [locale.language_tag for locale in device.locales]
            )
            self.device_regions = tuple(
                locale.country_code for locale in device.locales if locale.country_code
            )
            saved_language = await self.preferences.get(LANGUAGE_KEY)
            if isinstance(saved_language, str) and saved_language in LANGUAGES:
                self.manual_language = True
                self.language = saved_language
            else:
                self.manual_language = False
                self.language = self.system_language_name
            configuration = self.page.locale_configuration
            if configuration is not None:
                configuration.current_locale = flet_locale(self.language)
            saved_theme = await self.preferences.get(THEME_KEY)
            if isinstance(saved_theme, str) and saved_theme in {"system", "light", "dark"}:
                self.theme_name = saved_theme
                self._apply_theme(saved_theme)
            saved_color_theme = await self.preferences.get(COLOR_THEME_KEY)
            # No saved choice, or one this version does not know, keeps the default.
            if isinstance(saved_color_theme, str) and saved_color_theme in PALETTES:
                self._apply_color_theme(saved_color_theme)
            await self._load_motion()
            saved_timezone = await self.preferences.get(TIMEZONE_KEY)
            if isinstance(saved_timezone, str) and saved_timezone != "system":
                named_zone(saved_timezone)
                self.timezone_name = saved_timezone
            self.timezone_choice.value = self.timezone_name
            saved_cleanup = await self.preferences.get(BACKUP_CLEANUP_KEY)
            if saved_cleanup not in {None, "on", "off"}:
                raise PreferencesError(self.tr("backups_invalid_setting"))
            self.auto_backup_cleanup = saved_cleanup != "off"
            saved_home_budgets = await self.preferences.get(HOME_BUDGETS_KEY)
            if saved_home_budgets not in {None, "on", "off"}:
                raise PreferencesError(self.tr("home_budgets_invalid_setting"))
            self.show_home_budgets = saved_home_budgets != "off"
            saved_new_engine = await self.preferences.get(NEW_ENGINE_KEY)
            if saved_new_engine not in {None, "on", "off"}:
                raise PreferencesError("new_engine_setting_invalid")
            self.new_engine_enabled = saved_new_engine != "off"
            self.journal_snapshots.use_reader(self._journal_reader())
            try:
                fee_settings = await self.preferences.get(FEE_CATEGORIES_KEY)
                if fee_settings is not None:
                    if not isinstance(fee_settings, str):
                        raise PreferencesError("fee_categories_invalid")
                    self.legacy_fee_preferences = FeePreferences.parse(fee_settings)
                else:
                    saved_fee = await self.preferences.get(DEFAULT_FEE_KEY)
                    if saved_fee is not None:
                        if not isinstance(saved_fee, str):
                            raise PreferencesError("default_fee_invalid")
                        self.legacy_fee_preferences = FeePreferences(default=saved_fee)
                self.legacy_default_account = parse_default_account(
                    await self.preferences.get(DEFAULT_ACCOUNT_KEY)
                )
            except PreferencesError:
                logger.exception("Legacy defaults are invalid; shared settings remain independent")
                self.legacy_defaults_invalid = True
                self.legacy_default_account = None
                self.legacy_fee_preferences = FeePreferences()
            await self._sync_system_zone()
            self.journals = await self._load_journals()
            has_folder = bool(self.journals.journals)
            if has_folder:
                async with self.lock:
                    await self._attach_remembered()
        except Exception as exc:
            self._set_error(exc)
        if self.notification_supported and self.preferences is not None:
            try:
                self.notification_opted_in = (
                    await self.preferences.get(NOTIFICATION_IMPORT_KEY) == "on"
                )
            except Exception:
                logger.exception("Could not read the notification import preference")
                self.notification_preference_failed = True
        await self._init_updates()
        await self._resume_setup(has_folder)
        self._refresh()
        self.startup_complete = True
        self._apply_layout(self.page.width or self.page.window.width)
        if self.page:
            self.page.update()
        if self.notification_available:
            self.page.run_task(self._initialize_notifications)
        while True:
            await asyncio.sleep(5)
            await self._updates_tick()
            if self.lock.locked():
                continue
            if self.page.app_visible and self.page.session.expires_at is None:
                async with self._motion_lock:
                    if await self._refresh_system_motion():
                        self.page.update()
            try:
                await self._sync_system_zone()
            except Exception as exc:
                self._set_error(exc)
                self.page.update()
            if self.lock.locked() or self.journal is None:
                continue
            async with self.lock:
                try:
                    await self._poll_journal()
                except Exception as exc:
                    self.journal.ready = False
                    self.journal.storage.loaded = False
                    self._set_error(exc)
                    if isinstance(exc, (StorageError, TimeoutError)):
                        await self._note_lost()
                    self._refresh()
                self.page.update()

    async def _attach_remembered(self) -> None:
        """Open the journal of the last start. Never asks: a lost record gets the full review."""
        ref = self.journals.journals[0]
        try:
            await self._attach(ref)
        finally:
            if self.journal_ref is not None and self.journals.find(ref) != self.journal_ref:
                try:
                    if not await self._remember_opened():
                        logger.warning("The opened journal was not remembered")
                except PreferencesError:
                    logger.exception("The opened journal was not remembered")

    async def _init_updates(self) -> None:
        """Offer version checks only in a release build of a platform that ships downloads."""
        platforms: dict[ft.PagePlatform, Platform] = {
            ft.PagePlatform.ANDROID: "android",
            ft.PagePlatform.WINDOWS: "windows",
            ft.PagePlatform.LINUX: "linux",
        }
        platform = platforms.get(self.page.platform) if self.page.platform else None
        if platform is None or self.page.web or self.preferences is None or not packaged_release():
            return
        try:
            if platform == "android" and (
                (await self.page.get_package_info()).package_name != RELEASE_PACKAGE
            ):
                return
            panel = UpdatePanel(
                self.page,
                self.tr,
                self.preferences,
                platform=platform,
                abis=self.supported_abis,
                installed=release_identity()[0],
                language=lambda: self.language,
                timezone=lambda: self.timezone_name,
                on_changed=self._updates_changed,
                report_error=lambda exc: self._error(exc, notify=True),
            )
            await panel.load()
        except Exception:
            logger.exception("Update checks are unavailable")
            return
        self.updates = panel

    def _update_controls(self) -> list[ft.Control]:
        if self.updates is None:
            return []
        self.updates.render()
        return [self.updates.control]

    async def _reveal_about(self, event: ft.LayoutSizeChangeEvent[ft.LayoutControl]) -> None:
        if not self.updates_reveal or self.current_screen != "settings":
            return
        self.updates_reveal = False
        try:
            await self.body.scroll_to(scroll_key=event.control.key, duration=0)
        except Exception as exc:
            self._error(exc, notify=True)
            self.page.update()

    def _updates_changed(self) -> None:
        self._build_navigation()
        self.page.update()

    def _dialog_open(self) -> bool:
        return any(
            not isinstance(dialog, ft.SnackBar) and getattr(dialog, "open", False)
            for dialog in self.page._dialogs.controls
        )

    async def _updates_tick(self) -> None:
        """Start the daily check and announce a newer version, never over something in use."""
        panel = self.updates
        if panel is None or not self.page.app_visible:
            return
        if panel.due():
            self.update_check = self.page.run_task(panel.maybe_check)
        if (
            panel.pending_announcement() is not None
            and self.startup_complete
            and self.setup is None
            and not self._inbox_shown()
            and not self._dialog_open()
        ):
            await panel.announce()

    async def _poll_journal(self) -> None:
        # A lost journal waits for the person: nothing is read or written until then.
        if self.lost is not None:
            return
        journal = self._require_journal()
        # A failed save or load leaves the journal unready and no longer watched.
        if not journal.ready and await self._note_lost():
            self._refresh()
            return
        await self._note_known()
        notices = (tuple(self.possible_conflict_copies), self.sibling_scan_failed)
        await self._scan_conflict_copies()
        try:
            if journal.ready and await journal.poll():
                await self._apply_default_fee()
                self._set_message("external_reloaded")
            if time.monotonic() >= self.next_icon_poll:
                self.next_icon_poll = time.monotonic() + 30
                await self._load_icons()
                await self._load_shared_defaults()
                await self._sync_notification_sharing()
        finally:
            if self._refresh_key() != self._rendered_key:
                self._refresh()
            elif notices != (tuple(self.possible_conflict_copies), self.sibling_scan_failed):
                self._refresh_external_notices()

    def _effective_zone(self) -> str:
        if self.timezone_name != "system":
            return self.timezone_name
        if self.bridge is not None and self.system_zone == "system":
            raise LedgerError("crud_timezone_unavailable")
        return self.system_zone

    async def _sync_system_zone(self) -> None:
        if self.bridge is None:
            return
        try:
            name = unwrap(await self.bridge.call("timezone"))
            if not isinstance(name, str):
                raise LedgerError("crud_timezone_unavailable")
            named_zone(name)
        except (StorageError, LedgerError, TimeoutError) as exc:
            self.system_zone = "system"
            raise LedgerError("crud_timezone_unavailable") from exc
        if name != self.system_zone:
            self.system_zone = name
            self._refresh()
            self.page.update()

    async def _save_timezone(self, event: ft.Event[ft.Button]) -> None:
        try:
            name = (
                self.timezone_choice.text
                if self.timezone_choice.text is not None
                else self.timezone_choice.value or ""
            ).strip()
            if name in {translate(language, "timezone_system") for language in LANGUAGES}:
                name = "system"
            if name != "system":
                named_zone(name)
            if self.preferences is None:
                raise LedgerError("crud_timezone_save")
            if name == "system" and self.bridge is not None:
                result = unwrap(await self.bridge.call("timezone"))
                if not isinstance(result, str):
                    raise LedgerError("crud_timezone_unavailable")
                named_zone(result)
                self.system_zone = result
            if not await self.preferences.set(TIMEZONE_KEY, name):
                raise LedgerError("crud_timezone_save")
            self.timezone_name = name
            self.timezone_choice.value = name
            self._set_message("timezone_saved")
            self._refresh()
        except Exception as exc:
            self._error(exc, notify=True)
        self.page.update()

    def _apply_theme(self, value: str) -> None:
        self.theme_name = value
        if self.page is not None:
            self.page.theme_mode = {
                "system": ft.ThemeMode.SYSTEM,
                "light": ft.ThemeMode.LIGHT,
                "dark": ft.ThemeMode.DARK,
            }[value]

    async def _language_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        language = event.control.value
        if isinstance(language, str):
            await self._apply_language(language)

    async def _apply_language(self, language: str) -> None:
        if language not in ("system", *LANGUAGES):
            return
        self.manual_language = language != "system"
        self.language = language if self.manual_language else self.system_language_name
        configuration = self.page.locale_configuration
        if configuration is not None:
            configuration.current_locale = flet_locale(self.language)
        self._refresh()
        if self.setup is not None:
            self.setup.relabel()
        self.page.update()
        if self.preferences is None:
            self._set_message("error_language_save")
            self.page.update()
            return
        if not await self.preferences.set(LANGUAGE_KEY, language):
            self._set_message("error_language_save")
            self.page.update()

    async def _theme_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if value not in {"system", "light", "dark"}:
            return
        self._apply_theme(value)
        self.page.update()
        if self.preferences is None or not await self.preferences.set(THEME_KEY, value):
            self._set_message("error_theme_save")
            self.page.update()

    def _apply_color_theme(self, name: str) -> None:
        """Recolor the whole app: controls only name color roles, so no screen is rebuilt."""
        self.color_theme = name
        self.color_theme_choice.value = name
        desktop = self._desktop_pointer
        self.page.theme = light_theme(name, desktop=desktop)
        self.page.dark_theme = dark_theme(name, desktop=desktop)
        self._apply_page_transitions()

    async def _color_theme_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        value = event.control.value
        if value not in PALETTES:
            return
        self._apply_color_theme(value)
        self.page.update()
        if self.preferences is None or not await self.preferences.set(COLOR_THEME_KEY, value):
            self._set_message("error_color_theme_save")
            self.page.update()

    @property
    def reveal_duration(self) -> int:
        return 0 if self._reduced_motion else 350

    def _sync_motion_choice(self) -> None:
        self.motion_choice.tooltip = self.tr("motion")
        self.motion_value.value = self.tr(f"motion_{self.motion_mode.value}")
        for item in self.motion_choice.items:
            item.content = self.tr(f"motion_{item.data}")
            item.checked = item.data == self.motion_mode

    def _apply_motion(self) -> bool:
        reduced = self.motion_mode == MotionMode.REDUCED or (
            self.motion_mode == MotionMode.SYSTEM and self._system_reduces_motion
        )
        if reduced == self._reduced_motion:
            return False
        self._reduced_motion = reduced
        style = ft.AnimationStyle.no_animation() if reduced else None
        self.page.theme_animation_style = style
        self.overflow_menu.popup_animation_style = style
        self.motion_choice.popup_animation_style = style
        for tile in (self.fee_category_settings, self.ai_panel.control):
            tile.animation_style = style
        self._apply_page_transitions()
        return True

    def _apply_page_transitions(self) -> None:
        transition = ft.PageTransitionTheme.NONE if self._reduced_motion else None
        for theme in (self.page.theme, self.page.dark_theme):
            if theme is not None:
                theme.page_transitions = ft.PageTransitionsTheme(
                    android=transition,
                    ios=transition,
                    linux=transition,
                    macos=transition,
                    windows=transition,
                )

    async def _refresh_system_motion(self) -> bool:
        if self.motion_mode != MotionMode.SYSTEM:
            return False
        if self._motion_service is None:
            self._motion_service = ft.SemanticsService()
        try:
            async with asyncio.timeout(1):
                features = await self._motion_service.get_accessibility_features()
        except (TimeoutError, RuntimeError, TypeError, ValueError):
            if not self._motion_query_failed:
                logger.exception("Could not read the system motion preference")
            self._motion_query_failed = True
            return False
        self._motion_query_failed = False
        self._system_reduces_motion = features.disable_animations or features.reduce_motion
        return self._apply_motion()

    async def _load_motion(self) -> None:
        async with self._motion_lock:
            try:
                if self.preferences is not None:
                    saved = await self.preferences.get(MOTION_KEY)
                    if saved is not None:
                        self.motion_mode = MotionMode(saved)
            except (OSError, RuntimeError, ValueError):
                logger.exception("Could not load the saved motion preference")
            self._apply_motion()
            await self._refresh_system_motion()
            self._sync_motion_choice()

    async def _motion_changed(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        mode = event.control.data
        if not isinstance(mode, MotionMode):
            return
        async with self._motion_lock:
            if mode != self.motion_mode:
                try:
                    if self.preferences is None or not await self.preferences.set(
                        MOTION_KEY, mode.value
                    ):
                        raise PreferencesError("Motion preference was not saved.")
                except (OSError, RuntimeError):
                    logger.exception("Could not save the motion preference")
                    self._set_message("error_motion_save")
                else:
                    self.motion_mode = mode
                    self._apply_motion()
                    if self.message_key == "error_motion_save":
                        self._set_message("")
            self._sync_motion_choice()
            self.page.update()
            if await self._refresh_system_motion():
                self.page.update()

    def _host_locale_changed(self, event: ft.LocaleChangeEvent) -> None:
        self.system_language_name = system_language(
            [locale.language_tag for locale in event.locales]
        )
        if self.manual_language:
            return
        self.language = self.system_language_name
        configuration = self.page.locale_configuration
        if configuration is not None:
            configuration.current_locale = flet_locale(self.language)
        self._refresh()
        if self.setup is not None:
            self.setup.relabel()
        self.page.update()

    def _resized(self, event: ft.PageResizeEvent) -> None:
        self._apply_layout(event.width)
        if self.page:
            self.page.update()

    async def _notification_opt_in_changed(self, event: ft.Event[ft.Switch]) -> None:
        if not self.notification_supported or self.notification_toggle_tile.disabled:
            return
        await self._set_notification_import(bool(event.control.value))

    async def _set_notification_import(self, enabled: bool) -> None:
        self.notification_toggle_tile.disabled = True
        self.page.update()
        try:
            if self.preferences is None or not await self.preferences.set(
                NOTIFICATION_IMPORT_KEY, "on" if enabled else "off"
            ):
                raise PreferencesError("Notification import preference was not saved.")
        except Exception:
            logger.exception("Could not save the notification import preference")
            self.notification_preference_failed = True
            return
        else:
            self.notification_opted_in = enabled
            self.notification_preference_failed = False
            if not enabled:
                self.notification_inbox_open = False
        finally:
            self.notification_toggle_tile.disabled = False
            self._refresh_labels()
            self.page.update()
        if not enabled:
            self._offer_captured_deletion()
            return
        if self.notification_settings is None:
            await self._initialize_notifications()
        elif self.current_screen == "settings":
            await self.notification_settings.load()

    def _offer_captured_deletion(self) -> None:
        """Nothing is pruned while imports are off, so say what stays on the device."""
        store, panel = self.notification_store, self.notification_settings
        if store is None or panel is None:
            return
        try:
            captured = store.captured_data()
        except sqlite3.Error:
            logger.exception("Captured notification data could not be counted")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)
            return
        panel.offer_deletion("imports", captured)

    async def _initialize_notifications(self) -> None:
        if (
            not self.notification_available
            or self.notification_initializing
            or self.notification_store is not None
        ):
            return
        self.notification_initializing = True
        self.notification_failed = False
        self._refresh_labels()
        self.page.update()
        store: NotificationStore | None = None
        try:
            bridge = AndroidNotifications(NotificationBridge())
            directory = await bridge.storage_dir()
            if not self.notification_available:
                return
            store = NotificationStore(directory / "notification-import.sqlite")
            store.prune(int(time.time()))
            # Side-by-side installs are told apart by Android's application directory.
            development = any(part.endswith(".dev") for part in directory.parts)
            store.replica.set_label(f"{APP_NAME} Dev" if development else APP_NAME)
            sharing = (
                NotificationSharing(store, phone=self.phone_key)
                if self.phone_key is not None
                else None
            )
            panel = NotificationSettingsPanel(
                self.page,
                self.tr,
                bridge,
                store,
                ledger=lambda: self.journal.ledger if self.journal and self.journal.ready else None,
                today=self._today,
                on_changed=self._notification_changed,
                on_open_inbox=self._show_notification_inbox,
                on_ai=self._notification_ai_starter,
                on_ai_settings=self._open_notification_ai_settings,
                ai_ready=lambda: self.notification_ai_ready,
                language=lambda: self.language,
                entity_icon=self._entity_icon,
                show_codes=lambda: self.show_codes,
                sharing=sharing,
                on_sync=self._sync_notification_sharing,
                mobile_actions=lambda: self._mobile_item_actions,
            )
            inbox = NotificationInbox(
                self.tr,
                bridge,
                store,
                page=self.page,
                journal=lambda: self.journal,
                on_review=self._notification_review,
                on_rules=self._notification_rules,
                on_recovery=self._notification_recovery,
                on_apply_rules=self._notification_apply_rules,
                on_split=self._notification_split,
                on_settings=self._notification_open_settings,
                on_changed=self._notification_changed,
                on_operations=self._notification_open_transactions,
                language=lambda: self.language,
                entity_icon=self._entity_icon,
                reviewing=lambda: frozenset(self.notification_reviews),
                on_ai=self._notification_ai_item,
                on_ai_settings=self._open_notification_ai_settings,
                ai_ready=lambda: self.notification_ai_ready,
                access=lambda: panel.access,
                access_failed=lambda: panel.notice == "notification_settings_bridge_error",
                access_loaded=lambda: panel.access_loaded,
                apps=lambda: panel.apps,
                apps_loaded=lambda: panel.apps_loaded,
                today=self._today,
                journal_task=self._action,
                sharing=sharing,
                on_sync=self._sync_notification_sharing,
                on_combine=panel.open_combine,
            )
        except NotificationBridgeError as exc:
            logger.warning("Notification setup failed (code=%s)", exc.code)
            self.notification_failed = True
            if store is not None:
                store.close()
        except (OSError, sqlite3.Error, NotificationStoreError):
            logger.exception("Notification setup storage failed")
            self.notification_failed = True
            if store is not None:
                store.close()
        else:
            self.notification_store = store
            self.notification_settings = panel
            self.notification_inbox = inbox
            self.notification_sharing = sharing
            self._remember_journal()
            self._attach_notification_sharing()
        finally:
            self.notification_initializing = False
            self._refresh_labels()
            self.page.update()
        if self.notification_store is not None:
            await self._sync_notification_sharing()
            await self._refresh_notification_ai()
        self._warm_notification_index()
        if self.notification_available and self.notification_settings is not None:
            # Read access and the source apps now, so the inbox shows their names and
            # icons when first opened instead of filling them in late.
            if self.current_screen == "settings":
                await self.notification_settings.load()
            else:
                await self.notification_settings.load_status()

    def _warm_notification_index(self) -> None:
        """Index the open journal for Processed before the inbox is first opened."""
        if self.notification_inbox is not None and self.journal is not None:
            self.notification_inbox.warm_index()

    def _attach_notification_sharing(self) -> None:
        """Share through the open data folder; only Android has the feature."""
        sharing, journal = self.notification_sharing, self.journal
        if sharing is None:
            return
        folder = journal.storage.folder if journal is not None else None
        try:
            if journal is None or not isinstance(folder, AndroidFolder):
                sharing.detach()
            else:
                sharing.attach(
                    journal_identity(journal),
                    AndroidSharingFiles(folder, journal.storage.includes_own),
                )
        except sqlite3.Error:
            logger.exception("Notification sharing could not use the data folder")
            sharing.detach()

    def _schedule_notification_sharing(self) -> None:
        if self.notification_sharing is not None and self.notification_sharing.files is not None:
            self.page.run_task(self._sync_notification_sharing)

    async def _sync_notification_sharing(self) -> None:
        """Take in and publish shared notification state, redrawing what changed."""
        sharing = self.notification_sharing
        if sharing is None or not self.notification_available:
            return
        previous = replace(sharing.status, changed=False)
        apps = sharing.store.selected_apps()
        try:
            status = await sharing.sync()
        except Exception:
            # Callers include the journal poll, which must not fail because of this.
            logger.exception("Notification sharing failed")
            return
        if self._resort_waiting_notifications() or status.changed:
            self._notification_changed()
            panel = self.notification_settings
            if panel is not None:
                panel.render()
                # Apps ticked in another install have no icons here yet.
                if sharing.store.selected_apps() != apps and (
                    self.current_screen == "settings" or self.notification_inbox_open
                ):
                    self.page.run_task(panel.load_status)
            self.page.update()
        elif replace(status, changed=False) != previous:
            if self.notification_inbox is not None:
                self.notification_inbox.render()
            if self.notification_settings is not None:
                self.notification_settings.render()
            self.page.update()

    def _resort_waiting_notifications(self) -> int:
        """Sort what waits again once the open folder's rules are in."""
        sharing, journal = self.notification_sharing, self.journal
        if sharing is None or journal is None or not journal.ready:
            return 0
        inbox = self.notification_inbox
        held = inbox.snackbar.held_ids if inbox is not None else frozenset[int]()
        try:
            # The journal may have been switched while the folder was being read.
            scope = sharing.scope
            if scope is None or scope != journal_identity(journal):
                return 0
            return resort_waiting_notifications(
                sharing.store,
                journal.ledger,
                today=journal.today(),
                journal_id=scope,
                skip_ids=held | frozenset(self.notification_reviews),
            )
        except (NotificationStoreError, ValueError):
            logger.warning("Sorting notifications for the folder's rules was refused")
        except sqlite3.Error:
            logger.exception("Sorting notifications for the folder's rules failed in storage")
        return 0

    async def _retry_notification_setup(self, event: ft.Event) -> None:
        await self._initialize_notifications()

    def _notification_lifecycle_changed(self, event: ft.AppLifecycleStateChangeEvent) -> None:
        if event.state in {
            ft.AppLifecycleState.HIDE,
            ft.AppLifecycleState.PAUSE,
            ft.AppLifecycleState.DETACH,
        }:
            # A suspended app may never see the Undo snackbar close.
            if self.notification_inbox is not None:
                self.notification_inbox.leave()
            return
        if (
            event.state != ft.AppLifecycleState.RESUME
            or not self.notification_available
            or self.notification_store is None
        ):
            return
        # Before pruning, so the open journal's name counts as recently used.
        self._remember_journal()
        try:
            self.notification_store.prune(int(time.time()))
        except sqlite3.Error:
            logger.exception("Notification retention storage failed")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)
            return
        except NotificationStoreError as exc:
            self._error(exc, notify=True)
            return
        self._notification_changed()
        self._schedule_notification_sharing()
        self.page.run_task(self._refresh_notification_ai)
        if self.notification_settings is not None and (
            self.current_screen == "settings" or self.notification_inbox_open
        ):
            self.page.run_task(
                self.notification_settings.load
                if self.current_screen == "settings"
                else self.notification_settings.load_status
            )

    def _notification_changed(self) -> None:
        if self.notification_inbox is not None:
            self.notification_inbox.render()
        if self.notification_store is not None and self.notification_reviews:
            pending = {item.id: item for item in self.notification_store.items(("pending",))}
            for item_id, review in tuple(self.notification_reviews.items()):
                item = pending.get(item_id)
                if item is None or (
                    item.app_id,
                    item.key,
                    item.posted_millis,
                ) != (review.item.app_id, review.item.key, review.item.posted_millis):
                    del self.notification_reviews[item_id]
        if self.notification_sharing is not None and self.notification_sharing.pending():
            self._schedule_notification_sharing()
        self._build_navigation()
        if self.page:
            self.page.update()

    def _open_notification_inbox(self, event: ft.Event) -> None:
        self._show_notification_inbox()

    async def _check_notifications(self, event: ft.Event[ft.IconButton]) -> None:
        inbox = self.notification_inbox
        if not self.notification_available or inbox is None or self.notification_checking:
            return
        if not inbox.configured():
            self._show_notification_inbox()
            return
        self.notification_checking = True
        self._build_navigation()
        self.page.update()
        try:
            await inbox.check_now(open_inbox=self._show_notification_inbox)
        finally:
            self.notification_checking = False
            self._build_navigation()
            self.page.update()

    def _show_notification_inbox(self) -> None:
        if not self.notification_available:
            return
        store = self.notification_store
        if self.notification_inbox is None or store is None:
            self._notification_open_settings()
            return
        try:
            needs_setup = store.needs_setup()
        except sqlite3.Error:
            logger.exception("Notification inbox storage failed")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)
            return
        except NotificationStoreError as exc:
            self._error(exc, notify=True)
            return
        if needs_setup:
            self._notification_open_settings()
            return
        self.notification_inbox.focus_available()
        self._navigate("transactions", notification_inbox=True)
        self.page.run_task(self.notification_inbox.processed.settle)
        self._schedule_notification_sharing()
        self.page.run_task(self._refresh_notification_ai)
        if self.notification_settings is not None:
            self.page.run_task(self.notification_settings.load_status)

    def _notification_open_settings(self) -> None:
        self.notification_settings_reveal = True
        already_open = self.current_screen == "settings"
        self._navigate("settings")
        if already_open:
            self.page.run_task(self._scroll_notification_settings)

    def _notification_open_transactions(self) -> None:
        self._navigate("transactions")

    async def _reveal_notification_settings(
        self, event: ft.LayoutSizeChangeEvent[ft.LayoutControl]
    ) -> None:
        if (
            event.control is not self.notification_section
            or not self.notification_settings_reveal
            or self.current_screen != "settings"
        ):
            return
        await self._scroll_notification_settings()

    async def _scroll_notification_settings(self) -> None:
        if not self.notification_settings_reveal or self.current_screen != "settings":
            return
        self.notification_settings_reveal = False
        try:
            # The link opens the section itself, so jump there without an animation.
            await self.body.scroll_to(scroll_key=self.notification_section.key, duration=0)
        except Exception as exc:
            self._error(exc, notify=True)
            self.page.update()

    async def _folder_label(self, folder: Folder) -> str | None:
        """Read an Android data folder's name; without one, wording says it is unknown."""
        if not isinstance(folder, AndroidFolder):
            return None
        try:
            return await folder.display_name()
        except (StorageError, TimeoutError) as exc:
            logger.warning("Journal folder name unavailable (%s)", type(exc).__name__)
            return None

    def _folder_text(self) -> str:
        """The open data folder for Settings: its path, or on Android else its name."""
        if self.lost is not None:
            if self.bridge is None:
                return self._place(self.lost)
            return self.tr("storage_folder_name", name=self._place(self.lost))
        if self.journal is None:
            return self.tr("no_folder")
        folder = self.journal.storage.folder
        if isinstance(folder, DesktopFolder):
            return folder.root.as_posix()
        # A cloud provider's folder has no readable path, only a name.
        shown = (
            folder_path(folder.uri) if isinstance(folder, AndroidFolder) else None
        ) or self.journal_label
        if shown is None:
            return self.tr("folder_selected")
        return self.tr("storage_folder_name", name=shown)

    def _filename(self) -> str | None:
        """The name of the open journal, or of the one that is not where it was."""
        if self.lost is not None:
            return self.lost.filename
        if self.journal is None:
            return None
        return getattr(self.journal.storage.folder, "filename", None)

    def _notification_label(self) -> str | None:
        return notification_label(self.journal_label, self._filename() or FILENAME)

    def _remember_journal(self) -> None:
        """Keep the open journal's name for notifications that target it."""
        store, journal = self.notification_store, self.journal
        if (
            store is None
            or journal is None
            or not isinstance(journal.storage.folder, AndroidFolder)
            or (label := self._notification_label()) is None
        ):
            return
        try:
            store.remember_journal(journal_identity(journal), label, now=int(time.time()))
        except (sqlite3.Error, NotificationStoreError) as exc:
            logger.warning("Journal folder name not stored (%s)", type(exc).__name__)

    def _notification_journal_mismatch(self, item: QueueItem) -> None:
        NotificationJournalDialog(
            self.page,
            self.tr,
            item,
            current_label=self._notification_label(),
            on_open_another=self._choose_journal,
            on_use_open=lambda: self._notification_use_open_journal(item),
        ).open()

    def _notification_use_open_journal(self, item: QueueItem) -> None:
        """Re-target a suggestion to the open journal, then review it there."""
        store, inbox = self.notification_store, self.notification_inbox
        try:
            journal = self._require_journal()
            if store is None or inbox is None or item.journal_id is None:
                raise NotificationStoreError("Notification storage is unavailable.")
            if not journal.ready:
                raise LedgerError("Reload a valid journal first. Unsaved form input is retained.")
            identity = journal_identity(journal)
        except (LedgerError, NotificationStoreError, ValueError) as exc:
            self._error(exc, notify=True)
            return
        try:
            store.retarget_journal(
                item.id, item.review_snapshot, from_id=item.journal_id, to_id=identity
            )
            current = next(entry for entry in store.items(("pending",)) if entry.id == item.id)
        except NotificationStoreError:
            logger.warning("Re-targeting a notification was refused")
            inbox.failure = "notification_inbox_changed"
            self._notification_changed()
            return
        except sqlite3.Error:
            logger.exception("Re-targeting a notification failed in storage")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)
            return
        # Remembered values hold the other journal's accounts and categories.
        self.notification_reviews.pop(item.id, None)
        inbox.failure = None
        self._notification_changed()
        inbox.open_review(current)

    def _notification_review(self, item: QueueItem) -> None:
        try:
            journal = self._require_journal()
            store = self.notification_store
            if store is None:
                raise NotificationStoreError("Notification storage is unavailable.")
            identity = journal_identity(journal)
            if targets_elsewhere(item, identity):
                self._notification_journal_mismatch(item)
                return
            review = self.notification_reviews.get(item.id)
            if review is None or review.journal_id not in (None, identity):
                review = self.notification_reviews[item.id] = NotificationReview(store, item)

            async def finished() -> None:
                self.notification_reviews.pop(item.id, None)
                self._notification_changed()

            self._transaction_dialog(journal, review=review, after_review=finished)
        except (LedgerError, NotificationStoreError, ValueError) as exc:
            self._error(exc, notify=True)
        except sqlite3.Error:
            logger.exception("Notification review storage failed")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)

    def _notification_rules(self, item: QueueItem) -> None:
        self._notification_rule_editor(item)

    def _notification_apply_rules(self, item: QueueItem) -> None:
        self._notification_rule_preview(item)

    def _notification_split(self, item: QueueItem) -> None:
        self._notification_rule_preview(item, split=True)

    def _notification_rule_preview(
        self,
        item: QueueItem,
        *,
        split: bool = False,
        saved_rule: NotificationRule | None = None,
    ) -> None:
        """Preview the current rules for one queued notification or its re-post."""
        store = self.notification_store
        if store is None:
            return
        try:
            # Cancelling the preview below must still leave the inbox recounted.
            self._notification_changed()
            journal = self.journal
            NotificationRuleApplication(
                self.page,
                self.tr,
                store,
                item,
                ledger=journal.ledger if journal and journal.ready else None,
                today=journal.today() if journal and journal.ready else self._today(),
                journal_id=journal_identity(journal) if journal and journal.ready else None,
                current_fields=None,
                on_applied=lambda _id, _outcome: self._notification_changed(),
                language=lambda: self.language,
                show_codes=lambda: self.show_codes,
                split=split,
                saved_rule=saved_rule,
            ).open()
        except (NotificationStoreError, ValueError) as exc:
            self._error(exc, notify=True)
        except sqlite3.Error:
            logger.exception("Notification rule application preview storage failed")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)

    def _notification_rule_editor(
        self,
        item: QueueItem,
        *,
        draft: NotificationRule | None = None,
        sample_title: str | None = None,
        sample_body: str | None = None,
    ) -> None:
        store = self.notification_store
        if store is None:
            return
        journal = self.journal

        def saved(rule: NotificationRule) -> None:
            self._notification_rule_preview(item, saved_rule=rule)

        try:
            NotificationRuleEditor(
                self.page,
                self.tr,
                store,
                item.app_id,
                draft=draft,
                sample_title=sample_title if draft is not None else item.title,
                sample_body=sample_body if draft is not None else item.body,
                ledger=journal.ledger if journal and journal.ready else None,
                today=self._today,
                on_saved=saved,
                on_ai=self._notification_ai_starter(item.app_id),
                on_ai_settings=self._open_notification_ai_settings,
                ai_ready=lambda: self.notification_ai_ready,
                ai_drafted=draft is not None,
                language=lambda: self.language,
                entity_icon=self._entity_icon,
                show_codes=lambda: self.show_codes,
                mobile=lambda: self._mobile_item_actions,
            ).open()
        except NotificationStoreError as exc:
            self._error(exc, notify=True)
        except sqlite3.Error:
            logger.exception("Notification rule editor storage failed")
            self._error(NotificationStoreError("Notification storage is unavailable."), notify=True)

    async def _notification_ai_item(self, item: QueueItem) -> None:
        def drafted(rule: NotificationRule, title: str | None, body: str | None) -> None:
            self._notification_rule_editor(item, draft=rule, sample_title=title, sample_body=body)

        await self._notification_ai_starter(item.app_id)(item.title, item.body, drafted)

    async def _refresh_notification_ai(self) -> None:
        """Offer AI in the rule flow only while a rule model and its key are in place."""
        if not self.notification_available:
            return
        try:
            ready = await self.ai_settings().configured(Capability.NOTIFICATION_RULE)
        except AIError as exc:
            logger.warning("Notification AI availability check failed (code=%s)", exc.code)
            ready = False
        if ready == self.notification_ai_ready:
            return
        self.notification_ai_ready = ready
        if self.notification_inbox is not None:
            self.notification_inbox.render()

    def _notification_ai_starter(self, app_id: str) -> AIStarter:
        async def start(title: str | None, body: str | None, on_draft: DraftCallback) -> None:
            if self.notification_ai_busy:
                return
            self.notification_ai_busy = True
            try:
                settings = self.ai_settings()
                model, _key = await settings.resolve(Capability.NOTIFICATION_RULE)
                samples: list[IncomingNotification | QueueItem] = list(
                    self.notification_store.items(
                        ("pending", "unmatched", "ignored", "uncertain"),
                        app_id=app_id,
                        with_content=True,
                        newest_first=True,
                    )
                    if self.notification_store is not None
                    else ()
                )
                sample_notice: str | None = None
                if self.notification_settings is not None:
                    try:
                        visible = await self.notification_settings.bridge.active((app_id,))
                    except NotificationBridgeError as exc:
                        logger.warning("Notification AI sample lookup failed (code=%s)", exc.code)
                        sample_notice = "notification_ai_samples_failed"
                    else:
                        retained = {(item.app_id, item.key, item.posted_millis) for item in samples}
                        samples.extend(
                            item
                            for item in sorted(
                                visible, key=lambda value: value.posted, reverse=True
                            )
                            if (item.app_id, item.key, item.posted_millis) not in retained
                        )
                samples = samples[:100]
            except AIError as exc:
                logger.warning("Notification AI setup failed (code=%s)", exc.code)
                self._notification_ai_setup_dialog(exc.code)
            except (NotificationStoreError, sqlite3.Error):
                logger.exception("Notification AI sample lookup storage failed")
                self._error(
                    NotificationStoreError("Notification storage is unavailable."), notify=True
                )
            else:
                currencies = (
                    self.journal.ledger.operating_currencies
                    if self.journal is not None and self.journal.ready
                    else ()
                )
                NotificationAIConsent(
                    self.page,
                    self.tr,
                    AIService(settings),
                    model,
                    app_id,
                    title=title,
                    body=body,
                    on_draft=on_draft,
                    samples=tuple(samples),
                    sample_notice=sample_notice,
                    currencies=currencies,
                    language=lambda: self.language,
                ).open()
            finally:
                self.notification_ai_busy = False

        return start

    async def _open_notification_ai_settings(
        self, on_changed: Callable[[], None] | None = None
    ) -> None:
        """Open AI settings without sending anything or leaving the rule flow."""

        async def refresh() -> None:
            await self._refresh_notification_ai()
            if on_changed is not None:
                on_changed()

        panel = AISettingsPanel(
            self.tr,
            self.ai_settings,
            notification_rules=lambda: True,
            on_changed=refresh,
            discover_automatically=False,
        )
        panel.control.expanded = True
        panel.render()

        def close() -> None:
            panel.clear_draft()
            self.page.pop_dialog()

        async def close_clicked(_: ft.Event) -> None:
            close()

        show_dialog(
            self.page,
            EditorDialog(
                self.tr("ai_settings"),
                ft.Column(
                    [ft.Text(self.tr("notification_rule_ai_setup_text")), panel.control], spacing=8
                ),
                [ft.TextButton(self.tr("crud_cancel"), on_click=close_clicked)],
                compact=lambda: self.screen_class == ScreenClass.COMPACT,
                cancel_on_back=close,
            ),
        )
        await panel._load(ft.Event(name="load", control=panel.control))

    def _notification_ai_setup_dialog(self, error: str) -> None:
        async def cancel(_: ft.Event) -> None:
            self.page.pop_dialog()

        async def configure(_: ft.Event) -> None:
            self.page.pop_dialog()
            await self._open_notification_ai_settings()

        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                title=self.tr("notification_ai_title"),
                content=ft.Text(self.tr(error)),
                actions=[
                    ft.TextButton(self.tr("crud_cancel"), on_click=cancel),
                    ft.TextButton(self.tr("ai_settings"), on_click=configure),
                ],
            ),
        )

    def _notification_recovery(self, item: QueueItem) -> None:
        try:
            journal = self._require_journal()
            store = self.notification_store
            if store is None:
                raise NotificationStoreError("Notification storage is unavailable.")
            if targets_elsewhere(item, journal_identity(journal)):
                self._notification_journal_mismatch(item)
                return
            NotificationRecovery(
                self.page, self.tr, store, item, journal, on_resolved=self._notification_changed
            ).open()
        except (LedgerError, NotificationStoreError, ValueError) as exc:
            self._error(exc, notify=True)

    def _access_status(self) -> str:
        if self.journal is not None and self.journal.ready:
            return self.tr("access_ok")
        return self.tr("access_unchecked") if self.journal is None else self.tr("access_failed")

    def _error(
        self, exc: Exception, notify: bool = False, *, dialog_validation: bool = False
    ) -> None:
        if dialog_validation and notify and isinstance(exc, LedgerError):
            message = localized_error(self.language, exc)
            logger.warning("Journal operation refused (%s)", type(exc).__name__)
        else:
            self._set_error(exc)
            message = self.message.value
        if notify:
            conflict = isinstance(exc, ConflictError)
            # Reloading cannot resolve a journal mismatch, so no hint suggests it.
            hint = (
                ""
                if isinstance(exc, NotificationJournalMismatch)
                else f"\n\n{self.tr('conflict_body' if conflict else 'reload_hint')}"
            )
            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    title=self.tr("conflict_title") if conflict else self.tr("action_failed"),
                    content=ft.Text(f"{message}{hint}"),
                    actions=[
                        ft.TextButton(self.tr("keep_editing"), on_click=self._dismiss),
                    ],
                ),
            )

    def _dismiss(self, event: ft.Event[ft.TextButton]) -> None:
        self.page.pop_dialog()

    async def _copy_to_clipboard(self, text: str) -> None:
        if self._clipboard is None:
            self._clipboard = ft.Clipboard()
        await self._clipboard.set(text)

    async def _paste_from_clipboard(self) -> str | None:
        """The text on the clipboard, or None when it holds none."""
        if self._clipboard is None:
            self._clipboard = ft.Clipboard()
        return await self._clipboard.get()

    def _folder_for(self, ref: JournalRef) -> AndroidFolder | DesktopFolder:
        if self.bridge is None:
            return DesktopFolder(ref.location, ref.filename)
        return AndroidFolder(
            self.bridge, ref.location, ref.filename, identity=self.journals.identity(ref)
        )

    @staticmethod
    def _is_missing(place: Place, ref: JournalRef) -> bool:
        """Whether opening `ref` now would start an empty journal in place of a real one."""
        return place == Place.NO_FOLDER or (
            place == Place.NO_FILE and (ref.known or ref.filename != FILENAME)
        )

    async def _attach(self, ref: JournalRef) -> None:
        self.journal_viewer.clear()
        folder = self._folder_for(ref)
        self.journal_snapshots.select(folder)
        place = await folder.locate()
        if self._is_missing(place, ref):
            self.lost = ref
            self.journal_label = None
            raise JournalMissing(JOURNAL_MISSING)
        await folder.status()
        label = await self._folder_label(folder)
        ref = replace(ref, known=ref.known or place == Place.FOUND, folder=label or ref.folder)
        self.journal = Journal(
            folder,
            today=self._today,
            reader=self._journal_reader(),
            must_exist=ref.known or ref.filename != FILENAME,
        )
        self.journal_ref = ref
        self.lost = None
        self.journal_label = label
        self.refused_view.main_filename = ref.filename
        self.journal_viewer.filename.value = self.refused_view.filename.value = ref.filename
        self._remember_journal()
        self.icons = IconStore(
            AndroidIconFiles(folder, self.journal.storage.includes_own)
            if isinstance(folder, AndroidFolder)
            else DesktopIconFiles(folder, self.journal.storage.includes_own)
        )
        self.shared_defaults = SharedDefaults(
            AndroidRecordFiles(folder, DEFAULTS_POLICY, self.journal.storage.includes_own)
            if isinstance(folder, AndroidFolder)
            else DesktopRecordFiles(folder, DEFAULTS_POLICY, self.journal.storage.includes_own)
        )
        self.shared_defaults_journal = self.journal
        self.shared_defaults_error = None
        self.default_account_id = None
        self.default_account_original = None
        self.fee_preferences = FeePreferences()
        self.possible_conflict_copies = []
        self.sibling_scan_failed = False
        self.journal.storage.auto_cleanup = self.auto_backup_cleanup
        self._finish_due = True
        await self.journal.load()
        await self._finish_opening()

    async def _finish_opening(self) -> None:
        """The rest of opening a folder, run once its journal has loaded."""
        journal = self._require_journal()
        await self._load_shared_defaults(reset=("account", "commission"), seed=True)
        await self._load_icons()
        await self._apply_default_fee()
        await self._scan_conflict_copies()
        self._attach_notification_sharing()
        await self._sync_notification_sharing()
        self._warm_notification_index()
        self.folder_label.value = self._folder_text()
        self._set_message("journal_loaded" if journal.existed else "journal_new")
        self._finish_due = False

    async def _action(
        self, action: Callable[[], Awaitable[None]], *, refusal_dialog: bool = True
    ) -> None:
        async with self.lock:
            for control in [
                *self.forms,
                self.select_button,
                self.welcome_select_button,
                self.reload_button,
                self.account_save,
                self.category_save,
                self.backup_clean_button,
                self.backup_cleanup,
                self.home_budgets_toggle,
                self.beancount_toggle,
                self.new_engine_toggle,
                self.refused_view.reload_button,
                self.refused_view.change_button,
                self.refused_view.repair_button,
                self.lost_view.find_button,
                self.lost_view.open_button,
                self.lost_view.retry_button,
            ]:
                control.disabled = True
            self.page.update()
            try:
                await action()
                await self._note_known()
            except Exception as exc:
                refusal = self._refusal()
                if not refusal_dialog and (
                    (refusal is not None and refusal.error is exc)
                    or (self.lost is not None and isinstance(exc, JournalMissing))
                ):
                    # The view in place of the screens already says everything.
                    self._set_error(exc)
                else:
                    self._error(exc, notify=True)
            finally:
                for control in [
                    *self.forms,
                    self.select_button,
                    self.welcome_select_button,
                    self.reload_button,
                    self.backup_cleanup,
                    self.home_budgets_toggle,
                    self.beancount_toggle,
                    self.new_engine_toggle,
                    self.refused_view.reload_button,
                    self.refused_view.change_button,
                    self.refused_view.repair_button,
                    self.lost_view.find_button,
                    self.lost_view.open_button,
                    self.lost_view.retry_button,
                ]:
                    control.disabled = False
                self._refresh()
                self.page.update()

    async def _select(self, event: ft.Event[ft.Button]) -> None:
        await self._choose_journal()

    async def _pick_folder(self) -> str | None:
        if self.preferences is None:
            raise StorageError("Folder service is starting. Try again shortly.")
        selected = (
            unwrap(await self.bridge.call("select"))
            if self.bridge is not None
            else await ft.FilePicker().get_directory_path()
        )
        if selected is not None and not isinstance(selected, str):
            raise StorageError("Invalid folder picker response.")
        return selected

    async def _pick_file(self) -> JournalRef | None:
        """The journal file chosen in the system's dialog; desktop only."""
        if self.preferences is None:
            raise StorageError("Folder service is starting. Try again shortly.")
        files = await ft.FilePicker().pick_files(
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=[extension.removeprefix(".") for extension in EXTENSIONS],
        )
        if not files:
            return None
        if not files[0].path:
            raise StorageError("The chosen file has no local path.")
        path = Path(files[0].path)
        return JournalRef(str(path.parent), path.name)

    async def _picked_label(self, location: str) -> str | None:
        if self.bridge is None:
            return None
        return await self._folder_label(AndroidFolder(self.bridge, location, FILENAME))

    def _listed(self, ref: JournalRef) -> JournalRef:
        """The remembered entry for a picked file, which knows the file was there before."""
        entry = self.journals.find(ref)
        return ref if entry is None else replace(entry, folder=ref.folder or entry.folder)

    async def _load_journals(self) -> JournalList:
        assert self.preferences is not None
        saved = await self.preferences.get(JOURNALS_KEY)
        if saved is not None:
            try:
                return decode_journals(saved)
            except ValueError:
                logger.warning("The saved list of journals is unreadable; treating it as absent")
        folder = await self.preferences.get(FOLDER_KEY)
        if isinstance(folder, str) and folder:
            return JournalList((JournalRef(folder, FILENAME),))
        return JournalList()

    async def _store_journals(self, journals: JournalList) -> bool:
        assert self.preferences is not None
        self.journals = journals
        return await self.preferences.set(JOURNALS_KEY, encode_journals(journals))

    async def _remember_opened(self) -> bool:
        if self.journal_ref is None:
            return True
        return await self._store_journals(self.journals.opened(self.journal_ref))

    async def _note_known(self) -> None:
        """A journal started here has been saved: from now on it is never started anew."""
        journal, ref = self.journal, self.journal_ref
        if journal is None or ref is None or ref.known or not journal.existed:
            return
        self.journal_ref = replace(ref, known=True)
        journal.must_exist = True
        try:
            if not await self._remember_opened():
                logger.warning("The saved journal was not remembered")
        except PreferencesError:
            logger.exception("The saved journal was not remembered")

    async def _open_journal(self, ref: JournalRef, *, replacing: JournalRef | None = None) -> None:
        """Give up the open journal for `ref`; `replacing` is the same journal's old place."""
        if self.preferences is None:
            raise StorageError("Folder service is starting. Try again shortly.")
        if replacing is not None:
            self.journals = self.journals.reconnected(replacing, ref)
        self.journal_viewer.clear()
        self.journal_snapshots.select(None)
        self.journal = None
        self.journal_ref = None
        self.lost = None
        try:
            await self._attach(ref)
        except RecoveryRequired:
            if not await self._remember_opened():
                raise StorageError(
                    "Recovery is required, but the selected folder could not be remembered."
                ) from None
            raise
        except LedgerError:
            # A refused journal is remembered too: restarting shows the view again.
            if self._refusal() is not None and not await self._remember_opened():
                raise StorageError(
                    "The journal cannot be opened, and its folder could not be remembered."
                ) from None
            raise
        if not await self._remember_opened():
            raise StorageError("Folder loaded, but could not remember it for restart.")

    def _check_started(self, started: Journal | None) -> None:
        """A later step of choosing a journal acts only while the same one is open."""
        if self.journal is not started:
            raise ConflictError("crud_stale")

    def _place(self, ref: JournalRef) -> str:
        """Where a journal is: its folder's path, or on Android else the folder's name."""
        if self.bridge is None:
            return Path(ref.location).as_posix()
        return folder_path(ref.location) or ref.folder or self.tr("folder_selected")

    async def _first_open(self, folder: Folder, ref: JournalRef) -> Journal | None:
        """A reading of a file Android never saved, when opening it needs a plain question."""
        await folder.status()
        if self.bridge is None or ref.known:
            return None
        probe = Journal(
            folder,
            today=self._today,
            reader=self._journal_reader(),
            must_exist=ref.filename != FILENAME,
        )
        try:
            await probe.load()
        except RecoveryRequired:
            state = probe.storage.recovery
            if state is not None and state.first_open and probe.recovery_valid:
                return probe
        except LedgerError:
            # Refused: opening it shows why.
            pass
        return None

    async def _prepare(self, ref: JournalRef, *, replacing: JournalRef | None = None) -> None:
        """Open the chosen journal, asking first where due; the open one stays until then."""
        if ref.filename.lower() == STORAGE_TEST:
            raise StorageError("error_journal_name")
        started = self.journal
        folder = self._folder_for(ref)
        if self._is_missing(await folder.locate(), ref):
            journal_not_found(
                self.page,
                self.tr,
                filename=ref.filename,
                place=self._place(ref),
                on_find=lambda: self._find_journal(ref),
            )
            return
        probe = await self._first_open(folder, ref)
        if probe is None:
            await self._open_journal(ref, replacing=replacing)
            return

        async def accept() -> None:
            self._check_started(started)
            # A verified snapshot and a save record; the journal itself is not written.
            await probe.accept_recovery()
            await self._open_journal(ref, replacing=replacing)

        confirm_first_open(
            self.page,
            self.tr,
            filename=ref.filename,
            count=probe.recovery_transactions,
            on_open=lambda: self._open_action(accept),
        )

    async def _choose_journal(self) -> None:
        """Offer the journals opened before and the ways to another one."""
        if self.preferences is None:
            self._error(StorageError("Folder service is starting. Try again shortly."), notify=True)
            self.page.update()
            return
        started = self.journal

        def step(action: Callable[[], Awaitable[None]]) -> Awaitable[None]:
            async def checked() -> None:
                self._check_started(started)
                await action()

            return self._open_action(checked)

        JournalPicker(
            self.page,
            self.tr,
            journals=self.journals.journals,
            current=self.journal_ref if started is not None and self.lost is None else None,
            place=self._place,
            android=self.bridge is not None,
            on_open=lambda ref: step(lambda: self._prepare(ref)),
            on_browse=lambda: step(self._browse_journal),
            on_new=lambda: step(self._new_journal),
            on_forget=self._forget_journal,
        ).open()
        self.page.update()

    async def _forget_journal(self, ref: JournalRef) -> None:
        async def forget() -> None:
            if not await self._store_journals(self.journals.forgotten(ref)):
                raise StorageError("The list of journals could not be saved.")

        await self._action(forget)

    async def _browse_journal(self) -> None:
        """Pick an existing journal: a file, or on Android a folder and a file in it."""
        if self.bridge is None:
            ref = await self._pick_file()
            if ref is not None:
                await self._prepare(self._listed(ref))
            return
        selected = await self._pick_folder()
        if selected is None:
            self._set_message("cancelled")
            return
        label = await self._picked_label(selected)
        names = journal_candidates(await list_journals(self.bridge, selected))

        async def chosen(name: str) -> None:
            await self._prepare(self._listed(JournalRef(selected, name, label)))

        if (name := only_journal(names)) is not None:
            await chosen(name)
        elif names:
            self._ask_which_journal(label, names, chosen)
        else:
            no_journal_here(
                self.page,
                self.tr,
                folder=label or self.tr("setup_folder_unnamed"),
                on_new=self._later(lambda: self._prepare(JournalRef(selected, FILENAME, label))),
            )

    def _later(self, action: Callable[[], Awaitable[None]]) -> Callable[[], Awaitable[None]]:
        """A dialog's answer as its own step, dropped if the open journal changed meanwhile."""
        started = self.journal

        async def checked() -> None:
            self._check_started(started)
            await action()

        return lambda: self._open_action(checked)

    def _ask_which_journal(
        self,
        label: str | None,
        names: list[str],
        chosen: Callable[[str], Awaitable[None]],
    ) -> None:
        started = self.journal

        async def choose(name: str) -> None:
            async def checked() -> None:
                self._check_started(started)
                await chosen(name)

            await self._open_action(checked)

        JournalChoice(
            self.page,
            self.tr,
            folder=label or self.tr("setup_folder_unnamed"),
            names=names,
            copies={copy for name in names for copy in conflict_copies(name, names)},
            on_choose=choose,
        ).open()

    async def _new_journal(self) -> None:
        selected = await self._pick_folder()
        if selected is None:
            self._set_message("cancelled")
            return
        # Not the remembered entry: a journal deleted on purpose can be started again.
        await self._prepare(JournalRef(selected, FILENAME, await self._picked_label(selected)))

    async def _find_journal(self, old: JournalRef) -> None:
        """Ask where the journal that is not at `old` any more has gone."""
        started = self.journal

        async def find() -> None:
            self._check_started(started)
            if self.bridge is None:
                new = await self._pick_file()
                if new is not None:
                    await self._found(old, new)
                return
            selected = await self._pick_folder()
            if selected is None:
                self._set_message("cancelled")
                return
            label = await self._picked_label(selected)
            names = journal_candidates(await list_journals(self.bridge, selected))

            async def chosen(name: str) -> None:
                await self._found(old, JournalRef(selected, name, label))

            if old.filename in names:
                await chosen(old.filename)
            elif names:
                self._ask_which_journal(label, names, chosen)
            else:
                no_journal_here(
                    self.page,
                    self.tr,
                    folder=label or self.tr("setup_folder_unnamed"),
                    on_new=None,
                )

        await self._open_action(find)

    async def _found(self, old: JournalRef, new: JournalRef) -> None:
        if new.place == old.place:
            await self._prepare(old)
            return
        # A journal already in the list has an identity of its own, which must not be cut off.
        if (entry := self.journals.find(new)) is not None:
            await self._prepare(entry)
            return
        interrupted = False
        if self.bridge is not None and new.filename != old.filename:
            # A save interrupted before a rename left its record under the old name.
            former = AndroidFolder(self.bridge, new.location, old.filename)
            interrupted = (await former.inspect_recovery()).required

        async def same() -> None:
            if interrupted:
                # No plain question: this needs the full recovery review.
                await self._open_journal(new, replacing=old)
            else:
                await self._prepare(new, replacing=old)

        confirm_same_journal(
            self.page,
            self.tr,
            before=f"{old.filename}, {self._place(old)}",
            now=f"{new.filename}, {self._place(new)}",
            android=self.bridge is not None,
            on_same=self._later(same),
            on_other=self._later(lambda: self._prepare(new)),
        )

    async def _note_lost(self) -> bool:
        """Whether the open journal is no longer where it was; if so, show that."""
        journal, ref = self.journal, self.journal_ref
        if journal is None or ref is None:
            return False
        folder = journal.storage.folder
        if not isinstance(folder, (DesktopFolder, AndroidFolder)):
            return False
        try:
            place = await folder.locate()
        except (StorageError, TimeoutError) as exc:
            logger.warning("The journal could not be looked for (%s)", type(exc).__name__)
            return False
        if place == Place.FOUND or (
            place == Place.NO_FILE and not (journal.must_exist or journal.existed)
        ):
            return False
        self.lost = replace(ref, known=True)
        journal.ready = journal.storage.loaded = False
        return True

    async def _open_action(self, action: Callable[[], Awaitable[None]]) -> None:
        """Open or reload a journal; a refused or lost one is shown on Main, not in a dialog."""
        before = self._blocked()
        await self._action(action, refusal_dialog=False)
        after = self._blocked()
        if after is not None and after is not before and self.current_screen not in DATA_SCREENS:
            self._navigate("home")

    async def _reload(self, event: ft.Event[ft.Button]) -> None:
        await self._open_action(self._reload_journal)

    async def _retry_journal(self) -> None:
        await self._open_action(self._reload_journal)

    async def _reload_journal(self) -> None:
        if self.lost is not None:
            if self.journal is None:
                await self._open_journal(self.lost)
                return
            folder = self.journal.storage.folder
            assert isinstance(folder, (DesktopFolder, AndroidFolder))
            if self._is_missing(await folder.locate(), self.lost):
                raise JournalMissing(JOURNAL_MISSING)
            self.lost = None
        if self.journal is None:
            raise LedgerError("Select a folder first.")
        try:
            await self.journal.load()
        except (StorageError, TimeoutError) as exc:
            if await self._note_lost():
                raise JournalMissing(JOURNAL_MISSING) from exc
            raise
        await self._after_load()
        self._set_message("reloaded")

    async def _after_load(self) -> None:
        """What follows a journal that has just loaded: opening a folder, or a reload."""
        if self._finish_due:
            await self._finish_opening()
        else:
            await self._load_icons()
            await self._load_shared_defaults()
            await self._apply_default_fee()
            await self._scan_conflict_copies()

    async def _review_recovery(self, event: ft.Event[ft.TextButton]) -> None:
        async def review() -> None:
            journal = self._require_journal()
            try:
                await journal.load()
            except RecoveryRequired:
                state = journal.storage.recovery
                if state is None or not state.required:
                    raise
            else:
                if self._finish_due:
                    await self._finish_opening()
                self._set_message("reloaded")
                return
            state = journal.storage.recovery
            assert state is not None
            summary = self.tr(
                "recovery_summary",
                state=self.tr(f"recovery_{state.classification}"),
                count=journal.recovery_transactions,
                valid=self.tr("recovery_valid" if journal.recovery_valid else "recovery_invalid"),
                backup=state.record.backup
                if state.record and state.record.backup
                else "\n".join(f"backups/{name}" for name in state.pending) or "-",
                verified=self.tr(
                    "recovery_verified" if journal.recovery_backup_valid else "recovery_unverified"
                ),
            )
            if journal.storage.recovery_file is not None:
                summary = f"{self.tr('entry_file', file=journal.storage.recovery_file)}\n{summary}"

            async def accept(event: ft.Event[ft.TextButton]) -> None:
                async def confirm() -> None:
                    if self.journal is not journal or journal.storage.recovery is not state:
                        raise ConflictError("crud_stale")
                    await journal.accept_recovery()
                    self.page.pop_dialog()
                    if self._finish_due:
                        await self._finish_opening()
                    self._set_message("reloaded")

                await self._action(confirm)

            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    scrollable=True,
                    title=self.tr("recovery_review"),
                    content=ft.Text(f"{summary}\n\n{self.tr('recovery_help')}", selectable=True),
                    actions=[
                        ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss),
                        ft.TextButton(
                            self.tr("recovery_keep"),
                            on_click=accept,
                            disabled=not journal.recovery_valid,
                        ),
                    ],
                ),
            )

        await self._action(review)

    def _require_journal(self) -> Journal:
        if self.journal is None:
            raise LedgerError("Select a folder first.")
        return self.journal

    def _refresh_external_notices(self) -> None:
        journal = self.journal
        self.external_notice.visible = bool(journal and journal.external_changes)
        self.external_notice.controls = (
            [
                ft.Text(self.tr("external_notice")),
                ft.TextButton(self.tr("external_details"), on_click=self._review_external),
            ]
            if self.external_notice.visible
            else []
        )
        self.conflict_copy_notice.visible = bool(
            self.possible_conflict_copies or self.sibling_scan_failed
        )
        self.conflict_copy_notice.value = (
            self.tr("conflict_copies") + "\n" + "\n".join(self.possible_conflict_copies)
            if self.possible_conflict_copies
            else self.tr("conflict_copy_scan_failed")
            if self.sibling_scan_failed
            else ""
        )

    def _review_external(self, event: ft.Event[ft.TextButton]) -> None:
        journal = self._require_journal()
        controls: list[ft.Control] = [ft.Text(self.tr("external_notice"))]
        if journal.external_observed_at is not None:
            observed = journal.external_observed_at
            controls.append(
                ft.Text(
                    self.tr("external_observed", observed=observed.strftime("%Y-%m-%d %H:%M:%S %Z"))
                )
            )
        summary = journal.external_summary
        if summary:
            for kind in ("accounts", "categories", "transactions", "budgets"):
                controls.append(
                    ft.Text(
                        self.tr(
                            "external_summary",
                            kind=self.tr(
                                {
                                    "accounts": "accounts_title",
                                    "categories": "categories_title",
                                    "transactions": "nav_transactions",
                                    "budgets": "budget_title",
                                }[kind]
                            ),
                            added=summary.get(f"{kind}_added", 0),
                            removed=summary.get(f"{kind}_removed", 0),
                            changed=summary.get(f"{kind}_changed", 0),
                        )
                    )
                )
        else:
            controls.append(ft.Text(self.tr("external_summary_unavailable")))
        controls.extend(
            [
                ft.Text(self.tr("external_diff")),
                ft.Text(journal.external_changes, selectable=True),
            ]
        )
        show_dialog(
            self.page,
            ft.AlertDialog(
                scrollable=True,
                title=self.tr("external_details"),
                content=ft.Column(controls, tight=True, width=560),
                actions=[ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)],
            ),
        )

    async def _scan_conflict_copies(self) -> None:
        journal = self._require_journal()
        folder = journal.storage.folder
        listing = getattr(folder, "list_siblings", None)
        if listing is None:
            self.possible_conflict_copies = []
            self.sibling_scan_failed = False
            return
        filename = getattr(folder, "filename", FILENAME)
        files = journal.storage.files
        try:
            if files is None or not files.multiple:
                names = await listing()
                self.possible_conflict_copies = conflict_copies(
                    filename, [name for name in names if isinstance(name, str)]
                )
            else:
                # Each file against the names of its own folder, which a copy is shown with.
                siblings = await journal.storage.siblings()
                self.possible_conflict_copies = sorted(
                    {
                        posixpath.join(posixpath.dirname(name), copy)
                        for name in files.names
                        for copy in conflict_copies(
                            posixpath.basename(name), siblings.get(posixpath.dirname(name), [])
                        )
                    }
                )
            self.sibling_scan_failed = False
        except (StorageError, OSError, TimeoutError) as exc:
            self.sibling_scan_failed = True
            logger.warning("Optional journal sibling-name scan failed (%s)", type(exc).__name__)

    def _saved(self, backup: str | None, *, added: int | None = None) -> None:
        """Say a save went through; `added` is how many transactions a paste added."""
        warning = self.journal is not None and bool(self.journal.storage.cleanup_error)
        key = "backups_saved_warning" if warning else "saved_backup" if backup else "saved_new"
        values: dict[str, object] = {}
        if added is not None and key in ("saved_backup", "saved_new"):
            key = "paste_saved"
            values = {"count": added}
        if self.journal is not None and self.journal.files.multiple and not warning:
            if self.journal.last_saved_file is None:
                key, values = "notification_undo_nothing_changed", {}
            elif key == "saved_backup" and self.journal.placed_file is not None:
                key = "saved_in_file"
                values = {"file": self.journal.placed_file}
        failed = self.journal.new_check_failures if self.journal is not None and not warning else ()
        if failed and self.journal is not None:
            ledger = self.journal.ledger
            if len(failed) == 1:
                key = "saved_check_failed_one"
                check = failed[0]
                values = {
                    "name": self._check_name(ledger, check.account),
                    "date": lambda: format_date(check.end_of, self.language),
                    "difference": lambda: self._check_difference(check),
                }
            else:
                key = "saved_check_failed_many"
                values = {"names": self._failing_names(ledger, failed)}
        self._set_message(key, **values)
        inbox = self._open_inbox() if self._inbox_shown() else None
        if inbox is not None and not warning:
            inbox.snackbar.show(self.tr(key, **self._message_values()))

    async def _backup_cleanup_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        enabled = bool(event.control.value)

        async def save() -> None:
            if self.preferences is None:
                raise PreferencesError(self.tr("backups_setting_failed"))
            if not await self.preferences.set(BACKUP_CLEANUP_KEY, "on" if enabled else "off"):
                raise PreferencesError(self.tr("backups_setting_failed"))
            self.auto_backup_cleanup = enabled
            if self.journal is not None:
                self.journal.storage.auto_cleanup = enabled
            self._set_message("backups_setting_saved")

        await self._action(save)

    async def _home_budgets_changed(self, event: ft.Event[ft.Switch]) -> None:
        enabled = event.control.value
        previous = self.show_home_budgets
        self.show_home_budgets = enabled
        self.home_budgets.sync()
        self.page.update()

        async def save() -> None:
            try:
                if self.preferences is None or not await self.preferences.set(
                    HOME_BUDGETS_KEY, "on" if enabled else "off"
                ):
                    raise PreferencesError(self.tr("home_budgets_setting_failed"))
            except (PreferencesError, OSError, TimeoutError):
                self.show_home_budgets = previous
                raise

        await self._action(save)

    async def _beancount_changed(self, event: ft.Event[ft.Switch]) -> None:
        enabled = bool(event.control.value)

        async def save() -> None:
            try:
                await self._load_shared_defaults()
                store = self._require_shared_defaults()
                await self._save_shared_default(
                    "show_codes", enabled, store.heads.get("show_codes", ())
                )
            except Exception:
                self.beancount_toggle.value = self.show_codes
                raise
            if not self.show_codes:
                self.journal_viewer.clear()

        await self._action(save)

    async def _new_engine_changed(self, event: ft.Event[ft.Switch]) -> None:
        enabled = bool(event.control.value)

        async def save() -> None:
            try:
                if self.preferences is None or not await self.preferences.set(
                    NEW_ENGINE_KEY, "on" if enabled else "off"
                ):
                    raise PreferencesError("new_engine_setting_failed")
            except Exception:
                self.new_engine_toggle.value = self._new_engine_used()
                raise
            self.new_engine_enabled = enabled
            reader = self._journal_reader()
            self.journal_snapshots.use_reader(reader)
            self.journal_viewer.clear()
            if self.journal is not None:
                self.journal.use_reader(reader)
                await self._reload_journal()

        # A journal the chosen engine refuses keeps the user here, next to the switch.
        await self._action(save, refusal_dialog=False)

    def _open_journal_viewer(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.show_codes or not self.journal_snapshots.has_selection:
            return
        self._navigate("journal")

    def _journal_viewer_back(self) -> None:
        if self.history_index > 0 and self._history[self.history_index - 1].screen == "settings":
            self._back()
        else:
            self._navigate("settings")

    def _journal_viewer_update(self) -> None:
        if self.page:
            self.page.update()

    def _home_transactions(self, event: ft.Event[ft.TextButton]) -> None:
        self._navigate(
            "transactions",
            operations=OperationsLocation(filters_visible=self.operations_filters.visible),
        )

    def _home_accounts(self, event: ft.Event[ft.TextButton]) -> None:
        self._navigate("accounts")

    async def _preview_backup_cleanup(self, event: ft.Event[ft.Button]) -> None:
        async def preview() -> None:
            journal = self._require_journal()
            source = journal.source
            plan = await journal.storage.preview_cleanup()
            cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)
            confirm = ft.TextButton(self.tr("backups_clean"), disabled=not plan.remove)

            async def clean(event: ft.Event[ft.TextButton]) -> None:
                confirm.disabled = cancel.disabled = True

                async def perform() -> None:
                    if self.journal is not journal or journal.source != source:
                        raise ConflictError("crud_stale")
                    await journal.storage.cleanup_backups(plan)
                    self.page.pop_dialog()
                    self._set_message("backups_cleaned")

                try:
                    await self._action(perform)
                finally:
                    confirm.disabled = not plan.remove
                    cancel.disabled = False
                    self.page.update()

            confirm.on_click = clean
            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    scrollable=True,
                    title=deletion_title(self.tr("backups_clean")),
                    content=ft.Text(
                        translate_plural(
                            self.language,
                            "backups_preview",
                            "backups_preview.plural",
                            len(plan.remove),
                            size=plan.size,
                        )
                    ),
                    actions=[cancel, confirm],
                ),
            )

        await self._action(preview)

    async def _save_operating_currencies(self, event: ft.Event[ft.Button]) -> None:
        async def save() -> None:
            journal = self._require_journal()
            if journal is not self.operating_journal:
                raise ConflictError("crud_stale")
            backup = await journal.set_operating_currencies(
                self.operating_currencies.value or "", self.operating_source
            )
            self.operating_original = self.operating_currencies.value or ""
            self._saved(backup)

        await self._action(save)

    def _reset_operating_currencies(self, event: ft.Event[ft.TextButton]) -> None:
        self.operating_journal = None
        self._refresh()
        self.page.update()

    def _edit_dialog(
        self,
        title: str,
        controls: list[ft.Control],
        journal: Journal,
        save: Callable[[], Awaitable[str | None]],
        *,
        deleting: bool = False,
        stretch: bool = False,
        body_height: float = 560,
        after_save: Callable[[], Awaitable[None]] | None = None,
        on_cancel: Callable[[], None] | None = None,
        precheck: Callable[[], bool] | None = None,
        save_blocked: Callable[[], bool] | None = None,
        on_refused: Callable[[LedgerError], bool] | None = None,
        expose_save: Callable[[Callable[[], Awaitable[None]]], None] | None = None,
        saved_count: Callable[[], int | None] | None = None,
    ) -> ft.TextButton:
        """Show an editor. `on_refused` may show a refusal in the editor itself and say so.

        `expose_save` is given the function that runs Save, so that something shown over the
        editor can run it again. `saved_count` is how many transactions a save added, if the
        status message should say so.
        """

        def cancel_edit() -> None:
            if cancel.disabled:
                return
            if on_cancel is not None:
                on_cancel()
            self.page.pop_dialog()

        cancel = ft.TextButton(self.tr("crud_cancel"), on_click=lambda _: cancel_edit())
        submit = ft.TextButton(
            self.tr("crud_delete" if deleting else "crud_save"),
            disabled=save_blocked is not None and save_blocked(),
        )

        async def run_save() -> None:
            if precheck is not None and not precheck():
                return
            disabled_states = [(control, control.disabled) for control in controls]
            submit.disabled = cancel.disabled = True
            for control in controls:
                control.disabled = True
            self.page.update()

            async def action() -> None:
                if self.journal is not journal:
                    raise ConflictError("crud_stale")
                try:
                    backup = await save()
                except NothingToSave:
                    self.page.pop_dialog()
                    return
                except LedgerError as exc:
                    if not journal.ready or not journal.storage.loaded:
                        raise
                    if on_refused is not None and on_refused(exc):
                        return
                    self._error(exc, notify=True, dialog_validation=True)
                    return
                self.page.pop_dialog()
                self._saved(backup, added=saved_count() if saved_count is not None else None)
                if after_save is not None:
                    await after_save()

            try:
                await self._action(action)
            finally:
                submit.disabled = save_blocked is not None and save_blocked()
                cancel.disabled = False
                for control, disabled in disabled_states:
                    control.disabled = disabled
                self.page.update()

        async def commit(event: ft.Event[ft.TextButton]) -> None:
            await run_save()

        submit.on_click = commit
        if expose_save is not None:
            expose_save(run_save)
        form = ft.Column(
            controls,
            tight=True,
            spacing=12,
            width=360 if deleting else EDITOR_WIDTH,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH
            if stretch
            else ft.CrossAxisAlignment.START,
        )
        if not deleting:
            dialog = EditorDialog(
                title,
                form,
                [cancel, submit],
                compact=lambda: self.screen_class == ScreenClass.COMPACT,
                cancel_on_back=cancel_edit if on_cancel is not None else None,
                width=EDITOR_WIDTH,
                body_height=body_height,
            )
        else:
            dialog = ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=deletion_title(title) if deleting else title,
                content=form,
                actions=[cancel, submit],
            )
        show_dialog(self.page, dialog)
        return submit

    def _transaction_code(self, transaction: Transaction) -> ft.Text:
        return ft.Text(
            self.tr("transaction_code", identifier=transaction.id),
            selectable=True,
            italic=True,
            size=12,
        )

    def _opening_details(self, transaction: Transaction) -> ft.ExpansionTile:
        return ft.ExpansionTile(
            title=self.tr("details"),
            controls=[
                self._transaction_code(transaction),
                ft.Text(f"{self.tr('date')}: {format_date(transaction.date, self.language)}"),
                ft.Text(
                    format_timestamp(transaction.timestamp, self.language, self._effective_zone())
                ),
            ],
            maintain_state=True,
            expanded_cross_axis_alignment=ft.CrossAxisAlignment.START,
        )

    @staticmethod
    def _opening_balance_for_edit(
        journal: Journal, transaction: Transaction
    ) -> tuple[Account, Decimal]:
        accounts = [
            account
            for account in journal.ledger.accounts
            if any(posting.account == account.id for posting in transaction.postings)
        ]
        if len(accounts) != 1:
            raise LedgerError("crud_opening_complex")
        account = accounts[0]
        return account, journal.opening_balance(account.id)

    def _can_edit_opening(self, journal: Journal, transaction: Transaction) -> bool:
        try:
            self._opening_balance_for_edit(journal, transaction)
        except LedgerError as exc:
            if str(exc) != "crud_opening_complex":
                raise
            return False
        return True

    def _edit_opening_balance(self, journal: Journal, transaction: Transaction) -> None:
        account, balance = self._opening_balance_for_edit(journal, transaction)
        held = next(p.currency for p in transaction.postings if p.account == account.id)
        amount = ft.TextField(
            label=self.tr("transfer_owed" if account.liability else "amount"),
            value=str(balance),
        )
        opening_date = DateTimeFields(
            self.language,
            self._effective_zone(),
            transaction.date,
            device_zone=self._picker_zone(),
            compact=True,
            show_accounting_date=True,
        )
        opening_date.occurred.label = self.tr("opening_balance_date")
        source = journal.source

        async def save() -> str | None:
            return await journal.edit_account(
                account.id,
                account.name,
                amount.value or "0",
                account.active,
                source,
                opening_date=date.fromisoformat(opening_date.values()[0]),
            )

        self._edit_dialog(
            self.tr("kind_opening"),
            [
                self._entity_label(
                    account.id,
                    ft.Text(f"{self._entity_display_name(account.id, account.name)} ({held})"),
                ),
                FieldSurface(amount),
                opening_date,
                ft.Text(self.tr("crud_opening_help"), size=12),
                self._opening_details(transaction),
            ],
            journal,
            save,
            stretch=True,
        )

    def _equity_label(self, account: str, padding: bool) -> str:
        """What an equity account that is no account of the journal reads as."""
        if padding and account == ADJUSTMENTS:
            return self.tr("kind_adjustment")
        if padding and account == EQUITY:
            return self.tr("kind_opening")
        return self.tr("kind_external")

    def _display_names(self, journal: Journal) -> dict[str, str]:
        names = {
            account.id: self._entity_display_name(account.id, account.name)
            for account in journal.ledger.accounts
        }
        names.update(
            {
                category.id: self._entity_display_name(category.id, category.name)
                for category in journal.ledger.categories
            }
        )
        names.update(equity_names(journal.ledger))
        return names

    def _posting_details(self, posting: Posting, names: dict[str, str]) -> str:
        account = self._entity_display_name(posting.account, names.get(posting.account, ""))
        description = f"{account}: {format_amount(posting.amount, self.language, posting.currency)}"
        if posting.unit_price is not None and posting.price_currency is not None:
            price = format_amount(posting.unit_price, self.language, posting.price_currency)
            description += f" @ {price}"
        elif posting.total_price is not None and posting.price_currency is not None:
            price = format_amount(posting.total_price, self.language, posting.price_currency)
            description += f" @@ {price}"
        return description

    def _padding_details(self, journal: Journal, transaction: Transaction) -> None:
        """Explain an amount a `pad` calculates: it is not in the file and cannot be changed."""
        padding = transaction.padding
        assert padding is not None, "a padding transaction says where it comes from"
        names = {
            EQUITY: self.tr("kind_opening"),
            ADJUSTMENTS: self.tr("kind_adjustment"),
            **self._display_names(journal),
        }
        account = transaction.postings[0]
        show_dialog(
            self.page,
            ft.AlertDialog(
                title=self.tr("details"),
                scrollable=True,
                content=ft.Column(
                    [
                        ft.Text(
                            self.tr(
                                "padding_details",
                                pad_line=padding.pad_line,
                                account=names.get(account.account, account.account),
                                amount=format_amount(
                                    padding.expected, self.language, account.currency
                                ),
                                date=format_date(padding.balance_date, self.language),
                                balance_line=padding.balance_line,
                            ),
                            selectable=True,
                        ),
                        ft.Text(
                            f"{self.tr('date')}: {format_date(transaction.date, self.language)}"
                        ),
                        *[
                            self._entity_label(
                                posting.account, ft.Text(self._posting_details(posting, names))
                            )
                            for posting in transaction.postings
                        ],
                    ],
                    tight=True,
                ),
                actions=[ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)],
            ),
        )

    def _edit_transaction(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            identifier = str(event.control.data)
            try:
                transaction = journal.transaction_for_edit(identifier)
            except LedgerError as exc:
                if str(exc) != "crud_transaction_readonly":
                    raise
                transaction = next(
                    (t for t in journal.ledger.transactions if t.id == identifier), None
                )
                if transaction is None:
                    raise LedgerError("crud_missing") from exc
                if transaction.kind == "opening":
                    try:
                        self._edit_opening_balance(journal, transaction)
                    except LedgerError as opening_error:
                        if str(opening_error) != "crud_opening_complex":
                            raise
                    else:
                        return
                if transaction.kind == "padding":
                    self._padding_details(journal, transaction)
                    return
                names = self._display_names(journal)
                details = transaction

                async def edit_as_text(event: ft.Event[ft.TextButton]) -> None:
                    self.page.pop_dialog()
                    await self._action(lambda: self._open_transaction_source(journal, details))

                show_dialog(
                    self.page,
                    ft.AlertDialog(
                        title=self.tr("details"),
                        scrollable=True,
                        content=ft.Column(
                            [
                                ft.Text(
                                    self.tr(
                                        "crud_opening_complex"
                                        if transaction.kind == "opening"
                                        else "crud_transaction_readonly"
                                    )
                                ),
                                *(
                                    [self._opening_details(transaction)]
                                    if transaction.kind == "opening"
                                    else [
                                        self._transaction_code(transaction),
                                        ft.Text(
                                            format_timestamp(
                                                transaction.timestamp,
                                                self.language,
                                                self._effective_zone(),
                                            )
                                        ),
                                    ]
                                ),
                                ft.Text(
                                    self.tr("kind_opening")
                                    if transaction.kind == "opening"
                                    else transaction.narration,
                                    size=17,
                                ),
                                ft.ExpansionTile(
                                    title=self.tr("payee"),
                                    controls=[ft.Text(transaction.payee, selectable=True)],
                                    maintain_state=True,
                                ),
                                *[
                                    self._entity_label(
                                        posting.account,
                                        ft.Text(self._posting_details(posting, names)),
                                    )
                                    for posting in transaction.postings
                                ],
                            ],
                            tight=True,
                        ),
                        actions=[
                            ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss),
                            *(
                                [ft.TextButton(self.tr("source_edit"), on_click=edit_as_text)]
                                if self.show_codes
                                and transaction.kind != "padding"
                                and transaction.id.startswith("source-")
                                else []
                            ),
                        ],
                    ),
                )
                return
            self._transaction_dialog(journal, transaction)
        except Exception as exc:
            self._error(exc, notify=True)

    def _destination_field(
        self, journal: Journal, initial: str | None = None
    ) -> ft.Dropdown | None:
        """Where new transactions go, for a journal of several files; else None.

        It starts on the file chosen last on this device, before any choice on the file with the
        newest transaction.
        """
        if not journal.files.multiple:
            return None
        names = journal.files.names
        ref = self.journal_ref
        entry = self.journals.find(ref) if ref is not None else None
        chosen = next(
            name
            for name in (initial, entry.destination if entry else None, journal.newest_file())
            if name in names
        )
        return ft.Dropdown(
            key=TRANSACTION_FILE_KEY,
            data="target_file",
            expand=True,
            label=self.tr("save_to_file"),
            value=chosen,
            options=[ft.DropdownOption(key=name, text=name) for name in names],
        )

    async def _remember_destination(self, name: str | None) -> None:
        """Keep the file new transactions went to; a failure never undoes the save."""
        ref = self.journal_ref
        if name is None or ref is None:
            return
        journals = self.journals.with_destination(ref, name)
        if journals == self.journals:
            return
        if self.preferences is None:
            self.journals = journals
            return
        try:
            if not await self._store_journals(journals):
                logger.warning("The chosen journal file was not remembered")
        except PreferencesError as exc:
            logger.warning("The chosen journal file was not remembered (%s)", type(exc).__name__)

    def _entry_file(self, journal: Journal, identifier: str) -> ft.Text | None:
        """Says which file of a journal of several an existing entry is in, and stays in."""
        name = journal.file_of(identifier)
        if name is None:
            return None
        return ft.Text(self.tr("entry_file", file=name), size=12, selectable=True)

    def _paste_view(self, journal: Journal) -> TransactionSourceView:
        """The field of the new-transaction editor that takes transactions written as Beancount."""
        return TransactionSourceView(
            translate=self.tr,
            localize_error=lambda exc: localized_error(self.language, exc),
            update=lambda: self.page.update(),
            check=journal.check_pasted_text,
            paste=self._paste_from_clipboard,
            line_key="paste_error_line",
            help_text=self.tr("paste_help"),
        )

    def _source_view(self, journal: Journal) -> TransactionSourceView:
        return TransactionSourceView(
            translate=self.tr,
            localize_error=lambda exc: localized_error(self.language, exc),
            update=lambda: self.page.update(),
            check=journal.check_transaction_text,
            copy=self._copy_to_clipboard,
        )

    def _view_switch(self, *, form_available: bool) -> ft.SegmentedButton:
        """The Form | Beancount choice at the top of a transaction editor."""
        return ft.SegmentedButton(
            key=TRANSACTION_VIEW_SWITCH_KEY,
            segments=[
                ft.Segment(
                    value="form", label=self.tr("source_view_form"), disabled=not form_available
                ),
                ft.Segment(value="source", label=self.tr("source_view_beancount")),
            ],
            selected={"form" if form_available else "source"},
            show_selected_icon=False,
        )

    async def _open_transaction_source(self, journal: Journal, transaction: Transaction) -> None:
        """Edit a transaction the form cannot open as Beancount text only."""
        shown = await journal.transaction_source(transaction.id)
        source = journal.source
        view = self._source_view(journal)
        view.set_text(shown.text)
        view.visible = True

        async def save() -> str | None:
            if normalized_text(view.text) == shown.text:
                raise NothingToSave
            return await journal.save_transaction_text(shown.identifier, view.text, source)

        def refused(error: LedgerError) -> bool:
            if not isinstance(error, TransactionTextRefused):
                return False
            view.show_refusal(error)
            self.page.update()
            return True

        entry_file = self._entry_file(journal, transaction.id)
        self._edit_dialog(
            self.tr("crud_edit"),
            [
                ft.Card(content=self._view_switch(form_available=False)),
                ft.Text(self.tr("source_form_unavailable"), size=12),
                view,
                *([entry_file] if entry_file is not None else []),
            ],
            journal,
            save,
            stretch=True,
            body_height=TRANSACTION_BODY_HEIGHT,
            on_refused=refused,
        )

    def _delete_transaction(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            transaction = journal.transaction_for_edit(str(event.control.data))
            source = journal.source

            async def remove() -> str | None:
                return await journal.delete_transaction(transaction.id, source)

            self._edit_dialog(
                self.tr("crud_confirm"),
                [ft.Text(self.tr("crud_confirm_body")), self._transaction_code(transaction)],
                journal,
                remove,
                deleting=True,
            )
        except Exception as exc:
            self._error(exc, notify=True)

    def _new_transaction(
        self,
        event: ft.Event[ft.FloatingActionButton] | ft.Event[ft.Button] | ft.Event[ft.Container],
    ) -> None:
        try:
            self._transaction_dialog(self._require_journal())
        except Exception as exc:
            self._error(exc, notify=True)

    def _quick_category_dialog(
        self,
        journal: Journal,
        source: str,
        when: DateTimeFields | None,
        *,
        roots: tuple[str, *tuple[str, ...]],
        on_created: Callable[[str, str], None],
        fee_branches: tuple[str, ...] | None = None,
        parent: str | None = None,
        editor: bool = False,
    ) -> None:
        """The short category form. With `editor` it is a main editor of the screen under it."""
        icon_store = self.icons
        icon = IconDraft(
            self.page,
            self.language,
            icon_store.assets.values() if icon_store is not None else (),
            ai_settings=self.ai_settings,
            reference_icons=self._reference_icons(journal),
            reveal_duration=lambda: self.reveal_duration,
            target=lambda: IconTarget(
                category_name.value or "", category_path.value or "", category=True, draft=True
            ),
        )
        icon_heads = dict(icon_store.heads) if icon_store is not None else {}
        try:
            category_opened_default = (
                self._today() if when is None else date.fromisoformat(when.values()[0])
            )
        except LedgerError:
            category_opened_default = self._today()
        if not EPOCH <= category_opened_default <= self._today():
            category_opened_default = self._today()
        category_opened = DateTimeFields(
            self.language,
            self._effective_zone(),
            category_opened_default,
            device_zone=self._picker_zone(),
            compact=True,
            show_accounting_date=True,
        )
        category_opened.occurred.label = self.tr("category_available_date")
        root_labels = {"Expenses": self.tr("kind_expense"), "Income": self.tr("kind_income")}
        category_root = ft.Dropdown(
            data="quick_category_root",
            label=self.tr("incoming_type"),
            expand=True,
            value=roots[0],
            options=[ft.DropdownOption(key=root, text=root_labels[root]) for root in roots],
        )
        category_path = ft.TextField(
            data="quick_category_path",
            label=self.tr("category_path"),
            hint_text=self.tr("category_path_hint"),
        )
        category_name = ft.TextField(
            key=QUICK_CATEGORY_NAME_KEY,
            data="quick_category_name",
            label=self.tr("category_name"),
            keyboard_type=ft.KeyboardType.NAME,
            # Typing a code first would stop the automatic code.
            autofocus=True,
        )
        category_parent = ft.Dropdown(
            data="quick_category_parent",
            label=self.tr("code_suggestion_parent"),
            value=parent or "",
            expand=True,
        )
        category_status = ft.Text(size=12, color=ft.Colors.OUTLINE)
        category_alternatives = ft.Dropdown(
            label=self.tr("code_suggestion_alternatives"),
            expand=True,
            visible=False,
        )
        regenerate = ft.TextButton(self.tr("code_suggestion_regenerate"), disabled=True)
        code_manual = False
        today = journal.today()
        inactive = tuple(
            item.id
            for item in journal.ledger.categories
            if not item.active or item.closed_by(today)
        )

        def eligible(identifier: str) -> bool:
            return fee_branches is None or (
                fee_category_in_branches(identifier, fee_branches)
                and not fee_category_in_branches(identifier, inactive)
            )

        def update_suggestion(*, regenerate_code: bool = False) -> None:
            nonlocal code_manual
            if regenerate_code:
                code_manual = False
            regenerate.disabled = not (code_manual and (category_name.value or "").strip())
            root = category_root.value or roots[0]
            parent_options = self._category_parent_options(
                tuple(item for item in journal.ledger.categories if eligible(item.id)),
                root,
                today,
            )
            category_parent.options = parent_options
            if category_parent.value not in {item.key for item in parent_options}:
                category_parent.value = ""
            if not (category_name.value or "").strip():
                if not code_manual:
                    category_path.value = ""
                category_status.value = ""
                category_status.visible = False
                category_alternatives.options = []
                category_alternatives.visible = False
                return
            existing_ids = self._existing_identifiers(journal)
            suggestion_parent = category_parent.value or None
            if suggestion_parent is None and fee_branches and root not in fee_branches:
                # Journal creation also declares missing ancestors of an eligible path.
                suggestion_parent = fee_branches[0]
                if suggestion_parent not in existing_ids:
                    existing_ids = (*existing_ids, suggestion_parent)
            suggestions = suggest_category_code(
                category_name.value or "",
                root,
                existing_ids,
                parent=suggestion_parent,
            )
            if not code_manual:
                category_path.value = suggestions.recommended.code
            current = (category_path.value or "").strip()
            candidate = (
                validate_category_code(
                    current,
                    root,
                    existing_ids,
                    parent=category_parent.value or None,
                )
                if current
                else None
            )
            self._show_code_candidate(
                category_status,
                candidate,
                manually_edited=code_manual,
            )
            if candidate and candidate.valid and not eligible(candidate.code):
                category_status.value = self.tr("fee_category_branch_required")
            category_alternatives.options = [
                ft.DropdownOption(key=item.code, text=item.code)
                for item in suggestions.alternatives
            ]
            category_alternatives.value = None
            category_alternatives.visible = bool(suggestions.alternatives)

        def name_changed(event: ft.Event[ft.TextField]) -> None:
            update_suggestion()
            self.page.update()

        def path_changed(event: ft.Event[ft.TextField]) -> None:
            nonlocal code_manual
            code_manual = True
            update_suggestion()
            self.page.update()

        def parent_changed(event: ft.Event[ft.Dropdown]) -> None:
            update_suggestion()
            category_parent.leading_icon = self._entity_dropdown_icon(category_parent.value or "")
            self.page.update()

        def alternative_selected(event: ft.Event[ft.Dropdown]) -> None:
            nonlocal code_manual
            selected = event.control.value
            if selected is None:
                return
            category_path.value = selected
            code_manual = True
            update_suggestion()
            self.page.update()

        def regenerate_code(event: ft.Event[ft.TextButton]) -> None:
            update_suggestion(regenerate_code=True)
            self.page.update()

        def root_changed(event: ft.Event[ft.Dropdown]) -> None:
            category_parent.value = ""
            parent_changed(event)

        category_root.on_select = root_changed
        category_name.on_change = name_changed
        category_path.on_change = path_changed
        category_parent.on_select = parent_changed
        category_alternatives.on_select = alternative_selected
        regenerate.on_click = regenerate_code
        cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)
        create = ft.TextButton(self.tr("create_category"))

        async def run_create() -> None:
            async def save() -> None:
                if self.journal is not journal or journal.source != source:
                    raise ConflictError("crud_stale")
                root = category_root.value or roots[0]
                code = validate_category_code(
                    category_path.value or "",
                    root,
                    self._existing_identifiers(journal),
                    parent=category_parent.value or None,
                )
                if code.collision:
                    raise LedgerError("crud_code_collision")
                if not code.valid:
                    raise LedgerError("crud_code_invalid")
                if not eligible(code.code):
                    raise LedgerError("fee_category_branch_required")
                backup = await journal.create_category(
                    code.code,
                    category_name.value or "",
                    root=root,
                    opened=date.fromisoformat(category_opened.values()[0]),
                )
                identifier = code.code
                updated_source = journal.source
                self.page.pop_dialog()
                self._saved(backup)
                try:
                    await self._assign_created_icon(
                        journal, icon_store, icon, identifier, icon_heads.get(identifier, ())
                    )
                finally:
                    on_created(identifier, updated_source)

            async def action() -> None:
                try:
                    await save()
                except LedgerError as exc:
                    # A screen keeps no error of a form over it; a transaction or budget does.
                    if not editor or not journal.ready or not journal.storage.loaded:
                        raise
                    self._error(exc, notify=True, dialog_validation=True)

            create.disabled = cancel.disabled = True
            icon.disabled = True
            try:
                await self._action(action)
            finally:
                create.disabled = cancel.disabled = False
                icon.disabled = False
                self.page.update()

        async def save_category(event: ft.Event[ft.TextButton]) -> None:
            await run_create()

        async def name_submitted(event: ft.Event[ft.TextField]) -> None:
            # A second Done while the first one saves must not add the category again.
            if not create.disabled:
                await run_create()

        create.on_click = save_category
        # The keyboard's Done. On desktop `show_dialog` already saves on Enter.
        if self.page.platform in {ft.PagePlatform.ANDROID, ft.PagePlatform.IOS}:
            category_name.on_submit = name_submitted
        update_suggestion()
        category_parent.leading_icon = self._entity_dropdown_icon(category_parent.value or "")
        form = ft.Column(
            [
                ft.Row([FieldSurface(category_root)])
                if len(roots) > 1
                else ft.Text(root_labels[roots[0]]),
                *(
                    [ft.Text(self.tr("fee_category_branch_required"))]
                    if fee_branches and "Expenses" not in fee_branches
                    else []
                ),
                ft.Row([FieldSurface(self._category_menu_anchor(category_parent))]),
                FieldSurface(category_name),
                icon,
                FieldSurface(category_path),
                category_opened,
                category_status,
                regenerate,
                ft.Row([FieldSurface(category_alternatives)]),
            ],
            tight=True,
            spacing=12,
            width=EDITOR_WIDTH,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        show_dialog(
            self.page,
            EditorDialog(
                self.tr("category_form_title"),
                form,
                [cancel, create],
                compact=lambda: self.screen_class == ScreenClass.COMPACT,
                width=EDITOR_WIDTH,
            )
            if editor
            else ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self.tr("category_form_title"),
                content=form,
                actions=[cancel, create],
            ),
        )

    def _batch_dialog(
        self,
        journal: Journal,
        source: str,
        kind: Literal["expense", "income"],
        account_id: str | None,
        category_id: str | None,
        amount_value: str,
        description_value: str,
        payee_value: str,
        original_when: DateTimeFields,
        *,
        target: str | None = None,
    ) -> None:
        """Add several transactions at once; `target` is the file the form had chosen."""
        today = journal.today()
        target_file = self._destination_field(journal, target)
        # Rows of one currency each: an account of several would need a choice per row.
        accounts = [
            item
            for item in journal.ledger.accounts
            if item.usable(today) and item.single_currency is not None
        ]
        currencies = {item.id: item.single_currency or "" for item in accounts}
        categories = [
            (item.id, item.name)
            for item in sorted(journal.ledger.categories, key=lambda item: item.id.split(":"))
            if journal.ledger.category_usable(item.id, today)
            and item.id.startswith(("Expenses:", "Income:"))
        ]
        shared_kind = ft.Dropdown(
            data="batch_kind",
            expand=True,
            label=self.tr("incoming_type"),
            value=kind,
            options=[
                ft.DropdownOption(key=value, text=self.tr(f"kind_{value}"))
                for value in ("expense", "income")
            ],
        )
        shared_account = ft.Dropdown(
            data="batch_account",
            expand=True,
            label=self.tr("primary_account"),
            value=account_id,
            options=self._account_options(accounts),
        )

        def category_options(selected: str | None) -> list[ft.DropdownOption]:
            root = "Income:" if shared_kind.value == "income" else "Expenses:"
            available = [
                (identifier, name)
                for identifier, name in categories
                if identifier.startswith(root) or identifier == selected
            ]
            return self._category_option_lines(self._category_form_options(available))

        shared_category = ft.Dropdown(
            data="batch_category",
            expand=True,
            label=self.tr("expense_category"),
            value=category_id,
            options=category_options(category_id),
        )
        shared_payee = ft.TextField(
            data="batch_payee",
            label=self.tr("payee"),
            value=payee_value,
            keyboard_type=ft.KeyboardType.NAME,
        )
        row_column = ft.Column(spacing=16, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        summary = ft.Text(data="batch_summary", text_align=ft.TextAlign.CENTER)
        submit_label = ft.Text(text_align=ft.TextAlign.CENTER)
        reconciliation = ft.Text(data="batch_reconciliation", visible=False)
        rows: list[BatchRow] = []
        register_inputs: Callable[[ft.Control], None] | None = None
        saving = False

        def remember_registration(register: Callable[[ft.Control], None]) -> None:
            nonlocal register_inputs
            register_inputs = register

        def update_summary() -> None:
            submit_label.value = self.tr("batch_save", count=len(rows))
            totals: dict[str, Decimal] = {}
            for row in rows:
                currency = currencies.get(row.account.value or shared_account.value or "")
                try:
                    value = money(row.amount.value or "")
                    if not currency or value <= 0:
                        raise LedgerError("crud_amount_invalid")
                except LedgerError:
                    summary.value = self.tr("batch_totals", count=len(rows), totals="—")
                    return
                with localcontext() as context:
                    context.prec = 50
                    totals[currency] = totals.get(currency, Decimal(0)) + value
            text = " · ".join(
                format_amount(value, self.language, currency)
                for currency, value in sorted(totals.items())
            )
            summary.value = self.tr("batch_totals", count=len(rows), totals=text or "—")

        def update_labels() -> None:
            category_label = self.tr(
                "income_category" if shared_kind.value == "income" else "expense_category"
            )
            shared_category.label = category_label
            shared_payee.label = self.tr(
                "incoming_sender" if shared_kind.value == "income" else "payee"
            )
            for row in rows:
                row.category.label = category_label
                overridden = bool(
                    row.account.value or row.category.value or row.override_payee.value
                )
                row.details_button.content = self.tr("batch_row_details") + (
                    f" · {self.tr('batch_overridden')}" if overridden else ""
                )

        def changed(event: ft.Event) -> None:
            update_labels()
            update_summary()
            self.page.update()

        def kind_changed(event: ft.Event[ft.Dropdown]) -> None:
            shared_category.options = category_options(shared_category.value)
            for row in rows:
                row.category.options = [
                    ft.DropdownOption(key="", text=self.tr("batch_use_shared")),
                    *category_options(row.category.value),
                ]
            changed(event)

        shared_kind.on_select = kind_changed
        shared_account.on_select = shared_category.on_select = changed
        shared_payee.on_change = changed

        def make_row(
            *,
            previous_date: str | None = None,
            first: bool = False,
        ) -> BatchRow:
            when = DateTimeFields(
                self.language,
                self._effective_zone(),
                device_zone=self._picker_zone(),
                compact=True,
            )
            if first:
                when.occurred.value = original_when.occurred.value
                when.clock.value = original_when.clock.value
                when.original_occurred = original_when.original_occurred
                when.original_timestamp = original_when.original_timestamp
                when.original_fields = original_when.original_fields
            elif previous_date is not None:
                when.occurred.value = previous_date
            row_amount = ft.TextField(
                data="batch_row_amount",
                label=self.tr("amount"),
                value=amount_value if first else "",
                autofocus=first,
                on_change=changed,
            )
            description = ft.TextField(
                data="batch_row_description",
                label=self.tr("crud_description_label"),
                value=description_value,
                on_change=changed,
            )
            account = ft.Dropdown(
                data="batch_row_account",
                expand=True,
                label=self.tr("primary_account"),
                value="",
                options=[
                    ft.DropdownOption(key="", text=self.tr("batch_use_shared")),
                    *self._account_options(accounts),
                ],
                on_select=changed,
            )
            category = ft.Dropdown(
                data="batch_row_category",
                expand=True,
                label=self.tr("expense_category"),
                value="",
                options=[
                    ft.DropdownOption(key="", text=self.tr("batch_use_shared")),
                    *category_options(None),
                ],
                on_select=changed,
            )
            payee = ft.TextField(data="batch_row_payee", label=self.tr("payee"), visible=False)
            override_payee = ft.Checkbox(
                data="batch_override_payee", label=self.tr("batch_override_payee")
            )

            def payee_changed(event: ft.Event[ft.Checkbox]) -> None:
                payee.visible = bool(override_payee.value)
                changed(event)

            override_payee.on_change = payee_changed
            payee.on_change = changed
            details = ft.Column(
                [
                    ft.Row([FieldSurface(account)]),
                    ft.Row([FieldSurface(self._category_menu_anchor(category))]),
                    override_payee,
                    FieldSurface(payee),
                    when.time_controls,
                ],
                data="batch_row_details_body",
                key=ft.ScrollKey(f"batch-row-details-body:{row_amount._i}"),
                visible=False,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
            title = ft.Text(weight=ft.FontWeight.BOLD, expand=True)
            error = ft.Text(data="batch_row_error", color=ft.Colors.ERROR, visible=False)
            container = ft.Column(
                data="batch_row",
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                spacing=8,
            )
            details_button = ft.TextButton(
                self.tr("batch_row_details"),
                icon=ft.Icons.TUNE,
                data="batch_row_details",
                expand=True,
                key=ft.ScrollKey(f"batch-row-details:{row_amount._i}"),
            )
            add_button = ft.TextButton(
                self.tr("batch_add_row"),
                icon=ft.Icons.ADD,
                data="batch_add_row",
                on_click=add_row,
            )
            remove_button = ft.IconButton(
                icon=ft.Icons.DELETE_OUTLINE,
                tooltip=self.tr("batch_remove_row"),
            )
            row = BatchRow(
                when,
                row_amount,
                description,
                account,
                category,
                override_payee,
                payee,
                title,
                details_button,
                remove_button,
                details,
                error,
                container,
            )

            async def scroll_to_details(
                event: ft.LayoutSizeChangeEvent[ft.LayoutControl],
            ) -> None:
                if event.control is not details or not details.visible:
                    return
                details.on_size_change = None
                try:
                    # The client must lay out the revealed options before
                    # scroll_to can resolve the target key.
                    await form.scroll_to(scroll_key=details.key, duration=self.reveal_duration)
                except Exception as exc:
                    self._error(exc, notify=True)
                self.page.update()

            def toggle_details(event: ft.Event[ft.TextButton]) -> None:
                details.visible = not details.visible
                # Subscribe only while revealing: the client reports the new
                # size once the options have been laid out.
                details.on_size_change = scroll_to_details if details.visible else None
                self.page.update()

            details_button.on_click = toggle_details

            def remove(event: ft.Event[ft.IconButton]) -> None:
                if len(rows) == 1:
                    return
                rows.remove(row)
                row_column.controls.remove(container)
                refresh_rows()
                self.page.update()

            remove_button.on_click = remove
            container.controls = [
                ft.Row([title, remove_button]),
                when,
                FieldSurface(row_amount),
                FieldSurface(description),
                ft.Row([details_button, add_button], spacing=0),
                details,
                error,
            ]
            return row

        def refresh_rows() -> None:
            for index, row in enumerate(rows, start=1):
                row.title.value = self.tr("batch_row", number=index)
                row.remove_button.disabled = len(rows) == 1
            update_labels()
            update_summary()

        async def add_row(event: ft.Event[ft.TextButton]) -> None:
            row = make_row(previous_date=rows[-1].when.occurred.value)
            rows.append(row)
            row_column.controls.append(row.container)
            if register_inputs is not None:
                register_inputs(row.container)
            refresh_rows()
            self.page.update()
            await row.amount.focus()
            await form.scroll_to(scroll_key=row.details_button.key, duration=self.reveal_duration)

        cancel = ft.TextButton(self.tr("crud_cancel"))
        submit = ft.TextButton(
            content=ft.Column(
                [submit_label, ft.Container(summary, width=200, alignment=ft.Alignment.CENTER)],
                spacing=0,
                tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            )
        )
        reload_batch = ft.TextButton(self.tr("batch_reload"), data="batch_reload", visible=False)
        first_row = make_row(first=True)
        rows.append(first_row)
        row_column.controls.append(first_row.container)
        form = ft.Column(
            [
                ft.Text(self.tr("batch_shared"), weight=ft.FontWeight.BOLD),
                ft.Row([FieldSurface(shared_kind)]),
                ft.Row([FieldSurface(shared_account)]),
                ft.Row([FieldSurface(self._category_menu_anchor(shared_category))]),
                *([ft.Row([FieldSurface(target_file)])] if target_file is not None else []),
                ft.ExpansionTile(
                    data="batch_advanced",
                    title=self.tr("transaction_advanced"),
                    controls=[FieldSurface(shared_payee)],
                    controls_padding=ft.Padding.only(top=8),
                    maintain_state=True,
                    expanded_cross_axis_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
                row_column,
                reconciliation,
                reload_batch,
            ],
            spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

        def snapshot() -> tuple[object, ...]:
            return (
                shared_kind.value,
                shared_account.value,
                shared_category.value,
                shared_payee.value,
                target_file.value if target_file is not None else None,
                *(
                    (
                        row.when.occurred.value,
                        row.when.clock.value,
                        row.amount.value,
                        row.description.value,
                        row.account.value,
                        row.category.value,
                        row.override_payee.value,
                        row.payee.value,
                    )
                    for row in rows
                ),
            )

        initial = snapshot()
        initial_has_input = bool(
            amount_value
            or description_value
            or payee_value
            or category_id
            or account_id != self.default_account_id
            or kind != "expense"
            or not original_when.pristine
        )

        def cancel_batch() -> None:
            if saving:
                return
            if snapshot() == initial and not initial_has_input:
                self.page.pop_dialog()
                return

            def discard(event: ft.Event[ft.TextButton]) -> None:
                self.page.pop_dialog()
                self.page.pop_dialog()

            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    title=self.tr("batch_discard_title"),
                    content=ft.Text(self.tr("batch_discard_body")),
                    actions=[
                        ft.TextButton(self.tr("keep_editing"), on_click=self._dismiss),
                        ft.TextButton(self.tr("batch_discard"), on_click=discard),
                    ],
                ),
            )

        cancel.on_click = lambda _: cancel_batch()

        async def reconcile(event: ft.Event[ft.TextButton]) -> None:
            nonlocal saving
            if saving:
                return
            saving = True
            reload_batch.disabled = cancel.disabled = form.disabled = True
            self.page.update()

            async def reload() -> None:
                if self.journal is not journal:
                    raise ConflictError("crud_stale")
                await journal.load()
                unchanged = journal.source == source
                reconciliation.value = self.tr(
                    "batch_reload_unchanged" if unchanged else "batch_reload_changed"
                )
                reconciliation.visible = True
                submit.disabled = not unchanged
                reload_batch.visible = not unchanged

            try:
                await self._action(reload)
            finally:
                saving = False
                reload_batch.disabled = cancel.disabled = form.disabled = False
                self.page.update()

        reload_batch.on_click = reconcile

        async def commit(event: ft.Event[ft.TextButton]) -> None:
            nonlocal saving
            if saving or submit.disabled:
                return
            saving = True
            submit.disabled = cancel.disabled = form.disabled = True
            for row in rows:
                row.error.visible = False
            self.page.update()

            async def save() -> None:
                if self.journal is not journal:
                    raise ConflictError("crud_stale")
                entries: list[OrdinaryTransactionDraft] = []
                entry_rows: list[int] = []
                invalid_fields: dict[int, ft.TextField] = {}
                if shared_kind.value not in {"expense", "income"}:
                    raise LedgerError("crud_transaction_readonly")
                current_kind: Literal["expense", "income"] = (
                    "income" if shared_kind.value == "income" else "expense"
                )
                for index, row in enumerate(rows):
                    try:
                        occurred, timestamp = row.when.values()
                    except LedgerError as exc:
                        row.error.value = localized_error(self.language, exc)
                        row.error.visible = True
                        if str(exc).startswith("crud_time"):
                            row.details.visible = True
                            invalid_fields[index] = row.when.clock
                        else:
                            invalid_fields[index] = row.when.occurred
                        continue
                    entry_rows.append(index)
                    entries.append(
                        OrdinaryTransactionDraft(
                            kind=current_kind,
                            account=row.account.value or shared_account.value or "",
                            category=row.category.value or shared_category.value or "",
                            amount=row.amount.value or "",
                            occurred=occurred,
                            timestamp=timestamp,
                            payee=(
                                row.payee.value or ""
                                if row.override_payee.value
                                else shared_payee.value or ""
                            ),
                            description=row.description.value or "",
                        )
                    )
                if invalid_fields:
                    if entries:
                        try:
                            journal.validate_ordinary_batch(entries)
                        except OrdinaryBatchValidationError as exc:
                            for error in exc.errors:
                                index = entry_rows[error.row - 1]
                                row = rows[index]
                                row.error.value = localized_error(self.language, error.message)
                                row.error.visible = True
                                invalid_fields[index] = row.amount
                    form.disabled = False
                    self.page.update()
                    await invalid_fields[min(invalid_fields)].focus()
                    return
                try:
                    into = target_file.value if target_file is not None else None
                    backup = await journal.save_ordinary_batch(entries, source, into=into)
                except OrdinaryBatchValidationError as exc:
                    for error in exc.errors:
                        row = rows[error.row - 1]
                        row.error.value = localized_error(self.language, error.message)
                        row.error.visible = True
                    form.disabled = False
                    self.page.update()
                    await rows[exc.errors[0].row - 1].amount.focus()
                    return
                self.page.pop_dialog()
                self._saved(backup)
                await self._remember_destination(into)

            try:
                await self._action(save)
            finally:
                saving = False
                submit.disabled = (
                    self.journal is not journal
                    or not journal.ready
                    or not journal.storage.loaded
                    or journal.source != source
                )
                if submit.disabled:
                    reconciliation.value = self.tr("batch_reload_required")
                    reconciliation.visible = True
                    reload_batch.visible = True
                cancel.disabled = form.disabled = False
                self.page.update()

        submit.on_click = commit
        refresh_rows()
        dialog = EditorDialog(
            self.tr("batch_title"),
            form,
            [cancel, submit],
            compact=lambda: self.screen_class == ScreenClass.COMPACT,
            expand_body=lambda: len(rows) > 3,
            cancel_on_back=cancel_batch,
            width=EDITOR_WIDTH,
        )
        self.page.pop_dialog()
        show_dialog(self.page, dialog, register_dynamic_inputs=remember_registration)

    def _transaction_dialog(
        self,
        journal: Journal,
        transaction: Transaction | None = None,
        *,
        review: NotificationReview | None = None,
        after_review: Callable[[], Awaitable[None]] | None = None,
        base: TransactionDraft | None = None,
    ) -> None:
        """The form for a new or an existing transaction.

        `base` is a transaction's text as edited in the Beancount view: the form then shows that
        transaction (`transaction` is left out) and saves what the form changes on top of that
        text.
        """
        if review is not None and transaction is not None:
            raise ValueError("A notification review must create a new transaction.")
        if base is not None:
            if transaction is not None or review is not None:
                raise ValueError("A text draft is the transaction to edit.")
            if journal.source != base.base_source:
                raise ConflictError("crud_stale")
            transaction = base.transaction
        # The journal as the transaction being edited belongs to it.
        ledger = base.ledger if base is not None else journal.ledger
        initial: NotificationDraft | None = None
        if review is not None:
            initial = read_review_draft(review.item)
            identity = journal_identity(journal)
            if not review.snapshot:
                item = review.store.begin_review(
                    review.item.id,
                    review.item.review_snapshot,
                    journal_id=identity,
                )
                review.item = item
                review.snapshot = item.review_snapshot
                review.journal_id = identity
            elif review.journal_id != identity:
                raise NotificationJournalMismatch("Draft targets another journal.")
        source = journal.source
        dropdown_rows: list[ft.Row] = []

        def aligned_dropdown(
            control: ft.Dropdown | CategoryMenuAnchor, *actions: ft.Control
        ) -> ft.Row:
            row = ft.Row([FieldSurface(control), *actions])
            dropdown_rows.append(row)
            return row

        def dropdown_row_field(row: ft.Row) -> ft.Control:
            return field_of(row.controls[0])

        transfer = (
            ledger.transfer_details(transaction)
            if transaction and transaction.kind == "transfer"
            else None
        )
        # Fixed while the form is open: later settings changes must not reinterpret it.
        fee_rule = self.fee_preferences.rule()
        cashflow = (
            ledger.cashflow_details(transaction, fee_rule)
            if transaction and transaction.kind in {"expense", "income", "reimbursement"}
            else None
        )
        saved_fee = transfer or cashflow
        original_lines = tuple(line.account for line in cashflow.visible_lines) if cashflow else ()
        initial_fee_category = journal.ledger.default_fee_category or None
        fee_branches = self.fee_preferences.branches
        today = journal.today()
        inactive_categories = tuple(
            item.id
            for item in journal.ledger.categories
            if not item.active or item.closed_by(today)
        )
        creatable_fee_branches = tuple(
            branch
            for branch in fee_branches
            if not fee_category_in_branches(branch, inactive_categories)
        )
        retained_fee_category = saved_fee.fee_category if saved_fee and saved_fee.fee else None
        account_ids = {a.id for a in journal.ledger.accounts}
        original_asset = (
            transfer.source
            if transfer
            else cashflow.account
            if cashflow
            else next(p for p in transaction.postings if p.account in account_ids)
            if transaction
            else None
        )
        original_category = (
            cashflow.category.account
            if cashflow
            else next(p.account for p in transaction.postings if p.account not in account_ids)
            if transaction and not transfer
            else None
        )
        sign = ft.SegmentedButton(
            data="sign",
            width=132,
            segments=[
                ft.Segment(value="-", label="−"),
                ft.Segment(value="+", label="+"),
                ft.Segment(value="transfer", label="↔"),
            ],
            selected={
                "transfer"
                if transfer
                else "-"
                if not transaction or transaction.kind == "expense"
                else "+"
            },
            allow_empty_selection=review is not None,
            show_selected_icon=False,
            style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=8)),
            disabled=transaction is not None,
        )
        special = ft.Dropdown(
            data="special",
            expand=True,
            label=self.tr("special_receipt"),
            value=transaction.kind
            if transaction and transaction.kind in {"income", "reimbursement", "adjustment"}
            else "income",
            disabled=transaction is not None,
            options=[
                ft.DropdownOption(key=k, text=self.tr(f"kind_{k}"))
                for k in ("income", "reimbursement", "adjustment")
            ],
        )
        account = ft.Dropdown(
            data="account",
            expand=True,
            label=self.tr("primary_account"),
            value=original_asset.account
            if original_asset
            else self.default_account_id
            if transaction is None
            else None,
            options=self._account_options(
                [
                    account
                    for account in journal.ledger.accounts
                    if account.usable(today)
                    or (original_asset and original_asset.account == account.id)
                ]
            ),
        )
        if transaction is None and account.value not in {option.key for option in account.options}:
            account.value = None
        category = ft.Dropdown(
            data="category",
            expand=True,
            label=self.tr("expense_category"),
            value=original_category,
        )
        category_create = ft.IconButton(
            data="category_create",
            icon=ft.Icons.ADD,
            tooltip=self.tr("create_category"),
        )
        category_row = ft.Row(
            [FieldSurface(self._category_menu_anchor(category)), category_create], spacing=0
        )
        category_field = ft.Semantics(
            content=category_row, identifier=TRANSACTION_CATEGORY_IDENTIFIER
        )
        amount = ft.TextField(
            data="amount",
            key=TRANSACTION_AMOUNT_KEY,
            label=self.tr("amount"),
            value=str(abs(original_asset.amount)) if original_asset else "",
            autofocus=transaction is None,
        )
        sign_hint = ft.Text(data="sign_hint", size=12)
        destination = ft.Dropdown(
            data="second_account",
            expand=True,
            label=self.tr("second_account"),
            disabled=transaction is not None and transfer is None,
            value=transfer.target.account if transfer else None,
        )
        fee_enabled = ft.Checkbox(
            data="fee_enabled",
            label=self.tr("transfer_fee_enabled"),
            value=bool(saved_fee and saved_fee.fee),
        )
        fee = ft.TextField(
            data="fee",
            key=TRANSACTION_FEE_KEY,
            label=self.tr("transfer_fee"),
            value=str(saved_fee.fee) if saved_fee else "0",
        )
        fee_mode = ft.Dropdown(
            data="fee_mode",
            expand=True,
            label=self.tr("transfer_mode"),
            value=transfer.mode if transfer else "added",
            options=[
                ft.DropdownOption(key=k, text=self.tr(f"transfer_{k}"))
                for k in ("added", "deducted")
            ],
        )
        fee_category = ft.Dropdown(
            data="fee_category",
            on_select=self._entity_dropdown_selected,
            expand=True,
            label=self.tr("transfer_fee_category"),
            value=saved_fee.fee_category if saved_fee and saved_fee.fee else initial_fee_category,
            options=self._fee_category_options(
                journal, fee_branches, retained=retained_fee_category
            ),
        )
        fee_category_create = ft.IconButton(
            data="fee_category_create",
            icon=ft.Icons.ADD,
            tooltip=self.tr("create_category"),
            visible=False,
        )
        fee_category_restriction = ft.Text(
            self.tr("fee_category_branch_required"), size=12, visible=False
        )
        if transfer:
            amount.value = str(
                transfer.debited
                if transfer.exchange or transfer.mode == "deducted"
                else transfer.target.amount
            )
        elif cashflow and len(original_lines) > 1:
            amount.value = str(abs(cashflow.account.amount))
        elif cashflow:
            amount.value = str(cashflow.amount)
        received = ft.TextField(
            data="second_amount",
            key=TRANSACTION_RECEIVED_KEY,
            value=str(transfer.target.amount) if transfer and transfer.exchange else "",
        )
        # Shown only for an account that does not have exactly one currency.
        currency_menu = ft.Dropdown(
            data="currency_menu",
            key=TRANSACTION_CURRENCY_KEY,
            expand=True,
            label=self.tr("currency"),
            value=original_asset.currency if original_asset else None,
            capitalization=ft.TextCapitalization.CHARACTERS,
            visible=False,
        )
        received_currency = ft.Dropdown(
            data="received_currency",
            key=TRANSACTION_RECEIVED_CURRENCY_KEY,
            expand=True,
            label=self.tr("currency"),
            value=transfer.target.currency if transfer else None,
            capitalization=ft.TextCapitalization.CHARACTERS,
            visible=False,
        )
        fee_currency = ft.Dropdown(
            data="fee_currency",
            expand=True,
            label=self.tr("exchange_fee_currency"),
            value=transfer.fee_currency if transfer and transfer.exchange else None,
        )
        preview = ft.Text(data="preview", size=12, selectable=True)
        fee_included = ft.Text(data="fee_included", size=12, visible=False)
        fee_fields = ft.Column(
            [
                fee_enabled,
                FieldSurface(fee),
                aligned_dropdown(fee_mode),
                aligned_dropdown(fee_currency),
                aligned_dropdown(self._category_menu_anchor(fee_category), fee_category_create),
                fee_included,
                fee_category_restriction,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        description = ft.TextField(
            data="description",
            key=TRANSACTION_DESCRIPTION_KEY,
            label=self.tr("crud_description_label"),
            value=transaction.narration if transaction else "",
            multiline=True,
            min_lines=1,
            max_lines=4,
            text_size=17,
        )
        payee = ft.TextField(
            data="payee",
            value=transaction.payee if transaction else "",
            keyboard_type=ft.KeyboardType.NAME,
        )
        when = DateTimeFields(
            self.language,
            self._effective_zone(),
            transaction.date if transaction else None,
            transaction.timestamp if transaction else None,
            device_zone=self._picker_zone(),
            compact=True,
        )
        notification_currency = ft.TextField(
            data="notification_currency",
            label=self.tr("currency"),
            value=initial.currency or "" if initial else "",
        )
        marks = (
            ReviewMarks(
                self.tr,
                sign=sign,
                sign_hint=sign_hint,
                clock=when.clock,
                money=lambda text: format_amount(Decimal(text), self.language, source_currency()),
                fields={
                    "currency": notification_currency,
                    "amount": amount,
                    "account": account,
                    "category": category,
                    "destination": destination,
                    "destination_amount": received,
                    "date": when.occurred,
                    "time": when.clock,
                    "fee": fee,
                    "fee_category": fee_category,
                    "fee_currency": fee_currency,
                },
            )
            if review is not None
            else None
        )
        # A time the notification did not yield stays in view instead of under Advanced.
        surface_time = initial is not None and initial.time is None
        if review is not None and initial is not None and marks is not None:
            sign.selected = (
                {"-"}
                if initial.kind == "expense"
                else {"+"}
                if initial.kind == "income"
                else {"transfer"}
                if initial.kind == "transfer"
                else set()
            )
            account.value = (
                initial.account
                if initial.account in {option.key for option in account.options}
                else None
            )
            category.value = initial.category
            amount.value = str(initial.amount) if initial.amount is not None else ""
            destination.value = initial.destination
            received.value = (
                str(initial.destination_amount) if initial.destination_amount is not None else ""
            )
            if initial.fee is not None and initial.fee > 0:
                fee_enabled.value = True
                fee.value = str(initial.fee)
                fee_mode.value = initial.fee_mode or "added"
                fee_currency.value = initial.fee_currency or initial.currency
            description.value = initial.description or ""
            payee.value = initial.payee or ""
            when.occurred.value = (
                date_input(initial.date, self.language) if initial.date is not None else ""
            )
            when.clock.value = marks.read(initial, review.item.posted, self._effective_zone())
            if review.state is not None:
                state = review.state
                sign.selected = set(state.sign)
                special.value = state.special
                account.value, category.value = state.account, state.category
                amount.value, destination.value = state.amount, state.destination
                received.value, notification_currency.value = (
                    state.destination_amount,
                    state.currency,
                )
                description.value, payee.value = state.description, state.payee
                when.occurred.value, when.clock.value = state.date, state.time
                fee_enabled.value, fee.value = state.fee_enabled, state.fee
                fee_mode.value, fee_category.value = state.fee_mode, state.fee_category
                fee_currency.value = state.fee_currency
                received_currency.value = state.destination_currency
        reference = ft.Dropdown(
            data="reference",
            expand=True,
            label=self.tr("incoming_reference_label"),
            value="",
            options=[ft.DropdownOption(key="", text=self.tr("incoming_no_reference"))],
        )
        references_filled = False

        def expense_label(item: Transaction) -> str:
            details = journal.ledger.cashflow_details(item, fee_rule)
            return (
                f"{format_date(item.date, self.language)} · "
                f"{item.narration or self.tr('kind_expense')} · "
                f"{format_amount(details.amount, self.language, details.account.currency)}"
            )

        def fill_references() -> None:
            # Every expense in the journal is a choice, so build them only when shown.
            nonlocal references_filled
            if references_filled:
                return
            references_filled = True
            for item in journal.reimbursable_expenses():
                reference.options.append(ft.DropdownOption(key=item.id, text=expense_label(item)))

        if review is not None and review.state is not None:
            if review.state.reference:
                fill_references()
            reference.value = review.state.reference
        reference.visible = False
        reference.disabled = transaction is not None
        linked = (
            journal.ledger.transactions_by_id.get(transaction.related_expense)
            if transaction and transaction.related_expense
            else None
        )
        # Names what is under Advanced for the selected type, without expanding it.
        advanced_summary = ft.Text(
            data="advanced_summary",
            size=14,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=1,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        # Android gets no label for a menu. Hidden with its menu, or it would leave a gap.
        special_field = ft.Semantics(
            content=aligned_dropdown(special), identifier=SPECIAL_RECEIPT_IDENTIFIER
        )
        advanced = ft.ExpansionTile(
            data="advanced",
            title=self.tr("transaction_advanced"),
            subtitle=advanced_summary,
            controls=[
                ft.Column(
                    [
                        special_field,
                        aligned_dropdown(reference),
                        *([marks.fee_note] if marks is not None else []),
                        fee_fields,
                        FieldSurface(payee),
                        *([] if surface_time else [when.time_controls]),
                        *([self._transaction_code(transaction)] if transaction else []),
                        *(
                            [ft.Text(self.tr("incoming_linked", details=expense_label(linked)))]
                            if linked
                            else []
                        ),
                    ],
                    spacing=16,
                    tight=True,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ],
            controls_padding=ft.Padding.only(top=8),
            maintain_state=True,
            expanded_cross_axis_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        category_values: dict[str, str | None] = (
            dict(review.state.category_values) if review is not None and review.state else {}
        )
        fee_drafts: dict[str, tuple[bool, str, str | None, str | None, str | None]] = (
            dict(review.state.fee_drafts) if review is not None and review.state else {}
        )
        batch_button = ft.TextButton(
            self.tr("batch_add"),
            icon=ft.Icons.PLAYLIST_ADD,
            data="batch_start",
            tooltip=self.tr("batch_unavailable"),
            visible=transaction is None and review is None,
        )
        batch_help = ft.Text(self.tr("batch_unavailable"), size=12, visible=False)
        accounts_by_id = {a.id: a for a in journal.ledger.accounts}
        names = {
            account.id: self._entity_display_name(account.id, account.name)
            for account in journal.ledger.accounts
        }
        liabilities = {a.id for a in journal.ledger.accounts if a.liability}
        try:
            current_balances = journal.ledger.balances(today=journal.today())
        except LedgerError:
            current_balances = {}
        base_balances = {identifier: dict(held) for identifier, held in current_balances.items()}
        with localcontext() as context:
            context.prec = 50
            for item in transaction.postings if transaction else ():
                if item.account in base_balances:
                    held = base_balances[item.account]
                    held[item.currency] = held.get(item.currency, ZERO) - item.amount

        def operation() -> str:
            if sign.selected == {"transfer"}:
                return "transfer"
            if sign.selected == {"-"}:
                return "expense"
            if not sign.selected:
                return ""
            return special.value or "income"

        # Codes typed into a menu, which reports them as its text and not as its value.
        typed_currency: dict[str, str] = {}
        # The destination menu follows the paid currency until the user picks one, or the
        # form opens on a transfer, or a review remembers one.
        picked_currency: set[str] = (
            {"received_currency"}
            if transfer is not None
            or (
                review is not None
                and review.state is not None
                and review.state.destination_currency
            )
            else set()
        )

        def entered(menu: ft.Dropdown) -> str:
            return (typed_currency.get(str(menu.data)) or menu.value or "").strip().upper()

        def source_currency() -> str:
            """What the account is paid in: its only currency, else the menu or the review's."""
            item = accounts_by_id.get(account.value or "")
            if item is None:
                return ""
            if item.single_currency is not None:
                return item.single_currency
            if review is not None:
                return (notification_currency.value or "").strip().upper()
            return entered(currency_menu)

        def target_currency() -> str:
            item = accounts_by_id.get(destination.value or "")
            if item is None:
                return ""
            return item.single_currency or entered(received_currency)

        def locked_currency() -> str:
            """A refund of an expense is in that expense's currency."""
            if operation() != "reimbursement":
                return ""
            expense = (
                linked
                if transaction
                else journal.ledger.transactions_by_id.get(reference.value or "")
            )
            if expense is None:
                return ""
            try:
                return journal.ledger.cashflow_details(expense, fee_rule).account.currency
            except LedgerError:
                return ""

        def chosen_categories() -> list[str]:
            """Categories that must take the currency: the lines and the fee when one is taken."""
            kind = operation()
            found: list[str] = []
            if kind in {"expense", "income", "reimbursement"}:
                if lines_active():
                    found.extend(name for name, _ in split.values() if name)
                elif category.value:
                    found.append(category.value)
            elif kind == "adjustment" and category.value:
                found.append(category.value)
            if (
                fee_enabled.value
                and kind in {"expense", "income", "transfer"}
                and fee_category.value
            ):
                found.append(fee_category.value)
            return found

        def fill_menu(
            menu: ft.Dropdown,
            identifier: str,
            categories: list[str],
            *,
            shown: bool,
            preferred: str = "",
            locked: str = "",
        ) -> None:
            """Offer what the account and the categories all take; any code if none limits it.

            The current choice stays while it is still taken. The destination menu follows
            ``preferred`` until the user has picked something.
            """
            key = str(menu.data)
            menu.visible = shown
            menu.error_text = None
            if not shown:
                typed_currency.pop(key, None)
                return
            ledger = journal.ledger
            choices = ledger.currency_choices(identifier, categories)
            pool = ledger.known_currencies() if choices is None else choices
            first = [c for c in ledger.operating_currencies if c in pool]
            held = [
                c for c in ledger.account_currencies(identifier) if c in pool and c not in first
            ]
            codes = [*first, *held, *sorted(set(pool) - {*first, *held})]
            menu.options = [ft.DropdownOption(key=code, text=code) for code in codes]
            menu.editable = choices is None
            current = entered(menu)
            follows = menu is received_currency and key not in picked_currency
            if locked:
                wanted: str | None = locked
                menu.options = [ft.DropdownOption(key=locked, text=locked)]
                if choices is not None and locked not in choices:
                    menu.error_text = self.tr("error_currency_mismatch")
            elif choices is None and current and not follows:
                wanted = current  # Any code is taken, so what is typed or chosen stays.
            elif current in codes and not follows:
                wanted = current
            elif preferred in codes:
                wanted = preferred
            else:
                wanted = codes[0] if codes else None
                if not codes:
                    menu.error_text = self.tr("form_currency_none")
            menu.disabled = bool(locked)
            if (wanted or "") != current:
                if typed_currency.pop(key, None) is not None and menu.value == wanted:
                    # The field still shows what was typed: clear it first so it shows the value.
                    menu.value = None
                    menu.update()
                menu.value = wanted

        def refresh_currency_menus() -> None:
            kind = operation()
            item = accounts_by_id.get(account.value or "")
            target = accounts_by_id.get(destination.value or "")
            categories = chosen_categories()
            fill_menu(
                currency_menu,
                account.value or "",
                categories,
                shown=review is None and item is not None and item.single_currency is None,
                locked=locked_currency(),
            )
            fill_menu(
                received_currency,
                destination.value or "",
                [],
                shown=kind == "transfer" and target is not None and target.single_currency is None,
                preferred=source_currency() if "received_currency" not in picked_currency else "",
            )
            for row in dropdown_rows:
                row.visible = dropdown_row_field(row).visible

        previous_kind = (
            operation() if review is not None else transaction.kind if transaction else "expense"
        )

        # Directions with category lines open, and the lines each keeps while hidden.
        lines_on: set[str] = set()
        line_drafts: dict[str, list[tuple[str | None, str]]] = {}
        # The line of each draft that still takes what is left to assign.
        line_follow: dict[str, int | None] = {}
        save_button: ft.TextButton | None = None
        # Whether the Beancount view of a new transaction is shown: Save is then not the form's.
        adding_text = False
        split_button = ft.TextButton(
            self.tr("split_between_categories"),
            icon=ft.Icons.CALL_SPLIT,
            data="split_start",
            visible=False,
        )

        def lines_active() -> bool:
            return operation() in lines_on

        def split_totals() -> tuple[Decimal | None, Decimal | None]:
            try:
                total = money(amount.value or "")
            except LedgerError:
                total = None
            try:
                commission = (
                    money(fee.value or "0")
                    if fee_enabled.value and operation() != "reimbursement"
                    else Decimal("0")
                )
            except LedgerError:
                commission = None
            return total, commission

        def save_blocked() -> bool:
            # A review lists what is missing when Save is tapped, lines included.
            return review is None and not adding_text and lines_active() and not split.balanced()

        def sync_split() -> None:
            active = lines_active()
            split.control.visible = active
            split_button.visible = (
                operation() in {"expense", "income", "reimbursement"} and not lines_active()
            )
            if active:
                split.refresh()
                total = split_totals()[0]
                fee_included.visible = (
                    bool(fee_enabled.value) and operation() != "reimbursement" and total is not None
                )
                if fee_included.visible and total is not None:
                    fee_included.value = self.tr(
                        "split_fee_taken_off" if split.kind == "income" else "split_fee_included",
                        total=format_amount(total, self.language, source_currency()),
                    )
            else:
                fee_included.visible = False
            if save_button is not None:
                save_button.disabled = save_blocked()

        def lines_changed() -> None:
            refresh_currency_menus()
            sync_split()
            mark_gaps()
            self.page.update()

        def collapse_lines(remaining: str | None) -> None:
            """Back to one category: the fee stays inside the unchanged total."""
            kind = operation()
            lines_on.discard(kind)
            line_drafts.pop(kind, None)
            line_follow.pop(kind, None)
            if remaining is not None:
                category.value = remaining
                category.leading_icon = self._entity_dropdown_icon(remaining)
            if fee_enabled.value and kind != "reimbursement":
                fee_mode.value = "added" if kind == "income" else "deducted"
            configure()
            self.page.update()

        split = ExpenseLines(
            tr=self.tr,
            language=lambda: self.language,
            currency=source_currency,
            totals=split_totals,
            options=lambda: main_category_options(split.kind),
            anchor=self._category_menu_anchor,
            icon=self._entity_dropdown_icon,
            changed=lines_changed,
            collapsed=collapse_lines,
        )
        if marks is not None:
            marks.lines = split

        def park_lines(kind: str) -> None:
            """Keep the lines on show as ``kind``'s hidden draft."""
            if kind in lines_on:
                line_drafts[kind] = [(name or None, value) for name, value in split.values()]
                line_follow[kind] = split.follower_index()

        def show_lines(kind: str) -> None:
            """Show ``kind``'s lines, when it has any, in the editor."""
            if kind in {"expense", "income", "reimbursement"}:
                split.kind = kind
            if kind in lines_on:
                split.set_lines(line_drafts.get(kind, []), follow=line_follow.get(kind))

        async def start_split(event: ft.Event[ft.TextButton]) -> None:
            kind = operation()
            if kind not in {"expense", "income", "reimbursement"} or lines_active():
                return
            try:
                if kind == "reimbursement":
                    # A refund has no fee: what arrives is what its lines add up to.
                    principal = movement = money(amount.value or "")
                else:
                    commission = money(fee.value or "0") if fee_enabled.value else Decimal("0")
                    principal, movement = cashflow_amounts(
                        money(amount.value or ""), commission, fee_mode.value or "added", kind
                    )
            except LedgerError:
                principal = movement = None
            if movement is not None:
                amount.value = str(movement)
            lines_on.add(kind)
            split.kind = kind
            split.set_lines(
                [
                    (category.value, str(principal) if principal is not None else ""),
                    (None, ""),
                ],
                follow=0,
            )
            configure()
            self.page.update()
            await split.rows[1].category.focus()

        split_button.on_click = start_split

        def batch_supported() -> bool:
            return (
                review is None
                and not lines_on
                and (
                    (item := accounts_by_id.get(account.value or "")) is None
                    or item.single_currency is not None
                )
                and operation() in {"expense", "income"}
                and not fee_enabled.value
                and fee.value in {"", "0"}
                and fee_mode.value in {None, "added"}
                and fee_category.value in {None, initial_fee_category}
                and not fee_currency.value
                and not destination.value
                and not received.value
                and not reference.value
                and not any(
                    value
                    for draft_kind, value in category_values.items()
                    if draft_kind != operation()
                )
                and not any(
                    enabled
                    or draft_fee not in {"", "0"}
                    or mode not in {None, "added"}
                    or category not in {None, initial_fee_category}
                    or bool(currency)
                    for enabled, draft_fee, mode, category, currency in fee_drafts.values()
                )
            )

        def is_exchange() -> bool:
            paid, received_in = source_currency(), target_currency()
            return bool(operation() == "transfer" and paid and received_in and paid != received_in)

        def mark_gaps() -> tuple[Gap, ...]:
            if marks is None:
                return ()
            try:
                occurred = parse_date_input(when.occurred.value or "", when.language)
            except LedgerError:
                occurred = None
            gaps = review_gaps(
                ReviewForm(
                    kind=operation(),
                    currency=notification_currency.value or "",
                    account=account.value,
                    category=None if lines_active() else category.value,
                    amount=amount.value or "",
                    destination=destination.value,
                    destination_amount=received.value or "",
                    date_text=when.occurred.value or "",
                    occurred=occurred,
                    time=when.clock.value or "",
                    fee_enabled=bool(fee_enabled.value),
                    fee=fee.value or "",
                    fee_mode=fee_mode.value or "added",
                    fee_category=fee_category.value,
                    fee_currency=fee_currency.value,
                    destination_currency=(
                        entered(received_currency) or None if received_currency.visible else None
                    ),
                    lines=tuple((name or None, value) for name, value in split.values())
                    if lines_active()
                    else None,
                ),
                journal.ledger,
                today=journal.today(),
            )
            marks.show(gaps)
            return gaps

        def first_to_fill() -> ft.TextField | ft.Dropdown | None:
            """The field a review still needs from the user, first in the form's order."""
            return marks.first_to_fill(mark_gaps()) if marks is not None else None

        def hidden_by_advanced(gaps: tuple[Gap, ...]) -> bool:
            names = {"fee", "fee_category", "fee_currency", *(() if surface_time else ("time",))}
            return any(gap.name in names for gap in gaps)

        def open_filled_advanced() -> None:
            """Open Advanced when it holds something filled in or still needed."""
            gaps = mark_gaps()
            if marks is not None and (
                fee_enabled.value
                or payee.value
                or marks.fee_note.visible
                or (special.visible and special.value != "income")
                or hidden_by_advanced(gaps)
            ):
                advanced.expanded = True

        def update_balances() -> None:
            kind = operation()
            source_id = account.value or ""
            target_id = destination.value if kind == "transfer" else None
            exchange = is_exchange()
            paid, received_in = source_currency(), target_currency()
            try:
                changes = draft_movements(
                    kind,
                    source_id,
                    money(amount.value or ""),
                    fee=money(fee.value or "0")
                    if fee_enabled.value
                    and kind in {"expense", "income", "transfer"}
                    and not lines_active()
                    else Decimal("0"),
                    fee_mode=fee_mode.value or "added",
                    destination=target_id,
                    destination_amount=money(received.value or "") if exchange else None,
                    currencies=(paid, received_in, fee_currency.value or paid)
                    if exchange and target_id
                    else None,
                )
            except LedgerError:
                changes = {}
            for field, identifier, currency in (
                (account, source_id, paid),
                (destination, target_id, received_in),
            ):
                if identifier not in current_balances or not currency:
                    field.helper_text = None
                    continue
                now = self._account_balance_text(
                    identifier, current_balances[identifier].get(currency, ZERO), currency
                )
                after = None
                if identifier in changes:
                    with localcontext() as context:
                        context.prec = 50
                        after = base_balances[identifier].get(currency, ZERO) + changes[identifier]
                field.helper_text = (
                    (now if identifier in liabilities else self.tr("form_balance_now", now=now))
                    if after is None
                    else self.tr(
                        "form_liability_balance" if identifier in liabilities else "form_balance",
                        now=now,
                        after=self._account_balance_text(identifier, after, currency),
                    )
                )
                field.helper_style = (
                    ft.TextStyle(color=ft.Colors.ERROR)
                    if after is not None and after < 0 and identifier not in liabilities
                    else None
                )

        def update_exchange() -> None:
            refresh_currency_menus()
            update_balances()
            exchange = is_exchange()
            transferring = operation() == "transfer"
            sign_hint.value = self.tr(
                "amount_transfer_hint"
                if transferring
                else "amount_debit_hint"
                if sign.selected == {"-"}
                else "amount_credit_hint"
            )
            account.label = self.tr(
                "source_account"
                if transferring or sign.selected == {"-"}
                else "destination_account"
                if sign.selected
                else "primary_account"
            )
            destination.label = self.tr("destination_account")
            primary_currency, second_currency = source_currency(), target_currency()
            # The menus say the currency, so the labels need not.
            primary_suffix = (
                f" ({primary_currency})" if primary_currency and not currency_menu.visible else ""
            )
            paid_in, received_in = primary_currency, second_currency
            source_amount, target_amount = amount.value, received.value
            primary_label = self.tr("exchange_debited")
            second_label = self.tr("exchange_credited")
            transfer_label = self.tr(
                "exchange_credited" if fee_mode.value == "added" else "exchange_debited"
            )
            kind = operation()
            ordinary_fee = kind in {"expense", "income"} and bool(fee_enabled.value)
            if ordinary_fee:
                transfer_label = self.tr(
                    "commission_purchase"
                    if kind == "expense" and fee_mode.value == "added"
                    else "exchange_debited"
                    if kind == "expense"
                    else "exchange_credited"
                    if fee_mode.value == "added"
                    else "commission_gross"
                )
            amount.label = (
                f"{self.tr('split_total')}{primary_suffix}"
                if lines_active() and primary_currency
                else f"{primary_label}{primary_suffix}"
                if exchange
                else f"{transfer_label}{primary_suffix}"
                if (transferring and fee_enabled.value or ordinary_fee) and primary_currency
                else f"{self.tr('amount')}{primary_suffix}"
            )
            received.label = (
                second_label if received_currency.visible else f"{second_label} ({second_currency})"
            )
            received.visible = exchange
            fee_mode.visible = (
                (transferring or ordinary_fee)
                and bool(fee_enabled.value)
                and not exchange
                and not lines_active()
            )
            fee_currency.visible = transferring and bool(fee_enabled.value) and exchange
            fee_currency.options = [
                ft.DropdownOption(key=c, text=c) for c in dict.fromkeys([paid_in, received_in]) if c
            ]
            if transferring and fee_currency.value not in {o.key for o in fee_currency.options}:
                fee_currency.value = paid_in or None
            fee.label = (
                f"{self.tr('transfer_fee')} ({fee_currency.value})"
                if exchange
                else self.tr("transfer_fee")
            )
            preview.visible = transferring or (ordinary_fee and not lines_active())
            if preview.visible:
                sender, receiver = account.value, destination.value
                movement = (
                    f"{names.get(sender or '', '…')} → {names.get(receiver or '', '…')}"
                    if transferring
                    else names.get(account.value or "", "…")
                )
                try:
                    commission = money(fee.value or "0") if fee_enabled.value else Decimal("0")
                    if ordinary_fee:
                        principal, total = cashflow_amounts(
                            money(amount.value or ""), commission, fee_mode.value or "", kind
                        )
                        preview.value = (
                            movement
                            + "\n"
                            + self.tr(
                                "commission_expense_preview"
                                if kind == "expense"
                                else "commission_income_preview",
                                principal=format_amount(principal, self.language, primary_currency),
                                total=format_amount(total, self.language, primary_currency),
                            )
                        )
                    elif exchange:
                        principal, gross, rate = exchange_values(
                            money(source_amount or ""),
                            money(target_amount or ""),
                            commission,
                            paid_in,
                            received_in,
                            fee_currency.value or paid_in,
                        )
                        with localcontext() as context:
                            context.prec = 50
                            reverse = principal / gross
                        preview.value = (
                            movement
                            + "\n"
                            + self.tr(
                                "exchange_preview",
                                debited=format_amount(
                                    money(source_amount or ""), self.language, paid_in
                                ),
                                credited=format_amount(
                                    money(target_amount or ""), self.language, received_in
                                ),
                                principal=format_amount(principal, self.language, paid_in),
                                gross=format_amount(gross, self.language, received_in),
                                rate=(
                                    f"1 {paid_in} ≈ {rate:.12g} {received_in} · "
                                    f"1 {received_in} ≈ {reverse:.12g} {paid_in}"
                                ),
                            )
                        )
                    else:
                        nominal = money(amount.value or "")
                        debit = nominal + commission if fee_mode.value == "added" else nominal
                        credit = nominal - commission if fee_mode.value == "deducted" else nominal
                        if nominal <= 0 or credit <= 0:
                            raise LedgerError("transfer_amount")
                        preview.value = (
                            movement
                            + "\n"
                            + self.tr(
                                "transfer_preview",
                                debited=format_amount(debit, self.language, paid_in),
                                credited=format_amount(credit, self.language, received_in),
                            )
                        )
                except LedgerError as exc:
                    preview.value = movement + "\n" + localized_error(self.language, exc)
            sync_split()
            mark_gaps()

        def allowed_refund_categories(kind: str) -> set[str] | None:
            """The categories a refund may use, or None while any expense category may serve.

            Once a refund is linked to an expense it takes that expense's categories, read
            with the form's fee rule. A saved refund also keeps the categories it already has.
            """
            if kind != "reimbursement":
                return None
            if transaction is not None:
                if linked is None:
                    return None
                allowed = {
                    line.account
                    for line in journal.ledger.cashflow_details(linked, fee_rule).visible_lines
                }
                allowed.update(original_lines)
                if original_category:
                    allowed.add(original_category)
                return allowed
            expense = journal.ledger.transactions_by_id.get(reference.value or "")
            if expense is None:
                return None
            return {
                line.account
                for line in journal.ledger.cashflow_details(expense, fee_rule).visible_lines
            }

        def main_category_options(kind: str) -> list[ft.DropdownOption]:
            root = "Income:" if kind == "income" else "Expenses:"
            allowed = allowed_refund_categories(kind)
            return self._category_option_lines(
                self._category_form_options(
                    [
                        (item.id, item.name)
                        for item in sorted(
                            journal.ledger.categories, key=lambda item: item.id.split(":")
                        )
                        if item.id.startswith(root)
                        and (allowed is None or item.id in allowed)
                        and (
                            journal.ledger.category_usable(item.id, today)
                            or item.id == original_category
                            or item.id in original_lines
                        )
                    ]
                )
            )

        def refresh_main_category(kind: str) -> None:
            category.options = main_category_options(kind)
            category.hint_text = (
                self.tr("category_none_available") if not category.options else None
            )

        def update_advanced_summary() -> None:
            """List what Advanced holds for the selected type, with values once filled."""
            kind = operation()
            parts: list[str] = []
            if transaction:
                parts.append(self.tr(f"kind_{transaction.kind}"))
            elif special.visible and special.value != "income":
                parts.append(self.tr(f"kind_{special.value}"))
            if fee_fields.visible:
                try:
                    charged = money(fee.value or "0") if fee_enabled.value else Decimal("0")
                except LedgerError:
                    charged = Decimal("0")
                if charged > 0:
                    currency = (fee_currency.value if is_exchange() else None) or source_currency()
                    parts.append(
                        self.tr(
                            "advanced_fee_value",
                            amount=format_amount(charged, self.language, currency),
                        )
                    )
                else:
                    parts.append(self.tr("transfer_fee"))
            if not surface_time and (clock := (when.clock.value or "").strip()):
                for pattern in ("%H:%M:%S", "%H:%M"):
                    try:
                        clock = datetime.strptime(clock, pattern).strftime("%H:%M")
                        break
                    except ValueError:
                        continue
                parts.append(self.tr("advanced_time_value", time=clock))
            parts.append(
                (payee.value or "").strip()
                or self.tr(
                    "advanced_counterparty"
                    if kind == "transfer"
                    else "advanced_payee"
                    if kind == "expense"
                    else "advanced_sender"
                )
            )
            advanced_summary.value = " · ".join(parts)

        def configure(
            event: ft.Event[ft.Dropdown]
            | ft.Event[ft.Checkbox]
            | ft.Event[ft.SegmentedButton]
            | None = None,
        ) -> None:
            nonlocal previous_kind
            kind = operation()
            changed = previous_kind != kind
            if changed:
                park_lines(previous_kind)
                show_lines(kind)
                category_values[previous_kind] = category.value
                category.value = category_values.get(kind)
                fee_drafts[previous_kind] = (
                    bool(fee_enabled.value),
                    fee.value or "",
                    fee_mode.value,
                    fee_category.value,
                    fee_currency.value,
                )
                (
                    fee_enabled.value,
                    fee.value,
                    fee_mode.value,
                    fee_category.value,
                    fee_currency.value,
                ) = fee_drafts.get(kind, (False, "0", "added", initial_fee_category, None))
            previous_kind = kind
            batch_button.disabled = not batch_supported()
            batch_help.visible = transaction is None and review is None and batch_button.disabled
            category.label = self.tr("income_category" if kind == "income" else "expense_category")
            payee.label = self.tr(
                "transfer_counterparty"
                if kind == "transfer"
                else "payee"
                if kind == "expense"
                else "incoming_sender"
            )
            destination.options = self._account_options(
                [
                    item
                    for item in journal.ledger.accounts
                    if item.id != account.value
                    and (
                        item.usable(today)
                        or item.id
                        in {
                            original_asset.account if original_asset else "",
                            transfer.target.account if transfer else "",
                        }
                    )
                ]
            )
            destination.visible = kind == "transfer"
            if destination.visible and destination.value and destination.value == account.value:
                destination.error_text = self.tr("transfer_accounts")
            else:
                destination.error_text = None
            refresh_main_category(kind)
            restricted = allowed_refund_categories(kind) is not None
            # A category made now could never be one the linked expense has.
            category_create.visible = not restricted
            if kind == "reimbursement" and lines_active():
                split.refresh_options()
                if restricted:
                    offered = {option.key for option in split.options()}
                    for row in split.rows:
                        if row.category.value not in offered:
                            row.category.value = None
                            row.category.leading_icon = split.icon("")
            category.visible = kind not in {"adjustment", "transfer"}
            category_field.visible = category_row.visible = category.visible and not lines_active()
            fee_fields.visible = kind in {"expense", "income", "transfer"}
            fee.visible = fee_category.visible = fee_fields.visible and bool(fee_enabled.value)
            fee_category_create.visible = fee_category.visible and bool(creatable_fee_branches)
            fee_category_restriction.visible = fee_category.visible and not creatable_fee_branches
            if fee_category.value not in {option.key for option in fee_category.options}:
                fee_category.value = None
            if kind == "adjustment":
                category.value = ADJUSTMENTS
            elif category.value not in {o.key for o in category.options}:
                category.value = None
            update_exchange()
            reference.visible = kind == "reimbursement" and transaction is None
            if reference.visible:
                fill_references()
            special.visible = special_field.visible = sign.selected == {"+"}
            update_advanced_summary()
            for row in dropdown_rows:
                row.visible = dropdown_row_field(row).visible
            for selector in (account, category, destination, fee_category):
                selector.leading_icon = self._entity_dropdown_icon(selector.value or "")
            if event is not None:
                self.page.update()

        def fill_reference(event: ft.Event[ft.Dropdown]) -> None:
            try:
                if self.journal is not journal or journal.source != source:
                    raise ConflictError("crud_stale")
                if reference.value:
                    original = journal.expense_for_edit(reference.value)
                    visible = journal.ledger.cashflow_details(original, fee_rule).visible_lines
                    usable = [
                        p for p in visible if journal.ledger.category_usable(p.account, today)
                    ]
                    if len(usable) > 1:
                        # A split expense is refunded line by line; the user trims it.
                        lines_on.add("reimbursement")
                        split.kind = "reimbursement"
                        split.set_lines([(p.account, str(p.amount)) for p in usable])
                        with localcontext() as context:
                            context.prec = 50
                            amount.value = str(sum((p.amount for p in usable), Decimal("0")))
                        category.value = usable[0].account
                    else:
                        lines_on.discard("reimbursement")
                        line_drafts.pop("reimbursement", None)
                        posting = (usable or visible)[0]
                        category.value = posting.account
                        amount.value = str(posting.amount)
                    category.leading_icon = self._entity_dropdown_icon(category.value or "")
                    mark_gaps()
                configure()
                self.page.update()
            except Exception as exc:
                self._error(exc, notify=True)

        def create_category_dialog(event: ft.Event[ft.IconButton]) -> None:
            kind = operation()

            def select_created(identifier: str, updated_source: str) -> None:
                nonlocal source
                source = updated_source
                refresh_main_category(kind)
                category_values[kind] = category.value = identifier
                category.leading_icon = self._entity_dropdown_icon(identifier)
                mark_gaps()

            self._quick_category_dialog(
                journal,
                source,
                when,
                roots=("Income" if kind == "income" else "Expenses",),
                on_created=select_created,
            )

        def create_fee_category_dialog(event: ft.Event[ft.IconButton]) -> None:
            def select_created(identifier: str, updated_source: str) -> None:
                nonlocal source
                source = updated_source
                fee_category.options = self._fee_category_options(
                    journal, fee_branches, retained=retained_fee_category
                )
                fee_category.value = identifier
                fee_category.leading_icon = self._entity_dropdown_icon(identifier)
                update_exchange()

            self._quick_category_dialog(
                journal,
                source,
                when,
                roots=("Expenses",),
                on_created=select_created,
                fee_branches=creatable_fee_branches,
            )

        sign.on_change = configure
        special.on_select = configure
        fee_enabled.on_change = configure
        account.on_select = configure

        def category_picked(event: ft.Event[ft.Dropdown]) -> None:
            update_exchange()
            self._transaction_entity_dropdown_selected(event)

        def fee_category_picked(event: ft.Event[ft.Dropdown]) -> None:
            update_exchange()
            self._entity_dropdown_selected(event)

        category.on_select = category_picked
        fee_category.on_select = fee_category_picked
        destination.on_select = configure
        reference.on_select = fill_reference
        category_create.on_click = create_category_dialog
        fee_category_create.on_click = create_fee_category_dialog

        def recalculate(event: ft.Event[ft.TextField] | ft.Event[ft.Dropdown]) -> None:
            update_exchange()
            batch_button.disabled = not batch_supported()
            batch_help.visible = transaction is None and review is None and batch_button.disabled
            update_advanced_summary()
            for row in dropdown_rows:
                row.visible = dropdown_row_field(row).visible
            self.page.update()

        def summary_changed(event: ft.Event[ft.TextField]) -> None:
            update_advanced_summary()
            self.page.update()

        payee.on_change = summary_changed
        amount.on_change = received.on_change = fee.on_change = recalculate
        fee_currency.on_select = recalculate
        fee_mode.on_select = recalculate

        def currency_chosen(event: ft.Event[ft.Dropdown]) -> None:
            """A pick from the list replaces anything typed."""
            typed_currency.pop(str(event.control.data), None)
            picked_currency.add(str(event.control.data))
            recalculate(event)

        def currency_typed(event: ft.Event[ft.Dropdown]) -> None:
            typed_currency[str(event.control.data)] = event.control.text or ""
            picked_currency.add(str(event.control.data))
            recalculate(event)

        for menu in (currency_menu, received_currency):
            menu.on_select = currency_chosen
            menu.on_text_change = currency_typed
        if review is not None:

            def entity_selected(event: ft.Event[ft.Dropdown]) -> None:
                update_exchange()
                mark_gaps()
                self._transaction_entity_dropdown_selected(event)

            category.on_select = fee_category.on_select = entity_selected
            notification_currency.on_change = recalculate

        def start_batch(event: ft.Event[ft.TextButton]) -> None:
            kind = operation()
            if not batch_supported():
                return
            if self.journal is not journal or journal.source != source:
                self._error(ConflictError("crud_stale"), notify=True)
                return
            self._batch_dialog(
                journal,
                source,
                "income" if kind == "income" else "expense",
                account.value,
                category.value,
                amount.value or "",
                description.value or "",
                payee.value or "",
                when,
                target=target_file.value if target_file is not None else None,
            )

        batch_button.on_click = start_batch

        def date_edited() -> None:
            mark_gaps()
            update_advanced_summary()
            self.page.update()

        when.watch(date_edited)

        async def save_to(target: Journal, expected: str) -> str | None:
            """What the form saves, to the journal or to a preview of it."""
            into = target_file.value if target_file is not None else None
            occurred, timestamp = when.values()
            kind = operation()
            if review is not None:
                if not kind:
                    raise LedgerError("notification_kind_required")
                selected_account = next(
                    (entry for entry in target.ledger.accounts if entry.id == account.value), None
                )
                if (
                    not notification_currency.value
                    or selected_account is None
                    or not selected_account.allows(notification_currency.value.strip().upper())
                ):
                    raise LedgerError("notification_currency_mismatch")
            if transaction and kind != transaction.kind:
                raise LedgerError("crud_transaction_readonly")
            if kind == "transfer":
                return await target.save_transfer(
                    account.value or "",
                    destination.value or "",
                    amount.value or "",
                    (fee.value or "0") if fee_enabled.value else "0",
                    fee_category.value or "",
                    fee_mode.value or "",
                    occurred,
                    timestamp,
                    description.value or "",
                    payee.value or "",
                    expected,
                    identifier=transaction.id if transaction else None,
                    default_fee_name=self.tr("transfer_bank_fees"),
                    destination_amount=(received.value or "") if is_exchange() else None,
                    fee_currency=fee_currency.value if is_exchange() else None,
                    currency=source_currency() or None,
                    destination_currency=target_currency() or None,
                    into=into,
                )
            if transaction:
                return await target.edit_transaction(
                    transaction.id,
                    account.value or "",
                    category.value or "",
                    amount.value or "",
                    payee.value or "",
                    occurred,
                    timestamp,
                    description.value or "",
                    expected,
                    fee=(fee.value or "0")
                    if kind in {"expense", "income"} and fee_enabled.value
                    else "0",
                    fee_category=fee_category.value or "",
                    fee_mode=fee_mode.value or "added",
                    default_fee_name=self.tr("transfer_bank_fees"),
                    lines=split.values() if lines_active() else None,
                    fees=fee_rule,
                    currency=source_currency() or None,
                )
            if target.source != expected:
                raise ConflictError("crud_stale")
            if kind == "expense":
                return await target.add_expense(
                    account.value or "",
                    category.value or "",
                    amount.value or "",
                    payee.value or "",
                    occurred,
                    description.value or "",
                    timestamp,
                    fee=(fee.value or "0") if fee_enabled.value else "0",
                    fee_category=fee_category.value or "",
                    fee_mode=fee_mode.value or "added",
                    default_fee_name=self.tr("transfer_bank_fees"),
                    lines=split.values() if lines_active() else None,
                    currency=source_currency() or None,
                    into=into,
                )
            return await target.add_incoming(
                account.value or "",
                category.value or "",
                amount.value or "",
                payee.value or "",
                occurred,
                kind,
                description.value or "",
                timestamp,
                related_expense=reference.value
                if kind == "reimbursement" and reference.value
                else None,
                expected_source=expected,
                fee=(fee.value or "0") if kind == "income" and fee_enabled.value else "0",
                fee_category=fee_category.value or "",
                fee_mode=fee_mode.value or "added",
                default_fee_name=self.tr("transfer_bank_fees"),
                lines=split.values() if lines_active() else None,
                fees=fee_rule,
                currency=source_currency() or None,
                into=into,
            )

        async def save() -> str | None:
            return await save_to(journal, source)

        def form_fields() -> dict[str, str | None]:
            """The review form's values, as the rule application preview compares them."""
            return {
                "kind": operation() or None,
                "amount": amount.value or None,
                "currency": notification_currency.value or None,
                "account": account.value,
                "destination": destination.value,
                "destination_amount": received.value or None,
                "category": category.value,
                "payee": payee.value or None,
                "description": description.value or None,
                "date": when.occurred.value or None,
                "time": when.clock.value or None,
                "fee_enabled": str(bool(fee_enabled.value)),
                "fee": fee.value or None,
                "fee_mode": fee_mode.value,
                "fee_category": fee_category.value,
                "fee_currency": fee_currency.value,
                "reference": reference.value,
            }

        def split_total(principal: Decimal, values: dict[str, str | None]) -> Decimal:
            """The total a draft's amount makes with the fee held in ``values``."""
            if values["kind"] == "reimbursement":
                return principal
            try:
                commission = (
                    money(values["fee"] or "0")
                    if values["fee_enabled"] == str(True)
                    else Decimal("0")
                )
                return cashflow_amounts(
                    principal, commission, values["fee_mode"] or "added", values["kind"] or ""
                )[1]
            except LedgerError:
                return principal

        def draft_form_values(draft: NotificationDraft) -> dict[str, str | None]:
            """What the form will hold once ``draft`` replaces its values.

            The preview shows these and applying writes them. A field the draft does
            not carry keeps its current value.
            """
            assert review is not None
            kind = draft.kind or ""
            values = form_fields()
            values.update(
                kind=draft.kind or None,
                amount=str(draft.amount) if draft.amount is not None else None,
                currency=draft.currency or None,
                account=draft.account
                if draft.account in {option.key for option in account.options}
                else None,
                destination=draft.destination,
                destination_amount=str(draft.destination_amount)
                if draft.destination_amount is not None
                else None,
                category=draft.category
                if draft.category in {option.key for option in main_category_options(kind)}
                else None,
                payee=draft.payee or None,
                description=draft.description or None,
                date=date_input(draft.date, self.language) if draft.date is not None else None,
                time=draft.time
                or arrival_time(review.item.posted, draft.date, None, self._effective_zone()),
            )
            if draft.fee is not None:
                values.update(
                    fee_enabled=str(draft.fee > 0),
                    fee=str(draft.fee),
                    fee_mode=draft.fee_mode or "added",
                    fee_currency=draft.fee_currency or draft.currency,
                )
            if kind in lines_on and draft.amount is not None:
                # A rule never replaces a split: its amount, with the fee, becomes the total
                # the lines add up to, and the single category and fee mode stay hidden.
                values["amount"] = str(split_total(draft.amount, values))
                if operation() == kind:
                    values["category"] = category.value
                    values["fee_mode"] = fee_mode.value
            # A transfer's fee is always in one of its accounts' currencies.
            if kind == "transfer":

                def held(identifier: str | None) -> str:
                    item = accounts_by_id.get(identifier or "")
                    return (item.single_currency if item else None) or values["currency"] or ""

                paid_in = held(values["account"])
                choices = {paid_in, held(values["destination"])}
                if values["fee_currency"] not in choices - {""}:
                    values["fee_currency"] = paid_in or None
            return values

        def apply_review_rule(saved_rule: NotificationRule) -> None:
            if review is None:
                return
            active_review = review

            def applied(item_id: int, outcome: str) -> None:
                nonlocal previous_kind
                if outcome != "pending":
                    self.notification_reviews.pop(item_id, None)
                    self.page.pop_dialog()
                    self._notification_changed()
                    return
                try:
                    item = next(
                        item
                        for item in active_review.store.items(("pending",))
                        if item.id == item_id
                    )
                    draft = read_review_draft(item)
                    item = active_review.store.begin_review(
                        item.id, item.review_snapshot, journal_id=journal_identity(journal)
                    )
                except (StopIteration, NotificationStoreError, ValueError):
                    self._error(NotificationStoreError("Notification changed."), notify=True)
                    return
                active_review.item = item
                active_review.snapshot = item.review_snapshot
                active_review.state = None
                before = form_fields()
                baseline = active_review.prefilled or before
                values = draft_form_values(draft)
                new_kind = draft.kind or ""
                if previous_kind != new_kind:
                    # Switching back later restores what the old type held.
                    category_values[previous_kind] = category.value
                    park_lines(previous_kind)
                    fee_drafts[previous_kind] = (
                        bool(fee_enabled.value),
                        fee.value or "",
                        fee_mode.value,
                        fee_category.value,
                        fee_currency.value,
                    )
                    # The values below already belong to the new type.
                    previous_kind = new_kind
                    show_lines(new_kind)
                category_values[new_kind] = values["category"]
                sign.selected = (
                    {"-"}
                    if new_kind == "expense"
                    else {"+"}
                    if new_kind == "income"
                    else {"transfer"}
                    if new_kind == "transfer"
                    else set()
                )
                if new_kind == "income":
                    special.value = "income"
                account.value, category.value = values["account"], values["category"]
                amount.value = values["amount"] or ""
                destination.value = values["destination"]
                received.value = values["destination_amount"] or ""
                notification_currency.value = values["currency"] or ""
                fee_enabled.value = values["fee_enabled"] == str(True)
                fee.value = values["fee"] or ""
                fee_mode.value = values["fee_mode"]
                fee_currency.value = values["fee_currency"]
                description.value = values["description"] or ""
                payee.value = values["payee"] or ""
                when.occurred.value = values["date"] or ""
                assert marks is not None
                marks.read(draft, active_review.item.posted, self._effective_zone())
                when.clock.value = values["time"] or ""
                configure()
                open_filled_advanced()
                # Closing the preview returns focus to the field held before it opened.
                if (needed := first_to_fill()) is not None:
                    self.page.run_task(needed.focus)
                # Edits to fields the draft left alone are still the user's edits.
                kept = {"reference", "fee_category"}
                if draft.fee is None:
                    kept |= {"fee_enabled", "fee", "fee_mode", "fee_currency"}
                active_review.prefilled = {
                    name: baseline[name]
                    if name in kept and before[name] != baseline[name]
                    else value
                    for name, value in form_fields().items()
                }
                self._notification_changed()

            try:
                # Cancelling the preview must still leave the inbox recounted.
                self._notification_changed()
                NotificationRuleApplication(
                    self.page,
                    self.tr,
                    review.store,
                    review.item,
                    ledger=journal.ledger,
                    today=journal.today(),
                    journal_id=journal_identity(journal),
                    current_fields=form_fields(),
                    proposed_fields=draft_form_values,
                    prefilled_fields=active_review.prefilled,
                    on_applied=applied,
                    line_kinds=frozenset(lines_on),
                    saved_rule=saved_rule,
                    language=lambda: self.language,
                    show_codes=lambda: self.show_codes,
                ).open()
            except (NotificationStoreError, ValueError) as exc:
                self._error(exc, notify=True)
            except sqlite3.Error:
                logger.exception("Notification rule application preview storage failed")
                self._error(
                    NotificationStoreError("Notification storage is unavailable."), notify=True
                )

        def review_rule_editor(
            draft: NotificationRule | None = None,
            sample_title: str | None = None,
            sample_body: str | None = None,
            *,
            edit_matching: bool = False,
        ) -> None:
            if review is None:
                return
            try:
                rule_id = matching_rule_id(review.store, review.item) if edit_matching else None
                if edit_matching and rule_id is None:
                    raise NotificationStoreError("Matching rule changed; review it again.")
                NotificationRuleEditor(
                    self.page,
                    self.tr,
                    review.store,
                    review.item.app_id,
                    rule_id=rule_id,
                    draft=draft,
                    sample_title=sample_title if draft is not None else review.item.title,
                    sample_body=sample_body if draft is not None else review.item.body,
                    ledger=journal.ledger,
                    today=journal.today,
                    on_saved=apply_review_rule,
                    on_ai=self._notification_ai_starter(review.item.app_id),
                    on_ai_settings=self._open_notification_ai_settings,
                    ai_ready=lambda: self.notification_ai_ready,
                    ai_drafted=draft is not None,
                    language=lambda: self.language,
                    entity_icon=self._entity_icon,
                    show_codes=lambda: self.show_codes,
                    mobile=lambda: self._mobile_item_actions,
                ).open()
            except sqlite3.Error:
                logger.exception("Notification rule lookup storage failed")
                self._error(
                    NotificationStoreError("Notification storage is unavailable."), notify=True
                )
            except NotificationStoreError as exc:
                self._error(exc, notify=True)

        async def review_ai(event: ft.Event) -> None:
            if review is not None and self.notification_ai_ready:
                await self._notification_ai_starter(review.item.app_id)(
                    review.item.title, review.item.body, review_rule_editor
                )

        async def review_ai_setup(event: ft.Event) -> None:
            def refresh() -> None:
                review_ai_button.visible = self.notification_ai_ready
                review_ai_setup_button.visible = not self.notification_ai_ready
                if review_ai_button.parent is not None:
                    review_ai_button.parent.update()

            await self._open_notification_ai_settings(refresh)

        review_ai_button = ft.TextButton(
            self.tr("notification_ai_title"),
            on_click=review_ai,
            visible=self.notification_ai_ready,
        )
        review_ai_setup_button = ft.TextButton(
            self.tr("notification_rule_ai_setup_title"),
            icon=ft.Icons.SETTINGS,
            on_click=review_ai_setup,
            visible=not self.notification_ai_ready,
        )

        # Shown while some shared history is missing: the save then needs this tick.
        shared_ack = ft.Checkbox(
            label=self.tr("notification_sharing_acknowledge"),
            visible=review is not None
            and self.notification_sharing is not None
            and not self.notification_sharing.status.complete,
        )

        # Which file a new transaction goes to; an existing one stays in its own.
        target_file = self._destination_field(journal) if transaction is None else None
        controls: list[ft.Control] = [
            *(
                [
                    shared_ack,
                    ft.ExpansionTile(
                        title=self.tr("notification_source"),
                        controls=[
                            ft.Text(review.item.app_id, selectable=True),
                            ft.Text(
                                review.item.rule_name
                                if review.item.rule_name
                                in review.store.rule_names(review.item.app_id)
                                else self.tr("notification_no_rule")
                            ),
                            ft.Text(
                                format_timestamp(
                                    local_datetime(
                                        datetime.fromtimestamp(review.item.posted, UTC),
                                        self._effective_zone(),
                                    ).isoformat(),
                                    self.language,
                                )
                            ),
                            ft.Text(
                                compact_notification_text(review.item.title)
                                or self.tr("notification_unavailable")
                            ),
                            ft.Text(
                                compact_notification_text(review.item.body)
                                or self.tr("notification_unavailable")
                            ),
                            ft.Row(
                                [
                                    ft.TextButton(
                                        self.tr("notification_inbox_rule"),
                                        on_click=lambda _: review_rule_editor(),
                                    ),
                                    ft.TextButton(
                                        self.tr("notification_edit_matching_rule"),
                                        on_click=lambda _: review_rule_editor(edit_matching=True),
                                        visible=bool(
                                            review.item.rule_name and not review.item.stale_rule
                                        ),
                                    ),
                                    review_ai_button,
                                    review_ai_setup_button,
                                ],
                                wrap=True,
                            ),
                        ],
                    ),
                    *([marks.summary] if marks is not None else []),
                    FieldSurface(notification_currency),
                ]
                if review is not None
                else []
            ),
            ft.Semantics(content=description, identifier=TRANSACTION_DESCRIPTION_KEY),
            ft.Row(
                [
                    ft.Card(content=sign),
                    ft.Semantics(
                        content=FieldSurface(amount),
                        identifier=TRANSACTION_AMOUNT_KEY,
                        expand=True,
                    ),
                ],
                spacing=8,
            ),
            sign_hint,
            ft.Semantics(
                content=aligned_dropdown(account), identifier=TRANSACTION_ACCOUNT_IDENTIFIER
            ),
            aligned_dropdown(currency_menu),
            category_field,
            split_button,
            split.control,
            aligned_dropdown(destination),
            aligned_dropdown(received_currency),
            FieldSurface(received),
            preview,
            when,
            *([when.time_controls] if surface_time else []),
            advanced,
            *([ft.Row([FieldSurface(target_file)])] if target_file is not None else []),
            batch_button,
            batch_help,
        ]
        if review is not None and review.state is not None:
            lines_on.update(review.state.lines_on)
            line_drafts.update(
                {kind: list(lines) for kind, lines in review.state.line_drafts.items()}
            )
            line_follow.update(review.state.line_follow)
            show_lines(operation())
        if cashflow is not None and len(original_lines) > 1:
            lines_on.add(cashflow.kind)
            split.kind = cashflow.kind
            split.set_lines(
                [(line.account, str(abs(line.amount))) for line in cashflow.visible_lines]
            )
        configure()
        open_filled_advanced()
        if (needed := first_to_fill()) is not None and needed is not amount:
            amount.autofocus, needed.autofocus = False, True
        # Taken once, so reopening after Back still tells the earlier edits apart.
        if review is not None and review.prefilled is None:
            review.prefilled = form_fields()

        def remember_review() -> None:
            if review is None:
                return
            if review.state is None and not lines_on and form_fields() == review.prefilled:
                # Nothing was typed: the next open reads the suggestion again,
                # so a rule changed meanwhile may refresh it.
                self.notification_reviews.pop(review.item.id, None)
                return
            park_lines(operation())
            review.state = NotificationFormState(
                sorted(sign.selected),
                special.value,
                account.value,
                category.value,
                amount.value or "",
                destination.value,
                received.value or "",
                notification_currency.value or "",
                description.value or "",
                payee.value or "",
                when.occurred.value or "",
                when.clock.value or "",
                bool(fee_enabled.value),
                fee.value or "",
                fee_mode.value,
                fee_category.value,
                fee_currency.value,
                reference.value,
                dict(category_values),
                dict(fee_drafts),
                entered(received_currency) or None,
                frozenset(lines_on),
                {kind: list(lines) for kind, lines in line_drafts.items()},
                dict(line_follow),
            )

        def form_state() -> tuple[object, ...]:
            """Everything the form holds that a save reads, to tell whether it was changed."""
            return (
                tuple(form_fields().items()),
                source_currency(),
                target_currency(),
                tuple(split.values()) if lines_active() else None,
            )

        # Taken once the form is set up: later differences are the user's changes.
        filled_state = form_state()
        source_enabled = (
            self.show_codes
            and transaction is not None
            and review is None
            and transaction.id.startswith("source-")
        )
        # Adding transactions written as Beancount takes the new engine, which reads them with the
        # journal. Both are read now: a change elsewhere leaves an open editor alone.
        paste_enabled = (
            self.show_codes
            and self._new_engine_used()
            and transaction is None
            and review is None
            and base is None
        )
        view_switch = self._view_switch(form_available=True)
        source_view = self._source_view(journal)
        paste_view = self._paste_view(journal) if paste_enabled else None
        pasted_file = self._destination_field(journal) if paste_view is not None else None
        if paste_view is not None and pasted_file is not None:
            paste_view.controls.append(ft.Row([FieldSurface(pasted_file)]))
        view_busy = ft.ProgressRing(width=16, height=16, visible=False)
        shown_text: str | None = None
        duplicates_allowed_for: str | None = None
        added_count: int | None = None
        run_save: list[Callable[[], Awaitable[None]]] = []

        def source_selected() -> bool:
            return source_enabled and view_switch.selected == {"source"}

        async def form_text() -> str:
            """The text a save of the form would put in place of the transaction."""
            assert transaction is not None
            if form_state() == filled_state:
                if base is not None:
                    return base.text
                return (await journal.transaction_source(transaction.id)).text
            preview = journal.preview(base)
            await save_to(preview, preview.source)
            return preview.text

        async def write_text(text: str) -> str | None:
            assert transaction is not None
            current = (await journal.transaction_source(transaction.id)).text
            if normalized_text(text) == current:
                raise NothingToSave
            return await journal.save_transaction_text(transaction.id, text, source)

        def show_view(name: str) -> None:
            view_switch.selected = {name}
            form_body.visible = name == "form"
            source_view.visible = name == "source"
            self.page.update()

        def converting(active: bool) -> None:
            view_busy.visible = active
            view_switch.disabled = active
            if save_button is not None:
                save_button.disabled = active or save_blocked()
            self.page.update()

        def keep_or_discard(message_key: str) -> None:
            def discard(event: ft.Event[ft.TextButton]) -> None:
                nonlocal shown_text
                self.page.pop_dialog()
                shown_text = None
                show_view("form")

            def keep(event: ft.Event[ft.TextButton]) -> None:
                self.page.pop_dialog()

            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    title=self.tr("source_form_warning_title"),
                    content=ft.Text(self.tr(message_key)),
                    actions=[
                        ft.TextButton(self.tr("keep_editing"), on_click=keep),
                        ft.TextButton(self.tr("source_discard"), on_click=discard),
                    ],
                ),
            )

        async def switch_view(event: ft.Event[ft.SegmentedButton]) -> None:
            nonlocal shown_text
            assert transaction is not None
            wanted = "source" if view_switch.selected == {"source"} else "form"
            converting(True)
            try:
                if wanted == "source":
                    try:
                        text = await form_text()
                    except Exception as exc:
                        view_switch.selected = {"form"}
                        self._error(exc, notify=True, dialog_validation=True)
                        return
                    shown_text = text
                    source_view.set_text(text)
                    show_view("source")
                    return
                text = source_view.text
                if text == shown_text:
                    show_view("form")
                    return
                try:
                    draft = await journal.transaction_draft(transaction.id, text, source)
                except TransactionTextRefused as exc:
                    view_switch.selected = {"source"}
                    source_view.show_refusal(exc)
                    self.page.update()
                    return
                except Exception as exc:
                    view_switch.selected = {"source"}
                    self._error(exc, notify=True, dialog_validation=True)
                    return
                if draft.form_error is not None:
                    view_switch.selected = {"source"}
                    self.page.update()
                    keep_or_discard(
                        draft.form_error
                        if draft.form_error == "source_form_kind_changed"
                        else "source_form_warning_body"
                    )
                    return
                self.page.pop_dialog()
                self._transaction_dialog(journal, base=draft)
            finally:
                converting(False)

        view_switch.on_change = switch_view

        def paste_switched(event: ft.Event[ft.SegmentedButton]) -> None:
            """Show the form or the text of the new transactions; nothing is converted."""
            nonlocal adding_text
            assert paste_view is not None and save_button is not None
            adding_text = view_switch.selected == {"source"}
            # One choice, shown under whichever of the two is open.
            if target_file is not None and pasted_file is not None:
                if adding_text:
                    pasted_file.value = target_file.value
                else:
                    target_file.value = pasted_file.value
            form_body.visible = not adding_text
            paste_view.visible = adding_text
            save_button.content = self.tr("paste_add" if adding_text else "crud_save")
            save_button.disabled = save_blocked()
            self.page.update()

        async def add_pasted() -> str | None:
            nonlocal added_count
            assert paste_view is not None
            text = paste_view.text
            backup, added_count = await journal.add_transactions_text(
                text,
                source,
                allow_duplicates=duplicates_allowed_for == text,
                into=pasted_file.value if pasted_file is not None else None,
            )
            return backup

        def ask_about_duplicates(duplicates: PastedDuplicates) -> None:
            def keep(event: ft.Event[ft.TextButton]) -> None:
                self.page.pop_dialog()

            async def add_anyway(event: ft.Event[ft.TextButton]) -> None:
                nonlocal duplicates_allowed_for
                assert paste_view is not None
                self.page.pop_dialog()
                duplicates_allowed_for = paste_view.text
                await run_save[0]()

            show_dialog(
                self.page,
                ft.AlertDialog(
                    modal=True,
                    title=self.tr("paste_duplicates_title"),
                    content=ft.Text(
                        translate_plural(
                            self.language,
                            "paste_duplicates_body",
                            "paste_duplicates_body.plural",
                            duplicates.count,
                        )
                    ),
                    actions=[
                        ft.TextButton(self.tr("keep_editing"), on_click=keep),
                        ft.TextButton(self.tr("paste_add_anyway"), on_click=add_anyway),
                    ],
                ),
            )

        def paste_refused(error: LedgerError) -> bool:
            """A refusal of the text is shown under it, and duplicates are asked about."""
            assert paste_view is not None
            if not adding_text:
                return False
            if isinstance(error, PastedDuplicates):
                ask_about_duplicates(error)
                return True
            if isinstance(error, TransactionTextRefused) or str(error) in catalog_keys()["en"]:
                paste_view.show_refusal(error)
                self.page.update()
                return True
            return False

        def source_refused(error: LedgerError) -> bool:
            """A refusal of the text is shown under it, while the text is what is saved."""
            if not source_selected() or not isinstance(error, TransactionTextRefused):
                return False
            source_view.show_refusal(error)
            self.page.update()
            return True

        def ready_to_save() -> bool:
            """Name every remaining field at once instead of letting save refuse one."""
            if marks is None or not journal.ready or self.journal is not journal:
                return True  # Save reports an unusable journal itself.
            if journal.source != source or not (gaps := mark_gaps()):
                return True
            if hidden_by_advanced(gaps):
                advanced.expanded = True
            self.page.update()
            marks.explain(self.page, gaps)
            return False

        if paste_enabled:
            view_switch.on_change = paste_switched

        async def submit() -> str | None:
            backup = await submit_entry()
            chosen = pasted_file if adding_text else target_file
            await self._remember_destination(chosen.value if chosen is not None else None)
            return backup

        async def submit_entry() -> str | None:
            if adding_text:
                return await add_pasted()
            if source_selected():
                return await write_text(source_view.text)
            if base is not None:
                return await write_text(await form_text())
            if review is None:
                return await save()
            try:
                return await save_reviewed_notification(
                    review.store,
                    review.item.id,
                    journal,
                    save,
                    snapshot=review.snapshot,
                    sharing=self.notification_sharing,
                    acknowledged_incomplete=shared_ack.visible and bool(shared_ack.value),
                )
            except LedgerError as exc:
                if isinstance(exc, SharedHistoryIncomplete):
                    shared_ack.visible = True
                elif isinstance(exc, NotificationProcessedElsewhere):
                    self._notification_changed()
                if journal.ready and journal.storage.loaded and journal.storage.draft == source:
                    pending = next(
                        (
                            item
                            for item in review.store.items(("pending",))
                            if item.id == review.item.id
                        ),
                        None,
                    )
                    if pending is not None:
                        review.store.set_editing(review.item.id, True)
                        # The refused save bound an unassigned draft to this journal.
                        if review.item.journal_id is None:
                            bound = review.store.bound_review(review.item.id, review.snapshot)
                            if bound is not None:
                                review.item, review.snapshot = bound, bound.review_snapshot
                raise

        form_body = ft.Column(
            controls, spacing=12, tight=True, horizontal_alignment=ft.CrossAxisAlignment.STRETCH
        )
        if paste_view is not None:
            body: list[ft.Control] = [
                ft.Row([ft.Card(content=view_switch)]),
                form_body,
                paste_view,
            ]
        elif source_enabled:
            body = [
                ft.Row([ft.Card(content=view_switch), view_busy], spacing=12),
                form_body,
                source_view,
            ]
        else:
            body = controls
        entry_file = self._entry_file(journal, transaction.id) if transaction is not None else None
        if entry_file is not None:
            body = [*body, entry_file]
        save_button = self._edit_dialog(
            self.tr("crud_edit" if transaction else "add_transaction"),
            body,
            journal,
            submit,
            stretch=True,
            # Tall enough that a split's categories do not push Advanced out of view.
            body_height=TRANSACTION_BODY_HEIGHT,
            after_save=after_review,
            on_cancel=remember_review if review is not None else None,
            precheck=ready_to_save,
            save_blocked=save_blocked,
            on_refused=paste_refused
            if paste_enabled
            else source_refused
            if source_enabled
            else None,
            expose_save=run_save.append if paste_enabled else None,
            saved_count=(lambda: added_count) if paste_enabled else None,
        )

    def _edit_entity(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            kind, identifier = event.control.data
            category = kind == "category"
            items = journal.ledger.categories if category else journal.ledger.accounts
            item = next((item for item in items if item.id == identifier), None)
            if item is None:
                raise LedgerError("crud_missing")
            source = journal.source
            name = ft.TextField(
                label=self.tr("category_name" if category else "account_name"), value=item.name
            )
            active = ft.Checkbox(label=self.tr("crud_active"), value=item.active)
            category_opened: DateTimeFields | None = None
            opening: ft.TextField | None = None
            opening_transaction = next(
                (
                    transaction
                    for transaction in journal.ledger.transactions
                    if transaction.kind == "opening"
                    and any(posting.account == identifier for posting in transaction.postings)
                ),
                None,
            )
            # A new opening balance needs one currency to be written in.
            several = (
                isinstance(item, Account)
                and item.single_currency is None
                and opening_transaction is None
            )
            if not category and not several:
                try:
                    opening = ft.TextField(
                        label=self.tr(
                            "transfer_owed"
                            if isinstance(item, Account) and item.liability
                            else "opening_balance"
                        ),
                        value=str(journal.opening_balance(identifier)),
                    )
                except LedgerError as exc:
                    if str(exc) != "crud_opening_complex":
                        raise
            opening_date: DateTimeFields | None = None
            if isinstance(item, Account) and opening is not None:
                opening_date = DateTimeFields(
                    self.language,
                    self._effective_zone(),
                    opening_transaction.date if opening_transaction else None,
                    device_zone=self._picker_zone(),
                    compact=True,
                    show_accounting_date=opening_transaction is not None,
                )
                opening_date.occurred.label = self.tr("opening_balance_date")
            else:
                category_opened = DateTimeFields(
                    self.language,
                    self._effective_zone(),
                    item.opened,
                    device_zone=self._picker_zone(),
                    compact=True,
                    show_accounting_date=True,
                )
                category_opened.occurred.label = self.tr("category_available_date")
            icon = IconField(
                self.language,
                lambda: self._open_icon_picker(journal, identifier, icon.set_icon),
                lambda: self._open_icon_picker(journal, identifier, icon.set_icon, remove=True),
            )
            icon.set_icon(self.icons.assets.get(identifier) if self.icons is not None else None)
            controls: list[ft.Control] = [
                ft.Text(identifier, selectable=True, weight=ft.FontWeight.BOLD),
                *self._closed_caption(item),
                ft.Text(self.tr("crud_category_help" if category else "crud_account_help")),
                FieldSurface(name),
                active,
                *([category_opened] if category_opened is not None else []),
                icon,
            ]
            if item.currencies:
                controls.append(
                    ft.Text(self.tr("account_currencies", currencies=", ".join(item.currencies)))
                )
            elif isinstance(item, Account):
                controls.append(ft.Text(self.tr("account_any_currency")))
            if isinstance(item, Account):
                if item.liability:
                    held = journal.ledger.balances(today=journal.today())[item.id]
                    controls.extend(
                        ft.Text(self._account_balance_text(item.id, amount, currency))
                        for currency, amount in held.items()
                    )
                controls.append(
                    FieldSurface(opening)
                    if opening is not None
                    else ft.Text(
                        self.tr("crud_opening_several" if several else "crud_opening_complex")
                    )
                )
                if opening_date is not None:
                    controls.append(opening_date)
            if category:
                controls.append(
                    ft.ExpansionTile(
                        title=self.tr("category_migration_advanced"),
                        maintain_state=True,
                        controls=[
                            ft.Text(self.tr("category_migration_intro")),
                            ft.TextButton(
                                self.tr("category_migration_start"),
                                disabled=not journal.category_migration_available,
                                on_click=lambda _: self._category_migration_dialog(
                                    journal, identifier, source
                                ),
                            ),
                            ft.Text(
                                self.tr("category_migration_atomic_required"),
                                visible=not journal.category_migration_available,
                            ),
                        ],
                    )
                )

            async def save() -> str | None:
                if category:
                    return await journal.edit_category(
                        identifier,
                        name.value or "",
                        bool(active.value),
                        source,
                        opened=(
                            date.fromisoformat(category_opened.values()[0])
                            if category_opened is not None
                            else None
                        ),
                    )
                return await journal.edit_account(
                    identifier,
                    name.value or "",
                    (opening.value or "0") if opening is not None else None,
                    bool(active.value),
                    source,
                    opening_date=(
                        date.fromisoformat(opening_date.values()[0])
                        if opening_date is not None
                        else None
                    ),
                )

            self._edit_dialog(self.tr("crud_edit"), controls, journal, save, stretch=True)
        except Exception as exc:
            self._error(exc, notify=True)

    def _category_migration_dialog(self, journal: Journal, identifier: str, source: str) -> None:
        if not journal.category_migration_available:
            self._error(StorageError("category_migration_atomic_required"), notify=True)
            return
        root, *components = identifier.split(":")
        parent = ft.Dropdown(
            label=self.tr("code_suggestion_parent"),
            on_select=self._entity_dropdown_selected,
            expand=True,
            options=self._category_parent_options(
                tuple(
                    item
                    for item in journal.ledger.categories
                    if item.id != identifier and not item.id.startswith(identifier + ":")
                ),
                root,
                journal.today(),
            ),
            value=":".join([root, *components[:-1]]) if len(components) > 1 else "",
        )
        if parent.value not in {option.key for option in parent.options}:
            parent.value = ""
        parent.leading_icon = self._entity_dropdown_icon(parent.value or "")
        code = ft.TextField(label=self.tr("category_migration_code_title"), value=components[-1])
        cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)
        review = ft.TextButton(self.tr("category_migration_review"))

        async def preview(event: ft.Event[ft.TextButton]) -> None:
            if review.disabled:
                return
            review.disabled = cancel.disabled = parent.disabled = code.disabled = True

            async def prepare() -> None:
                if self.journal is not journal:
                    raise ConflictError("crud_stale")
                leaf = (code.value or "").strip()
                if not leaf or ":" in leaf:
                    raise LedgerError("category_migration_target_invalid")
                target = f"{parent.value or root}:{leaf}"
                plan = await journal.plan_category_migration(identifier, target, source)
                self._confirm_category_migration(journal, plan)

            try:
                await self._action(prepare)
            finally:
                review.disabled = cancel.disabled = parent.disabled = code.disabled = False
                self.page.update()

        review.on_click = preview
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self.tr("category_migration_start"),
                content=ft.Column(
                    [
                        ft.Text(identifier, weight=ft.FontWeight.BOLD, selectable=True),
                        ft.Text(self.tr("category_migration_intro")),
                        ft.Row([FieldSurface(self._category_menu_anchor(parent))]),
                        FieldSurface(code),
                        ft.Text(self.tr("category_migration_code")),
                    ],
                    width=360,
                    tight=True,
                    spacing=12,
                ),
                actions=[cancel, review],
            ),
        )

    async def _offer_comment_repair(self) -> None:
        """Ask before repairing the leftover comments that made the journal refused (#131)."""
        refusal = self._refusal()
        if self.journal is None or refusal is None or refusal.repair is None:
            self._error(ConflictError("comment_repair_stale"), notify=True)
            return
        self._confirm_comment_repair(self.journal, refusal)

    def _confirm_comment_repair(self, journal: Journal, refusal: JournalRefusal) -> None:
        repair = refusal.repair
        assert repair is not None
        cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)
        submit = ft.TextButton(self.tr("comment_repair_confirm"))
        busy = False
        shown = repair.changes[:REPAIR_PREVIEW_LINES]
        gutter = max(42, 9 * len(str(shown[-1][0])) + 12)

        def shown_line(mark: str, text: str, color: str) -> ft.Text:
            return ft.Text(
                f"{mark} {text.replace(chr(9), '    ')}",
                font_family="monospace",
                size=13,
                color=color,
                selectable=False,
                expand=True,
            )

        def change(number: int, text: str) -> ft.Control:
            return ft.Row(
                [
                    ft.Container(
                        width=gutter,
                        padding=ft.Padding.only(right=10),
                        alignment=ft.Alignment.TOP_RIGHT,
                        content=ft.Text(
                            str(number),
                            font_family="monospace",
                            size=13,
                            color=ft.Colors.OUTLINE,
                            selectable=False,
                            text_align=ft.TextAlign.RIGHT,
                        ),
                    ),
                    ft.Column(
                        [
                            shown_line("−", text, ft.Colors.ON_SURFACE_VARIANT),
                            shown_line("+", text.lstrip(" \t"), ft.Colors.ON_SURFACE),
                        ],
                        spacing=0,
                        tight=True,
                        expand=True,
                    ),
                ],
                spacing=0,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )

        async def commit(event: ft.Event[ft.TextButton]) -> None:
            nonlocal busy
            if busy:
                return
            busy = True
            submit.disabled = cancel.disabled = True

            async def run() -> None:
                if self.journal is not journal or journal.refusal is not refusal:
                    raise ConflictError("comment_repair_stale")
                try:
                    await journal.repair_leftover_comments(refusal)
                except JournalRefused as exc:
                    if journal.refusal is None or journal.refusal.error is not exc:
                        raise
                    # Written, and read again: the problem that remains is shown instead.
                    self._set_message("comment_repair_still_refused")
                    return
                await self._after_load()
                self._set_message(
                    "backups_saved_warning"
                    if journal.storage.cleanup_error
                    else "comment_repair_done"
                )

            # Close this dialog first, so that a failure's own dialog is not the one popped.
            self.page.pop_dialog()
            try:
                await self._action(run, refusal_dialog=False)
            finally:
                busy = False
                submit.disabled = cancel.disabled = False

        submit.on_click = commit
        rest = len(repair.changes) - len(shown)
        content: list[ft.Control] = [
            ft.Text(self.tr("comment_repair_body")),
            *(change(number, text) for number, text in shown),
        ]
        if rest > 0:
            content.append(
                ft.Text(
                    translate_plural(
                        self.language,
                        "comment_repair_more",
                        "comment_repair_more.plural",
                        rest,
                    ),
                    color=ft.Colors.ON_SURFACE_VARIANT,
                )
            )
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self.tr("comment_repair_title"),
                content=ft.Column(content, width=440, tight=True, spacing=12),
                actions=[cancel, submit],
            ),
        )

    def _confirm_category_migration(self, journal: Journal, plan: CategoryMigration) -> None:
        acknowledged = ft.Checkbox(semantics_label=self.tr("category_migration_ack"), value=False)
        cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss)
        submit = ft.TextButton(self.tr("category_migration_confirm"), disabled=True)
        busy = False

        def acknowledge(event: ft.Event[ft.Checkbox]) -> None:
            submit.disabled = busy or not acknowledged.value
            self.page.update()

        async def commit(event: ft.Event[ft.TextButton]) -> None:
            nonlocal busy
            if busy:
                return
            if not acknowledged.value:
                self._error(LedgerError("category_migration_ack_required"), notify=True)
                return
            busy = True
            submit.disabled = cancel.disabled = acknowledged.disabled = True

            async def migrate() -> None:
                if self.journal is not journal:
                    raise ConflictError("crud_stale")
                backup = await journal.migrate_category(plan)
                # Close source-bound dialogs before any post-commit preference failure.
                for _ in range(3):
                    self.page.pop_dialog()
                self._saved(backup)
                await self._migrate_category_preferences(plan)

            try:
                await self._action(migrate)
            finally:
                busy = False
                cancel.disabled = acknowledged.disabled = False
                submit.disabled = not acknowledged.value
                self.page.update()

        acknowledged.on_change = acknowledge
        submit.on_click = commit
        show_dialog(
            self.page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self.tr("category_migration_review"),
                content=ft.Column(
                    [
                        ft.Text(
                            f"{plan.original} → {plan.target}",
                            selectable=True,
                            size=12,
                            color=ft.Colors.OUTLINE,
                        ),
                        ft.Text(
                            self.tr(
                                "category_migration_counts",
                                categories=plan.categories,
                                transactions=plan.transactions,
                                budgets=plan.budgets,
                                references=plan.references,
                            )
                        ),
                        ft.Text(self.tr("category_migration_warning")),
                        ft.Row(
                            [
                                acknowledged,
                                ft.Text(self.tr("category_migration_ack"), expand=True),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        ),
                    ],
                    width=440,
                    tight=True,
                    spacing=12,
                ),
                actions=[cancel, submit],
            ),
        )

    async def _migrate_category_preferences(self, plan: CategoryMigration) -> None:
        def move(identifier: str) -> str:
            return migrated_category(identifier, plan.original, plan.target)

        migrated_settings = self.fee_preferences.migrate(plan.original, plan.target)
        settings_failure: Exception | None = None
        store = self.shared_defaults
        if store is not None:
            try:
                await store.load()
                if "commission" in store.conflicts:
                    raise SharedDefaultsError("shared_settings_conflicts")
                shared = store.values.get("commission")
                if isinstance(shared, FeePreferences):
                    updated = shared.migrate(plan.original, plan.target)
                    if updated != shared:
                        await store.save("commission", updated, store.heads.get("commission", ()))
                        self.default_fee_heads = store.heads.get("commission", ())
                    migrated_settings = updated
            except (PreferencesError, StorageError, TimeoutError, ConflictError) as exc:
                logger.exception("Journal migrated, but shared commission settings failed")
                settings_failure = exc
                self.shared_defaults_error = "shared_settings_migration_failed"
        self.fee_preferences = migrated_settings
        await self._apply_default_fee()
        self.fee_branches_draft = migrated_fee_branches(
            self.fee_branches_draft, plan.original, plan.target
        )
        self.fee_branches_original = migrated_fee_branches(
            self.fee_branches_original, plan.original, plan.target
        )
        if self.default_fee.value:
            self.default_fee.value = move(self.default_fee.value)
        if self.default_fee_original:
            self.default_fee_original = move(self.default_fee_original)
        self.category_parent.value = move(self.category_parent.value or "")
        self.category_expansion = {
            move(identifier): expanded for identifier, expanded in self.category_expansion.items()
        }
        self.budgets.category_id = move(self.budgets.category_id)
        if self.icons is not None:
            try:
                await self.icons.migrate(plan.original, plan.target)
                self.icon_revision += 1
            except (IconError, StorageError, TimeoutError) as exc:
                self.icon_notice.value = self.tr("icon_migration_failed")
                self.icon_notice.visible = True
                logger.warning("Journal migrated; icon migration failed (%s)", type(exc).__name__)
                raise IconError("icon_migration_failed") from exc
        if settings_failure is not None:
            raise SharedDefaultsError("shared_settings_migration_failed") from settings_failure

    def _delete_entity(self, event: ft.Event[ft.IconButton]) -> None:
        try:
            journal = self._require_journal()
            kind, identifier = event.control.data
            has_history = any(
                posting.account == identifier
                for transaction in journal.ledger.transactions
                for posting in transaction.postings
            )
            has_children = kind == "category" and any(
                category.id.startswith(identifier + ":") for category in journal.ledger.categories
            )
            if has_history or has_children:

                def edit(edit_event: ft.Event[ft.TextButton]) -> None:
                    self._dismiss(edit_event)
                    self._edit_entity(event)

                show_dialog(
                    self.page,
                    ft.AlertDialog(
                        modal=True,
                        scrollable=True,
                        title=deletion_title(self.tr("crud_delete_blocked")),
                        content=ft.Column(
                            [
                                ft.Text(
                                    identifier,
                                    selectable=True,
                                    size=12,
                                    color=ft.Colors.OUTLINE,
                                ),
                                *([ft.Text(self.tr("crud_has_history"))] if has_history else []),
                                *([ft.Text(self.tr("crud_children"))] if has_children else []),
                            ],
                            tight=True,
                            spacing=12,
                            width=360,
                        ),
                        actions=[
                            ft.TextButton(self.tr("crud_cancel"), on_click=self._dismiss),
                            ft.TextButton(self.tr("crud_edit"), on_click=edit),
                        ],
                    ),
                )
                return
            source = journal.source

            async def remove() -> str | None:
                backup = (
                    await journal.delete_category(identifier, source)
                    if kind == "category"
                    else await journal.delete_account(identifier, source)
                )
                if self.icons is not None and identifier in self.icons.heads:
                    try:
                        await self.icons.assign(identifier, None, self.icons.heads[identifier])
                        self.icon_revision += 1
                    except (IconError, StorageError, TimeoutError, ConflictError) as exc:
                        logger.warning(
                            "Entity deleted; icon cleanup failed (%s)", type(exc).__name__
                        )
                        raise IconError("icon_delete_failed") from exc
                return backup

            self._edit_dialog(
                self.tr("crud_confirm"),
                [
                    ft.Text(self.tr("crud_confirm_body")),
                    ft.Text(
                        identifier,
                        selectable=True,
                        size=12,
                        color=ft.Colors.OUTLINE,
                    ),
                ],
                journal,
                remove,
                deleting=True,
            )
        except Exception as exc:
            self._error(exc, notify=True)

    @staticmethod
    def _existing_identifiers(journal: Journal) -> tuple[str, ...]:
        return tuple(item.id for item in (*journal.ledger.accounts, *journal.ledger.categories))

    def _show_code_candidate(
        self,
        status: ft.Text,
        candidate: CodeCandidate | None,
        *,
        manually_edited: bool,
    ) -> None:
        if candidate is None:
            status.value = ""
            status.visible = False
            return
        if candidate.collision:
            status.value = self.tr("code_suggestion_collision", code=candidate.collision)
            status.color = ft.Colors.ERROR
        elif not candidate.valid:
            status.value = self.tr("code_suggestion_invalid")
            status.color = ft.Colors.ERROR
        else:
            status.value = self.tr(
                "code_suggestion_manual" if manually_edited else "code_suggestion_status"
            )
            status.color = ft.Colors.OUTLINE
        status.visible = True

    def _update_account_suggestion(self, *, regenerate: bool = False) -> None:
        if regenerate:
            self.account_code_manual = False
        journal = self.journal
        self.account_suggestion_regenerate.disabled = not (
            self.account_code_manual
            and journal is not None
            and journal.ready
            and (self.account_name.value or "").strip()
        )
        if journal is None or not journal.ready or not (self.account_name.value or "").strip():
            if not self.account_code_manual:
                self.account_id.value = ""
            self.account_suggestion_status.value = ""
            self.account_suggestion_status.visible = False
            self.account_suggestion_alternatives.options = []
            self.account_suggestion_alternatives.visible = False
            return
        root = self.account_root.value or "Assets"
        existing = self._existing_identifiers(journal)
        suggestions = suggest_account_code(
            self.account_name.value or "",
            root,
            self.currency.value or "",
            existing,
        )
        if not self.account_code_manual:
            self.account_id.value = suggestions.recommended.code
        current = (self.account_id.value or "").strip()
        candidate = validate_account_code(current, root, existing) if current else None
        self._show_code_candidate(
            self.account_suggestion_status,
            candidate,
            manually_edited=self.account_code_manual,
        )
        self.account_suggestion_alternatives.options = [
            ft.DropdownOption(key=item.code, text=item.code) for item in suggestions.alternatives
        ]
        self.account_suggestion_alternatives.value = None
        self.account_suggestion_alternatives.visible = bool(suggestions.alternatives)

    def _update_category_suggestion(self, *, regenerate: bool = False) -> None:
        if regenerate:
            self.category_code_manual = False
        journal = self.journal
        self.category_suggestion_regenerate.disabled = not (
            self.category_code_manual
            and journal is not None
            and journal.ready
            and (self.category_name.value or "").strip()
        )
        if journal is None or not journal.ready:
            if not self.category_code_manual:
                self.category_id.value = ""
            self.category_suggestion_status.value = ""
            self.category_suggestion_status.visible = False
            self.category_suggestion_alternatives.options = []
            self.category_suggestion_alternatives.visible = False
            return
        if not (self.category_name.value or "").strip():
            if not self.category_code_manual:
                self.category_id.value = ""
            self.category_suggestion_status.value = ""
            self.category_suggestion_status.visible = False
            self.category_suggestion_alternatives.options = []
            self.category_suggestion_alternatives.visible = False
            return
        root = self.category_root.value or "Expenses"
        existing = self._existing_identifiers(journal)
        parent = self.category_parent.value or None
        suggestions = suggest_category_code(
            self.category_name.value or "",
            root,
            existing,
            parent=parent,
        )
        if not self.category_code_manual:
            self.category_id.value = suggestions.recommended.code
        current = (self.category_id.value or "").strip()
        candidate = (
            validate_category_code(current, root, existing, parent=parent) if current else None
        )
        self._show_code_candidate(
            self.category_suggestion_status,
            candidate,
            manually_edited=self.category_code_manual,
        )
        self.category_suggestion_alternatives.options = [
            ft.DropdownOption(key=item.code, text=item.code) for item in suggestions.alternatives
        ]
        self.category_suggestion_alternatives.value = None
        self.category_suggestion_alternatives.visible = bool(suggestions.alternatives)

    def _account_attributes_changed(
        self, event: ft.Event[ft.TextField] | ft.Event[ft.Dropdown]
    ) -> None:
        self._update_account_suggestion()
        if self.page:
            self.page.update()

    def _account_code_changed(self, event: ft.Event[ft.TextField]) -> None:
        self.account_code_manual = True
        self._update_account_suggestion()
        if self.page:
            self.page.update()

    def _category_attributes_changed(
        self, event: ft.Event[ft.TextField] | ft.Event[ft.Dropdown]
    ) -> None:
        self._update_category_suggestion()
        self.category_parent.leading_icon = self._entity_dropdown_icon(
            self.category_parent.value or ""
        )
        if self.page:
            self.page.update()

    def _category_code_changed(self, event: ft.Event[ft.TextField]) -> None:
        self.category_code_manual = True
        self._update_category_suggestion()
        if self.page:
            self.page.update()

    def _account_suggestion_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        selected = event.control.value
        if selected is None:
            return
        self.account_id.value = selected
        self.account_code_manual = True
        self._update_account_suggestion()
        if self.page:
            self.page.update()

    def _category_suggestion_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        selected = event.control.value
        if selected is None:
            return
        self.category_id.value = selected
        self.category_code_manual = True
        self._update_category_suggestion()
        if self.page:
            self.page.update()

    def _regenerate_account_suggestion(self, event: ft.Event[ft.TextButton]) -> None:
        self._update_account_suggestion(regenerate=True)
        if self.page:
            self.page.update()

    def _regenerate_category_suggestion(self, event: ft.Event[ft.TextButton]) -> None:
        self._update_category_suggestion(regenerate=True)
        if self.page:
            self.page.update()

    def _category_menu_height(self) -> int | None:
        return 672 if self.screen_class == ScreenClass.COMPACT else None

    def _category_menu_base_style(self) -> ft.MenuStyle | None:
        return category_menu_base_style(self.page)

    def _category_menu_anchor(self, dropdown: ft.Dropdown) -> ft.Dropdown | CategoryMenuAnchor:
        if self.screen_class != ScreenClass.COMPACT:
            return dropdown
        return CategoryMenuAnchor(
            dropdown,
            menu_style_provider=self._category_menu_base_style,
            mobile=self._mobile_item_actions,
            menu_height=self._category_menu_height(),
            field_height=pinned_field_height(self.page.platform),
        )

    def _set_category_menu_row(self, row: ft.Row, dropdown: ft.Dropdown) -> None:
        current = row.controls[0]
        content = current.wrapped if isinstance(current, FieldSurface) else current
        if isinstance(content, CategoryMenuAnchor):
            content.restore()
        anchor = self._category_menu_anchor(dropdown)
        # An unchanged field keeps its box, and with it the client's state.
        if not isinstance(current, FieldSurface) or anchor is not content:
            row.controls = [FieldSurface(anchor)]

    def _category_option_lines(
        self, options: list[ft.DropdownOption], *, fit_content: bool = False
    ) -> list[ft.DropdownOption]:
        return category_menu_options(
            options,
            mobile=self._mobile_item_actions,
            row_height=self.category_menu_row_height,
            fit_content=fit_content,
            entity_label=self._entity_label,
        )

    def _category_form_option(self, identifier: str, name: str) -> ft.DropdownOption:
        return self._category_option(identifier, self._entity_display_name(identifier, name))

    @staticmethod
    def _entity_display_name(identifier: str, name: str) -> str:
        return entity_display_name(identifier, name)

    def _with_code(self, identifier: str, label: str) -> str:
        return f"{label} ({identifier})" if self.show_codes else label

    @staticmethod
    def _code_caption(identifier: str) -> ft.Text:
        return ft.Text(identifier, size=12, color=ft.Colors.OUTLINE)

    @staticmethod
    def _selector_text(label: str, suffix: str | None) -> ft.Text:
        return ft.Text(
            label,
            max_lines=2,
            spans=(
                [
                    ft.TextSpan(
                        f" ({suffix})",
                        style=ft.TextStyle(size=12, color=ft.Colors.OUTLINE),
                    )
                ]
                if suffix
                else None
            ),
        )

    def _choice_suffixes(
        self,
        labels: dict[str, str],
        ambiguous: Collection[str] = (),
        names: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Selector suffixes: every code when shown, else hierarchy for colliding names."""
        if names is None:
            ledger = self.journal.ledger if self.journal is not None else None
            names = ledger_names(ledger) if ledger is not None else {}
        return choice_suffixes(
            labels, labels, names, self.tr, show_codes=self.show_codes, ambiguous=ambiguous
        )

    @staticmethod
    def _ambiguous_identifiers(labels: list[tuple[str, str]]) -> set[str]:
        return ambiguous_identifiers(labels)

    def _category_form_options(self, entities: list[tuple[str, str]]) -> list[ft.DropdownOption]:
        labels = [
            (identifier, self._entity_display_name(identifier, name))
            for identifier, name in entities
        ]
        ambiguous = self._ambiguous_identifiers(labels)
        suffixes = self._choice_suffixes(dict(labels), ambiguous)
        return [
            self._category_option(identifier, label, suffix=suffixes.get(identifier))
            for identifier, label in labels
        ]

    def _category_option(
        self, identifier: str, label: str, *, suffix: str | None = None
    ) -> ft.DropdownOption:
        return ft.DropdownOption(
            key=identifier,
            text=f"{label} ({suffix})" if suffix else label,
            content=ft.Container(
                self._entity_label(identifier, self._selector_text(label, suffix)),
                padding=ft.Padding.only(left=16 * (identifier.count(":") - 1)),
            ),
        )

    def _held_currencies(self, account: Account) -> tuple[str, ...]:
        """What an account holds: its declared currencies, else those it was used in."""
        journal = self.journal
        return journal.ledger.account_currencies(account.id) if journal else account.currencies

    def _account_options(
        self,
        accounts: list[Account],
        *,
        include_currency: bool = True,
        use_dropdown_icon: bool = True,
    ) -> list[ft.DropdownOption]:
        labels = [
            (
                account,
                (
                    account_label(
                        self._entity_display_name(account.id, account.name),
                        self._held_currencies(account),
                    )
                    if include_currency
                    else self._entity_display_name(account.id, account.name)
                ),
            )
            for account in sorted(accounts, key=lambda account: account.id.split(":"))
        ]
        duplicates = Counter(label for _, label in labels)
        suffixes = self._choice_suffixes(
            {account.id: label for account, label in labels},
            {account.id for account, label in labels if duplicates[label] > 1},
        )
        return [
            ft.DropdownOption(
                key=account.id,
                text=(f"{label} ({suffixes[account.id]})" if account.id in suffixes else label),
                content=(
                    self._selector_text(label, suffixes[account.id])
                    if account.id in suffixes
                    else None
                ),
                leading_icon=(
                    self._entity_dropdown_icon(account.id)
                    if use_dropdown_icon
                    else self._entity_icon(account.id)
                ),
            )
            for account, label in labels
        ]

    def _category_dropdown_option(
        self, item: Category, *, suffix: str | None = None
    ) -> ft.DropdownOption:
        name = self._entity_display_name(item.id, item.name)
        label = f"{name} ({suffix})" if suffix else name
        return ft.DropdownOption(
            key=item.id,
            text=label,
            content=ft.Container(
                self._entity_label(item.id, ft.Text(label)),
                padding=ft.Padding.only(left=16 * (item.id.count(":") - 1), top=8, bottom=8),
            ),
        )

    @staticmethod
    def _can_be_parent(item: Category, today: date) -> bool:
        return item.active and not item.closed_by(today)

    def _category_parent_options(
        self, categories: tuple[Category, ...], root: str, today: date
    ) -> list[ft.DropdownOption]:
        options = [ft.DropdownOption(key="", text=self.tr("category_parent_none"))]
        items = [
            item
            for item in sorted(categories, key=lambda item: item.id.split(":"))
            if self._can_be_parent(item, today) and item.id.startswith(f"{root}:")
        ]
        labels = {item.id: self._entity_display_name(item.id, item.name) for item in items}
        suffixes = self._choice_suffixes(
            labels,
            self._ambiguous_identifiers(list(labels.items())),
            {item.id: self._entity_display_name(item.id, item.name) for item in categories},
        )
        options.extend(
            self._category_option_lines(
                [
                    self._category_dropdown_option(item, suffix=suffixes.get(item.id))
                    for item in items
                ],
                fit_content=True,
            )
        )
        return options

    def _refresh_category_parent_options(self) -> None:
        root = self.category_root.value or "Expenses"
        categories = (
            self.journal.ledger.categories
            if self.journal is not None and self.journal.ready
            else ()
        )
        today = (
            self.journal.today()
            if self.journal is not None and self.journal.ready
            else date.today()
        )
        options = self._category_parent_options(categories, root, today)
        self.category_parent.options = options
        if self.category_parent.value and self.category_parent.value not in {
            option.key for option in options
        }:
            self.category_parent.value = ""
        self.category_parent.label = self.tr("code_suggestion_parent")
        self.category_parent.leading_icon = self._entity_dropdown_icon(
            self.category_parent.value or ""
        )

    def _create_account(self, event: ft.Event[ft.Button]) -> None:
        journal = self._require_journal()
        source = journal.source
        icon_store = self.icons
        icon = IconDraft(
            self.page,
            self.language,
            icon_store.assets.values() if icon_store is not None else (),
            ai_settings=self.ai_settings,
            reference_icons=self._reference_icons(journal),
            reveal_duration=lambda: self.reveal_duration,
            target=lambda: IconTarget(
                self.account_name.value or "",
                self.account_id.value or "",
                category=False,
                draft=True,
            ),
        )
        icon_heads = dict(icon_store.heads) if icon_store is not None else {}
        identifier = ""
        today = self._today()
        account_opened = DateTimeFields(
            self.language,
            self._effective_zone(),
            today,
            device_zone=self._picker_zone(),
            compact=True,
            show_accounting_date=True,
        )
        account_opened.occurred.label = self.tr("account_opened_date")
        opening_effective = DateTimeFields(
            self.language,
            self._effective_zone(),
            today,
            device_zone=self._picker_zone(),
            compact=True,
            show_accounting_date=True,
        )
        opening_effective.occurred.label = self.tr("opening_balance_date")

        async def save() -> str | None:
            nonlocal identifier
            if journal.source != source:
                raise ConflictError("crud_stale")
            root = self.account_root.value or "Assets"
            code = validate_account_code(
                self.account_id.value or "",
                root,
                self._existing_identifiers(journal),
            )
            if code.collision:
                raise LedgerError("crud_code_collision")
            if not code.valid:
                raise LedgerError("crud_code_invalid")
            backup = await journal.create_account(
                code.code,
                self.account_name.value or "",
                self.currency.value or "",
                self.opening.value or "",
                root=root,
                opened=date.fromisoformat(account_opened.values()[0]),
                opening_date=date.fromisoformat(opening_effective.values()[0]),
            )
            identifier = code.code
            self.account_id.value = self.account_name.value = self.opening.value = ""
            self.account_code_manual = False
            return backup

        async def save_icon() -> None:
            await self._assign_created_icon(
                journal, icon_store, icon, identifier, icon_heads.get(identifier, ())
            )

        self._update_account_suggestion()
        self._edit_dialog(
            self.tr("account_form_title"),
            [
                ft.Row([FieldSurface(self.account_root)]),
                FieldSurface(self.account_name),
                icon,
                FieldSurface(self.account_id),
                self.account_suggestion_status,
                self.account_suggestion_regenerate,
                ft.Row([FieldSurface(self.account_suggestion_alternatives)]),
                FieldSurface(self.currency),
                FieldSurface(self.opening),
                account_opened,
                opening_effective,
            ],
            journal,
            save,
            stretch=True,
            after_save=save_icon,
        )

    def _account_type_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        self._refresh_labels()
        self._update_account_suggestion()
        self.page.update()

    def _render_default_account(self) -> None:
        journal = self.journal
        ready = journal is not None and journal.ready
        self.default_account.disabled = self.default_account_save.disabled = not ready
        if self.default_account_journal is not journal:
            self.default_account.value = self.default_account_id or ""
            self.default_account_original = self.default_account_id
            self.default_account_journal = journal
        accounts = journal.ledger.accounts if journal is not None else ()
        today = journal.today() if journal is not None and ready else date.today()
        active = {account.id for account in accounts if account.usable(today)}
        options = [ft.DropdownOption(key="", text=self.tr("default_account_none"))]
        options += self._account_options(
            [account for account in accounts if account.usable(today)],
            use_dropdown_icon=False,
        )
        selected = self.default_account.value
        if selected and selected not in active:
            unavailable = next((account for account in accounts if account.id == selected), None)
            label = (
                account_label(unavailable.name, self._held_currencies(unavailable))
                if unavailable is not None
                and unavailable.name
                and unavailable.name != unavailable.id
                else self._with_code(selected, self._entity_display_name(selected, ""))
            )
            options.append(
                ft.DropdownOption(
                    key=selected,
                    text=self.tr("default_account_unavailable_choice", identifier=label),
                )
            )
        if [
            (o.key, o.text, o.leading_icon.src if isinstance(o.leading_icon, ft.Image) else None)
            for o in options
        ] != [
            (o.key, o.text, o.leading_icon.src if isinstance(o.leading_icon, ft.Image) else None)
            for o in self.default_account.options
        ]:
            self.default_account.options = options
        self.default_account_notice.value = self.tr("default_account_unavailable")
        self.default_account_notice.visible = (
            ready and self.default_account_id is not None and self.default_account_id not in active
        )
        self.default_account.leading_icon = self._entity_dropdown_icon(
            self.default_account.value or ""
        )

    async def _save_default_account(self, event: ft.Event[ft.Button]) -> None:
        async def save() -> None:
            journal = self._require_journal()
            if journal is not self.default_account_journal:
                raise ConflictError("crud_stale")
            selected = parse_default_account(self.default_account.value)
            if selected is not None and not any(
                account.id == selected and account.usable(journal.today())
                for account in journal.ledger.accounts
            ):
                raise PreferencesError("default_account_unavailable")
            await self._save_shared_default("account", selected, self.default_account_heads)
            self._set_message("default_account_saved")

        await self._action(save)

    async def _save_default_fee(self, event: ft.Event[ft.Button]) -> None:
        async def save() -> None:
            journal = self._require_journal()
            if journal is not self.default_fee_journal:
                raise ConflictError("crud_stale")
            if self.default_fee.value is None:
                raise PreferencesError("fee_categories_invalid")
            selected = self.default_fee.value or None
            settings = FeePreferences(self.fee_branches_draft, selected)
            if journal.source != self.default_fee_source:
                raise ConflictError("crud_stale")
            if (
                selected is not None
                and (
                    selected != BANK_FEES
                    or any(c.id == BANK_FEES for c in journal.ledger.categories)
                )
                and not journal.ledger.category_usable(selected, journal.today())
            ):
                raise LedgerError("incoming_category")
            await self._save_shared_default("commission", settings, self.default_fee_heads)
            self.default_fee_notice.visible = False
            self._set_message("default_fee_saved")

        await self._action(save)

    @property
    def default_fee_category(self) -> str | None:
        return self.fee_preferences.default

    def _default_fee_choice(self) -> str | None:
        """The selector value for the published default: blank in a conflict, "" for none."""
        if self.shared_defaults and "commission" in self.shared_defaults.conflicts:
            return None
        return self.fee_preferences.default or ""

    def _fee_category_options(
        self, journal: Journal, branches: tuple[str, ...], *, retained: str | None = None
    ) -> list[ft.DropdownOption]:
        today = journal.today()
        items = {
            category.id: category.name
            for category in journal.ledger.categories
            if category.id.startswith("Expenses:")
            and (
                category.id == retained
                or (
                    journal.ledger.category_usable(category.id, today)
                    and fee_category_in_branches(category.id, branches)
                )
            )
        }
        if not any(
            c.id == BANK_FEES for c in journal.ledger.categories
        ) and fee_category_in_branches(BANK_FEES, branches):
            items[BANK_FEES] = self.tr("transfer_bank_fees")
        labels: list[tuple[str, str]] = []
        for identifier in sorted(items, key=lambda identifier: identifier.split(":")):
            category = next(
                (item for item in journal.ledger.categories if item.id == identifier),
                None,
            )
            unavailable = identifier == retained and (
                not journal.ledger.category_usable(identifier, today)
                or not fee_category_in_branches(identifier, branches)
            )
            if unavailable:
                display = (
                    category.name
                    if category is not None and category.name and category.name != identifier
                    else items[identifier]
                    if identifier == BANK_FEES
                    else self._with_code(identifier, self._entity_display_name(identifier, ""))
                )
                label = self._category_label(
                    identifier,
                    self.tr("default_account_unavailable_choice", identifier=display),
                )
            else:
                label = self._category_label(
                    identifier,
                    self._entity_display_name(identifier, items[identifier]),
                )
            labels.append((identifier, label))
        ambiguous = self._ambiguous_identifiers(
            [(identifier, label.strip()) for identifier, label in labels]
        )
        suffixes = self._choice_suffixes(
            {identifier: label.strip() for identifier, label in labels},
            ambiguous,
            {
                **ledger_names(journal.ledger),
                **{identifier: label.strip() for identifier, label in labels},
            },
        )
        return self._category_option_lines(
            [
                ft.DropdownOption(
                    key=identifier,
                    text=f"{label} ({suffixes[identifier]})" if identifier in suffixes else label,
                    content=ft.Container(
                        self._entity_label(
                            identifier,
                            self._selector_text(label.strip(), suffixes.get(identifier)),
                        ),
                        padding=ft.Padding.only(left=16 * (identifier.count(":") - 1)),
                    ),
                )
                for identifier, label in labels
            ]
        )

    def _render_fee_settings(self) -> None:
        if self.journal is None or not self.journal.ready:
            return
        items = {
            category.id: category.name
            for category in self.journal.ledger.categories
            if category.id.startswith("Expenses:")
        }
        if BANK_FEES not in items:
            items[BANK_FEES] = self.tr("transfer_bank_fees")
        for identifier in (*items, *self.fee_branches_draft):
            parts = identifier.split(":")
            for length in range(1, len(parts) + 1):
                path = ":".join(parts[:length])
                items.setdefault(path, parts[length - 1])
        items["Expenses"] = self.tr("fee_categories_all")
        choices = tuple(
            (
                identifier,
                self._entity_display_name(identifier, items[identifier]),
                fee_category_in_branches(identifier, self.fee_branches_draft),
                any(identifier.startswith(branch + ":") for branch in self.fee_branches_draft),
            )
            for identifier in sorted(items, key=lambda identifier: identifier.split(":"))
        )
        if choices != self.fee_choices_state:
            self.fee_choices_state = choices
            self.fee_category_choices.controls = [
                ft.Container(
                    self._entity_label(
                        identifier,
                        ft.Checkbox(
                            label=label,
                            data=identifier,
                            value=checked,
                            disabled=inherited,
                            on_change=self._fee_branch_changed,
                        ),
                    ),
                    padding=ft.Padding.only(left=16 * identifier.count(":")),
                )
                for identifier, label, checked, inherited in choices
            ]
        options = self._fee_category_options(
            self.journal, self.fee_branches_draft, retained=self.default_fee.value
        )
        if self.default_fee.value and self.default_fee.value not in {o.key for o in options}:
            unavailable = next(
                (
                    category
                    for category in self.journal.ledger.categories
                    if category.id == self.default_fee.value
                ),
                None,
            )
            label = (
                unavailable.name
                if unavailable is not None and unavailable.name != unavailable.id
                else self._with_code(
                    self.default_fee.value, self._entity_display_name(self.default_fee.value, "")
                )
            )
            options.append(
                ft.DropdownOption(
                    key=self.default_fee.value,
                    text=self.tr("default_account_unavailable_choice", identifier=label),
                )
            )
        options.insert(0, ft.DropdownOption(key="", text=self.tr("default_fee_none")))
        self.default_fee.leading_icon = self._entity_dropdown_icon(self.default_fee.value or "")
        if [
            (o.key, o.text, o.leading_icon.src if isinstance(o.leading_icon, ft.Image) else None)
            for o in options
        ] != [
            (o.key, o.text, o.leading_icon.src if isinstance(o.leading_icon, ft.Image) else None)
            for o in self.default_fee.options
        ]:
            self.default_fee.options = options

    def _fee_branch_changed(self, event: ft.Event[ft.Checkbox]) -> None:
        identifier = str(event.control.data)
        branches = set(self.fee_branches_draft)
        if event.control.value:
            branches = {branch for branch in branches if not branch.startswith(identifier + ":")}
            branches.add(identifier)
        else:
            branches.discard(identifier)
        self.fee_branches_draft = tuple(sorted(branches))
        if self.default_fee.value and not fee_category_in_branches(
            self.default_fee.value, self.fee_branches_draft
        ):
            self.default_fee.value = None
        self._render_fee_settings()
        self.page.update()

    async def _apply_default_fee(self) -> None:
        journal = self._require_journal()
        if self.shared_defaults is not None and (
            "commission" in self.shared_defaults.conflicts or not self.shared_defaults.loaded
        ):
            await journal.set_default_fee_category(None, journal.source)
            self.default_fee_notice.visible = True
            self.default_fee_notice.value = self.tr("shared_settings_conflicts")
            return
        try:
            await journal.set_default_fee_category(self.default_fee_category, journal.source)
        except LedgerError as exc:
            if str(exc) != "incoming_category":
                raise
            await journal.set_default_fee_category(None, journal.source)
            self.default_fee_notice.value = self.tr("default_fee_unavailable")
            self.default_fee_notice.visible = True
        else:
            self.default_fee_notice.visible = False

    def _create_category(self, event: ft.Event[ft.Button]) -> None:
        journal = self._require_journal()
        source = journal.source
        icon_store = self.icons
        icon = IconDraft(
            self.page,
            self.language,
            icon_store.assets.values() if icon_store is not None else (),
            ai_settings=self.ai_settings,
            reference_icons=self._reference_icons(journal),
            reveal_duration=lambda: self.reveal_duration,
            target=lambda: IconTarget(
                self.category_name.value or "",
                self.category_id.value or "",
                category=True,
                draft=True,
            ),
        )
        icon_heads = dict(icon_store.heads) if icon_store is not None else {}
        identifier = ""
        category_opened = DateTimeFields(
            self.language,
            self._effective_zone(),
            device_zone=self._picker_zone(),
            compact=True,
        )
        category_opened.occurred.label = self.tr("category_available_date")

        async def save() -> str | None:
            nonlocal identifier
            if journal.source != source:
                raise ConflictError("crud_stale")
            root = self.category_root.value or "Expenses"
            parent = self.category_parent.value or None
            code = validate_category_code(
                self.category_id.value or "",
                root,
                self._existing_identifiers(journal),
                parent=parent,
            )
            if code.collision:
                raise LedgerError("crud_code_collision")
            if not code.valid:
                raise LedgerError("crud_code_invalid")
            backup = await journal.create_category(
                code.code,
                self.category_name.value or "",
                root=root,
                opened=date.fromisoformat(category_opened.values()[0]),
            )
            identifier = code.code
            self._reveal_category(identifier)
            self.category_id.value = self.category_name.value = ""
            self.category_parent.value = ""
            self.category_code_manual = False
            return backup

        async def save_icon() -> None:
            await self._assign_created_icon(
                journal, icon_store, icon, identifier, icon_heads.get(identifier, ())
            )

        self._refresh_category_parent_options()
        self._update_category_suggestion()
        self._edit_dialog(
            self.tr("category_form_title"),
            [
                ft.Row([FieldSurface(self.category_root)]),
                ft.Row([FieldSurface(self._category_menu_anchor(self.category_parent))]),
                FieldSurface(self.category_name),
                icon,
                FieldSurface(self.category_id),
                self.category_suggestion_status,
                self.category_suggestion_regenerate,
                ft.Row([FieldSurface(self.category_suggestion_alternatives)]),
                category_opened,
            ],
            journal,
            save,
            stretch=True,
            after_save=save_icon,
        )

    def _category_type_changed(self, event: ft.Event[ft.Dropdown]) -> None:
        self._refresh_category_parent_options()
        self._update_category_suggestion()
        if self.page:
            self.page.update()

    def _overflow_selected(self, event: ft.Event[ft.PopupMenuItem]) -> None:
        screen = event.control.data
        assert isinstance(screen, str)
        self._navigate(screen)

    def _screen_padding(self) -> ft.Padding:
        if self._inbox_shown():
            return ft.Padding.symmetric(horizontal=12)
        return ft.Padding.symmetric(horizontal=20, vertical=12)

    def _screen_frame(self) -> ft.Container:
        return ft.Container(
            expand=True,
            padding=self._screen_padding(),
            content=self.screen_host,
        )

    def _show_screen(self, screen: str) -> None:
        if screen == "journal" and not self.show_codes:
            # The viewer belongs to the Beancount features; an old visit or route lands here.
            screen = "settings"
        changed = screen != self.current_screen
        self.current_screen = screen
        self._menu_focus_visible = False
        self._style_menu_focus()
        self._refresh_labels()
        if screen == "reports":
            self._render_reports()
        self._apply_layout((self.page.width or self.page.window.width) if self.page else 390)
        if changed:
            # A fresh boundary prevents Flet from applying stale offscreen child diffs
            # after it has already serialized the remounted screen.
            self.body.controls[-1] = self._screen_frame()
            if (
                screen == "settings"
                and not self.updates_revealed
                and not self.notification_settings_reveal
                and self.updates is not None
                and self.updates.available_update() is not None
            ):
                self.updates_reveal = self.updates_revealed = True
            if (
                screen == "settings"
                and self.notification_available
                and self.notification_settings is not None
            ):
                self.page.run_task(self.notification_settings.load)
            if screen == "journal":
                self.page.run_task(self.journal_viewer.refresh)
        self._note_shown_block()
        if self.page:
            self.page.update()
        if self.notification_inbox is not None and not self._inbox_shown():
            self.notification_inbox.leave()

    @property
    def screen_history(self) -> list[str]:
        return [visit.screen for visit in self._history]

    def _save_visit(self) -> None:
        if self.current_screen == "transactions":
            self._history[self.history_index] = NavigationVisit(
                self.current_screen, self.operations.location(), self.notification_inbox_open
            )

    def _restore_visit(self, index: int) -> None:
        left_inbox = self._inbox_shown()
        self._save_visit()
        self.history_index = index
        visit = self._history[index]
        self.notification_inbox_open = visit.notification_inbox and self.notification_available
        # Settings opened the inbox, so return to its import section, not the page top.
        reveal = left_inbox and visit.screen == "settings" and self.notification_available
        if reveal:
            self.notification_settings_reveal = True
        if visit.operations is not None:
            self.operations.restore(visit.operations)
            self._refresh()
        self._show_screen(visit.screen)
        if not reveal:
            self._start_visit_at_top()
        if self.notification_inbox_open and self.notification_settings is not None:
            self.page.run_task(self.notification_settings.load_status)

    def _navigate(
        self,
        screen: str,
        *,
        operations: OperationsLocation | None = None,
        notification_inbox: bool = False,
    ) -> None:
        if self._browser_back_waiter is not None:
            self.page.run_task(self._navigate_after_browser_back, screen, operations)
            return
        self._save_visit()
        if (
            screen == self.current_screen
            and notification_inbox == self.notification_inbox_open
            and (operations is None or operations == self.operations.location())
        ):
            self._show_screen(screen)
            return
        del self._history[self.history_index + 1 :]
        self._history.append(NavigationVisit(screen, operations, notification_inbox))
        self.history_index += 1
        self.notification_inbox_open = notification_inbox
        if self.browser_routes:
            del self.browser_routes[self.history_index :]
            self._browser_route_sequence += 1
            route = f"/history/{self._browser_route_prefix}/{self._browser_route_sequence}"
            self.browser_routes.append(route)
            self._browser_pending_routes[route] = asyncio.Event()
            self.page.run_task(self._push_browser_route, route)
        if operations is not None:
            self.operations.restore(operations)
            self._refresh()
        self._show_screen(screen)
        self._start_visit_at_top()

    def _start_visit_at_top(self) -> None:
        # All screens share the body's scroll view, which otherwise keeps the old offset.
        if self.page:
            self.page.run_task(self._scroll_to_top)

    async def _scroll_to_top(self) -> None:
        # The inbox replaces the shared scroll view with its own list.
        if self._inbox_shown():
            return
        try:
            await self.body.scroll_to(offset=0, duration=0)
        except Exception as exc:
            self._error(exc, notify=True)
            self.page.update()

    async def _navigate_after_browser_back(
        self, screen: str, operations: OperationsLocation | None = None
    ) -> None:
        async with self._browser_route_lock:
            self._navigate(screen, operations=operations)

    def _setup_browser_navigation(self) -> None:
        self.browser_routes = [self.page.route]
        self._browser_history = BrowserHistory()
        self.page.on_route_change = self._browser_route_changed

    async def _push_browser_route(self, route: str) -> None:
        async with self._browser_route_lock:
            acknowledgement = self._browser_pending_routes[route]
            try:
                await self.page.push_route(route)
                await asyncio.wait_for(acknowledgement.wait(), timeout=10)
            finally:
                self._browser_pending_routes.pop(route, None)

    def _browser_route_changed(self, event: ft.RouteChangeEvent) -> None:
        acknowledgement = self._browser_pending_routes.pop(event.route, None)
        if acknowledgement is not None:
            acknowledgement.set()
            return
        if event.route not in self.browser_routes:
            logger.warning("Ignoring an unrecognized browser navigation route")
            return
        index = self.browser_routes.index(event.route)
        if index != self.history_index:
            self._restore_visit(index)
        if self._browser_back_waiter is not None:
            self._browser_back_waiter.set()

    def _back(self) -> bool:
        if self.history_index == 0:
            return False
        self._restore_visit(self.history_index - 1)
        return True

    def _forward(self) -> bool:
        if self.history_index + 1 == len(self._history):
            return False
        self._restore_visit(self.history_index + 1)
        return True

    def _back_clicked(self, event: ft.Event[ft.IconButton]) -> None:
        if self.browser_routes:
            self.page.run_task(self._browser_back)
        else:
            self._back()

    def _forward_clicked(self, event: ft.Event[ft.IconButton]) -> None:
        self._forward()

    def _menu_focus(self) -> dict[str, Any]:
        """The desktop menu's style for its states; None keeps Flet's own elsewhere.

        Arrow keys move keyboard focus into the menu and clicks elsewhere leave it
        there. Mark it with a ring, which cannot pass for the selection, and only
        after Tab. An outline, not a fill: Flutter keeps a fill's first opacity.
        """
        if not self.desktop_navigation:
            return {"overlay_color": None, "side": None}
        none = ft.BorderSide(0, ft.Colors.TRANSPARENT)
        ring = ft.BorderSide(2, ft.Colors.PRIMARY) if self._menu_focus_visible else none
        return {
            "overlay_color": {
                ft.ControlState.PRESSED: ft.Colors.with_opacity(0.1, ft.Colors.PRIMARY),
                ft.ControlState.HOVERED: ft.Colors.with_opacity(0.08, ft.Colors.PRIMARY),
                ft.ControlState.FOCUSED: ft.Colors.TRANSPARENT,
            },
            "side": {ft.ControlState.FOCUSED: ring, ft.ControlState.DEFAULT: none},
        }

    def _style_menu_focus(self) -> None:
        for button in (*self.desktop_rail_buttons, *self.bottom_buttons):
            assert button.style is not None
            button.style = replace(button.style, **self._menu_focus())

    def _navigation_key(self, event: ft.KeyboardEvent) -> None:
        if (
            not self.desktop_navigation
            or self.setup is not None
            or any(
                not isinstance(dialog, ft.SnackBar) and getattr(dialog, "open", False)
                for dialog in self.page._dialogs.controls
            )
        ):
            return
        if event.key == "Tab":
            self._menu_focus_visible = True
            self._style_menu_focus()
            self.page.update()
            return
        if event.shift or event.ctrl:
            return
        if self.page.platform == ft.PagePlatform.MACOS:
            if not event.meta or event.alt:
                return
            back, forward = event.key == "[", event.key == "]"
        else:
            if not event.alt or event.meta:
                return
            back, forward = event.key == "Arrow Left", event.key == "Arrow Right"
        if back:
            self._back()
        elif forward:
            self._forward()

    async def _browser_back(self) -> None:
        async with self._browser_route_lock:
            if self.history_index == 0:
                return
            if self._browser_history is None:
                raise RuntimeError("Browser history is not available.")
            waiter = asyncio.Event()
            self._browser_back_waiter = waiter
            try:
                await self._browser_history.back()
                await asyncio.wait_for(waiter.wait(), timeout=10)
            finally:
                self._browser_back_waiter = None

    async def _system_back(self, event: ft.Event[ScreenMenuBackScope]) -> None:
        dialogs = self.page._dialogs.controls
        active = next(
            (
                dialog
                for dialog in reversed(dialogs)
                if not isinstance(dialog, ft.SnackBar) and getattr(dialog, "open", False)
            ),
            None,
        )
        if isinstance(active, EditorDialog) and active.cancel_on_back is not None:
            active.cancel_on_back()
            await event.control.confirm_pop(False)
        elif self.page.pop_dialog() is not None:
            await event.control.confirm_pop(False)
        elif self.setup is not None:
            handled = self.setup.back()
            await event.control.confirm_pop(not handled)
            if handled:
                self.page.update()
        else:
            await event.control.confirm_pop(not self._back())

    def _bottom_selected(self, event: ft.Event[ft.TextButton]) -> None:
        screen = event.control.data
        assert isinstance(screen, str)
        self._navigate(screen)

    def _rail_changed(self, event: ft.Event[ft.NavigationRail]) -> None:
        if event.control.selected_index is not None:
            self._navigate(RAIL_DESTINATIONS[event.control.selected_index])

    def _go_accounts(self, event: ft.Event[ft.TextButton]) -> None:
        self._navigate("accounts")

    # First-run setup assistant -------------------------------------------------

    async def _resume_setup(self, has_folder: bool) -> None:
        if self.preferences is None:
            return
        try:
            state = decode_state(await self.preferences.get(SETUP_KEY))
        except SetupStateInvalid:
            logger.warning("Stored setup progress is unreadable; treating it as absent")
            state = None
        except Exception:
            logger.exception("Could not read setup progress")
            return
        if should_start(state, has_folder=has_folder):
            await self._show_setup(state or SetupState(SetupStatus.IN_PROGRESS))

    async def _show_setup(self, state: SetupState) -> None:
        wizard = SetupWizard(
            self, state, currency=region_currency(self.device_regions, date.today())
        )
        await wizard.start()
        self.setup = wizard
        if not await self.setup_save(wizard.state):
            wizard.save_failed = True
            wizard.render()

    async def _setup_requested(self, event: ft.Event[ft.TextButton]) -> None:
        if self.setup is not None or self.lock.locked():
            return
        await self._show_setup(SetupState(SetupStatus.IN_PROGRESS, manual=True))
        self._apply_layout(self.page.width or self.page.window.width)
        self.page.update()

    def setup_language_choice(self) -> str:
        return self.language if self.manual_language else "system"

    async def setup_set_language(self, value: str) -> None:
        await self._apply_language(value)

    def setup_android(self) -> bool:
        return self.page.platform == ft.PagePlatform.ANDROID and not self.page.web

    def setup_compact(self) -> bool:
        return self.screen_class == ScreenClass.COMPACT

    def setup_today(self) -> date:
        try:
            return self._today()
        except LedgerError:
            # The device timezone is not known yet; the system date is the best estimate.
            return date.today()

    def setup_timestamp(self) -> str:
        return datetime.now().astimezone().isoformat()

    def setup_zones(self) -> tuple[str, str | None]:
        try:
            return self._effective_zone(), self._picker_zone()
        except LedgerError:
            return "system", None

    def setup_folder_name(self) -> str:
        journal = self.journal
        if journal is not None and isinstance(journal.storage.folder, DesktopFolder):
            root = journal.storage.folder.root
            return root.name or root.as_posix()
        return self.journal_label or self.tr("setup_folder_unnamed")

    def setup_journal_name(self) -> str:
        return self._filename() or FILENAME

    async def setup_pick(self, intent: str) -> JournalRef | None:
        """Choose as "Open another journal" does, up to the point of opening."""
        try:
            ref = await self._setup_browse(intent)
            if ref is None or not await self._setup_confirm(ref):
                return None
            return ref
        except Exception as exc:
            self._error(exc, notify=True)
            return None

    async def _setup_browse(self, intent: str) -> JournalRef | None:
        existing = intent == "existing"
        if existing and self.bridge is None:
            ref = await self._pick_file()
            return None if ref is None else self._listed(ref)
        selected = await self._pick_folder()
        if selected is None:
            return None
        label = await self._picked_label(selected)
        name: str | None = FILENAME
        if existing and self.bridge is not None:
            names = journal_candidates(await list_journals(self.bridge, selected))
            if names:
                name = only_journal(names) or await self._setup_which(label, names)
        if name is None:
            return None
        ref = JournalRef(selected, name, label)
        return self._listed(ref) if existing else ref

    async def _setup_which(self, label: str | None, names: list[str]) -> str | None:
        chosen: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        JournalChoice(
            self.page,
            self.tr,
            folder=label or self.tr("setup_folder_unnamed"),
            names=names,
            copies={copy for name in names for copy in conflict_copies(name, names)},
            on_choose=chosen.set_result,
            on_cancel=lambda: chosen.set_result(None),
        ).open()
        self.page.update()
        return await chosen

    async def _setup_confirm(self, ref: JournalRef) -> bool:
        """Ask before the first opening of a file on Android, and make its snapshot."""
        if ref.filename.lower() == STORAGE_TEST:
            raise StorageError("error_journal_name")
        folder = self._folder_for(ref)
        if self._is_missing(await folder.locate(), ref):
            raise JournalMissing(JOURNAL_MISSING)
        probe = await self._first_open(folder, ref)
        if probe is None:
            return True
        answer: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        confirm_first_open(
            self.page,
            self.tr,
            filename=ref.filename,
            count=probe.recovery_transactions,
            on_open=lambda: answer.set_result(True),
            on_cancel=lambda: answer.set_result(False),
        )
        self.page.update()
        if not await answer:
            return False
        async with self.lock:
            await probe.accept_recovery()
        return True

    async def setup_open(self, ref: JournalRef) -> str | None:
        """Open the chosen journal; return a problem to show, if any."""
        async with self.lock:
            try:
                await self._open_journal(ref)
            except Exception as exc:
                self._set_error(exc)
                return self.message.value or self.tr("setup_folder_problem")
            finally:
                self._refresh()
        return None

    async def setup_folder_state(self) -> tuple[FolderFinding, str]:
        journal = self.journal
        if journal is None or not journal.ready:
            return FolderFinding.PROBLEM, self.message.value or ""
        traces = not journal.source and await self._setup_traces(journal)
        return classify_folder(journal.source, traces=traces), ""

    async def _setup_traces(self, journal: Journal) -> bool:
        """Other TextMoney files without a journal suggest an unfinished sync."""
        if (
            self.possible_conflict_copies
            or (self.shared_defaults is not None and self.shared_defaults.heads)
            or (self.icons is not None and self.icons.heads)
        ):
            return True
        try:
            return bool(await journal.storage.folder.list_backups())
        except (StorageError, OSError, TimeoutError) as exc:
            logger.warning("Backup listing for setup failed (%s)", type(exc).__name__)
            return False

    async def setup_reload(self) -> None:
        async with self.lock:
            journal = self.journal
            if journal is None:
                return
            try:
                await journal.load()
                if self._finish_due:
                    await self._finish_opening()
                else:
                    await self._scan_conflict_copies()
            except Exception as exc:
                self._set_error(exc)
            self._refresh()

    async def setup_create(self, candidate: str, expected_source: str) -> None:
        async with self.lock:
            journal = self._require_journal()
            try:
                backup = await journal.create_setup(candidate, expected_source)
            except Exception as exc:
                self._set_error(exc)
                raise
            finally:
                self._refresh()
            self._saved(backup)

    async def setup_publish_fees(self, branches: tuple[str, ...], default: str) -> bool:
        """Share the fee categories chosen in setup, once and never over existing ones.

        The journal is already written and cannot be rolled back, so a failure is
        logged and reported to the assistant instead of being raised.
        """
        try:
            async with self.lock:
                await self._load_shared_defaults()
                store = self._require_shared_defaults()
                if "commission" in store.heads:
                    return True
                await self._save_shared_default("commission", FeePreferences(branches, default), ())
                self._refresh()
                return True
        except (PreferencesError, StorageError, ConflictError, TimeoutError):
            logger.exception("Setup fee categories were not saved")
        except Exception:
            # Setup must still finish after its journal was written.
            logger.exception("Setup fee categories were not saved unexpectedly")
        return False

    async def setup_save(self, state: SetupState) -> bool:
        if self.preferences is None:
            return False
        try:
            return bool(await self.preferences.set(SETUP_KEY, encode_state(state)))
        except Exception:
            logger.exception("Could not save setup progress")
            return False

    async def setup_set_notification_import(self, enabled: bool) -> None:
        if self.notification_supported:
            await self._set_notification_import(enabled)

    def setup_close(self, destination: str) -> None:
        self.setup = None
        self._refresh()
        journal = self.journal
        if destination == "notifications" and self.notification_available:
            self._notification_open_settings()
        else:
            self._navigate(destination if destination in RAIL_DESTINATIONS else "home")
        self._apply_layout(self.page.width or self.page.window.width)
        self.page.update()
        if destination == "transaction" and journal is not None and journal.ready:
            try:
                self._transaction_dialog(journal)
            except Exception as exc:
                self._error(exc, notify=True)

    def setup_redraw(self) -> None:
        self.page.update()

    def _picker_zone(self) -> str | None:
        if self.bridge is not None and self.system_zone == "system":
            return None
        return self.system_zone

    def _today(self) -> date:
        return local_datetime(datetime.now().astimezone(), self._effective_zone()).date()

    def _diagnostics(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.diagnostics.controls:
            from app.ui.beancount import BeancountDiagnosticsView
            from app.ui.home import StorageView

            self.diagnostics.controls.extend([BeancountDiagnosticsView(), StorageView()])
        self.diagnostics_visible = not self.diagnostics_visible
        self.diagnostics.visible = self.diagnostics_visible
        self._refresh_labels()
        self.page.update()
