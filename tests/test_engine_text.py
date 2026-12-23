"""The engine's copy of a journal. It needs no engine, so it runs on every platform."""

from datetime import date
from pathlib import Path

import pytest

from app.infrastructure.engine_text import EngineText, Shift, engine_text
from tools import perf_journal

FIXTURE = Path(__file__).parent / "fixtures" / "compatibility.beancount"
HEAD = "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"


def prepared(text: str) -> str:
    """The copy; the same lines as the journal, whatever else changed."""
    result = engine_text(text)
    assert result.text.count("\n") == text.count("\n")
    assert result.data == result.text.encode("utf-8")
    return result.text


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("source", ["compatibility", "tiny", "realistic", "written"])
def test_a_journal_that_needs_nothing_is_returned_as_it_is(source: str, newline: str) -> None:
    text = {
        "compatibility": lambda: FIXTURE.read_text(encoding="utf-8"),
        "tiny": lambda: perf_journal.build("tiny", date(2026, 12, 1))[0],
        "realistic": lambda: perf_journal.build("realistic", date(2026, 12, 1))[0],
        "written": lambda: HEAD + '2026-01-02 * "Café" "☕"\n  Expenses:Food 1 EUR\n',
    }[source]().replace("\n", newline)

    result = engine_text(text)

    assert result.text is text
    assert result.shifts == ()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        "; * Heading\n" + HEAD,
        ": a\n" + HEAD,
        HEAD + "* Later heading\n",
        '2026-01-02 note Assets:Cash "n"\n  dd: 2026-1-2\n',
        '2026-01-02 custom "x" 2026-1-2\n',
        'option "operating_currency" "EUR"\n',
        # Spaces that are the whole file, that end a line with text, that have a line break after
        # them or a comment, and a string that is never closed (the journal is refused anyway).
        "  ",
        HEAD + "2026-01-02 open A  ",
        HEAD + "  \n",
        HEAD + "  ; c",
        '2026-01-02 * "never\n  ',
        # Not directive dates, not even dates.
        "02026-1-3 open Assets:Cash EUR\n",
        "2026-1-3open Assets:Cash EUR\n",
        "2026/x open Assets:Cash EUR\n",
        "2026-1-x open Assets:Cash EUR\n",
        "2026-01/ open Assets:Cash EUR\n",
        # A bare mark, a tag and a mark with nothing after it are not headings.
        "*\n" + HEAD,
        "#\n" + HEAD,
        "*\r\n" + HEAD,
        "!\n" + HEAD,
        "#tag line\n" + HEAD,
        # Escapes the established reader keeps as they are.
        '2026-01-02 * "a\\"b \\\\ \\/ \\b \\f \\n \\r \\t \\\'"\n',
        '2026-01-02 * "\\0 \\7 \\u \\v \\x41"\n',
        '2026-01-02 * "a\\\nb"\n',
        '2026-01-02 * "a\\\\q"\n',
    ],
)
def test_text_that_is_fine_as_written_is_not_changed(text: str) -> None:
    result = engine_text(text)

    assert result.text is text
    assert result.shifts == ()


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "heading",
    ["* Accounts", "# Accounts", "#+STARTUP: overview", "! x", "& x", "? x", "% x", "** Sub", "*x"]
    + ["* Рахунки ☕", "#+", "# ", "*\t"],
)
def test_a_heading_on_the_first_line_becomes_spaces_of_the_same_length(
    heading: str, newline: str
) -> None:
    rest = newline + HEAD.replace("\n", newline)

    result = engine_text(heading + rest)

    assert result.text == " " * len(heading.encode("utf-8")) + rest
    assert len(result.data) == len((heading + rest).encode("utf-8"))
    assert result.shifts == ()


def test_a_heading_alone_in_the_file_becomes_spaces() -> None:
    assert prepared("* Accounts") == " " * 10
    assert prepared("* Accounts\r") == " " * 10 + "\r"


def test_a_heading_is_never_turned_into_a_comment() -> None:
    # A comment directly above a transaction is part of its identity.
    assert not prepared('* H\n2026-01-03 * "x"\n').lstrip().startswith(";")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-1-2 open A\n", "2026-01-02 open A\n"),
        ("2026/1/2 open A\n", "2026-01-02 open A\n"),
        ("2026-01/2 open A\n", "2026-01-02 open A\n"),
        # The engine refuses a slash on price and custom lines, whatever the digits.
        ("2026/01/02 price USD 1 EUR\n", "2026-01-02 price USD 1 EUR\n"),
        ('2026-01/02 custom "x" 1 EUR\n', '2026-01-02 custom "x" 1 EUR\n'),
        ("2026/01-02 open A\n", "2026-01-02 open A\n"),
        ("2026-1-02 open A\n", "2026-01-02 open A\n"),
        ("2026-12-3\topen A\n", "2026-12-03\topen A\n"),
        ('2026-1-2 * "x"\n  A 1\n', '2026-01-02 * "x"\n  A 1\n'),
        ("2026-1-2 price USD 1 EUR\n", "2026-01-02 price USD 1 EUR\n"),
        (
            '2026-1-2 custom "budget" A "monthly" 1 EUR\n',
            '2026-01-02 custom "budget" A "monthly" 1 EUR\n',
        ),
        ("2026-1-2 open A\n2026-1-3 open B\n", "2026-01-02 open A\n2026-01-03 open B\n"),
        (HEAD + "2026-1-2 open A", HEAD + "2026-01-02 open A"),
    ],
)
def test_a_short_date_is_padded_and_a_slash_becomes_a_dash(text: str, expected: str) -> None:
    assert prepared(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        # In a description that spans lines, or in a comment, it is text.
        '2026-01-02 * "a\n2026-1-3 open B\nc"\n',
        '2026-01-02 * "a\n2026-1-3 open B\\"\n2026-1-3 open B"\n',
        "; 2026-1-3 open B\n",
        "  ; 2026-1-3 open B\n",
        # And in a line that is read as nothing.
        HEAD + "* 2026-1-3 open B\n",
        "  2026-1-3 open B\n",
        # Neither a longer year nor a date that is not followed by a space.
        "02026-1-3 open B\n",
        "2026-1-3\n",
    ],
)
def test_a_date_that_is_text_is_not_padded(text: str) -> None:
    assert prepared(text) == text


def test_a_quote_in_a_comment_or_an_ignored_line_starts_no_string() -> None:
    text = (
        '; he said "hi\n* a "quote\n: and "another\n# "more\n'
        'Z "x\n2026-1-3 open A\n2026-1-4 open B ; "tail\n2026-1-5 open C\n'
    )

    assert prepared(text) == text.replace("2026-1-", "2026-01-0")


def test_a_quote_in_the_first_line_starts_no_string() -> None:
    assert prepared('* "heading\n2026-1-3 open A\n') == " " * 10 + "\n2026-01-03 open A\n"
    assert prepared(': "x\n2026-1-3 open A\n') == ': "x\n2026-01-03 open A\n'


@pytest.mark.parametrize("letter", ["q", "a", "U", "8", "é", " ", "\r", "z", "9", "B"])
def test_other_backslash_codes_lose_the_backslash(letter: str) -> None:
    text = f'2026-01-02 * "a\\{letter}b"\n'

    assert prepared(text) == f'2026-01-02 * "a{letter}b"\n'


@pytest.mark.parametrize("letter", list("\"\\/bfnrt'01234567uvx") + ["\n"])
def test_the_codes_the_engine_reads_are_left_alone(letter: str) -> None:
    text = f'2026-01-02 * "a\\{letter}b"\n'

    assert engine_text(text).text is text


def test_escapes_are_changed_in_every_string_and_only_there() -> None:
    text = (
        '2026-01-02 * "a\\qb" "c\\\\qd" "e\\\\\\qf"\n'
        '  note: "g\\ph"  ; "\\q"\n'
        '* "\\q"\n'
        '2026-01-03 * "multi\n\\q\n2026-1-3 open A\n"\n'
    )

    assert prepared(text) == (
        '2026-01-02 * "aqb" "c\\\\qd" "e\\\\qf"\n'
        '  note: "gph"  ; "\\q"\n'
        '* "\\q"\n'
        '2026-01-03 * "multi\nq\n2026-1-3 open A\n"\n'
    )


def test_a_string_that_is_never_closed_leaves_the_rest_alone() -> None:
    text = '2026-1-3 open A\n2026-01-04 * "never\n\\q\n2026-1-5 open B\n'

    assert prepared(text) == text.replace("2026-1-3", "2026-01-03")


@pytest.mark.parametrize(
    ("written", "padded"),
    [
        ('"usd"', '"USD"'),
        ('"Usd"', '"USD"'),
        ('" usd "', '"USD"  '),
        ('"usd "', '"USD" '),
        ('"EUR"', '"EUR"'),
        ('"brk.b"', '"BRK.B"'),
        ('"vt"', '"VT"'),
        ('"VT"', '"VT"'),
        ('"euro"', '"EURO"'),
    ],
)
def test_a_lowercase_operating_currency_is_written_in_capitals_to_the_same_length(
    written: str, padded: str
) -> None:
    text = f'option "operating_currency" {written}\n2026-01-02 open A\n'

    result = engine_text(text)

    assert result.text == f'option "operating_currency" {padded}\n2026-01-02 open A\n'
    assert len(result.data) == len(text.encode("utf-8"))
    assert result.shifts == ()


@pytest.mark.parametrize(
    "text",
    [
        'option "operating_currency" "eur."\n',
        'option "operating_currency" "1usd"\n',
        'option "operating_currency" ""\n',
        'option "title" "usd"\n',
        '; option "operating_currency" "usd"\n',
        ' option "operating_currency" "usd"\n',
        'pushtag "operating_currency" "usd"\n',
        '2026-01-02 * "x" "operating_currency" "usd"\n',
        '2026-01-02 * "a\noption "operating_currency" "usd"\n"\n',
        HEAD + '* option "operating_currency" "usd"\n',
        'option "operating_currency"\n',
    ],
)
def test_other_operating_currency_text_is_not_changed(text: str) -> None:
    assert engine_text(text).text is text


def test_the_option_may_be_written_without_spaces() -> None:
    assert prepared('option"operating_currency""usd"\n') == 'option"operating_currency""USD"\n'


@pytest.mark.parametrize(
    ("line", "read"),
    [
        ('option "operating_currency" "\\eur"', 'option "operating_currency" "EUR"'),
        ('option "operating_currency" "u\\sd"', 'option "operating_currency" "USD"'),
        ('option "op\\erating_currency" "eur"', 'option "operating_currency" "EUR"'),
        ('option "op\\erating_currency" "\\eu\\r"', None),
        ('option "operating_currency" "\\EUR"', 'option "operating_currency" "EUR"'),
    ],
    ids=["value", "inside value", "name", "a code Beancount reads as another", "capitals"],
)
def test_a_needless_backslash_does_not_keep_a_currency_in_lowercase(
    line: str, read: str | None
) -> None:
    after = "\n2026-1-2 open A\n"

    result = engine_text(line + after)

    # `\\r` is a carriage return, so that value is no currency code and stays for the engine.
    expected = read or 'option "operating_currency" "eu\\r"'
    assert result.text == expected + "\n2026-01-02 open A\n"
    # A column after the dropped backslashes is still the file's.
    at = result.data.index(b"\n")
    assert result.original_offset(at) == len(line)


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    ("first", "again"),
    [
        ('option "title" "a"', 'option "title" "a"'),
        ('option "operating_currency" "EUR"', 'option "operating_currency" "eur"  ; again'),
        ('option "render_commas" "TRUE" ; Ж', 'option"render_commas""TRUE"'),
        ('option "title" "a \\"b\\""', 'option "t\\itle" "a \\"b\\""'),
    ],
    ids=["the same", "lowercase with a comment", "without spaces", "quotes"],
)
def test_an_option_written_again_is_blank_for_the_engine_only(
    first: str, again: str, newline: str
) -> None:
    text = f"{first}\n{again}\n2026-01-02 open A\n".replace("\n", newline)

    result = engine_text(text)

    engine, read = result.text.split(newline), result.data.decode("utf-8").split(newline)
    assert engine[0] == read[0] and engine[0].startswith("option")
    # Blank for the engine, byte for byte; what reads the lines itself still finds it.
    assert engine[1] == " " * len(read[1].encode("utf-8"))
    assert read[1].startswith("option")
    assert engine[2:] == read[2:] == text.split(newline)[2:]


@pytest.mark.parametrize(
    "text",
    [
        'option "title" "a"\noption "title" "b"\n',
        'option "operating_currency" "EUR"\noption "operating_currency" "USD"\n',
        'option "title" "a"\noption "documents" "a"\n',
        'option "title" "a"\n; option "title" "a"\n',
        'option "title" "a"\n* option "title" "a"\n',
        'option "title" "a"\n2026-01-02 * "x\noption "title" "a"\n"\n',
        'option "title" "a"\n  option "title" "a"\n',
        'option "title" "a"\noption "title" "a" junk\n',
    ],
)
def test_only_an_option_line_written_again_as_it_was_is_blanked(text: str) -> None:
    assert engine_text(text).text is text


def test_every_change_in_one_journal() -> None:
    text = (
        '* Book\noption "operating_currency" "usd"\n2026-1-2 open Assets:Cash EUR\n'
        '2026-1-3 * "a\\qb"\n  Assets:Cash 1 EUR\n'
    )

    assert prepared(text) == (
        '      \noption "operating_currency" "USD"\n2026-01-02 open Assets:Cash EUR\n'
        '2026-01-03 * "aqb"\n  Assets:Cash 1 EUR\n'
    )


@pytest.mark.parametrize(
    "tail", ["  ", "\t", " \t ", "\n  ", "; c\n  ", "* H\n  ", "  \n  ", "\n\t \t"]
)
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_last_line_of_spaces_and_tabs_with_no_line_break_is_dropped(
    tail: str, newline: str
) -> None:
    text = (HEAD + tail).replace("\n", newline)

    assert prepared(text) == text.rstrip(" \t")


def test_a_last_line_of_spaces_after_nothing_but_a_line_break_is_dropped() -> None:
    assert prepared("\n  ") == "\n"


def test_a_last_line_of_spaces_is_dropped_along_with_other_changes() -> None:
    assert prepared("* H\n2026-1-2 open A\n  ") == "   \n2026-01-02 open A\n"


def test_a_very_long_run_of_short_dates_is_changed() -> None:
    text = "".join(f"2026-1-{day % 9 + 1} open A{day}\n" for day in range(2000))

    assert prepared(text) == text.replace("2026-1-", "2026-01-0")


class TestOriginalOffset:
    def test_without_changes_in_length_an_offset_is_unchanged(self) -> None:
        result = engine_text("* H\n2026-01-02 open A\n")

        assert [result.original_offset(offset) for offset in (0, 3, 4, 10)] == [0, 3, 4, 10]

    def test_a_widened_date(self) -> None:
        text = "2026-1-2 open A\n"
        result = engine_text(text)

        assert result.text == "2026-01-02 open A\n"
        # Both zeros map to where they were added: `2026-01-02 open A` from `2026-1-2 open A`.
        expected = {0: 0, 4: 4, 5: 5, 6: 5, 7: 6, 8: 7, 9: 7, 10: 8, 11: 9, 17: 15}
        assert {offset: result.original_offset(offset) for offset in expected} == expected

    def test_a_dropped_backslash(self) -> None:
        text = '"a\\qb" x\n'
        result = engine_text("2026-01-02 * " + text)
        assert result.text == '2026-01-02 * "aqb" x\n'

        # The `q` is at 15 in the copy and at 16 in the journal.
        assert result.original_offset(14) == 14
        assert result.original_offset(15) == 16
        assert result.original_offset(17) == 18

    def test_several_changes_on_one_line_and_on_several_lines(self) -> None:
        text = '2026-1-2 * "a\\qb" "c\\rd" "e\\fg"\n2026-1-3 open A ; "\n'
        result = engine_text(text)
        assert result.text == '2026-01-02 * "aqb" "c\\rd" "e\\fg"\n2026-01-03 open A ; "\n'

        for offset, byte in enumerate(result.data):
            original = result.original_offset(offset)
            if byte in b"aqbcdefg\\rf'":
                assert text.encode()[original] == byte
        # The second line starts two bytes (one padding, one dropped backslash) later.
        assert result.original_offset(result.text.index("\n") + 1) == text.index("\n") + 1

    def test_without_shifts_it_is_the_identity(self) -> None:
        assert EngineText("x", b"x").original_offset(5) == 5

    def test_shifts_are_ascending(self) -> None:
        shifts = engine_text('2026-1-2 * "a\\qb"\n2026-1-3 open A\n').shifts

        assert shifts == tuple(sorted(shifts))
        assert shifts[0] == Shift(5, 6, 1)
        assert [shift.added for shift in shifts] == [1, 2, 1, 2, 3]

    def test_a_dropped_last_line_of_spaces(self) -> None:
        result = engine_text(HEAD + "  ")

        assert result.text == HEAD
        assert result.shifts == (Shift(len(HEAD), len(HEAD), -2),)
        assert [result.original_offset(offset) for offset in (0, 10, len(HEAD) - 1)] == [
            0,
            10,
            len(HEAD) - 1,
        ]
        assert result.original_offset(len(HEAD)) == len(HEAD) + 2
