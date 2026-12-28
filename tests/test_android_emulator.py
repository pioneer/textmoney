"""The Android emulator task and its helpers, with a fake adb and a fake emulator."""

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from invoke.context import Context
from invoke.exceptions import Exit

import tasks
from tools import android_emulator as android
from ui_tests.android import Android, input_text_argument, parse_screen

ROOT = Path(__file__).resolve().parent.parent
PHONE = "R58SYNTHETIC"
BADGING = "package: name='com.pioneer.textmoney.dev' versionCode='7' versionName='1.2.3'\n"


class FakeProcess:
    def __init__(self) -> None:
        self.pid = 4242
        self.code: int | None = None
        self.obeys_terminate = True
        self.ended: list[str] = []

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float | None = None) -> int:
        if self.code is None:
            raise subprocess.TimeoutExpired("emulator", timeout or 0)
        return self.code

    def terminate(self) -> None:
        self.ended.append("terminate")
        if self.obeys_terminate:
            self.code = -15

    def kill(self) -> None:
        self.ended.append("kill")
        self.code = -9


class FakeAndroid:
    """Stands for the SDK tools: it records every command and answers like a device."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.started: list[list[str]] = []
        self.process = FakeProcess()
        self.avds = [android.AVD_NAME]
        # A connected phone must be seen in the list and then left alone.
        self.emulators: dict[str, str] = {}
        self.booted = True
        self.locale = "en-US"
        self.obeys_emu_kill = True
        self.installed = "versionCode=7 minSdk=24\n    versionName=1.2.3"

    def run_tool(
        self, args: list[str], *, timeout: float, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        self.commands.append(args)
        return subprocess.CompletedProcess(args, 0, self.answer(args).encode(), b"")

    def answer(self, args: list[str]) -> str:
        tail = args[1:]
        if tail == ["devices"]:
            rows = [PHONE, *self.emulators]
            return "List of devices attached\n" + "".join(f"{row}\tdevice\n" for row in rows)
        if tail == ["-list-avds"]:
            return "\n".join(self.avds)
        if tail[:2] == ["create", "avd"]:
            self.avds.append(android.AVD_NAME)
            return ""
        command = tail[2:]
        if command == ["emu", "avd", "name"]:
            return f"{self.emulators[tail[1]]}\nOK\n"
        if command == ["get-state"]:
            return "device\n" if self.process.code is None else ""
        if command == ["emu", "kill"] and self.obeys_emu_kill:
            self.process.code = 0
        if command == ["shell", "getprop sys.boot_completed"]:
            return "1" if self.booted else ""
        if command == ["shell", "getprop ro.product.locale"]:
            return self.locale
        if command[:1] == ["shell"] and command[1].startswith("dumpsys package"):
            return self.installed
        return ""

    def start_process(self, args: list[str], log: Path, env: dict[str, str]) -> FakeProcess:
        self.started.append(args)
        return self.process

    def device_commands(self) -> list[list[str]]:
        """What was sent to a device, without the adb path and serial."""
        return [command[3:] for command in self.commands if command[1:2] == ["-s"]]

    def serials(self) -> set[str]:
        return {command[2] for command in self.commands if command[1:2] == ["-s"]}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAndroid:
    device = FakeAndroid()
    monkeypatch.setattr(android, "run_tool", device.run_tool)
    monkeypatch.setattr(android, "start_process", device.start_process)
    monkeypatch.setattr(android, "_port_is_free", lambda port: True)
    monkeypatch.setattr(android, "BOOT_POLL_SECONDS", 0)
    return device


@pytest.fixture
def sdk(tmp_path: Path) -> android.Sdk:
    tools = android.Sdk(tmp_path / "sdk")
    for path in (tools.adb, tools.emulator, tools.avdmanager, tools.system_image / "system.img"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return tools


@pytest.mark.parametrize(
    "serial", [PHONE, "192.168.1.5:5555", "emulator-", "emulator-5554 x", "adb-emulator-5554"]
)
def test_only_emulator_serials_are_accepted(serial: str) -> None:
    with pytest.raises(android.EmulatorError, match="emulators only"):
        android.Adb("adb", serial)


def test_the_emulator_is_started_configured_and_stopped(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path
) -> None:
    with android.running_emulator(sdk, tmp_path / "log") as adb:
        assert adb.serial == "emulator-5554"
        assert fake.process.code is None
    assert fake.process.code == 0
    (command,) = fake.started
    assert command[1:5] == ["-avd", "textmoney-ui", "-port", "5554"]
    assert {"-read-only", "-no-snapshot", "-no-window"} <= set(command)
    sent = fake.device_commands()
    assert ["shell", "cmd alarm set-timezone UTC"] in sent
    assert ["shell", "settings put global animator_duration_scale 0"] in sent
    assert ["shell", "settings put global hide_error_dialogs 1"] in sent
    assert sent[-1] == ["emu", "kill"]
    # The connected phone is listed by adb and never addressed.
    assert fake.serials() == {"emulator-5554"}


@pytest.mark.parametrize("failure", [AssertionError, KeyboardInterrupt])
def test_the_emulator_is_stopped_after_a_failed_test_and_an_interrupt(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path, failure: type[BaseException]
) -> None:
    with pytest.raises(failure), android.running_emulator(sdk, tmp_path / "log"):
        raise failure
    assert fake.process.code == 0


def test_the_emulator_is_stopped_on_sigterm(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path
) -> None:
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt), android.running_emulator(sdk, tmp_path / "log"):
        signal.raise_signal(signal.SIGTERM)
    assert fake.process.code == 0
    assert signal.getsignal(signal.SIGTERM) == before


def test_the_emulator_is_stopped_after_a_failed_start(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(android, "BOOT_TIMEOUT_SECONDS", 0)
    fake.booted = False
    with (
        pytest.raises(android.EmulatorError, match="did not start"),
        android.running_emulator(sdk, tmp_path / "log"),
    ):
        pytest.fail("the emulator never booted")
    assert fake.process.code == 0


def test_the_emulator_is_stopped_after_a_wrong_locale(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path
) -> None:
    fake.locale = "de-DE"
    with (
        pytest.raises(android.EmulatorError, match="en-US"),
        android.running_emulator(sdk, tmp_path / "log"),
    ):
        pytest.fail("the locale was not checked")
    assert fake.process.code == 0


def test_an_emulator_that_dies_while_starting_is_reported(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path
) -> None:
    fake.process.code = 1
    with (
        pytest.raises(android.EmulatorError, match=r"stopped while starting \(exit 1\)"),
        android.running_emulator(sdk, tmp_path / "log"),
    ):
        pytest.fail("the emulator had stopped")
    assert ["emu", "kill"] not in fake.device_commands()


@pytest.mark.parametrize(
    "obeys_terminate,expected", [(True, ["terminate"]), (False, ["terminate", "kill"])]
)
def test_an_emulator_that_ignores_the_request_is_ended(
    fake: FakeAndroid,
    sdk: android.Sdk,
    tmp_path: Path,
    obeys_terminate: bool,
    expected: list[str],
) -> None:
    fake.obeys_emu_kill = False
    fake.process.obeys_terminate = obeys_terminate
    with android.running_emulator(sdk, tmp_path / "log"):
        pass
    assert fake.process.ended == expected
    assert fake.process.code is not None


def test_a_leftover_emulator_is_named_instead_of_starting_a_second(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path
) -> None:
    fake.emulators = {"emulator-5556": "someone-else", "emulator-5558": android.AVD_NAME}
    with (
        pytest.raises(android.EmulatorError, match="--serial emulator-5558"),
        android.running_emulator(sdk, tmp_path / "log"),
    ):
        pytest.fail("a second emulator was started")
    assert fake.started == []
    assert ["emu", "kill"] not in fake.device_commands()


def test_a_named_emulator_is_set_up_and_left_running(fake: FakeAndroid, sdk: android.Sdk) -> None:
    fake.emulators = {"emulator-5558": "someone-else"}
    with pytest.raises(AssertionError), android.named_emulator(sdk, "emulator-5558"):
        raise AssertionError
    assert fake.started == []
    assert ["emu", "kill"] not in fake.device_commands()
    assert fake.serials() == {"emulator-5558"}


def test_a_named_emulator_must_be_listed(fake: FakeAndroid, sdk: android.Sdk) -> None:
    with (
        pytest.raises(android.EmulatorError, match="does not list"),
        android.named_emulator(sdk, "emulator-5558"),
    ):
        pytest.fail("adb does not know this emulator")
    with (
        pytest.raises(android.EmulatorError, match="emulators only"),
        android.named_emulator(sdk, PHONE),
    ):
        pytest.fail("a phone was accepted")
    assert fake.serials() == set()


def test_the_emulator_is_created_only_when_missing(fake: FakeAndroid, sdk: android.Sdk) -> None:
    assert android.ensure_avd(sdk) is False
    assert [command[1:3] for command in fake.commands] == [["-list-avds"]]

    fake.avds = ["someone-else"]
    assert android.ensure_avd(sdk) is True
    command = fake.commands[-1]
    assert command[1:5] == ["create", "avd", "-n", "textmoney-ui"]
    assert command[5:] == ["-k", android.SYSTEM_IMAGE, "-d", "pixel_6"]
    assert "--force" not in command


def test_missing_parts_of_the_sdk_are_named(tmp_path: Path, sdk: android.Sdk) -> None:
    kvm = tmp_path / "kvm"
    kvm.touch()
    assert android.require_sdk(sdk.home, start=True, kvm=kvm) == sdk
    with pytest.raises(android.EmulatorError, match="ANDROID_HOME"):
        android.require_sdk(None, start=True)
    (sdk.system_image / "system.img").unlink()
    sdk.emulator.unlink()
    with pytest.raises(android.EmulatorError) as failure:
        android.require_sdk(sdk.home, start=True, kvm=tmp_path / "absent")
    message = str(failure.value)
    assert '"emulator"' in message and android.SYSTEM_IMAGE in message and "kvm group" in message
    # A running emulator needs none of these.
    assert android.require_sdk(sdk.home, start=False) == sdk


def test_memory_is_required_before_a_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 32000000 kB\nMemAvailable:    5242880 kB\n", encoding="ascii")
    assert android.available_memory(meminfo) == 5 * 1024**3
    monkeypatch.setattr(android, "available_memory", lambda: 5 * 1024**3)
    with pytest.raises(android.EmulatorError, match="5.0 GB"):
        android.require_memory()
    monkeypatch.setattr(android, "available_memory", lambda: 6 * 1024**3)
    android.require_memory()


def synthetic_apk(directory: Path) -> Path:
    apk = directory / "textmoney-dev-1.2.3.apk"
    apk.write_bytes(b"synthetic apk")
    android.write_apk_record(apk, android.ApkRecord("a" * 40, True))
    return apk


def test_an_apk_needs_the_record_of_exactly_this_file(tmp_path: Path) -> None:
    with pytest.raises(android.EmulatorError, match="APK not found"):
        android.read_apk_record(tmp_path / "absent.apk")
    apk = synthetic_apk(tmp_path)
    assert android.read_apk_record(apk) == android.ApkRecord("a" * 40, True)
    apk.write_bytes(b"another apk")
    with pytest.raises(android.EmulatorError, match="does not describe this APK"):
        android.read_apk_record(apk)
    android.record_path(apk).write_text("{", encoding="utf-8")
    with pytest.raises(android.EmulatorError, match="unreadable"):
        android.read_apk_record(apk)
    android.record_path(apk).unlink()
    with pytest.raises(android.EmulatorError, match="build-android-dev"):
        android.read_apk_record(apk)


def test_installing_checks_the_package_and_version(fake: FakeAndroid, tmp_path: Path) -> None:
    adb = android.Adb("adb", "emulator-5554")
    identity = android.apk_identity(BADGING)
    android.install(adb, tmp_path / "app.apk", identity)
    assert fake.device_commands()[0][:3] == ["install", "--no-streaming", "-r"]
    fake.installed = "versionCode=6 minSdk=24\n    versionName=1.2.2"
    with pytest.raises(android.EmulatorError, match=r"has version 1.2.2 \(6\)"):
        android.install(adb, tmp_path / "app.apk", identity)
    with pytest.raises(android.EmulatorError, match="drive com.pioneer.textmoney.dev"):
        android.install(adb, tmp_path / "app.apk", ("com.pioneer.textmoney", "7", "1.2.3"))


@pytest.fixture
def android_task(
    fake: FakeAndroid, sdk: android.Sdk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list[dict[str, Any]]:
    """The task with a fake SDK and pytest; returns the recorded pytest runs."""
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "ANDROID_UI_OUTPUT", tmp_path / "build/ui-test-android")
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tasks, "release_identity", lambda: ("1.2.3", 7))
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(tasks, "capture_command", lambda *args: BADGING)
    monkeypatch.setattr(android, "require_sdk", lambda home, *, start: sdk)
    monkeypatch.setattr(android, "require_memory", lambda: None)
    monkeypatch.setattr(android, "source_state", lambda root: ("b" * 40, False))
    (tmp_path / "build/apk").mkdir(parents=True)
    synthetic_apk(tmp_path / "build/apk")
    runs: list[dict[str, Any]] = []

    def execute(*args: str, **options: Any) -> None:
        runs.append({"args": args, "running": fake.process.code is None, **options})
        report = Path(next(arg for arg in args if arg.startswith("--junitxml=")).split("=", 1)[1])
        report.write_text('<testsuite><testcase classname="t" name="ok"/></testsuite>')

    monkeypatch.setattr(tasks, "execute", execute)
    return runs


def test_the_task_runs_the_android_tests_and_stops_the_emulator(
    fake: FakeAndroid,
    android_task: list[dict[str, Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tasks.test_ui_android(Context(), keyword="expense", runs=2)
    first, second = android_task
    assert first["running"] and second["running"] and fake.process.code == 0
    assert first["args"][:4] == (sys.executable, "-m", "pytest", "ui_tests/android_app")
    assert "xvfb-run" not in first["args"]
    assert first["args"][-2:] == ("-k", "expense")
    assert first["env"]["TEXTMONEY_UI_ANDROID_SERIAL"] == "emulator-5554"
    artifacts = [run["env"]["TEXTMONEY_UI_ANDROID_ARTIFACTS"] for run in android_task]
    assert [Path(path).name for path in artifacts] == ["run-1", "run-2"]
    # Installed once for the whole task.
    assert [command[0] for command in fake.device_commands()].count("install") == 1
    output = capsys.readouterr()
    assert "commit bbbbbbbbbbbb" not in output.out
    assert "commit aaaaaaaaaaaa, with uncommitted changes" in output.out
    assert "another commit than HEAD" in output.err
    assert "2 runs in" in output.out


def test_the_task_stops_the_emulator_after_a_failed_test(
    fake: FakeAndroid, android_task: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: str, **options: Any) -> None:
        raise Exit("pytest failed with exit code 1", code=1)

    monkeypatch.setattr(tasks, "execute", fail)
    with pytest.raises(Exit, match="UI tests failed"):
        tasks.test_ui_android(Context())
    assert fake.process.code == 0


def test_the_task_stops_the_runs_when_the_emulator_is_lost(
    fake: FakeAndroid,
    android_task: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    passing = tasks.execute

    def crash_in_the_second_run(*args: str, **options: Any) -> None:
        passing(*args, **options)
        if len(android_task) == 2:
            fake.process.code = -11

    monkeypatch.setattr(tasks, "execute", crash_in_the_second_run)
    with pytest.raises(Exit, match="stopped answering"):
        tasks.test_ui_android(Context(), runs=5)
    assert len(android_task) == 2
    assert "2 of 5 runs in" in capsys.readouterr().out


def test_the_task_leaves_a_named_emulator_running(
    fake: FakeAndroid, android_task: list[dict[str, Any]]
) -> None:
    fake.emulators = {"emulator-5558": "someone-else"}
    tasks.test_ui_android(Context(), serial="emulator-5558")
    assert android_task[0]["env"]["TEXTMONEY_UI_ANDROID_SERIAL"] == "emulator-5558"
    assert fake.started == []
    assert ["emu", "kill"] not in fake.device_commands()


def test_the_task_refuses_a_phone_before_any_command(
    fake: FakeAndroid, android_task: list[dict[str, Any]]
) -> None:
    with pytest.raises(Exit, match="emulators only"):
        tasks.test_ui_android(Context(), serial=PHONE)
    assert fake.commands == [] and android_task == []


@pytest.mark.parametrize("damage", ["missing", "other file"])
def test_the_task_refuses_an_apk_without_a_matching_record(
    fake: FakeAndroid, android_task: list[dict[str, Any]], tmp_path: Path, damage: str
) -> None:
    apk = tmp_path / "build/apk/textmoney-dev-1.2.3.apk"
    if damage == "missing":
        android.record_path(apk).unlink()
    else:
        apk.write_bytes(b"rebuilt elsewhere")
    with pytest.raises(Exit, match="build-android-dev"):
        tasks.test_ui_android(Context())
    assert fake.commands == [] and android_task == []


def test_the_task_is_linux_only_and_needs_a_run(
    android_task: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(Exit, match="at least 1"):
        tasks.test_ui_android(Context(), runs=0)
    monkeypatch.setattr(tasks.platform, "system", lambda: "Windows")
    with pytest.raises(Exit, match="Linux only"):
        tasks.test_ui_android(Context())
    assert android_task == []


@pytest.mark.parametrize("serial,collected", [(None, False), ("emulator-5554", True)])
def test_android_tests_are_collected_only_for_an_emulator(
    serial: str | None, collected: bool
) -> None:
    env = os.environ.copy()
    env.pop("TEXTMONEY_UI_ANDROID_SERIAL", None)
    if serial:
        env["TEXTMONEY_UI_ANDROID_SERIAL"] = serial
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "ui_tests", "--collect-only", "-q", "-p", "no:xdist"]
        + ["-p", "no:cacheprovider"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "test_main_flows.py" in result.stdout
    assert ("android_app/test_example.py" in result.stdout.replace("\\", "/")) is collected


def test_labels_match_whole_lines_only() -> None:
    xml = (
        '<hierarchy><node content-desc="I already have records&#10;Open your journal" '
        'bounds="[0,0][10,20]"/><node text="Allow TextMoney Dev to access files?" '
        'bounds="[0,20][10,40]"/><node text="ALLOW" bounds="[0,40][10,60]"/>'
        '<node text="hidden" bounds="[0,0][0,0]"/></hierarchy>'
    )
    tile, title, button = parse_screen(xml)
    assert tile.matches("I already have records")
    assert not tile.matches("Open your journal")
    assert tile.center == (5, 10)
    assert button.matches("ALLOW") and not title.matches("ALLOW")
    assert not button.matches("Allow")


def test_typed_text_is_limited_to_what_adb_can_type() -> None:
    assert input_text_argument("Synthetic coffee 45.50") == "Synthetic%scoffee%s45.50"
    for value in ("", "Кава", "two\nlines", "50%s"):
        with pytest.raises(ValueError, match="adb cannot type"):
            input_text_argument(value)


def test_evidence_that_cannot_be_read_does_not_lose_the_rest(
    fake: FakeAndroid, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_tool(args: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        if "screencap -p" in args:
            raise android.EmulatorError("screencap did not finish")
        return fake.run_tool(args, **options)

    monkeypatch.setattr(android, "run_tool", run_tool)
    device = Android(android.Adb("adb", "emulator-5554"))
    failed = device.save_evidence(tmp_path / "evidence")
    assert failed == ["screenshot: screencap did not finish"]
    assert (tmp_path / "evidence/logcat.txt").is_file()
    assert (tmp_path / "evidence/screen.xml").is_file()


def test_only_the_keyboard_line_is_read_from_the_device(
    fake: FakeAndroid, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = {"shown": "mInputShown=true\n", "hidden": "mInputShown=false\n", "unknown": ""}
    state = "shown"
    monkeypatch.setattr(fake, "answer", lambda args: answers[state])
    device = Android(android.Adb("adb", "emulator-5554"))
    assert device.keyboard_shown()
    state = "hidden"
    assert not device.keyboard_shown()
    assert fake.device_commands()[0][1].endswith("| grep -o 'mInputShown=[a-z]*'")
    state = "unknown"
    with pytest.raises(android.EmulatorError, match="did not say"):
        device.keyboard_shown()


@pytest.mark.parametrize("landed", [False, True])
def test_a_tap_is_repeated_only_while_its_target_is_still_there(
    monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    """A slow next screen must not be answered by tapping a button that is already gone."""
    device = Android(android.Adb("adb", "emulator-5554"))
    screen = "Open"
    taps: list[str] = []
    waits: list[str] = []

    def tap_node(target: object) -> None:
        nonlocal screen
        taps.append(screen)
        # A landed tap leads to a slow screen; a lost one leaves the button.
        if landed:
            screen = "Loading"
        elif len(taps) == 2:
            screen = "Done"

    def wait_for_any(*labels: str, timeout: float = 0) -> str:
        nonlocal screen
        if waits and screen == "Loading":
            screen = "Done"
        waits.append(screen)
        if screen != "Done":
            raise AssertionError("not yet")
        return labels[0]

    def dump() -> str:
        return f'<hierarchy><node text="{screen}" bounds="[0,0][10,10]"/></hierarchy>'

    monkeypatch.setattr(device, "dump", dump)
    monkeypatch.setattr(device, "tap_node", tap_node)
    monkeypatch.setattr(device, "wait_for_any", wait_for_any)
    if landed:
        device.tap_until("Open", "Done")
        assert taps == ["Open"]
    else:
        with pytest.warns(UserWarning, match="tapping again"):
            device.tap_until("Open", "Done")
        assert taps == ["Open", "Open"]
