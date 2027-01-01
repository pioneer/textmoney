"""#147: the shared Beancount setting in the phone and desktop windows."""

import re
from hashlib import sha256
from pathlib import Path

import flet as ft
import pytest

from app.infrastructure.desktop_storage import DesktopFolder
from app.infrastructure.record_files import DesktopRecordFiles
from app.journal import FILENAME
from app.shared_defaults import POLICY, SharedDefaults
from app.ui.finance import BEANCOUNT_SECTION_KEY, COLOR_THEME_KEY, FinanceView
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


def viewer_spans(view: FinanceView) -> list[ft.TextSpan]:
    spans: list[ft.TextSpan] = []
    for control in view.journal_viewer.lines.line_controls.controls:
        if isinstance(control, ft.Container):
            column = control.content
            assert isinstance(column, ft.Column)
            row = column.controls[0]
        else:
            row = control
        assert isinstance(row, ft.Row)
        source = row.controls[1]
        assert isinstance(source, ft.Text)
        spans.extend(source.spans or [])
    return spans


def contrast(first: str, second: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [
            value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
            for value in channels
        ]
        return sum(
            value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722), strict=True)
        )

    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize(
    "extra_preferences",
    [
        pytest.param({COLOR_THEME_KEY: name}, id=name)
        for name in ("mint", "sunflower", "tangerine", "espresso")
    ],
)
async def test_journal_viewer_highlighting_is_readable_in_light_themes(
    app: Driver, extra_preferences: dict[str, str]
) -> None:
    before = app.journal_bytes()
    await turn_on_beancount_features(app)
    await app.wait_for_text(label("journal_viewer_open"))
    await open_viewer(app)

    assert app.view.color_theme == extra_preferences[COLOR_THEME_KEY]
    theme = app.app.page.theme
    assert theme is not None
    scheme = theme.color_scheme
    assert scheme is not None
    variant = scheme.on_surface_variant
    surface = scheme.surface_container_low
    assert isinstance(variant, str) and isinstance(surface, str)
    assert variant != scheme.on_surface
    assert contrast(variant, surface) >= 4.5
    spans = viewer_spans(app.view)
    date = next(
        span for span in spans if span.text and re.fullmatch(r"\d{4}-\d{2}-\d{2}", span.text)
    )
    for span in (date, *(span for span in spans if span.text in {"Assets", "name"})):
        assert span.style is not None
        assert span.style.color == ft.Colors.ON_SURFACE_VARIANT
    assert app.journal_bytes() == before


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
