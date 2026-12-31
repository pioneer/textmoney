"""Fixtures that start the real app in a Flutter window, with everything isolated in tmp_path."""

import json
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from pathlib import Path

import pytest
import pytest_asyncio

from app.application import main as app_main
from app.infrastructure.preferences import desktop_preferences_path
from app.journal import FILENAME
from app.ui.finance import FOLDER_KEY, LANGUAGE_KEY, MOTION_KEY, THEME_KEY, TIMEZONE_KEY
from ui_tests.driver import Driver, label
from ui_tests.journal import synthetic_journal

# The Android tests drive an emulator that only `uv run inv test-ui-android` prepares.
collect_ignore = [] if os.environ.get("TEXTMONEY_UI_ANDROID_SERIAL") else ["android_app"]

ROOT = Path(__file__).resolve().parent.parent
# Phone preview is what `uv run inv run --mobile` shows; desktop is the navigation rail.
WINDOW_SIZES = {"phone": (390, 844), "desktop": (1280, 900)}
START_TIMEOUT_SECONDS = 60


@pytest.fixture(params=sorted(WINDOW_SIZES), ids=sorted(WINDOW_SIZES))
def layout(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def journal_text() -> str:
    """The journal the app starts with; a test module overrides this to start from another."""
    return synthetic_journal()


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    """Device settings added to the defaults below; a test module overrides this."""
    return {}


@pytest.fixture
def journal_opens() -> bool:
    """False for a journal the app refuses: start-up then waits for the view that says so."""
    return True


@pytest.fixture
def first_start() -> bool:
    """True to start as a new install: no journal is remembered and the setup assistant opens."""
    return False


@pytest.fixture
def journal_files() -> dict[str, str]:
    """Further files of the journal folder by relative path; a test module overrides this."""
    return {}


@pytest.fixture
def journal_folder(tmp_path: Path, journal_text: str, journal_files: dict[str, str]) -> Path:
    folder = tmp_path / "journal"
    folder.mkdir()
    for name, text in {FILENAME: journal_text, **journal_files}.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8", newline="")
    return folder


@pytest.fixture
def isolated_env(
    tmp_path: Path,
    journal_folder: Path,
    extra_preferences: dict[str, str],
    first_start: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Point every place the app and the Flutter client write to into tmp_path."""
    for variable, name in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_STATE_HOME", "state"),
        ("FLET_APP_STORAGE_DATA", "app-data"),
        ("FLET_APP_STORAGE_CACHE", "app-cache"),
        ("FLET_APP_STORAGE_TEMP", "app-temp"),
    ):
        directory = tmp_path / name
        directory.mkdir()
        monkeypatch.setenv(variable, str(directory))
    preferences = desktop_preferences_path()
    # Never write beside the maintainer's own settings.
    assert preferences.is_relative_to(tmp_path), preferences
    preferences.parent.mkdir(parents=True)
    preferences.write_text(
        json.dumps(
            {
                **({} if first_start else {FOLDER_KEY: str(journal_folder)}),
                LANGUAGE_KEY: "en",
                THEME_KEY: "light",
                # Fewer animations settle sooner.
                MOTION_KEY: "reduced",
                TIMEZONE_KEY: "UTC",
                **extra_preferences,
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def start_app(
    request: pytest.FixtureRequest,
    layout: str,
    isolated_env: Path,
    journal_folder: Path,
    journal_opens: bool,
    first_start: bool,
) -> Callable[[], AbstractAsyncContextManager[Driver]]:
    """Start the app and stop it on exit; a test that restarts it enters this twice."""
    host = os.environ.get("FLET_TEST_FLUTTER_APP_DIR")

    @asynccontextmanager
    async def start() -> AsyncIterator[Driver]:
        if not host:
            pytest.skip("Run these tests with `uv run inv test-ui`; it builds the Flutter host.")
        # Imported here: flet.testing needs numpy and scikit-image.
        from flet.testing import FletTestApp

        test_app = FletTestApp(
            flutter_app_dir=Path(host),
            flet_app_main=partial(app_main, mobile_preview=layout == "phone"),
            assets_dir=ROOT / "assets",
            test_path=str(request.path),
            skip_pump_and_settle=True,
            start_timeout=START_TIMEOUT_SECONDS,
        )
        await test_app.start()
        try:
            width, height = WINDOW_SIZES[layout]
            window = test_app.page.window
            # The app hides its window until it is ready; a hidden window draws no frames,
            # so a pump would wait for ever.
            window.visible = True
            window.width = width
            window.height = height
            window.update()
            driver = Driver(test_app, journal_folder, layout)
            await driver.pump(500)
            if first_start:
                await driver.wait_for_text(label("setup_existing_records"), timeout=30)
                await driver.pump(300)
            elif journal_opens:
                await driver.wait_until_loaded()
            else:
                await driver.wait_until_refused()
            yield driver
        finally:
            await test_app.teardown()

    return start


@pytest_asyncio.fixture
async def app(
    start_app: Callable[[], AbstractAsyncContextManager[Driver]],
) -> AsyncIterator[Driver]:
    async with start_app() as driver:
        yield driver
