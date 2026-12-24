"""Which files can be opened as journals, and the list of journals opened before."""

import hashlib
import json
import re
import secrets
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace

from app.domain.backups import is_backup_name
from app.domain.storage import MAX_FOLDER_LABEL

DEFAULT_FILENAME = "textmoney.beancount"
STORAGE_TEST = "storage-test.beancount"
EXTENSIONS = (".beancount", ".bean")
# The longest generated name, a recovery archive, adds 78 bytes to the prefix and must fit in 255.
MAX_PREFIX_BYTES = 170
MAX_JOURNALS = 10


def has_journal_extension(name: str) -> bool:
    return name.lower().endswith(EXTENSIONS)


def backup_prefix(filename: str) -> str:
    """What the names of this journal's backups start with; unique among its folder's files.

    An included file may have any name. Without a journal extension the prefix gets one, so that
    `2026` and `2026.beancount` in one folder keep their backups apart.
    """
    if not has_journal_extension(filename):
        return f"{filename}.beancount"
    stem = filename.removesuffix(".beancount")
    return filename if has_journal_extension(stem) else stem


def _plain_name(name: str) -> bool:
    """A name of one file: no folders in it and no control characters."""
    if "/" in name or "\\" in name:
        return False
    return not any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in name)


def valid_included_name(name: str) -> bool:
    """Whether a file an `include` names can be written; Beancount takes any extension or none."""
    if name in ("", ".", "..") or not _plain_name(name):
        return False
    return len(backup_prefix(name).encode("utf-8")) <= MAX_PREFIX_BYTES


def valid_journal_name(name: str) -> bool:
    if not _plain_name(name):
        return False
    lowered = name.lower()
    if not any(lowered.endswith(end) and len(name) > len(end) for end in EXTENSIONS):
        return False
    return len(backup_prefix(name).encode("utf-8")) <= MAX_PREFIX_BYTES


def notification_label(folder: str | None, filename: str) -> str | None:
    """What notifications call a journal: its folder, and its file name when that is unusual."""
    if filename == DEFAULT_FILENAME:
        return folder
    label = filename if folder is None else f"{folder}/{filename}"
    if len(label) <= MAX_FOLDER_LABEL:
        return label
    if len(filename) <= MAX_FOLDER_LABEL:
        return filename
    return f"{filename[: MAX_FOLDER_LABEL - 1]}…"


def journal_candidates(names: Iterable[str]) -> list[str]:
    """The files of a folder that can be opened as a journal."""
    return sorted(
        name
        for name in set(names)
        if name != STORAGE_TEST and valid_journal_name(name) and not is_backup_name(name)
    )


def conflict_copies(filename: str, names: Iterable[str]) -> list[str]:
    """The names a synchronization tool would give a second copy of this file.

    None are looked for beside an included file without a journal extension.
    """
    if not has_journal_extension(filename):
        return []
    stem, suffix = filename.rsplit(".", 1)
    pattern = re.compile(
        rf"{re.escape(stem)}(?: \([^/\\]*conflicted copy[^/\\]*\)|"
        rf" \([1-9]\d*\)|[ -][1-9]\d*)\.{re.escape(suffix)}",
        re.IGNORECASE,
    )
    return sorted({name for name in names if pattern.fullmatch(name)})


def only_journal(candidates: list[str]) -> str | None:
    """The one candidate that all the others are conflict copies of, if there is one."""
    copies = {name for original in candidates for name in conflict_copies(original, candidates)}
    originals = [name for name in candidates if name not in copies]
    return originals[0] if len(originals) == 1 else None


def document_hash(location: str, filename: str) -> str:
    """The identity of a journal that has stayed where it was first opened."""
    encoded = json.dumps([location, filename], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class JournalRef:
    """One journal: a folder path or content URI, and the name of the file in it."""

    location: str
    filename: str
    # Android's name for the folder, kept to name one that can no longer be read.
    folder: str | None = None
    # A file was seen there once, so a missing one is never replaced by a new journal.
    known: bool = False
    # Of a journal of several files, the one new transactions were last saved to.
    destination: str | None = None

    @property
    def place(self) -> tuple[str, str]:
        return self.location, self.filename


@dataclass(frozen=True)
class JournalList:
    """Journals opened before, the open one first, and the identities that moved with them."""

    journals: tuple[JournalRef, ...] = ()
    moved: Mapping[str, str] = field(default_factory=dict)

    def find(self, ref: JournalRef) -> JournalRef | None:
        return next((item for item in self.journals if item.place == ref.place), None)

    def identity(self, ref: JournalRef) -> str:
        original = document_hash(ref.location, ref.filename)
        return self.moved.get(original, original)

    def opened(self, ref: JournalRef) -> "JournalList":
        if ref.destination is None and (entry := self.find(ref)) is not None:
            ref = replace(ref, destination=entry.destination)
        others = tuple(item for item in self.journals if item.place != ref.place)
        return replace(self, journals=(ref, *others)[:MAX_JOURNALS])

    def with_destination(self, ref: JournalRef, name: str) -> "JournalList":
        """New transactions of the journal at `ref` went to the file `name`."""
        return replace(
            self,
            journals=tuple(
                replace(item, destination=name) if item.place == ref.place else item
                for item in self.journals
            ),
        )

    def forgotten(self, ref: JournalRef) -> "JournalList":
        return replace(
            self, journals=tuple(item for item in self.journals if item.place != ref.place)
        )

    def reconnected(self, old: JournalRef, new: JournalRef) -> "JournalList":
        """The journal once at `old` is now at `new`, and keeps its identity."""
        if old.place == new.place:
            return self.opened(new)
        if new.destination is None and (entry := self.find(old)) is not None:
            new = replace(new, destination=entry.destination)
        moved = dict(self.moved)
        moved[document_hash(new.location, new.filename)] = self.identity(old)
        # Another journal put at the old place later must not be mistaken for this one.
        moved[document_hash(old.location, old.filename)] = secrets.token_hex(32)
        return replace(self.forgotten(old), moved=moved).opened(new)


def encode_journals(journals: JournalList) -> str:
    return json.dumps(
        {
            "version": 1,
            "journals": [
                {
                    "location": item.location,
                    "filename": item.filename,
                    "folder": item.folder,
                    "known": item.known,
                    **({} if item.destination is None else {"destination": item.destination}),
                }
                for item in journals.journals
            ],
            "moved": dict(journals.moved),
        },
        ensure_ascii=False,
    )


def decode_journals(value: object) -> JournalList:
    """Raise ValueError for anything `encode_journals` could not have written."""
    if not isinstance(value, str):
        raise ValueError("Invalid journal list")
    data = json.loads(value)
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("Unsupported journal list")
    entries, moved = data.get("journals"), data.get("moved")
    if not isinstance(entries, list) or not isinstance(moved, dict):
        raise ValueError("Invalid journal list")
    sha256 = re.compile(r"[a-f0-9]{64}")
    if not all(
        sha256.fullmatch(key) and isinstance(item, str) and sha256.fullmatch(item)
        for key, item in moved.items()
    ):
        raise ValueError("Invalid journal identities")
    journals = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Invalid journal entry")
        location, filename = entry.get("location"), entry.get("filename")
        folder, known = entry.get("folder"), entry.get("known")
        destination = entry.get("destination")
        if (
            not isinstance(location, str)
            or not location
            or not isinstance(filename, str)
            or not valid_journal_name(filename)
            or not (folder is None or isinstance(folder, str))
            or not isinstance(known, bool)
            or not (destination is None or isinstance(destination, str))
        ):
            raise ValueError("Invalid journal entry")
        journals.append(JournalRef(location, filename, folder, known, destination))
    return JournalList(tuple(journals[:MAX_JOURNALS]), moved)
