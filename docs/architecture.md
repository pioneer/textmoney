# Architecture

The entry point is [src/main.py](../src/main.py). Importing it does not launch UI.
It loads central settings, configures logging and exception hooks, and calls the
imperative Flet application. No declarative component framework.

```text
src/main.py                 composition / startup
src/app/config.py          validated environment configuration
src/app/version.py         source/packaged version from project configuration
src/app/logging_config.py  logging policy and exception reporting
src/app/application.py     page lifecycle and event boundary
src/app/ui/finance.py      MVP screens, forms, polling and lifecycle
src/app/ui/home.py         home composition and preserved storage diagnostics
src/app/ui/home_budgets.py cached, filter-independent current-month Home summary
src/app/ui/journal_viewer.py bounded read-only source lines, highlighting and snapshot states
src/app/ui/transaction_source.py one transaction's Beancount text field, its error line and Copy
src/app/ui/refused_journal.py what replaces every data screen while the journal is refused
src/app/localization.py    gettext catalog loading, runtime language discovery and locale formatting
src/app/timekeeping.py     default clock and native date-picker timezone transport
src/app/ui/datetime_fields.py shared manual/date-picker/time-picker controls
src/app/ui/dialogs.py       shared desktop popup Escape/Cancel and Enter/Submit behavior
src/app/ui/palettes.py      light and dark colors of every color theme
src/app/ui/theme.py         the Flet theme built from one palette
src/app/ui/fields.py        the raised box behind inputs
src/app/ui/icons.py         icon catalogue, import, own pictures and AI icon picker
src/app/ui/icon_samples.py  AI sample chooser: category and account trees with search
src/app/ui/entity_labels.py  display names and code-free disambiguation of selector entries
src/app/ui/shared_summary.py read-only summary of the published shared defaults
src/app/domain/setup.py     first-run draft, single-commit setup plan, folder classification and resume rules
src/app/domain/setup_presets.py fixed codes of suggested first accounts and categories
src/app/ui/setup_wizard.py  first-run setup assistant screens and their host protocol
src/app/ui/ai_settings.py   local AI credentials and independent capability selectors
src/app/domain/updates.py   release versions, which release suits a device, due checks and stored state
src/app/infrastructure/updates.py GitHub release list over HTTPX with explicit failure reasons
src/app/ui/updates.py       Settings → About controls, announcement, dot source and update dialog
src/app/infrastructure/ai.py provider configuration and asynchronous AI calls
src/app/icons.py            validated icon assets and immutable sidecar assignment policy
src/app/icon_pictures.py    local candidates and emblem crops from a user's own picture
src/app/shared_defaults.py  journal-scoped immutable default account/commission revisions
src/app/budget_order.py     isolated budget-order revision group using shared sidecar mechanics
src/app/domain/budget_order.py hierarchy-preserving budget presentation ordering
src/app/infrastructure/record_files.py bounded desktop/SAF immutable-record I/O
src/app/infrastructure/icon_files.py icon-specific record policy
src/app/infrastructure/icon_cache.py content-addressed icon files native clients read by path
src/app/infrastructure/icon_sources.py offline snapshots of former icon collections
src/app/icon_catalogue/     vendored Material artwork and source license texts
src/app/ui/beancount.py    separate bundled-fixture action; lazy parser import
src/app/beancount_diagnostics.py   pure-Python syntax/editing/quantity experiment, not a full engine
src/app/fixtures/beancount/ synthetic bundled books, never user storage
src/app/domain/storage.py  SHA-256 and conflict error, no Flet imports
src/app/domain/backups.py  timestamped backup identities and tiered retention
src/app/domain/recovery.py checksummed, hash-only Android save records and classification
src/app/domain/ledger.py   explicit accounts, Decimal postings and running-balance checks
src/app/domain/operations.py bounded keyset history selection over the loaded ledger
src/app/domain/notification_rules.py bounded notification patterns and journal-aware draft validation
src/app/domain/notification_review.py fields a reviewed draft still lacks and arrival-time estimate
src/app/infrastructure/notification_store.py private bounded notification/rule state
src/app/infrastructure/notification_rule_codec.py strict local rule serialization
src/app/infrastructure/notifications_android.py validated Android notification bridge
src/app/infrastructure/notification_import.py manual checks and guarded reviewed journal saves
src/app/domain/notification_sharing.py what installs share about notifications and how copies merge
src/app/notification_sharing.py reading, merging and publishing the shared copy
src/app/infrastructure/notification_replica.py this install's copy of the shared state, in the private store
src/app/infrastructure/notification_share_files.py bounded desktop/SAF access to the shared directory
src/app/ui/notification_combine.py confirmation of the first rule merge
src/app/ui/notification_rules.py named-rule editor and sample testing
src/app/ui/notification_rule_test.py presentation of a rule test result
src/app/ui/notification_draft.py how a suggested transaction reads, on cards and in rule tests
src/app/ui/operation_summary.py one money movement as both operation rows and suggestions show it
src/app/ui/notification_settings.py source and rule settings panel
src/app/ui/notification_privacy.py access explanation and captured-data deletion dialogs
src/app/ui/notification_inbox.py two-tab notification review queue and its actions
src/app/ui/notification_cards.py triage sections, notification cards and processed rows
src/app/ui/notification_feedback.py inbox banners, empty states, results and undoable writes
src/app/ui/notification_marks.py review-form error states and remaining-field summary
src/app/ui/notification_old_history.py explicit old-notification recovery
src/app/ui/notification_recovery.py uncertain-save review
src/app/ui/notification_ai.py single-sample AI consent
src/app/ui/notification_samples.py shared example-notification labels and origin matching
src/app/ui/operations.py   one Operations page, reusable row slots and paging
src/app/domain/budgets.py  Fava-compatible daily allocation, calendar ranges and budget reports
src/app/domain/category_migration.py source-bound subtree migration plan and path remapping
src/app/ui/budgets.py      localized budget overview, report controls and definition management
src/app/journal.py         load/save coordination and isolated read-only journal snapshots, no Flet
src/app/infrastructure/beancount_journal.py lossless reading, directive splices and generation
src/app/infrastructure/ledgermill_journal.py the same reading on the accounting engine in `engine/`
src/app/infrastructure/engine_text.py the engine's copy of a journal: same lines, a few tokens written its way
src/app/infrastructure/engines.py which of the two readers is used; the only importer of the second
src/app/infrastructure/journal_rules.py rules and refusal texts both readers share
src/app/infrastructure/leftover_comments.py indented comments an old deletion left without an entry; the one repair of a refused journal
src/app/infrastructure/source_edits.py finds entries by recorded line, changes only their text and moves category branches
src/app/storage.py         shared read/backup/conflict/write policy and draft
src/app/infrastructure/    desktop I/O and Android bridge transport
extensions/finance-saf/    local Python/Dart service; existing native SAF libraries
extensions/notification-bridge/ Android notification listener and manual-check transport
extensions/popup-keyboard/ dropdown/dialog Escape and Android Back compatibility
engine/                   Rust binding over pinned Ledgermill; never imports app
tools/engine_build.py     engine wheels for Android, Linux and Windows builds; licence notices
tools/engine_check.py     the shipped engine against official Beancount; run by hand, not by `check`
src/app/notices/          generated licence notices that ship with the app
assets/                   canonical maintained assets
tests/                    non-GUI behavior and task contract tests
ui_tests/                 real-window flows on Linux, run by `inv test-ui`, not by `check`
ui_tests/android.py       drives the Dev APK over adb and Android's UI tree
ui_tests/android_app/     flows on an Android emulator, run by `inv test-ui-android`
tools/ui_test_host.py     Flutter host project for ui_tests
tools/android_emulator.py the emulator of those tests: SDK checks, start and stop, installing
tasks.py                  the sole project automation interface
```

Dependencies point inward: UI -> journal/domain and shared storage policy.
The small storage
session owns its `Folder` protocol and accepts desktop or Android adapters, plus
test fakes. It is intentionally a single module, not a service framework. Do not create empty
packages, generic repositories, dependency injection containers, or abstract
base classes in anticipation of features.
`JournalSnapshotSession` reads the selected adapter directly and records an immutable
state/source snapshot without touching the journal load/save baseline. Folder and read
generations discard stale results after a folder change or overlapping refresh.

A transaction's text is its own lines, from its date line to its last line that is not a
column-0 comment (`own_span`). `Journal.transaction_source` gives it, `check_transaction_text`
checks only its syntax, and `save_transaction_text` writes it in place through the usual
conflict-checked, backed-up `_change`/`_commit` (the chosen reader reads the whole result), for
any written transaction, including the ones the form cannot open. `transaction_draft` reads the
journal with the edited text in place and says whether the form can show it. `JournalPreview`
(`Journal.preview`) runs the form's own save code over the journal or a draft with a closed
folder, so that its `text` is what the form would write in place of the transaction; a save that
would also append something is refused. These use a parser and reader of their own, behind a
lock, because polls and saves use the main ones on other threads. A draft keeps one more copy of
the journal text and ledger while its editor is open.

`Journal.add_transactions_text` appends pasted Beancount text, exactly as written, in one
`_commit`: the chosen reader checks the whole journal with the text appended, so a transaction is
accepted exactly when the file would accept it, and the write is the usual backed-up,
conflict-checked one. It needs the new engine (`paste_needs_engine` otherwise) and accepts only
transactions and comments (`parse_transactions_text`). A transaction whose content fingerprint is
already in the loaded journal raises `PastedDuplicates` until the caller allows duplicates; a
refusal inside the text carries its line counted in the field as shown. `check_pasted_text` is the
live syntax check. `TransactionSourceView` also serves the new-transaction editor, with Paste in
place of Copy, when **Show Beancount features** and the new engine are on.

Category code/parent migrations are planned from the positions the chosen reader recorded:
only the entries whose text names the branch, and the branch's budgets, are parsed and changed,
and the chosen reader checks the whole result. `Journal` rechecks the plan against its reviewed
source, then it requires the storage session's opt-in `AtomicFolder` capability. Desktop
reuses its same-directory atomic replacement; Android SAF intentionally lacks that capability. There is no non-atomic migration fallback or new journal metadata.
UI owns the multi-step warning/acknowledgement and remaps shared commission settings only
after a verified journal commit, reporting any post-commit preference failure.

A journal whose text does not load raises `JournalRefused`, a `LedgerError` with
the reason and, where known, the line and column. `Journal.load` keeps it with the
source in `Journal.refusal`; only `load` sets it, because a refused save says
nothing about the open journal. While it is set, the UI shows
`RefusedJournalView` in place of every screen but Settings. It and the journal
viewer share `JournalSourceLines`, which splits lines on newlines only, as the
parser counts them. Opening a folder stops at a refused load, so `FinanceView`
remembers that shared settings, icons and notification sharing are still due and
attaches them on the first successful load.

A refusal at an indented comment with no entry above it, which deletions before
#124 could leave behind, carries a `CommentRepair` (`leftover_comments.py`): every
such comment of the file and the journal with them moved to column 0. The refused
view offers it only when the reader refused at one of those lines. After the
user confirms, `Journal.repair_leftover_comments` has the chosen reader check
the repaired text and then writes it through the ordinary `StorageSession.write`
(backup, conflict check, Android recovery) before loading again. It is written
even when another problem remains, which then becomes the refusal, but never when
the reader would still refuse at a repaired or remaining leftover line.

Journals are opened with the engine in `engine/` by default;
**Settings → Beancount** returns to `JournalCodec` (the choice is local to the device). `Journal` and `JournalSnapshotSession`
take a reader factory, so loading, polling, recovery, the check before every save
and the journal viewer use the chosen one. There is one way of reading: nothing
falls back to the other reader, so a journal the chosen one refuses stays closed.
`LedgermillReader` returns the same `Ledger` as `JournalCodec` and reports the
earliest problem in the file with the same text; the
[known differences](beancount-compatibility.md#accounting-engine-in-the-apps)
are listed with the engine. Rust hands transactions over as ready rows, and
calculations are evaluated in Python in the 28-digit context both readers use.
The reader gives the engine a copy from `engine_text`: a first-line heading blanked, short dates
padded, uncommon escapes and the operating currency written the engine's way, and an option line
written again blanked. It keeps every line break, so lines need no mapping and columns are mapped
back; the file and saves never see it, and the reader still finds every option line.
A letter flag and a number ending in a point are named in their refusal.
`Account.currencies` holds the declared currencies in the written order (empty means any) and
`Category.currencies` the ones a category is limited to; `Account.single_currency` and `allows`
answer the common questions. `Ledger.balances` is nested, `dict[account][currency]`, and refuses a
posting in a currency the account or category does not allow (`CURRENCY_NOT_ALLOWED`).
`account_currencies` lists the currencies an account declares or holds and `currency_choices` what a
form may offer for an account and categories; builders take `currency=` (transfers also
`destination_currency=`). Only the engine reader produces accounts with other than one currency.
Other `Equity:` accounts become read-only `Ledger.equity_accounts` (name, currencies, closing date),
and the currencies declared on the two TextMoney writes to become `Ledger.reserved_currencies`;
`Ledger.equity_allows` answers for all of them, and a save refuses a currency they lack before
anything is edited. Their transactions are `"external"`, and `ui/entity_labels.equity_names` names them.
A `close` gives its account or category a closing date (`Account.closed`, `Category.closed`);
`Ledger.balances` refuses a transaction after it, and forms, settings and notification drafts judge
availability against today. The engine's own findings refuse a `close` that does not follow its `open`.
A `pad` is read as the transaction the engine adds for it: Rust hands the paddings over as rows
(found by the pad's line in the engine's booking), and the reader appends them after the written
transactions as read-only `"padding"` transactions with a `Padding` (pad and balance lines, expected
amount) and the id `pad-line-{line}-{currency}`. They are never written, `Journal._editable` refuses
them, and they stay out of the notification duplicate scan and the external-change counts. A pad that
adds nothing is refused at its line, and `Journal._commit` names that line in the journal as it is.
A `balance` is read as a `BalanceCheck` on `Ledger.balance_checks`, and only the new engine reads it. The
engine's `assertion-failed` findings mark checks as failing (with the balance it worked out) instead of
refusing the journal; its other findings about a `balance` still refuse it at the line. The dialog's
live figure comes from `balance_before` / `RunningBalance` (same rules, no reload), and `Journal.save_balance_check`
reads the candidate with the engine before writing (`_commit(verify=...)`) and writes nothing if the new check does
not pass there. `Journal.new_check_failures` holds the checks a save made fail, for the status message.
An amount a journal leaves out is taken from the engine's own booking of the same text, found by its
line, so it is what Beancount works out; the file keeps it left out. The source index records which
written posting each posting comes from, so that an edit finds the lines of such a transaction, and
a form edit writes the amounts it assigns in full.
Both readers record where each entry starts. A save parses only the entries it
changes, with `JournalCodec`'s parser, and the chosen reader checks the whole
result before it is written. The duplicate index for imported notifications
still parses the whole journal with `JournalCodec`.

UI owns controls and navigation, not business decisions or raw HTTP/database
calls. Every new or changed popup must follow the
[popup keyboard convention](flet.md#required-popup-keyboard-convention):
desktop Escape invokes Cancel and Enter invokes the existing submit action,
respecting validation and disabled states. Shortcuts affect only the active popup
without losing a parent draft; Shift+Enter inserts multiline text.
Application-owned dialogs must use the shared `app.ui.dialogs.show_dialog` helper.
Main add/edit forms use its `EditorDialog` shell: compact widths through 599
logical pixels fill the available safe area; wider layouts keep a centered,
bounded dialog with a 560-pixel form, clamped by narrower windows. The form body
scrolls independently of the title and actions.
Flutter constrains it above the software keyboard, without Python-side inset
calculations or new navigation routes. The existing width classifier drives
layout updates without replacing the form controls or drafts. Editors opened
over another modal retain ordinary popup presentation for their lifetime;
nested category/icon/date pickers and deletion confirmations are unchanged.

The first-run setup assistant opens instead of the navigation shell when no folder
preference exists and no local setup state is stored (a fresh install), when a
stored run is unfinished, or on request from Settings or the Home welcome card.
It chooses a journal the same way **Open another journal** does. Its draft, step and the
SHA-256 of the journal text about to be written live only in the device-local
`textmoney.setup.v1` preference. `Journal.create_setup` performs one guarded
commit of standard `option`, `open` and opening-balance directives, rendered by
the ordinary helpers, and refuses unless the loaded journal is missing or zero
bytes and still unchanged. A resumed run recognises a completed save by that
digest instead of writing again; any other non-empty journal discards the draft.
The assistant writes no journal metadata beyond `name`. Its only sidecar write is one
shared-settings `commission` revision, published after the journal commit when fee
category was picked. It is skipped when the folder already has commission
settings. The two writes are not atomic: a failed publication is logged and reported,
the journal is not rolled back, and setup still finishes.

Optional [entity icons](entity-icons.md) are stored beside the journal in an
append-only sidecar directory, never in Beancount metadata. Icon selection uses
the bundled offline catalogue, a user-imported image or optional AI generation;
assigned images and attribution render offline.
Icon failures do not disable otherwise-valid financial journal access.

Optional AI Settings are device-local. API keys use Flet Secure Storage
(Android Keystore-backed storage, Windows secure storage, and Linux Secret
Service), never ordinary preferences or journal sidecars. Android backup and
device-transfer rules exclude the encrypted credential and wrapped-key files.
A working Secret Service is required to manage keys on Linux. Browser previews cannot manage
keys. The model selections are ordinary local preferences. Model menus offer
only models from providers whose API key is saved. Settings never make provider
requests, so they cannot confirm billing permissions or key validity; missing
keys and retired entries in the app's catalogue are flagged locally. Provider
errors are reported when a caller explicitly runs an AI operation. The
catalogue lists documented compatible models rather than
treating provider model-list responses as proof of input/output capability.

The optional version check is device-local and off by default. `domain/updates.py`
parses `vX.Y.Z[-alpha|beta|rcN]` tags (alpha < beta < rc < final), picks the highest
newer release that has a file for the device (Android: the first of `supported_abis`
with an APK; Windows setup EXE; Linux AppImage) and decides when a check is due.
`infrastructure/updates.py` makes one unauthenticated request for the public release
list and sends no data beyond a `TextMoney/<version>` user agent. `ui/updates.py` owns
the controls; `FinanceView` only builds them, runs the existing 5-second loop that
starts at most one check per 24 hours of the last attempt (successful or not) while
the app is visible, and shows the dot. State is one JSON preference
(`textmoney.update-check.v1`), never the journal or sidecars. Checks exist only in
packaged release builds (`version.packaged_release`), on Android, Windows and Linux,
not on web, and on Android only for `com.pioneer.textmoney`, since the Dev build is
another app. The user can also check manually. A failed automatic check changes only
the status line; nothing is downloaded or installed by the app.

The [AI service](../src/app/infrastructure/ai.py) uses HTTPX with explicit
credentials and the providers' HTTPS APIs. PydanticAI was considered, but its
[xAI image integration](https://pydantic.dev/docs/ai/guides/image-generation/#xai)
requires gRPC, for which the checked Android wheel indexes had no matching
wheel. The direct REST paths share a small transport and avoid depending on
native provider SDKs or a gateway. Image understanding supports OpenAI,
Gemini, xAI, Claude, Mistral and DeepSeek. Image generation supports OpenAI,
Gemini and xAI. Structured responses are requested as JSON and verified by a
caller-supplied validator before being returned. No fallback sends input to a
different model or provider. Using the backend sends the given input directly
to the configured provider and may incur charges. Icon generation uses the
configured image model; receipt parsing is not implemented.
An optional picker checkbox sends the existing icon as a reference for image
editing. SVG references are rendered locally to PNG, and reference provenance
is retained with the generated asset without asserting its resulting license.
The image is sent only after explicit selection and generation.
For a user's [own picture](entity-icons.md#your-own-picture), the understanding
model returns only a bounding box, which is validated locally; cropping and
background removal happen on the device.

[Shared defaults](shared-settings.md) use a separate `textmoney-settings/`
sidecar through the same bounded record adapters and existing SAF grant.
Account and combined commission-branch/default revisions have independent heads.
Saves explicitly publish, reject stale drafts, and can resolve reviewed conflicts.
Local legacy choices are draft seeds only; new forms use journal-scoped shared
values, while open forms retain their choices. Sidecar failures never disable
valid financial journal access. No settings are written into Beancount.
A third shared group, `show_codes`, is the value of **Show Beancount features**: it controls
whether account/category codes appear outside the create/edit forms, whether the journal
viewer entry is shown and whether the transaction editor offers the Beancount view (the name stays for compatibility with older versions); names are formatted only through `app/ui/entity_labels.py`
(see [shared settings](shared-settings.md#showing-codes)).

GNU gettext PO files in `locales/` are the editable translation source;
Invoke compiles them to packaged MO catalogs in `src/app/locale/`. Runtime
language choices are discovered from those compiled catalogs, with English as
the required fallback. A language is one PO file: adding it needs no Python,
because the catalog also owns its display conventions (date and number
patterns). See the [localization guide](localization.md) for adding a language,
validation, compilation and Weblate setup. One width classifier selects bottom navigation for compact displays and
a navigation rail for medium/expanded displays. The ordered rail destinations are
the single source for compact navigation: exclude Settings from the first four
destinations and put the remainder, followed by Settings, in a localized More
menu. Currently the bottom bar has five equal slots: Home, Transactions, the add
button, Budgets and Reports. A native BottomAppBar hosts the four navigation
buttons and the add button, retaining the platform bottom safe area. The bar has
no explicit Flet height: Flet applies it outside Flutter's safe area, which would
compress the 80-pixel buttons when system navigation is present. Merged semantics
expose each button and its selection as one action. The add button is a plus
without text; only the button itself reacts to taps, and it is disabled rather
than hidden while no journal can be written.

More is a PopupMenuButton at the end of the screen header, with Accounts,
Categories and a divider before Settings. The notification inbox replaces that
header, so its own menu carries the same entries under its three actions. Each
menu has its own items, because a control cannot be in two menus.
On screen changes the content frame is recreated around the retained screen host.
This avoids a stale offscreen list diff observed with Flet 1.1.2. The diff could
abort the patch for a remounted screen before the navigation bar updates.
Compact overflow screens, including Settings, keep the bar visible with no tab
selected; More is marked as selected for assistive technology. Opening or
dismissing More does not change the screen, selection or history. A session navigation-history cursor
tracks all destination changes, preserving screen state across Back, Settings
and resizing. Each Operations visit captures its account/category, immutable
scope, filter-panel visibility and a bounded-page cursor, not transaction pages.
History restoration reselects from the current ledger; changing journals resets
the paging position. Explicit drill-downs to different Operations scopes create
distinct visits even on the same screen. Filter edits and dialogs do not create
visits. Repeated destinations do not add visits; a new destination after Back
drops later visits. Native desktop platforms expose stable shared header
Back/Forward buttons, disabled at history boundaries, at every window width.
Alt+Left/Right navigate on Linux/Windows; Command+[/] navigate on macOS.
Shortcuts do not navigate through an open modal. Mobile/tablet layouts have no
in-app Back or Forward buttons, regardless of width. On Android, Flutter
dismisses an open dialog, popup menu, dropdown, or date/time picker before the
root view handles system Back; the root view then navigates screen history and
delegates at the start. On web, screen changes create browser history entries
and browser Back/Forward restore the same session cursor. Web is not a released
or validated platform.
Medium/expanded layouts use Home, Transactions, Budgets, Reports, Accounts, Categories and
Settings rail destinations without the header gear or More menu. Budgets
selects its own item in both layouts and has no temporary back-to-Reports action.
This follows available width, not the operating system.
Where **Add transaction** sits follows both. A desktop platform with a rail shows it as a
button at the end of the screen header; a compact window keeps the add button of the
bottom bar; a wide touch screen, such as an Android tablet, keeps the floating add button.
On a desktop platform, at every width, the header sits above the scrolling body and stays
in view. It is moved there once, when the view mounts, so that resizing never moves it.
Per-item action presentation is instead platform-based: Android/iOS use native
single-tap context menus with the item as their trigger; desktop platforms
generally retain inline action controls, including at compact widths. Web follows the
reported operating system. Category expansion arrows remain outside the popup
target. The whole mobile budget report/history item, including figures,
progress and padding, opens its menu; budget text stays selectable on desktop.
The full-width Main mobile budget preview row, including its whitespace, uses
the same tap menu. Desktop Main uses one trailing, keyboard-accessible three-dot
menu per budget and Recent activity row. Budgets offer contributing transactions
across currencies and actions for each current direct-budget definition (Edit,
Delete, Change, Stop). Recent activity offers Edit and confirmed Delete where
allowed, or Details for view-only entries. Editable opening balances offer Edit
without Delete. The dedicated Operations screen keeps its inline controls.
Native ink-enabled containers provide bounded touch feedback on item triggers.
Other tappable controls retain their native Material feedback. Tap-down captures
position only; the native completed-click callback opens Flet's ContextMenu,
so scrolling cancels activation without backend-driven animation.
Completed taps pass their local/global position to Flet's native ContextMenu;
Flutter fits the popup to screen edges. Accessible activation uses the trigger's
center. Menu entries reuse desktop action icons. Action labels share a constrained
row with their icon and wrap within the popup; entries grow beyond the minimum
48-pixel touch height when needed.
The shared UI helper dispatches existing button handlers with their original
payloads after Flutter dismisses the menu. It rejects changed journal/source,
navigation, Operations page/filter and budget/report contexts rather than
executing an old action from a native menu retained during refresh.
Operations retains one page of at most 50 transactions, selected with a bounded
heap rather than another sorted copy of the complete transaction list.
Quiet Newer/Older controls at both ends replace the page; Latest returns to
recent activity. Reused mutable row slots let Flet update the bounded row tree
without rebuilding every outer control. Row actions always receive current
source IDs. Paging runs off the event loop and discards results if the journal or
filters change while a request is pending. There is no retained page cache.
Full-day summaries and drill-downs stream the complete filtered history, not
just the visible page. The existing ledger and source journal still remain
fully loaded; this is not data-level streaming or a constant-memory parser.
An immutable Operations scope carries inclusive dates, currency, text search
and report posting membership alongside account/category selections. Report
drill-downs share their posting predicate with reporting calculations, including
Uncategorized rows. Budget previews render at most 50 newest matches and pass
their full scope/search to Operations; they remain read-only. Both handoffs
preserve their originating screen state and use the shared navigation history
instead of source-specific return actions.
Operations daily summaries include whole matching transactions, not category-only
report figures, and the UI explains that distinction.
Operations filter chips retain fixed control slots and toggle visibility, so
remounting the screen does not replay list insertions as duplicate filters.
The same screens and form state
are retained through resizing. Translation resources are separate from controls;
language/theme choices are saved locally. Domain functions use Python types and return results or raise meaningful
exceptions. Services decide retry, timeout, cancellation, and user-facing failure
semantics. Adapters expose expected errors without hiding unexpected failures.

Settings offers a color theme (Mint, Teal, Grey, Sunflower, Tangerine, Berry,
Violet or Espresso) separately from the light/dark/system appearance. Both are
saved on the device, never in the journal; no saved value, or an unknown one,
means Mint. `app.ui.palettes` holds one light and one dark palette per theme, and
`app.ui.theme` builds the whole Flet theme from a palette. Controls name
`ft.Colors` roles only, so a new choice replaces `page.theme` and
`page.dark_theme` without rebuilding any screen. These roles have a fixed meaning:

| Role | Used for |
| --- | --- |
| `SURFACE` | the page |
| `SURFACE_CONTAINER_LOW` | cards on the page |
| `SURFACE_CONTAINER` | cards inside dialogs |
| `SURFACE_CONTAINER_LOWEST` | fields and boxed buttons |
| `PRIMARY_CONTAINER` | the unfilled part of budget bars |
| `TERTIARY_FIXED` | total bands |
| `SECONDARY_CONTAINER` | icon tiles and information notes |
| `TERTIARY` | the add button |
| `TERTIARY_CONTAINER` | notices such as "May already be entered" |
| `PRIMARY_FIXED` | the selected tab |
| `SECONDARY_FIXED` | the bottom bar and side menu |
| `OUTLINE_VARIANT` | the faint edge of buttons and fields |

Error colors are the same in every theme, so over-budget bars are always the same
red. Cards have a soft background and no outline. Buttons, dropdowns and text
fields share rounded corners and an edge; text actions without a box stay plain.
On phones and tablets the corners are 12 pixels and the boxes have a faint edge and a
light shadow. On desktop platforms they are flat, with 8-pixel corners and a stronger
edge, the icon search box included; Create account, Create category, Create budget and
Budget history are 40 pixels high, like the header's Add transaction.

Desktop platforms also replace the surfaces of every theme with one neutral set per
appearance (`desktop_palette`): page, cards, dialogs, fields, side menu, bottom bar,
text and total bands. The theme's accents are unchanged: primary, the selected tab, icon
tiles, budget bars, notices and the add button. This follows the platform, not the window
width. A button given its own `ButtonStyle` takes Flet's defaults, not the theme's, for
whatever the style leaves out, and its `elevation` property overrides the style's, so
such a button states its shape and elevation itself.

Flet inputs cannot draw a shadow, so layouts place each
single-line field and dropdown in a `FieldSurface` (`app.ui.fields`), which draws
the box behind it and follows the field's visibility, width and height. Read the
input back from a layout with `field_of`.
Transaction leading icons have a rounded theme-aware background; grouping dates
and both report-month headings include a calendar icon. The main status line
uses matching small outlined-circle success, information or error/warning icons.
Assigned artwork, financial figures and interactions are unchanged.
Primary screens share the same header/status shell and 20-pixel horizontal
gutters, and fill the window at every width with no maximum. Accounts groups its
existing editable rows in full-width, vertically stacked currency cards,
matching Home's currency headings, ordering and border
treatment. Both views include inactive and zero-balance accounts, order configured
operating currencies first and remaining currencies alphabetically, and sort
accounts by display name then identifier within each group. Home's balance
heading links to Accounts; no duplicate balance section or destination is added.
An account that holds several currencies appears in each currency's card, and its Accounts row
opens Transactions or Check balance for that currency. Accounts ends with a "No currency yet" card
for accounts that declare no currency and hold nothing; Home leaves it out.
Categories remains an unframed list. On Accounts, Categories, and Budgets, page
actions fill the content width when it is below 560 logical pixels. Budget
history is outlined and stacks below Create budget in this layout. Above that
breakpoint the actions are compact and right-aligned. Soft card backgrounds
mark meaningful Home/Accounts currency, Operations summary,
Reports and Settings groups (16-pixel padding, 12-pixel corners), not whole
management screens. Settings actions align to the right of their own section;
Cancel precedes Save. Shared action and month-navigation layouts live in
`app.ui.layout`. Reports and Budgets use matching 16-pixel medium-weight month
headings, calendar icons and 48-pixel arrow targets. Budgets groups its month
navigation with Current month and the right-aligned filter toggle to avoid an
extra toolbar row. Screens keep 96 pixels of scroll clearance only where the
floating add button exists: wide touch screens.
On medium and expanded layouts, editable list rows use a faint, theme-aware
hover background spanning their content and actions. This includes Accounts,
category leaves, Operations and Home transactions, budget cards and dated budget
history; category parents retain their native header-only hover feedback.
Hover never makes a row clickable, highlights a whole subtree or replaces a
budget's existing report-reveal highlight. Compact layouts do not add this feedback.
On every device a row's hover, highlight and tap ripple has 8-pixel corners
(`ROW_RADIUS`), and budgets and their history stand in cards like the account
groups (`row_card`); a category shares its card with its subcategories.
In the desktop side menu and bottom bar, keyboard focus is a ring that appears
after Tab and goes with the next screen change. Flutter's arrow keys move focus
there too, and a filled highlight would look like a second selected item.
Operations account/category filters use matching input text and 16-pixel artwork
with name-only labels; category menus retain their hierarchy. Category menu
labels inherit the same native size and weight as account menu labels, including
transaction, commission, budget and parent selectors. Their row heights also
match account menus: 40 pixels on desktop, 48 pixels on mobile. Home currency balance
cards align along their top edges when displayed side by side.
Deletion confirmations, blocked-deletion notices and manual backup cleanup use a
26-pixel outlined warning icon in the theme's error color, inline with the title,
without changing their actions or shortcuts.

System language is resolved from `await page.get_device_info()` and its ordered
client `locales`, not `locale_configuration.current_locale` (the app override).
`on_locale_change` keeps that cached device choice current even while an explicit
app language is selected. The resolved language also configures Flet's own widgets.
Startup initially mounts only a language-neutral progress ring. Translated content,
navigation and the transaction action are revealed together after initial preferences
and journal restoration finish, avoiding a flash of the default English UI.
Startup failures exit the loading state and use the existing visible error reporting.

Configuration reads are centralized in `Settings.from_env`. Explicit `APP_DEBUG`
overrides the temporary packaged debug marker. Invalid values fail early, without
echoing potentially sensitive input. There is no dotenv loader or automatic
credential discovery in application code.

Do not block Flet's event loop with slow I/O. Use async APIs where supported and
await their results; own and observe background tasks, including cancellation.
Never leave detached failures as an invisible state change. UI handlers translate
known failures into an appropriate state; log unexpected failures with traceback
at the boundary and preserve the failure rather than silently returning success.

`assets/` is the single source. Flet packaging expects assets inside its app path,
so Invoke copies it to ignored `src/assets/` before build/mobile debug. Never edit
the staged copy. Generated Flutter files and native icons live under `build/`.
Run one build/mobile-debug task at a time in a checkout because they share staging.
`pyproject.toml` owns the app version and build number. Invoke generates ignored
`src/app/.release.json` for packaged About/version access and renames Android
development output to `textmoney-<version>.apk`. Production builds collect one
standalone APK per ABI as `dist/android/textmoney-<version>-<abi>.apk`, all with the
same project version code. Source runs read the project configuration;
no second maintained version constant is needed.

The journal format is standard Beancount wherever possible. Format extensions
(app-specific metadata, `custom` directives, reserved account conventions) need
explicit maintainer approval before they are introduced or changed. Approved:
`name` on `open` for display names (as read by the refried Fava extension and
used on commodities in Beancount's example; it is to replace `display-name`),
transaction `time` (quoted local `"HH:MM"` or
`"HH:MM:SS"`, as written by beangulp and sorted by autobean-format; it is to
replace `timestamp`), and Fava `custom "budget"` directives. `textmoney-active`
remains an approved visibility preference: it does not mean accounting closure.
New transactions have no persistent ID metadata. A source position identifies
an entry only within its captured source baseline. Native shared links connect
an expense and its reimbursements. Legacy/user metadata is preserved, not
globally stripped or treated as an authoritative transaction identity.
Expense, income and transfer edit forms reconstruct economic amounts from postings,
not stored fee-presentation metadata. The default fee category is a shared sidecar setting.
The form builds its reimbursement reference choices (every editable expense) only
when Reimbursement is chosen or a saved draft already links an expense; ledgers index
transactions by ID so edit lookups do not scan the journal.
Budget definitions use Fava-compatible native `custom "budget"` directives in the
same journal. The budget domain adapts Fava 1.30.16's MIT allocation/calendar/price
algorithms; its notice is shipped in `app/notices/fava.txt`. It uses a separate
28-digit Decimal context with reference ordering, without changing the existing
50-digit accounting reports. Fava and official Beancount remain development-only
oracles, not runtime engines. There are no envelopes or rollover rules. See
[budgeting](budgets.md) for calculation boundaries and reference tests.

Accounts and Categories are separate screens, each reusing its existing panel,
forms and actions; there is no shared Accounting tab container. A category's
**Add subcategory** row action uses the short category form shared with
transactions and budgets, shown as a main editor, so the Create category draft is
left alone. Saving from either form on Categories opens every parent of the new
category.
Budgets is a single screen available
from primary navigation. Reports contains only its reporting overview. Creation sits above the budget report
cards; dated limit actions reuse the existing budget dialogs, right-aligned beside
the card title. A Budget history button beside creation opens all dated definitions
in a dialog, including superseded, future and stopped limits. Budget filters cover
category, currency and overspending, not accounts.
All controls have a single parent and share the same journal and budget view
coordinator. Month, filters and open drafts persist across navigation, saves and
resizing. Compact navigation has four direct destinations and More; the
medium/wide rail has seven direct destinations.
Operations has optional account and category selectors, combined with AND.
The selectors start collapsed behind a filter icon; collapsing them preserves
active selections, indicated by the highlighted icon. Each selector includes
an All choice to remove its own filter. Options show assigned icons, and category
options reuse the parent-first indented hierarchy from category creation.
Account matching is exact; category matching includes colon-delimited descendants.
Account, date, currency and search filters retain whole transactions. A category
filter (or report drill-down) is a focus: its rows show, and its daily summaries
and report popups total, only the matching postings, with the payment total beneath
a row when it differs. Unfocused split payments show stacked category icons and
"first +N" (`domain/operations.py::split_row`; the posting predicate is shared
with `matching_transactions`). Filters do not affect Home or account balances.
Account/category receipt actions open Operations with that entity
selected, expand the selectors and clear the other filter. Selections survive navigation, resizing and
ordinary refreshes; missing entities are cleared. These are session-only UI
choices and do not modify the journal or shared settings.
Budget reports show only categories with their own effective budget, hiding
automatic parent totals without changing domain calculations.
Report rows do not expand or collapse; budgeted descendants are always visible
with indentation. A transactions icon sits beside each row's Edit/Delete actions.
The report UI is monthly only. An Operations-style dropdown filters budgeted
categories and their colon-delimited descendants. There is no Account filter.
Category, currency and overspending filters start hidden behind the filter icon.
Currency selection
filters displayed figures only, never converts amounts. Transaction text search
is confined to the drilldown. Advanced Fava-compatible domain calculations remain
covered by oracle tests but are not exposed as report modes.
New monthly definitions default to the first of the current month; historical
edits retain their effective date. Reporting runs off the UI loop and ignores
superseded work. Its owned task is cancelled on unmount.
Controls, open hierarchy/filter sections and input survive ordinary polling and
resizing. Journal/source guards and the existing storage pipeline protect budget
CRUD exactly as other edits. New future-dated definitions append instead of
rewriting history. External budget changes participate in reload summaries.

Babel is a pure-Python runtime formatter for Fava currency precision and journal
locale settings; it is not an accounting engine. Android extracts its bundled
locale data, like the parsers' grammar files, because Babel reads filesystem paths.
Transaction times are wall-clock values, not instants: no offset is persisted
and changing display/default timezone must not convert saved transaction times.

Stage 2's retained fixture parser action runs off the UI loop, imports its
dependencies lazily so failures do not prevent storage diagnostics startup, and returns
explicit PASS/FAIL diagnostics. The same action checks the accounting engine in `engine/` where
the build has it (Android, Linux, Windows). The official Beancount
engine is development-only:
tests compare shared explicit-unit totals and lossless edits against its loader
and inventory calculations. Stage 3 reuses that parser for a deliberately bounded
expense ledger. Parsing and validation run off the UI loop; existing
source text is retained verbatim outside targeted changes. New declarations and
transactions are appended; CRUD finds selected directives by the reader's line
positions and splices only their text, preserving other bytes. The changed
entry's own text must round-trip through the parser exactly before an edit is
allowed. Unsupported engine semantics block saving. There is no full booking
engine or generic persistence framework. See the
[Beancount reference scope](beancount-compatibility.md) and
[current supported format](journal-format.md).

Folder/language/theme/timezone preferences use Flet SharedPreferences on Android and a
local configuration file on desktop; Android's grant is separately retained by
SAF. Main and diagnostic folder choices use independent preference keys.
Operating currencies and active-state metadata are stored in the
Beancount journal. Edit dialogs capture the journal instance and source baseline:
poll/reload/folder changes cannot silently rebase an old draft. File contents are accessed directly through
the chosen adapter, never mirrored into app-private storage. Unsaved drafts and
desktop hash baselines are in memory only; Android additionally stores save hashes
and backup identifiers for crash review, never a second ledger. See the [report](android-storage-validation.md) for
backup safety, provider limitations, and device verification status. The same
adapters open any [journal name](journal-format.md#one-journal) under one rule,
which the Dart bridge checks again for itself; each journal has its own backup
namespace, and `storage-test.beancount` stays apart for diagnostics. TextMoney is local-first and works fully offline with ordinary
local Beancount files. An optional external synchronization client must provide a
[fully accessible local copy](synchronization.md#local-folders-and-sync-clients);
SAF access does not imply support for cloud-only providers. TextMoney does not
synchronize, access cloud APIs, merge changes or resolve conflicts.
No analytics or authentication is included.

Which journals were opened is one device preference, `textmoney.journals.v1`:
up to ten entries of folder, file name, Android folder name and whether a file
was ever seen there, the open one first, plus the identities of reconnected
journals. The earlier `textmoney.folder.v1` is only read, when the new one is
absent. `domain/journals.py` holds the name rule, backup prefixes, conflict-copy
pattern and this list; `ui/journal_picker.py` only asks, and
`ui/lost_journal.py` stands in for the data screens like the refused view does.
A journal that is `known`, or not named `textmoney.beancount`, is never created:
opening, reloading and polling ask the adapter to `locate` it, and report it as
not where it was. **Find it** reconnects it after a confirmation. Choosing a
journal never gives up the open one before the chosen file has been located, and
on Android a file never saved there is first read and confirmed; the
confirmation makes the same snapshot and save record as the recovery review.

Android picks a folder and then a file in it: the system's file picker would give
one document without its folder, leaving no place for backups and recovery
records. A permission is tied to the folder's path on the device's own storage,
so a moved or renamed folder cannot be followed.

Notification imports are in beta on native Android. A device-local switch
in Settings is off by default and reveals the import settings and Transactions
inbox when enabled. Turning it off preserves the configured sources, rules and
queue. **Apps to monitor** opens a searchable, scrollable source picker. Choices
apply immediately, and the rules for selected apps appear in Settings. Both show
each app's Android launcher icon; the picker requests icons for the listed apps
after it opens. Each rule card shows its position and name, its action as a
colored badge and a switch for its enabled state. On mobile, tapping the card
opens a menu of **Edit**, **Duplicate**, **Move up**, **Move down** (each off at
the end of the list) and **Delete**, which asks for confirmation; the switch and
the drag handle act on their own and never open the menu. New, duplicated and
AI-drafted rules start disabled. Settings
shows the connection status, checking mode and last check in one status card, with
a refresh icon as its only icon-only action, and offers a shortcut to Android
settings when access needs attention. Exactly one action is filled: the first that
applies of **Enable checking**, **Refresh status** (only while the status
is unknown), **Open Android settings**, **Apps to monitor** and **Import
notifications**; the rest are tonal or text. **Delete captured data** and **Reset
import history** sit last, under **Data on this device**, as red outlined buttons.
**Reset import history** deletes every record and raises each app's replay
cutoff to the current time, so an ordinary check cannot suggest an older
notification again. It keeps rules and app choices, leaves decisions already
shared in the data folder, and is refused while an unfinished save or undo
exists.
**Import notifications** opens the import inbox in one
tap; it neither checks nor changes anything. Its short help sits below it. It is
disabled, with a reason instead of the help, while no app is selected and nothing
was ever captured. Android Back returns from
the inbox to that section of Settings; the inbox's own arrow still goes to
Transactions. The inbox connects to the rule editor, optional AI consent and
reviewed journal saves.

Notification access is a system-wide permission, and selecting apps limits only
what TextMoney processes and keeps. While access is not granted, or its status is
unknown, **Enable checking** and **Open Android settings** first explain
this; Android's screen opens only on **Continue**. **About notification access**
repeats the explanation at any time. No "already seen" flag is stored.

**Turn off**, the Settings switch and deselecting an app apply at once, then say
what captured data remains and offer **Delete captured data** behind a
confirmation. Nothing is asked when nothing was captured. Deselecting covers that
app only; its unmatched and ignored samples are already erased by deselecting.
Nothing is pruned while the Settings switch is off, and the dialog says so.
Deletion erases text and drafts but keeps rules, app choices and the textless
records that suppress duplicates. No flow dismisses or changes an Android
notification, and the Skip, Accept and duplicate texts state that.

The native reader answers `active` with
`{"notifications": [...], "skipped": [...], "shown": [...]}`.
Selection rules live in the Android-free `NotificationSelection` Java class, so
the regular test suite compiles and runs them with a JDK: a group summary is
dropped only when its group has individual notifications from the same app, and
a title or body over 4,096 characters is left out instead of failing the read. A
skipped entry carries only the app id and key, never content. `shown` lists what
Android shows for the selected apps, dropped summaries and oversized entries
included, as app id, key and post time only. Python validates the shape strictly
and requires every notification and skipped key to be in `shown`.
`AndroidNotifications.read` returns the entries with the skipped count and what
was shown, and **Check now** tells the user how many were skipped.

The inbox has its own fixed app bar and tabs above the only scrolling list;
while it is open the shared page header and the add-operation button are hidden,
and wide screens keep the same column, centred. The app bar returns to
Transactions, states when notifications were last checked, runs **Check now** and
holds settings, old-notification recovery (**Add older notifications**) and
re-evaluation in its menu. When a check leaves out notifications that Android still
shows because they are older than the app's replay cutoff, its message says how
many and offers **Review**, which opens the same recovery. Transactions offers the
same explicit check through `NotificationInbox.check_now`, which also announces a
failure in a snackbar there, since the inbox's banner is not on screen. A notice
on the **Not processed** tab also offers the re-evaluation preview when the current
rules would sort recent samples differently.

The inbox has two tabs. **Not processed** groups notifications in triage order,
each group newest first: unresolved saves, suggested transactions, those ignored
by a rule, and those no rule decided (unmatched and possible duplicates). The
navigation badge counts only the first two. An item moves to **Processed** after
a verified import, or when the user accepts or skips it or confirms it is already
entered. A suggestion left unreviewed for 30 days also expires into Processed,
and deleting captured data moves pending suggestions there. Processed rows are
grouped by the day the notification was posted, and a tap offers undo and delete
(see below). Otherwise,
unmatched, ignored and possible-duplicate notifications stay unprocessed so rules
or a manual review can still use them. Pruning removes their text after seven
days, or beyond the 200 newest samples, and their record after 90 days or beyond
10,000 records, oldest first. At most 500 suggestions and unfinished saves wait
at once; further ones are not added until some are processed. All ages count
from when the notification was first recorded. A sample
left without text, including by deselecting its app or deleting captured data,
moves to Processed. A notification that arrives with neither a title nor a body,
such as the summary Android adds over bundled notifications, is not recorded.

A processed or ignored entry is listed only while its notification is still in
Android, matched by app, key and post time or a linked re-post. Suggestions and
unmatched notifications stay, since they may still have to be recorded. TextMoney gets no removal
event: a successful check marks the records of the selected apps that Android no
longer shows, and one that reappears is listed again. A failed or incomplete
check, an app that is not selected and a notification left out as too large
change nothing. The record is only hidden: it stays under the usual retention,
and its notification is not offered again. An unfinished import undo stays
listed. A note on the tab, its empty state
and **About notification access** say so.

Each decision records how and when it was made and the deciding rule. A reviewed
import also records a fingerprint of the transaction it appended: every token of
the directive except layout, so reformatting keeps it and any edit, including a
comment inside it, changes it. Nothing is added to the journal. A save that did
not append exactly one transaction, and an uncertain save resolved by hand, record
no fingerprint and cannot be undone.

**Delete entry** hides a processed record behind the five-second **Undo**. The
record stays under the usual retention and replay cutoff, so the notification is
not offered again, and the journal is not changed. Unlike leaving Android, which
is local and reversed when the notification reappears, a deletion is permanent
and, like other decisions, reaches the installs that
[share the data folder](#sharing-notification-state-between-installs).

**Undo** and **Undo import** retain no extra notification text. They read that one
notification from Android again, matched by app, key and post time or a linked
re-post, and sort it with the current rules. **Undo import** also requires the
journal the import was saved to, ready and without unsaved changes, and exactly
one transaction with the recorded fingerprint that no other import recorded. The
removal goes through the ordinary backed-up, conflict-checked write. Every other
case is refused with its reason and changes nothing
(`infrastructure/notification_undo.py`). The undo is noted before the journal
changes; after an interrupted or uncertain write, the transaction still being
present drops the note and its absence completes the undo, without writing to the
journal.

Cards are not tappable; every action is a labelled control, apart from the
**Posted again** and **May already be entered** rows, which open their own
dialog or sheet. A suggestion leads
with its signed amount, lists any fields still to complete inline and offers
**Review** or **Complete** beside **Skip**. Skipping a suggestion asks for
confirmation and offers review instead; with a possible journal duplicate it
opens the duplicate choices, which then also offer **Skip** and its usual
confirmation. That sheet, shown only on Android, fits a few matches and scrolls
many between a fixed title and fixed actions; a second tap while it is open opens
no other. **Cancel**, Back, a tap outside and swiping the sheet down leave it
without deciding or writing anything. A notification
ignored by a rule offers **Accept**,
and two or more offer **Accept all**. Unmatched ones offer **Create rule** and
**Skip**. Possible duplicates say why they are uncertain and offer **Apply
rules** and **Skip**, with **Create rule** in their menu. **Apply rules** previews
the current rules, shows how many journal transactions have the suggested amount
within a day of its date, and changes nothing until the duplicate risk is
acknowledged. A card
with linked re-posts has a **Posted again** row that opens the same preview to add
the newest one as a separate purchase; ignored cards show no row. Accepting,
skipping and **Mark as already entered** erase the item's captured text and write
nothing to the journal, so they wait behind a five-second **Undo**: the cards
leave at once, and the queue is written only when the snackbar closes. Processing
something else this way, re-evaluating, leaving the inbox, pausing the app or
recording the results of a check writes what is waiting first. A result message
never does: it waits until the Undo has ended, and only the latest one is shown.
Undo never writes, and an app that ends before the write leaves the items
unprocessed. A write refused because the
notification changed, or failed in storage, returns its card with the reason.

Brief results, including a saved review, appear in a snackbar; over the inbox the
shared status line is kept for problems. Conditions that need attention, such as
missing notification access, a failed check, queue capacity or expired
suggestions, stay as banners with their actions. A manual check shows progress
for at least a moment and then reports how many notifications are new, changed or
left out for lack of space.

The review form marks each field the journal would refuse with an error and a
short instruction, summarises them above the form, and updates both as the
values change. Saving with gaps lists all of them and writes nothing. A split between
categories is checked line by line and reported as one "Categories" gap that outlines
the first line at fault; the review's Save is not disabled for it, and applying a rule
keeps the lines, with the rule's amount and fee as their total. Optional
text is never marked. A time the notification did not yield is shown under the
date rather than under Advanced; it is estimated from the arrival time, and
labelled so, only when the extracted date is the arrival date. Advanced opens
when it holds a value filled in from the notification (a caught time alone does
not count), a field still to complete, or a fee that could not be read.

The bridge exposes explicit
active-notification checks; background delivery is not implemented. The local
rule and queue store uses Android's no-backup directory, separately from the
journal. When enabled, retention pruning runs on startup, resume, and intake,
without reading notifications on startup or resume. Opening or returning to the
inbox refreshes listener access and installed-app names without checking
notification content. Permission and connection failures remain visible there.
The inbox reports expired suggestions
until the user acknowledges the displayed count; new expiries cannot be
silently acknowledged by a stale notice.

Rule patterns are matched by a purpose-built matcher in
`domain/notification_rules.py`, not by a backtracking regular expression. It
finds, for each pattern step, the text positions from which the rest of the
pattern can still match, using bitsets over the text, then walks forward once.
Its cost is proportional to pattern length times text length at the 512-character
pattern and 4,096-character text limits, so no pattern can stall a check, a
re-check, a rule test or the validation of an AI-drafted rule. Captures follow
the documented preference order: lazy captures and `.*` take the shortest span
that still lets the rest match, and typed captures (amount, currency, date,
time) take the longest.

A saved or changed rule never replays retained notifications by itself. Opening
the inbox and completing **Check now** change no stored outcome. Instead, the inbox
counts the unmatched and ignored samples from the last seven days, still holding
their text and from a selected app, whose outcome would differ under the current
rules. A sample that would stay ignored under another rule is not counted, so
renaming or reordering ignore rules alone raises no notice. Counting reads only
the notification store, never the journal, and is repeated after the store is
written or hourly. The notice offers
**Review**, which opens the same preview as **Apply rules again**, and **Not now**,
which hides it until another sample would change or a proposed outcome or rule
differs. That choice is kept in memory only, so the notice can return after a
restart. The preview lists every sample whose outcome or deciding rule would
differ. It groups them under the rule that applies, suggestions first, with one
card per notification that says what changes, what it was before, its full text
and, for a suggestion, the complete transaction with each problem. Samples that
only get another rule follow in a final section that says so. Confirming the
preview applies all listed changes atomically. It never
changes suggestions or possible duplicates, never reopens imported, skipped,
expired or cleared notifications, and writes nothing to the journal.

A check does evaluate what it reads: a new notification, or a new version of a
stored one with changed text, is new content and is sorted by the current rules.
The check summary reports it.

An occurrence is identified by its app, Android notification key and post time.
Android sets a new post time on every post under a key, so a later one is either
the same notification posted again or a new one reusing the key, and the two
cannot be told apart without removal events. Equal text or amount alone links
nothing; the key decides which records are compared.

- Identical text while the newest record for the key is still unprocessed is
  linked to that record: no new card, and its draft and text stay as they are.
  An identical second purchase stays inside that card until the user splits it
  off. Up to 20 links are kept per record.
- Different text is a new occurrence, sorted by the current rules, with a note
  naming the notification it replaced.
- Identical text after a record was imported, skipped, accepted, expired, cleared
  or left saving, and an occurrence older than one already seen under its key,
  become possible duplicates. If an ignore rule matches, they are ordinary
  ignored samples instead, since those can never become a transaction.

No earlier record is reopened or marked changed by a later occurrence, and none
of this writes to the journal. A status update with new text can therefore yield
a second suggestion; the journal-duplicate check is what catches it before a
second import. It flags entries with the same amount and currency dated within one
day of the suggestion, listing same-day ones first. Direction counts: an expense
or transfer suggestion matches money leaving an account, an income suggestion
money arriving, and one of unknown kind either. Either side of a transfer counts,
and a transfer suggestion also matches money arriving in its destination. A
transfer's sending side matches with or without a fee taken from that account;
no other amount includes a fee. When both times are known the gap is measured
across midnight, and within each day the closer time ranks first. Entries split
across categories are not compared. Forgetting a record advances the app's
replay cutoff past its newest linked re-post, so a still-visible one does not
return as new. **Add older notifications** sorts an item with an unseen key by
the current rules at once and marks it recovered; one whose key already has a
record stays a possible duplicate. Multi-line notifications are keyed by line
position, so an app that adds a line can still make an old one look new.

Pending drafts retain their reviewed values when source-app rules change, except
that opening the inbox or checking re-evaluates each one that is not waiting behind
Undo, has no review holding typed values this session and targets the open journal,
and takes the current rules' result when it is still a suggestion. The stored
editing mark does not exempt it: cancelling a review leaves the mark set. Otherwise
a warning identifies changed or unknown rule revisions without invalidating an open
transaction review. From transaction review, editing the matching rule is
available only while its source and source-app rules remain unchanged; creating a
separate rule remains available. A **Not processed** card and the review name only
a rule the app still has; **Processed** rows keep the name recorded at the time. Applying a saved rule to the open draft first
lists each field that would change with its old and new value, marks the ones the
user edited and names them as replaced. If the rule no longer suggests a
transaction, the dialog says the suggestion is removed and which edits are
discarded. Nothing is replaced before confirmation.
The rule editor starts from an example notification, picked from the saved ones
or typed in. The AI consent dialog names a prefilled example the same way, by the
saved notification it came from, and treats edited text as the user's own. Its
request always includes the journal's operating currencies, when there are any,
and the interface language. Both values are fixed when the dialog opens; the
dialog neither shows the instructions nor offers choices about that context. A
rule
test says what the proposed rule would do with it at its priority and how that
differs from the saved rules, previewing a suggested transaction as its card
would read. Fields the review asks for anyway are listed
as still to do, apart from mistakes in the rule. Testing changes no stored
notification. A mapping whose capture is no longer in either pattern is marked
until its value is chosen again, while fields whose names remain keep their
choice as a pattern is typed; an invalid pattern is marked on its own field,
except while a capture name is still being typed. The inbox menu, transaction
review and rule editor offer drafting
when a rule-drafting model is selected and its provider's key is saved. Otherwise
they offer AI settings in the same eligible places. Checking readiness never
reads the key. Opening setup and saving a key there are local operations.
Refreshing the provider's model list is an explicit action. Drafting still
requires confirmation of the sample. An AI-generated rule
draft opens full screen; cancelling it preserves its parent editor, and saving it
returns to the originating flow. Its drafted name follows the interface language
sent with the request, while title and body patterns keep the sample's own words;
an existing or manually edited name is never rewritten. The instructions ask
for separate `date` and `time` captures and for another name where a value has
no supported format, because the matcher gives those two names a numeric shape.
Its `saving` state blocks duplicate retries until a journal outcome is explicitly
resolved. The flows described here are implemented and were run through the
device checklist (see [testing](testing.md#android-notification-capture-on-a-device)),
so the feature is in beta.

A pending suggestion or unresolved save targets one journal, identified by a
SHA-256 of its Android document URI and filename; the URI itself is not stored.
A journal reconnected after a move or rename keeps the identity it had.
To name it, the notification store also keeps each opened journal's data folder
display name, read from Android through the storage bridge. Names stay on the
device, are never logged or sent to AI, and an unreadable one only changes the
wording. A name no notification refers to is pruned 30 days after its journal was
last open, and at most 20 are kept. Suggestions created with no journal attached
are unassigned. Opening or cancelling their review binds nothing: **Save** binds
them, in the same write that marks them `saving`. A refused save returns the
draft to pending, still bound.

Cards of suggestions and unresolved saves carry a non-tappable journal line only
when they target a journal other than the open one, and
the review names the journal **Save** writes to. A card for another journal is
marked, shows its draft without the open journal's names or icons, and offers no
duplicate check against it. Its **Review** explains the mismatch and offers
**Open another journal**, **Use open journal** and **Cancel**. **Use open journal**
re-targets the unchanged suggestion, keeping its stored draft; accounts and
categories the journal lacks are left for the user to choose. This also recovers
suggestions after a folder is moved or renamed, which can change its URI. An
unresolved save is never re-targeted, because only the journal where it started
can show whether it was written. A review's remembered form values are dropped
when it is reopened against another journal.

### Sharing notification state between installs

Installs on one phone that open the same data folder share which apps are
monitored, the rules, their order and what was decided about each notification,
through `textmoney-phone-notifications/` beside the journal (a journal not called
`textmoney.beancount` uses `textmoney-phone-notifications-<name>/`). Nothing of it
reaches another phone: rules name its apps, and it posts its own notifications.
A phone is recognised by a hash of its make, model and device name, which every
install reads alike whatever key signed it. Two phones of one model with the same
name count as one, and a new or renamed phone does not read the earlier files,
though an install kept through a rename publishes its copy again. The journal is
not changed. The files are not encrypted and hold app identifiers, including those
of monitored apps, hashed Android notification keys, post times, decisions, rule
names and patterns (which can contain literal wording from notifications), the
fingerprints and dates of imported transactions and each install's name. They
never hold notification titles or text, drafts or API keys. Whether an entry is
still in Android is not shared: each install's own check decides, so a decision
received from another install is listed until the next check.

Each install writes one file, `<phone>-<install>-<sequence>.json`, holding its
whole merged copy. A change is written under the next sequence and read back
before the install removes its own older files; no install writes or removes
another's. Merging is commutative and idempotent, so files may arrive late, twice
or in any order. A local decision, rule or app choice is recorded in the private
store in the same transaction as the change itself, so publishing can be retried
after any interruption. The folder is read when it is opened, on the journal
poll, on resume, when the inbox opens, and before an import is saved or undone.
The `textmoney-notifications/` folder of earlier versions is no longer read or
written: an updated install publishes what it already holds.

- A notification is identified by app, key and post time, or a linked re-post.
  Installs on one phone read the same identity. A decision made in one install
  closes the card in the others, keeps no text and is never offered again. A later post under a key known only from another
  install is a possible duplicate, since its text cannot be compared.
- Every entry carries a version vector. A change made knowing another replaces
  it. Between changes made apart, an import beats a dismissal and a dismissal
  beats an undo. A deletion always holds. Two imports of one notification are
  both kept, shown as **Imported more than once**, and cannot be undone.
- **Undo** and **Undo import** work for another install's decision with the same
  guards, and need that notification still in Android. Undo is refused while any
  shared file cannot be read. Saving an import then needs an explicit
  acknowledgement, and a review made stale by another install's decision saves
  nothing.
- The monitored apps follow the folder too, without a confirmation. The first
  folder an install joins gets both lists combined, so nothing is unticked; after
  that the later choice wins. An untick received from another install erases that
  app's unsorted and ignored text, as unticking it here would. Opening another
  folder takes its list and erases nothing. A folder that has no list yet keeps
  the current ticks and records them as its own.
- Rules are kept per data folder. An install without rules joins a folder by
  itself, and one that shares takes the rules of whichever folder is open; the
  rules of the previous folder are kept. When the folder's rules differ from
  those held, or another install changes them, every waiting notification is
  marked in the private store and sorted again by them once the journal is
  loaded, so that a folder sorts them the same way in every install. None is
  hidden. An unfinished save and a review that is open are left as they are.
  An install with rules of its own also
  publishes them by itself when the folder has no shared rules or the same rules
  in the same order. When the folder's rules differ, it publishes nothing until
  the user confirms the merge on **Import notifications** or in Settings: shared
  rules come first and identical rules are kept once. It reads others' decisions
  before that. Joining waits while any shared file cannot be read.
- Installs that share before either sees the other's file can each add the same
  rule. Of identical rules that different installs wrote and nobody has changed
  since, every install keeps the one with the smallest identifier.
- A rule edited differently in two installs keeps the later version, and the
  other one as a disabled copy. An edit outlives a deletion. Between two orders
  changed apart the later one wins, with other rules after it.
- Decisions are kept for 90 days, and at most 10,000. A dropped one raises the
  app's replay cutoff, which is shared, so it cannot return.
- **Reset import history** and **Delete captured data** act on this install.
  Decisions already shared still suppress their notifications.

A file that is damaged, unknown or still arriving is reported on the inbox and in
Settings and read again later. If both installs save one notification before
either sees the other's decision, both transactions stay in the journal.

Android does not bind notification listeners on low-RAM devices running Android
10 or earlier, and ignores listeners in work profiles. Work-profile policy can
also restrict notifications from that profile. From Android 15, Android also
withholds the content of notifications in which it detects a one-time passcode
from listeners that are not trusted
([behavior changes](https://developer.android.com/about/versions/15/behavior-changes-all#otp_redaction));
TextMoney neither detects nor works around this, and has not been checked on
devices for how other versions or manufacturers treat sensitive content. See the
Android [notification-listener documentation](https://developer.android.com/reference/android/service/notification/NotificationListenerService).

External synchronization is deliberately sequential: finish editing and let the
external tool finish syncing before opening another device. TextMoney does not
know whether synchronization is complete. Polling observes the main journal
and lists sibling names for a nonblocking possible-conflict notice; it never
reads sibling contents automatically or scans auxiliary sync evidence. No ancestry,
merge, acknowledgement, or auxiliary evidence inventory gates a save.
Stale form baselines still refuse saving, retain input, and require explicit
review/reload rather than automatic rebasing. Read-only source differences help
explain external changes but are never logged. Neither this model nor the final
hash comparison eliminates the race with an external writer after that check.
See [synchronization guarantees](synchronization.md).

Backup retention keeps 20 recent snapshots plus daily/monthly tiers. The
storage session finalizes a timestamped `pending` backup only after verified
journal write/read-back; unfinished and legacy backups are never eligible for
deletion. Adapters list, finalize and delete only their own backup namespace,
using SAF document operations on Android. Cleanup failure is a post-save warning,
not a failed financial transaction. The automatic-cleanup preference is local
to each device. See [retention and recovery](data-safety.md#backup-retention).

Desktop writes exclusively stage a same-directory temporary file, preserve file
permissions, flush/fsync it, recheck the supplied baseline hash, then commit with
`os.replace()`. Parent-directory fsync follows on supported POSIX filesystems;
Windows lacks that step. Explicit write errors distinguish pre-commit,
post-replacement and uncertain outcomes. Shared read-back, backup finalization
and retention remain unchanged. Android SAF retains its direct non-atomic write,
but `RecoveryFolder` adds a verified save intent before writing and completion
after shared verification/maintenance. `Journal.load` blocks unresolved states
before publishing balances or allowing edits. Explicit recovery acceptance
validates and snapshots the reviewed journal without rewriting it. The native
bridge serializes operations across service instances so timeout/cancellation
does not let inspection overtake still-running I/O in the same Flutter process.
Neither adapter provides locking or compare-and-swap. See
[write guarantees](data-safety.md#desktop-atomic-replacement) and
[Android recovery](android-storage-validation.md#current-android-save-recovery).

A journal is its main file and everything that file includes.
`infrastructure/journal_files.py` joins them, in Beancount's reading order, into
one text (`Journal.source`), so identifiers, hashes and every "has anything
changed" check cover all files. Readers get a copy of the same lines in which the
statements Beancount accepts and ignores are blank
(`infrastructure/pragmas.py`). `journal_storage.py` follows the includes, using
the rules in `domain/includes.py`, and keeps one `StorageSession` per file, so
each file has its own baseline, backup and, on Android, recovery record. A save
writes only the files that changed. There is no transaction across files: a save
of several is written only in an order where stopping halfway leaves the same
balances, and is refused otherwise. A journal in one file goes through its one
session as before.

There is no migration between layouts. Fava and the official engine serve only as development-time test oracles. See
[supported editing](journal-format.md#transactions-and-editing) and
[data safety](data-safety.md) for current rules; the
[CRUD milestone archive](crud-fava.md) records superseded implementations.

Incoming transactions use the same explicit two-posting model and guarded
transaction edit/delete pipeline. Income credits user-managed `Income:`
categories; reimbursements credit `Expenses:` categories; balance-only receipts
credit `Equity:Balance-Adjustments`, separate from opening balances. No receivable
or automatic reimbursement allocation is maintained. Optional
native shared links are informational references, not foreign-key
constraint: editing/deleting the original never cascades into a receipt.
`Ledger.period_totals` uses inclusive accounting dates and separate per-currency
income/net-expense sums; reimbursements affect their receipt period and equity
does not enter these totals. The Reports screen builds category breakdowns from
those same validated postings, retaining transfer fees while excluding asset,
liability and equity movements. Each currency remains separate; no conversion
rate is inferred. See the [reporting guide](reporting.md).

One **Add transaction** action opens the same scrollable universal form used
for editing. Description is the first field. A compact **− / + / ↔** selector
sits beside the unsigned positive amount, with a localized debit/credit/transfer
explanation below. Minus and plus show one account and an appropriate category;
only transfer mode shows required source and destination accounts.
Dropdowns stretch to the same form width, including Advanced controls.
Account labels explicitly identify debit/source and credit/destination roles.
The selected button alone determines the ordinary operation; a hidden destination
draft never changes expense/income semantics. Mode changes do not replace amounts.
Transfers always send from the first account to the second; exchange fields are
source debit and destination credit. Account selectors determine currencies; the
existing transfer builder still owns fee and accounting validation.

Ordinary expense/income commissions reuse the Advanced fee controls and a shared
Flet-free Decimal calculation for previews and posting construction. Fees use the
selected account's currency only. Per-kind fee drafts survive mode switches but
never leak into another kind or a special receipt. Every fee category is selectable,
within journal-scoped configured branches, using the shared default (which may be
none, leaving new forms unselected) or the initial `Expenses:Bank-Fees` default
before publication. Unavailable/conflicting defaults
leave new forms unselected. Settings uses a hierarchical branch multi-select
with inherited descendants and a separate default. One immutable settings
revision stores both; earlier local/default-only settings are draft seeds only.
SAF publication is not atomic.
Settings and transaction fee choices reuse category indentation and path sorting.
Excluded saved fees remain available to their editor, without changing accounting
recognition or adding journal metadata. An expense is read as one or more category
lines plus an optional fee, all native postings: every `Expenses:` posting is a
category line, and the last one is the fee only when its category is a fee category
(`FeeRule`: the default alone while the branches are not narrowed, otherwise the
branches) and another line pays. The Flet-free `Ledger.cashflow_details` takes the
rule, `Ledger.expense_lines` writes lines, account, fee in that order, and
`reconcile_lines` pairs form lines with existing nodes (same category first, then by
position) so editing keeps metadata, comments and unchanged order. A dialog captures
its rule at open, so a settings reload cannot reinterpret an open form. Reimbursement
references identify any non-zero line of the purchase, never its fee. Reports and
budgets sum each native posting once. An income is read the same way with no fee rule:
its lines are the `Income:` postings (zero or negative, one at least negative) and the
single `Expenses:` posting of zero or more is the fee, wherever it stands; anything
else, including a negative expense next to income lines, stays read-only.
`Ledger.income_lines` writes the account, the lines, then the fee; `Ledger.incoming`
builds a one-line income through it with unchanged output. The account amount of an
income is what arrives, so its lines add up to that amount plus the fee
(`lines_remaining(..., kind)`). A refund is read in the same call: when the account
receives money and every other posting is an `Expenses:` posting, each zero or
negative with at least one negative, the entry is a `"reimbursement"` whose lines are
those postings and which has no fee; a positive expense posting (a fee) or any income
line keeps it read-only. `Ledger.reimbursement_lines` writes the account, then the
lines in form order, and `Ledger.incoming` builds a one-category refund through it
with unchanged output. Notification duplicates still give refunds no side to compare.

Special receipts (reimbursement and balance adjustment) are explicit contextual
choices under collapsed Advanced for positive, non-transfer transactions. They
never become ordinary income implicitly. Hidden fee/reference/category values
do not enter unrelated saves. Category selections and common draft fields
survive sign/account/special-receipt changes. Advanced also holds fee settings,
payee and time, with saved-value summaries when editing. `DateTimeFields` offers
a compact date row and a separate time-control group using the same state,
pickers and wall-clock preservation logic.

Failed saves retain the form. Each dialog captures its journal and source
baseline, including new expenses. As explicitly approved, editing keeps the
accounting kind fixed: the mode selector is disabled, and saved-kind checks also
protect submission. Transfers can change both accounts and amounts to reverse
direction; this does not turn them into another kind.
Opening balances still use their guarded account-opening editor. Unrecognized
externally authored entries retain full read-only posting details; no new
two-posting restriction is imposed on loading. **Split between categories** turns an
expense's category into reorderable lines: the amount becomes the total the bank
shows, lines plus the fee must equal it before saving, and the fee stays in its
own field under Advanced. Removing lines down to one returns to the single form.
The same button splits a plain income, whose total is what arrives in the account;
its lines add up to that total plus the fee, which is taken off before. Expense and
income keep separate line drafts while the form's direction changes, and balance
adjustment never offers it. A refund (**Expense reimbursement**) splits the same way;
it has no fee, so its lines add up to the total. Choosing a split expense as the
original expense fills the refund line by line, and a refund linked to an expense, new
or saved, offers only that expense's categories (a saved one also keeps the categories
it already has), both in the form and in `Journal.add_incoming` and `edit_transaction`.
Notification review offers it for the same three types; the batch dialog does not. The
first line of a split follows what is left to assign until its amount is typed into.
Same-currency transfers extend
this form and use two account postings plus an optional expense-fee posting.
Standard `Liabilities:` accounts use the existing account model, with credit
(negative) debt balances and positive repayment postings. Opening amount owed
is entered as a positive number and stored as a negative liability posting.
The shared UI balance formatter labels negative liability balances as positive
outstanding debt, zero as zero debt, and positive balances as credit/overpayment.
Home, account rows/details, form hints, and report opening/closing balances reuse
it; signed domain balances, report changes, and per-currency totals are unchanged.
Cross-currency transfers extend the same posting model with an optional exact
total price (`@@`) or unit price (`@`) and currency. A bounded exchange shape
validates Beancount weights: one negative priced principal, one positive
destination, an optional expense fee and, for source-currency fees, a separate
unpriced debit from that same account. A fee-free unit-price annotation on the
positive destination is also supported. Balances sum posting units while
transaction validation uses the annotation's official Beancount weight. Existing
`@@` transfer serialization is unchanged. Transactions containing `@` remain
read-only in TextMoney's transaction editor/deleter, while unrelated lossless
edits preserve the original source. Costs/lots, inferred postings and other
unsupported constructs are rejected rather than approximated. No booking engine
or new runtime dependency is added. Loan schedules remain out of scope.

For exchanges the shared form takes actual total debited and net credited
amounts plus an optional source/destination-currency fee. These amounts are
never recalculated from a rate. Source fees reduce the converted principal;
destination fees increase its total price. A shared Decimal calculation derives
the principal, gross received amount and rate for the preview and builder.
Exchange edits reconstruct these from stored postings, including both amount
fields and fee currency; the same guarded splicing and deletion pipeline is used.
See [the accounting examples and precision policy](journal-format.md#transfers-and-exchange-precision).

Negative asset balances, including historical ones, now produce visible warnings
instead of blocking loading or saving, as explicitly approved for overdrafts and
backdated operations. This applies consistently to all operations; financial
validation (balanced explicit amounts, declarations, currency and dates)
remains strict. Liability credit balances are normal and do not produce an
insufficient-funds warning.

The default fee category is a shared sidecar setting.
Before publication, `Expenses:Bank-Fees` is the default and is declared only when first
used with a nonzero fee, within the same validated save. Editing derives amounts
from postings with canonical added-fee presentation, preserving unrelated
annotations rather than persisting a fee-presentation mode. A removed fee or category
line with metadata or an inline comment is retained at zero to preserve annotations.

The compact UI keeps one movement amount in ordinary transaction rows and
opens details/editors through icon actions. The shared date/time control
shows one date/time group. It retains the original accounting date and exact
wall-clock time until the date or time is edited; an edit synchronizes both from the
visible date/time. Display dates and numbers use the selected catalog's month names and
date, number and separator patterns, never the Python host's process locale.
Manual formats and picker locales follow app language. Transaction times have
no UTC offset; a timezone preference cannot move existing transactions.
Optional payee fields are collapsed and blank for new expenses; saved payees
survive unrelated edits. Description validation allows line breaks within
parser-generated quoted journal strings.
Journal display currencies live in the Home settings section and account creation
appends a missing currency in the same validated, backed-up save as its declaration.

`timekeeping` uses standard-library `zoneinfo` plus bundled pure-Python `tzdata`
for Android/Windows. The existing bridge exposes one independent `timezone`
method through `flutter_timezone` 5.1.1; SAF operations are unchanged. Android
system timezone is obtained from the Flutter client, not guessed from embedded
Python. Desktop system mode uses OS date-specific timezone rules. A journal's
injected `today` callable keeps UI validation, parsing and balance checks on the
same device/selected-zone date, including around midnight. System timezone
failures are explicit; an explicit named zone permits manual entry, while date
pickers require a known client timezone to decode Flet's UTC date transport.
Picker dates are sent at client-local noon and returned instants are converted
back to the client timezone, independently of the app's chosen display zone.
Manually entered transaction wall times do not resolve an instant, so DST gaps
and overlaps do not reject them. The separate picker-transport helper rejects
ambiguous/nonexistent device-local instants rather than guessing an offset.
