"""Journal operations through the tested backup/conflict policy.

A journal is a main file and everything it includes, read as one text (`journal_files`). Lines and
identifiers count in that text; a refusal shown to the user names the file and its own line.
"""

import asyncio
import logging
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, MutableSequence, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from difflib import SequenceMatcher, unified_diff
from enum import StrEnum
from uuid import uuid4

from autobean_refactor import models

from app.domain.backups import BackupEntry
from app.domain.balance_checks import (
    BalanceCheck,
    RunningBalance,
    failing_checks,
    failing_keys,
    on_day,
    written_amount,
)
from app.domain.budgets import Budget, budget_amount, budget_currency, interval_name
from app.domain.category_migration import CategoryMigration, migrated_category
from app.domain.journals import DEFAULT_FILENAME
from app.domain.ledger import (
    ADJUSTMENTS,
    BANK_FEES,
    CLOSED_REASON,
    CURRENCY_NOT_ALLOWED,
    CURRENCY_REQUIRED,
    DEFAULT_FEE_RULE,
    EPOCH,
    EQUITY,
    UNUSED_PAD_REASON,
    ZERO,
    Account,
    CashflowDetails,
    Category,
    ExpenseLine,
    FeeRule,
    JournalRefused,
    KeyedError,
    Ledger,
    LedgerError,
    OrdinaryBatchRowError,
    OrdinaryBatchValidationError,
    OrdinaryTransactionDraft,
    Posting,
    Transaction,
    TransferDetails,
    account_path,
    beyond_cents,
    description_text,
    display_name,
    journal_currency,
    lines_remaining,
    money,
    reconcile_lines,
)
from app.domain.setup import SetupPlan
from app.domain.storage import ConflictError, digest
from app.infrastructure.beancount_journal import (
    JournalCodec,
    appended_line,
    balance_text,
    budget_text,
    entry_text,
    equity_declaration,
    open_account,
    open_category,
    parse_transaction_text,
    parse_transactions_text,
    render,
    transaction_fingerprint,
    transaction_text,
    transaction_time,
)
from app.infrastructure.engines import JournalReader, ReaderFactory, codec_reader
from app.infrastructure.journal_files import JournalPart, JournalText, with_hidden
from app.infrastructure.journal_rules import SourceIndex, entry_error
from app.infrastructure.leftover_comments import CommentRepair, comment_repair, leftover_lines
from app.infrastructure.source_edits import SourceEdits, category_migration
from app.journal_storage import JournalStorage, resolve_includes
from app.storage import (
    AtomicFolder,
    Folder,
    JournalMissing,
    RecoveryFolder,
    RecoveryRequired,
    StorageError,
)

# What a new journal is called; an existing one opens under its own name.
FILENAME = DEFAULT_FILENAME

logger = logging.getLogger(__name__)


def _unused_pad_in_source(refused: JournalRefused, source: str, candidate: str) -> JournalRefused:
    """A refusal of a pad that would add nothing, naming the line in the journal as it is now.

    The engine counts lines in the changed text, which may hold new entries above the pad. The pad
    line itself is never changed by a save, so it is found again by its text.
    """
    line = refused.line
    if refused.reason != UNUSED_PAD_REASON or line is None:
        return refused
    lines = candidate.split("\n")
    if not 0 < line <= len(lines):
        return refused
    before = lines[: line - 1].count(lines[line - 1])
    same = [number for number, text in enumerate(source.split("\n"), 1) if text == lines[line - 1]]
    if before >= len(same):
        return refused
    return entry_error("Pad", same[before], UNUSED_PAD_REASON)


def _named(refused: JournalRefused, files: JournalText) -> JournalRefused:
    """A reader's refusal of the joined text, naming the file and that file's own line.

    In a journal of one file it is unchanged. The message never holds the file's name.
    """
    if not files.multiple or refused.line is None or refused.file is not None:
        return refused
    at = files.locate(refused.line)
    return JournalRefused(
        re.sub(r"^Line \d+", f"Line {at.line}", str(refused)),
        reason=refused.reason,
        line=at.line,
        column=refused.column,
        file=at.file,
        values=refused.values,
    )


def _refusal_of_change(
    refused: JournalRefused, before: JournalText, after: JournalText
) -> JournalRefused:
    """The refusal of `after`, the changed journal, as shown to the user."""
    moved = _unused_pad_in_source(refused, before.source, after.source)
    return _named(moved, after if moved is refused else before)


def _same_books(ledger: Ledger, before: Ledger) -> bool:
    """Whether every balance is as it was, and no balance check newly fails."""

    def movements(of: Ledger) -> Counter:
        return Counter((item.date, item.postings) for item in of.transactions)

    return movements(ledger) == movements(before) and failing_keys(ledger) <= failing_keys(before)


def _assign(node: models.Posting, posting: Posting) -> None:
    """Update only what differs so hand-written number formatting survives."""
    if node.account != posting.account:
        node.account = posting.account
    if node.number != posting.amount:
        node.number = posting.amount
    if node.currency != posting.currency:
        node.currency = posting.currency


_Node = models.Posting | models.BlockComment


def _arranged_lines(
    current: Sequence[_Node],
    visible: list[models.Posting],
    new_lines: Sequence[Posting],
    currency: str,
    dropped: models.Posting | None,
) -> list[_Node]:
    """Posting nodes after an edit: category lines in form order, the rest untouched.

    The slots that visible category lines occupy receive the form's lines in order,
    extra new lines follow the last slot, and a removed line that carries metadata or a
    comment stays at zero instead of disappearing.
    """
    plan = reconcile_lines([n.account for n in visible], [line.account for line in new_lines])
    final: list[models.Posting] = []
    for line, taken in zip(new_lines, plan.reuse, strict=True):
        if taken is None:
            final.append(models.Posting.from_value(line.account, line.amount, currency))
        else:
            _assign(visible[taken], line)
            final.append(visible[taken])
    for index in plan.removed:
        node = visible[index]
        if node.meta or node.inline_comment:
            node.number, node.currency = ZERO, currency
            final.append(node)
    slots = {id(node) for node in visible}
    last = max(i for i, node in enumerate(current) if id(node) in slots)
    filler = iter(final)
    desired: list[_Node] = []
    for index, node in enumerate(current):
        if id(node) in slots:
            item = next(filler, None)
            if item is not None:
                desired.append(item)
            if index == last:
                desired.extend(filler)
        elif node is not dropped:
            desired.append(node)
    return desired


def _arrange(postings: MutableSequence[_Node], desired: Sequence[_Node]) -> None:
    """Make the entry hold exactly ``desired`` in order, moving nodes with their annotations."""
    for index, node in enumerate(desired):
        current = list(postings)
        if index < len(current) and current[index] is node:
            continue
        position = next((i for i, item in enumerate(current) if item is node), None)
        if position is not None:
            postings.pop(position)
        postings.insert(index, node)
    while len(postings) > len(desired):
        postings.pop(len(desired))


class JournalSnapshotState(StrEnum):
    READABLE = "readable"
    UNLOADABLE = "unloadable"
    MISSING = "missing"
    EMPTY = "empty"
    ACCESS_LOST = "access_lost"
    INVALID_UTF8 = "invalid_utf8"
    RECOVERY_REQUIRED = "recovery_required"


@dataclass(frozen=True)
class JournalSnapshot:
    state: JournalSnapshotState
    source: str = ""
    diagnostic: str = ""
    line: int | None = None
    reason: str = ""
    # Every file of the journal that could be read, and the one at fault of a journal of several.
    files: tuple[JournalPart, ...] = ()
    file: str | None = None
    values: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class JournalRefusal:
    """The text of the open journal that could not be opened, and why."""

    source: str
    error: JournalRefused
    # Set when the refused line is an indented comment an old deletion left behind (#131).
    repair: CommentRepair | None = None
    # The file at fault of a journal of several files; `source` is that file's text.
    file: str | None = None


@dataclass(frozen=True)
class TransactionSource:
    """What a transaction's own text is in the loaded journal."""

    identifier: str
    text: str  # "\n" line endings
    line: int  # of its date line, counted from 1 in the journal; comments above it come first
    form: bool  # whether the form can open it
    file: str | None = None  # of a journal of several files; `line` counts in it


class TransactionTextRefused(LedgerError):
    """A transaction's text the journal does not accept.

    `entry_line` counts from 1 inside the text, or is None when the problem is not at a line of
    it. `reason` is the readers' own wording, or the message key of a refusal of the text itself.
    """

    def __init__(self, message: str, *, reason: str, entry_line: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.entry_line = entry_line


class PastedDuplicates(LedgerError):
    """Pasted transactions that are already in the journal, written exactly the same way.

    `count` of the `total` transactions in the text are identical to one in the loaded journal.
    """

    def __init__(self, count: int, total: int) -> None:
        super().__init__("paste_duplicates")
        self.count = count
        self.total = total


@dataclass(frozen=True)
class TransactionDraft:
    """A transaction's edited text, read in its place in the journal. Nothing is written."""

    identifier: str
    text: str  # "\n" line endings, as it would be written
    base_source: str  # the loaded journal text it was made against
    candidate: str  # `base_source` with the transaction replaced by `text`
    ledger: Ledger
    index: SourceIndex
    transaction: Transaction  # as the text makes it
    # Why the form cannot show it: None, "source_form_kind_changed" or "source_form_unavailable".
    form_error: str | None
    candidate_files: JournalText  # `candidate` as files


def normalized_text(text: str) -> str:
    """A transaction's text without blank lines around it, with `"\n"` line endings."""
    lines = text.replace("\r\n", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if lines:
        lines[-1] = lines[-1].rstrip()
    return "\n".join(lines)


def _leading_blank_lines(text: str) -> int:
    """How many blank lines `normalized_text` drops at the top of `text`."""
    count = 0
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.strip():
            return count
        count += 1
    return count


def _pasted_refusal(error: LedgerError, leading: int) -> TransactionTextRefused:
    """A refusal of pasted text; its line counts the field, with the blank lines above the text."""
    if isinstance(error, JournalRefused):
        line = None if error.line is None else error.line + leading
        return TransactionTextRefused(str(error), reason=error.reason, entry_line=line)
    return TransactionTextRefused(str(error), reason=str(error))


def _text_refusal(error: LedgerError) -> TransactionTextRefused:
    """A refusal of the text itself, as the one error type of this feature."""
    if isinstance(error, JournalRefused):
        return TransactionTextRefused(str(error), reason=error.reason, entry_line=error.line)
    return TransactionTextRefused(str(error), reason=str(error))


class JournalSnapshotSession:
    """Read-only journal snapshots isolated from the accounting and save baseline."""

    def __init__(
        self, *, today: Callable[[], date] = date.today, reader: ReaderFactory = codec_reader
    ) -> None:
        self.today = today
        self._reader_factory = reader
        self._folder: Folder | None = None
        self._snapshot: JournalSnapshot | None = None
        self._selection = 0
        self._request = 0

    @property
    def snapshot(self) -> JournalSnapshot | None:
        return self._snapshot

    @property
    def has_selection(self) -> bool:
        return self._folder is not None

    def use_reader(self, reader: ReaderFactory) -> None:
        """Judge the journal with another reader; earlier and pending snapshots are dropped."""
        self._reader_factory = reader
        self._request += 1
        self._snapshot = None

    def select(self, folder: Folder | None) -> None:
        self._selection += 1
        self._request += 1
        self._folder = folder
        self._snapshot = None

    async def read(self) -> JournalSnapshot | None:
        folder = self._folder
        if folder is None:
            raise StorageError("Select a folder first.")
        selection = self._selection
        self._request += 1
        request = self._request

        try:
            if isinstance(folder, RecoveryFolder):
                recovery = await folder.inspect_recovery()
                # Reading a file that was never saved here is harmless.
                if recovery.required and not recovery.first_open:
                    return self._publish(
                        selection,
                        request,
                        folder,
                        JournalSnapshot(JournalSnapshotState.RECOVERY_REQUIRED),
                    )
            data = await folder.read()
        except (StorageError, TimeoutError) as exc:
            diagnostic = str(exc) or "Journal access failed. Check the selected folder."
            return self._publish(
                selection,
                request,
                folder,
                JournalSnapshot(JournalSnapshotState.ACCESS_LOST, diagnostic=diagnostic),
            )

        if data is None:
            return self._publish(
                selection, request, folder, JournalSnapshot(JournalSnapshotState.MISSING)
            )
        if not data:
            return self._publish(
                selection, request, folder, JournalSnapshot(JournalSnapshotState.EMPTY)
            )
        try:
            source = data.decode("utf-8")
        except UnicodeDecodeError:
            return self._publish(
                selection,
                request,
                folder,
                JournalSnapshot(
                    JournalSnapshotState.INVALID_UTF8,
                    diagnostic="File is not UTF-8. Original bytes were not modified.",
                ),
            )
        try:
            resolved = await resolve_includes(folder, getattr(folder, "filename", ""), source)
        except (StorageError, TimeoutError) as exc:
            diagnostic = str(exc) or "Journal access failed. Check the selected folder."
            return self._publish(
                selection,
                request,
                folder,
                JournalSnapshot(JournalSnapshotState.ACCESS_LOST, diagnostic=diagnostic),
            )
        if resolved.review is not None:
            return self._publish(
                selection,
                request,
                folder,
                JournalSnapshot(JournalSnapshotState.RECOVERY_REQUIRED),
            )
        files = resolved.files
        try:
            if resolved.refusal is not None:
                raise resolved.refusal
            await asyncio.to_thread(self._reader_factory(self.today).parse, files.readable)
        except LedgerError as exc:
            refused = _named(exc, files) if isinstance(exc, JournalRefused) else None
            file = refused.file if refused else None
            result = JournalSnapshot(
                JournalSnapshotState.UNLOADABLE,
                source=source if file is None else files.text_of(file),
                diagnostic=str(refused or exc),
                line=refused.line if refused else None,
                reason=refused.reason if refused else str(exc),
                files=files.parts,
                file=file,
                values=refused.values if refused else {},
            )
        else:
            result = JournalSnapshot(
                JournalSnapshotState.READABLE, source=source, files=files.parts
            )
        return self._publish(selection, request, folder, result)

    def _publish(
        self,
        selection: int,
        request: int,
        folder: Folder,
        snapshot: JournalSnapshot,
    ) -> JournalSnapshot | None:
        if selection != self._selection or request != self._request or folder is not self._folder:
            return None
        self._snapshot = snapshot
        return snapshot


class Journal:
    def __init__(
        self,
        folder: Folder,
        *,
        today: Callable[[], date] = date.today,
        reader: ReaderFactory = codec_reader,
        must_exist: bool = False,
    ) -> None:
        self.storage = JournalStorage(folder)
        # A journal that was opened before, or has its own name, is never started anew.
        self.must_exist = must_exist
        self.ledger = Ledger()
        # The files as loaded or last saved; `source` is all of them as one text.
        self.files = JournalText.single("", getattr(folder, "filename", ""))
        # What `files` was before the last save.
        self._previous: JournalText | None = None
        # The file the last save wrote last; None when it wrote nothing.
        self.last_saved_file: str | None = None
        # Of a journal of several files, the one a new account or the like just went to.
        self.placed_file: str | None = None
        self._home: str | None = None
        # Where the entries of `source` start, from the read that produced `ledger`.
        self._index: SourceIndex | None = None
        self.ready = False
        self.existed = False
        # Set only by `load`: a refused save does not make the open journal refused.
        self.refusal: JournalRefusal | None = None
        # Reads the journal; built on first use.
        self._reader_factory = reader
        self._reader: JournalReader | None = None
        self._codec: JournalCodec | None = None
        self.today = today
        self.recovery_valid = False
        self.recovery_backup_valid = False
        self.recovery_transactions = 0
        self.default_fee_category = BANK_FEES
        # Checks that fail after the last save but did not before it.
        self.new_check_failures: tuple[BalanceCheck, ...] = ()
        self.external_changes = ""
        self.external_summary: dict[str, int] = {}
        self.loaded_at: datetime | None = None
        self.external_previous_observed_at: datetime | None = None
        self.external_observed_at: datetime | None = None
        self.external_before = ""
        self.external_current = ""
        # Built on demand for one source; a parser of its own, as it runs off-thread.
        self._fingerprints: tuple[str, dict[str, tuple[str, ...]]] | None = None
        self._fingerprint_codec: JournalCodec | None = None
        # Everything that works on one transaction's text without writing (see `preview`) uses a
        # parser and reader of its own: polls and saves are using the main ones in other threads.
        self._preview_lock = threading.Lock()
        self._preview_codec: JournalCodec | None = None
        self._preview_reader: JournalReader | None = None

    @property
    def source(self) -> str:
        """All the journal's files as one text: what identifiers, hashes and checks refer to."""
        return self.files.source

    @property
    def codec(self) -> JournalCodec:
        """Changes the journal's text, whichever engine reads it."""
        if self._codec is None:
            self._codec = JournalCodec(today=self.today)
        return self._codec

    def use_reader(self, reader: ReaderFactory) -> None:
        """Read with another engine from the next load on."""
        self._reader_factory = reader
        self._reader = None
        with self._preview_lock:
            self._preview_reader = None

    def known_fingerprints(self) -> dict[str, tuple[str, ...]] | None:
        """The index of the loaded source, if it has been built."""
        if not self.ready or self._fingerprints is None or self._fingerprints[0] != self.source:
            return None
        return self._fingerprints[1]

    async def fingerprints(self) -> dict[str, tuple[str, ...]]:
        """Transaction identifiers in the loaded source, by content fingerprint."""
        self._require_ready()
        source, readable = self.source, self.files.readable
        if self._fingerprints is None or self._fingerprints[0] != source:

            def build() -> dict[str, tuple[str, ...]]:
                if self._fingerprint_codec is None:
                    self._fingerprint_codec = JournalCodec(today=self.today)
                return self._fingerprint_codec.fingerprints(readable)

            self._fingerprints = (source, await asyncio.to_thread(build))
        return self._fingerprints[1]

    def appended_transaction(self, before: str) -> tuple[str, date] | None:
        """The one transaction appended since `before`, once it has been saved."""
        if not self.ready:
            return None
        if not self.files.multiple:
            return self.codec.appended_transaction(before, self.source)
        previous = self._previous
        if previous is None or previous.source != before:
            return None
        changed = self.files.changed_from(previous)
        if len(changed) != 1:
            return None
        return self.codec.appended_transaction(
            previous.text_of(changed[0]), self.files.text_of(changed[0])
        )

    async def delete_fingerprinted(self, fingerprint: str, expected_source: str) -> str | None:
        """Remove the only transaction with this content, or change nothing."""
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        identities = (await self.fingerprints()).get(fingerprint, ())
        if len(identities) != 1:
            raise ConflictError("crud_stale")
        identity = identities[0]

        def change(edits: SourceEdits) -> None:
            original = self.ledger.transactions_by_id.get(identity)
            if original is None:
                raise ConflictError("crud_stale")
            entry = edits.transaction(identity, original)
            if transaction_fingerprint(entry) != fingerprint:
                raise ConflictError("crud_stale")
            edits.change(entry, None)

        return await self._change(change, expected_source)

    def _read(self, files: JournalText) -> tuple[Ledger, SourceIndex]:
        if self._reader is None:
            # The established reader is the codec itself: no second parser.
            self._reader = (
                self.codec
                if self._reader_factory is codec_reader
                else self._reader_factory(self.today)
            )
        ledger, index = self._reader.read(files.readable)
        return (
            replace(ledger, default_fee_category=self.default_fee_category),
            with_hidden(index, files),
        )

    def _parse(self, files: JournalText) -> Ledger:
        return self._read(files)[0]

    async def load(self) -> None:
        self.ready = False
        self.refusal = None
        self.new_check_failures = ()
        try:
            exists = await self.storage.read()
        except RecoveryRequired:
            await self._validate_recovery()
            await self._refuse_first_open()
            raise
        except JournalRefused as exc:
            raise await self._refused(exc) from None
        if not exists and (self.existed or self.must_exist):
            if self.existed:
                self._compare_external(JournalText.single("", self.files.parts[0].name))
            self.storage.loaded = False
            raise JournalMissing(
                "The journal disappeared. Restore it before reloading; forms retained."
            )
        files = self.storage.files
        assert files is not None, "a read journal has its files"
        try:
            ledger, index = await asyncio.to_thread(self._read, files)
        except LedgerError as exc:
            raise await self._refused(exc) from None
        if self.loaded_at is not None and self.files != files:
            self._compare_external(files, ledger)
        self.files = files
        self._previous = None
        self.ledger = ledger
        self._index = index
        self.existed = exists
        self.loaded_at = datetime.now().astimezone()
        self.ready = True

    async def _refused(self, exc: LedgerError) -> JournalRefused:
        """Keep what the view of a journal that cannot be opened shows; returns the error."""
        files = self.storage.files
        assert files is not None, "a refused journal has the files that were read"
        # A journal that never loaded has nothing to have changed from.
        if self.loaded_at is not None:
            self._compare_external(files, partial=self.storage.incomplete)
        self.storage.loaded = False
        error = (
            exc if isinstance(exc, JournalRefused) else JournalRefused(str(exc), reason=str(exc))
        )
        error = _named(error, files)
        text = files.parts[0].text if error.file is None else files.text_of(error.file)
        repair = await asyncio.to_thread(comment_repair, text, error.line)
        self.refusal = JournalRefusal(text, error, repair, error.file)
        return error

    async def _refuse_first_open(self) -> None:
        """Refuse an unreadable file never saved here: its recovery review could not be accepted."""
        state = self.storage.recovery
        if (
            state is None
            or not state.first_open
            or self.recovery_valid
            or self.storage.recovery_file is not None
        ):
            return
        assert state.current is not None
        try:
            resolved = await self.storage.resolved_with(state.current)
        except UnicodeDecodeError as exc:
            raise StorageError("File is not UTF-8. Draft retained; file not modified.") from exc
        try:
            if resolved.refusal is not None:
                raise resolved.refusal
            await asyncio.to_thread(self._read, resolved.files)
        except LedgerError as exc:
            # The comment repair writes against this text.
            self.storage.adopt(resolved)
            self.storage.last_hash = digest(state.current)
            raise await self._refused(exc) from None

    def _compare_external(
        self, current: JournalText, ledger: Ledger | None = None, *, partial: bool = False
    ) -> None:
        """Keep what changed outside. `partial` compares only the files that could be read."""
        self.external_before = self.source
        self.external_current = current.source
        self.external_previous_observed_at = self.loaded_at
        self.external_observed_at = datetime.now().astimezone()
        before = {part.name: part.text for part in self.files.parts}
        after = {part.name: part.text for part in current.parts}
        several = self.files.multiple or current.multiple
        names = list(after) if partial else list(dict.fromkeys([*before, *after]))
        changes = []
        for name in names if several else [self.files.parts[0].name]:
            old, new = (
                (before.get(name, ""), after.get(name, ""))
                if several
                else (self.source, current.source)
            )
            suffix = f": {name}" if several else ""
            difference = "".join(
                unified_diff(
                    old.splitlines(keepends=True),
                    new.splitlines(keepends=True),
                    fromfile=f"Previously loaded journal{suffix}",
                    tofile=f"Current journal{suffix}",
                )
            )
            if several and difference and not difference.endswith("\n"):
                difference += "\n"
            changes.append(difference)
        self.external_changes = "".join(changes)
        self.external_summary = {}
        if ledger is None:
            return
        for label in ("accounts", "categories"):
            before = {item.id: item for item in getattr(self.ledger, label)}
            after = {item.id: item for item in getattr(ledger, label)}
            self.external_summary[f"{label}_added"] = len(after.keys() - before.keys())
            self.external_summary[f"{label}_removed"] = len(before.keys() - after.keys())
            self.external_summary[f"{label}_changed"] = sum(
                before[key] != after[key] for key in before.keys() & after.keys()
            )
        # A calculated padding is not a change the file made: its `pad` line is, if it changed.
        before_transactions = [
            replace(item, id="", related_expense=None)
            for item in self.ledger.transactions
            if item.kind != "padding"
        ]
        after_transactions = [
            replace(item, id="", related_expense=None)
            for item in ledger.transactions
            if item.kind != "padding"
        ]
        for kind, old_sequence, new_sequence in (
            ("transactions", before_transactions, after_transactions),
            (
                "budgets",
                [replace(item, id="") for item in self.ledger.budgets],
                [replace(item, id="") for item in ledger.budgets],
            ),
        ):
            counts = {"added": 0, "removed": 0, "changed": 0}
            for operation, start, end, new_start, new_end in SequenceMatcher(
                a=old_sequence, b=new_sequence, autojunk=False
            ).get_opcodes():
                removed, added = end - start, new_end - new_start
                if operation == "replace":
                    counts["changed"] += min(removed, added)
                    counts["removed"] += max(0, removed - added)
                    counts["added"] += max(0, added - removed)
                elif operation == "delete":
                    counts["removed"] += removed
                elif operation == "insert":
                    counts["added"] += added
            self.external_summary.update({f"{kind}_{key}": value for key, value in counts.items()})

    async def _validate_recovery(self) -> None:
        self.recovery_valid = self.recovery_backup_valid = False
        self.recovery_transactions = 0
        state = self.storage.recovery
        if state is None:
            return
        for current in (True, False):
            data = state.current if current else state.backup
            if data is None:
                continue
            try:
                resolved = await self.storage.resolved_with(data)
                if resolved.refusal is not None:
                    continue
                ledger = await asyncio.to_thread(self._parse, resolved.files)
            except (UnicodeDecodeError, LedgerError, StorageError):
                continue
            if current:
                self.recovery_valid = True
                self.recovery_transactions = sum(t.kind != "padding" for t in ledger.transactions)
            else:
                self.recovery_backup_valid = state.backup_verified

    async def accept_recovery(self) -> None:
        folder = self.storage.recovery_folder
        state = self.storage.recovery
        if not isinstance(folder, RecoveryFolder) or state is None or not state.required:
            raise RecoveryRequired("recovery_required")
        if not self.recovery_valid:
            raise RecoveryRequired("recovery_restore_external")
        self.ready = self.storage.loaded = False
        await folder.accept_recovery(state)
        await self.load()

    async def poll(self) -> bool:
        if not self.storage.loaded:
            return False
        try:
            if await self.storage.poll():
                await self.load()
                return True
        except (StorageError, TimeoutError, asyncio.CancelledError):
            self.ready = self.storage.loaded = False
            raise
        return False

    async def repair_leftover_comments(self, refusal: JournalRefusal) -> str | None:
        """Write the refused journal with its leftover comments at column 0, then load it again.

        Returns the backup. Raises the reload's `JournalRefused` when another problem remains;
        `self.refusal` then names it. It is an ordinary save of the storage session: conflict
        checks, backup, guarded write and verification. It is not `_commit`, which needs a ready
        journal and a candidate that opens."""
        repair = refusal.repair
        files = self.storage.files
        if self.ready or refusal is not self.refusal or repair is None or files is None:
            raise ConflictError("comment_repair_stale")
        target = files.parts[0].name if refusal.file is None else refusal.file
        current = files.text_of(target) if files.multiple else self.storage.draft
        if current != refusal.source:
            raise ConflictError("comment_repair_stale")
        candidate = files.with_texts({target: repair.text})
        repaired_lines = {number for number, _ in repair.changes}
        try:
            await asyncio.to_thread(self._read, candidate)
        except LedgerError as exc:
            refused = _named(exc, candidate) if isinstance(exc, JournalRefused) else None
            line = refused.line if refused and refused.file in (None, refusal.file) else None
            if line is not None and (line in repaired_lines or line in leftover_lines(repair.text)):
                logger.warning("The comment repair would still be refused at line %d", line)
                raise LedgerError("comment_repair_failed") from None
            # Another problem: the repair is still written, and the reload shows that problem.
        self.storage.check_backups((target,))
        self.storage.draft = candidate.source
        self.storage.loaded = True
        try:
            backup = await self.storage.write(candidate, (target,))
        except BaseException:
            self.ready = False
            self.storage.loaded = False
            self.storage.draft = files.source
            raise
        logger.info("Leftover comments repaired (%d lines)", len(repair.changes))
        await self.load()
        return backup

    def _require_ready(self) -> None:
        if not self.ready or not self.storage.loaded:
            raise LedgerError("Reload a valid journal first. Unsaved form input is retained.")

    def _target(self, into: str | None) -> str:
        """The file new entries go to; None is the main file."""
        if into is None:
            return self.files.parts[0].name
        if into not in self.files.names:
            raise ConflictError("crud_stale")
        return into

    async def _save(self, addition: str, into: str | None = None) -> str | None:
        self._require_ready()
        candidate = self.files.appended(self._target(into), addition)
        return await self._commit(candidate)

    def home_of(self, kind: str) -> str:
        """The file a new `account`, `category`, `budget`, `balance` or `operating_currency`
        goes to: the one holding the last such entry in reading order, else the main file."""
        index = self._index
        if not self.files.multiple or index is None:
            return self.files.parts[0].name
        lines: Sequence[int] | set[int] | frozenset[int]
        if kind in ("account", "category"):
            items = self.ledger.accounts if kind == "account" else self.ledger.categories
            lines = [index.declarations[i.id] for i in items if i.id in index.declarations]
        elif kind == "budget":
            lines = index.budgets
        elif kind == "balance":
            lines = index.balances
        else:
            lines = [line for key, line in index.options if key == "operating_currency"]
        self._home = self.files.locate(max(lines)).file if lines else self.files.parts[0].name
        return self._home

    def file_of(self, identifier: str) -> str | None:
        """The file a written transaction is in, of a journal of several files."""
        if not self.files.multiple:
            return None
        self._written(identifier)
        return self.files.locate(self._date_line(identifier)).file

    def newest_file(self) -> str:
        """The file of the newest written transaction, else the main file."""
        written = [
            (item.date, self._date_line(item.id))
            for item in self.ledger.transactions
            if item.kind != "padding" and item.id.startswith("source-")
        ]
        return self.files.locate(max(written)[1]).file if written else self.files.parts[0].name

    def _save_order(self, candidate: JournalText, changed: Sequence[str]) -> tuple[str, ...]:
        """The order to write several files in so that stopping halfway is harmless.

        After each file but the last the journal must open and have the same balances as now.
        Refuses with `multi_file_unsafe` when no order does that.
        """
        refusal = KeyedError("multi_file_unsafe")
        # Each file may need several full reads of the journal; no ordinary action needs more.
        if len(changed) > 3:
            raise refusal

        def adds(name: str) -> bool:
            return candidate.text_of(name).startswith(self.files.text_of(name))

        remaining = sorted(changed, key=adds)
        chosen: list[str] = []
        while len(remaining) > 1:
            for name in remaining:
                step = self.files.with_texts(
                    {item: candidate.text_of(item) for item in (*chosen, name)}
                )
                try:
                    ledger = self._parse(step)
                except LedgerError:
                    continue
                if _same_books(ledger, self.ledger):
                    chosen.append(name)
                    remaining.remove(name)
                    break
            else:
                raise refusal
        return (*chosen, *remaining)

    async def _commit(
        self,
        candidate: JournalText,
        *,
        require_atomic: bool = False,
        prepared: float = 0.0,
        verify: Callable[[Ledger], None] | None = None,
    ) -> str | None:
        """Check and write `candidate`; `prepared` is how long making it took.

        `verify` sees the ledger read from `candidate` and may refuse it before anything is written.
        """
        self._require_ready()
        started = time.perf_counter()
        try:
            ledger, index = await asyncio.to_thread(self._read, candidate)
        except JournalRefused as refused:
            raise _refusal_of_change(refused, self.files, candidate) from None
        if verify is not None:
            verify(ledger)
        failing = failing_keys(self.ledger)
        newly = tuple(check for check in failing_checks(ledger) if check.key not in failing)
        # Both refusals leave the journal as it is and usable, so they come before the draft.
        changed = candidate.changed_from(self.files)
        self.storage.check_backups(changed)
        if not candidate.multiple:
            order = candidate.names
        elif len(changed) <= 1:
            order = changed
        else:
            order = await asyncio.to_thread(self._save_order, candidate, changed)
        checked = time.perf_counter()
        self.storage.draft = candidate.source
        try:
            backup = await self.storage.write(candidate, order, require_atomic=require_atomic)
        except (StorageError, ConflictError, TimeoutError, asyncio.CancelledError):
            self.ready = False
            self.storage.loaded = False
            raise
        written = time.perf_counter()
        logger.info(
            "Journal saved in %.2f s (changes %.2f s, check %.2f s, write %.2f s)",
            prepared + written - started,
            prepared,
            checked - started,
            written - checked,
        )
        if candidate.multiple:
            logger.info("Files written: %d", len(order))
        self._previous, self.files = self.files, candidate
        self.last_saved_file = order[-1] if order else None
        home, self._home = self._home, None
        self.placed_file = home if home in order else None
        self.ledger = ledger
        self._index = index
        self.new_check_failures = newly
        self.existed = True
        self.loaded_at = datetime.now().astimezone()
        return backup

    async def _edit(
        self,
        operation: Callable[[SourceEdits], None],
        verify: Callable[[Ledger], None] | None = None,
    ) -> str | None:
        """Save what `operation` changes in the entries of the loaded source."""
        self._require_ready()
        files, index = self.files, self._index
        assert index is not None, "a ready journal has an index"

        def prepare() -> JournalText:
            edits = SourceEdits(files, index, self.codec.parser)
            operation(edits)
            return edits.result()

        started = time.perf_counter()
        candidate = await asyncio.to_thread(prepare)
        return await self._commit(candidate, prepared=time.perf_counter() - started, verify=verify)

    async def _change(
        self,
        operation: Callable[[SourceEdits], None],
        expected_source: str,
        verify: Callable[[Ledger], None] | None = None,
    ) -> str | None:
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        return await self._edit(operation, verify)

    def _budget_definition(
        self, account: str, occurred: date, interval: str, amount: str, currency: str
    ) -> Budget:
        self._require_ready()
        if account not in {
            *(category.id for category in self.ledger.categories),
            *(item.account for item in self.ledger.budgets),
        }:
            raise LedgerError("budget_category_error")
        return Budget(
            "",
            account,
            occurred,
            interval_name(interval),
            budget_amount(amount),
            budget_currency(currency),
        )

    async def save_budget(
        self,
        account: str,
        occurred: date,
        interval: str,
        amount: str,
        currency: str,
        expected_source: str,
        *,
        identifier: str | None = None,
    ) -> str | None:
        """New dated definitions preserve history; editing targets one captured directive."""
        budget = self._budget_definition(account, occurred, interval, amount, currency)

        def change(edits: SourceEdits) -> None:
            if identifier is None:
                edits.append(budget_text(budget), self.home_of("budget"))
                return
            entry = edits.budget(identifier)

            def update() -> None:
                entry.date = budget.date
                entry.values[0] = models.Account.from_value(budget.account)
                entry.values[1] = budget.interval
                entry.values[2] = models.Amount.from_value(budget.amount, budget.currency)

            edits.change(entry, update)

        return await self._change(change, expected_source)

    async def delete_budget(self, identifier: str, expected_source: str) -> str | None:
        def change(edits: SourceEdits) -> None:
            edits.change(edits.budget(identifier), None)

        return await self._change(change, expected_source)

    async def save_balance_check(
        self,
        account: str,
        end_of: date,
        actual: str,
        expected_source: str,
        *,
        identifier: str | None = None,
        currency: str | None = None,
    ) -> str | None:
        """Write a check that the account holds `actual` at the end of `end_of`, or change one.

        `currency` names which of an account's currencies is checked; an account that has one
        needs none.

        The check is dated the next day, as Beancount looks at the start of the day written. It is
        saved only if TextMoney's balance is exactly the amount, and only if the engine, which
        judges every later read, agrees. A new check for a day that already holds one changes that
        line.
        """
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        if self._reader_factory is codec_reader:
            raise LedgerError("balance_check_engine")
        item = next((item for item in self.ledger.accounts if item.id == account), None)
        if item is None:
            raise LedgerError("crud_missing")
        if not item.opened <= end_of <= self.today():
            raise LedgerError("balance_check_date")
        held = self.ledger.account_currencies(account)
        checked = currency if currency is not None else held[0] if len(held) == 1 else None
        if checked is None or checked not in held:
            raise LedgerError(CURRENCY_REQUIRED)
        places = dict(self.ledger.currency_precisions).get(checked, 2)
        amount = written_amount(actual, liability=item.liability, places=places)
        written_day = end_of + timedelta(days=1)
        same = on_day(self.ledger, account, checked, written_day)
        if identifier is None:
            if len(same) > 1:
                raise LedgerError("balance_check_taken")
            target = same[0].id if same else None
        else:
            if not any(
                check.id == identifier and check.account == account
                for check in self.ledger.balance_checks
            ):
                raise LedgerError("crud_missing")
            if any(check.id != identifier for check in same):
                raise LedgerError("balance_check_taken")
            target = identifier
        if RunningBalance(self.ledger, account, checked).before(written_day) != amount:
            raise LedgerError("balance_check_mismatch")

        def change(edits: SourceEdits) -> None:
            if target is None:
                edits.append(
                    balance_text(written_day, account, amount, checked), self.home_of("balance")
                )
                return
            entry = edits.balance(target)

            def update() -> None:
                if entry.date != written_day:
                    entry.date = written_day
                if entry.number != amount:
                    entry.number = amount

            edits.change(entry, update)

        def verify(candidate: Ledger) -> None:
            if not any(
                check.account == account
                and check.currency == checked
                and check.date == written_day
                and check.amount == amount
                and not check.failed
                for check in candidate.balance_checks
            ):
                logger.warning(
                    "The engine does not agree with a balance check that was to be saved"
                )
                raise LedgerError("balance_check_mismatch")

        return await self._change(change, expected_source, verify)

    async def delete_balance_check(self, identifier: str, expected_source: str) -> str | None:
        def change(edits: SourceEdits) -> None:
            edits.change(edits.balance(identifier), None)

        return await self._change(change, expected_source)

    def _new_record_date(self, value: date | None, default: date) -> date:
        result = value or default
        if not EPOCH <= result <= self.today():
            raise LedgerError("crud_record_date")
        return result

    @staticmethod
    def _move_open_date(edits: SourceEdits, identifier: str, opened: date) -> None:
        entry = edits.declaration(identifier)
        if entry.date > opened:
            edits.change(entry, lambda: setattr(entry, "date", opened))

    def expense_for_edit(self, identifier: str) -> Transaction:
        transaction = self.transaction_for_edit(identifier)
        if transaction.kind != "expense":
            raise LedgerError("crud_transaction_readonly")
        return transaction

    def transaction_for_edit(self, identifier: str) -> Transaction:
        self._require_ready()
        transaction = self.ledger.transactions_by_id.get(identifier)
        if transaction is None:
            raise LedgerError("crud_transaction_readonly")
        return self._editable(
            transaction,
            {a.id for a in self.ledger.accounts},
            {c.id for c in self.ledger.categories},
        )

    def reimbursable_expenses(self) -> tuple[Transaction, ...]:
        """Expenses a reimbursement may reference, newest first, in one pass."""
        self._require_ready()
        accounts = {a.id for a in self.ledger.accounts}
        categories = {c.id for c in self.ledger.categories}
        found: list[Transaction] = []
        for transaction in self.ledger.transactions:
            if transaction.kind != "expense":
                continue
            try:
                found.append(self._editable(transaction, accounts, categories))
            except LedgerError as exc:
                if str(exc) != "crud_transaction_readonly":
                    raise
        return tuple(sorted(found, key=lambda t: (t.date, t.id), reverse=True))

    def _editable(
        self,
        transaction: Transaction,
        accounts: set[str],
        categories: set[str],
        ledger: Ledger | None = None,
    ) -> Transaction:
        """`transaction` if the form can open it; `ledger` is the one it belongs to."""
        ledger = ledger or self.ledger
        # A transaction with an amount beyond cents, or dated after today, is shown as written and
        # never rewritten: the forms keep two decimals and dates up to today.
        if (
            transaction.kind == "padding"
            or transaction.date > self.today()
            or any(
                p.unit_price is not None
                or any(
                    value is not None and beyond_cents(value)
                    for value in (p.amount, p.total_price, p.unit_price)
                )
                for p in transaction.postings
            )
        ):
            raise LedgerError("crud_transaction_readonly")
        if transaction.kind == "transfer":
            ledger.transfer_details(transaction)
            return transaction
        if transaction.kind in {"expense", "income"}:
            ledger.cashflow_details(transaction)
            return transaction
        if transaction.kind == "reimbursement":
            details = ledger.cashflow_details(transaction)
            if any(line.account not in categories for line in details.lines):
                raise LedgerError("crud_transaction_readonly")
            return transaction
        if (
            transaction.kind not in {"expense", "income", "reimbursement", "adjustment"}
            or len(transaction.postings) != 2
            or any(p.has_price for p in transaction.postings)
        ):
            raise LedgerError("crud_transaction_readonly")
        direction = -1 if transaction.kind == "expense" else 1
        asset = [
            p for p in transaction.postings if p.account in accounts and p.amount * direction > ZERO
        ]
        root = "Income:" if transaction.kind == "income" else "Expenses:"
        expense = [
            p
            for p in transaction.postings
            if (
                p.account == ADJUSTMENTS
                if transaction.kind == "adjustment"
                else p.account in categories and p.account.startswith(root)
            )
            and p.amount * direction < ZERO
        ]
        if len(asset) != 1 or len(expense) != 1:
            raise LedgerError("crud_transaction_readonly")
        return transaction

    def _written(self, identifier: str) -> Transaction:
        """A transaction that has text in the journal, whether or not the form can open it."""
        self._require_ready()
        transaction = self.ledger.transactions_by_id.get(identifier)
        if transaction is None:
            raise LedgerError("crud_missing")
        if transaction.kind == "padding" or not identifier.startswith("source-"):
            raise LedgerError("crud_transaction_readonly")
        return transaction

    def _date_line(self, identifier: str) -> int:
        """The line of a written transaction's date line in the loaded journal, from 1.

        Its identifier names where its comments begin, which may be lines above.
        """
        index = self._index
        assert index is not None, "a ready journal has an index"
        return index.transactions[int(identifier.split("-")[1])]

    def _preview_tools(self) -> tuple[JournalCodec, JournalReader]:
        """The parser and the chosen reader that work on texts apart from the saves.

        Hold `_preview_lock` while using them.
        """
        if self._preview_codec is None:
            self._preview_codec = JournalCodec(today=self.today)
        if self._preview_reader is None:
            self._preview_reader = (
                self._preview_codec
                if self._reader_factory is codec_reader
                else self._reader_factory(self.today)
            )
        return self._preview_codec, self._preview_reader

    def _preview_read(self, files: JournalText) -> tuple[Ledger, SourceIndex]:
        ledger, index = self._preview_tools()[1].read(files.readable)
        return (
            replace(ledger, default_fee_category=self.default_fee_category),
            with_hidden(index, files),
        )

    def can_open_in_form(self, transaction: Transaction, ledger: Ledger | None = None) -> bool:
        """Whether the transaction form can show it."""
        ledger = ledger or self.ledger
        try:
            self._editable(
                transaction,
                {a.id for a in ledger.accounts},
                {c.id for c in ledger.categories},
                ledger,
            )
        except LedgerError:
            return False
        return True

    async def transaction_source(self, identifier: str) -> TransactionSource:
        """The text of one written transaction as the journal has it."""
        original = self._written(identifier)
        files, index = self.files, self._index
        assert index is not None, "a ready journal has an index"

        def find() -> str:
            with self._preview_lock:
                edits = SourceEdits(files, index, self._preview_tools()[0].parser)
                return entry_text(edits.transaction(identifier, original))

        text = await asyncio.to_thread(find)
        at = files.locate(self._date_line(identifier))
        return TransactionSource(
            identifier,
            text,
            at.line,
            self.can_open_in_form(original),
            at.file if files.multiple else None,
        )

    async def check_transaction_text(self, text: str) -> None:
        """Refuse a text that is not exactly one transaction in valid syntax; nothing else."""
        text = normalized_text(text)

        def check() -> None:
            with self._preview_lock:
                parse_transaction_text(self._preview_tools()[0].parser, text)

        try:
            await asyncio.to_thread(check)
        except LedgerError as exc:
            raise _text_refusal(exc) from None

    async def check_pasted_text(self, text: str) -> None:
        """Refuse text that is not transactions and comments in valid syntax; nothing else."""
        self._require_ready()
        leading = _leading_blank_lines(text)
        text = normalized_text(text)

        def check() -> None:
            with self._preview_lock:
                parse_transactions_text(self._preview_tools()[0].parser, text)

        try:
            await asyncio.to_thread(check)
        except LedgerError as exc:
            raise _pasted_refusal(exc, leading) from None

    async def add_transactions_text(
        self,
        text: str,
        expected_source: str,
        *,
        allow_duplicates: bool = False,
        into: str | None = None,
    ) -> tuple[str | None, int]:
        """Append the transactions `text` holds, as written, in one save. Returns backup, count.

        Nothing is written when any part is refused: the text itself, the journal with the text
        appended (read by the chosen reader, so a transaction is accepted exactly when the file
        would be), or, unless `allow_duplicates`, a transaction identical to one already in the
        journal (`PastedDuplicates`). It needs the new accounting engine. The text is never logged.
        """
        self._require_ready()
        if self._reader_factory is codec_reader:
            raise LedgerError("paste_needs_engine")
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        leading = _leading_blank_lines(text)
        text = normalized_text(text)

        def parse() -> list[str]:
            with self._preview_lock:
                entries = parse_transactions_text(self._preview_tools()[0].parser, text)
                return [transaction_fingerprint(entry) for entry in entries]

        try:
            pasted = await asyncio.to_thread(parse)
        except LedgerError as exc:
            raise _pasted_refusal(exc, leading) from None
        if not allow_duplicates:
            known = await self.fingerprints()
            if count := sum(fingerprint in known for fingerprint in pasted):
                raise PastedDuplicates(count, len(pasted))
        target = self._target(into)
        first = appended_line(self.files.text_of(target))
        file = target if self.files.multiple else None
        try:
            backup = await self._commit(self.files.appended(target, text))
        except JournalRefused as refused:
            raise self._refused_in_journal(
                refused, first, text, file=file, offset=leading
            ) from None
        logger.info("Added %d pasted transactions", len(pasted))
        return backup, len(pasted)

    def _refused_in_journal(
        self,
        refused: JournalRefused,
        line: int,
        text: str,
        *,
        file: str | None = None,
        offset: int = 0,
    ) -> TransactionTextRefused:
        """A refusal of the whole journal with `text` in place, at a line inside the text or not.

        `offset` is how many lines the shown text has above `text`.
        """
        inside = (
            refused.file in (None, file)
            and refused.line is not None
            and line <= refused.line < line + text.count("\n") + 1
        )
        return TransactionTextRefused(
            str(refused),
            reason=refused.reason,
            entry_line=(
                refused.line - line + 1 + offset if inside and refused.line is not None else None
            ),
        )

    async def transaction_draft(
        self, identifier: str, text: str, expected_source: str
    ) -> TransactionDraft:
        """Read the journal with one transaction's text replaced, and write nothing."""
        original = self._written(identifier)
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        text = normalized_text(text)
        files, index = self.files, self._index
        assert index is not None, "a ready journal has an index"
        at = files.locate(self._date_line(identifier))
        file = at.file if files.multiple else None
        await self.check_transaction_text(text)

        def build() -> tuple[JournalText, Ledger, SourceIndex]:
            with self._preview_lock:
                edits = SourceEdits(files, index, self._preview_tools()[0].parser)
                edits.replace(edits.transaction(identifier, original), text)
                candidate = edits.result()
                try:
                    return (candidate, *self._preview_read(candidate))
                except JournalRefused as refused:
                    raise _refusal_of_change(refused, files, candidate) from None

        try:
            candidate, ledger, new_index = await asyncio.to_thread(build)
        except JournalRefused as refused:
            raise self._refused_in_journal(refused, at.line, text, file=file) from None
        except LedgerError as exc:
            raise _text_refusal(exc) from None
        draft = ledger.transactions_by_id.get(identifier)
        if draft is None:
            raise LedgerError("crud_lossless")
        form_error = None
        if draft.kind != original.kind:
            form_error = "source_form_kind_changed"
        elif not self.can_open_in_form(draft, ledger):
            form_error = "source_form_unavailable"
        return TransactionDraft(
            identifier,
            text,
            files.source,
            candidate.source,
            ledger,
            new_index,
            draft,
            form_error,
            candidate,
        )

    async def save_transaction_text(
        self, identifier: str, text: str, expected_source: str
    ) -> str | None:
        """Write `text` in place of one transaction, whether or not the form can open it."""
        original = self._written(identifier)
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        text = normalized_text(text)
        at = self.files.locate(self._date_line(identifier))
        file = at.file if self.files.multiple else None
        await self.check_transaction_text(text)

        def change(edits: SourceEdits) -> None:
            edits.replace(edits.transaction(identifier, original), text)

        try:
            return await self._change(change, expected_source)
        except JournalRefused as refused:
            raise self._refused_in_journal(refused, at.line, text, file=file) from None

    def preview(self, draft: TransactionDraft | None = None) -> "JournalPreview":
        """This journal, or its read with a draft's text in place, that never writes."""
        self._require_ready()
        return JournalPreview(self, draft)

    def transfer_details(self, transaction: Transaction) -> TransferDetails:
        return self.ledger.transfer_details(transaction)

    @staticmethod
    def _with_fee_category(
        ledger: Ledger, fee: Decimal, category_id: str, day: date, name: str
    ) -> tuple[Ledger, str]:
        if (
            fee
            and category_id == BANK_FEES
            and not any(c.id == BANK_FEES for c in ledger.categories)
        ):
            category = Category(BANK_FEES, display_name(name), day)
            return replace(ledger, categories=(*ledger.categories, category)), open_category(
                category
            )
        return ledger, ""

    async def edit_expense(
        self,
        identifier: str,
        account: str,
        category: str,
        amount: str,
        payee: str,
        occurred: str,
        timestamp: str,
        description: str,
        expected_source: str,
    ) -> str | None:
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        self.expense_for_edit(identifier)
        return await self.edit_transaction(
            identifier,
            account,
            category,
            amount,
            payee,
            occurred,
            timestamp,
            description,
            expected_source,
        )

    async def edit_transaction(
        self,
        identifier: str,
        account: str,
        category: str,
        amount: str,
        payee: str,
        occurred: str,
        timestamp: str,
        description: str,
        expected_source: str,
        *,
        fee: str | None = None,
        fee_category: str | None = None,
        fee_mode: str = "added",
        default_fee_name: str = "Bank fees",
        lines: Sequence[tuple[str, str]] | None = None,
        fees: FeeRule = DEFAULT_FEE_RULE,
        currency: str | None = None,
    ) -> str | None:
        """Edit an expense, income or refund; ``lines`` splits it.

        ``amount`` is what the account moves. ``fees`` must be the rule the editing form
        used to open the transaction. A refund linked to an expense may only use that
        expense's categories or its own current ones. Without ``currency`` the
        transaction keeps its currency where the account takes it, else it takes the
        account's only currency.
        """
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        original = self.transaction_for_edit(identifier)
        if currency is None:
            currency = self._kept_currency(account, original)
        split_kinds = {"expense", "income", "reimbursement"}
        if lines is not None and original.kind not in split_kinds:
            raise LedgerError("crud_transaction_readonly")
        try:
            day = date.fromisoformat(occurred)
            stamp = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise LedgerError("crud_datetime") from exc
        description = description_text(description)
        ledger = replace(
            self.ledger,
            transactions=tuple(t for t in self.ledger.transactions if t.id != identifier),
        )
        original_details = (
            self.ledger.cashflow_details(original, fees) if original.kind in split_kinds else None
        )
        fee_amount = (
            money(fee) if fee is not None else original_details.fee if original_details else ZERO
        )
        if original.kind == "reimbursement":
            if fee_amount:
                raise LedgerError("commission_amount")
            self._check_refund_categories(
                original,
                original_details,
                {name for name, _ in lines} if lines is not None else {category},
                fees,
            )
        fee_category = fee_category or (
            original_details.fee_category if original_details else BANK_FEES
        )
        ledger, addition = self._with_fee_category(
            ledger, fee_amount, fee_category, day, default_fee_name
        )
        if lines is not None:
            split_lines = [ExpenseLine(name, money(value)) for name, value in lines]
            if lines_remaining(
                money(amount), fee_amount, (line.amount for line in split_lines), original.kind
            ):
                raise LedgerError("split_unassigned")
            if original.kind == "reimbursement":
                updated = ledger.reimbursement_lines(
                    account,
                    split_lines,
                    payee,
                    day,
                    stamp,
                    identifier,
                    today=self.today(),
                    currency=currency,
                )
            else:
                build = ledger.expense_lines if original.kind == "expense" else ledger.income_lines
                updated = build(
                    account,
                    split_lines,
                    payee,
                    day,
                    stamp,
                    identifier,
                    today=self.today(),
                    fee=fee_amount,
                    fee_category=fee_category,
                    currency=currency,
                )
        elif original.kind == "expense":
            updated = ledger.expense(
                account,
                category,
                money(amount),
                payee,
                day,
                stamp,
                identifier,
                today=self.today(),
                fee=fee_amount,
                fee_category=fee_category,
                fee_mode=fee_mode,
                currency=currency,
            )
        else:
            updated = ledger.incoming(
                account,
                category,
                money(amount),
                payee,
                day,
                stamp,
                identifier,
                original.kind,
                today=self.today(),
                fee=fee_amount,
                fee_category=fee_category,
                fee_mode=fee_mode,
                currency=currency,
            )

        def edit(edits: SourceEdits) -> None:
            entry = edits.transaction(original.id, original)
            # One written posting per posting of the transaction, as a left-out amount may
            # make a line stand for several postings or none.
            old_postings = edits.postings(original.id, entry)
            asset = next(
                p for p in old_postings if p.account in {a.id for a in self.ledger.accounts}
            )
            # Roles follow posting order even when both expense accounts are identical.
            pairs = list(zip(original.postings, old_postings, strict=True))
            old_fee = next(
                (
                    node
                    for posting, node in pairs
                    if original_details and posting is original_details.commission
                ),
                None,
            )
            new_asset = next(p for p in updated.postings if p.account == account)
            if original_details:
                body = updated.postings[: len(updated.postings) - (1 if fee_amount else 0)]
                new_lines = [p for p in body if p is not new_asset]
                line_nodes = [
                    node
                    for posting, node in pairs
                    if any(posting is line for line in original_details.lines)
                ]
                roles = [(asset, new_asset)]
            else:
                new_lines = ()
                line_nodes = []
                primary = next(p for p in old_postings if p is not asset and p is not old_fee)
                roles = [
                    (asset, new_asset),
                    (primary, next(p for p in updated.postings if p.account == category)),
                ]

            def update() -> None:
                entry.date = updated.date
                entry.payee = updated.payee or None
                entry.narration = description
                if updated.timestamp != original.timestamp or updated.date != original.date:
                    entry.meta["time"] = transaction_time(updated.timestamp)
                for node, posting in roles:
                    _assign(node, posting)
                drop_fee = False
                new_fee: models.Posting | None = None
                if fee_amount:
                    if old_fee is None:
                        new_fee = models.Posting.from_value(
                            fee_category, fee_amount, new_asset.currency
                        )
                    else:
                        old_fee.account, old_fee.number, old_fee.currency = (
                            fee_category,
                            fee_amount,
                            new_asset.currency,
                        )
                elif old_fee is not None:
                    if old_fee.meta or old_fee.inline_comment:
                        old_fee.number, old_fee.currency = ZERO, new_asset.currency
                    else:
                        drop_fee = True
                if not line_nodes:
                    if new_fee is not None:
                        entry.postings.append(new_fee)
                    elif drop_fee and old_fee is not None:
                        entry.postings.remove(old_fee)
                    return
                desired = _arranged_lines(
                    list(entry.postings),
                    [node for node in line_nodes if node.number != ZERO],
                    new_lines,
                    new_asset.currency,
                    old_fee if drop_fee else None,
                )
                if new_fee is not None:
                    desired.append(new_fee)
                _arrange(entry.postings, desired)

            edits.change(entry, update)
            if addition:
                edits.append(addition, edits.file_of(entry))

        return await self._change(edit, expected_source)

    def _kept_currency(self, account: str, original: Transaction) -> str | None:
        """The currency an edited transaction keeps; ``None`` if the account does not take it."""
        item = next((a for a in self.ledger.accounts if a.id == account), None)
        ids = {a.id for a in self.ledger.accounts}
        posting = next((p for p in original.postings if p.account in ids), None)
        if item is None or posting is None or not item.allows(posting.currency):
            return None
        return posting.currency

    def _check_refund_categories(
        self,
        refund: Transaction,
        details: CashflowDetails | None,
        chosen: set[str],
        fees: FeeRule,
    ) -> None:
        """A linked refund keeps to its expense's categories, plus the ones it already has."""
        if refund.related_expense is None or details is None:
            return
        linked = self.ledger.transactions_by_id.get(refund.related_expense)
        if linked is None:
            return
        allowed = {
            line.account for line in self.ledger.cashflow_details(linked, fees).visible_lines
        }
        allowed |= {line.account for line in details.lines}
        if not chosen <= allowed:
            raise LedgerError("incoming_reference")

    async def delete_expense(self, identifier: str, expected_source: str) -> str | None:
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        self.expense_for_edit(identifier)
        return await self.delete_transaction(identifier, expected_source)

    async def delete_transaction(self, identifier: str, expected_source: str) -> str | None:
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        original = self.transaction_for_edit(identifier)
        return await self._change(
            lambda edits: edits.change(edits.transaction(identifier, original), None),
            expected_source,
        )

    async def set_operating_currencies(self, currencies: str, expected_source: str) -> str | None:
        values = tuple(dict.fromkeys(journal_currency(c) for c in currencies.split()))
        if not values:
            raise LedgerError("crud_currencies")

        def edit(edits: SourceEdits) -> None:
            entries = edits.options("operating_currency")
            for index, entry in enumerate(entries):
                if index < len(values):

                    def update(entry=entry, value=values[index]) -> None:
                        entry.value = value

                    edits.change(entry, update)
                else:
                    edits.change(entry, None)
            for value in values[len(entries) :]:
                edits.append(
                    render(models.Option.from_value("operating_currency", value)),
                    self.home_of("operating_currency"),
                )

        return await self._change(edit, expected_source)

    def opening_balance(self, identifier: str) -> Decimal:
        openings = [
            t
            for t in self.ledger.transactions
            if t.kind == "opening" and any(p.account == identifier for p in t.postings)
        ]
        if len(openings) > 1:
            raise LedgerError("crud_opening_complex")
        if not openings:
            return ZERO
        transaction = openings[0]
        if len(transaction.postings) != 2 or {p.account for p in transaction.postings} != {
            identifier,
            EQUITY,
        }:
            raise LedgerError("crud_opening_complex")
        amount = next(p.amount for p in transaction.postings if p.account == identifier)
        if beyond_cents(amount) or transaction.date > self.today():
            raise LedgerError("crud_opening_complex")
        account = next(a for a in self.ledger.accounts if a.id == identifier)
        return -amount if account.liability else amount

    async def edit_account(
        self,
        identifier: str,
        name: str,
        opening: str | None,
        active: bool,
        expected_source: str,
        *,
        opening_date: date | None = None,
    ) -> str | None:
        account = next((a for a in self.ledger.accounts if a.id == identifier), None)
        if account is None:
            raise LedgerError("crud_missing")
        label = display_name(name)
        balance = None if opening is None else money(opening)
        old_balance = None if opening is None else self.opening_balance(identifier)
        if balance is not None and account.liability:
            balance = -balance
            old_balance = -old_balance if old_balance is not None else None

        def edit(edits: SourceEdits) -> None:
            entry = edits.declaration(identifier)

            def update() -> None:
                entry.meta["name"] = label
                if not active or "textmoney-active" in entry.meta:
                    entry.meta["textmoney-active"] = active

            edits.change(entry, update)
            if balance is None:
                return
            opening_transaction = next(
                (
                    t
                    for t in self.ledger.transactions
                    if t.kind == "opening" and any(p.account == identifier for p in t.postings)
                ),
                None,
            )
            effective_date = None
            needs_new_opening = (
                opening_transaction is None and balance != old_balance and balance != ZERO
            )
            if opening_date is not None and (opening_transaction is not None or needs_new_opening):
                effective_date = self._new_record_date(opening_date, self.today())
            elif needs_new_opening:
                effective_date = self._new_record_date(None, self.today())
            date_changed = (
                opening_transaction is not None
                and effective_date is not None
                and effective_date != opening_transaction.date
            )
            if balance == old_balance and not date_changed:
                return
            if effective_date is not None and effective_date < account.opened:
                raise LedgerError("crud_opening_before_account")
            if effective_date is not None and account.closed_by(effective_date):
                raise LedgerError(CLOSED_REASON)
            if opening_transaction is not None:
                if effective_date is not None and self.ledger.equity_opened is not None:
                    self._move_open_date(edits, EQUITY, effective_date)
                transaction = edits.transaction(opening_transaction.id, opening_transaction)
                opening_nodes = edits.postings(opening_transaction.id, transaction)
                opening_amount = balance

                def update_opening() -> None:
                    if effective_date is not None:
                        transaction.date = effective_date
                    for posting in opening_nodes:
                        posting.number = (
                            opening_amount if posting.account == identifier else -opening_amount
                        )
                        if posting.currency is None and account.single_currency is not None:
                            posting.currency = account.single_currency

                edits.change(transaction, update_opening)
                return
            if balance == old_balance:
                return
            effective_date = self._new_record_date(effective_date, self.today())
            if effective_date < account.opened:
                raise LedgerError("crud_opening_before_account")
            if account.closed_by(effective_date):
                raise LedgerError(CLOSED_REASON)
            if self.ledger.equity_opened is None:
                edits.append(equity_declaration(effective_date), edits.file_of(entry))
            else:
                self._move_open_date(edits, EQUITY, effective_date)
            if account.single_currency is None:
                raise LedgerError("crud_opening_complex")
            if not self.ledger.equity_allows(EQUITY, account.single_currency):
                raise LedgerError(CURRENCY_NOT_ALLOWED)
            edits.append(
                transaction_text(
                    Transaction(
                        str(uuid4()),
                        effective_date,
                        datetime.now().astimezone().isoformat(),
                        "",
                        "Opening balance",
                        (
                            Posting(identifier, balance, account.single_currency),
                            Posting(EQUITY, -balance, account.single_currency),
                        ),
                        "opening",
                    )
                ),
                edits.file_of(entry),
            )

        return await self._change(edit, expected_source)

    async def edit_category(
        self,
        identifier: str,
        name: str,
        active: bool,
        expected_source: str,
        *,
        opened: date | None = None,
    ) -> str | None:
        label = display_name(name)

        def edit(edits: SourceEdits) -> None:
            entry = edits.declaration(identifier)
            if not identifier.startswith(("Expenses:", "Income:")):
                raise LedgerError("crud_missing")
            effective_opened = entry.date
            if opened is not None and opened != entry.date:
                effective_opened = self._new_record_date(opened, entry.date)
            if effective_opened != entry.date:
                parent_id = identifier.rpartition(":")[0]
                if any(
                    category.id == parent_id and effective_opened < category.opened
                    for category in self.ledger.categories
                ):
                    raise LedgerError("crud_category_before_parent")
                if any(
                    category.id.startswith(identifier + ":") and effective_opened > category.opened
                    for category in self.ledger.categories
                ):
                    raise LedgerError("crud_category_after_child")
                if any(
                    category.id == identifier
                    and category.closed is not None
                    and effective_opened > category.closed
                    for category in self.ledger.categories
                ):
                    raise LedgerError("crud_opened_after_close")

            def update() -> None:
                entry.meta["name"] = label
                if not active or "textmoney-active" in entry.meta:
                    entry.meta["textmoney-active"] = active
                if opened is not None:
                    entry.date = effective_opened

            edits.change(entry, update)

        return await self._change(edit, expected_source)

    @property
    def category_migration_available(self) -> bool:
        return isinstance(self.storage.folder, AtomicFolder)

    async def plan_category_migration(
        self, identifier: str, target: str, expected_source: str
    ) -> CategoryMigration:
        self._require_ready()
        if not self.category_migration_available:
            raise StorageError("category_migration_atomic_required")
        if self.source != expected_source:
            raise ConflictError("crud_stale")

        files, index = self.files, self._index
        assert index is not None, "a ready journal has an index"
        budgets = self.ledger.budgets

        def prepare() -> CategoryMigration:
            started = time.perf_counter()
            plan, candidate = self._category_plan(files, index, budgets, identifier, target)
            if len(plan.files) > 1:
                raise KeyedError("category_move_files")
            checked = time.perf_counter()
            self._parse(candidate)
            logger.info(
                "Category move reviewed in %.2f s (changes %.2f s, check %.2f s)",
                time.perf_counter() - started,
                checked - started,
                time.perf_counter() - checked,
            )
            return plan

        return await asyncio.to_thread(prepare)

    def _category_plan(
        self,
        files: JournalText,
        index: SourceIndex,
        budgets: Sequence[Budget],
        identifier: str,
        target: str,
    ) -> tuple[CategoryMigration, JournalText]:
        """The move of one category branch; only the entries that name it are parsed."""
        edits = SourceEdits(files, index, self.codec.parser)
        return category_migration(edits, budgets, identifier, target)

    async def migrate_category(self, plan: CategoryMigration) -> str | None:
        self._require_ready()
        if not self.category_migration_available:
            raise StorageError("category_migration_atomic_required")
        if self.source != plan.source:
            raise ConflictError("crud_stale")
        index = self._index
        assert index is not None, "a ready journal has an index"
        budgets = self.ledger.budgets
        started = time.perf_counter()
        # The reader checks the candidate once, in `_commit`, before anything is written.
        reviewed, candidate = await asyncio.to_thread(
            self._category_plan, self.files, index, budgets, plan.original, plan.target
        )
        if reviewed != plan:
            raise ConflictError("crud_stale")
        backup = await self._commit(
            candidate, require_atomic=True, prepared=time.perf_counter() - started
        )
        self.default_fee_category = migrated_category(
            self.default_fee_category, plan.original, plan.target
        )
        self.ledger = replace(self.ledger, default_fee_category=self.default_fee_category)
        return backup

    async def delete_account(self, identifier: str, expected_source: str) -> str | None:
        return await self._delete_declaration(identifier, expected_source, category=False)

    async def set_default_fee_category(self, identifier: str | None, expected_source: str) -> None:
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        implicit = identifier == BANK_FEES and not any(
            c.id == BANK_FEES for c in self.ledger.categories
        )
        if (
            identifier is not None
            and not implicit
            and (
                not identifier.startswith("Expenses:")
                or not self.ledger.category_active(identifier)
            )
        ):
            raise LedgerError("incoming_category")

        self.default_fee_category = identifier or ""
        if self.ledger.default_fee_category != self.default_fee_category:
            self.ledger = replace(self.ledger, default_fee_category=self.default_fee_category)

    async def delete_category(self, identifier: str, expected_source: str) -> str | None:
        return await self._delete_declaration(identifier, expected_source, category=True)

    async def _delete_declaration(
        self, identifier: str, expected_source: str, *, category: bool
    ) -> str | None:
        allowed = self.ledger.categories if category else self.ledger.accounts
        if identifier not in {item.id for item in allowed}:
            raise LedgerError("crud_missing")
        if category and any(c.id.startswith(identifier + ":") for c in self.ledger.categories):
            raise LedgerError("crud_children")
        # Even an opening entry is history: use deactivation rather than discarding it.
        if any(p.account == identifier for t in self.ledger.transactions for p in t.postings):
            raise LedgerError("crud_has_history")

        def edit(edits: SourceEdits) -> None:
            entry = edits.declaration(identifier)
            if edits.referenced(identifier, entry):
                raise LedgerError("crud_referenced")
            edits.change(entry, None)

        return await self._change(edit, expected_source)

    async def create_account(
        self,
        identifier: str,
        name: str,
        currency: str,
        opening: str = "",
        *,
        root: str = "Assets",
        opened: date | None = None,
        opening_date: date | None = None,
    ) -> str | None:
        self._require_ready()
        if root not in {"Assets", "Liabilities"}:
            raise LedgerError("transfer_accounts")
        opened = self._new_record_date(opened, self.today())
        account = Account(
            account_path(identifier, root),
            display_name(name),
            (journal_currency(currency),),
            opened,
        )
        declared = {item.id for item in (*self.ledger.accounts, *self.ledger.categories)}
        declared.update({EQUITY, ADJUSTMENTS})
        if account.id in declared:
            raise LedgerError("That technical account ID already exists.")
        balance = money(opening.strip() or "0")
        if account.liability:
            balance = -balance
        opening_date = self._new_record_date(opening_date, opened) if balance != ZERO else opened
        if balance != ZERO and opening_date < opened:
            raise LedgerError("crud_opening_before_account")
        additions = [open_account(account)]
        move_equity = False
        code = journal_currency(currency)
        if balance != ZERO and not self.ledger.equity_allows(EQUITY, code):
            raise LedgerError(CURRENCY_NOT_ALLOWED)
        if code not in self.ledger.operating_currencies:
            additions.insert(0, render(models.Option.from_value("operating_currency", code)))
        if balance != ZERO:
            if self.ledger.equity_opened is None:
                additions.append(equity_declaration(opening_date))
            elif self.ledger.equity_opened > opening_date:
                move_equity = True
            additions.append(
                transaction_text(
                    Transaction(
                        str(uuid4()),
                        opening_date,
                        datetime.now().astimezone().isoformat(),
                        "",
                        "Opening balance",
                        (
                            Posting(account.id, balance, code),
                            Posting(EQUITY, -balance, code),
                        ),
                        "opening",
                    )
                )
            )

        def edit(edits: SourceEdits) -> None:
            if move_equity:
                self._move_open_date(edits, EQUITY, opening_date)
            edits.append("\n".join(additions), self.home_of("account"))

        return await self._edit(edit)

    async def create_category(
        self,
        identifier: str,
        name: str,
        *,
        root: str = "Expenses",
        opened: date | None = None,
    ) -> str | None:
        self._require_ready()
        if root not in {"Expenses", "Income"}:
            raise LedgerError("incoming_category")
        opened = self._new_record_date(opened, self.today())
        path = account_path(identifier, root)
        categories = {c.id: c for c in self.ledger.categories}
        existing = set(categories)
        if path in existing or path in {account.id for account in self.ledger.accounts}:
            raise LedgerError("That category already exists.")
        label = display_name(name)
        parts = path.split(":")
        additions = []
        for parent in categories.values():
            if path.startswith(parent.id + ":") and opened < parent.opened:
                raise LedgerError("crud_category_before_parent")
        for length in range(2, len(parts) + 1):
            current = ":".join(parts[:length])
            if current not in existing:
                additions.append(
                    open_category(
                        Category(current, label if current == path else parts[length - 1], opened)
                    )
                )
        return await self._save("\n".join(additions), self.home_of("category"))

    def setup_text(self, plan: SetupPlan, timestamp: str) -> str:
        """The complete first journal for an assistant plan, built by the ordinary renderers."""
        self._require_ready()
        if self.source:
            raise LedgerError("setup_journal_not_empty")
        sections = [
            [render(models.Option.from_value("operating_currency", c)) for c in plan.currencies],
            [open_account(account) for account, _balance in plan.accounts],
            [open_category(category) for category in plan.categories],
        ]
        openings = [(account, balance) for account, balance in plan.accounts if balance != ZERO]
        if openings:
            sections[1].append(equity_declaration(plan.start))
            sections.extend(
                [
                    transaction_text(
                        Transaction(
                            str(uuid4()),
                            plan.start,
                            timestamp,
                            "",
                            "Opening balance",
                            (
                                Posting(account.id, signed, account.currencies[0]),
                                Posting(EQUITY, -signed, account.currencies[0]),
                            ),
                            "opening",
                        )
                    )
                ]
                for account, balance in openings
                for signed in [-balance if account.liability else balance]
            )
        blocks = ["\n".join(entry.strip("\n") for entry in section) for section in sections]
        return "\n\n".join(block for block in blocks if block) + "\n"

    async def create_setup(self, candidate: str, expected_source: str) -> str | None:
        """Write the assistant's journal, only over a missing or zero-byte file."""
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        if self.source:
            raise LedgerError("setup_journal_not_empty")
        return await self._commit(JournalText.single(candidate, self.files.parts[0].name))

    async def add_incoming(
        self,
        account: str,
        category: str,
        amount: str,
        payee: str,
        occurred: str,
        kind: str,
        description: str = "",
        timestamp: str | None = None,
        related_expense: str | None = None,
        expected_source: str | None = None,
        *,
        fee: str = "0",
        fee_category: str = BANK_FEES,
        fee_mode: str = "added",
        default_fee_name: str = "Bank fees",
        lines: Sequence[tuple[str, str]] | None = None,
        fees: FeeRule = DEFAULT_FEE_RULE,
        currency: str | None = None,
        into: str | None = None,
    ) -> str | None:
        """Add an income or special receipt; ``lines`` splits an income or a refund.

        ``amount`` is what arrives. ``fees`` must be the rule the form used to read a linked
        expense, so the categories it offered are the ones accepted here. A refund of an
        expense is in that expense's currency.
        """
        self._require_ready()
        if expected_source is not None and expected_source != self.source:
            raise ConflictError("crud_stale")
        if lines is not None and kind not in {"income", "reimbursement"}:
            raise LedgerError("incoming_category")
        if lines is not None and kind == "income" and related_expense is not None:
            raise LedgerError("incoming_reference")
        try:
            day = date.fromisoformat(occurred)
            stamp = (
                datetime.now().astimezone()
                if timestamp is None
                else datetime.fromisoformat(timestamp)
            )
        except ValueError as exc:
            raise LedgerError("crud_datetime") from exc
        original: Transaction | None = None
        if related_expense is not None:
            if kind != "reimbursement":
                raise LedgerError("incoming_reference")
            original = self.expense_for_edit(related_expense)
            original_lines = self.ledger.cashflow_details(original, fees).visible_lines
            receiving = next((a for a in self.ledger.accounts if a.id == account), None)
            offered = {line.account for line in original_lines}
            chosen = {name for name, _ in lines} if lines is not None else {category}
            if (
                not chosen <= offered
                or receiving is None
                or not receiving.allows(original_lines[0].currency)
                or currency not in {None, original_lines[0].currency}
                or day < original.date
            ):
                raise LedgerError("incoming_reference")
            currency = original_lines[0].currency
        ledger = self.ledger
        fee_amount = money(fee)
        ledger, fee_declaration = self._with_fee_category(
            ledger, fee_amount, fee_category, day, default_fee_name
        )
        addition = ""
        move_adjustments = False
        if kind == "adjustment" and ledger.adjustments_opened is None:
            ledger = replace(ledger, adjustments_opened=day)
            addition = render(models.Open.from_value(day, ADJUSTMENTS, [])) + "\n"
        elif (
            kind == "adjustment"
            and ledger.adjustments_opened is not None
            and ledger.adjustments_opened > day
        ):
            move_adjustments = True
            ledger = replace(ledger, adjustments_opened=day)
        if lines is None:
            transaction = ledger.incoming(
                account,
                category,
                money(amount),
                payee,
                day,
                stamp,
                str(uuid4()),
                kind,
                today=self.today(),
                fee=fee_amount,
                fee_category=fee_category,
                fee_mode=fee_mode,
                currency=currency,
            )
        else:
            split_lines = [ExpenseLine(name, money(value)) for name, value in lines]
            if kind == "reimbursement" and fee_amount:
                raise LedgerError("commission_amount")
            if lines_remaining(
                money(amount), fee_amount, (item.amount for item in split_lines), kind
            ):
                raise LedgerError("split_unassigned")
            if kind == "reimbursement":
                transaction = ledger.reimbursement_lines(
                    account,
                    split_lines,
                    payee,
                    day,
                    stamp,
                    str(uuid4()),
                    today=self.today(),
                    currency=currency,
                )
            else:
                transaction = ledger.income_lines(
                    account,
                    split_lines,
                    payee,
                    day,
                    stamp,
                    str(uuid4()),
                    today=self.today(),
                    fee=fee_amount,
                    fee_category=fee_category,
                    currency=currency,
                )
        transaction = replace(
            transaction, narration=description_text(description), related_expense=related_expense
        )
        target = self._target(into)

        def edit(edits: SourceEdits) -> None:
            added = transaction
            if move_adjustments:
                self._move_open_date(edits, ADJUSTMENTS, day)
            if related_expense is not None:
                assert original is not None
                entry = edits.transaction(related_expense, original)
                link = (
                    next(
                        (
                            link
                            for link in entry.links
                            if not any(
                                other.id != related_expense
                                and other.kind == "expense"
                                and link in other.links
                                for other in self.ledger.transactions
                            )
                        ),
                        None,
                    )
                    or f"textmoney-{uuid4()}"
                )
                if link not in entry.links:
                    edits.change(entry, lambda: entry.links.append(link))
                added = replace(added, links=(link,))
            edits.append(
                addition
                + (fee_declaration + "\n" if fee_declaration else "")
                + transaction_text(added),
                target,
            )

        return await self._edit(edit)

    async def save_transfer(
        self,
        source_account: str,
        destination: str,
        amount: str,
        fee: str,
        fee_category: str,
        fee_mode: str,
        occurred: str,
        timestamp: str,
        description: str,
        payee: str,
        expected_source: str,
        *,
        identifier: str | None = None,
        default_fee_name: str = "Bank fees",
        destination_amount: str | None = None,
        fee_currency: str | None = None,
        currency: str | None = None,
        destination_currency: str | None = None,
        into: str | None = None,
    ) -> str | None:
        """Add a transfer, `into` a file of the journal, or change the one `identifier` names."""
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        original = self.transaction_for_edit(identifier) if identifier else None
        if original and original.kind != "transfer":
            raise LedgerError("crud_transaction_readonly")
        if original is not None:
            # An edit keeps the currencies of each side where its account still takes them.
            kept = self.transfer_details(original)
            accounts = {a.id: a for a in self.ledger.accounts}
            if currency is None and (a := accounts.get(source_account)) is not None:
                currency = kept.source.currency if a.allows(kept.source.currency) else None
            if destination_currency is None and (b := accounts.get(destination)) is not None:
                destination_currency = (
                    kept.target.currency if b.allows(kept.target.currency) else None
                )
        try:
            day, stamp = date.fromisoformat(occurred), datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise LedgerError("crud_datetime") from exc
        fee_amount = money(fee or "0")
        ledger = replace(
            self.ledger,
            transactions=tuple(t for t in self.ledger.transactions if t.id != identifier),
        )
        ledger, addition = self._with_fee_category(
            ledger, fee_amount, fee_category, day, default_fee_name
        )
        updated = ledger.transfer(
            source_account,
            destination,
            money(amount),
            fee_amount,
            fee_category,
            fee_mode,
            day,
            stamp,
            identifier or str(uuid4()),
            today=self.today(),
            destination_amount=money(destination_amount)
            if destination_amount is not None
            else None,
            fee_currency=fee_currency,
            currency=currency,
            destination_currency=destination_currency,
        )
        updated = replace(
            updated,
            narration=description_text(description),
            payee=display_name(payee) if payee.strip() else "",
        )
        if original is None:
            return await self._save(addition + "\n" + transaction_text(updated), into)

        def edit(edits: SourceEdits) -> None:
            entry = edits.transaction(original.id, original)
            details = self.transfer_details(original)
            old_postings = edits.postings(original.id, entry)
            # `transfer_details` hands out the transaction's own postings.
            old_source = next(
                node
                for posting, node in zip(original.postings, old_postings, strict=True)
                if posting is details.source
            )
            fees = [p for p in old_postings if p.account.startswith("Expenses:")]
            extra = [
                p
                for p in old_postings
                if p.account == details.source.account and p is not old_source
            ]
            roles: list[models.Posting | None] = [
                old_source,
                next(p for p in old_postings if p.account == details.target.account),
                fees[0] if fees else None,
                extra[0] if extra else None,
            ]

            def update() -> None:
                entry.date = updated.date
                entry.payee = updated.payee or None
                entry.narration = updated.narration
                if updated.timestamp != original.timestamp or updated.date != original.date:
                    entry.meta["time"] = transaction_time(updated.timestamp)
                exchange = any(p.total_price is not None for p in updated.postings)
                for index, posting in enumerate(updated.postings):
                    number = posting.amount.quantize(Decimal(".01")) if exchange else posting.amount
                    node = roles[index]
                    if node is not None:
                        node.account, node.number, node.currency = (
                            posting.account,
                            number,
                            posting.currency,
                        )
                        node.price = (
                            models.TotalPrice.from_value(
                                posting.total_price.quantize(Decimal(".01")), posting.price_currency
                            )
                            if posting.total_price is not None
                            else None
                        )
                    else:
                        entry.postings.append(
                            models.Posting.from_value(
                                posting.account,
                                number,
                                posting.currency,
                                price=models.TotalPrice.from_value(
                                    posting.total_price.quantize(Decimal(".01")),
                                    posting.price_currency,
                                )
                                if posting.total_price is not None
                                else None,
                            )
                        )
                for index, node in enumerate(roles[len(updated.postings) :], len(updated.postings)):
                    if node is None:
                        continue
                    if node.meta or node.inline_comment:
                        node.number = ZERO
                        node.currency = updated.postings[0].currency
                        node.price = None
                        if index == 3:
                            node.account = updated.postings[0].account
                    else:
                        entry.postings.remove(node)

            edits.change(entry, update)
            if addition:
                edits.append(addition, edits.file_of(entry))

        return await self._change(edit, expected_source)

    async def add_expense(
        self,
        account: str,
        category: str,
        amount: str,
        payee: str,
        occurred: str,
        description: str = "Expense",
        timestamp: str | None = None,
        *,
        fee: str = "0",
        fee_category: str = BANK_FEES,
        fee_mode: str = "added",
        default_fee_name: str = "Bank fees",
        lines: Sequence[tuple[str, str]] | None = None,
        currency: str | None = None,
        into: str | None = None,
    ) -> str | None:
        """Add an expense; ``lines`` splits it by category, ``amount`` being the total."""
        self._require_ready()
        try:
            day = date.fromisoformat(occurred)
            stamp = (
                datetime.now().astimezone()
                if timestamp is None
                else datetime.fromisoformat(timestamp)
            )
        except ValueError as exc:
            raise LedgerError("Date must be YYYY-MM-DD.") from exc
        fee_amount = money(fee)
        ledger, addition = self._with_fee_category(
            self.ledger, fee_amount, fee_category, day, default_fee_name
        )
        if lines is None:
            transaction = ledger.expense(
                account,
                category,
                money(amount),
                payee,
                day,
                stamp,
                str(uuid4()),
                today=self.today(),
                fee=fee_amount,
                fee_category=fee_category,
                fee_mode=fee_mode,
                currency=currency,
            )
        else:
            expense_lines = [ExpenseLine(name, money(value)) for name, value in lines]
            if lines_remaining(money(amount), fee_amount, (item.amount for item in expense_lines)):
                raise LedgerError("split_unassigned")
            transaction = ledger.expense_lines(
                account,
                expense_lines,
                payee,
                day,
                stamp,
                str(uuid4()),
                today=self.today(),
                fee=fee_amount,
                fee_category=fee_category,
                currency=currency,
            )
        description = description_text(description)
        return await self._save(
            (addition + "\n" if addition else "")
            + transaction_text(replace(transaction, narration=description)),
            into,
        )

    async def save_ordinary_batch(
        self,
        rows: Sequence[OrdinaryTransactionDraft],
        expected_source: str,
        *,
        into: str | None = None,
    ) -> str | None:
        """Validate and save ordinary expense/income rows with one journal write.

        Validation failures carry 1-based row indexes. A failed or uncertain write
        invalidates the journal until it is reloaded; the captured source baseline
        then prevents retrying a batch that was already committed.
        """
        self._require_ready()
        if expected_source != self.source:
            raise ConflictError("crud_stale")
        transactions = self._prepare_ordinary_batch(rows)
        addition = "\n".join(transaction_text(transaction) for transaction in transactions)
        return await self._commit(self.files.appended(self._target(into), addition))

    def validate_ordinary_batch(self, rows: Sequence[OrdinaryTransactionDraft]) -> None:
        """Validate rows against the loaded ledger without writing or mutating journal state.

        Failures carry 1-based indexes into the supplied sequence. Saving must
        still validate again and check its captured source against storage.
        """
        self._require_ready()
        self._prepare_ordinary_batch(rows)

    def _prepare_ordinary_batch(
        self, rows: Sequence[OrdinaryTransactionDraft]
    ) -> list[Transaction]:
        if not rows:
            raise LedgerError("Add at least one transaction.")

        ledger = self.ledger
        transactions: list[Transaction] = []
        errors: list[OrdinaryBatchRowError] = []
        for index, row in enumerate(rows, start=1):
            try:
                if row.kind not in {"expense", "income"}:
                    raise LedgerError("Only ordinary expenses and income are supported.")
                try:
                    occurred = date.fromisoformat(row.occurred)
                except ValueError as exc:
                    raise LedgerError("Date must be YYYY-MM-DD.") from exc
                try:
                    timestamp = datetime.fromisoformat(row.timestamp)
                except ValueError as exc:
                    raise LedgerError("crud_datetime") from exc
                amount = money(row.amount)
                if row.kind == "expense":
                    transaction = ledger.expense(
                        row.account,
                        row.category,
                        amount,
                        row.payee,
                        occurred,
                        timestamp,
                        str(uuid4()),
                        today=self.today(),
                    )
                else:
                    transaction = ledger.incoming(
                        row.account,
                        row.category,
                        amount,
                        row.payee,
                        occurred,
                        timestamp,
                        str(uuid4()),
                        "income",
                        today=self.today(),
                    )
                transaction = replace(transaction, narration=description_text(row.description))
            except LedgerError as exc:
                errors.append(OrdinaryBatchRowError(index, str(exc)))
                continue

            transactions.append(transaction)
            ledger = replace(ledger, transactions=(*ledger.transactions, transaction))

        if errors:
            raise OrdinaryBatchValidationError(tuple(errors))
        return transactions


class _ClosedFolder:
    """The folder of a preview: any use is a bug, not a missing file."""

    @staticmethod
    def _refuse() -> RuntimeError:
        return RuntimeError("a preview never touches storage")

    async def status(self) -> str:
        raise self._refuse()

    async def read(self) -> bytes | None:
        raise self._refuse()

    async def backup(self, data: bytes) -> str:
        raise self._refuse()

    async def write(self, data: bytes, *, expected_hash: str | None) -> None:
        raise self._refuse()

    async def commit_backup(self, path: str) -> str:
        raise self._refuse()

    async def list_backups(self) -> list[BackupEntry]:
        raise self._refuse()

    async def delete_backup(self, entry: BackupEntry) -> None:
        raise self._refuse()


class JournalPreview(Journal):
    """What the saves of the journal would write for one transaction, without writing it.

    The edits of one transaction run as they do on the journal, over the journal's text or over a
    draft's. Afterwards `text` is what they put in place of the transaction. An edit that would
    also add something elsewhere is refused with `source_form_adds`: the text cannot show it.
    """

    def __init__(self, parent: Journal, draft: TransactionDraft | None = None) -> None:
        super().__init__(
            _ClosedFolder(),
            today=parent.today,
            reader=parent._reader_factory,
        )
        self._parent = parent
        self.default_fee_category = parent.default_fee_category
        if draft is None:
            self.files, self.ledger, self._index = parent.files, parent.ledger, parent._index
        else:
            self.files, self.ledger, self._index = draft.candidate_files, draft.ledger, draft.index
        self.ready = True
        self.existed = True
        # The text the last edit put in place of the transaction, with `"\n"` line endings.
        self.text = ""

    def _require_ready(self) -> None:
        if not self.ready:
            raise LedgerError("Reload a valid journal first. Unsaved form input is retained.")

    async def _save(self, addition: str, into: str | None = None) -> str | None:
        raise RuntimeError("a preview only edits a transaction")

    async def _edit(
        self,
        operation: Callable[[SourceEdits], None],
        verify: Callable[[Ledger], None] | None = None,
    ) -> str | None:
        self._require_ready()
        files, index = self.files, self._index
        assert index is not None, "a preview has an index"
        parent = self._parent

        def prepare() -> str:
            with parent._preview_lock:
                edits = SourceEdits(files, index, parent._preview_tools()[0].parser)
                operation(edits)
                if edits.appended:
                    raise LedgerError("source_form_adds")
                texts = edits.changed_texts
                if edits.changed != 1 or len(texts) != 1:
                    raise LedgerError("crud_lossless")
                return texts[0]

        self.text = await asyncio.to_thread(prepare)
        return None
