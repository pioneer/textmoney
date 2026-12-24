"""The files of one journal, each through its own storage session. No Flet.

`JournalStorage` offers `Journal` what a single `StorageSession` offered it, for a main file and
everything it includes: `draft` and `loaded` cover all of them, a save checks all of them and
writes only the files that changed. A journal in one file does exactly what its session does.

No file name, path or include pattern is ever logged here.
"""

import asyncio
import logging
import posixpath
from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.backups import BackupPlan, backup_name, is_backup_name
from app.domain.includes import MAX_FILES, IncludeProblem, has_magic, join_name
from app.domain.journals import backup_prefix
from app.domain.ledger import JournalRefused, KeyedError
from app.domain.recovery import RecoveryState
from app.domain.storage import ConflictError, digest
from app.infrastructure.journal_files import JournalPart, JournalText
from app.infrastructure.leftover_comments import open_quote_line
from app.infrastructure.pragmas import pragmas
from app.storage import (
    AtomicFolder,
    Folder,
    IncludedRead,
    IncludeRefused,
    IncludingFolder,
    PartialSave,
    RecoveryFolder,
    RecoveryRequired,
    StorageError,
    StorageSession,
    WatchableFolder,
)

# Beancount decrypts these; TextMoney does not.
_ENCRYPTED = (".gpg", ".asc")
# On Android a poll reads every file again at least this often, whatever the listings say.
_FULL_POLL = 12

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Resolved:
    """A main file's includes, followed. After a refusal `files` holds only what was read."""

    files: JournalText
    # The bytes of each included file, by name.
    data: dict[str, bytes]
    # (folder of the including file, pattern) of every include.
    patterns: tuple[tuple[str, str], ...]
    # The files that an include without a wildcard names.
    named: frozenset[str]
    # The first included file whose interrupted save must be reviewed.
    review: tuple[str, RecoveryState] | None = None
    refusal: JournalRefused | None = None


def _refusal(problem: IncludeProblem, file: str, line: int, **values: object) -> JournalRefused:
    return JournalRefused(problem.value, reason=problem.value, line=line, file=file, values=values)


def _has_include(text: str) -> bool:
    return "include" in text and any(
        found.include is not None for found in pragmas(text.encode("utf-8"))
    )


async def resolve_includes(
    folder: Folder,
    name: str,
    text: str,
    *,
    replaced: tuple[str, bytes] | None = None,
) -> Resolved:
    """The journal whose main file `name` holds `text`, in Beancount's reading order.

    `replaced` reads one included file as these bytes. A folder that cannot follow includes
    leaves the text alone, so that the reader refuses the `include` line.
    """
    main = JournalPart(name, text)
    parts = [main]
    data: dict[str, bytes] = {}
    patterns: list[tuple[str, str]] = []
    named: set[str] = set()
    review: tuple[str, RecoveryState] | None = None
    seen = {name}

    def done(refusal: JournalRefused | None = None) -> Resolved:
        return Resolved(
            JournalText(tuple(parts)),
            data,
            tuple(patterns),
            frozenset(named),
            review,
            refusal,
        )

    if not isinstance(folder, IncludingFolder) or not _has_include(text):
        return done()
    level = [main]
    while level:
        wanted: list[tuple[str, str, int]] = []  # (name, including file, its line)
        for part in level:
            directory = posixpath.dirname(part.name)
            for found in pragmas(part.text.encode("utf-8")):
                if found.include is None:
                    continue
                patterns.append((directory, found.include))
                try:
                    matched = await folder.matching(directory, found.include)
                except IncludeRefused as refused:
                    return done(_refusal(refused.problem, part.name, found.line, name=refused.name))
                if not matched:
                    return done(
                        _refusal(IncludeProblem.MISSING, part.name, found.line, name=found.include)
                    )
                for included in sorted(matched):
                    if included in seen:
                        problem = IncludeProblem.TWICE
                    elif included.lower().endswith(_ENCRYPTED):
                        problem = IncludeProblem.ENCRYPTED
                    elif is_backup_name(posixpath.basename(included)):
                        problem = IncludeProblem.BACKUP
                    elif len(seen) > MAX_FILES:
                        return done(
                            _refusal(IncludeProblem.LIMIT, part.name, found.line, count=MAX_FILES)
                        )
                    else:
                        seen.add(included)
                        wanted.append((included, part.name, found.line))
                        if not has_magic(found.include):
                            named.add(included)
                        continue
                    return done(_refusal(problem, part.name, found.line, name=included))
        level = []
        if not wanted:
            break
        reads: list[IncludedRead] = await folder.read_included([item[0] for item in wanted])
        for (included, including, line), read in zip(wanted, reads, strict=True):
            state = read.recovery
            if review is None and state is not None and state.required and not state.first_open:
                review = included, state
            content = read.data
            if replaced is not None and replaced[0] == included:
                content = replaced[1]
            problem = read.problem
            if problem is None and content is None:
                problem = IncludeProblem.MISSING
            if problem is not None:
                return done(_refusal(problem, including, line, name=included))
            assert content is not None
            try:
                part = JournalPart(included, content.decode("utf-8"))
            except UnicodeDecodeError:
                return done(_refusal(IncludeProblem.NOT_UTF8, including, line, name=included))
            data[included] = content
            parts.append(part)
            level.append(part)
    # Joined, a string left open in one file could be closed in the next; Beancount refuses it.
    for part in parts[:-1]:
        if (line := open_quote_line(part.text)) is not None:
            return done(_refusal(IncludeProblem.OPEN_QUOTE, part.name, line))
    return done()


class JournalStorage:
    """The open journal's files and their baselines."""

    def __init__(self, folder: Folder) -> None:
        self.folder = folder
        self._main = StorageSession(folder, missing_text="")
        self._included: dict[str, StorageSession] = {}
        self.draft = ""
        self.loaded = False
        self.external_changes = False
        self.auto_cleanup = True
        self.cleanup_error = False
        self.recovery_backup: str | None = None
        self.recovery: RecoveryState | None = None
        # The included file `recovery` is about; None for the main file.
        self.recovery_file: str | None = None
        # The files as last read or written; after a refusal only those that could be read.
        self.files: JournalText | None = None
        # Whether `files` misses some because an include could not be followed.
        self.incomplete = False
        self._patterns: tuple[tuple[str, str], ...] = ()
        self._named: frozenset[str] = frozenset()
        # What the listings showed at the last full read, and how many polls there were.
        self._seen: object | None = None
        self._polls = 0

    @property
    def _name(self) -> str:
        return getattr(self.folder, "filename", "")

    @property
    def last_hash(self) -> str | None:
        """The main file's hash."""
        return self._main.last_hash

    @last_hash.setter
    def last_hash(self, value: str | None) -> None:
        self._main.last_hash = value

    @property
    def recovery_folder(self) -> Folder:
        """The adapter of the file under review."""
        if self.recovery_file is None:
            return self.folder
        return self._session(self.recovery_file).folder

    @property
    def _several(self) -> bool:
        return self.files is not None and self.files.multiple

    def _session(self, name: str) -> StorageSession:
        if name == self._name:
            return self._main
        session = self._included.get(name)
        if session is None:
            assert isinstance(self.folder, IncludingFolder)
            session = self._included[name] = StorageSession(
                self.folder.included(name), missing_text=""
            )
        return session

    def _sessions(self) -> list[StorageSession]:
        if self.files is None or not self.files.multiple:
            return [self._main]
        return [self._session(name) for name in self.files.names]

    def adopt(self, resolved: Resolved) -> None:
        """Take what was read as the baseline."""
        self.incomplete = resolved.refusal is not None
        self.files = resolved.files
        self.draft = resolved.files.source
        self._patterns, self._named = resolved.patterns, resolved.named
        for name, content in resolved.data.items():
            self._session(name).accept(content)

    async def read(self) -> bool:
        """Read the main file and everything it includes; False when there is no main file.

        Raises `JournalRefused` for an include that cannot be followed, with `files` holding
        what was read, and `RecoveryRequired` for a file with an interrupted save.
        """
        self.loaded = False
        self.recovery_file = None
        self.files = None
        self._seen = None
        try:
            exists = await self._main.read()
        finally:
            self.recovery = self._main.recovery
        resolved = await resolve_includes(self.folder, self._name, self._main.draft)
        self.adopt(resolved)
        if resolved.review is not None:
            self.recovery_file, self.recovery = resolved.review
            raise RecoveryRequired("recovery_required")
        if resolved.refusal is not None:
            raise resolved.refusal
        self.loaded = True
        self.external_changes = False
        return exists

    async def resolved_with(self, data: bytes) -> Resolved:
        """The journal as it would be with `data` in place of the file under review.

        The baseline is left as it is. Raises `UnicodeDecodeError`.
        """
        text = data.decode("utf-8")
        replaced = None
        if self.recovery_file is not None:
            main = await self.folder.read()
            text = "" if main is None else main.decode("utf-8")
            replaced = self.recovery_file, data
        return await resolve_includes(self.folder, self._name, text, replaced=replaced)

    async def _differs(self) -> bool:
        """Whether reading again would give other files or other contents."""
        content = await self.folder.read()
        if digest(content) != self._main.last_hash:
            return True
        assert self.files is not None
        resolved = await resolve_includes(
            self.folder, self._name, "" if content is None else content.decode("utf-8")
        )
        return (
            resolved.refusal is not None
            or resolved.review is not None
            or resolved.files != self.files
        )

    async def poll(self) -> bool:
        """Whether any file changed, appeared or disappeared since the last read or save.

        An include that cannot be followed is reported as a change, never raised: the reload
        that follows refuses the journal. An unreachable main folder raises.
        """
        if not self.loaded:
            return self.external_changes
        if not self._several:
            self._main.loaded = True
            if await self._main.poll():
                self.external_changes = True
            return self.external_changes
        assert self.files is not None
        self._polls += 1
        state = None
        if isinstance(self.folder, WatchableFolder):
            state = await self.folder.watch(self.files.names)
            if state is not None and state == self._seen and self._polls % _FULL_POLL:
                return self.external_changes
        # The main folder is asked first: without it this raises, as for one file.
        await self.folder.status()
        try:
            changed = await self._differs()
        except StorageError:
            changed = True
        if not changed:
            self._seen = state
        elif not self.external_changes:
            logger.info("External file change detected")
            self.external_changes = True
        return self.external_changes

    def _require_loaded(self) -> None:
        if not self.loaded:
            raise StorageError("Read first to establish a baseline before writing or backing up.")

    async def write(
        self,
        files: JournalText | None = None,
        order: Sequence[str] | None = None,
        *,
        require_atomic: bool = False,
    ) -> str | None:
        """Write the files named in `order`, one after another, from `files`.

        Without `files` a journal in one file writes `draft`. Returns the last backup. Every file
        is checked for outside changes first; an empty `order` does only that. A failure after a
        file was written raises `PartialSave`.
        """
        self._require_loaded()
        if files is None:
            assert not self._several, "several files are written by name"
            files = JournalText.single(self.draft, self._name)
            order = (self._name,)
        if order is None:
            order = (self._name,)
        if require_atomic and not all(
            isinstance(self._session(name).folder, AtomicFolder) for name in order
        ):
            raise StorageError("category_migration_atomic_required")
        self.draft = files.source
        self.cleanup_error = False
        if self._several and await self._differs():
            self.external_changes = True
            raise ConflictError(
                "Conflict: file changed externally. Draft retained. Read to reload."
            )
        written: list[str] = []
        backup: str | None = None
        for name in order:
            session = self._session(name)
            session.draft = files.text_of(name)
            session.auto_cleanup = self.auto_cleanup
            # The baseline is the session's hash, which is checked before anything is written.
            session.loaded = True
            try:
                backup = await session.write(require_atomic=require_atomic)
            except asyncio.CancelledError:
                self.loaded = False
                raise
            except (StorageError, ConflictError, TimeoutError) as exc:
                self.external_changes = session.external_changes
                self.recovery_backup = session.recovery_backup
                if not written:
                    self.loaded = session.loaded
                    raise
                self.loaded = False
                logger.warning(
                    "A save of several files stopped (%d written, %d not)",
                    len(written),
                    len(order) - len(written),
                )
                raise PartialSave(written, [item for item in order if item not in written]) from exc
            written.append(name)
            self.recovery_backup = session.recovery_backup
            self.cleanup_error = self.cleanup_error or session.cleanup_error
        self.files = files
        self.external_changes = False
        self._seen = None
        return backup

    async def preview_cleanup(self) -> BackupPlan:
        self._require_loaded()
        entries = []
        for session in self._sessions():
            session.loaded = True
            entries.extend((await session.preview_cleanup()).remove)
        return BackupPlan(tuple(entries))

    async def cleanup_backups(self, approved: BackupPlan | None = None) -> int:
        self._require_loaded()
        removed = 0
        for session in self._sessions():
            session.loaded = True
            removed += await session.cleanup_backups(approved)
        return removed

    async def siblings(self) -> dict[str, list[str]]:
        """For each folder holding a journal file, the other journal names in it.

        Left out are the main file and every file a plain `include` names: someone wrote those
        on purpose, so they are not reported as conflict copies.
        """
        names = self.files.names if self._several and self.files is not None else (self._name,)
        listed: dict[str, set[str]] = {}
        for name in names:
            directory = posixpath.dirname(name)
            if directory in listed:
                continue
            list_siblings = getattr(self._session(name).folder, "list_siblings", None)
            if list_siblings is not None:
                listed[directory] = {posixpath.basename(name), *await list_siblings()}
        named = {self._name, *self._named}
        return {
            directory: sorted(
                item for item in found if posixpath.join(directory, item) not in named
            )
            for directory, found in listed.items()
        }

    def includes_own(self, folder: str, name: str) -> bool:
        """Whether an include of the journal would match `folder`, or `name` in it, once made.

        TextMoney never creates such a file: it would make the journal unopenable.
        """
        if not self._several or not isinstance(self.folder, IncludingFolder):
            return False
        return any(
            self.folder.matches_own(directory, pattern, folder, name)
            for directory, pattern in self._patterns
        )

    def check_backups(self, names: Sequence[str]) -> None:
        """Refuse, before anything is written, a save whose backups the journal would include."""
        for name in names:
            directory, filename = posixpath.split(name)
            pending = backup_name(backup_prefix(filename))
            backups = join_name(directory, "backups")
            made = [(backups, pending), (backups, pending.replace("-pending.", "-committed."))]
            if isinstance(self.folder, RecoveryFolder):
                made.append((directory or ".", f".{filename}.recovery.json"))
            if any(self.includes_own(*item) for item in made):
                raise KeyedError("include_backups_matched")
