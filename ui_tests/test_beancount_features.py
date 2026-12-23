"""#147: the shared Beancount setting in the phone and desktop windows."""

from hashlib import sha256
from pathlib import Path

import flet as ft
import pytest

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.record_files import DesktopRecordFiles
from app.journal import FILENAME
from app.shared_defaults import POLICY, SharedDefaults
from app.ui.finance import BEANCOUNT_SECTION_KEY
from ui_tests.driver import Driver, label
from ui_tests.journal import BAKERY, CURRENCY
from ui_tests.test_in_place_saves import retype
from ui_tests.test_main_flows import turn_on_beancount_features

pytestmark = pytest.mark.asyncio

CURRENCY_FIELD = "test-home-currencies"


@pytest.fixture
def old_codes_record(journal_folder: Path) -> tuple[Path, bytes]:
    """A version 1 record from when the shared switch only showed codes."""
    data = b'{"changes":{"show_codes":{"parents":[],"value":true}},"version":1}'
    folder = journal_folder / "textmoney-settings"
    folder.mkdir()
    record = folder / f"{sha256(data).hexdigest()}.json"
    record.write_bytes(data)
    return record, data


def shared_defaults(app: Driver) -> SharedDefaults:
    return SharedDefaults(DesktopRecordFiles(DesktopFolder(str(app.folder), FILENAME), POLICY))


async def open_settings(app: Driver) -> None:
    await app.navigate("settings")
    await app.wait_for_text(label("beancount_section"))
    await app.reveal(BEANCOUNT_SECTION_KEY)


async def assert_codes(app: Driver, *, shown: bool) -> None:
    for screen, name, code in (
        ("accounts", "Wallet", "Assets:Wallet"),
        ("categories", "Groceries", "Expenses:Food"),
    ):
        await app.navigate(screen)
        await app.wait_for_text(name)
        if shown:
            await app.wait_for_text(code)
        else:
            await app.wait_for_gone(code)


async def open_viewer(app: Driver) -> None:
    await app.tap_text(label("journal_viewer_open"))
    await app.wait_for_text(label("journal_viewer_title"))
    await app.wait_for_text_containing(BAKERY)


async def test_beancount_features_toggle_updates_settings_and_codes(app: Driver) -> None:
    before = app.journal_bytes()
    # The settings field needs a scroll target in the compact layout.
    app.view.operating_currencies.key = ft.ScrollKey(CURRENCY_FIELD)
    await open_settings(app)
    await app.wait_for_text(label("beancount_help"))
    assert await app.count(label("beancount_setting")) == 1
    for legacy_label in ("Account and category codes", "Show journal viewer", "Advanced"):
        assert await app.count(legacy_label) == 0
    await app.wait_for_text(label("new_engine_setting"))
    await app.wait_for_text(label("home_currencies_help"))
    assert await app.count(label("journal_viewer_open")) == 0

    await assert_codes(app, shown=False)
    await turn_on_beancount_features(app)
    # The viewer appears in the current Settings visit.
    await app.wait_for_text(label("journal_viewer_open"))
    await app.wait_for_text(label("new_engine_setting"))
    await app.wait_for_text(label("home_currencies_help"))
    await open_viewer(app)
    await app.tap_text(label("journal_viewer_back"))
    await app.wait_for_text(label("beancount_setting"))
    await assert_codes(app, shown=True)

    await open_settings(app)
    await app.tap_text(label("beancount_setting"))
    await app.wait_for_gone(label("journal_viewer_open"))
    shared = shared_defaults(app)
    await shared.load()
    assert shared.values["show_codes"] is False
    await app.wait_for_text(label("new_engine_setting"))
    await assert_codes(app, shown=False)

    await open_settings(app)
    await app.reveal(CURRENCY_FIELD)
    await retype(app, CURRENCY, "USD")
    await app.wait_for_text("USD")
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_text(CURRENCY)
    assert app.view.operating_currencies.value == CURRENCY
    assert app.journal_bytes() == before
    assert not list(app.folder.glob("backups/*"))


async def test_beancount_features_restore_an_older_folders_codes_choice(
    old_codes_record: tuple[Path, bytes], app: Driver
) -> None:
    before = app.journal_bytes()
    record, data = old_codes_record
    await open_settings(app)
    await app.wait_for_text(label("journal_viewer_open"))
    assert app.view.beancount_toggle.value is True
    await open_viewer(app)
    await assert_codes(app, shown=True)
    assert record.read_bytes() == data
    assert list(record.parent.iterdir()) == [record]
    assert app.journal_bytes() == before


@pytest.mark.parametrize(
    "extra_preferences", [{"textmoney.journal-viewer.v1": "on"}], ids=["viewer-was-on"]
)
async def test_beancount_features_ignore_the_old_device_viewer_setting(app: Driver) -> None:
    before = app.journal_bytes()
    await open_settings(app)
    assert app.view.beancount_toggle.value is False
    assert await app.count(label("journal_viewer_open")) == 0
    await assert_codes(app, shown=False)
    shared = shared_defaults(app)
    await shared.load()
    assert shared.records == {}
    assert app.journal_bytes() == before


@pytest.mark.usefixtures("old_codes_record")
async def test_beancount_features_close_the_viewer_when_turned_off_elsewhere(app: Driver) -> None:
    before = app.journal_bytes()
    await open_settings(app)
    await app.wait_for_text(label("journal_viewer_open"))
    await open_viewer(app)

    # A separate writer updates the same folder while the real window shows the file.
    other = shared_defaults(app)
    await other.load()
    await other.save("show_codes", False, other.heads["show_codes"])

    # Shared settings are polled every 30 seconds.
    await app.wait_for_text(label("beancount_setting"), timeout=40)
    await app.wait_for_gone(label("journal_viewer_title"))
    assert await app.count(label("journal_viewer_open")) == 0
    assert app.view.beancount_toggle.value is False
    assert app.journal_bytes() == before
