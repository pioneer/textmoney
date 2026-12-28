"""The emulator, the app on it and an opened synthetic journal; no Flutter host is involved."""

import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from tools.android_emulator import Adb
from ui_tests.android import Android, Journal, open_journal

DEVICE = pytest.StashKey[Android]()


def evidence_directory(item: pytest.Item) -> Path:
    root = Path(os.environ["TEXTMONEY_UI_ANDROID_ARTIFACTS"])
    return root / re.sub(r"[^\w.-]+", "-", f"{item.path.stem}-{item.name}").strip("-")


@pytest.fixture
def android(request: pytest.FixtureRequest) -> Iterator[Android]:
    """The Dev app as after a new install, with an empty test folder."""
    serial = os.environ.get("TEXTMONEY_UI_ANDROID_SERIAL")
    if not serial:
        pytest.skip("Run these tests with `uv run inv test-ui-android`; it starts the emulator.")
    device = Android(Adb(os.environ["TEXTMONEY_UI_ANDROID_ADB"], serial))
    shutil.rmtree(evidence_directory(request.node), ignore_errors=True)
    # Stored first, so a failing reset leaves evidence too.
    request.node.stash[DEVICE] = device
    device.reset()
    device.clear_log()
    yield device
    device.force_stop()


@pytest.fixture
def opened_journal(android: Android, journal_text: str, journal_files: dict[str, str]) -> Journal:
    """The app on Home with a journal opened through Android's own folder picker.

    A test module overrides `journal_text` or `journal_files` (ui_tests/conftest.py)
    to start from something else.
    """
    return open_journal(android, journal_text, journal_files)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """Keep what the emulator showed when a test or its set-up fails."""
    report = yield
    device = item.stash.get(DEVICE, None)
    if device is not None and report.failed and report.when in ("setup", "call"):
        directory = evidence_directory(item)
        failed = device.save_evidence(directory)
        note = str(directory)
        if failed:
            note += "\nNot saved: " + "; ".join(failed)
        report.sections.append(("Android evidence", note))
        print(f"\nAndroid evidence saved in {note}")
    return report
