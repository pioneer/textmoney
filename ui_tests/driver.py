"""Helpers over Flet's `Tester`: find controls by the app's own labels, wait, read the journal."""

import asyncio
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import flet as ft

from app.journal import FILENAME
from app.localization import format_amount, translate
from app.ui.finance import mobile_destination_groups, navigation_key

if TYPE_CHECKING:
    from flet.testing import FletTestApp
    from flet.testing.finder import Finder

POLL_SECONDS = 0.1


def label(key: str, **values: object) -> str:
    """The English text of a catalogue key, so tests never repeat catalogue wording."""
    return translate("en", key, **values)


def money(amount: str, currency: str) -> str:
    """An amount as the app shows it (English, grouped, signed with a real minus)."""
    return format_amount(Decimal(amount), "en", currency)


@dataclass(frozen=True)
class Transaction:
    """One transaction of the journal, read by official Beancount rather than by the app."""

    date: str
    narration: str
    time: str | None
    postings: tuple[tuple[str, Decimal, str], ...]


def transactions(text: str) -> list[Transaction]:
    """Parse a journal with official Beancount; any error in it fails the test."""
    from beancount import loader
    from beancount.core import data

    entries, errors, _options = loader.load_string(text)
    assert not errors, [error.message for error in errors]
    return [
        Transaction(
            entry.date.isoformat(),
            entry.narration or "",
            entry.meta.get("time"),
            tuple(
                (posting.account, posting.units.number, posting.units.currency)
                for posting in entry.postings
                if posting.units is not None and posting.units.number is not None
            ),
        )
        for entry in entries
        if isinstance(entry, data.Transaction)
    ]


@dataclass
class Driver:
    """One running app: its window, its journal folder and the layout it was started in."""

    app: "FletTestApp"
    folder: Path
    layout: str

    @property
    def journal(self) -> Path:
        return self.folder / FILENAME

    @property
    def phone(self) -> bool:
        return self.layout == "phone"

    @property
    def tester(self) -> Any:
        return self.app.tester

    @property
    def view(self) -> Any:
        """The app's `FinanceView`; host mode runs it in this process, so tests may read it."""
        safe_area: Any = self.app.page.controls[0]
        return safe_area.content

    async def wait_until_loaded(self, timeout: float = 30.0) -> None:
        """Wait until the journal is loaded and the add-transaction button is enabled."""

        async def loaded() -> bool:
            view = self.view
            return bool(view.journal and view.journal.ready and not view.fab.disabled)

        await self.wait_until(loaded, "the journal to load", timeout)
        # The enabled button reaches the Flutter side with the next frames.
        await self.pump(300)

    async def wait_until_refused(self, timeout: float = 30.0) -> None:
        """Wait until the view that stands in for a refused journal is in the window."""
        await self.wait_for_text(label("refused_title"), timeout)
        # The navigation and the other controls around the view arrive with the next frames.
        await self.pump(300)

    async def pump(self, milliseconds: int = 100) -> None:
        await self.tester.pump(milliseconds)

    async def count(self, text: str) -> int:
        finder: Finder = await self.tester.find_by_text(text)
        return finder.count

    async def count_containing(self, text: str) -> int:
        finder: Finder = await self.tester.find_by_text_containing(text)
        return finder.count

    async def wait_until(
        self, condition: Callable[[], Any], description: str, timeout: float = 15.0
    ) -> None:
        """Pump frames until `await condition()` is truthy; fail with `description` otherwise.

        `pump_and_settle` is not used: a progress ring or the journal poll can keep
        frames scheduled for ever.
        """
        started = time.monotonic()
        while True:
            if await condition():
                return
            if time.monotonic() - started > timeout:
                raise AssertionError(f"Timed out after {timeout:g} s waiting for {description}.")
            await self.pump(int(POLL_SECONDS * 1000))

    async def wait_for_text(self, text: str, timeout: float = 15.0) -> None:
        await self.wait_until(
            lambda: self._has(self.count, text), f"the text {text!r} to appear", timeout
        )

    async def wait_for_text_containing(self, text: str, timeout: float = 15.0) -> None:
        await self.wait_until(
            lambda: self._has(self.count_containing, text),
            f"text containing {text!r} to appear",
            timeout,
        )

    async def wait_for_gone(self, text: str, timeout: float = 15.0) -> None:
        await self.wait_until(
            lambda: self._has(self.count, text, absent=True),
            f"the text {text!r} to disappear",
            timeout,
        )

    @staticmethod
    async def _has(counter: Callable[[str], Any], text: str, *, absent: bool = False) -> bool:
        found = await counter(text) > 0
        return found != absent

    async def tap_text(self, text: str, *, index: int | None = None) -> None:
        """Tap the one control showing `text`; several matches need a deliberate `index`."""
        finder: Finder = await self.tester.find_by_text(text)
        if finder.count == 0:
            raise AssertionError(f"No control shows {text!r}.")
        if index is None and finder.count != 1:
            raise AssertionError(f"{finder.count} controls show {text!r}; pass index= to choose.")
        await self.tester.tap(finder if index is None else finder.at(index))
        await self.pump()

    async def tap_text_until(
        self, text: str, expected: str, *, attempts: int = 3, wait: float = 4.0
    ) -> None:
        """Tap `text` until `expected` shows. A tap can be lost while the machine is busy.

        The first tap after start-up is sometimes dropped when the host is heavily loaded.
        A retry is reported as a warning, so a test never hides a flake it had to repeat.
        """
        await self._tap_until(
            lambda: self.tap_text(text), repr(text), expected, attempts=attempts, wait=wait
        )

    async def _tap_until(
        self,
        tap: Callable[[], Any],
        what: str,
        expected: str,
        *,
        attempts: int = 3,
        wait: float = 4.0,
    ) -> None:
        for attempt in range(1, attempts + 1):
            await tap()
            try:
                await self.wait_for_text(expected, timeout=wait)
            except AssertionError:
                if attempt == attempts:
                    raise
                warnings.warn(
                    f"Tapping {what} did not show {expected!r}; tapping again.", stacklevel=3
                )
            else:
                return

    async def open_add_transaction(self) -> None:
        """Open the form: a phone has a bare plus in its bar, the desktop a labeled button."""
        expected = label("crud_description_label")
        if self.phone:
            await self._tap_until(
                lambda: self.tap_key(navigation_key("add")), "the add button", expected
            )
        else:
            await self.tap_text_until(label("add_transaction"), expected)

    async def wait_until_adding_is_blocked(self) -> None:
        """The desktop drops its add button; a phone keeps the one in the bar, disabled."""
        if not self.phone:
            await self.wait_for_gone(label("add_transaction"))
            return

        async def disabled() -> bool:
            return bool(self.view.bottom_add.disabled)

        await self.wait_until(disabled, "the add button to be disabled")

    async def wait_until_adding_is_possible(self) -> None:
        if not self.phone:
            await self.wait_for_text(label("add_transaction"))
            return

        async def enabled() -> bool:
            return not self.view.bottom_add.disabled

        await self.wait_until(enabled, "the add button to be enabled")

    async def tap_option(self, text: str) -> None:
        """Tap a menu entry. The open menu is the topmost overlay, so it is the last match."""
        # A menu that is still opening does not take taps.
        await self.pump(500)
        finder: Finder = await self.tester.find_by_text(text)
        if finder.count == 0:
            raise AssertionError(f"No menu entry shows {text!r}.")
        await self.tester.tap(finder.at(finder.count - 1))
        await self.pump()

    async def tap_key(self, key: str) -> None:
        finder: Finder = await self.tester.find_by_key(key)
        if finder.count != 1:
            raise AssertionError(f"{finder.count} controls have the key {key!r}.")
        await self.tester.tap(finder)
        await self.pump()

    async def navigate(self, screen: str) -> None:
        """Open a screen from the bottom bar or the rail; on the phone some are under More."""
        if self.phone and screen in mobile_destination_groups()[1]:
            titles = {"accounts": "accounts_title", "categories": "categories_title"}
            # More is in the header, which scrolls away with the screen: scroll up first.
            if self.view.body.scroll is not None:
                await self.view.body.scroll_to(offset=0, duration=0)
                await self.pump(300)
            await self.tap_key(navigation_key("more"))
            await self.tap_option(label(titles.get(screen, f"nav_{screen}")))
        else:
            await self.tap_key(navigation_key(screen))

    async def reveal(self, scroll_key: str) -> None:
        """Scroll the screen body to a section: the tester cannot scroll to a control."""
        await self.view.body.scroll_to(scroll_key=ft.ScrollKey(scroll_key), duration=0)
        await self.pump(300)

    async def tap_tooltip(self, text: str, *, index: int | None = None) -> None:
        finder: Finder = await self.tester.find_by_tooltip(text)
        if finder.count == 0:
            raise AssertionError(f"No control has the tooltip {text!r}.")
        if index is None and finder.count != 1:
            raise AssertionError(f"{finder.count} controls have {text!r}; pass index= to choose.")
        await self.tester.tap(finder if index is None else finder.at(index))
        await self.pump()

    async def enter_text(self, key: str, value: str) -> None:
        """Type into the text field with this key (a label is not part of the editable text)."""
        finder: Finder = await self.tester.find_by_key(key)
        if finder.count != 1:
            raise AssertionError(f"{finder.count} fields have the key {key!r}.")
        await self.tester.enter_text(finder, value)
        await self.pump()

    def journal_text(self) -> str:
        return self.journal.read_text(encoding="utf-8", newline="")

    def journal_bytes(self) -> bytes:
        return self.journal.read_bytes()

    async def wait_for_journal(
        self, predicate: Callable[[str], bool], description: str, timeout: float = 10.0
    ) -> str:
        """Saving is asynchronous: poll the file until `predicate(text)`."""
        started = time.monotonic()
        while True:
            text = self.journal_text()
            if predicate(text):
                return text
            if time.monotonic() - started > timeout:
                raise AssertionError(f"Timed out after {timeout:g} s waiting for {description}.")
            await asyncio.sleep(POLL_SECONDS)
            await self.pump()
