"""Keep this phone's installs in step through the open data folder.

They share the monitored apps, rules and decisions. Files of other phones are left alone.
"""

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.domain.notification_sharing import Document, SharedStateError, decode_document
from app.infrastructure.notification_replica import CombinePlan
from app.infrastructure.notification_share_files import FILE_NAME, SharingFiles
from app.infrastructure.notification_store import NotificationStore, NotificationStoreError
from app.storage import StorageError

logger = logging.getLogger(__name__)

_FILE_ERRORS = (StorageError, OSError, TimeoutError)


@dataclass(frozen=True)
class SharingStatus:
    # Whether a data folder is open to share through.
    attached: bool = False
    # "unreadable": some file cannot be used. "storage": the folder cannot be read.
    problem: Literal["unreadable", "storage"] | None = None
    # This install has changes the folder has not received.
    unpublished: bool = False
    # The folder has different rules: ask the user to merge them.
    needs_combine: bool = False
    # The other installs seen in this folder.
    others: tuple[str, ...] = ()
    # Whether the last pass changed the queue or the rules here.
    changed: bool = False

    @property
    def complete(self) -> bool:
        """Whether everything the folder holds has been taken into account."""
        return self.problem is None


class NotificationSharing:
    def __init__(
        self,
        store: NotificationStore,
        *,
        phone: str,
        now: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        self.store = store
        self.phone = phone
        self.now = now
        self.scope: str | None = None
        self.files: SharingFiles | None = None
        self.status = SharingStatus()
        self._lock = asyncio.Lock()

    def attach(self, scope: str, files: SharingFiles) -> None:
        """Share through this folder; `scope` identifies its journal."""
        if scope != self.scope:
            self.status = SharingStatus(attached=True)
        self.store.replica.attach(scope)
        self.scope, self.files = scope, files

    def detach(self) -> None:
        self.scope = self.files = None
        self.status = SharingStatus()

    def pending(self) -> bool:
        """Whether a local change is waiting to be published."""
        replica = self.store.replica
        return self.scope is not None and replica.joined and replica.unpublished(self.scope)

    async def sync(self) -> SharingStatus:
        """Take in what other installs published, then publish what changed here."""
        async with self._lock:
            files, scope = self.files, self.scope
            if files is None or scope is None:
                return self.status
            try:
                status = await self._sync(files, scope)
            except (sqlite3.Error, NotificationStoreError, SharedStateError):
                logger.exception("Shared notification state could not be applied")
                status = SharingStatus(attached=True, problem="storage")
            if self.scope == scope:
                self.status = status
            return status

    async def _read(
        self, files: SharingFiles, scope: str, names: list[str]
    ) -> tuple[list[tuple[str, Document]], bool]:
        """Documents not merged before, and whether any file could not be used."""
        replica = self.store.replica
        latest: dict[str, tuple[int, str]] = {}
        unusable = False
        for name in names:
            match = FILE_NAME.fullmatch(name)
            if match is None:
                logger.warning("Unrecognised file in the shared notification folder")
                unusable = True
                continue
            phone, install, sequence = match[1], match[2], int(match[3])
            if phone == self.phone and sequence >= latest.get(install, (0, ""))[0]:
                latest[install] = (sequence, name)
        seen = replica.seen(scope)
        documents: list[tuple[str, Document]] = []
        for install, (sequence, name) in sorted(latest.items()):
            # This install's own file is read only if this copy does not know it, as
            # after the data folder moved and so became a new folder to the app.
            if name in seen:
                continue
            try:
                document = decode_document(await files.read(name))
                if document.install != install or document.sequence != sequence:
                    raise SharedStateError("A shared file does not match its name.")
                replica.validate(document)
            except (*_FILE_ERRORS, SharedStateError):
                # Possibly still arriving; it is read again on the next pass.
                logger.warning("A shared notification file could not be read", exc_info=True)
                unusable = True
                continue
            documents.append((name, document))
        return documents, unusable

    async def _sync(self, files: SharingFiles, scope: str) -> SharingStatus:
        replica = self.store.replica
        try:
            names = await files.list_names()
        except _FILE_ERRORS:
            logger.warning("The shared notification folder could not be listed", exc_info=True)
            return SharingStatus(
                attached=True, problem="storage", needs_combine=replica.combine_offer(scope)
            )
        documents, unusable = await self._read(files, scope, names)
        if self.scope != scope:
            return self.status
        now = self.now()
        changed = replica.merge(scope, tuple(documents), now=now)
        if not unusable:
            changed = replica.adopt(scope) or changed
        if replica.joined:
            replica.backfill(scope)
            replica.expire(scope, now)
            await self._publish(files, scope, names)
        return SharingStatus(
            attached=True,
            problem="unreadable" if unusable else None,
            unpublished=replica.joined and replica.unpublished(scope),
            needs_combine=replica.combine_offer(scope),
            others=replica.other_installs(scope),
            changed=changed,
        )

    async def _publish(self, files: SharingFiles, scope: str, names: list[str]) -> None:
        replica = self.store.replica
        own = [
            (match[1], int(match[3]), name)
            for name in names
            if (match := FILE_NAME.fullmatch(name)) and match[2] == replica.install_id
        ]
        here = [sequence for phone, sequence, _ in own if phone == self.phone]
        # Also restore this install's file if the folder lost it, or the phone was renamed.
        if not replica.unpublished(scope) and (here or not replica.state(scope)):
            return
        try:
            data, revision, sequence = replica.export(scope, max(here, default=0))
            name = f"{self.phone}-{replica.install_id}-{sequence:08d}.json"
            await files.create(name, data)
        except (*_FILE_ERRORS, SharedStateError):
            logger.warning("Shared notification state was not published", exc_info=True)
            return
        replica.published(scope, revision, sequence, name)
        for _, _, older in own:
            try:
                await files.delete(older)
            except _FILE_ERRORS:
                # A superseded file is harmless and is removed by a later publication.
                logger.warning("A superseded shared file was not removed", exc_info=True)

    def combine_plan(self) -> CombinePlan:
        if self.scope is None:
            raise SharedStateError("Open a data folder first.")
        return self.store.replica.combine_plan(self.scope)

    async def combine(self, token: str) -> SharingStatus:
        """Join both rule sets exactly as confirmed, then publish them."""
        status = await self.sync()
        if not status.complete or self.scope is None:
            raise SharedStateError("Shared files are incomplete.")
        async with self._lock:
            self.store.replica.combine(self.scope, token)
        return await self.sync()
