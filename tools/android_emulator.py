"""The Android emulator behind `uv run inv test-ui-android`: adb, the AVD and its life cycle.

Emulators only. The tests clear app data and folders, so every command for a device
names an `emulator-` serial and a connected phone is never addressed.
"""

import hashlib
import json
import logging
import os
import re
import shlex
import signal
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

PACKAGE = "com.pioneer.textmoney.dev"
AVD_NAME = "textmoney-ui"
SYSTEM_IMAGE = "system-images;android-35;google_apis;x86_64"
DEVICE_PROFILE = "pixel_6"
MIN_AVAILABLE_BYTES = 6 * 1024**3
BOOT_TIMEOUT_SECONDS = 180
BOOT_POLL_SECONDS = 2.0
STOP_TIMEOUT_SECONDS = 60
INSTALL_TIMEOUT_SECONDS = 300
# The console ports adb finds by itself; adb itself uses the odd port above each.
PORTS = range(5554, 5586, 2)
# Read-only and without snapshots, so every start is a clean one and nothing is kept.
EMULATOR_FLAGS = (
    "-read-only",
    "-no-snapshot",
    "-no-window",
    "-no-audio",
    "-no-boot-anim",
    "-gpu",
    "swiftshader_indirect",
)
ANIMATION_SETTINGS = (
    "window_animation_scale",
    "transition_animation_scale",
    "animator_duration_scale",
)


class EmulatorError(RuntimeError):
    """Something the Android tests need is missing or failed."""


def require_emulator_serial(serial: str) -> str:
    if not re.fullmatch(r"emulator-\d+", serial):
        raise EmulatorError(
            f"{serial!r} is not an emulator serial. The Android tests clear app data and folders, "
            "so they run on emulators only."
        )
    return serial


def run_tool(args: list[str], *, timeout: float, env: dict[str, str] | None = None):
    """Run one SDK tool and capture what it prints; the caller judges the exit code."""
    try:
        return subprocess.run(
            args,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            env=None if env is None else os.environ | env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise EmulatorError(f"Required command not found: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise EmulatorError(f"{describe(args)} did not finish in {timeout:g} s.") from exc


def describe(args: list[str]) -> str:
    """A command for an error message: the tool's name without its directory."""
    return " ".join([Path(args[0]).name, *args[1:]])[:200]


def check_result(args: list[str], result: subprocess.CompletedProcess[bytes]) -> None:
    if result.returncode:
        detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()[-500:]
        raise EmulatorError(f"{describe(args)} failed (exit {result.returncode}): {detail}")


@dataclass(frozen=True)
class Adb:
    """adb for one emulator; the serial is passed on every call."""

    executable: str
    serial: str

    def __post_init__(self) -> None:
        require_emulator_serial(self.serial)

    def run(
        self, *args: str, timeout: float = 60, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        command = [self.executable, "-s", self.serial, *args]
        result = run_tool(command, timeout=timeout)
        if check:
            check_result(command, result)
        return result

    def output(self, *args: str, timeout: float = 60) -> str:
        return self.run(*args, timeout=timeout).stdout.decode("utf-8", "replace").strip()

    def shell(self, *args: str, timeout: float = 60) -> str:
        """Run a command on the device; each argument reaches it as it is."""
        return self.output("shell", shlex.join(args), timeout=timeout)


@dataclass(frozen=True)
class Sdk:
    home: Path

    @property
    def adb(self) -> Path:
        return self.home / "platform-tools/adb"

    @property
    def emulator(self) -> Path:
        return self.home / "emulator/emulator"

    @property
    def avdmanager(self) -> Path:
        return self.home / "cmdline-tools/latest/bin/avdmanager"

    @property
    def sdkmanager(self) -> Path:
        return self.home / "cmdline-tools/latest/bin/sdkmanager"

    @property
    def system_image(self) -> Path:
        return self.home.joinpath(*SYSTEM_IMAGE.split(";"))

    @property
    def env(self) -> dict[str, str]:
        return {"ANDROID_HOME": str(self.home), "ANDROID_SDK_ROOT": str(self.home)}

    def install_hint(self, package: str) -> str:
        return f'{self.sdkmanager} "{package}"'


def require_sdk(home: Path | None, *, start: bool, kvm: Path = Path("/dev/kvm")) -> Sdk:
    """The SDK with what is needed; `start` is False for an emulator that already runs."""
    if home is None or not home.is_dir():
        raise EmulatorError(
            "Android SDK not found. Run uv run inv build-android-dev once, which lets Flet "
            "install it, or set ANDROID_HOME."
        )
    sdk = Sdk(home)
    missing = []
    if not sdk.adb.is_file():
        missing.append(f"adb: {sdk.install_hint('platform-tools')}")
    if start:
        if not sdk.emulator.is_file():
            missing.append(f"the emulator: {sdk.install_hint('emulator')}")
        if not (sdk.system_image / "system.img").is_file():
            missing.append(f"the system image: {sdk.install_hint(SYSTEM_IMAGE)}")
        if not os.access(kvm, os.R_OK | os.W_OK):
            missing.append(
                f"access to {kvm}: enable virtualisation and add your user to the kvm group"
            )
    if missing:
        raise EmulatorError("Missing for the Android tests:\n  " + "\n  ".join(missing))
    return sdk


def available_memory(meminfo: Path = Path("/proc/meminfo")) -> int:
    match = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo.read_text(encoding="ascii"), re.M)
    if match is None:
        raise EmulatorError(f"{meminfo} does not say how much memory is available.")
    return int(match[1]) * 1024


def require_memory() -> None:
    available = available_memory()
    if available < MIN_AVAILABLE_BYTES:
        raise EmulatorError(
            f"Only {available / 1024**3:.1f} GB of memory is available; the emulator needs "
            f"{MIN_AVAILABLE_BYTES / 1024**3:g} GB free to start. Wait for other builds or "
            "test runs to finish."
        )


def list_emulators(adb: str) -> list[str]:
    """Serials of the emulators adb sees. Phones are left out and never asked anything."""
    command = [adb, "devices"]
    result = run_tool(command, timeout=60)
    check_result(command, result)
    lines = result.stdout.decode("utf-8", "replace").splitlines()
    serials = (line.split()[0] for line in lines if "\t" in line)
    return [serial for serial in serials if re.fullmatch(r"emulator-\d+", serial)]


def running_avd(adb: str, serials: list[str], name: str = AVD_NAME) -> str | None:
    for serial in serials:
        result = Adb(adb, serial).run("emu", "avd", "name", timeout=15, check=False)
        lines = result.stdout.decode("utf-8", "replace").split()
        if result.returncode == 0 and lines and lines[0] == name:
            return serial
    return None


def ensure_avd(sdk: Sdk) -> bool:
    """Create the tests' own emulator when it is missing; say whether it was created."""
    command = [str(sdk.emulator), "-list-avds"]
    result = run_tool(command, timeout=60, env=sdk.env)
    check_result(command, result)
    if AVD_NAME in result.stdout.decode("utf-8", "replace").split():
        return False
    if not sdk.avdmanager.is_file():
        raise EmulatorError(f"avdmanager is missing: {sdk.install_hint('cmdline-tools;latest')}")
    # Never --force: an emulator of the same name must not be replaced.
    command = [str(sdk.avdmanager), "create", "avd", "-n", AVD_NAME]
    command += ["-k", SYSTEM_IMAGE, "-d", DEVICE_PROFILE]
    result = run_tool(command, timeout=180, env=sdk.env)
    check_result(command, result)
    return True


def free_port(taken: list[str]) -> int:
    for port in PORTS:
        if f"emulator-{port}" in taken:
            continue
        if all(_port_is_free(number) for number in (port, port + 1)):
            return port
    raise EmulatorError("No free emulator port between 5554 and 5585.")


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def start_process(args: list[str], log: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start in its own session, so Ctrl+C reaches the task first and the stop is clean."""
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as output:
        return subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            env=os.environ | env,
            start_new_session=True,
        )


def _stop_signals() -> list[signal.Signals]:
    names = ("SIGTERM", "SIGHUP")
    return [getattr(signal, name) for name in names if hasattr(signal, name)]


@contextmanager
def termination_raises() -> Iterator[None]:
    """Make SIGTERM and a closed terminal unwind like Ctrl+C, so `finally` blocks run."""

    def interrupt(number: int, frame: object) -> None:
        raise KeyboardInterrupt

    previous = {number: signal.signal(number, interrupt) for number in _stop_signals()}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


@contextmanager
def _signals_ignored() -> Iterator[None]:
    """A second Ctrl+C must not leave the emulator running."""
    numbers = [signal.SIGINT, *_stop_signals()]
    previous = {number: signal.signal(number, signal.SIG_IGN) for number in numbers}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def stop_emulator(adb: Adb, process: subprocess.Popen[bytes]) -> None:
    """Ask the emulator to stop, then end the process this task started if it stays."""
    with _signals_ignored():
        if process.poll() is not None:
            return
        asked = False
        try:
            asked = adb.run("emu", "kill", timeout=15, check=False).returncode == 0
        except EmulatorError:
            logger.warning("Could not ask %s to stop", adb.serial, exc_info=True)
        for end, wait in (
            (None, STOP_TIMEOUT_SECONDS if asked else 5),
            (process.terminate, 10),
            (process.kill, 10),
        ):
            if end is not None:
                end()
            try:
                process.wait(timeout=wait)
                return
            except subprocess.TimeoutExpired:
                continue
        raise EmulatorError(f"The emulator process {process.pid} did not stop.")


def wait_for_boot(adb: Adb, process: subprocess.Popen[bytes], log: Path) -> None:
    deadline = time.monotonic() + BOOT_TIMEOUT_SECONDS
    while True:
        if (code := process.poll()) is not None:
            raise EmulatorError(f"The emulator stopped while starting (exit {code}); see {log}.")
        try:
            result = adb.run("shell", "getprop sys.boot_completed", timeout=15, check=False)
            if result.stdout.strip() == b"1":
                return
        except EmulatorError:
            logger.info("%s does not answer yet", adb.serial, exc_info=True)
        if time.monotonic() > deadline:
            raise EmulatorError(
                f"The emulator did not start in {BOOT_TIMEOUT_SECONDS} s; see {log}."
            )
        time.sleep(BOOT_POLL_SECONDS)


def is_responding(adb: Adb) -> bool:
    """Whether the emulator is still there; it can crash in the middle of a run."""
    try:
        result = adb.run("get-state", timeout=15, check=False)
    except EmulatorError:
        logger.warning("%s does not answer", adb.serial, exc_info=True)
        return False
    return result.stdout.strip() == b"device"


def configure(adb: Adb) -> None:
    """The settings the tests rely on: UTC, English, no animations or crash pop-ups."""
    # The emulator's own -timezone option has no effect on this image.
    adb.shell("cmd", "alarm", "set-timezone", "UTC")
    for name in ANIMATION_SETTINGS:
        adb.shell("settings", "put", "global", name, "0")
    # "System UI isn't responding" can cover the app on a loaded computer.
    adb.shell("settings", "put", "global", "hide_error_dialogs", "1")
    locale = adb.shell("getprop", "ro.product.locale")
    if locale != "en-US":
        raise EmulatorError(f"The tests need an en-US emulator; this one is {locale!r}.")


@contextmanager
def running_emulator(sdk: Sdk, log: Path) -> Iterator[Adb]:
    """Start the tests' emulator, yield it booted and configured, and always stop it."""
    adb = str(sdk.adb)
    serials = list_emulators(adb)
    if leftover := running_avd(adb, serials):
        raise EmulatorError(
            f"{AVD_NAME} is already running as {leftover}, probably left by a run that was killed. "
            f"Use --serial {leftover}, or stop it: {adb} -s {leftover} emu kill"
        )
    port = free_port(serials)
    device = Adb(adb, f"emulator-{port}")
    command = [str(sdk.emulator), "-avd", AVD_NAME, "-port", str(port), *EMULATOR_FLAGS]
    with termination_raises():
        process = start_process(command, log, sdk.env)
        try:
            wait_for_boot(device, process, log)
            configure(device)
            yield device
        finally:
            stop_emulator(device, process)


@contextmanager
def named_emulator(sdk: Sdk, serial: str) -> Iterator[Adb]:
    """An emulator the caller started and named; it is set up but never stopped."""
    device = Adb(str(sdk.adb), require_emulator_serial(serial))
    if serial not in list_emulators(device.executable):
        raise EmulatorError(f"adb does not list {serial}.")
    configure(device)
    yield device


def record_path(apk: Path) -> Path:
    return apk.with_name(apk.name + ".json")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_state(root: Path) -> tuple[str, bool]:
    """The commit checked out and whether there are uncommitted changes."""
    values = []
    for command in (["git", "rev-parse", "HEAD"], ["git", "status", "--porcelain"]):
        result = run_tool([command[0], "-C", str(root), *command[1:]], timeout=60)
        check_result(command, result)
        values.append(result.stdout.decode("utf-8", "replace").strip())
    return values[0], bool(values[1])


@dataclass(frozen=True)
class ApkRecord:
    """What an APK was built from; its version alone cannot show that."""

    commit: str
    uncommitted: bool


def write_apk_record(apk: Path, record: ApkRecord) -> None:
    body = {
        "commit": record.commit,
        "uncommitted_changes": record.uncommitted,
        "sha256": file_sha256(apk),
    }
    record_path(apk).write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")


def read_apk_record(apk: Path) -> ApkRecord:
    """The record written beside `apk`, refused unless it describes exactly this file."""
    rebuild = "Build it again with uv run inv build-android-dev."
    if not apk.is_file():
        raise EmulatorError(f"APK not found: {apk}. {rebuild}")
    path = record_path(apk)
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
        commit, uncommitted = body["commit"], body["uncommitted_changes"]
        digest = body["sha256"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise EmulatorError(f"Missing or unreadable {path}. {rebuild}") from exc
    if digest != file_sha256(apk):
        raise EmulatorError(f"{path} does not describe this APK. {rebuild}")
    return ApkRecord(str(commit), bool(uncommitted))


def apk_identity(badging: str) -> tuple[str, str, str]:
    """Package, version code and version name from `aapt dump badging`."""
    match = re.search(
        r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'", badging, re.M
    )
    if match is None:
        raise EmulatorError("Could not read the package and version from the APK.")
    return match[1], match[2], match[3]


def install(adb: Adb, apk: Path, identity: tuple[str, str, str]) -> None:
    """Install the Dev APK and check that the device now has this version."""
    package, code, name = identity
    if package != PACKAGE:
        raise EmulatorError(f"{apk.name} is {package}; the Android tests drive {PACKAGE}.")
    # The default streamed install has stalled for over a minute on the emulator.
    adb.run("install", "--no-streaming", "-r", str(apk), timeout=INSTALL_TIMEOUT_SECONDS)
    details = adb.shell("dumpsys", "package", PACKAGE)
    found_code = re.search(r"versionCode=(\d+)", details)
    found_name = re.search(r"versionName=(\S+)", details)
    installed = (found_code and found_code[1], found_name and found_name[1])
    if installed != (code, name):
        raise EmulatorError(
            f"The device has version {installed[1]} ({installed[0]}) after installing "
            f"{name} ({code})."
        )
