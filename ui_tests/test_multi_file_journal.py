"""#106: a journal of several files is read whole and saved file by file.

Android folder access, notifications and the native file picker cannot be driven here. Folder
access is covered by `android_app/test_multi_file_journal.py` and `tests/test_android_includes.py`,
the rest by the manual checks.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.journal import FILENAME
from app.ui.finance import (
    BEANCOUNT_SECTION_KEY,
    TRANSACTION_AMOUNT_KEY,
    TRANSACTION_DESCRIPTION_KEY,
)
from app.ui.journal_viewer import VIEWER_FILE_KEY
from ui_tests.driver import Driver, label, money
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, CURRENCY, OPENING_BALANCE, today

pytestmark = pytest.mark.asyncio

ACCOUNTS_FILE = "accounts.beancount"
EARLIER_FILE = "parts/earlier.beancount"
LATEST_FILE = "parts/latest.beancount"
NEW = "Synthetic coffee"
WALLET = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)


def main_file(*includes: str) -> str:
    lines = [f'option "operating_currency" "{CURRENCY}"', *(f'include "{n}"' for n in includes)]
    return "\n".join(lines) + "\n"


def opening_date(day: date) -> date:
    return day - timedelta(days=40)


def accounts() -> str:
    opened = opening_date(today())
    return (
        f'{opened} open Assets:Wallet {CURRENCY}\n  name: "Wallet"\n'
        f"{opened} open Equity:Opening-Balances\n"
        f'{opened} open Expenses:Food\n  name: "Groceries"\n'
    )


def earlier() -> str:
    return (
        f'{opening_date(today())} * "Opening balances"\n'
        f"  Assets:Wallet {OPENING_BALANCE} {CURRENCY}\n"
        f"  Equity:Opening-Balances -{OPENING_BALANCE} {CURRENCY}\n"
    )


def latest() -> str:
    return (
        f'{today()} * "{BAKERY}"\n  time: "09:30"\n'
        f"  Expenses:Food {BAKERY_AMOUNT} {CURRENCY}\n"
        f"  Assets:Wallet -{BAKERY_AMOUNT} {CURRENCY}\n"
    )


@pytest.fixture
def journal_text() -> str:
    return main_file(ACCOUNTS_FILE, "parts/*.beancount")


@pytest.fixture
def journal_files() -> dict[str, str]:
    return {ACCOUNTS_FILE: accounts(), EARLIER_FILE: earlier(), LATEST_FILE: latest()}


def files(app: Driver) -> dict[str, bytes]:
    """Every file of the journal folder except the backups and the app's own records."""
    return {
        path.relative_to(app.folder).as_posix(): path.read_bytes()
        for path in app.folder.rglob("*.beancount")
        if "backups" not in path.parts
    }


def changed(app: Driver, before: dict[str, bytes]) -> set[str]:
    after = files(app)
    return {name for name in before | after if before.get(name) != after.get(name)}


async def open_form(app: Driver, amount: str = "5.00") -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, amount)
    await app.tap_text(label("source_account"))
    await app.tap_option("Wallet (EUR)")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")


async def save(app: Driver, before: dict[str, bytes]) -> set[str]:
    await app.tap_text(label("crud_save"))
    await app.wait_for_gone(label("crud_save"))

    async def written() -> bool:
        return bool(changed(app, before))

    await app.wait_until(written, "a file to be written")
    return changed(app, before)


async def test_every_file_counts_and_the_chosen_one_is_written_and_kept(app: Driver) -> None:
    await app.wait_for_text(WALLET)
    before = files(app)
    # Looking, through a journal poll, writes nothing.
    await app.pump(6000)
    assert files(app) == before

    await open_form(app)
    # Before any choice the field holds the file of the newest transaction.
    await app.wait_for_text(label("save_to_file"))
    await app.tap_text(label("save_to_file"))
    await app.tap_option(EARLIER_FILE)
    assert await save(app, before) == {EARLIER_FILE}
    assert files(app)[EARLIER_FILE].startswith(before[EARLIER_FILE])
    assert NEW.encode() in files(app)[EARLIER_FILE]
    assert list((app.folder / "parts" / "backups").glob("earlier-*-committed.beancount"))

    # The choice is kept for the next one, without touching the field.
    before = files(app)
    await open_form(app, "1.00")
    assert await save(app, before) == {EARLIER_FILE}


async def test_cancelling_a_new_transaction_writes_and_remembers_nothing(app: Driver) -> None:
    await app.wait_for_text(WALLET)
    before = files(app)
    await open_form(app)
    await app.tap_text(label("save_to_file"))
    await app.tap_option(ACCOUNTS_FILE)
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    assert files(app) == before
    assert app.view.journals.find(app.view.journal_ref).destination is None


async def test_an_entry_shows_its_file_and_is_saved_there(app: Driver) -> None:
    await app.wait_for_text(WALLET)
    before = files(app)
    await app.navigate("transactions")
    await app.wait_for_text(BAKERY)

    async def edit() -> None:
        if app.phone:
            await app.tap_text(BAKERY)
            await app.tap_option(label("crud_edit"))
        else:
            await app.tap_tooltip(label("crud_edit"), index=0)
        await app.wait_for_text(label("entry_file", file=LATEST_FILE))

    await edit()
    assert await app.count(label("save_to_file")) == 0
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    assert files(app) == before

    await edit()
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "99.00")
    assert await save(app, before) == {LATEST_FILE}
    assert b"99.00" in files(app)[LATEST_FILE]


class TestBackupsWouldBeIncluded:
    """`include "2026/*"` also matches the `backups` folder a save would make."""

    @pytest.fixture
    def journal_text(self) -> str:
        return main_file(ACCOUNTS_FILE, "2026/*")

    @pytest.fixture
    def journal_files(self) -> dict[str, str]:
        return {ACCOUNTS_FILE: accounts(), "2026/all": earlier() + "\n" + latest()}

    async def test_saving_is_refused_and_the_journal_stays_open(self, app: Driver) -> None:
        await app.wait_for_text(WALLET)

        def tree() -> list[str]:
            return sorted(path.relative_to(app.folder).as_posix() for path in app.folder.rglob("*"))

        before, made = (app.folder / "2026" / "all").read_bytes(), tree()
        await open_form(app)
        await app.tap_text(label("crud_save"))
        await app.wait_for_text_containing(label("include_backups_matched"))
        assert (app.folder / "2026" / "all").read_bytes() == before and tree() == made
        assert app.view.journal.ready


class TestMissingFile:
    @pytest.fixture
    def journal_text(self) -> str:
        return main_file(ACCOUNTS_FILE, EARLIER_FILE, LATEST_FILE)

    @pytest.fixture
    def journal_files(self) -> dict[str, str]:
        return {ACCOUNTS_FILE: accounts(), EARLIER_FILE: earlier()}

    @pytest.fixture
    def journal_opens(self) -> bool:
        return False

    async def test_it_is_named_and_no_balance_shows_until_it_is_there(self, app: Driver) -> None:
        await app.wait_for_text(label("refused_body_files"))
        await app.wait_for_text_containing(LATEST_FILE)
        assert await app.count(WALLET) == 0
        assert await app.count(money(OPENING_BALANCE, CURRENCY)) == 0

        (app.folder / LATEST_FILE).write_text(latest(), encoding="utf-8", newline="")
        await app.tap_text(label("reload"))
        await app.wait_until_loaded()
        await app.wait_for_text(WALLET)


class TestOneFile:
    @pytest.fixture
    def journal_text(self) -> str:
        return main_file() + accounts() + earlier() + latest()

    @pytest.fixture
    def journal_files(self) -> dict[str, str]:
        return {}

    async def test_there_is_no_file_to_choose(self, app: Driver) -> None:
        await app.wait_for_text(WALLET)
        await open_form(app)
        assert await app.count(label("save_to_file")) == 0
        await app.tap_text(label("crud_cancel"))


class TestLooksLikeAConflictCopy:
    @pytest.fixture
    def journal_text(self) -> str:
        return main_file(ACCOUNTS_FILE, "2026.beancount", "2026-10.beancount")

    @pytest.fixture
    def journal_files(self) -> dict[str, str]:
        return {
            ACCOUNTS_FILE: accounts(),
            "2026.beancount": earlier(),
            "2026-10.beancount": latest(),
        }

    async def test_files_named_by_includes_give_no_notice(self, app: Driver) -> None:
        await app.wait_for_text(WALLET)
        assert app.view.possible_conflict_copies == []
        assert await app.count_containing(label("conflict_copies")) == 0


async def test_the_read_only_view_shows_each_file(app: Driver) -> None:
    await app.wait_for_text(WALLET)
    before = files(app)
    await app.navigate("settings")
    await app.wait_for_text(label("beancount_setting"))
    await app.reveal(BEANCOUNT_SECTION_KEY)
    await app.tap_text(label("beancount_setting"))
    await app.wait_for_text(label("journal_viewer_open"))
    await app.reveal(BEANCOUNT_SECTION_KEY)
    await app.tap_text_until(label("journal_viewer_open"), label("journal_viewer_read_only"))
    viewer = app.view.journal_viewer

    async def showing(text: str) -> None:
        # The lines are styled spans, which the tester cannot search.
        async def shown() -> bool:
            return viewer.displayed_source == text

        await app.wait_until(shown, "the file to be shown")

    # It opens on the main file and lists the others.
    await showing((app.folder / FILENAME).read_text(encoding="utf-8"))
    await app.wait_for_text(label("journal_viewer_range", first=1, last=3, total=3))
    await app.tap_key(VIEWER_FILE_KEY)
    await app.tap_option(LATEST_FILE)
    await showing(latest())
    lines = len(latest().splitlines())
    await app.wait_for_text(label("journal_viewer_range", first=1, last=lines, total=lines))
    assert files(app) == before
