"""Access to the shared notification directory beside the journal, and nothing else."""

import asyncio
import base64
import os
import re
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from app.domain.journals import DEFAULT_FILENAME, STORAGE_TEST, backup_prefix
from app.domain.notification_sharing import MAX_DOCUMENT
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.record_files import Guard
from app.storage import StorageError

DIRECTORY = "textmoney-phone-notifications"
# One install's published state: its phone, its identity and a growing sequence number.
FILE_NAME = re.compile(r"^([a-f0-9]{16})-([a-f0-9]{16})-([0-9]{8})\.json$")
MAX_FILES = 256


class SharingFiles(Protocol):
    async def list_names(self) -> list[str]: ...
    async def read(self, name: str) -> bytes: ...
    async def create(self, name: str, data: bytes) -> None: ...
    async def delete(self, name: str) -> None: ...


def sharing_directory(filename: str) -> str:
    """Two journals of one folder keep what they share apart; the usual one stays where it was."""
    if filename in (DEFAULT_FILENAME, STORAGE_TEST):
        return DIRECTORY
    return f"{DIRECTORY}-{backup_prefix(filename)}"


def _ignored(name: str) -> bool:
    """Temporary and hidden files that writers and sync clients leave behind."""
    return name.startswith(".") or name.endswith(".tmp")


def _check_name(name: str) -> None:
    if not FILE_NAME.fullmatch(name):
        raise StorageError("Invalid shared notification filename.")


def _check_guard(guard: Guard | None, filename: str, name: str) -> None:
    """Refuse to make a file that an include of the journal would match."""
    if guard is not None and guard(sharing_directory(filename), name):
        raise StorageError("include_backups_matched")


class DesktopSharingFiles:
    def __init__(self, folder: DesktopFolder, guard: Guard | None = None) -> None:
        self.folder = folder
        self.guard = guard

    def _directory(self, *, create: bool = False) -> Path:
        root = self.folder.root
        directory = root / sharing_directory(self.folder.filename)
        if not root.is_dir() or directory.is_symlink():
            raise StorageError("Shared notification storage is unavailable.")
        if create:
            directory.mkdir(exist_ok=True)
        if directory.exists() and not directory.is_dir():
            raise StorageError("Shared notification storage is unavailable.")
        return directory

    def _path(self, name: str, *, create: bool = False) -> Path:
        _check_name(name)
        path = self._directory(create=create) / name
        if path.is_symlink():
            raise StorageError("Shared notification storage is unavailable.")
        return path

    async def list_names(self) -> list[str]:
        return await asyncio.to_thread(self._list)

    def _list(self) -> list[str]:
        directory = self._directory()
        if not directory.exists():
            return []
        names = sorted(path.name for path in directory.iterdir() if not _ignored(path.name))
        if len(names) > MAX_FILES:
            raise StorageError("Too many shared notification files.")
        return names

    async def read(self, name: str) -> bytes:
        return await asyncio.to_thread(self._read, name)

    def _read(self, name: str) -> bytes:
        with self._path(name).open("rb") as stream:
            data = stream.read(MAX_DOCUMENT + 1)
        if len(data) > MAX_DOCUMENT:
            raise StorageError("A shared notification file is too large.")
        return data

    async def create(self, name: str, data: bytes) -> None:
        _check_guard(self.guard, self.folder.filename, name)
        await asyncio.to_thread(self._create, name, data)

    def _create(self, name: str, data: bytes) -> None:
        target = self._path(name, create=True)
        temporary = target.parent / f"{uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                # A link never overwrites, so an existing name is left as it is.
                os.link(temporary, target)
            except FileExistsError:
                if target.read_bytes() != data:
                    raise StorageError("A shared notification file already differs.") from None
        finally:
            temporary.unlink(missing_ok=True)

    async def delete(self, name: str) -> None:
        await asyncio.to_thread(lambda: self._path(name).unlink(missing_ok=True))


class AndroidSharingFiles:
    def __init__(self, folder: AndroidFolder, guard: Guard | None = None) -> None:
        self.folder = folder
        self.guard = guard

    async def list_names(self) -> list[str]:
        result = await self.folder._call("notifications_list")
        if (
            not isinstance(result, list)
            or len(result) > MAX_FILES
            or not all(isinstance(name, str) for name in result)
        ):
            raise StorageError("Invalid shared notification listing.")
        return sorted(name for name in result if isinstance(name, str) and not _ignored(name))

    async def read(self, name: str) -> bytes:
        _check_name(name)
        result = await self.folder._call("notifications_read", name=name)
        if not isinstance(result, str) or len(result) > MAX_DOCUMENT * 2:
            raise StorageError("Invalid shared notification response.")
        try:
            data = base64.b64decode(result, validate=True)
        except ValueError as exc:
            raise StorageError("Invalid shared notification data.") from exc
        if len(data) > MAX_DOCUMENT:
            raise StorageError("A shared notification file is too large.")
        return data

    async def create(self, name: str, data: bytes) -> None:
        _check_name(name)
        if len(data) > MAX_DOCUMENT:
            raise StorageError("A shared notification file is too large.")
        _check_guard(self.guard, self.folder.filename, name)
        encoded = base64.b64encode(data).decode("ascii")
        if await self.folder._call("notifications_create", name=name, data=encoded) is not True:
            raise StorageError("Shared notification write was not verified.")

    async def delete(self, name: str) -> None:
        _check_name(name)
        if await self.folder._call("notifications_delete", name=name) is not True:
            raise StorageError("Shared notification file was not deleted.")
