# Flet and MCP

The app pins Flet 1.2.2 (Flutter 3.50.4) and uses imperative controls with `ft.run(main)`.
Do not copy deprecated APIs or introduce `@ft.component`.
Keep the runtime, `all` extras, MCP, Secure Storage, and local extensions' Python
and Dart dependencies aligned. Tests check their pins and locked packages.
Desktop startup restores the last normal window size and its normal, maximized,
or full-screen state from device-local preferences before revealing the native
window. Mobile preview keeps its 390-pixel launch width and does not restore
desktop window settings. Normal dimensions are saved on resize rather than on
close, because Flet's close event can report stale window dimensions. The saved
mode is sent with the reveal update, avoiding stale native state between
separate maximize and show updates.
The Flutter pubspec pins `jni` 1.1.2 and `jni_flutter` 1.0.4+1 together.
JNI 1.2.0 was retracted after causing an Android startup crash, and
`jni_flutter` 1.1.0 requires JNI 1.2.0 or later. See
[flet-dev/flet#7105](https://github.com/flet-dev/flet/issues/7105).

[.mcp.json](../.mcp.json), [opencode.json](../opencode.json), and
[.codex/config.toml](../.codex/config.toml) configure the `flet` stdio server with
`uv run --locked --no-sync flet mcp`. Run `uv sync --locked` first and start agents
from the repository root so `uv` finds the project; the configurations do not set
a working directory and skip syncing on launch so concurrent agents do not
contend on the environment lock. They also disable FastMCP's update request,
startup banner, and informational stderr logging. Claude Code and Copilot CLI
read `.mcp.json`; approve the project server when prompted in Claude Code (on this
checkout it is allowed in the ignored `.claude/settings.local.json`). OpenCode
reads `opencode.json` and Codex reads `.codex/config.toml` in a trusted project.
API, icon, example, documentation, and CLI tool groups are enabled with the
server's verified environment flags. To verify a connection, call
`get_api("Button", member="on_click")` or run `uv run inv verify-flet`.
If an agent runtime exposes no local MCP tools, use the installed Flet 1.2.2
package and report that fallback briefly instead of treating the unavailable
tool as an unresolved error.

Before implementing a Flet change:

1. Call `get_api(name)` for the exact control/service/event/dataclass. A not-found
   response is definitive; do not invent the symbol. Narrow by member/query.
2. Check enum members with enum tools and icon names with icon search.
3. Search examples/docs first, then retrieve the matching full example/doc.
   Search may return no indexed documentation; use official version-appropriate
   docs and the installed package as a fallback, explicitly noting the limitation.
4. Use `get_cli_help` before changing command flags. Verify packaging metadata
   against current publishing docs/installed CLI, then run a real build.
5. Await methods marked async in an async handler. If the API's package is not
   `flet`, add that actual dependency and verify its target-platform support.

The initial implementation was checked through a real stdio MCP session: Page
properties/events, Text/Image/Column/SafeArea, ScrollMode, RouteUrlStrategy, the
hello-world example, and run/debug/build/serve/doctor commands. Documentation
search returned no matches in this environment, so packaging details were
cross-checked with installed 1.0.1 source and official publishing docs. The
1.1.4 upgrade re-verified the dialog stack, keyboard listeners, text-field
submission, accessibility features, theme surfaces, dropdown styles, and build
CLI against the 1.1.4 MCP server and installed package. Its MCP API index
lists `ThemeSurfaces`. The unqualified `Theme` lookup resolves to a component
from another package, so `flet.Theme.surfaces` was verified against the installed
1.1.4 source. Re-verify these APIs after upgrades.

Flet packaging expects `src/assets`, while this repository maintains root
`assets`. Invoke stages the copy. Hash routing is configured both for runtime
and packaged web; prefix builds pass the matching base URL. Universal icon
background is `[tool.flet].icon_background`. Flet generates platform-specific
icons from `icon.png`; see [branding](branding.md).

Desktop window state is restored before the window is shown. Development runs
use `FLET_APP_HIDDEN`; packaged apps set `[tool.flet.app].hide_window_on_start`.
Without it the Flet client shows a default-size window with its boot screen
while Python starts, and the restored size appears as a visible jump.
`app.application` sizes the window, applies maximized/fullscreen mode, and
then reveals it. If Python fails to start, a packaged desktop window stays
hidden; look at the console log (see [debugging](debugging.md)).

Sources: [Flet documentation](https://flet.dev/docs/),
[publishing](https://flet.dev/docs/publish/),
[MCP cookbook](https://flet.dev/docs/cookbook/flet-mcp).

## Reduced motion

The device-local Motion setting defaults to System. Flet 1.2.2 exposes the
platform flags through `SemanticsService.get_accessibility_features()`. TextMoney
reads the snapshot on startup, when selecting System, and during its normal
five-second refresh while the client is connected and visible. It checks both
`disable_animations` and `reduce_motion`. On GNOME Wayland, a live test
confirmed that Flutter 3.47.9 reports motion
changes through the desktop settings portal. Without the portal, the engine's
GNOME fallback reports animations as enabled. The explicit modes are available
in either environment.

Reduced motion skips app-controlled theme and Material page transitions, the
main More menu and Settings section animations, and animated scrolling to
revealed items. Flet 1.2.2 does not expose a duration for its native alert
dialog transitions. Full motion restores the app's defaults and leaves native
OS accessibility behavior in place.

Track Linux frame pacing in [Flutter #191245](https://github.com/flutter/flutter/issues/191245)
and GTK window-size scaling in [Flutter #191425](https://github.com/flutter/flutter/issues/191425).
[Flet 1.2.2](https://github.com/flet-dev/flet/blob/v1.2.2/.fvmrc) pins Flutter
3.50.4, which carries the
[Wayland redraw fix](https://github.com/flutter/flutter/pull/195287). It holds the bare
spinner near 60 fps when maximised, at under a third of the client CPU; see the
[re-measurement](linux-performance-investigation.md#flutter-350-re-measurement-44).
Re-profile Linux when display-driven VSync or later frame-pacing changes land.
Compare input-to-visible feedback and UI/raster frame
timings in a release build at the same window size, display scale, and motion
setting. Record whether the run is on native Wayland or XWayland.
The [Linux performance investigation](linux-performance-investigation.md) has the
measurement harness and baseline figures.

Linux renders with Skia: `[tool.flet.linux] impeller = false` in `pyproject.toml`.
Flet reads `tool.flet.<platform>.impeller` before `tool.flet.impeller`; never set
the global key, which would also switch Android. `flet run` reads the
`pyproject.toml` beside `src/main.py`, so `uv run inv run` sets
`FLET_NO_IMPELLER=1` for the Linux development client instead.

## Desktop pointer feedback

On desktop and desktop web, standard button themes use the click cursor when
enabled and the basic cursor when disabled. The daily summary supplies the same
state-aware cursor because its local theme replaces the page's text-button
theme. The Add transaction button has a stronger native hover overlay and
elevation, while retaining its gradient and existing touch and focus feedback.
Mobile and mobile preview keep their previous behavior.

Flet 1.2.2 does not expose a cursor setting for `NavigationRail` destinations.
Desktop layouts use native text buttons for the rail instead, retaining selection
semantics, keyboard focus, and clipped button feedback. The rail and its buttons
remain mounted during navigation to preserve keyboard focus. Mobile retains the
original navigation controls.

## Extension-enabled web development

The stock Flet web client does not contain local extensions. Run
`uv run inv build-web-client` once and whenever the extension sources, lockfile,
or manifest change, then use `uv run inv run-web` or `uv run inv debug-web`.
The build requires the Flutter SDK and the same web build dependencies as
`uv run inv build-web`. It copies the compiled Flutter web client and restores
Flet 1.2.2's unconfigured index, so the dynamic server can patch it for its
WebSocket rather than start Pyodide. Invoke sets `FLET_WEB_PATH` to this client
and refuses a missing or stale client. Python changes still hot reload.
`uv run inv build-web` and `uv run inv serve-web` remain the separate static
Pyodide preview.

The extension API is `from browser_history_bridge import BrowserHistory`.
Construct `history = BrowserHistory()` inside the page's `main(page)` or an
event handler: Flet registers the service automatically with that page. Keep
the instance for the session, then `await history.back()` to request one browser
Back. Construction outside a page context does not register it. The await
acknowledges the request, not completion of navigation;
the browser may have no previous entry or may leave the app. Calling it on a
non-web client raises an error. It does not manage application screen history.

Desktop popup keyboard handling also needs the local `popup-keyboard` extension.
`uv run inv run` and `uv run inv debug` automatically build the host client when
it is missing or stale after extension or dependency changes. This requires the
host build toolchain and may take several minutes; a failed build stops the run
instead of launching the stock client without the fix. Flet's unattended build
may install missing SDKs. Ordinary Python edits still hot reload. An explicit
`uv run inv build-local` builds just the host bundle; `uv run inv build-linux`
also packages the Linux AppImage.
Linux retains its isolated branded
development client and icon, now derived from the extension-enabled build.
The icon search suggestions use this extension for route-scoped Up/Down focus
navigation. Enter retains native button activation; nested popups keep their own keys.
The native search route unfocuses its enclosing scope on dismissal. The popup
scope restores focus to the current dialog when no child retains it, so Escape
can cancel the dialog after dismissing or selecting a search suggestion.
If the popup extension's Python API changed, refresh its local wheel with
`uv sync --locked --reinstall-package popup-keyboard` before running checks.

## Flet 1.2.2 upgrade verification

The runtime, CLI, desktop/web clients, platform assets, MCP, and local extension
pins were upgraded together from 1.1.4, along with Flet Secure Storage. The popup
extension uses `material_ui` `1.7.0`. Android builds use CPython 3.14.11, AGP
9.3.1, and JDK 21, and keep the `jni` `1.1.2` and `jni_flutter` `1.0.4+1` pins.

Two Flet behaviors needed app changes: `SegmentedButton.selected` is now a set,
and `TextField.value` can be `None`.

- `uv sync --locked` and `uv run inv verify-flet` passed.
- `uv run inv test-popup-keyboard` passed `flutter analyze` and all 35 Dart tests
  with Flutter 3.50.4.
- `uv run inv check` passed translation validation, Ruff formatting and lint,
  and Pyright. Pytest reported 7,068 passed and one native Windows test skipped.
- All 529 real-window tests that run on this host passed, with 2 skipped, though
  not in one pass. A first run crossed UTC midnight and 53 tests failed; they
  passed on rerun. One other test stalled once while the machine was busy, then
  passed three times in a row.
- The Linux AppImage built, passed structural validation, and started under
  Xvfb. The verified artifact is
  `dist/linux/TextMoney-0.4.34-alpha15-x86_64.AppImage`.
- A bare spinner in the stock desktop client on native Wayland with Skia ran at
  59–60 fps with 1.2.2, both at 1280×720 and maximised, against 34–46 fps with
  1.1.4 on the same machine.
- The Android Dev APK built, `uv run inv check-beancount-apk` passed on a copy
  under the release file name, and all 3 Android UI tests passed on the
  emulator.
- Web, Windows, macOS, iOS, a physical Android device, and interactive Linux
  behavior remain unverified.

## Flet 1.1.4 upgrade verification

The runtime, CLI, desktop/web clients, platform assets, MCP, and local extension
pins (`finance-saf`, `notification-bridge`, `browser-history-bridge`, and
`popup-keyboard`) were upgraded together from 1.1.2 to 1.1.4, along with Flet
Secure Storage. Android packaging uses `jni` `1.1.2` and `jni_flutter` `1.0.4+1`.

Flet 1.1.4 namespaces preferences and secure storage for apps embedded with
`FletApp`. TextMoney runs as a top-level app and continues to use its existing
storage keys. See the [1.1.4 release notes](https://github.com/flet-dev/flet/releases/tag/v1.1.4).

- `uv sync --locked --offline`, `uv run inv verify-flet`, and `uv run inv doctor`
  passed with Flet 1.1.4 and Flutter 3.47.9.
- `uv run inv test-popup-keyboard` resolved `flet` 1.1.4 in Flutter, passed
  `flutter analyze`, and passed all 33 Dart tests.
- `uv run inv check` passed translation validation, Ruff formatting and lint,
  and Pyright. Pytest reported 2,920 passed and one native Windows test skipped.
- The Linux AppImage built, passed structural validation, and started under
  Xvfb. The verified artifact is `dist/linux/TextMoney-0.4.23-x86_64.AppImage`.
- The Android build packaged Python and registered the extensions. Gradle
  dependency resolution also failed in an isolated copy of Flutter's Gradle
  project. A retry with dependency refresh reached script compilation, which
  failed on unresolved references in Flutter's Gradle script. APK assembly and
  payload verification remain blocked on the local Flutter/Gradle toolchain.
- Web, Windows, macOS, iOS, Android device behavior, and interactive Linux
  behavior remain unverified.

## Flet 1.1.2 upgrade verification

The runtime, CLI, desktop/web clients, platform assets, MCP and local extension
pins were upgraded together from 1.0.5. Flet 1.1.0 changed the import paths for
Dart Material and Cupertino APIs. The local SAF extension compiles without
those imports. Flet 1.1.0 changed seeded theme surfaces from tonal to neutral.
The dark theme explicitly kept tonal surfaces to preserve the app's previous
palette. The light theme already defined its surfaces explicitly. Flet 1.1.2
fixed web reload and close errors while `main()` was still running and reduced
initial web font loading.

- `uv sync --locked` and `uv run inv verify-flet` passed with 1.1.2.
- `uv run inv check` reported 2,225 passed and one native Windows test skipped.
- `uv run inv build-android` and `uv run inv check-beancount-apk` passed for
  `build/apk/textmoney-0.4.9.apk`.

## Home balance cards

On compact Android/iOS displays, Home currency balance cards fill the same
content width as Accounts, retaining the shared 16-pixel padding, border and
12-pixel corners. Resizing or refreshing recalculates their width. Desktop
cards at every window width and medium/expanded mobile layouts retain the
existing 250-pixel wrapping layout.

## Category menu hierarchy

Category menus and the main category tree share 16-pixel hierarchy gutters and
1.25-pixel Material
`OUTLINE_VARIANT` connector lines. Ancestor guides continue through descendants;
the final sibling gets a rounded elbow and its stem stops at the row centre.
Mobile category menu rows draw their guides in Flutter at the rendered row
height, without sending per-option resize events to Python when the menu opens.
Category menu rows match native account menu density: 40 pixels on desktop and
48 pixels on mobile, independent of window width, keeping guides joined.
Child stems start at the
boundary beneath the parent row, independent of its icons or wrapped label.
Existing entity icons are unchanged. Menus have no expand/collapse controls;
the main tree retains its native expansion behavior. Category selectors in
transactions (including fee categories), budgets, category parents, filters and
default-fee settings use a 672-pixel height limit on compact screens and the
default full-height menu on wider screens. Transaction and budget menus retain
name-only labels, adding a muted code only when two rows under the same parent
share a name; category-parent menus in creation and code/parent-editing
dialogs show names and full codes. These rows wrap without a line limit and grow
to fit their content instead of using a fixed height.

Budget card titles and their entity icons align with the first 48-pixel action
row, even when actions wrap below it. The title can grow for longer names.
The percentage uses the normal spacing after the financial amounts, with an
12-pixel gap below it before the progress bar.

Compact transaction and budget menus overlap their category field, extending
above and below it rather than opening only downward. A bounded field measurement
and the option row heights determine the menu alignment, including shorter lists;
Flutter retains screen-edge and keyboard-inset handling. Wide-screen positioning
is unchanged. The compact limit is 40% taller than the former 480 pixels, adding
96 pixels (20% of the former height) on each side when enough space and options
are available.
On mobile (Android/iOS and mobile preview), compact category menus open with
their top edge 20% down the usable screen, measured below safe-area insets and
above the software keyboard. The local popup extension measures the native
field's position and caps the menu to the remaining space. Long lists still
scroll inside the native menu. All these mobile menus use the same usable-screen
width with 16-pixel side margins inside the safe area, independent of the field
width or label length. Desktop and wide layouts are unchanged.

Mobile menu positioning preserves the dropdown's explicit visual style or the
active light/dark dropdown theme, overriding only alignment and padding. Category
and account menus therefore share their themed background, including system-theme
changes; light-mode menus remain white without forcing white in dark mode.

The main Accounting category tree retains its native expansion controls and
actions. Connector gutters replace, rather than add to, its child indentation;
ancestor stems span expanded subtrees while branches remain aligned with each
40-pixel tile header. Menu branches are eleven pixels long with three-pixel
rounded elbows, keeping a one-pixel gap before the existing content. Main-tree
branches remain eight pixels long.

## Required popup keyboard convention

Main transaction, account, category and budget add/edit forms share
`app.ui.dialogs.EditorDialog`. At compact widths (up to 599 logical pixels)
its zero-inset, square-cornered surface fills the available safe area. Wider
layouts keep the themed dialog appearance and give these main editors, including
opening balance, and Create category opened from a form a 560-pixel form
(`EDITOR_WIDTH`), which narrower windows clamp. Other `EditorDialog` popups keep
its 360-pixel default. The body is capped at 560 pixels high to avoid stretching
short forms across a tall desktop window; the transaction editor allows 760 so
its Advanced summary stays in view. The bulk transaction editor uses that cap
for up to three
rows. With four or more rows, its body can use the available dialog height.
The title and Cancel/Save actions remain outside the scrollable body. The body's
preferred compact dimensions fill Flutter's constraints; the native dialog
already subtracts keyboard insets, so there is no hardcoded keyboard height.
The shell updates in place on resize, including while a child popup is open.
An editor first opened over another modal stays an ordinary popup, even after
resizing, unless it asks for `full_screen`, as an AI rule draft, the icon
picker and its sample chooser do. The picker and chooser also keep their own
420-pixel wide-layout body; the chooser holds a steady 560-pixel height there. Snackbars
do not make a main editor nested. Delete confirmations and other dialogs do not
opt into this presentation.

The icon sample field is a `ListTile` in an outlined `Card`, because Flet has no
tappable decoration with a floating label. Vector samples are captured from its
preview, so keep the preview at 48 pixels (40 on desktop): those are the sides
the former dropdown stretched its leading icon to under Material's 48-pixel
prefix constraint, reduced by compact desktop density. The chooser's search uses
`shift_enter` on desktop only, so Enter does not reach the dialog's single Cancel
action.

Above the keyboard, Flutter reveals only a focused field's cursor plus its
`scroll_padding`, so a button below the field can stay hidden. A fixed padding
sized to that button is not enough: the dialog's animated inset trails the
keyboard. At phone widths the icon description therefore uses a bottom padding
taller than the viewport, which scrolls the field to the top of the body. This
relies on the keyboard reporting its inset progressively; if it appears in one
frame, the first typed character completes the scroll.

The Flet MCP documentation search had no indexed results for this layout.
The implementation was verified against the pinned Flet 1.1.2 Dart client and
its Material dialog constraints, SafeArea and keyboard-inset handling.

Every new or changed popup must preserve desktop **Escape = Cancel** and
**Enter = Submit** behavior. This is a requirement for future features, not only
the current transaction forms:

- Present all application-owned `AlertDialog` controls through
  `app.ui.dialogs.show_dialog`, not directly through `page.show_dialog`.
- Put the non-destructive **Cancel**, **Close**, or **Keep editing** `TextButton`
  first in `actions`, with its normal click handler. Escape must invoke that
  same handler; it must never choose Save, Delete, or another destructive action.
- Put the **Save**, **Create**, **Delete**, or other primary `TextButton` second.
  Enter (including keypad Enter) must invoke its existing click handler, never a
  separate validation or persistence path. A single-action popup uses its
  Close/Keep editing action for Enter too. A popup that asks for one of two answers
  besides Cancel passes `second_choice=True`: the other answer goes in the middle and only
  its own button gives it; Escape stays Cancel and Enter stays the last action. Dialogs
  with more actions need an explicit keyboard policy before extending the helper.
- The helper focuses the first input unless an input already requests autofocus.
  In multiline inputs, Enter submits and **Shift+Enter inserts a newline**.
  Reserve their `on_submit` handler for the shared helper.
- The one exception is `NewlineTextField` (`app/ui/dialogs.py`), for text where lines matter,
  such as a transaction's Beancount text: Enter inserts a newline and **Ctrl+Enter**
  (**Cmd+Enter** on macOS) submits. `KeyDownEvent` carries no modifier flags, so the helper tracks
  the Control and Meta keys itself from key down and key up and forgets them when the input gains
  or loses focus. Flet's tester cannot press keys: unit tests cover the logic, and a UI test
  sends real keys to the hidden Linux window with `xdotool` (skipped when it is missing).
- A single-line input can explicitly set `shift_enter=True` and its own
  `on_submit` when Enter must invoke an action other than the popup's primary
  action. The AI icon prompt uses this to generate without saving the picker.
- Disabled or hidden actions and disabled inputs must not be submitted. If an
  operation disables cancellation, disable that button so Escape is disabled
  too. Preserve validation, busy-state guards, conflicts and unsaved drafts;
  repeated keyboard events must not duplicate an in-flight submission.
- Both keys affect only the active popup. Closing or submitting a nested popup
  must preserve its parent form and unsaved input. Dropdowns, searchable trees,
  native date/time pickers and focused buttons keep their own keyboard
  activation; selecting an option must not also submit the parent form.
- Native date/time pickers retain Flutter's keyboard behavior. Do not install
  a page-wide hardware-key handler for popup shortcuts.
- Add focused regression coverage and run the
  [desktop popup checklist](testing.md#desktop-popup-keyboard-shortcuts), including
  valid/invalid inputs, action-button focus, nesting and disabled actions.

The shared helper adds `PopupKeyboardListener` controls (subclasses of Flet's
`KeyboardListener`) around content and actions.
Listeners follow the dialog's focus tree, so dropdown menus and nested pickers
can consume keys without also closing/submitting the parent. Action-button Enter
uses native activation, not a second synthetic click. Multiline fields and
single-line fields with `shift_enter=True` emit `submit` on Enter; on desktop
other single-line fields use the focus-scoped listener. The pinned client also
emits `submit` for a plain single-line field, which is what the Android keyboard's
Done does, so set such a handler on Android and iOS only: on desktop it would run
beside the listener and submit twice. The name field of the short category form
does this. Input discovery
follows Flet's dataclass control fields, excluding Python-only state.
Flet 1.2.2 has no public programmatic button-click dispatch; the helper uses
`button._trigger_event` and checks the active dialog stack. Regression tests
exercise real sessions and protocol serialization; recheck these compatibility
boundaries and actual keyboard delivery on a Flet upgrade.

Flet 1.2.2's Material dropdown retains an internal Escape shortcut even after its
menu closes. The local popup keyboard extension uses a focus-scoped Flutter
action dispatcher to forward only a **closed** menu's dismissal intent to the
same listener's Escape handler. Open menus keep native Escape/Enter behavior.
Mouse clicks outside an input can also leave a dialog's route itself focused
after a nested date or icon picker closes. Only the content listener enables
focus recovery: if the active route has primary focus with no focused descendant,
the extension focuses a non-traversable Escape fallback. It does not replace
restored input/button focus or handle Enter, and never focuses an obscured route.
There is no page-wide hardware-key handler. The existing Python helper still
enforces active-dialog, disabled-action and busy-state guards.

On native Android, `show_dialog` wraps dialog content containing dropdowns in
the local `PopupMenuBackScope`, and the root screen content uses
`ScreenMenuBackScope`. Flet's Material dropdown menu is an overlay rather than a
route, so each scope checks its subtree for an open dropdown menu and closes it
before Back reaches the dialog's pop checks or the screen's Python Back handler.
The dialog scope uses a pop guard, while the screen scope keeps a local route
history entry and forwards Back with no open menu to `FinanceView._system_back`
through the control's `back` event and `confirm_pop` reply. Nested dialogs and
native date/time pickers remain separate routes. Android's IME handles Back
before the application when appropriate; web and iOS are not wrapped. The scopes
depend on the pinned Flet/Material dropdown widget structure and recheck them on
upgrades.

## Reveal scrolling

`scroll_to(scroll_key=...)` resolves the target's Flutter `GlobalKey` at call
time, so a target that has just been made visible has no context until the client
lays it out. Reveals therefore scroll from the target's `on_size_change` event
instead of from the handler that changed `visible`: accounting budget reports
attach the handler to the highlighted row, and bulk transaction rows attach it to
the row's details column when **Row details** is opened, then drop it. A collapsed
row never scrolls. Scrolling only after layout keeps the animation aimed at the
final position; a scroll request sent with the visibility patch is a no-op.
The inbox's **Import settings** link jumps to its section without an animation.

**Test rule** in the rule editor is an exception. Its targets, the test heading
and the two pattern fields, are already laid out, but a result of unchanged size
reports no size change, so the editor waits briefly for the new result to join
the scroll extent and then scrolls. Each key sits on an empty box above its
target: a rebuild of a keyed control creates a new `GlobalKey`, which would
remount an input.

All screens share the body's scroll view, so every new page visit, including
Back and Forward, resets it to the top. A section reveal then runs from its
layout event.
The import inbox is the exception: the body does not scroll while it is open, and
the inbox scrolls its own list below its fixed app bar and tabs.

## Snackbars with an action

A `SnackBar` that has an `action` defaults to `persist=True` and then never
closes by itself; set `persist=False` where the timeout matters. Replacing a
snackbar and setting `open=False` both report `on_dismiss`, and pressing the
action reports `on_action` before that dismissal. Opening a snackbar also removes
the one on screen, so the inbox queues a plain message while an Undo is offered.
The inbox keeps its snackbars in `page.overlay`: on the dialog stack, `pop_dialog()` could close a snackbar in
place of the dialog it was meant for.

Android's launcher-app listing and icon rendering run on a background thread in
the notification bridge. Method-channel handlers otherwise run on the platform
thread, which Flutter merges with the UI thread, delaying frames and scrolls.

## storage diagnostics verification

`uv run inv verify-flet` opens a real MCP stdio session and queries FilePicker
`get_directory_path`, Service, Page `run_task`/`on_disconnect`,
SharedPreferences, TextField `on_change`, Button `on_click`, and build CLI help.
Phase B also checked `BasePage.show_dialog/pop_dialog`, `AlertDialog` and
`TextButton.on_click` for modal conflict feedback.
Pinned source was also inspected for Service auto-registration, async invocation,
extension discovery and `dev_packages` resolution. The custom service necessarily
uses Flet's protected `_invoke_method` hook, following its official extension
pattern; its compatibility must be rechecked on Flet upgrades.

The standard directory picker is unsupported in web mode; see
[browser preview limitations](deployment.md). On desktop it returns a path-like
string but supplies no directory document
operations or persisted-grant inspection API. Android therefore uses the local
extension instead, with provider operations delegated to existing Flutter SAF
libraries. See [the storage report](android-storage-validation.md).
SAF grants access, not synchronization or offline availability; the selected tree
must meet the [local-folder requirements](synchronization.md#local-folders-and-sync-clients).

## Beancount action

Stage 2 verified Button `on_click`, Text `selectable` and build CLI through MCP.
The existing imperative async-handler pattern runs the fixture experiment via
`asyncio.to_thread`; errors are shown/logged without touching storage state.
Android packaging uses the supported `tool.flet.android.extract_packages`
setting, verified against build CLI/installed 1.0.1 source and actual APK contents,
because the parser libraries read grammar data using filesystem paths.
