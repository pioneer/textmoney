"""#103: the setup assistant's category choice, in a real window.

The system's folder dialog cannot be driven, so its answer is replaced.
"""

from pathlib import Path

import pytest

from app.journal import FILENAME
from app.ui import finance
from ui_tests.driver import Driver, label, transactions

pytestmark = pytest.mark.asyncio


@pytest.fixture
def first_start() -> bool:
    return True


@pytest.fixture(autouse=True)
def region_currency(monkeypatch: pytest.MonkeyPatch) -> None:
    """The currency the assistant proposes must not depend on the machine's region."""
    monkeypatch.setattr(finance, "region_currency", lambda regions, today: "EUR")


async def start_new_records(app: Driver, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Go to the category step for a new journal in `folder`."""
    folder.mkdir()

    async def pick_folder() -> str:
        return str(folder)

    monkeypatch.setattr(app.view, "_pick_folder", pick_folder)
    await app.tap_text_until(label("setup_new_records"), label("setup_next"))
    await app.tap_text_until(label("setup_next"), label("setup_title_accounts"))
    await app.tap_text_until(label("setup_next"), label("setup_title_categories"))
    await app.wait_for_text(label("setup_categories_intro"))


async def choose_empty(app: Driver) -> None:
    await app.tap_text(label("setup_categories_empty"))
    await app.wait_for_text(label("setup_categories_empty_intro"))


async def test_starting_empty_creates_no_categories(
    app: Driver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "new"
    await start_new_records(app, folder, monkeypatch)
    await choose_empty(app)
    # Back to the suggestions and empty again: the choice follows each tap.
    await app.tap_text(label("setup_categories_recommended"))
    await app.wait_for_text(label("setup_categories_intro"))
    await choose_empty(app)

    await app.tap_text_until(label("setup_next"), label("setup_create"))
    await app.tap_text_until(label("setup_create"), label("setup_go_home"))

    text = (folder / FILENAME).read_text(encoding="utf-8")
    assert transactions(text) == []
    assert " open Assets:" in text
    assert " open Expenses:" not in text and " open Income:" not in text


async def test_leaving_after_the_choice_writes_nothing(
    app: Driver, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "new"
    await start_new_records(app, folder, monkeypatch)
    await choose_empty(app)

    await app.tap_text_until(label("setup_skip_all"), label("setup_leave_title"))
    await app.tap_text(label("setup_leave"))
    await app.wait_for_gone(label("setup_categories_empty"))
    await app.pump(1000)

    journal = folder / FILENAME
    assert not journal.exists() or journal.read_bytes() == b""
