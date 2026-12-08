"""Group-summary and size handling of the native notification reader.

The selection rules are plain Java with no Android dependency, so a JDK is enough to
run them. Scenarios use synthetic notifications only and never print their content.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NATIVE = (
    ROOT
    / "extensions/notification-bridge/src/flutter/notification_bridge/android"
    / "src/main/java/com/pioneer/notification_bridge"
)
HARNESS = ROOT / "tests/fixtures/java/NotificationSelectionCheck.java"
SCENARIOS = tuple(
    dict.fromkeys(re.findall(r'case "([a-z_]+)":', HARNESS.read_text(encoding="utf-8")))
)


@pytest.fixture(scope="module")
def classes(tmp_path_factory: pytest.TempPathFactory) -> Path:
    javac = shutil.which("javac")
    if javac is None or shutil.which("java") is None:
        pytest.skip("A JDK is required to run the native selection scenarios.")
    output = tmp_path_factory.mktemp("selection-classes")
    subprocess.run(
        [
            javac,
            "-encoding",
            "UTF-8",
            "-Xlint:all",
            "-Werror",
            "-d",
            str(output),
            str(NATIVE / "NotificationSelection.java"),
            str(HARNESS),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return output


def test_scenarios_are_discovered() -> None:
    assert len(SCENARIOS) >= 20
    assert "summary_over_children_is_dropped" in SCENARIOS


def test_selection_has_no_android_dependency() -> None:
    source = (NATIVE / "NotificationSelection.java").read_text(encoding="utf-8")
    assert not re.search(r"^import (android|io\.flutter)\.", source, re.MULTILINE)


def test_plugin_delegates_to_the_tested_selection() -> None:
    source = (NATIVE / "NotificationBridgePlugin.java").read_text(encoding="utf-8")
    assert "NotificationSelection.select(" in source
    assert "FLAG_GROUP_SUMMARY" in source and "groupsWithChildren" not in source
    assert "content_too_large" not in source


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_native_selection_scenario(classes: Path, scenario: str) -> None:
    java = shutil.which("java")
    assert java is not None
    completed = subprocess.run(
        [
            java,
            "-cp",
            str(classes),
            "com.pioneer.notification_bridge.NotificationSelectionCheck",
            scenario,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
