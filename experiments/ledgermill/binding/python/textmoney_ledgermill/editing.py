"""Experiment 5 of issue #104: source-preserving edits on Ledgermill spans.

One edit cycle: find the directive's byte region from the syntax pass, rewrite only that region
(through autobean-refactor when the change is structured), splice it into the file's bytes,
validate the whole candidate with Ledgermill, and write only the files that changed.

Every byte outside the region stays identical. A reference to a directive carries the revision
(SHA-256) of the file it was read from and the digest of its own bytes: a file and line alone do
not identify a directive once the file has changed. When the file changed outside TextMoney,
the reference is re-found by its bytes if they occur exactly once, and refused otherwise.

Findings the journal already had do not block an edit; only findings the edit introduces do,
so a journal with errors can still be corrected one directive at a time.
"""

import hashlib
import io
import os
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import Loaded, load

ROOT_EXTENSIONS = (".beancount", ".bean")


class EditError(Exception):
    """An edit was refused; nothing was written."""


class ConflictError(EditError):
    """The file changed since the reference was taken and the directive cannot be re-found."""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def owned_region(data: bytes, start: int) -> tuple[int, int]:
    """The bytes a directive owns: its first line and the indented, non-blank lines under it.

    The parser's span runs on to the next directive and so swallows blank lines and column-0
    comments that belong to nobody; those are left out here.
    """
    line_start = data.rfind(b"\n", 0, start) + 1
    end = data.find(b"\n", start)
    end = len(data) if end < 0 else end + 1
    while end < len(data):
        following = data.find(b"\n", end)
        line_end = len(data) if following < 0 else following + 1
        line = data[end:line_end]
        if line[:1] not in (b" ", b"\t") or not line.strip():
            break
        end = line_end
    return line_start, end


def comment_of(line: str) -> str:
    """The ``;`` comment of a source line, outside any quoted string; empty when there is none."""
    quoted = False
    for index, char in enumerate(line):
        if char == '"' and (index == 0 or line[index - 1] != "\\"):
            quoted = not quoted
        elif char == ";" and not quoted:
            return line[index:].strip()
    return ""


def newline_of(data: bytes) -> bytes:
    """The file's dominant line ending: CRLF only when most of its lines end that way."""
    crlf = data.count(b"\r\n")
    return b"\r\n" if crlf and crlf * 2 > data.count(b"\n") else b"\n"


def with_newlines(text: str, newline: bytes) -> bytes:
    lines = text.replace("\r\n", "\n").split("\n")
    body = newline.join(line.encode("utf-8") for line in lines)
    return body if body.endswith(newline) or not body else body + newline


@dataclass(frozen=True)
class Ref:
    """A directive as read from one revision of one file."""

    file: str
    revision: str
    start: int
    end: int
    region: str
    line: int
    kind: str


@dataclass(frozen=True)
class Finding:
    code: str
    file: str
    line: int
    details: str

    def key(self) -> tuple[str, str, str]:
        return self.code, self.file, self.details


@dataclass(frozen=True)
class Outcome:
    """A validated candidate: the new bytes of the changed file and what the engine says."""

    files: Mapping[str, bytes]
    changed: tuple[str, ...]
    introduced: tuple[Finding, ...]
    resolved: tuple[Finding, ...]


def findings(loaded: Loaded) -> list[Finding]:
    return [
        Finding(item["code"], item["file"], item["line"], item["details"])
        for item in loaded.findings()
        if item["severity"] == "error"
    ]


def syntax_errors(loaded: Loaded, names: list[str], *, light: bool = False) -> list[Finding]:
    found = []
    for index, name in enumerate(names):
        if light:  # status only: no tree of every directive just to learn that the file parsed
            ok, errors = loaded.syntax_status(index)
        else:
            syntax = loaded.syntax(index)
            ok, errors = syntax["ok"], syntax["errors"]
        if not ok:
            found.extend(Finding("syntax", name, line, message) for message, _, _, line in errors)
    return found


class SpanEditor:
    """Edits a set of journal files in memory and on disk (root file first)."""

    def __init__(
        self,
        files: Mapping[str, bytes],
        *,
        root: Path | None = None,
        light: bool = False,
        rows: bool = False,
    ) -> None:
        """``light`` asks the binding for syntax status and spans only (variant E's editing);
        ``rows`` also builds the ready transaction rows of every loaded candidate, so that
        ``LedgermillRowsCodec.convert(editor.loaded, ...)`` needs no second load."""
        self.root = root
        self.light = light
        self.rows = rows
        self.files = dict(files)
        self.loaded = self._load(self.files)
        self.baseline = self._findings(self.loaded, self.files)
        self._pending: tuple[dict[str, bytes], Loaded, list[Finding]] | None = None

    @classmethod
    def open(
        cls, root: Path, names: list[str], *, light: bool = False, rows: bool = False
    ) -> "SpanEditor":
        return cls(
            {name: (root / name).read_bytes() for name in names},
            root=root,
            light=light,
            rows=rows,
        )

    def _load(self, files: Mapping[str, bytes]) -> Loaded:
        try:
            texts = [(name, data.decode("utf-8")) for name, data in files.items()]
        except UnicodeDecodeError as exc:
            raise EditError("A journal file is not UTF-8.") from exc
        return load(texts, rows=self.rows and len(texts) == 1)

    def _findings(self, loaded: Loaded, files: Mapping[str, bytes]) -> list[Finding]:
        return findings(loaded) + syntax_errors(loaded, list(files), light=self.light)

    def directives(self, file: str) -> list[Ref]:
        """References to every directive of ``file`` at its current revision."""
        index = list(self.files).index(file)
        data = self.files[file]
        if self.light:
            ok = self.loaded.syntax_status(index)[0]
            spans = self.loaded.spans(index) if ok else []
        else:
            syntax = self.loaded.syntax(index)
            ok = syntax["ok"]
            spans = [
                (directive["kind"], directive["line"], directive["span"][0])
                for directive in syntax["directives"]
            ]
        if not ok:
            raise EditError(f"{file} has syntax errors; spans are unavailable.")
        revision = digest(data)
        refs = []
        # The parser lists directives by date, as Beancount sorts them; callers want file order.
        for kind, line, directive_start in sorted(spans, key=lambda span: span[2]):
            start, end = owned_region(data, directive_start)
            refs.append(
                Ref(file, revision, start, end, data[start:end].decode("utf-8"), line, kind)
            )
        return refs

    def rebase(self, ref: Ref, current: bytes) -> Ref:
        """``ref`` in the file's current bytes, re-found by content after an outside change."""
        if digest(current) == ref.revision:
            return ref
        needle = ref.region.encode("utf-8")
        first = current.find(needle)
        if first < 0 or current.find(needle, first + 1) >= 0:
            raise ConflictError(
                f"{ref.file} changed and the directive from line {ref.line} "
                "is no longer found exactly once."
            )
        line = current.count(b"\n", 0, first) + 1
        return Ref(
            ref.file, digest(current), first, first + len(needle), ref.region, line, ref.kind
        )

    def _splice(self, ref: Ref, replacement: bytes) -> Outcome:
        data = self.files[ref.file]
        ref = self.rebase(ref, data)
        candidate = data[: ref.start] + replacement + data[ref.end :]
        if (
            candidate[: ref.start] != data[: ref.start]
            or candidate[ref.start + len(replacement) :] != data[ref.end :]
        ):
            raise EditError("Splice changed bytes outside the edited region.")
        return self._validate({**self.files, ref.file: candidate}, (ref.file,))

    def _validate(self, files: dict[str, bytes], changed: tuple[str, ...]) -> Outcome:
        loaded = self._load(files)
        after = self._findings(loaded, files)
        # A finding is the same one when code, file and details agree; lines move with the edit.
        before_keys = Counter(item.key() for item in self.baseline)
        after_keys = Counter(item.key() for item in after)
        introduced = tuple(
            item for item in after if after_keys[item.key()] > before_keys[item.key()]
        )
        resolved = tuple(
            item for item in self.baseline if before_keys[item.key()] > after_keys[item.key()]
        )
        if introduced:
            first = introduced[0]
            raise EditError(
                f"The edit would add a problem: {first.code} at {first.file}:{first.line}."
            )
        self._pending = (files, loaded, after)
        return Outcome(files, changed, introduced, resolved)

    def replace(self, ref: Ref, text: str | None) -> Outcome:
        """Replace the directive with ``text``, or delete it (``None``).

        A deleted directive's comment lines stay, moved to column 0 so the journal stays valid
        Beancount (an indented comment after a blank line is a syntax error).
        """
        data = self.files[ref.file]
        newline = newline_of(data)
        if text is None:
            lines = ref.region.replace("\r\n", "\n").split("\n")
            comments = [comment for line in lines if (comment := comment_of(line))]
            replacement = with_newlines("\n".join(comments), newline) if comments else b""
        else:
            replacement = with_newlines(text, newline)
        return self._splice(ref, replacement)

    def insert(self, file: str, text: str, after: Ref | None = None) -> Outcome:
        """Insert a directive after ``after``, or at the end of ``file``."""
        data = self.files[file]
        newline = newline_of(data)
        body = with_newlines(text, newline)
        if after is None:
            at = len(data)
            prefix = b"" if not data or data.endswith(b"\n") else newline
            candidate = data + prefix + newline + body
        else:
            after = self.rebase(after, data)
            at = after.end
            candidate = data[:at] + newline + body + data[at:]
        if candidate[:at] != data[:at]:
            raise EditError("Insert changed bytes before the insertion point.")
        return self._validate({**self.files, file: candidate}, (file,))

    def edit(self, ref: Ref, change: Callable[[Any], None]) -> Outcome:
        """Change a directive through autobean-refactor, parsing only its own region."""
        from autobean_refactor import models, printer
        from autobean_refactor.parser import Parser

        document = Parser().parse(ref.region.replace("\r\n", "\n"), models.File)
        (entry,) = document.raw_directives
        change(entry)
        stream = printer.print_model(document, io.StringIO())
        return self.replace(ref, stream.getvalue())

    def commit(self, outcome: Outcome) -> list[str]:
        """Write the changed files atomically after checking they did not change on disk."""
        if self.root is None:
            raise EditError("This editor has no folder to write to.")
        written = []
        for name in outcome.changed:
            path = self.root / name
            current = path.read_bytes()
            if current != self.files[name]:
                raise ConflictError(f"{name} changed on disk since it was read; nothing written.")
            fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(outcome.files[name])
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
            written.append(name)
        self.accept(outcome)
        return written

    def accept(self, outcome: Outcome) -> None:
        """Make a validated candidate the editor's state (after a write, or in memory)."""
        if self._pending is None or self._pending[0] is not outcome.files:
            raise EditError("Only the last validated candidate can be accepted.")
        self.files, self.loaded, self.baseline = self._pending
        self._pending = None

    def reload(self) -> list[str]:
        """Re-read every file from disk; returns the names that changed outside the editor."""
        if self.root is None:
            return []
        current = {name: (self.root / name).read_bytes() for name in self.files}
        changed = [name for name in current if current[name] != self.files[name]]
        if changed:
            self.files = current
            self.loaded = self._load(current)
            self.baseline = self._findings(self.loaded, current)
        return changed
