# Testing

`uv run inv check` validates and compiles gettext catalogs, then runs Ruff
format-check, Ruff lint, Pyright and pytest. It stops at the first failure and
preserves command failure status. `uv run inv format` formats Python source;
catalog compilation writes generated MO files, not maintained PO translations.
Pytest bounds each test to 120 seconds and reports thread stacks on a timeout,
so a stalled test fails explicitly instead of exhausting the CI job deadline.
Use short descriptive parameter IDs for image/binary fixtures: pytest includes
them in `PYTEST_CURRENT_TEST`, where large payloads can exceed Windows limits
and flood failure reports. Text fixtures and subprocess decoding use explicit UTF-8.
Lossless journal fixtures disable newline translation when writing; test both LF
and CRLF against the exact source rather than the host's default line endings.
Run individual Invoke tasks to iterate. Pass focused pytest selectors through
`PYTEST_ADDOPTS`, using your shell's environment-variable syntax, for example on
POSIX shells:

```sh
PYTEST_ADDOPTS='-q -k budget' uv run inv test
```

`uv run inv test` and `uv run inv check` run the whole suite in parallel with
pytest-xdist, by default with one worker per CPU up to eight. Override this with
`--workers`, for example `uv run inv check --workers=4` to use less memory and
CPU. `--workers=0` runs in one process, which suits small selections, `--pdb` and
`-s`; set it as an option, because `-n` in `PYTEST_ADDOPTS` is overridden by the
task. Direct `pytest` runs stay serial. Tests must not depend on execution order
or on state shared between processes, such as fixed ports or fixed file paths.

`uv run inv check` and `uv run inv test` do not open a window or build Flutter
(see [Driving the real app](#driving-the-real-app-linux) for the separate task that
does). Current coverage checks
settings parsing, pure readiness decisions, side-effect-free entry point,
imperative view construction, Flet event failure tracebacks, sanitized logging,
Invoke host selection/command contracts, and mobile debug marker cleanup. Flet
event tests use pinned internals to verify the actual failure path; revisit them
on a Flet upgrade.

Stage 1 storage passed user-confirmed physical-phone testing; its focused
conflict/backup/failure tests remain intact. Stage 2 adds synthetic Beancount
fixtures and official Beancount 3 desktop comparisons: parsing, typed metadata,
includes, balances/period totals, lossless edits and temporary-file append,
unsupported/unknown syntax, and Android extraction configuration. All accounting
numbers use Decimal; unit summation is deliberately not a full validator/engine.
`uv run inv beancount-diagnostics` runs the same bounded check as the phone action.
`uv run inv probe-beancount` prints the library capability matrix;
`uv run inv check-beancount-apk` verifies grammar extraction and smoke-tests the
actual APK payload on host CPython. Neither replaces Android device execution.

For new behavior, prefer small domain/service tests with fakes for external I/O.
Add success and meaningful failure cases, cancellation/timeouts when relevant,
and verify no sensitive values appear in logs. Keep UI tests about state and
behavior, not incidental control ordering. Do not mock the decision under test.

Entity-icon tests use a bundled offline catalogue, synthetic images and temporary
sidecars. They check catalogue filtering and limits, exact pixel/proportion
thresholds, raster normalization,
inert SVG validation, style ordering, license retention, offline restart, stale
and concurrent assignments, migration, explicit I/O failures, UI propagation and
real Flet modal keyboard dispatch with retained parent drafts. See
[Entity icons](entity-icons.md). Native SAF and file-picker behavior still need
device checks; APK compilation or host-payload execution is not that proof.

Before publishing, also run a real target build and launch it. Unit tests cannot
prove native plugin availability, platform permissions, icon appearance, signing,
or browser/Pyodide compatibility. Check desktop/mobile viewport sizes and inspect
the packaged output, not just a development server. Manual CI build artifacts are
build smoke tests, not store certification.

Browser previews help inspect layout, not local journal access:
`FilePicker.get_directory_path()` is unsupported in web mode. Static/Pyodide
packaging is not a supported financial-storage target; see [Web deployment](deployment.md).
Apple build tasks do not establish device-tested iOS/macOS support. The main
developer does not have Apple devices to validate app behavior on those platforms.

## Performance measurements

`uv run inv perf-journal --target <empty-dir> [--profile tiny|realistic|large]
[--icons none|catalogue|raster] [--end YYYY-MM-DD]` writes a deterministic synthetic
journal and preferences into a new directory. *Realistic* has about 3,800
transactions; *large* has about 36,600 and a deeper category tree. Fix `--end` when
comparing runs. Start the app against it with `XDG_CONFIG_HOME=<dir>/config`, as the
task prints; the tool never touches your own configuration.

Automated tests check how much work an action does, not how long it takes: for
example, that a dialog does not scan the journal once per option. Timings come from
the GUI measurement scripts in the ignored `build/perf/` directory. They drive a
release Linux client, record Flutter frames from `WAYLAND_DEBUG=client` and report
Python time, message size and time to the first frame for each action. They depend
on Flet internals and a live display, so they are not part of `uv run inv check`.
Use medians of at least two runs on an idle machine and treat differences under 20%
as noise. Methods and baseline figures are in the
[Linux performance investigation](linux-performance-investigation.md).

Engine comparisons for issue #104 live in `experiments/ledgermill`:
`uv run inv engine-bench --journals <a,b>` times the current loader against Ledgermill
variants and other engines on perf journals and checks their balances against Beancount.
The tasks and results are described in [its README](../experiments/ledgermill/README.md);
nothing there is part of `uv run inv check`. The workflow `.github/workflows/ledgermill-experiment.yml`
builds the binding and runs the experiment tests on Windows and Linux when the experiment
changes or on demand; it is not a required check.

## Accounting engine checks

`uv run inv engine-check` compares the engine that ships in the apps with official Beancount 3
(the oracle, installed as a development dependency). It is not part of `uv run inv check`: a full
run takes about half an hour. The experiment's own comparison (`experiments/ledgermill`) covers
only the copy of the engine it built; this one loads the installed `textmoney_engine` package, and
the app's own reader on top of it, on synthetic journals:

- seeded random journals with plain and left-out amounts, calculations, several currencies,
  prices, `balance`, `pad`, `close`, metadata, tags, links, a currency code with a dot, dates on
  both sides of the checked `TODAY`, saved queries, one of the supported options and, in some, lots
  and amounts beyond two decimals; TextMoney refuses the lots and the engine must still get them
  right;
- a small random edit (a deleted, doubled, swapped or reworded line) of half of them, which often
  leaves a journal Beancount still reads, with other balances;
- the hand-written journals in `tests/fixtures/engine_check`, and the compatibility fixture;
- each random journal once more, rewritten as people write one by hand (a first-line heading, short
  or slashed dates, `\q` in quoted text, a lowercase `operating_currency`, Windows line endings) with
  a few dated directives added: Beancount must read it as it reads the original, and it is reported
  apart as `hand-written` (`--replay SEED:INDEX:hand` prints one).

**Run it** when `engine/` changes, when the `textmoney-engine` or Ledgermill version changes
(`engine/README.md`, step 4), when `engine_text.py` or `ledgermill_journal.py` change how a journal
reaches the engine, and before a release that includes any of them. Use a new seed each time and
write it in the commit or the ticket.

```sh
uv run inv engine-check --count 500000 --seed 20261220 --workers 6   # about 20 minutes on 6 cores
uv run inv engine-check                                               # 3,000 journals, seconds
uv run inv engine-check --replay 20261220:4711                        # print one journal
```

Each journal is read by Beancount, by the engine on the copy the app gives it, and by the app's
reader. The report counts the outcomes for the engine and for the app separately:

- `same`: the same verdict, the same postings, the same failing balance checks;
- `known`: a difference listed in `KNOWN` in `tools/engine_check.py`, each with its reason: lots bought
  on one day sold in another order, a `document` whose file does not exist, numbers over 28 digits,
  and TextMoney's own rules (no lots, twelve integer digits, two postings, one currency per entry,
  the `time` format);
- `new`: a difference that is not listed;
- `failure`: a crash, or balances that differ from Beancount without an error. A balance check that
  fails in one and passes in the other counts here too.

**Pass** means no `failure` and no `new`: the run exits with 0 and prints `PASS`. Otherwise it exits
with 1 and prints, for each new or failing kind, its first journal, shortened to the lines that
still show it, in `build/engine-check` (replay the original with `--replay`). For each:

1. A crash or a silent difference in balances is a defect. Fix it or open a ticket before releasing.
2. A valid journal the engine refuses, or that Beancount refuses and the engine opens, is a defect
   unless it is understood and accepted. Then add it to `KNOWN` with its reason, and a hand-written
   journal showing a valid way of writing it to `tests/fixtures/engine_check`.
3. Run again with the same seed: only the settled differences may be gone.

Keep a hand-written journal for every valid way of writing a journal that the engine once refused
(#130), because random journals reach rare constructs only by chance. The journals there must stay
within what TextMoney opens, since the tool reports a refusal of one as new.

## Driving the real app (Linux)

`uv run inv test-ui` runs `ui_tests/` against the real app: the Python app runs inside
pytest and a real Flutter window, drawn on a virtual display, connects to it and is
driven by taps and typed text. Each test checks what the screen shows and what was
written to the journal, which it re-reads with the official Beancount loader. It needs
Linux, `xvfb-run` and the Flutter SDK that Flet installs; the one test that presses keys
(Ctrl+Enter in the Beancount text) also needs `xdotool` and is skipped without it. It is not part of
`uv run inv check` or CI.

- The first run builds a small Flutter host in `build/ui-test-host/` (about one to two
  minutes) and reuses it until the Flet version or an extension changes.
- `--runs N` repeats the whole suite and reports each run's time and failures, which
  is how flaky tests are found. `--keyword TEXT` selects tests by name.
- Every flow runs twice: `phone` (the mobile preview, 390 by 844) and `desktop` (the
  rail, 1280 by 900).
- Preferences, the shared-settings folder and the journal live under pytest's
  temporary directory with every `XDG_*` and `FLET_APP_STORAGE_*` path redirected, so
  the real configuration and journals are never read or written. The data is
  synthetic (`ui_tests/journal.py`). Dates use UTC, so a test that runs across UTC
  midnight can disagree about "today" (about one full run in 700, at 00:00 UTC): rerun
  first. The remedy, if it recurs, is documented in `today()` in `ui_tests/journal.py`.
- Every feature that can be driven here gets tests in `ui_tests/` next to its unit tests:
  the main flow, a cancel or refusal that leaves the journal untouched, and both layouts
  (the `layout` fixture runs each test twice). `ui_tests/test_transaction_source.py` is a
  model.
- To write a test, use `ui_tests/driver.py`: look text up with the app's own
  `translate` labels (`label("key")`), wait with `wait_for_text`, bring a control into
  view with `reveal(ScrollKey)`, and address text fields and navigation by their
  keys. `find_by_text` sees off-screen controls too, so repeated words need a key
  or `tap_option`, which taps the topmost match. Wait for the journal to be written
  with `wait_for_journal` instead of sleeping.
- A test module starts from another journal or device setting by overriding the
  `journal_text` or `extra_preferences` fixture (see `ui_tests/test_trailing_spaces.py`).
- The host is a profile build. A debug build fails at startup on a layout assertion
  in the main body (a scrollable column with an expanded child) that the release
  client does not hit. Profile builds also lack Flutter's debug-only text shortcut,
  so the host registers the test text-input mock.
- A hidden window draws no frames, so the fixture shows the window and sizes it in one
  update before the first pump.
- Limits: no hardware keys, Android Back or IME, no ripple or tap-feedback checks,
  no screenshot comparison, Linux only. Android Back and Android's own screens are
  covered [on an emulator](#driving-the-real-app-android); check the rest on a device
  or desktop as before.
- Without `xvfb-run`, point `FLET_TEST_FLUTTER_APP_DIR` and `FLET_TEST_APP_BINARY` at
  the built host and run `pytest ui_tests` on a desktop to watch the window.

## Driving the real app (Android)

`uv run inv test-ui-android` runs `ui_tests/android_app/` against the Dev APK on an
Android emulator. The tests are outside the app: they tap and type over adb, read
Android's own UI tree and check the journal file on the emulator. This covers what
Linux cannot: Android's folder picker and permissions, saving through them, system
Back, restart and the packaged engine. It is not part of `uv run inv check` or CI.

It needs a Linux host with `/dev/kvm`, the Android SDK with the `emulator` package and
`system-images;android-35;google_apis;x86_64`, 6 GB of available memory and a Dev APK
from `uv run inv build-android-dev`; the task names whatever is missing. Do not run it
beside `test-ui` or a build: on a loaded computer adb commands stall. A Gradle daemon
left by the APK build keeps about 3 GB for a while.

It is slow: every screen read takes a few seconds, so a test takes about two minutes and
the two example tests about four, after about a minute to start the emulator. A busy
computer adds to all of these.

- The task creates the emulator `textmoney-ui` once, starts it without a window from a
  clean state and always stops it. `--serial emulator-NNNN` uses one you started, and
  leaves it running. Phones are refused: the tests clear app data and folders.
- `build-android-dev` writes `<apk>.json` (commit, uncommitted changes, SHA-256) beside
  the APK. The task refuses an APK without a matching one and warns when its commit is
  not HEAD. Rebuild after changing the app; `--apk PATH` tests another build.
- `--keyword TEXT` selects tests by name; `--runs N` repeats them and reports each run.
  The runs end early if the emulator stops answering; its log is
  `build/ui-test-android/emulator.log`.
- A failed test keeps `screen.png`, `screen.xml`, `logcat.txt` and the journal folder
  in `build/ui-test-android/<test>/`.

To add a test for a ticket, copy `ui_tests/android_app/test_example.py`:

- `android` is the app as after a new install; `opened_journal` has also opened a
  synthetic journal through Android's picker and waits on Home. Override the
  `journal_text` or `journal_files` fixture to start from something else.
- Find things by the app's own labels (`label("key")`): `tap`, `tap_until`, `wait_for`,
  `wait_for_gone`, `scroll_to`. A label matches a whole text or the first line of a
  description, never a part of one.
- Android gets no label for a text field or dropdown, so `fill` and `choose` take an
  identifier. Give a new field one with `ft.Semantics(content=..., identifier=...)`;
  it is neither shown nor announced.
- `save`, `cancel`, `back`, `restart` and `opened_journal.wait_for(...)` cover the usual
  steps. A screen dump takes seconds, so wait for what you expect; never sleep and read
  once. `adb` types printable ASCII only.
- A ticket's tests cover the main flow, checked in the saved journal when it saves, and
  a cancel or refusal when the flow uses Android's own screens.

Still checked on a phone: vendor differences, the on-screen keyboard, gesture Back, tap
feedback, speed, notifications from real apps and cloud folders.

## Android popup Back

`uv run inv test-popup-keyboard` exercises Flutter system-Back dispatch against
Flet dialogs, screen dropdowns, ordinary and wrapped dropdowns, nested drafts and
route guards. Before release, use an Android device or emulator to check the
dropdown checklist in issue #32, including Settings → AI model menus, gesture
and button Back, a visible IME, nested dialogs, and returning to screen history.
Flutter widget tests do not simulate Android's IME or predictive gesture
dispatch. Recheck desktop Escape/Enter and disclose untested platforms.

## Background refresh and scrolling

Use an isolated synthetic journal with enough transactions, accounts, categories
and budgets to make the views scrollable. Check both wide and compact layouts:

- Scroll Home, Transactions, Accounts, Categories and Budgets partway down.
  Leave each view idle for at least 35 seconds, covering journal polling and
  the less frequent icon/shared-settings poll. Unchanged data must not rebuild
  rows, flash budget cards or return the scroll position to the top.
- Edit the synthetic journal externally while Transactions or Budgets is
  scrolled. Confirm new data and the external-change notice appear without a
  scroll-to-top reset. Added or removed content above the viewport can naturally
  change which rows are visible; this is not item-anchored scrolling.
- Keep an unsaved form open during polling and an external change. Its input
  must survive, while stale saves remain rejected.
- Change the budget month or filters. Previous-selection figures must not
  appear under the new selection while calculation is pending. Simulate a
  calculation failure and confirm old cards clear and an error is shown.
- Exercise a local midnight/month boundary: current-date balances, Home budgets
  and current-period reports must still update. Preserve an explicitly selected
  report period.
- Scroll one page partway down, then open another from the bottom bar, More, the
  rail, a link, Back and Forward. Each page must start at its top, including
  Transactions opened from the notification inbox or its settings.
- On a physical Android device, force-stop the app, then use **Import settings**
  in the notification inbox. The settings section must appear without a pause
  while installed apps load. Open **Apps to monitor**: icons fill in, and
  searching and scrolling stay responsive.
- On Android with synthetic notifications, scroll the inbox at 360 dp: the app
  bar and tabs stay put, no add-operation button covers it, and the last card
  clears the navigation bar. **Check now** shows progress and then the counts.
  **Accept**, **Accept all** and **Skip** offer **Undo** for about five seconds
  and the snackbar then closes by itself. After Undo the cards return. Leave the
  inbox, or switch apps, while Undo is offered: the items are in Processed on
  return. To end the app while Undo is offered, use `adb shell am force-stop`
  with the app's package name, because opening the recent-apps screen pauses the
  app and so writes first: the items remain unprocessed. Save a reviewed
  suggestion while Undo is offered: Undo stays, and the saved message follows it.
- On Android with synthetic notifications, edit a rule at 360 dp. Without a
  rule-drafting model and key no AI control appears; after adding both they
  appear without a restart. **Test rule** brings the result into view, an invalid
  pattern is marked and brought into view, and an AI draft opens full screen with
  Cancel returning to the unsaved rule.
- On Android with synthetic notifications, leave one unmatched, add a matching
  rule in Settings and return to the inbox: the card stays where it was and a
  notice counts it. **Review** opens the preview, and only **Apply changes** moves
  it. Repeat with an ignore rule and with **Not now**, which stays hidden across
  tab switches until the rules change the proposal. **Check now** with nothing new
  changes no outcome. Then review a suggestion, edit its amount and description,
  and change the matching rule's amount: at 360 dp in light and dark themes the
  dialog shows old and new values without truncation and marks the edited fields.
  Cancel keeps the edits, and applying fills the form as listed. Both notice
  buttons show tap feedback inside the button.
- On Android with synthetic notifications at 360 dp, in English, Ukrainian and
  Russian, light and dark: leave one notification unmatched, one ignored by one
  rule and one ignored by another. Change the rules so the first becomes a
  suggestion with a missing category, the second is caught by a different ignore
  rule, and the third matches nothing. The notice counts 2. **Review** groups the
  changes under the rule that applies, suggestions first; each card says what
  changes, what it was before and shows the full text, and the suggestion lists
  every problem. The second notification appears under **Only the rule changes**
  and is counted separately. Nothing is cut off; scrolling the list opens nothing,
  cards show no ripple, and **Cancel** and **Apply changes** stay visible. Then
  change only an ignore rule's name: no notice appears, and **Apply rules again**
  lists the affected notifications. **Apply rules** on a possible duplicate shows
  the rule as a heading, with **Previous rule** when it differs.

## Android notification capture on a device

Automated coverage: `tests/test_notification_selection.py` compiles the Android-free
Java selection class with the installed JDK and runs synthetic scenarios (group
summaries over children, a summary alone, groups shared across apps, oversized
title or body, the 4,096-character boundary, key stability, what is reported as
shown). It skips when no JDK is on `PATH`. `tests/test_notifications_android.py`
covers the bridge response with skipped and shown entries. They do not prove
`NotificationListenerService` behavior.

Run on a physical device, with notifications posted by a test app or the system
using synthetic text only. Never use real notifications or bank data, and never
copy notification content into logs or notes:

1. Manual capture: **Check now** imports the visible notifications of selected apps
   only; counts and the result message are correct.
2. Nothing is processed on launch or resume; only **Check now** reads notifications.
3. Revoke notification access in system settings: the inbox shows the access
   banner, and **Check now** reports that notifications could not be read and
   changes nothing: no entry leaves **Processed** and nothing is deleted. Restore
   access and check again.
4. Reboot, reopen: access and the connection state are correct, and no
   notification is processed until a check.
5. Source notifications are not dismissed, changed or marked read by a check.
6. Navigation badge counts match the unresolved and suggested items.
7. Review and save a suggested transaction into a disposable journal.
8. Edit a rule, use **Test rule**, and draft a rule with AI using a mocked or test
   provider, never a real one.
9. Post a bundled set (several children plus the system group summary) from one
   app: one entry per child, none for the summary. Post one with a lone summary.
10. Post a notification with a title or body over 4,096 characters beside normal
    ones: the check completes, the normal ones are imported, and the result says
    how many were skipped as too large.
11. Every control used above shows visible tap feedback inside the touched element.
12. With a synthetic test app that posts under a fixed notification ID, post the
    same text twice and check after each: one card with **Posted again**. Tap the
    row, confirm the acknowledgement is required, cancel, then add it separately:
    two cards.
13. Post different text under the same ID and check after each: two suggestions,
    the later one naming the one it replaced. Make both share date, amount and
    currency, import the first, and **Review** on the second opens the duplicate
    choices. Repeat with the imported entry moved one day (still offered, with its
    date) and two days (not offered), and with a transfer of that amount. Import a
    transfer with a fee, and an exchange whose fee is in the sent currency, then
    post the same text again: each is offered with **Account matches**. A top-up
    into the account is not offered for an expense of that amount, and an entry at
    23:58 is shown five minutes from a suggestion at 00:03 the next day.
14. Import one, post its text again and check: a possible-duplicate card that says
    why, with **Apply rules** and **Skip**, and **Create rule** in its menu.
15. Use **Reset import history** in settings, then **Add older notifications** on one
    still visible: it is sorted by the current rules and marked recovered.
16. At 360 dp in light and dark themes, in English, Ukrainian and Russian, the
    reason lines and the **Posted again** row wrap without overflow. The row and
    **Apply rules** show a ripple inside their bounds, and scrolling from the row
    opens nothing.
17. With notification access revoked, tap **Enable checking**: the
    explanation appears before Android's screen. Cancel changes nothing.
    **Continue** opens Android's screen; grant access and go back: the same
    settings section shows it connected with checking on. Repeat from
    **Open Android settings**, and open **About notification access**.
18. With synthetic suggestions and unmatched samples captured, use **Turn off**,
    the Settings switch and deselecting an app in turn. Each says what is kept.
    **Keep** leaves it; **Delete captured data** asks again before removing it.
    Deselecting removes only that app's data, and its dialog appears above the app
    picker.
19. **Skip** and **Accept** leave the notification in Android, and their dialog or
    Undo message says so. At 360 dp in light and dark themes, in English,
    Ukrainian and Russian, the new dialogs and messages are not truncated.
20. With data folder A selected, **Check now**: the suggestion card names A as its
    journal and its review says **Save** writes to A.
21. Select folder B, with the same rules as A, and return to the inbox: the card names A, in red,
    as not the open journal, with no duplicate row. **Review** names both folders;
    **Cancel** changes nothing.
22. **Open another journal** and pick A: the card is normal again and **Review** opens.
23. With B selected, **Use open journal**: the review names B, accounts B lacks are
    empty and marked, and saving writes to B only.
24. With no data folder selected, check notifications: the card says the journal is
    chosen at review. Select A, open and cancel the review, then select B: the card
    still says so.
25. With two different folders of the same name, the mismatch dialog says they are
    different folders.
26. Rename a folder in a file manager and select it again: the new name appears and
    suggestions made before show the mismatch with the old name. Repeat the name
    check with a cloud document provider if one is available.
27. At 360 dp in light and dark themes, every mismatch dialog button shows a ripple
    inside its bounds, and TalkBack reads each journal line as one phrase.
28. Import one notification and skip another. Swipe the skipped one away and
    **Check now**: it leaves **Processed**, the tab count drops by one, the
    imported one stays and the journal is unchanged. Entries whose notification
    is still there stay through several checks.
    An ignored card swiped away leaves **Not processed** at the next check, while
    a swiped suggestion stays.
29. Process a child of a bundled group: it stays while the group is there. Swipe
    the whole group away and check: the entry leaves.
30. Reboot, reopen and check: every processed entry leaves and the empty state
    says why. Repeat with **Clear all** instead of a reboot.
31. Snooze a processed notification and check: it leaves. Let it return and check
    again: it is listed again. Note whether Android kept its post time; with a new
    one it returns as a possible duplicate.
32. Post a hidden entry's text again under the same ID: a possible-duplicate card,
    never a suggestion.
33. Revoke notification access, swipe a processed notification away and try
    **Check now**: **Processed** is unchanged. Restore access, deselect that app,
    keep another selected and check: the deselected app's entries stay.
34. Process a normal notification, post one with a title over 4,096 characters
    from the same app and check: nothing still in Android leaves **Processed**.
35. **About notification access** explains the rule. The note above **Processed**
    wraps at 360 dp in light and dark themes, in English, Ukrainian and Russian,
    and shows no ripple on tap.
36. Open **Similar journal entries** with one match and with enough matches to
    scroll, in portrait and landscape. With one match the sheet is short and the
    journal shows above it; tapping there leaves it. **Cancel**, Back, Escape on a
    hardware keyboard and swiping down by the handle or title each leave the card
    unchanged. Scrolling the matches never closes the sheet, and the actions stay
    above the system navigation bar. Double-tap **Review**: one sheet opens. From
    **Skip**, the sheet also offers **Skip**, which asks before erasing. Mark one
    as already entered and **Undo**; repeat and let the message close.
37. In **Import from notifications** with five or more rules at 360 dp, in
    Russian, light and dark themes: a tap anywhere on a rule card, including its
    padding, ripples inside the card and opens a menu at the finger. Tapping the
    switch or the drag handle does not open it, and scrolling the list never does.
    Back closes it. **Delete** asks for confirmation naming the rule. **Move up**
    and **Move down** are off for the first and last rule. TalkBack reads the card
    as one button, with the switch and drag handle as separate controls.
38. In **Import from notifications** at 360 dp, in Russian, light and dark themes:
    with access revoked and checking on, **Открыть настройки Android** is the only
    filled button. After granting and returning, **Приложения для мониторинга** or
    **Импорт из уведомлений** becomes the filled one. The refresh icon in the
    status card ripples inside its circle, shows a ring while the status is read, and
    TalkBack reads it as "Обновить состояние". **Удалить сохранённые данные** and
    **Сбросить историю импорта** are red, under **Данные на этом устройстве**, and
    still ask for confirmation. Nothing is truncated, and scrolling never triggers a
    button.
39. With no app chosen and nothing captured, **Import notifications** in Settings
    is disabled and says why. Choose an app: it is enabled and opens the inbox
    without a check, and Back returns to the same place in Settings.
40. Capture a synthetic suggestion and an unmatched sample, then **Delete captured
    data**: both move to **Processed** as **Captured content cleared**, and rules
    and app choices remain. Capture more and use **Reset import history**: every
    entry goes, a check suggests nothing posted before the reset, and **Add older
    notifications** still lists the ones Android shows.
41. On Android 15 or later, post a synthetic notification that Android treats as
    holding a one-time passcode, and use **Check now**. The user guide says Android
    may hide such content from TextMoney; note whether the text arrives intact and
    record the Android version.
42. The user guide's statements about low-RAM devices on Android 10 or earlier and
    about work profiles come from Android's reference, not from a device run. When
    a suitable device is available, confirm that access cannot be granted or
    notifications are not read, and record it.

The retention limits in the user guide (30 days and 500 for suggestions and
unfinished saves, 7 days and 200 for samples, 90 days and 10,000 for records) are
the constants in `infrastructure/notification_store.py`. Tests refer to the
constants, not to the numbers, so check the guide whenever they change.

### Two installs sharing one data folder

Automated coverage: `tests/test_notification_sharing.py` runs two installs with
separate private stores against one folder on disk, and
`tests/test_notification_sharing_ui.py` covers what they show. Neither exercises
the Android folder provider. Install TextMoney and TextMoney Dev side by side,
select the same disposable folder and the same synthetic source app in both:

1. Start with an empty folder and give each app its own rules, one identical in
   both. The first app shares without asking, and its Settings says nothing about
   sharing. **Import notifications** in the second shows a
   banner with **Merge rules**. The confirmation is short; **Not now** changes
   nothing. After **Merge** both list the same rules in the same order, shared
   ones first and the identical one once.
2. Create, edit, disable, reorder and delete a rule in one; return to the other.
3. Check notifications in both, skip one in the first and open the inbox in the
   second: its card is gone and **Processed** names the first install.
4. Open a review in the second, import the same notification in the first, then
   save in the second: nothing is written.
5. **Undo import** in the second for the first's import while the notification is
   still shown: one transaction is removed and the notification returns to both.
6. **Delete entry** in one; check notifications in both, then restart both: it
   does not return.
7. Put a damaged `.json` file into `textmoney-phone-notifications/`: both screens warn,
   **Undo** is refused and saving an import asks for the acknowledgement. Remove
   the file and use **Check again**.
8. Select another folder, then the first again: each shows its own rules. With
   a suggestion and an ignored card waiting, select an empty folder: both stay
   listed, unsorted. Select the first folder again: they are sorted as before.
9. Swipe a processed notification away and check in one app: only that app drops
   the entry. After the other checks too, both show the same **Processed** list.
10. Tick an app in one, then open the other: it is ticked there. Untick it and
    switch back: it is unticked, with no confirmation either time.
11. On a second phone, select a copy of the folder: no apps, rules or processed
    entries from the first phone appear, and nothing changes on the first.

Record each run below: date, device model, Android version, the numbered checks that
passed, and any that failed or could not be run, with the limitation. Android
versions and devices not listed here are untested.

| Date | Device | Android | Passed | Failed or not run |
| --- | --- | --- | --- | --- |
| 2026-12-07 | Motorola Signature | Android 17 | 1–41 | 42: not run; no low-RAM device or work profile available |

Linux browser checks at 390 and 1,366 pixels verified stable transaction and
budget scroll offsets over repeated polls and budget-limit changes. Browser
compact layout is not verification of physical Android or native Windows
scrolling; repeat these checks on the target devices.

## Bounded Operations history

The reference budget is at most 50 operation cards, plus that page's date
headers and full-day summaries, with no retained page cache or full sorted
transaction-list copy. Synthetic Python tests bound retained page allocations
to 2 MiB after garbage collection and transient allocations to 12 MiB, excluding
the already-loaded ledger and executor startup. Flet's discarded control cycles
can await a later GC generation; do not force collection on every user action.
These are reference-fixture thresholds, not a total application-memory promise.

A Linux `tracemalloc` probe across 120 page turns retained approximately
0.52–0.57 MiB for both 1,000- and 10,000-operation journals, with transient
peaks around 6–7 MiB. Tests also cover a very busy single date, complete-history
filters, date totals spanning page boundaries, discarded controls, external
reload/source-ID changes, current row actions, pending-request invalidation on
filter/navigation changes, explicit load failure/retry and reported scroll failures.

On a large synthetic journal, verify wide and compact layouts:

- Browse several Older pages, return with Newer and Latest, and reach the end
  of history. Check that the quiet links and loading indicator remain usable,
  old rows disappear, and paging returns to the full screen top, including its
  header and upper paging links. Unchanged background refreshes retain scrolling.
- Measure both Python page overhead and client heap/renderer behavior over
  repeated page turns. Client heap measurements include Flutter/web runtime
  overhead and cannot be equated with the Python allocation budget.
- Check complete daily totals where a date spans pages, whole-history
  account/category filters, edit/delete/read-only actions after paging and
  external reloads, and retained unsaved form input.
- Leave a deep page scrolled during unchanged polling. It must not return to
  recent history or reset scrolling. Reload a changed journal and verify the
  current chronological page remains meaningful without reusing stale IDs.

Repeat on native Android, Linux and Windows before release. Browser compact
layout does not establish native device behavior.

## Form and report layout

At desktop and narrow viewport widths, compare the rendered control boundaries,
not only Python `width` values. In Flet 1.0.1, a standalone dropdown can keep its
intrinsic width even in a stretched column; `expand=True` inside a row gives it
the available horizontal space.

- Accounts and Categories: in a window wider than 1416 px, their right edge, with
  the Create button, matches Reports'. Check again while resizing across that width.
- Add account and Add category: dropdowns align with the input fields, including
  the Parent dropdown in nested category creation and the account's Other
  variants dropdown when code suggestions are available.
- Add/Edit budget (also Change from date and Stop): Category and Interval
  dropdowns align with the other inputs. Category options place parents before
  their descendants and indent each nested level, like Add operation; income
  labels retain their localized prefix. Selecting a nested category saves its
  technical account, not its display label.
- Add/Edit operation: Category and Date inputs have equal widths, with their
  create-category and calendar buttons aligned.
- Settings: optional Default transaction account and its None choice fill the
  content width. Save/restart, change/clear it and open new expenses, receipts and
  transfers; only the primary/source account is preselected, manual choices and
  existing transactions are unchanged. Inactive/missing defaults leave new forms
  blank and show a notice in Settings. Failed saves retain the draft and the
  previous preference, without journal writes or backups.
- Edit account/category: the selectable technical code is bold; all Edit account
  fields and Edit category's name input fill the form width. Account date inputs
  leave only the calendar button's space at the right.
- Transaction edit/delete and read-only/opening details: the selectable
  transaction code has an explicit localized label, italic styling and a
  slightly smaller font. New transactions do not display a code.
- Delete budget: the budget name is bold and
  retains its technical-code tooltip. Accounting / Budgets definition headings
  and Report budget names are bold, including nested budgets and names that
  fall back to technical codes.
- Reports / Overview: Period and each currency summary rectangle fill the
  available report content width, respecting navigation and page padding.
  Custom date ranges, wrapped amount metrics, and bottom scroll clearance remain
  usable on narrow displays.
- Operations: exactly one clickable summary appears below each date, with net
  expenses and income separate per currency. Check commissions on purchases,
  receipts and transfers, reimbursements (including negative net expense),
  income-only days and principal-only days. Home and budget details have no
  daily blocks. Open multiple dates, expand nested expense/income categories,
  inspect inactive labels and long names, and scroll a large report at narrow
  and desktop widths; Close must stay accessible. Escape/Enter must close
  without writes or backups. Edit/delete/reload the journal and reopen a report
  to verify updated figures and date boundaries.
- Reports / Overview: month arrows and the localized month label remain visible
  for monthly periods, disappear for year-to-date/custom, and return when choosing
  a monthly period. Check year rollover, leap February, Current/Previous month
  presets, refreshed totals, retained custom drafts and the browsed month after
  reload, resizing, language changes and switching screens. Current month ends
  today; other browsed months cover the full month. Check both narrow/desktop widths.
- Balances: Reports / Overview ends with period-end balances with start and
  signed change for every period, including periods without income/expenses,
  month arrows and custom ranges. Operations shows today's signed per-currency
  totals. In the transaction form, check `now → after` for expenses and income
  with added/deducted commissions, transfers, exchanges and edits. The
  original transaction must not be counted twice. Check the highlighted
  negative asset result and the current-only value for invalid drafts, at 390px
  and desktop widths.
- Shared defaults: publish account and commission branches/default separately,
  synchronize the entire `textmoney-settings/` directory, and test offline
  restart on another device. Check explicit account clearing, folder isolation,
  journal/settings arriving in either order, unavailable references, local draft
  seeds without automatic publication, retained Settings/transaction drafts,
  stale-save review (Cancel/Escape and Continue/Enter), conflict resolution,
  permission failures and incomplete/corrupt history without disabling the journal.
  Physical Android SAF and actual sync clients require device testing; host tests
  and APK compilation are not proof of provider durability or sync completion.
- Category trees in Accounting, report breakdowns and budget pickers use compact,
  borderless rows. Top-level rows start at the content edge; nested levels
  add 16 logical pixels, without extra leaf indentation. Expandable rows show
  an arrow before the title; leaves show only their title, with no arrow space.
  A tree-local list-tile theme narrows the arrow/title gap without changing
  other expansion tiles or the native arrow's behavior.
  Arrows use the same 16-pixel box and 8-pixel label gap as category icons;
  check matching horizontal centers and label starts for siblings at each depth.
  Accounting categories and Overview category breakdowns use the same 40-pixel
  row minimum for parents and leaves, with no extra header padding. Measure
  collapsed headers and visible children with/without icons at narrow and
  desktop widths; larger text and inactive labels must not be clipped.
  Check expanded/collapsed branches, inactive labels, long names,
  edit/delete buttons, picker search/selection and retained expansion state.
- Reports / Budgets transaction details reuse the Operations date headings and
  compact rows, newest date/time first, but remain read-only. Check payee/narration
  search, currency filtering, empty matches and unchanged budget totals.
  Expanded budget details use a larger 40-pixel indent so direct-only figures
  begin to the right of the parent title; other trees retain their 16-pixel indent.

## Adaptive main editors

With a disposable journal, open new/edit transactions, accounts, categories and
budgets at phone and desktop widths:

- Through 599 logical pixels the editor fills the available safe area; at 600
  and wider it is a centered, bounded dialog. Resize an open editor across this
  boundary in both directions. Keep partially entered amounts, descriptions,
  dates/times, selections and expanded advanced fields; the draft must not reset.
- In a maximized or full-screen desktop window, and again at about 640 pixels
  wide, open each editor, Add multiple, opening balance and Create category from
  a form. Every field, the Beancount text and Other suggestions reach the same
  right edge; an open category menu is as wide as its field.
- On a physical Android device, show numeric and text keyboards. Scroll to the
  last field, expand transfer/fee controls and verify the focused input remains
  reachable. The title and Cancel/Save actions must remain accessible above the
  keyboard, including in landscape and with larger system text.
- In a compact mobile editor, open a short and a long category menu. Its top
  should sit about one fifth down the usable screen, not at the status bar.
  Repeat with the keyboard visible; the menu should fit above it and long lists
  should scroll without selecting a row until tapped.
- Open Create category, icon and date/time pickers over an editor. They remain
  popups, as do budget editors opened from the budget-history dialog. Close the
  child with its action, Back or desktop Escape; the parent draft must survive.
  Resize while the child is open and repeat. Back must dismiss the child/editor
  before navigating the underlying screen.
- Delete confirmations remain small popups. Invalid or stale saves retain the
  editor and draft. A save in progress must not be submitted twice or cancelled
  through the action buttons/desktop shortcuts.

Session/protocol tests cover the width boundary on Android and desktop, live
resize with nested drafts, unchanged confirmations and the existing validation,
conflict, save and keyboard paths. They cannot establish actual soft-keyboard
geometry or physical-device focus behavior.

## Desktop popup keyboard shortcuts

Escape must behave like the active popup's **Cancel** (or **Keep editing**)
button, without saving. Enter must invoke the primary action through the same
validation and save handler as clicking it; a single-action popup uses Close/Keep
editing. Multiline inputs use Shift+Enter for newlines. Automated tests cover
real Flet keyboard/click events, valid/invalid and stale drafts, nested popups,
disabled actions/inputs, repeat protection, native pickers and callback failures.
Mobile shortcuts remain unchanged.

With a disposable journal on a desktop:

1. Open new/edit/delete transaction, account, category and budget popups. Focus
   an input and each action button, then use Escape and compare with **Cancel**;
   no journal write or backup should be created.
   For accounts/categories with history (including opening balances) or categories
   with children, Delete must explain why it is blocked, not open Edit implicitly.
   The explicit Edit action (or Enter) opens the editor. Check both Cancel and
   Escape on the explanation; unused items must retain their deletion confirmation.
2. From a transaction, open **Create category**, or trigger a conflict. Escape
   closes only that popup and keeps the transaction draft intact. After it
   closes, another Escape cancels the parent form.
3. Open calendar/clock pickers, dropdown menus, month selection and searchable
   budget trees. Escape must close only the active picker/menu, not its parent.
   After closing a category/account dropdown with Escape, by selecting an option
   (mouse or keyboard), or by clicking outside, another Escape must cancel the
   popup normally. Repeat inside a nested popup and preserve the parent draft.
   In **Categories > Edit category**, use the mouse to open the date picker,
   icon picker and icon-removal confirmation. Close each child with Escape or its
   Cancel/action button, then verify Escape still cancels the category editor.
   Keep an unsaved name throughout; keyboard-only opening does not reproduce
   the mouse-induced focus loss.
4. Enter must save valid new/edit transaction, account, category and budget
   forms exactly once. Invalid amounts, names, dates, times, selections and
   stale sources must follow click validation and preserve unsaved input.
   Check Enter in nested date/time inputs, keypad Enter, and multiline
   descriptions; Shift+Enter must add a newline without saving. In the Beancount text of a
   transaction (**Show Beancount features** on) Enter must add a newline, Ctrl+Enter
   (Cmd+Enter on macOS) must save exactly once without leaving a stray blank line, and Escape
   must cancel.
5. Test Enter in delete/cleanup/recovery confirmations and single-action notices.
   A disabled or hidden confirm action must never run. Check report month
   selection with invalid/valid years and searchable-tree keyboard selection.
6. Focus action buttons and dropdowns: Enter must activate the focused control,
   not also submit its parent. A nested popup's Enter must never save a parent.
7. While a save/cleanup disables **Cancel**, Escape must also remain disabled;
   repeated Enter must not submit again while an operation is pending.
   Check Linux and Windows keyboard behavior; headless tests do not certify
   native input delivery.

Run the real Flutter dropdown and nested-dialog regressions with
`uv run inv test-popup-keyboard` (Flutter SDK on `PATH`, or pass
`--flutter=/path/to/flutter`). These tests exercise actual focus and shortcut
delivery, unlike Python tests that dispatch a serialized key event directly.
They cover Escape dismissal, pointer/keyboard selection, outside clicks, and
mouse-opened date/icon dialogs closed with Escape, Cancel or Save.
`uv run inv check` remains the Python/protocol suite and does not require Flutter.

## Side menu keyboard focus

The real-window tests cannot press keys, so check by hand on a desktop:

- Open Budgets with the mouse, then press the arrow keys: nothing in the side
  menu is highlighted.
- Press Tab: a ring shows on the focused item, starting with the first press.
- Click another item: the ring goes, and only the opened screen is marked.
- Repeat in a narrow window, where the menu is the bottom bar.

## Add subcategory

`ui_tests/test_add_subcategory.py` and the unit tests cover both layouts; the
tester cannot press keys or show a keyboard. Check on a phone:

- **Add subcategory** opens the keyboard at once, and the name stays visible above it.
- Done saves; a quick double tap on Done adds one category.
- After a refused name, the form is still there with its text.
- Back closes the keyboard, then the form, and saves nothing.

On desktop:

- Enter saves once and Escape cancels.
- In a window about 390 px wide, a long name three levels deep is still readable
  beside its four icons.

## Existing-category migration

Focused synthetic tests cover Expenses/Income, LF/CRLF, whole-subtree typed
references and quoted budgets, unchanged unrelated strings/comments, official
Beancount validation, unchanged accounting totals, exact verified backups,
same-directory replacement, stale/tampered reviews, collisions, external
changes, backup/staging failures and Android capability rejection. UI tests
exercise localized warnings, explicit acknowledgement, retained drafts,
display-name-only edits and migrated shared fee settings, including errors
after the journal is already committed.

With a disposable desktop journal, also check:

1. Ordinary Edit changes only display name/visibility. Advanced starts collapsed;
   moving/renaming requires a separate target form, review and acknowledgement.
2. The parent dropdown shows names, smaller full codes and indentation, excluding
   the source subtree. Check same-root selection and invalid/occupied codes.
3. Review shows exact old/new paths and counts. Enter cannot commit before
   acknowledgement. Escape closes only review, retaining the target draft;
   another Escape returns to the original display-name draft without writes.
4. Pause synchronization and stop other writers. Confirm once; verify the exact
   pre-migration backup, migrated history/budgets/commissions, unchanged balances
   and preserved category names/active flags. Reopen/restart and inspect defaults.
5. Change the journal externally after review: refuse the save and preserve
   drafts. Exercise permission/disk-space failures on disposable files only.
6. Android shows the unavailable explanation and disabled migration action.
   Ordinary display-name edits remain supported. Native Windows sharing rules,
   filesystem/provider atomicity and crash/power-loss behavior require separate
   platform tests; Linux/browser tests do not certify them.

## AppImage native GTK theme

The Linux Bash hook tests execute the generated hook with controlled GNOME
settings, including custom themes with `color-scheme=default`, Adwaita, dark themes,
explicit variants, both environment overrides, unavailable/failing `gsettings`,
missing color-scheme support, and non-GNOME sessions. They check host data paths
and preserved bundled module setup. Packaging tests check that the replacement
happens after linuxdeploy and before appimagetool; unknown upstream hook layouts
are rejected. Hook execution tests skip on Windows or when Bash is unavailable.

Run `uv run inv build-linux-appimage`, `uv run inv validate-linux-appimage` and
`uv run inv smoke-linux-appimage` to check the actual package. Validation extracts
the artifact and checks its maintained GTK policy; the Xvfb smoke test only
checks startup, not visual theme correctness.

For the GTK integration fix, additional Linux/Xvfb probes loaded the actual
extracted AppImage's GTK library and compared its resolved CSS and headerbar
foreground with host GTK. All 12 scenarios matched: real GNOME settings,
custom-theme/default, Adwaita/default, a custom theme's dark variant, a dark theme
name, both overrides, no `gsettings`, a missing theme, and custom themes in data-home,
legacy-home and data-directory locations. The custom theme probes exercised CSS
imports and checked a distinctive resolved widget color, not just `GTK_THEME`.
The custom theme's CSS differed from Adwaita and its own dark variant; missing
themes loaded the built-in Adwaita CSS. These are local runtime results, not a
cross-distribution visual certification.

Before release, compare the native title bar in `uv run inv run` and the rebuilt
AppImage on the same real desktop:

1. With no theme environment overrides, check GNOME using an installed custom
   GTK3 theme and `color-scheme=default`, then Adwaita.
2. Check a dark GTK theme and `prefer-dark`, restarting both launches after each
   settings change. Do not equate `default` with a forced light theme.
3. Set `APPIMAGE_GTK_THEME` and `GTK_THEME` independently, then together with
   different installed themes. The AppImage-specific override must win.
4. On a non-GNOME desktop or a system without `gsettings`, check native GTK
   configuration and safe fallback. Request a nonexistent theme and verify the
   app still launches with standard GTK styling.
5. Confirm the application still uses native window decorations, its Material
   controls are unchanged, and no manual override is needed for system themes.

Real-desktop visual comparison remains manual; an environment dump, successful
compilation or process surviving Xvfb is not sufficient proof by itself.

## Category budget regression checklist

The [budget guide](budgets.md#verification) describes automated parity and failure
coverage. `uv run inv check` includes exact comparisons with pinned Fava for
daily allocation, partial periods, historical definitions, all supported
intervals, hierarchy, currencies and Decimal/display precision. UI/storage
regressions cover management, reports, defaults and retained conflict drafts.

With a disposable synthetic journal, check:

1. **Accounting → Budgets** has **+ Create budget**, pencil and trash actions.
   A new monthly definition defaults to the first of the current month; a manually
   chosen date and an existing definition's date are preserved.
2. **Reports → Budgets** shows the selected calendar month, only explicitly
   budgeted categories and explicit zero budgets, with no automatic parent rows.
   Check friendly names, quick edit/delete, contributing transactions and the
   **Excluding subcategories** figures.
3. Use month navigation/picker, searchable category/account trees, currency
   selection, **Only overspent**, removable chips and reset. The account-filter
   warning must remain visible; currency filtering must not convert amounts.
4. Change/discontinue a budget from a date and recheck earlier/later months and
   each currency independently. Edit/delete historical definitions deliberately;
   verify recalculation and the backup, not automatic rollover.
5. Change the journal externally while a budget form is open. Saving must refuse
   the stale form and retain all input. Reopen after review; never silently rebase.
6. Check tabs, dialogs, scrolling and navigation at 320, 390 and 1366 pixels,
   in maintained languages and both themes. Native Android SAF and full
   interactive Windows budgeting still need their own platform runs.
7. In **Accounting → Budgets**, use **View in reports** on a past, future and
   explicit-zero definition, including a nested category with a budgeted parent.
   Check **Reports → Budgets** opens at its start month and currency, clears
   hiding filters, expands parents, scrolls to the category and highlights it.
   Repeat for another definition and then the same one; only the chosen row is
   highlighted. Changing the month/filters clears the highlight. A delayed layout
   event after navigating elsewhere must not scroll the new screen.

## Transaction list density

Home recent activity and the Transactions screen group transactions under one
localized accounting-date heading per day, newest first. Dates are not repeated
inside rows. Home still shows only the five most recent transactions, even if
that cuts through a date group. Date headings are centered above their list and
use 14px text. The 1970-01-01 group uses a muted, localized "Initial" placeholder;
other dates retain their normal labels. This is display-only: journal dates and
edit-form dates are unchanged. Check same-day ordering and language changes.
Both lists share compact rows: a 14px single-line summary above 10px account movement,
13px amount, 1px line spacing, and 2px top/bottom padding. Split-posting summaries
remain 14px when there is no account movement. Action icons are 20px; their default touch targets
are unchanged. Check both lists at phone and desktop widths, including long
account/category names, large amounts, blank descriptions, split postings and
exchange fees. Amounts must remain readable; descriptions may use an ellipsis.
Only the dedicated Transactions list in the expanded layout (window width at
least 1024px) has thin, theme-aware bottom separators spanning the details, amount
and action buttons. Home recent activity never has separators, even on desktop.
Narrower layouts have no separators. Resize across 1023/1024px in both directions
and switch between Home and Transactions; date headings must never be underlined.
Check light and dark themes.
Home and the dedicated Transactions view reserve 96px of scrollable space after
their content for the floating Add button, on wide touch screens only (desktop has its
button in the header). With a long list, scroll fully to the bottom and check that the final amount and Edit/Delete
actions sit above the button and remain clickable. Recheck Home after navigation,
resizing and label refreshes; the clearance must not disappear or accumulate.
Empty lists still show their
normal message. Cross-currency transfers show the received amount beside the
title and a minus-prefixed, secondary-colored debit beside the account movement,
right-aligned with the received amount. Below 576px, the debit moves to its own
right-aligned line. Optional exchange fees appear below the movement/debit.
Same-currency transfers and ordinary transaction rows keep their existing amount
layout; blank descriptions do not add an empty summary.

## Reports scrolling clearance

Reports → Overview also reserves 96px of scrollable space after the category breakdowns,
matching Transactions. With a long report, scroll fully to the bottom on a wide
touch screen and confirm the last category and amount sit above the
floating Add button. Recheck after changing the period and navigating away and
back; empty reports retain their normal message. Recheck the separate Budgets
tab with a long list and its own expanded transaction details.

## Accounting and Settings scrolling clearance

Accounting reserves 96px of scrollable space after each of Accounts, Categories
and Budgets. Settings reserves the same space on wide touch screens,
where the floating Add button is present, including with diagnostics expanded.
Phones and desktop windows have no floating button and need no extra clearance. Check the final
controls at maximum scroll, then resize across 599/600px and navigate between
screens; padding must update without accumulating or resetting the selected tab.

## Adaptive Settings navigation

At compact widths (up to 599px), verify the bottom bar has Home, Transactions,
Accounting and Reports only. The top-right gear opens Settings; its back arrow
returns to the previous screen, preserving in-memory form/filter state. Settings
hides the bottom bar and transaction action on compact screens. At 600px and
wider, Settings remains in the left rail and the header gear/back arrow is hidden.
Resize while Settings is open in both directions and check selection, return
navigation and localized tooltips without reloading the journal.

## Transaction and device checklist

Use a separate synthetic folder or a disposable copy, never the only copy of
financial data. These are checks to perform, not claims of completed device tests.

1. Set journal display currencies under **Settings → Home**; restart and
   confirm persistence. Create an account with another currency and check that
   it is appended without losing existing choices or converting balances.
2. Keep **Settings → Beancount → Show Beancount features** off at first: there is
   no **View journal file**, and no codes outside the forms. Turn it on, restart,
   and confirm **View journal file** and the codes remain while it is on; a
   second device on the same folder shows the switch on after its next poll.
   The transaction editor has **Form | Beancount** only while it is on (an editor already open
   keeps what it had): switch to Beancount and back without a change, edit the text and
   save, check that only that transaction changed in **View journal file**, and that Cancel
   writes nothing. From **Details** of a read-only transaction, **Edit as Beancount** opens the text
   editor with **Form** disabled.
   Turning it off while that device shows the viewer returns it to Settings.
   Open and refresh
   synthetic readable, unloadable, missing, empty, invalid-UTF-8 and Android
   recovery states. Select and copy an excerpt in both themes and confirm line
   numbers are excluded. Replace the journal externally and verify Refresh shows
   the new snapshot without poll-driven movement; switch folders and confirm the
   previous source disappears. Open a large synthetic journal and reach its last
   line through the explicit loading control without an initial full render.
   Verify keyboard navigation on Linux and Windows, tap feedback and Android
   Back to Settings on a narrow SAF layout.
3. Create and rename accounts/categories. Check declaration/opening effective
   dates and guarded deletion/deactivation. Lower an opening balance enough to
   make historical asset balances negative: a valid save must remain allowed
   with a warning, not an insufficient-funds rejection.
4. Edit a supported hand-written transaction with no ID. Check amounts,
   dates/times, comments, tags, native links, unrelated metadata and the previous
   backup. Confirm new entries use `name`/`time`, not legacy generated metadata.
5. Cancel a delete, then confirm one. It must physically remove the selected
   transaction, not add a reversal. Split/unrecognized and `@` transactions must
   remain read-only while their postings are available for inspection.
6. Add a transaction with a blank payee, then one with a payee under Advanced.
   Edit its amount while Advanced is collapsed; the payee must remain.
   Exercise multiline descriptions, quotes and backslashes; failure/conflict
   must retain all draft fields.
7. Try System, `Europe/Kyiv` and `UTC` default clock settings and restart.
   Existing journal times and bytes must not change. Manually entered DST-gap
   and overlap wall times must be accepted without selecting an offset.
8. Exercise manual date/time entry and calendar/clock pickers in all languages,
   near midnight and after phone timezone changes. A selected date must not
   shift through device-timezone transport. Expand **Advanced** in new and edited
   transactions at phone and desktop widths: the floating time label must have
   clear space below the payee field, whether the payee is blank or filled.
   Switch expense/income/transfer and verify the spacing and unsaved input remain.
9. Recheck language/theme persistence, rotation and compact/wide navigation.
   On Android, exercise retained grants, permission failures and the
   [interrupted-save checklist](android-storage-validation.md#limits-and-verification).
   On Windows, perform actual folder selection and CRUD; CI installer/startup
   smoke is not a substitute for this interactive workflow.

## New accounting engine checklist

Use a copy of a journal.

1. After an update, **Settings → Beancount → Open journals with the new engine** (visible
   with **Show Beancount features** on or off) is on without touching it, also where it was
   turned off before. Balances, budgets and the latest transactions stay the same as before the
   update, and the journal file is not changed.
2. Add, edit and delete an expense.
3. Turn the switch off and restart: it is still off. Turn it on and restart. Compare the time
   to open a large synthetic journal (`uv run inv perf-journal`) with the switch on and off.
4. Break one line of the copy. The journal stays closed and the message names the
   line. Turn the switch off: the same line is named. Add a line holding only `*` to another
   copy: with the switch on, the refused view names the switch under **Reload data** and
   **Open another journal**, in the app's language, and the text does not react to taps. Turn
   the switch off: the journal opens. Restart: it still opens.
5. On a copy of a hand-written journal with a heading on the first line, a date such as
   `2026-1-2` and `\q` in a description, and a last line of only spaces with no line break
   after it, with the switch on (the default): the same balances and
   text, and the file is unchanged. Change a transaction's flag to `P`, or an amount to
   `2.`: the message names the line and says what is wrong.
6. On a copy of a synthetic journal with an expense whose account line has no amount, one
   whose category line has no amount, a line with a number but no currency and an exchange
   written `-10.00 USD @ EUR`, with the switch on: the journal opens, and Home balances, the
   transactions list, a category report and a budget show the worked-out amounts (`bean-query`
   or Fava on the desktop copy agree). The file is unchanged. Add an expense and edit another
   transaction: the left-out lines stay left out. Change only the description of one left-out
   expense: its amounts are now written and `uv run bean-check` on the copy passes. Give one
   transaction a second line without an amount: the journal stays closed and the message names
   that transaction's line. Turn the switch off: the journal is refused with the established
   reader's own message.
7. On a copy of a synthetic journal with a closed account with a zero balance, a closed account
   with money left, a closed expense category and a closed income category, each used before its
   closing day, with the switch on: the journal opens, the file is unchanged, and Home leaves out
   the zero-balance account and shows the other with "Closed <date>". Accounts and Categories show
   all four as closed, and a category report for an earlier month shows the closed categories
   with the label. New expense, income and transfer forms and the default account and fee category
   settings do not offer them. Open an old expense that uses a closed account: it is still
   selected and its description can be changed. Set its date to the day after the closing day: the
   message explains it and the file is unchanged. Add an expense and edit another transaction:
   every `close` line is unchanged. On a copy, add a transaction after a closing day by hand, or
   `close Equity:Opening-Balances`: the journal stays closed and the message names the line. On a
   phone, the "Closed <date>" captions wrap at 360 dp in Ukrainian and Russian.
8. On a copy of a synthetic journal, with the switch on, choose **Check balance** on an account
   (on a phone, tap the row and choose it from the menu). Today is preselected, with the note about
   entries added later. Type TextMoney's balance: **Matches**; **Save check** adds one `balance`
   line dated tomorrow and `uv run bean-check` on the copy passes. Type another amount: the
   difference, **Save check** disabled and **Show transactions** opening the account up to that
   day; nothing is written. For a credit card, **Actual debt** writes a negative number. Edit an
   older expense so that a check fails: the status names it, and the row and the warning line
   show it on every screen; change it back and they go. In the dialog **Change** one earlier check
   and **Delete** another: only those lines change. Change a check's amount by hand in the desktop
   copy: the app reloads and shows the failure. Add a check before the account opens: the journal
   stays closed at that line. Turn the switch off: the journal is refused and there is no
   **Check balance**. On a phone at 360 dp in Ukrainian and Russian, the captions, the warning line
   and the dialog rows wrap; the ripple stays inside the row's icon buttons and the menu entry;
   scrolling the list does not trigger a button; Back closes the date picker, then the dialog.

9. On a copy of a synthetic journal, with the switch on, open Cash on 1 Jan with
   `pad Assets:Cash Equity:Opening-Balances`, add a few expenses and a
   `balance Assets:Cash 100.00 EUR` on 10 Jan; add a second account with a negative padding and
   a category as a pad source. The journal opens, and Home and Accounts show the balances `bean-check`
   shows. Cash's Operations shows **Filled in for a balance check**, **Opening balance → Cash**,
   **Calculated** and the amount without a sign. On a phone, tapping the row ripples inside it and
   opens a menu with only **Details**; scrolling across it opens nothing. On the desktop (wide and
   narrow) there is only the info button. **Details** names the right `pad` line, account, amount,
   date and `balance` line, and Escape or Enter close it. Edit an expense dated before 10 Jan: it
   saves, the padding changes, and the file differs only in that expense. Set Cash's opening
   balance to exactly what makes the check hold: the save is refused with a message naming the
   `pad` line, and the file is unchanged. On a copy, add a second `pad` before the first check by
   hand: the journal stays closed and the refused view marks the first `pad` line. Turn the switch
   off: the journal is refused as before.

10. On a copy of a synthetic journal, with the switch on, declare `Equity:Retained` (with a
    `name`), `Equity:Transfers EUR` and `Equity:Opening-Balances EUR`; add a deposit from
    `Equity:Transfers` into Cash, a closing entry from `Income:Salary` to `Equity:Retained`, a
    `pad` from `Equity:Transfers` and a `close Equity:Retained`. The journal opens, and Home and
    Accounts show the balances `bean-check` and Fava show. Operations and Cash's history show
    **Transfers → Cash** without a sign. **Details** names both sides; the pencil shows only
    **Details** and there is no delete. Reports for the closing entry's month show income reduced
    by it, as Fava does, and a budget on that category agrees. Add an expense and edit another:
    `git diff --no-index` against the copy shows only those entries. Create a USD account with an
    opening balance, and add a USD balance adjustment: the form says "This account or category does
    not take this currency." and the file is unchanged. Add a USD posting on `Equity:Transfers` by
    hand, then a transaction after the `close`: the journal stays closed and the message names the
    line. Turn the switch off: the journal is refused as before. On a phone, the equity rows ripple
    inside the row when tapped, the menu offers only **Details**, scrolling across a row opens
    nothing, route names wrap at 360 dp in Ukrainian and Russian, and Back closes **Details**.

## Refused journal checklist

Use a disposable synthetic journal of more than 1,000 lines whose fault, such as
`2026-02-30 open Assets:Test EUR`, is near the end. Check the desktop window and a
phone-sized layout, in light and dark.

1. Start with it: the view opens at the faulty line, with the reason under it, on
   every screen except Settings. There are no figures, add button or header buttons.
2. **Show earlier lines** and **Show more lines** respond visibly.
3. Correct the file and **Reload data**: everything returns on the same screen,
   including notification import on Android.
4. Break it again while the app is open: the view appears by itself. An open form
   keeps its input and cannot save.
5. Change to another folder and back; restart the app.
6. With **Open journals with the new engine** on (the default), use a synthetic journal with two
   indented comments left after a blank line and after an `option` line. The
   **TextMoney can repair this** card appears and says 2 lines. **Repair…** lists
   both lines as they are and as they will be. Cancel leaves the file unchanged.
   Repair opens the journal with its balances, a new backup exists, and
   `uv run bean-check` on a desktop copy passes. Repeat with a second, unrelated
   fault (such as a `close` of an account that was never opened): it stays
   read-only at that fault, with the repaired comments written. Check phone
   width, light and dark, and tap feedback on the card button and both dialog
   buttons.

## Other currency codes, small fractions, later dates, queries and options (#143)

With **Open journals with the new engine** on (the default), use a synthetic journal with `option "render_commas"
"TRUE"`, a `query`, an account in `VT` with an exchange from EUR, an account with `0.00012345 BTC`,
a `1.500 EUR` income and two transactions dated next week and next month:

1. It opens. Home shows the BTC balance with all its decimals and today's EUR balance without the
   later transactions. A long code such as `VANGUARD` fits rows, currency cards and menus on a
   narrow phone.
2. The Home recent list and Transactions show `Upcoming · <date>` headings above the later rows,
   and ordinary headings for today and earlier.
3. Tap a later row, a BTC row and the `1.500` row: tap feedback inside the row, **Details** opens,
   there is no editor, and scrolling over the rows opens nothing.
4. Record an expense in `VT` from the account's currency menu, edit it, and save.
5. **Journal display currencies**: `EUR VT` saves and `EUR.` shows the new message. In the
   journal file the options and the `query` are unchanged.
6. Reports for next month count the later transactions; category percentages show two decimals.
7. Add `option "name_assets" "Actifs"` on a desktop copy: the refused screen names the line and the
   option. Remove it and reload.
8. Turn the switch off: the journal is refused with the established reader's message.

## Opening existing journals checklist

The real window covers the desktop flows apart from the system's file and folder
dialogs; the Android picker, grants and the native bridge have no automated run.
Use synthetic journals on an Android phone, in release and Dev builds:

1. Update over an installed version: the same journal opens, waiting notifications
   are not marked as belonging to another journal, and shared rules are unchanged.
2. Open a folder with a `books.beancount` made on a computer: the question, open,
   add a transaction, check the file and `backups/books-…`. Restart.
3. A folder with two journals, one with a Cyrillic name and one `.bean`: choose each
   in turn, save in each, and check that import history is separate.
4. Rename the folder in Android's Files app, then in another file manager; start the
   app and **Find it**. Waiting notifications still open for review.
5. Rename the file and **Find it**. Take out an SD card holding a journal; **Try
   again** after putting it back.
6. Kill the app during a save of `books.beancount`: the full review appears.
7. Tap feedback stays inside every row and button of the journal popups, and Back
   closes each popup without opening anything.

On Windows check the file dialog's filter, a path with spaces and Cyrillic letters
and a journal open in an editor; on Linux the file dialog (needs Zenity) and the
AppImage.

## Journals of several files

Unit tests and `ui_tests/test_multi_file_journal.py` cover desktop.
`ui_tests/android_app/test_multi_file_journal.py` covers Android folder access on an
emulator: opening with a subfolder and an include pattern (1), saving an expense and a
refund to a file in the subfolder (2, 3), changes made outside the app (4), a deleted
file (5) and a `../` include (6).
`ui_tests/android_app/test_multi_file_notification.py` imports a notification, saves it to a
file other than the main one and undoes it (8). The notification is the Messages app's, for a
synthetic SMS sent to the emulator. On the Android 15 emulator the app gets "Sensitive
notification content hidden" instead of the SMS's text, so the test allows reading it over adb;
check SMS notifications on a phone. Speed and battery (7) have no automated run, and neither
does the native file picker on the desktop. Windows has no interactive run. Use synthetic
journals only.

Phone, for 7, and for the rest to catch vendor differences:

1. Copy a journal with a subfolder and an include pattern into a folder. Open it:
   only the main file asks for the first review.
2. Add an expense to a file in the subfolder. Check that file and its `backups`
   folder, and that the other files are unchanged.
3. Add a refund for an expense in another file. Close and open the app: no
   recovery review.
4. Change an included file with another app: the notice appears within a few
   seconds.
5. Delete an included file: no balances, and the message names it.
6. Use `../` in an include: refused, naming the file.
7. Time opening and saving with about 30 files, and watch the battery use of
   polling.
8. Save an imported notification to a file other than the main one, then undo it.
   Only that file changes.

Windows: an include written with `\` and with `/`, a file on another drive, and
a file held open by another program.

## Sequential-file workflow regression checklist

Use only a disposable synthetic journal:

1. Create accounts/categories; confirm `name` labels and local `time` metadata,
   no new `id`/`timestamp`/`textmoney-kind` fields, and no `.textmoney-sync/`.
2. Add a hand-written supported transaction without an ID. Edit/delete it from
   the UI, checking unrelated comments, tags and metadata remain unchanged.
3. Open a transaction form, change the file externally, then save. Saving must
   refuse the stale baseline and retain every field; reload must not silently
   turn that form into an edit of a different transaction.
4. Review a valid external edit and the read-only diff. Try malformed syntax
   and a valid but unsupported directive; check line/reason diagnostics and
   that stale balances are not presented as current.
5. Add a recognizable conflicted-copy filename, then damaged legacy evidence.
   The filename notice must be nonblocking; legacy evidence must not gate saves.
   Neither sibling nor evidence contents should be read or mutated.
6. Link a partial reimbursement; inspect native shared links on both entries.
   Recheck period totals, transfer fees, FX and loan repayments.
7. Change the default timezone. Saved transaction times must remain unchanged;
   only the default clock for new entries changes. Check native date pickers
   on Android for timezone-induced date shifts.
8. Restart after changing the default fee category. Verify the shared setting
   survives and reaches another device without adding journal metadata. For both expenses and income, save
   amount 100 with fee 5 in Added and Deducted modes, checking the
   [expected postings](journal-format.md#purchase-and-income-commissions).
   Purchases and income must allow a custom fee category and use the shared default
   (Bank-Fees initially, before publication; unavailable defaults leave no selection). Also choose the purchase category itself for its
   fee, verifying posting roles remain distinct. No fee-currency picker should appear. Reopen, change
   accounts/currency and fee, disable the fee, then delete; inspect native
   postings, annotations, period totals and category budgets. Switch modes and
   special receipts to check draft restoration and absence of hidden fees.
   Trigger invalid amounts, an external conflict and a backup failure; every
   unsaved field must remain available.
   In Settings, uncheck All expense categories and select multiple commission
   branches. Verify inherited child checkboxes, parent-first indentation in all
   fee/default selectors, a separate default inside the selected branches and
   exclusion of similarly prefixed sibling names. Save/restart without changing
   journal contents; create a new descendant and confirm it is included. Exclude a
   saved transaction's fee category and verify it remains editable. A preference
   write failure must preserve both previous saved settings and unsaved branch
   selections; an external reload must not silently rebase the Settings draft.
9. On Android, exercise interrupted-save review, retained provider grants and
   permission failures. Confirm backup/read-back failures still block unsafe
   retries. This requires physical-device testing, not just an APK build.

Before a two-device test, verify that each external client provides a
[fully accessible local copy](synchronization.md#local-folders-and-sync-clients):
disconnect the network and confirm folder access, journal reads/writes, backups
and Android recovery operations using disposable data. A cloud-only picker entry
or an app's offline document cache is not sufficient.

The two-device operating rule remains manual: wait for the external sync tool
before editing elsewhere. Unit tests cannot certify that tool's completion.