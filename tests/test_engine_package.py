"""The accounting engine that ships in the apps: versions, hostile input and licence notices.

Never skipped: ``uv sync`` installs the package. Synthetic journals only.
"""

import tomllib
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
