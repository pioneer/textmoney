"""#107: an existing journal with any name is opened, remembered and found again.

The native file dialog cannot be driven, so its answer is replaced. Android picks a folder
and then a file through its own bridge, which this window does not have; those steps are
covered by `tests/test_open_journal_ui.py`.

The app starts from a device setting written by an earlier version (the folder alone), so
every test here also starts from an updated install.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from app.domain.journals import JournalRef, decode_journals, document_hash
from app.journal import FILENAME
from app.ui.finance import JOURNALS_KEY, TRANSACTION_AMOUNT_KEY, TRANSACTION_DESCRIPTION_KEY
from ui_tests.driver import Driver, label, money, transactions
from ui_tests.journal import (
    BAKERY_AMOUNT,
    CURRENCY,
    OPENING_BALANCE,
    synthetic_journal,
)

pytestmark = pytest.mark.asyncio

OTHER_NAME = "books.beancount"
NEW_EXPENSE = "Synthetic coffee"
WALLET = money(str(Decimal(OPENING_BALANCE) - Decimal(BAKERY_AMOUNT)), CURRENCY)


@pytest.fixture
def other(tmp_path: Path) -> Path:
    """A journal under another name, in another folder."""
    folder = tmp_path / "books"
    folder.mkdir()
    path = folder / OTHER_NAME
    path.write_text(synthetic_journal(), encoding="utf-8", newline="")
    return path


def picks(app: Driver, monkeypatch: pytest.MonkeyPatch, *answers: Path | None) -> None:
    """What the file dialog returns, one answer for each time it opens."""
    remaining = list(answers)

    async def pick_file() -> JournalRef | None:
        path = remaining.pop(0)
        return None if path is None else JournalRef(str(path.parent), path.name)

    monkeypatch.setattr(app.view, "_pick_file", pick_file)


def files(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


async def open_picker(app: Driver) -> None:
    await app.navigate("settings")
    await app.tap_text_until(label("journal_open_another"), label("journal_open_file"))


async def wait_for_open(app: Driver, name: str) -> None:
    await app.wait_for_text(label("storage_filename", name=name))
    # Until the popup has left, a tap goes to it rather than to the screen.
    await app.wait_for_gone(label("journal_open_file"))
    await app.pump(500)


async def go_home(app: Driver) -> None:
    await app.navigate("home")
    # A tap right after the switch can be lost until the screen has been drawn.
    await app.wait_until_loaded()


async def test_another_file_is_opened_saved_to_and_left_again(
    app: Driver, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, before = app.journal_bytes(), other.read_bytes()
    picks(app, monkeypatch, other)

    await open_picker(app)
    await app.tap_text(label("journal_open_file"))
    await wait_for_open(app, OTHER_NAME)

    await go_home(app)
    await app.wait_for_text(WALLET)
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, NEW_EXPENSE)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, "45.50")
    await app.tap_text(label("source_account"))
    await app.tap_option(f"Wallet ({CURRENCY})")
    await app.tap_text(label("expense_category"))
    await app.tap_option("Groceries")
    await app.tap_text(label("crud_save"))
    await app.wait_for_gone(label("crud_save"))
    await app.wait_for_text(NEW_EXPENSE)

    saved = other.read_text(encoding="utf-8")
    assert transactions(saved)[-1].narration == NEW_EXPENSE
    assert app.journal_bytes() == original, "the journal left behind was written"
    backups = list((other.parent / "backups").iterdir())
    assert backups and all(path.name.startswith("books-") for path in backups)
    assert before in [path.read_bytes() for path in backups]
    assert not (other.parent / FILENAME).exists()

    # The journal opened before is one tap away, and opens without a file dialog.
    await open_picker(app)
    await app.tap_text(FILENAME)
    await wait_for_open(app, FILENAME)
    await go_home(app)
    await app.wait_for_text(WALLET)
    await app.wait_for_gone(NEW_EXPENSE)
    assert app.journal_bytes() == original
    assert other.read_text(encoding="utf-8") == saved

    remembered = decode_journals(await app.view.preferences.get(JOURNALS_KEY))
    assert [item.filename for item in remembered.journals] == [FILENAME, OTHER_NAME]


async def test_cancelling_writes_nothing(
    app: Driver, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine, theirs = files(app.folder), files(other.parent)
    remembered = await app.view.preferences.get(JOURNALS_KEY)
    picks(app, monkeypatch, None)

    await open_picker(app)
    # Settings has a Cancel of its own, so tap the popup's.
    await app.tap_option(label("crud_cancel"))
    await app.wait_for_gone(label("journal_open_file"))

    await app.tap_text_until(label("journal_open_another"), label("journal_open_file"))
    await app.tap_text(label("journal_open_file"))
    await app.wait_for_gone(label("journal_open_file"))
    await wait_for_open(app, FILENAME)

    assert files(app.folder) == mine and files(other.parent) == theirs
    assert await app.view.preferences.get(JOURNALS_KEY) == remembered


async def test_a_renamed_folder_is_found_again(
    app: Driver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = files(app.folder)
    moved = tmp_path / "moved"
    app.folder.rename(moved)
    lost = label("journal_lost_title", name=FILENAME)

    # The app notices by itself, within its five-second poll.
    await app.wait_for_text(lost, timeout=20)
    await app.wait_for_text(label("journal_lost_body"))
    await app.wait_for_gone(WALLET)
    assert not app.folder.exists(), "an empty journal was started in its place"

    picks(app, monkeypatch, moved / FILENAME, moved / FILENAME)
    await app.tap_text_until(label("journal_find"), label("journal_same_title"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("journal_same_title"))
    await app.wait_for_text(lost)
    assert files(moved) == before and not app.folder.exists()

    await app.tap_text_until(label("journal_find"), label("journal_same_title"))
    await app.tap_text(label("journal_same_yes"))
    await app.wait_for_gone(lost)
    await app.wait_for_text(WALLET)

    remembered = decode_journals(await app.view.preferences.get(JOURNALS_KEY))
    [journal] = remembered.journals
    assert journal.location == str(moved)
    # It is the same journal, so what is bound to it stays with it.
    assert remembered.identity(journal) == document_hash(str(app.folder), FILENAME)
    assert files(moved)[FILENAME] == before[FILENAME]
    assert not app.folder.exists()
