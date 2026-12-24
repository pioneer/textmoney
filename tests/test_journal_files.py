"""Joining a journal's files into one text and finding the way back."""

import pytest

from app.infrastructure.journal_files import FileLine, JournalPart, JournalText
from app.infrastructure.leftover_comments import open_quote_line


def journal(*texts: str) -> JournalText:
    return JournalText(
        tuple(JournalPart(f"{index}.beancount", text) for index, text in enumerate(texts))
    )


def test_one_file_is_its_own_text() -> None:
    text = 'include "a"\n; kept\n'
    files = JournalText.single(text, "main.beancount")
    assert files.source is text and files.readable is text
    assert not files.multiple and not files.hidden_lines


def test_lines_are_found_in_their_files() -> None:
    files = journal("a\nb", "", "c\r\nd\r\n", "; only a comment\n")
    assert files.source == "a\nb\n\nc\r\nd\r\n\n; only a comment\n"
    lines = files.source.split("\n")
    for number, line in enumerate(lines, start=1):
        at = files.locate(number)
        if line.strip():
            assert files.text_of(at.file).split("\n")[at.line - 1] == line
    assert files.locate(1) == FileLine("0.beancount", 1)
    assert files.locate(4) == FileLine("2.beancount", 1)


def test_hidden_statements_keep_length_and_lines() -> None:
    main = 'include "1.beancount"\r\noption "title" "Main"\r\n'
    part = (
        'option "title" "two\r\nlines"\r\nplugin "x"\r\noption "operating_currency" "UAH"\r\n'
        '; include "no"\r\n* include "no"\r\n2026-01-01 note A:B "\r\ninclude "no""\r\n'
    )
    files = journal(main, part)
    readable = files.readable
    assert len(readable) == len(files.source)
    assert readable.count("\n") == files.source.count("\n")
    assert readable.count("\r") == files.source.count("\r")
    assert 'option "title" "Main"' in readable and "operating_currency" in readable
    assert "plugin" not in readable and "two" not in readable
    assert readable.count("include") == 3
    # Where each hidden statement starts.
    assert tuple(files.hidden_lines) == (1, 4, 6)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ('2026-01-01 note A:B "closed"\n', None),
        ('; a " in a comment\n* a " in a heading\n', None),
        ('\n2026-01-01 note A:B "open\n', 2),
        ('"a\\"\n', 1),
    ],
)
def test_a_string_left_open_is_found(text: str, line: int | None) -> None:
    assert open_quote_line(text) == line


def test_appending_keeps_the_line_endings_of_the_file() -> None:
    files = journal("; a\n", "; b\r\n")
    after = files.appended("1.beancount", "; new")
    assert after.text_of("0.beancount") == "; a\n"
    assert after.text_of("1.beancount").startswith("; b\r\n")
    assert after.text_of("1.beancount").endswith("; new\r\n")
    assert after.changed_from(files) == ("1.beancount",)
    line = files.appended_line("1.beancount")
    assert after.source.split("\n")[line - 1].strip() == "; new"
