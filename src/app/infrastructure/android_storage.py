import base64
import posixpath
from collections.abc import Sequence
from dataclasses import replace
from urllib.parse import unquote, urlsplit

from finance_saf import FinanceSaf

from app.domain.backups import BackupEntry, backup_name, backup_time
from app.domain.includes import Entry, IncludeProblem, expand, has_magic, matches
from app.domain.journals import STORAGE_TEST, backup_prefix, document_hash, has_journal_extension
from app.domain.recovery import RecoveryState, SaveRecord
from app.domain.storage import ConflictError, digest, folder_label
from app.storage import (
    IncludedRead,
    IncludeRefused,
    Place,
    RecoveryRequired,
    StorageError,
    WriteError,
    check_included_name,
    check_journal_name,
)

_SHARED_STORAGE = "/storage/emulated/0"
# How many included files one bridge call reads.
_READ_AT_ONCE = 20


def folder_path(uri: str) -> str | None:
    """Where a folder picked on the device itself is; None when only its provider knows.

    The picker returns a content URI. Android's own storage and download providers
    spell out the location in it, while cloud providers use identifiers of their own.
    """
    parts = urlsplit(uri)
    segments = parts.path.split("/")
    if len(segments) < 3 or segments[1] != "tree":
        return None
    document = unquote(segments[2])
    volume, separator, relative = document.partition(":")
    if not separator or not document.isprintable():
        return None
    if parts.netloc == "com.android.providers.downloads.documents":
        return relative if volume == "raw" and relative.startswith("/") else None
    if parts.netloc != "com.android.externalstorage.documents":
        return None
    root = {"primary": _SHARED_STORAGE, "home": f"{_SHARED_STORAGE}/Documents"}.get(
        volume, f"/storage/{volume}"
    )
    return f"{root}/{relative}" if relative else root


async def list_journals(bridge: FinanceSaf, uri: str) -> list[str]:
    """The names in a picked folder that end like a journal."""
    result = unwrap(await bridge.call("list_journals", uri=uri))
    if not isinstance(result, list) or not all(isinstance(name, str) for name in result):
        raise StorageError("Invalid SAF journal listing.")
    return sorted(name for name in result if isinstance(name, str) and has_journal_extension(name))


class AndroidFolder:
    def __init__(
        self,
        bridge: FinanceSaf,
        uri: str,
        filename: str = STORAGE_TEST,
        *,
        identity: str | None = None,
        directory: tuple[str, ...] = (),
        included: bool = False,
    ) -> None:
        """A journal's folder; with `included`, a file the journal includes, `directory`
        folders below it."""
        if not uri.startswith("content://"):
            raise StorageError("Android requires a content URI returned by the SAF picker.")
        self.bridge = bridge
        self.uri = uri
        if included:
            check_included_name(filename)
        else:
            check_journal_name(filename)
        self.directory = directory
        self.is_included = included
        # The folders that includes made this one list, to notice later changes in them.
        self._listed: set[str] = set()
        self.filename = filename
        self.backup_prefix = backup_prefix(filename)
        # What notifications and import history know this journal by; it survives a reconnect.
        self.identity = identity or document_hash(uri, filename)
        self._record: bytes | None = None
        self._candidate: bytes | None = None

    async def _call(self, method: str, **arguments: object) -> object:
        if self.directory:
            arguments.setdefault("directory", list(self.directory))
        if self.is_included:
            arguments["included"] = True
        result = await self.bridge.call(method, uri=self.uri, filename=self.filename, **arguments)
        return unwrap(result)

    async def _raw_listing(self, folder: str) -> list[tuple[str, bool, int, int]] | None:
        """Name, kind, size and time of everything in a folder below the granted one."""
        result = await self._call("list_directory", directory=_folders(folder))
        if result is None:
            return None
        if not isinstance(result, list):
            raise StorageError("Invalid SAF folder listing.")
        entries = []
        for item in result:
            if not isinstance(item, dict):
                raise StorageError("Invalid SAF folder entry.")
            name, is_dir = item.get("name"), item.get("isDir")
            length, modified = item.get("length"), item.get("lastModified")
            if (
                not isinstance(name, str)
                or not isinstance(is_dir, bool)
                or type(length) is not int
                or type(modified) is not int
            ):
                raise StorageError("Invalid SAF folder entry.")
            entries.append((name, is_dir, length, modified))
        return entries

    async def _listing(self, folder: str) -> list[Entry]:
        self._listed.add(folder)
        entries = await self._raw_listing(folder)
        return [Entry(name, is_dir) for name, is_dir, _, _ in entries or ()]

    async def matching(self, directory: str, pattern: str) -> list[str]:
        if _leaves_folder(directory, pattern):
            raise IncludeRefused(IncludeProblem.OUTSIDE, pattern)
        return await expand(directory, pattern, self._listing)

    def included(self, name: str) -> "AndroidFolder":
        """The folder of one included file; its backups and record go beside that file."""
        directory, filename = posixpath.split(name)
        return AndroidFolder(
            self.bridge,
            self.uri,
            filename,
            directory=tuple(_folders(directory)),
            included=True,
        )

    async def read_included(self, names: Sequence[str]) -> list[IncludedRead]:
        found: dict[str, IncludedRead] = {}
        wanted = []
        for name in names:
            try:
                check_included_name(posixpath.basename(name))
            except StorageError:
                found[name] = IncludedRead(name, problem=IncludeProblem.UNREADABLE)
            else:
                wanted.append(name)
        for start in range(0, len(wanted), _READ_AT_ONCE):
            chunk = wanted[start : start + _READ_AT_ONCE]
            files = [
                {
                    "directory": _folders(posixpath.dirname(name)),
                    "name": posixpath.basename(name),
                }
                for name in chunk
            ]
            result = await self._call("read_files", files=files)
            if not isinstance(result, list) or len(result) != len(chunk):
                raise StorageError("Invalid SAF read response.")
            for name, answer in zip(chunk, result, strict=True):
                found[name] = await self._included_read(name, answer)
        return [found[name] for name in names]

    async def _included_read(self, name: str, answer: object) -> IncludedRead:
        state = answer.get("state") if isinstance(answer, dict) else None
        if state == "missing":
            return IncludedRead(name, problem=IncludeProblem.MISSING)
        if state in ("directory", "failed"):
            return IncludedRead(name, problem=IncludeProblem.UNREADABLE)
        if not isinstance(answer, dict) or state != "ok":
            raise StorageError("Invalid SAF read response.")
        data = _decode(answer.get("data"))
        if data is None:
            raise StorageError("Invalid SAF read response.")
        folder = self.included(name)
        recovery = folder._recovery_state(
            data, _decode(answer.get("marker")), answer.get("pending"), None
        )
        if recovery.required and not recovery.first_open:
            # The review also compares the backup the record names.
            recovery = await folder.inspect_recovery()
        return IncludedRead(name, data=data, recovery=recovery)

    def matches_own(self, directory: str, pattern: str, folder: str, name: str) -> bool:
        return matches(directory, pattern, folder, name)

    async def watch(self, names: Sequence[str]) -> object | None:
        """What the folders of the journal's files and includes list now; None if unknown."""
        folders = {posixpath.dirname(name) or "." for name in names} | self._listed
        listings = []
        for folder in sorted(folders):
            entries = await self._raw_listing(folder)
            if entries is None:
                listings.append((folder, None))
                continue
            # Without a size and a time a change in place would go unnoticed.
            if any(
                not is_dir and (length < 0 or modified <= 0)
                for _, is_dir, length, modified in entries
            ):
                return None
            # A subfolder's time moves with what is in it, which is listed where it matters.
            listings.append(
                (
                    folder,
                    tuple(
                        sorted(
                            (name, True, 0, 0) if is_dir else (name, False, length, modified)
                            for name, is_dir, length, modified in entries
                        )
                    ),
                )
            )
        return tuple(listings)

    async def status(self) -> str:
        if await self._call("status") is not True:
            raise StorageError("Persistent read/write grant missing. Select Folder again.")
        return "Android SAF: persisted read + write grant present (operations checked separately)."

    async def locate(self) -> Place:
        result = await self._call("locate")
        if not isinstance(result, str) or result not in Place:
            raise StorageError("Invalid SAF bridge response.")
        return Place(result)

    async def display_name(self) -> str | None:
        """The folder's name as Android's picker shows it, if the provider has a usable one."""
        return folder_label(await self._call("name"))

    async def read(self) -> bytes | None:
        result = await self._call("read")
        if result is None:
            return None
        if not isinstance(result, str):
            raise StorageError("Invalid SAF read response.")
        try:
            return base64.b64decode(result, validate=True)
        except ValueError as exc:
            raise StorageError("Invalid SAF file data.") from exc

    async def list_siblings(self) -> list[str]:
        result = await self._call("list_siblings")
        if not isinstance(result, list) or not all(isinstance(name, str) for name in result):
            raise StorageError("Invalid SAF sibling listing.")
        return sorted(
            name for name in result if name != self.filename and has_journal_extension(name)
        )

    async def backup(self, data: bytes) -> str:
        result = await self._call(
            "backup",
            name=backup_name(self.backup_prefix),
            data=base64.b64encode(data).decode("ascii"),
        )
        if not isinstance(result, str):
            raise StorageError("Invalid SAF backup response. Original not modified.")
        return result

    async def commit_backup(self, path: str) -> str:
        name = path.removeprefix("backups/")
        if path != f"backups/{name}" or backup_time(name, self.backup_prefix, pending=True) is None:
            raise StorageError("Invalid pending backup name.")
        result = await self._call("commit_backup", name=name)
        expected = path.replace("-pending.", "-committed.")
        if result != expected:
            raise StorageError("Invalid SAF backup finalization response. Inspect recovery copies.")
        return expected

    async def list_backups(self) -> list[BackupEntry]:
        result = await self._call("list_backups")
        if not isinstance(result, list):
            raise StorageError("Invalid SAF backup listing.")
        entries = []
        for item in result:
            if not isinstance(item, dict):
                raise StorageError("Invalid SAF backup entry.")
            name, size = item.get("name"), item.get("size")
            if not isinstance(name, str) or type(size) is not int or size < 0:
                raise StorageError("Invalid SAF backup name or size.")
            created = backup_time(name, self.backup_prefix)
            if created is not None:
                entries.append(BackupEntry(name, size, created))
        return entries

    async def delete_backup(self, entry: BackupEntry) -> None:
        if backup_time(entry.name, self.backup_prefix) != entry.created:
            raise StorageError("Refusing to delete an unrecognized backup.")
        if await self._call("delete_backup", name=entry.name, size=entry.size) is not True:
            raise StorageError("Invalid SAF backup deletion response.")

    async def write(self, data: bytes, *, expected_hash: str | None) -> None:
        previous = await self.read()
        if digest(previous) != expected_hash:
            raise ConflictError("Conflict: file changed externally. Read to reload.")
        backup = None if previous is None else await self.backup(previous)
        await self.write_guarded(data, expected_hash=expected_hash, backup=backup)
        await self.finish_write()

    async def inspect_recovery(self) -> RecoveryState:
        result = await self._call("recovery")
        if (
            not isinstance(result, dict)
            or not {"current", "marker", "pending", "backup"} <= result.keys()
            or not isinstance(result.get("pending"), list)
        ):
            raise StorageError("Invalid SAF recovery snapshot. Saving is blocked.")
        return self._recovery_state(
            _decode(result.get("current")),
            _decode(result.get("marker")),
            result["pending"],
            _decode(result.get("backup")),
        )

    def _recovery_state(
        self,
        current: bytes | None,
        marker: bytes | None,
        pending: object,
        backup: bytes | None,
    ) -> RecoveryState:
        if not isinstance(pending, list) or not all(
            isinstance(name, str)
            and backup_time(name, self.backup_prefix, pending=True) is not None
            for name in pending
        ):
            raise StorageError("Invalid SAF recovery backup list. Saving is blocked.")
        record = None
        damaged = False
        if marker is not None:
            try:
                record = SaveRecord.decode(marker, self.backup_prefix)
            except (ValueError, UnicodeDecodeError):
                damaged = True
        return RecoveryState(current, marker, tuple(sorted(pending)), record, backup, damaged)

    async def write_guarded(
        self, data: bytes, *, expected_hash: str | None, backup: str | None
    ) -> None:
        state = await self.inspect_recovery()
        if state.required:
            # The just-created backup is not evidence of an earlier interrupted save.
            own_pending = set() if backup is None else {backup.removeprefix("backups/")}
            acknowledged = set() if state.record is None else set(state.record.pending)
            if (
                state.damaged
                or (state.record is not None and state.record.phase == "prepared")
                or set(state.pending) - acknowledged != own_pending
            ):
                raise RecoveryRequired("recovery_required")
        if digest(state.current) != expected_hash:
            raise ConflictError(
                "Conflict: file changed externally. Draft retained. Read to reload."
            )
        candidate = digest(data)
        assert candidate is not None
        record = SaveRecord(expected_hash, candidate, backup)
        SaveRecord.decode(record.encode(), self.backup_prefix)
        try:
            await self._call(
                "write",
                data=_encode(data),
                previous=_encode(state.current),
                marker=_encode(state.marker),
                record=_encode(record.encode()),
            )
        except (StorageError, TimeoutError) as exc:
            raise WriteError(
                "SAF save outcome is uncertain. Do not resubmit. Reload and review recovery.",
                committed=None,
            ) from exc
        self._record = record.encode()
        self._candidate = data

    async def finish_write(self) -> None:
        if self._record is None or self._candidate is None:
            raise StorageError("No verified SAF save is available to finalize.")
        try:
            state = await self.inspect_recovery()
            completed = replace(
                SaveRecord.decode(self._record, self.backup_prefix),
                phase="complete",
                pending=state.pending,
            ).encode()
            await self._call(
                "finish_write",
                record=_encode(self._record),
                data=_encode(self._candidate),
                completed=_encode(completed),
            )
        except (StorageError, TimeoutError) as exc:
            raise WriteError(
                "Journal may already be saved; recovery confirmation failed. "
                "Reload before retrying.",
                committed=None,
            ) from exc
        self._record = self._candidate = None

    async def accept_recovery(self, state: RecoveryState) -> None:
        if state.current is None:
            raise RecoveryRequired("recovery_restore_external")
        backup = await self.backup(state.current)
        current_hash = digest(state.current)
        assert current_hash is not None
        record = SaveRecord(
            current_hash,
            current_hash,
            backup,
            "resolved",
            tuple(sorted((*state.pending, backup.removeprefix("backups/")))),
        )
        await self._call(
            "accept_recovery",
            current=_encode(state.current),
            marker=_encode(state.marker),
            pending=list(state.pending),
            record=_encode(record.encode()),
            archive=backup_name(self.backup_prefix).replace(".beancount", "-recovery.json"),
        )


def _folders(directory: str) -> list[str]:
    """A folder below the granted one as the names that lead to it; "." and "" are that one."""
    return [part for part in directory.split("/") if part not in ("", ".")]


def _leaves_folder(directory: str, pattern: str) -> bool:
    """Whether an include cannot be followed inside the granted folder.

    That is an absolute path, a `..` leading above the folder, or a `..` after a wildcard, which
    listings cannot follow.
    """
    if pattern.startswith("/"):
        return True
    depth = len(_folders(directory))
    wildcard = False
    for part in pattern.split("/"):
        if part == "..":
            if wildcard or depth == 0:
                return True
            depth -= 1
        elif part not in ("", "."):
            depth += 1
            wildcard = wildcard or has_magic(part)
    return False


def _encode(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def _decode(value: object) -> bytes | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise StorageError("Invalid SAF recovery data. Saving is blocked.")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise StorageError("Invalid SAF recovery encoding. Saving is blocked.") from exc


def unwrap(result: object) -> object:
    if not isinstance(result, dict) or result.get("ok") is not True:
        message = result.get("error") if isinstance(result, dict) else None
        raise StorageError(message if isinstance(message, str) else "Invalid SAF bridge response.")
    return result.get("value")
