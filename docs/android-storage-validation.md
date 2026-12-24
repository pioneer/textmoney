# Android storage validation - Stage 1 history

This report preserves the original experiment and its device-test findings.
Old package IDs, synthetic filenames, build numbers and checksums below describe
those historical builds, not the current release. Module/task references and
links use current diagnostic names. The explicitly labelled
[current recovery section](#current-android-save-recovery) is maintained separately
from the Stage 1 history. For current behavior use [Data safety](data-safety.md),
[Testing](testing.md) and [version metadata](development.md#version-metadata).
Download binaries from [GitHub Releases](https://github.com/pioneer/textmoney/releases/latest).

**Verdict: PASS (user-confirmed physical-device testing, 2026-10-18).**
At the start of Stage 2 the user confirmed that the Android Storage PoC
successfully passed on a physical phone, including build 2's conflict feedback
and preservation of unsaved input. Folder selection, direct read/write, same-folder
backups, access after app restart, external-change detection and conflicting
overwrite protection are user-confirmed. No device logs/model/Android version
were supplied, and this is not a claim of independent observation, reboot testing,
or compatibility with every document provider. The tested storage implementation
is preserved for Stage 2. At the start of Stage 3 the user reaffirmed both PoCs
passed. MVP 0.1 reuses this policy/bridge, extending only the filename allowlist
to a separate financial journal and backup prefix. The
[MVP report](mvp-0.1.md) also records a historical build; neither report is a
current download guide. Today's diagnostic filename is `storage-test.beancount`,
not the Stage 1 `poc-test.beancount`.

## Phase B: first phone feedback and build 2

- User feedback: "1-5 are good"; Write on a conflicting file neither overwrites
  it nor visibly reports the conflict. No Android logs/model/version supplied.
  This establishes reported physical-device success for steps 1-5, not an
  independently observed test or a specific reboot/provider compatibility claim.
- Two UI defects were reproduced with failing tests: no modal conflict
  notification, and Write returning silently if polling held the storage lock.
  The old result label also appeared below the editor, potentially off-screen.
  Without device logs, which issue caused the particular tap is not proven.
- Build 2 moves operation feedback immediately below the buttons, shows a modal
  conflict warning with a **Keep editing** action, and queues a user operation
  behind polling instead of discarding it. A conflict does not misreport folder
  permission failure. Dismissing the warning does not reload or discard the draft.
- At this stage the package ID `com.pioneer.financepoc` and preference key were
  retained between PoC builds.
- `uv run inv test` first reproduced both failures. After the fix, `uv sync`
  and `uv run inv format check` passed: **66 tests**, including the normal and
  polling-overlap conflict dialog/draft regression. Flet MCP verified
  `BasePage.show_dialog/pop_dialog`, `AlertDialog`, and `TextButton`.
- `uv run inv build-android` succeeded for build 2, followed by another
  successful `uv run inv check` (66 passed). `aapt dump badging` confirmed
  app label, version code 2 and unchanged package ID; `apksigner verify
  --print-certs` confirmed the same signing-certificate fingerprint as build 1.
  The build 2 APK checksum is below. Its phone retest subsequently passed
  (user-confirmed at the start of Stage 2).
- Phone retest of build 2: open **TextMoney**, Read, enter a draft, change the
  test file externally, then tap Write. Expect the
  modal warning, unchanged external file and retained draft. Dismiss with
  **Keep editing** and confirm the draft is still present.

## Implementation

- Storage PoC (`com.pioneer.financepoc`), from the requested template archive,
  without Git history. Original minimal folder/document icon.
- One imperative Flet screen: Select Folder, Read, editable synthetic draft,
  Write, Backup, access/results, last-read SHA-256 and external-change status.
- Only `poc-test.beancount` and unique `backups/poc-test-<UUID>.beancount` files
  are written. No parser, finance application, sync integration, or real data.
- Shared [StorageSession](../src/app/storage.py) owns the hash baseline,
  draft, backup-before-modify policy and five-second polling decisions.
  [DesktopFolder](../src/app/infrastructure/desktop_storage.py) uses Python
  filesystem operations off the UI event loop; the
  [Android adapter](../src/app/infrastructure/android_storage.py) uses SAF only.
- Read is explicit, establishes a baseline (including a missing file), and
  replaces the draft. Write/Backup require that baseline. Conflicts leave both
  external content and unsaved draft intact. Restart remembers the folder,
  not the draft or hash; Read is required again.
- Backups are read-back verified before writing. A second hash check follows
  backup creation; writes are also read-back verified. Backup failure stops the
  write. Failed/uncertain writes require another Read and identify the backup.
  No automatic rollback is attempted, since it could overwrite an external edit.

## APIs actually used and why a bridge is needed

Scoped Storage does not make arbitrary shared directories ordinary writable
Python paths. A `content://` URI is a provider capability, **not** a filesystem
path. The standard Flet `FilePicker.get_directory_path()` exposes no persistent
URI-grant inspection or tree document read/write/backup API. It is used only on
desktop; Android does not use path guessing, broad storage permissions, or an
internal working copy.

The [local extension](../extensions/finance-saf) is a small Python/Dart Flet
Service, not a new Kotlin/Java plugin. It delegates native work to pinned existing
Flutter packages:

| Layer | Used APIs |
| --- | --- |
| Flet 1.0.1 | Imperative controls/events, `FilePicker.get_directory_path` (desktop), `SharedPreferences.get/set`, `Page.run_task`, mount/unmount lifecycle, `Service`/`_invoke_method`, `FletExtension.createService` |
| `saf_util` 3.1.1 | `pickDirectory(writePermission: true, persistablePermission: true)`, `hasPersistedPermission(checkRead: true, checkWrite: true)`, `child`, `mkdirp` |
| `saf_stream` 3.1.0 | `readFileBytes`, `writeFileBytes`, `writeFileUriBytes`, with append disabled |
| Android, through these libraries | `ACTION_OPEN_DOCUMENT_TREE`, read/write/persistable URI flags, `takePersistableUriPermission`, `persistedUriPermissions`, `DocumentFile` and `ContentResolver` input/output streams |

The remembered URI is held in Flet SharedPreferences, separately from the OS
grant. Each operation checks the persisted read+write grant; actual provider I/O
can still fail. Native provider errors are surfaced without raw URI/file-data
messages. Application diagnostics record operations, error categories and
conflicts, never file contents.

Flet MCP was queried through a real stdio client (`verify-flet`), not merely
consulted indirectly. Pinned Flet source, native SAF library source and Android
documentation were also inspected. Flet's protected invocation hook is the
official service-extension pattern but needs compatibility review on upgrades.

## Phase A commands and results

Run from the project root. Final verification used Python 3.13.15; the APK
packager selected CPython 3.14.7 and Flutter 3.44.8.

| Command (host-specific SDK/Flutter paths omitted) | Result |
| --- | --- |
| `uv sync` | Successful, including local `finance-saf`; retained `uv.lock` |
| `uv run inv --help build-android` | Task exists, no task options |
| `uv run inv verify-flet` | MCP API and build-CLI queries succeeded |
| `uv run inv app-icon format check` | Generated icon; initial lint findings corrected |
| `uv run inv check` / `uv run inv format check` | Iterated through type/test fixes; final checks pass |
| `uv run inv icon-check check` | Icon valid; Ruff format/lint, Pyright, **65 tests passed**, including 19 storage tests |
| `uv run inv build-android` (attempt 1) | Failed: local dev-package path was relative to the wrong root; corrected |
| `uv run inv build-android` (attempt 2) | Failed: Flet shell pinned JNI 1.0.0 while current SharedPreferences bindings require 1.1 |
| `uv run inv build-android` (attempt 3) | **Succeeded** after persistent `tool.flet.flutter.pubspec.dependency_overrides.jni = "1.1.0"` |
| `adb devices -l` | No attached Android devices |
| `flutter devices --machine` | Linux desktop only; no functional Android emulator available |
| `aapt dump badging build/apk/*.apk` | Correct package/name/version; min API 24, target API 36 |
| `apksigner verify --print-certs build/apk/*.apk` | Signature valid; Android Debug certificate |
| `dart analyze build/flutter/lib` | No errors; one warning and four informational findings in generated Flet shell imports (exit 2), not bridge failures |
| `sha256sum build/apk/*.apk` | Digest below |

Read-only source/docs/tool discovery commands were also used. No emulator was
installed, no financial files were accessed, and nothing was committed/pushed.

## APK and installation (historical build 2)

This section records the APK used for the successful Storage PoC phone test.
The local output below is not retained as a downloadable artifact. Use
[published releases](https://github.com/pioneer/textmoney/releases/latest) for
current downloads/checksums; the [Stage 2 report](beancount-compatibility.md#stage-2-history)
records a different historical build.

- Historical local APK: produced in `build/apk/`, approximately
  134 MiB, debug-key signed, version 0.1.0 / build 2. This replaces the build 1
  output formerly named `finance-poc.apk`.
- Bundles ARM64, ARMv7 and x86_64; Android 7.0 / API 24 or newer.
- SHA-256: `e3a7377f311f6fc0aa81effff9469eec218323f169422d325f970a0d5b0d5778`.

Enable USB debugging on the phone, connect USB, and approve the computer:

```sh
adb devices -l
```

If `adb` is not on `PATH`, use `"$ANDROID_HOME/platform-tools/adb"` with
`ANDROID_HOME` set to your SDK directory. Open
**TextMoney** from the launcher. Alternatively transfer the APK to the phone,
allow installation from the chosen file-manager/browser source, then open it.
Do not uninstall/clear data when testing restart persistence: that removes grants.

## Verified versus unverified

**Physical-device feedback (Phase B):** the first run passed steps 1-5 and
overwrite refusal but exposed missing conflict feedback. The user subsequently
confirmed the Storage PoC passed on a physical phone after build 2. No Android
device is connected to this development host.

**Verified:** Python quality gates; filesystem create/read/modify; unique backups;
hash conflicts for changed/empty/deleted/externally-created files; changes during
backup; permission/read/write/backup failures; read-back mismatch; UTF-8 failures;
unsaved editor preservation; mocked Android transport/permission error handling;
APK compilation, embedded extension registration, identity, ABIs and signature.

**Still unverified:** reboot grant retention specifically, detailed Android
polling/resume behavior, external sync-client interaction, Linux GUI folder
selection and Windows runtime. Android core-scenario results are user-reported successes,
not locally observed runs. No remaining compile blocker in the original build.

## Limitations

- SAF grants access only to the chosen tree. On Android 11+, storage roots,
  Download root and `Android/data` / `Android/obb` are restricted. Choose an
  existing local subfolder, e.g. `Documents/FinancePoCTest`. If synchronizing,
  your external client must independently access that same folder. It must provide a
  [fully accessible local copy](synchronization.md#local-folders-and-sync-clients);
  SAF selection does not establish cloud-provider or offline compatibility.
  This is not a request for `MANAGE_EXTERNAL_STORAGE`.
- No atomic write/compare-and-swap guarantee: another process can change a file
  between the final check and provider write. Partial/truncated writes remain
  possible on I/O failure; retain the verified backup for manual recovery.
- Provider rename, duplicate-name, truncation and permission behavior varies.
  Unexpected created names are reported rather than called successful. Test only
  disposable data. Backups are retained indefinitely for this small experiment.
- Polling reads/hashes the entire small test file every five seconds after Read;
  Android may suspend it in the background. Resume/foreground detection needs
  phone testing. Polling pauses on errors until an explicit retry.
- The original PoC had no file-size cap, streaming UI, merge, background service
  or crash recovery. Current journal recovery is described below.
  Unsaved input survives conflicts/errors within the session, not process death.
- No real external synchronization was tested. File relocation, revoked grants,
  uninstall or clearing app data can invalidate remembered access.
- Flet target resolution is not fully locked by `uv.lock`; the JNI override is
  necessary for the tested build. Debug signing is for sideloaded testing only.

## Current Android save recovery

This section supersedes the original PoC's lack of crash detection. It does not
upgrade its device-testing results into evidence for the new recovery behavior.

### External synchronization

The bridge lists sibling names for an advisory possible-conflict notice. It
does not read those financial documents or scan/create auxiliary sync evidence.
There is no sibling/evidence inventory comparison or distributed merge.
The main-file hash guard and the complete prepared/completed recovery sequence
below remain unchanged. Edit sequentially and let external synchronization
finish between devices. TextMoney cannot certify that an external client has
finished.
See [synchronization behavior and test limits](synchronization.md).
Mocked SAF tests are not evidence of real-provider behavior or durability.

### Included files

Included files are read and written inside the chosen folder, by folder names
below it; an include that leads outside is refused. Each file has its own backups
and recovery record beside it, and goes through the save sequence below on its
own. Listing several folders, reading in groups of 20 and writing into a
subfolder have not been run on a device: follow the
[phone checks](testing.md#journals-of-several-files). Some providers leave sizes
or times out of listings; checking for outside changes then reads every file each
time. Speed with many files has not been measured.

### API findings and save sequence

The pinned `saf_stream` 3.1.0 Android implementation uses
`ContentResolver.openOutputStream(uri, "wt")` and `OutputStream.use { write(data) }`.
The native write coroutine runs on `Dispatchers.IO`; a Python transport timeout
or task cancellation does not cancel it. `saf_util` 3.1.1 rename delegates to
`DocumentFile.renameTo` / `DocumentsContract.renameDocument`. Neither dependency
establishes an atomic replace-existing operation or physical-durability contract.
Renaming a staging document after deleting the journal would add a dangerous
missing-file window. TextMoney therefore keeps direct provider writes and never
deletes the original as an intermediate replacement step.

1. Validate the complete candidate in the existing journal service. Check the
   SHA-256 baseline, create/read-verify the previous backup, and check again.
2. Inspect existing recovery evidence; reject unresolved state and changed
   journal bytes. The native bridge verifies the supplied previous bytes against
   the associated pending backup immediately before preparing the write.
3. Write and read-verify `.<journal-name>.recovery.json` in the selected SAF tree.
   It contains schema version, previous/candidate SHA-256 hashes, backup ID,
   `prepared` phase, acknowledged pending-backup IDs and a SHA-256 checksum over
   the metadata. It contains **no journal contents**.
4. Recheck the original journal bytes after preparing the recovery record,
   then directly write the candidate through SAF. There is no synchronization-
   source inventory comparison.
   Native read-back must match the candidate; shared Python read-back still runs.
5. Preserve existing backup finalization/retention. Finally write and read-verify
   a `complete` record after checking both journal and intent again. Completion
   errors invalidate readiness and report that saving may already have happened.
   Ordinary backup-maintenance failures still mean a successful financial save
   with a warning, if the completion record can be verified.

All bridge operations are queued across service instances in one Flutter
process. Inspection, recovery confirmation or another request cannot overtake a
still-running native save after the Python caller times out or is cancelled.
There is no automatic retry. This queue is **not a cross-process lock**.
No new runtime/native dependency, storage permission, folder grant or journal
serialization is introduced. Desktop atomic replacement is unchanged.

### Reopening and user decisions

An unfinished intent blocks normal journal loading/saving. Missing metadata for
an existing journal or pending backups, corrupt/incomplete/checksum-invalid metadata, or pending copies
not acknowledged by a completed record also block saving. Fresh folders without
either journal, record or pending backup remain usable. Existing journals from
before this change and legacy/manual pending backups conservatively require a
one-time review; validation alone does not bypass it.

Recovery compares the current hash with both recorded versions:

- **Previous:** journal is unchanged; do not assume the transaction committed.
- **Candidate:** the intended bytes are present; do not resubmit the transaction.
- **Unexpected:** possible partial write, valid-looking truncation or legitimate
  external synchronization. Parsing successfully does not clear this condition.
- **Missing/damaged metadata:** no reliable version classification is possible.

The current journal is validated independently. The associated backup is located
by its exact pending name or finalized counterpart; its SHA-256 must match the
recorded previous version and it must pass journal validation before the UI calls
it verified. Missing/corrupt backups are explicitly reported. If metadata cannot
identify a backup, pending names are shown, but their provenance is not invented.

**Settings → Review interrupted save** shows the classification, validation,
transaction count and backup status. Cancel preserves everything. After pausing
external sync and inspecting the files, the user can:

- Explicitly **keep the reviewed version**. Only a present, validated journal is
  eligible. Create/read-verify a new protected pending snapshot of that version;
  archive the old metadata in `backups/*-pending-recovery.json`; recheck current
  bytes, metadata and pending-backup inventory; then persist/read-verify a
  `resolved` record. The journal itself is **not rewritten**.
- Restore externally: first preserve the current journal independently, restore
  a verified backup, Reload and review again. Invalid or missing journals must
  take this route; no automatic restoration is attempted.

If journal bytes or metadata change during confirmation, confirmation refuses;
the external version is never overwritten. Pending financial snapshots and
recovery archives are outside automatic retention. Records are overwritten only
when starting the next guarded save or explicitly confirming recovery.

### Limits and verification

SAF read-back proves observed bytes, **not physical durability**. A provider may
cache data, return stale reads, lose multiple documents on power loss, reject
hidden filenames, revoke access or rename documents unexpectedly. No fsync or
atomicity guarantee is claimed for either journal or recovery record. If the
provider/external tool removes or rolls back *all* recovery evidence, detection
cannot be guaranteed. Pending-backup inventory catches some missing/rolled-back
intent cases, not every multi-document storage failure. A checksum detects
corruption, not malicious tampering.

The final comparison cannot eliminate TOCTOU. External sync clients and multiple
app processes still require independent coordination; metadata should be
synchronized with the folder, not manually removed to dismiss a warning. Completed records
do not classify every later legitimate external edit as an interrupted save.
Unsaved form contents remain memory-only; the record does not preserve the
candidate's bytes or replay operations.

Verification performed on Linux:

- `uv run inv doctor`: existing Flet 1.0.1 / Flutter 3.44.8 and Android SDK found.
- `adb devices` via the existing SDK: no attached device/emulator.
- `uv run inv format`, `lint`, `typecheck` and focused `test` runs: Python
  implementation and fault-injected transport/provider-model regressions.
- `uv run inv build-android`: APK compilation of the updated Flutter bridge;
  output was produced in `build/apk/` (development build, no release).
- `uv run inv check`: formatting, lint and Pyright passed; **574 tests passed**.

The automated provider model covers successful/first saves, failed metadata
preparation, partial writes, valid-looking transaction loss, completion failures,
missing/corrupt records and backups, finalized-backup lookup, external recovery
races, explicit acceptance and cancellation/timeout with native work still
running. These are **mocked guarantees**, not device/provider observations.
Compilation does not certify the queue or provider's crash behavior at runtime.

New physical-device checklist (disposable synthetic journal only):

1. Save normally, force-stop/reopen and confirm no recovery prompt and correct
   balances, record and previous backup.
2. Interrupt a save around marker preparation, journal truncation and backup
   finalization. On reopening, require review; include a valid but shortened book.
3. Verify previous/candidate/unexpected classification and exact backup hashes.
   Try missing/corrupt records and backups. Never dismiss warnings by deletion.
4. Cancel review and confirm no file changed. Keep a reviewed version and inspect
   the protected snapshot/archive; verify no duplicate transaction was replayed.
5. Restore externally, Reload and explicitly review. Change the journal through
   an editor or external sync client during confirmation; it must not overwrite
   that version.
6. Exercise slow-provider timeout, background/resume, low space and revoked
   access. Check that recovery waits for outstanding I/O and remains blocked
   while access/outcomes cannot be established.

## Historical physical-device checklist (Phase B)

This checklist is for the original Stage 1 build and its `poc-test.beancount`
filename. Current diagnostics use `storage-test.beancount`; use the
[current transaction/device checklist](testing.md#transaction-and-device-checklist)
and [recovery checklist](#limits-and-verification) for current builds.

1. Create an **empty disposable** local folder, optionally managed by an external
   sync client. Install/open **TextMoney**; Select Folder and choose **Use this folder**
   / Allow. Confirm a content URI and persistent read+write grant status.
2. Read with no file present: expect "missing". Write the sample; verify in an
   independent editor/file manager that `poc-test.beancount` is in that exact
   folder, not app-private storage. Read it back.
3. Edit the draft and Write. Inspect `backups/`: the uniquely named file must
   contain the exact previous bytes. Use Backup separately and verify another
   unique file. Check unrelated files remain unchanged.
4. Force-stop and reopen the app, then Read **without selecting again**. Confirm
   the same folder/grant/content. Repeat after reboot if practical.
5. Enter an unsaved draft. Modify the test file in another Android editor (or
   allow a controlled external sync-client change), return and wait at least
   five seconds. Expect external-change detection.
6. Tap Write without Read: expect conflict refusal, external contents unchanged,
   and your unsaved draft still visible. Copy draft elsewhere before Read,
   because Read intentionally reloads the external version.
7. Delete/recreate the synthetic test file externally; check detection/refusal.
   Test picker cancellation and unavailable/revoked folder access; expect clear
   failure, no silent overwrite, and retained in-session draft.
8. Share phone model/Android version, chosen provider/folder type, outcomes, and
   logs if anything fails. Capture `adb logcat -v time -s flet.python flutter
   AndroidRuntime` while reproducing; review/redact device paths or private data
   before sharing. Do not attach real financial contents.

## Remaining effort

No remaining core-scenario blocker after user-confirmed testing. Broader
provider/reboot/sync-client validation remains optional future work, not a condition
for this narrowly scoped PASS. This result does not certify production write
safety beyond the documented race and non-atomic-write limitations.

Sources: [Android shared documents and persistent grants](https://developer.android.com/training/data-storage/shared/documents-files),
[Scoped Storage](https://developer.android.com/about/versions/11/privacy/storage),
[Flet extensions](https://flet.dev/docs/extend/user-extensions/),
[Flet pinned picker source](https://github.com/flet-dev/flet/blob/v1.0.1/packages/flet/lib/src/services/file_picker.dart),
[saf_util 3.1.1](https://pub.dev/packages/saf_util/versions/3.1.1),
[saf_stream 3.1.0](https://pub.dev/packages/saf_stream/versions/3.1.0).
