"""The files of one journal read as one text, in Beancount's reading order.

`source` holds the files as they are, a blank line between them; identifiers, hashes and every
"has anything changed" check use it. `readable` is the copy a reader gets: the same lines, with
spaces for the statements Beancount accepts and ignores (see `pragmas.blankable`). A journal in
one file is its own text in both, unchanged.

Lines count from 1 and end at `"\\n"` only, as both readers count them.
"""

from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cached_property

from app.infrastructure.beancount_journal import append, appended_line
from app.infrastructure.journal_rules import SourceIndex
from app.infrastructure.pragmas import blankable, pragmas


@dataclass(frozen=True)
class JournalPart:
    """One file. `name` is what people see and choose: relative to the main file's folder, or
    an absolute path when no relative one exists."""

    name: str
    text: str


@dataclass(frozen=True)
class FileLine:
    file: str
    line: int


def _separator(text: str) -> str:
    """What follows a file in the joined text, so that one blank line ends it."""
    if text.endswith("\n"):
        return "\n"
    return "\n\n" if text else ""


def _blank(text: str, main: bool) -> tuple[str, tuple[int, ...]]:
    """`text` with what a reader may not see as spaces, and the first line of each such part."""
    data = text.encode("utf-8")
    hidden = [found for found in pragmas(data) if blankable(found, main=main)]
    if not hidden:
        return text, ()
    pieces: list[str] = []
    done = 0
    for found in hidden:
        pieces.append(data[done : found.start].decode("utf-8"))
        statement = data[found.start : found.end].decode("utf-8")
        pieces.append("".join(char if char in "\r\n" else " " for char in statement))
        done = found.end
    pieces.append(data[done:].decode("utf-8"))
    return "".join(pieces), tuple(found.line for found in hidden)


@dataclass(frozen=True)
class JournalText:
    """A journal's files, the main one first."""

    parts: tuple[JournalPart, ...]

    @classmethod
    def single(cls, text: str, name: str = "") -> "JournalText":
        return cls((JournalPart(name, text),))

    @property
    def multiple(self) -> bool:
        return len(self.parts) > 1

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(part.name for part in self.parts)

    def _join(self, texts: tuple[str, ...]) -> str:
        if len(texts) == 1:
            return texts[0]
        separators = [_separator(part.text) for part in self.parts[:-1]]
        return "".join(t + s for t, s in zip(texts, [*separators, ""], strict=True))

    @cached_property
    def source(self) -> str:
        return self._join(tuple(part.text for part in self.parts))

    @cached_property
    def _blanked(self) -> tuple[tuple[str, tuple[int, ...]], ...]:
        # A journal that includes something has at least two files, so a lone file is read as it
        # is: an include that could not be followed there stays, and the reader refuses it.
        if not self.multiple:
            return ((self.parts[0].text, ()),)
        return tuple(_blank(part.text, index == 0) for index, part in enumerate(self.parts))

    @cached_property
    def readable(self) -> str:
        return self._join(tuple(text for text, _ in self._blanked))

    @cached_property
    def hidden_lines(self) -> tuple[int, ...]:
        """The first line in `source` of each statement `readable` leaves out."""
        return tuple(
            self.start_line(index) + line - 1
            for index, (_, lines) in enumerate(self._blanked)
            for line in lines
        )

    @cached_property
    def spans(self) -> tuple[tuple[int, int], ...]:
        """Where each file's own text begins and ends in `source`."""
        spans = []
        offset = 0
        for part in self.parts:
            spans.append((offset, offset + len(part.text)))
            offset += len(part.text) + len(_separator(part.text))
        return tuple(spans)

    @cached_property
    def _starts(self) -> tuple[int, ...]:
        starts = []
        line = 1
        for part in self.parts:
            starts.append(line)
            line += (part.text + _separator(part.text)).count("\n")
        return tuple(starts)

    def start_line(self, index: int) -> int:
        """The line of `source` where the file at `index` begins."""
        return self._starts[index]

    def part_of(self, line: int) -> int:
        """Which file holds a line of `source`; an empty file holds none."""
        index = bisect_right(self._starts, line) - 1
        return max(index, 0)

    def locate(self, line: int) -> FileLine:
        index = self.part_of(line)
        return FileLine(self.parts[index].name, line - self._starts[index] + 1)

    def index_of(self, name: str) -> int:
        for index, part in enumerate(self.parts):
            if part.name == name:
                return index
        raise KeyError("not a file of this journal")

    def text_of(self, name: str) -> str:
        return self.parts[self.index_of(name)].text

    def with_texts(self, texts: Mapping[str, str]) -> "JournalText":
        return JournalText(
            tuple(
                replace(part, text=texts[part.name]) if part.name in texts else part
                for part in self.parts
            )
        )

    def appended(self, name: str, addition: str) -> "JournalText":
        return self.with_texts({name: append(self.text_of(name), addition)})

    def appended_line(self, name: str) -> int:
        """The line of `source` where `appended(name, …)` puts the addition's first line."""
        index = self.index_of(name)
        return self._starts[index] + appended_line(self.parts[index].text) - 1

    def changed_from(self, other: "JournalText") -> tuple[str, ...]:
        """The names of the files whose text differs from `other`'s, in reading order."""
        before = {part.name: part.text for part in other.parts}
        return tuple(part.name for part in self.parts if before.get(part.name) != part.text)


def with_hidden(index: SourceIndex, files: JournalText) -> SourceIndex:
    """`index` of `files.readable`, with the statements left out counted as entries.

    Without them the text of the entry above would hold an `include`, and no edit of it would be
    accepted.
    """
    if not files.hidden_lines:
        return index
    return replace(index, headers=tuple(sorted({*index.headers, *files.hidden_lines})))
