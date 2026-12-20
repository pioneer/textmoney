"""The accounting engine that ships in the apps: versions, hostile input and licence notices.

Never skipped: ``uv sync`` installs the package. Synthetic journals only.
"""

import tomllib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import textmoney_engine

from tools import engine_build

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Assets:Bank EUR\n"


def toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def transaction(amount: str) -> str:
    return f'{ACCOUNTS}2026-01-02 * "c"\n  Assets:Cash ({amount}) EUR\n  Assets:Bank\n'


def error_codes(loaded: textmoney_engine.Loaded) -> list[object]:
    return [finding["code"] for finding in textmoney_engine.errors(loaded.findings())]


def test_every_app_and_the_development_environment_pin_the_same_engine() -> None:
    version = toml(ROOT / "engine/pyproject.toml")["project"]["version"]
    project = toml(ROOT / "pyproject.toml")
    pin = f"textmoney-engine=={version}"
    assert pin in project["dependency-groups"]["dev"]
    for platform in ("android", "linux", "windows"):
        assert project["tool"]["flet"][platform]["dependencies"] == [pin]
    # Web, macOS and iOS have no wheel, so the shared dependencies must not ask for one.
    assert not any("textmoney-engine" in item for item in project["project"]["dependencies"])


def test_a_synthetic_journal_gives_exact_balances() -> None:
    loaded = textmoney_engine.load_text(transaction("10 / 3"))
    assert error_codes(loaded) == []
    third = Decimal("3.333333333333333333333333333")
    assert textmoney_engine.balances(loaded.postings()) == {
        ("Assets:Cash", "EUR"): third,
        ("Assets:Bank", "EUR"): -third,
    }


@pytest.mark.parametrize(
    "amount,code",
    [("1 / 0", "division-by-zero"), ("+".join(["1"] * 150_000), "input-refused")],
    ids=["division-by-zero", "line-over-256-KiB"],
)
def test_hostile_input_is_a_finding_not_a_crash(amount: str, code: str) -> None:
    loaded = textmoney_engine.load_text(transaction(amount))
    assert error_codes(loaded) == [code]
    assert loaded.postings() == []
    assert not loaded.syntax(0)["ok"]


def test_a_long_expression_does_not_overflow_the_stack() -> None:
    loaded = textmoney_engine.load_text(transaction("+".join(["1"] * 20_000)))
    assert loaded.syntax(0)["ok"]
    assert error_codes(loaded) == []


def test_shipped_notices_match_the_locked_components() -> None:
    text = engine_build.NOTICES.read_text(encoding="utf-8")
    assert text.splitlines()[0] == f"Cargo.lock SHA-256: {engine_build.lock_digest()}", (
        "Run `uv run inv engine-notices`."
    )
    (lazy_format,) = [
        package["version"]
        for package in toml(ROOT / "engine/Cargo.lock")["package"]
        if package["name"] == "lazy_format"
    ]
    assert f"lazy_format {lazy_format}\nLicence: MPL-2.0" in text
    assert f"Source code: https://crates.io/crates/lazy_format/{lazy_format}." in text
    assert "Mozilla Public License Version 2.0" in text


LEFT_OUT = (
    "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Assets:Usd USD\n"
    "2026-01-01 open Expenses:Food\n"
)


def rows_of(body: str) -> dict:
    rows = textmoney_engine.load_text(LEFT_OUT + body, rows=True).rows
    assert rows is not None
    return rows


def test_rows_fill_in_a_left_out_amount_and_say_where_it_came_from() -> None:
    rows = rows_of('2026-01-02 * "c"\n  Expenses:Food 1.50 EUR\n  Assets:Cash\n')

    assert rows["refusal"] is None
    assert rows["filled"] == [(0, (0, 1))]
    postings = rows["transactions"][0][5]
    assert [(p[0], p[1], p[2]) for p in postings] == [
        ("Expenses:Food", Decimal("1.50"), "EUR"),
        ("Assets:Cash", Decimal("-1.50"), "EUR"),
    ]


def test_rows_of_a_journal_without_left_out_amounts_have_no_origins() -> None:
    rows = rows_of('2026-01-02 * "c"\n  Expenses:Food 1.50 EUR\n  Assets:Cash -1.50 EUR\n')

    assert rows["refusal"] is None
    assert rows["filled"] == []


def test_a_line_worked_out_as_zero_has_no_row_and_one_standing_for_several_has_several() -> None:
    zero = rows_of(
        '2026-01-02 * "c"\n  Expenses:Food 1 EUR\n  Expenses:Food -1 EUR\n  Assets:Cash\n'
    )
    several = rows_of(
        '2026-01-02 * "c"\n  Expenses:Food 1 EUR\n  Expenses:Food 2 USD\n  Assets:Cash\n'
    )

    assert zero["filled"] == [(0, (0, 1))]
    assert several["filled"] == [(0, (0, 1, 2, 2))]


def test_a_left_out_amount_after_another_transaction_is_found_by_its_line() -> None:
    rows = rows_of(
        '2026-01-02 * "a"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n'
        '2026-01-03 * "b"\n  Assets:Cash\n  Expenses:Food 2 EUR\n'
    )

    assert rows["filled"] == [(1, (0, 1))]
    assert rows["transactions"][1][5][0][1] == Decimal("-2")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ('2026-01-02 * "c"\n  Expenses:Food\n  Assets:Cash\n', "missing"),
        ('2026-01-02 * "c"\n  Expenses:Food 1 EUR {}\n  Assets:Cash\n', "posting"),
    ],
)
def test_a_transaction_that_cannot_be_read_is_refused_with_a_code(body: str, code: str) -> None:
    refusal = rows_of(body)["refusal"]

    assert refusal is not None and refusal[2] == code


PADDED = (
    "2026-01-01 open Equity:Opening-Balances\n2026-01-01 open Expenses:Food\n"
    "2026-01-01 open Income:Pay\n"
)


def paddings_of(body: str) -> list[tuple]:
    rows = textmoney_engine.load_text(LEFT_OUT + PADDED + body, rows=True).rows
    assert rows is not None and rows["refusal"] is None
    return rows["paddings"]


def test_rows_hand_over_what_a_pad_adds_as_the_engine_gives_it() -> None:
    padded = paddings_of(
        "2026-01-01 pad Assets:Cash Equity:Opening-Balances\n"
        '2026-01-05 * "c"\n  Expenses:Food 4.50 EUR\n  Assets:Cash -4.50 EUR\n'
        "2026-01-10 balance Assets:Cash 100.123 EUR\n"
    )

    assert padded == [
        (
            7,
            date(2026, 1, 1),
            "Assets:Cash",
            Decimal("104.623"),
            "Equity:Opening-Balances",
            Decimal("-104.623"),
            "EUR",
            11,
        )
    ]


def test_a_padding_may_be_negative() -> None:
    padded = paddings_of(
        "2026-01-01 pad Assets:Cash Equity:Opening-Balances\n"
        '2026-01-02 * "c"\n  Assets:Cash 50 EUR\n  Income:Pay -50 EUR\n'
        "2026-01-10 balance Assets:Cash 20 EUR\n"
    )

    assert [(row[3], row[5]) for row in padded] == [(Decimal("-30"), Decimal("30"))]


def test_each_pad_is_a_row_in_date_order() -> None:
    padded = paddings_of(
        "2026-01-01 pad Assets:Cash Equity:Opening-Balances\n"
        "2026-01-10 balance Assets:Cash 100 EUR\n"
        "2026-01-11 pad Assets:Bank Equity:Opening-Balances\n"
        "2026-01-20 balance Assets:Bank 7 EUR\n"
    )

    assert [(row[0], row[1], row[2]) for row in padded] == [
        (7, date(2026, 1, 1), "Assets:Cash"),
        (9, date(2026, 1, 11), "Assets:Bank"),
    ]


def test_a_journal_without_a_pad_has_no_paddings_and_a_pad_that_adds_nothing_has_none() -> None:
    assert paddings_of('2026-01-02 * "c"\n  Expenses:Food 1 EUR\n  Assets:Cash -1 EUR\n') == []
    assert paddings_of("2026-01-01 pad Assets:Cash Equity:Opening-Balances\n") == []


def test_a_pad_with_a_commodity_code_beancount_takes_has_no_refusal() -> None:
    # The domain takes every code the parser reads (`beancount_currency` in `engine/src/rows.rs`),
    # so no text reaches its `currency` refusal; the rule itself is tested in Rust.
    body = (
        "2026-01-01 pad Assets:Cash Equity:Opening-Balances\n"
        "2026-01-10 balance Assets:Cash 5 EURO\n"
    )
    rows = textmoney_engine.load_text(LEFT_OUT + PADDED + body, rows=True).rows

    assert rows is not None
    assert rows["refusal"] is None
