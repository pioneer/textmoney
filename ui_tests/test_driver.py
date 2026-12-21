"""The driver's own failure messages, checked without a window."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ui_tests.driver import Driver, transactions
from ui_tests.journal import synthetic_journal

pytestmark = pytest.mark.asyncio


class FakeFinder:
    def __init__(self, count: int) -> None:
        self.count = count

    @property
    def first(self) -> "FakeFinder":
        return self

    def at(self, index: int) -> "FakeFinder":
        return self


class FakeTester:
    """Finds `present` once, whatever the query, and records taps."""

    def __init__(self, present: dict[str, int]) -> None:
        self.present = present
        self.taps: list[Any] = []
        self.pumps = 0

    async def find_by_text(self, text: str) -> FakeFinder:
        return FakeFinder(self.present.get(text, 0))

    async def find_by_text_containing(self, pattern: str) -> FakeFinder:
        return FakeFinder(sum(n for text, n in self.present.items() if pattern in text))

    async def find_by_key(self, key: str) -> FakeFinder:
        return FakeFinder(self.present.get(key, 0))

    async def pump(self, milliseconds: int) -> None:
        self.pumps += 1

    async def tap(self, finder: FakeFinder) -> None:
        self.taps.append(finder)


def driver(tmp_path: Path, **present: int) -> Driver:
    app: Any = SimpleNamespace(tester=FakeTester(present))
    return Driver(app, tmp_path, "desktop")


async def test_waiting_for_a_missing_text_names_it_and_gives_up(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match=r"Timed out after 0\.3 s.*'Never shown'"):
        await driver(tmp_path).wait_for_text("Never shown", timeout=0.3)


async def test_waiting_for_a_text_to_go_names_it_and_gives_up(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match=r"'Stays'.*disappear"):
        await driver(tmp_path, Stays=1).wait_for_gone("Stays", timeout=0.3)


async def test_a_text_that_is_already_there_needs_no_wait(tmp_path: Path) -> None:
    await driver(tmp_path, Here=1).wait_for_text("Here", timeout=0.3)


async def test_tapping_text_that_matches_several_controls_is_refused(tmp_path: Path) -> None:
    ambiguous = driver(tmp_path, Twice=2)
    with pytest.raises(AssertionError, match="2 controls show 'Twice'"):
        await ambiguous.tap_text("Twice")
    assert ambiguous.tester.taps == []
    await ambiguous.tap_text("Twice", index=1)
    assert len(ambiguous.tester.taps) == 1


async def test_tapping_text_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="No control shows 'Absent'"):
        await driver(tmp_path).tap_text("Absent")


async def test_typing_needs_exactly_one_field_with_the_key(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="0 fields have the key 'missing'"):
        await driver(tmp_path).enter_text("missing", "x")


async def test_waiting_for_the_journal_reports_what_never_happened(tmp_path: Path) -> None:
    (tmp_path / "textmoney.beancount").write_text("", encoding="utf-8")
    with pytest.raises(AssertionError, match="the new expense"):
        await driver(tmp_path).wait_for_journal(lambda text: "x" in text, "the new expense", 0.3)


async def test_the_synthetic_journal_is_valid_beancount() -> None:
    entries = transactions(synthetic_journal())
    assert [entry.narration for entry in entries] == ["Opening balances", "Synthetic bakery"]
    assert entries[-1].time == "09:30"


async def test_a_tap_that_shows_nothing_is_repeated_and_reported(tmp_path: Path) -> None:
    quiet = driver(tmp_path, Add=1)
    with pytest.warns(UserWarning, match="tapping again"), pytest.raises(AssertionError):
        await quiet.tap_text_until("Add", "Form", attempts=2, wait=0.2)
    assert len(quiet.tester.taps) == 2  # type: ignore[attr-defined]


async def test_a_tap_that_works_is_not_repeated(tmp_path: Path) -> None:
    shown = driver(tmp_path, Add=1, Form=1)
    await shown.tap_text_until("Add", "Form")
    assert len(shown.tester.taps) == 1  # type: ignore[attr-defined]
