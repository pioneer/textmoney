# Data safety, backups and recovery

This is the current local-save contract for ordinary local Beancount files,
usable fully offline. Any external synchronization client must provide a
[fully accessible local copy](synchronization.md#local-folders-and-sync-clients).
Keep independent backups and use one writer at a time: finish editing and wait
for that client before opening another device. TextMoney does not synchronize,
access cloud APIs, merge changes, resolve conflicts or certify cloud completion.
See [Sequential editing](synchronization.md).

## Recover from an interrupted or uncertain save

1. Stop editing and pause external synchronization. Do not blindly retry a save:
   some or all of it may already be committed, and retrying can duplicate it.
2. Keep an independent copy of the folder, including the journal, `backups/`,
   optional sidecars and hidden recovery records, before making recovery changes.
3. Inspect the current journal and relevant previous backup externally. A backup
   is the previous contents, not an unsaved draft or automatic undo. Compare
   records, amounts and dates; valid syntax alone cannot reveal every missing
   transaction from a partial write.
4. On Android, use **Settings → Review interrupted save**. The review shows the
   current version's classification/validation and associated backup status,
   not a complete financial diff or automatic restoration.
5. If the present version is the desired, validated one, explicitly keep it in
   the review. This creates a protected snapshot and archives prior recovery
   metadata without rewriting the journal or replaying transactions.
   Otherwise restore the chosen complete copy externally, then review again.
   Missing/invalid journals must be repaired externally before acceptance.
   Cancel changes nothing.
6. Reload and check the accepted journal before any retry or new transaction.
   Resume synchronization only after deciding which version is authoritative,
   then wait for the whole folder to arrive before using another device.

The first time Android opens a file that has no save record and no unfinished
backup, it asks a [plain question](#first-opening-of-a-journal-on-android)
instead of this review. Damaged/unfinished recovery records or unaccounted pending
backups block normal use even if the current journal parses.
On desktop there is no Android recovery acceptance step: inspect the journal,
backup and any retained staging file, restore externally if necessary, and reload.
Do not automatically promote a staging file.
For stale-edit conflicts, cancel/reopen the edit against the reviewed current
version; memory-only drafts do not survive closing TextMoney.

## Keep and review backups

TextMoney read-verifies the previous journal backup before a write, and refuses
modification if backup creation fails. Use the snapshots in `backups/` for manual
recovery; keep another independent copy outside the synchronized folder.
Read-back verifies observed bytes, not physical durability or cloud completion.
Backups do not supply automatic undo.

In **Settings → Backups**, disable automatic cleanup while investigating sync
or recovery problems. **Clean up old backups** previews eligible count/bytes
before confirmation. The [retention rules](#backup-retention) below explain
which copies remain protected.

## Validation and conflicts

Before editing, the lossless parser must round-trip the text of each changed
entry exactly. Candidate syntax and the supported accounting model are validated
before storage changes.
Only selected directives change; unrelated text and line endings are preserved.
See [Supported journal format](journal-format.md).

Every edit/confirmation captures its source baseline and journal object.
Polling, reload or a folder change cannot silently apply an old form to a newer
version. A detected conflict refuses the stale save and retains the draft.
Review current data, cancel/reopen the edit and submit explicitly. Drafts are
memory-only and do not survive app termination.

The save pipeline compares SHA-256 hashes, creates and read-verifies the previous
contents as a unique backup, rechecks the baseline, writes the validated candidate
and compares read-back bytes before publishing the new in-memory ledger.
A failed backup prevents modification. An uncertain write may already have saved
some or all bytes: inspect the journal and backup before reloading or retrying,
to avoid duplicate submission. There is no automatic restoration or retry.

Neither adapter provides cross-process locking or compare-and-swap. Another
writer can still change the journal after the final check. No auxiliary sync-evidence
directory is created, read or required; legacy contents are ignored and never
automatically deleted. These protections do not detect every rollback while
the app was closed.

A journal that cannot be read is never rewritten, except by the repair of
leftover comments that the user confirms. That is an ordinary backed-up,
conflict-checked save that only removes the indentation of indented comments
that have no entry above them. The app shows its text
read-only with the reason, publishes no balances from it or from an earlier
version, and blocks every save until a reload succeeds. Choosing another folder,
reloading and Settings stay available.

## Journals of several files

Everything above applies to each file of a journal that uses
[`include`](journal-format.md#journals-of-several-files):

- A file's backups are in a `backups/` folder next to that file. On Android its
  recovery record is next to it too.
- Before a save, every file and every include pattern is checked for outside
  changes, not only the files about to be written. Any difference refuses the
  save.
- Each changed file is backed up and written on its own, in turn. No transaction
  covers several files. TextMoney writes them only in an order where stopping
  after any file leaves the journal openable with the same balances, and refuses
  the action otherwise.
- If a later file fails, the message names what was saved and what was not
  confirmed. Reload and check before trying again: the first part is already in
  the journal.
- An include pattern can also match what TextMoney keeps beside the journal,
  such as `2026/*` matching `2026/backups` or `*/*` matching icon files. Such a
  journal opens, but a save that would create a matching file or folder is
  refused before anything is written. Change the pattern to match only your own
  files, for example `2026/*.beancount`.
- Cleaning up old backups covers the folders of all the journal's files.

## Backup retention

After a new journal has been written and read back successfully, automatic
cleanup (enabled by default) keeps the union of:

- The 20 most recent completed-write snapshots.
- The latest snapshot on each of the last 30 UTC calendar dates, including today.
- The latest snapshot in each of the last 12 UTC calendar months, including this month.

Overlapping tiers retain one file, not duplicates. Recent snapshots can remain
even outside the daily/monthly windows. Future-dated snapshots and the current
session's latest recovery copy are protected. Retention bounds eligible history,
not total bytes or protected files; each snapshot is a full journal copy.

**Settings → Backups** offers a device-local automatic-cleanup setting and
**Clean up old backups**. Manual cleanup previews eligible count/bytes and requires
confirmation. Confirmation recomputes retention and cannot expand the approved
deletion set. Cleanup verifies the current baseline and never rewrites the journal.
It is not an atomic snapshot of the directory.

Backup names start with the journal's own name, so two journals of one folder never
share, list or clean up each other's copies: `textmoney.beancount` gives `textmoney`,
`books.beancount` gives `books`, and a name that does not end in lower-case
`.beancount`, or still ends like a journal without it, is used whole (`books.bean`).

After you rename a journal file, its earlier backups stay under the old name.
TextMoney does not list or delete them.

New names start as `<journal>-<timestamp>-<uuid>-pending.beancount` and become
`-committed.beancount` only after successful journal verification. Failed,
conflicting, cancelled or uncertain writes leave protected pending recovery
copies, including across restart. Explicit diagnostic/manual backups are also
protected. Finalization or pruning failures after a verified save produce a
saved-with-maintenance-warning result, not a financial retry. Pruning can fail
after deleting some eligible files.

UUID-only legacy backups are not migrated or deleted: their creation time and
failed-write status cannot be established reliably. Unknown filenames, pending
copies, directories and symlinks are not deletion candidates. Review and archive
protected copies externally only after taking an independent copy and confirming
the journal is correct.

Desktop uses checked filesystem operations. Android lists, renames and deletes
through SAF. Providers that cannot perform maintenance report errors rather than
guessing. Synchronization tools propagate deletions; pause cleanup while
troubleshooting synchronization. Retention is not independent backup or undo.

## Desktop atomic replacement

Linux and Windows use this sequence:

1. Validate the candidate, check the baseline, create/read-verify the previous
   backup and check again.
2. Exclusively create an unpredictable same-directory
   `.<journal-name>.<random>.tmp`; do not truncate the original.
3. Preserve existing permissions, write the candidate, flush, apply mode bits
   and fsync the temporary file; then close it.
4. Recheck the original hash and target restrictions, then call `os.replace()`.
   Replacement is the commit point.
5. Fsync the parent directory where supported. Windows skips directory sync with
   an explicit durability warning. Other unsupported filesystems also warn;
   unexpected errors after replacement are surfaced as post-commit failures.
6. Read back the journal and compare exact bytes before updating the baseline,
   finalizing the backup and applying retention.

On filesystems supporting same-directory atomic replacement, newly opened readers
see complete old or new contents; existing handles may still see the old file.
Staging, permission-copy or file-fsync failures leave the original untouched.
Ordinary pre-replacement failures/conflicts remove the temporary file; cleanup
failures are reported. This is not a guarantee against adversarial directory races.

Existing POSIX ownership/mode, Linux access ACLs and Windows DACLs are preserved.
Permission-copy failure aborts before replacement. New POSIX files are `0600`;
new Windows files inherit folder permissions. Inode identity, timestamps,
arbitrary extended attributes, Windows ownership/SACLs and alternate streams are
not preserved. Folder write permission and Windows sharing rules can prevent
replacement; there is no truncating fallback.

Fsync improves durability but does not certify every disk, network filesystem or
sync provider. Backup creation/finalization does not fsync the backup directory.
Directory-sync/read-back errors can occur after commit: readiness is invalidated
and the pending backup is retained. An error from replacement itself is treated
as uncertain; any remaining complete temporary file and backup are kept.
Crashes can leave hidden staging files, which are not automatically promoted or
pruned. Cancelling an async caller does not stop an already running I/O thread.

Windows CI exercises tests and installer/startup smoke checks; this is not full
interactive Windows or power-loss validation. See [Testing](testing.md).

### Category migration

Changing an existing category's code/parent is a guarded rewrite of every entry that
names the branch, written as one atomic replacement of the file, not an ordinary
display-name edit. See [the migration workflow](journal-format.md#moving-and-renaming-an-existing-category).
Previewing and acknowledging never write. Confirmation regenerates and validates
the source-bound plan, then requires an adapter with explicit atomic replacement
support. Desktop uses the same verified backup, same-directory staging,
late hash check and `os.replace()` pipeline above, with no truncating fallback.
Android SAF and other adapters without that capability are refused before backup
or journal writes.

**No other app/device may write to the file during migration. Close other editors
and pause synchronization before confirmation; keep TextMoney open until it
finishes.** The operation can take time and atomic replacement is not a lock:
an external writer can race the last hash check. It is not a guarantee of
power-loss or network/cloud durability. Inspect the result before resuming the
normal sequential synchronization workflow.

Review/save source versions must match; stale plans, collisions, backup failures
and pre-replacement staging failures do not replace the original. Post-commit
failures retain the existing explicit uncertain/saved-with-maintenance-warning
semantics; do not blindly retry. Journal and shared settings are not one atomic
transaction: a shared commission-settings failure reports that the journal is
already migrated, closes its obsolete edit dialogs and asks you to review/save
Settings rather than repeat the migration. Keep independent backups.

## Android interrupted-save review

SAF uses direct provider writes, which are **not atomic**. A `content://` URI is
never treated as a filesystem path. A verified, checksummed save-intent record
is written before modification, with a completion record after shared read-back
and backup maintenance. Records contain hashes and backup identifiers, not a
second journal or a persisted unsaved draft.

Unfinished/damaged records, missing records for existing journals and unaccounted
pending backups block normal loading/saving and require review. Valid
syntax alone does not establish that a partial write preserved every transaction.

### First opening of a journal on Android

A file chosen for the first time, with no save record, no unfinished backup and
text TextMoney can read, needs only a confirmation that says how many transactions
it found. **Open** makes the same verified snapshot and save record as the review;
the journal itself is not written. **Cancel** writes nothing and leaves the open
journal as it was. A file that cannot be read is shown as **This journal can't be
opened** instead. A journal that was open before and has lost its record gets the
full review. A save interrupted before the file was renamed is recognised only when
the renamed file is found with **Find it**.

Use the [recovery steps](#recover-from-an-interrupted-or-uncertain-save) above to
keep a validated present version or restore externally and review again.

The native queue prevents operations within one Flutter process overtaking a
still-running save after timeout/cancellation. It is not a cross-process lock.
Provider caching, power loss, revoked grants and removal/rollback of recovery
evidence remain limitations. Read-back proves observed bytes, not durability.
See [Android recovery sequence and device checklist](android-storage-validation.md#current-android-save-recovery)
for exact ordering and physical-device verification limits. Original PoC phone
success does not certify later interrupted-save or multi-device behavior.
