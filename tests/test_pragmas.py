"""Which statements may be hidden from the reader, compared with Beancount's loader."""

import asyncio
from pathlib import Path

import pytest
from beancount import loader
from beancount.parser import options as beancount_options

from app.domain.ledger import JournalRefused
from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.engines import reader_factory
from app.infrastructure.pragmas import blankable, pragmas
from app.journal import FILENAME, Journal

# A value Beancount takes and one it refuses, where it refuses any.
VALUES: dict[str, tuple[str, str | None]] = {
    "title": ("Books", None),
    "name_assets": ("Assets", None),
    "name_liabilities": ("Liabilities", None),
    "name_equity": ("Equity", None),
    "name_income": ("Income", None),
    "name_expenses": ("Expenses", None),
    "account_previous_balances": ("Opening:Balances", "lower"),
    "account_previous_earnings": ("Earnings:Previous", "a:b"),
    "account_previous_conversions": ("Conversions:Previous", "Bad Name"),
    "account_current_earnings": ("Earnings:Current", ""),
    "account_current_conversions": ("Conversions:Current", "a_b"),
    "account_unrealized_gains": ("Earnings:Unrealized", ":"),
    "account_rounding": ("Rounding", "x:"),
    "conversion_currency": ("NOTHING", None),
    "inferred_tolerance_default": ("USD:0.01", "USD"),
    "tolerance_multiplier": ("1.1", "much"),
    "infer_tolerance_from_cost": ("TRUE", None),
    "documents": ("docs", None),
    "operating_currency": ("UAH", None),
    "render_commas": ("TRUE", None),
    "plugin_processing_mode": ("raw", "sometimes"),
    "long_string_maxlines": ("10", None),
    "booking_method": ("FIFO", "BEST"),
    "insert_pythonpath": ("TRUE", None),
    "use_precise_interpolation": ("TRUE", None),
    "display_precision": ("USD:0.01", None),
    "allow_pipe_separator": ("TRUE", None),
    "allow_deprecated_none_for_tags_and_links": ("TRUE", None),
    "inferred_tolerance_multiplier": ("1.1", None),
}


def known_options() -> list[str]:
    """Every option a journal may set, so that a new one fails the tests below."""
    return sorted(
        name
        for name, group in (
            (descriptor.options[0].name, descriptor)
            for descriptor in beancount_options.PUBLIC_OPTION_GROUPS
        )
    )


def test_every_known_option_has_values_to_try() -> None:
    assert set(known_options()) - set(VALUES) == set()


def test_blanked_statements_are_those_beancount_accepts_and_ignores(tmp_path: Path) -> None:
    cases = [
        f'option "{name}" "{value}"\n'
        for name, pair in VALUES.items()
        for value in pair
        if value is not None
    ] + [
        'option "no_such_option" "1"\n',
        'option "filename" "x"\n',
        'option "title"\n',
        'option title "x"\n',
        'option "title" "x" "y"\n',
        'option "title" "x" ; comment\n',
        'include "none.beancount" extra\n',
        "include none.beancount\n",
        "include\n",
        'plugin "beancount.plugins.auto_accounts"\n',
        'plugin "beancount.plugins.auto_accounts" "config"\n',
        "plugin auto_accounts\n",
    ]
    main = tmp_path / "main.beancount"
    main.write_text('include "part.beancount"\n')
    for statement in cases:
        (found,) = pragmas(statement.encode())
        hidden = blankable(found, main=False)
        # Stricter than Beancount: the root names stay as they are, and `display_precision` in
        # an included file stops Beancount 3.2.3 itself.
        if found.option is not None and found.option[0].startswith(("name_", "display_prec")):
            assert not hidden, statement
            continue
        (tmp_path / "part.beancount").write_text(statement)
        _, errors, _ = loader.load_file(str(main))
        if found.option is not None and found.option[0] == "operating_currency":
            assert not hidden, statement
        else:
            assert hidden is (errors == []), (statement, errors)


@pytest.mark.parametrize("statement", ['include "a"\n', 'include "a" ; x\r\n'])
def test_the_main_file_hides_only_its_includes(statement: str) -> None:
    (include,) = pragmas(statement.encode())
    assert blankable(include, main=True) and include.include == "a"
    (option,) = pragmas(b'option "title" "x"\n')
    assert not blankable(option, main=True) and blankable(option, main=False)


@pytest.mark.parametrize("new_engine", [False, True], ids=["old", "new"])
@pytest.mark.parametrize(
    "statement",
    [
        'option "title" "Books"\n',
        'option "booking_method" "FIFO"\n',
        'option "booking_method" "BEST"\n',
        'option "account_rounding" "x:"\n',
        'option "tolerance_multiplier" "much"\n',
        'option "no_such_option" "1"\n',
        'option "title" "two\nlines"\n',
        'plugin "beancount.plugins.auto_accounts"\n',
        "plugin auto_accounts\n",
    ],
)
def test_both_readers_open_what_beancount_opens(
    tmp_path: Path, new_engine: bool, statement: str
) -> None:
    main = tmp_path / FILENAME
    main.write_text('include "part.beancount"\n')
    (tmp_path / "part.beancount").write_text(statement)
    _, errors, _ = loader.load_file(str(main))
    journal = Journal(DesktopFolder(str(tmp_path), FILENAME), reader=reader_factory(new_engine))
    if errors:
        with pytest.raises(JournalRefused) as refused:
            asyncio.run(journal.load())
        assert refused.value.file == "part.beancount"
    else:
        asyncio.run(journal.load())
        assert journal.ready
