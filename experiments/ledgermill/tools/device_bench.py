"""Run the issue #104 benchmark APK on an Android device over adb and collect the results.

``uv run inv ledgermill-device-bench`` (see the task for options). With an authorised physical
device connected it installs the right APK, keeps the screen on, starts the app, streams its
logcat lines until the benchmark ends, and writes one JSON file in the same schema as the
desktop's ``conversion_bench.py``, then prints the comparison tables. With no device it prepares
nothing new and prints the exact commands for the maintainer: that is a pending external step,
not a failure.

An emulator is refused unless ``--allow-emulator`` is given, and then it is labelled as an
emulator, so an emulator number can never pass for a phone's.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
APKS = ROOT / "build/ledgermill/apk"
PACKAGE = "dev.textmoney.ledgermillprobe"
TAG = "LEDGERMILL_BENCH_"
CHUNKED = re.compile(r"^(\w+) (\d+) (\d+)/(\d+) (.*)$")

sys.path.insert(0, str(ROOT / "experiments/ledgermill/tools"))
import bench_report  # noqa: E402

PENDING = """\
PENDING EXTERNAL STEP: no authorised physical Android device is connected to adb.

APKs are ready in build/ledgermill/apk/ (see `ls build/ledgermill/apk`). To measure a phone:

  1. On the phone: Settings > About phone > tap "Build number" 7 times, then
     Developer options > turn on "USB debugging". Connect the USB cable and accept the
     "Allow USB debugging?" prompt. Keep the phone plugged in, unlocked and the screen on
     (this tool sets "Stay awake" for the run and restores your setting afterwards).
  2. On this machine: `adb devices` must list the phone as `device` (not `unauthorized`).
  3. Run: uv run inv ledgermill-device-bench
     It installs the probe app (a separate app, it never touches TextMoney), runs about
     40 minutes unattended (`--profile quick` about 10), and writes
     build/ledgermill/device-*.json plus a Markdown summary to compare with the desktop.
  4. Optional cleanup: adb uninstall dev.textmoney.ledgermillprobe
"""


def adb(
    serial: str | None, *args: str, timeout: float | None = 120, check: bool = True
) -> subprocess.CompletedProcess[str]:
    command = ["adb", *(["-s", serial] if serial else []), *args]
    return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=check)


def connected() -> list[tuple[str, str]]:
    """``(serial, state)`` of every device adb lists."""
    output = subprocess.run(
        ["adb", "devices"], capture_output=True, text=True, timeout=30, check=False
    ).stdout
    rows = [line.split() for line in output.splitlines()[1:] if line.strip()]
    return [(row[0], row[1]) for row in rows if len(row) >= 2]


def prop(serial: str, name: str) -> str:
    return adb(serial, "shell", "getprop", name, check=False).stdout.strip()


def describe(serial: str) -> dict[str, Any]:
    abis = prop(serial, "ro.product.cpu.abilist")
    model = prop(serial, "ro.product.model")
    hardware = prop(serial, "ro.hardware")
    emulator = (
        serial.startswith("emulator-")
        or prop(serial, "ro.kernel.qemu") == "1"
        or hardware in {"ranchu", "goldfish"}
        or "sdk" in model.lower()
    )
    return {
        "serial_is_emulator": emulator,
        "model": model,
        "manufacturer": prop(serial, "ro.product.manufacturer"),
        "android_release": prop(serial, "ro.build.version.release"),
        "android_sdk": prop(serial, "ro.build.version.sdk"),
        "abis": abis,
        "soc": prop(serial, "ro.soc.model") or hardware,
    }


def choose_apk(abis: str, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    # The primary ABI decides: an x86_64 emulator also lists arm64-v8a for translation, and a
    # 32-bit-only phone lists only armeabi-v7a (the arm APK carries both ARM libraries).
    primary = abis.split(",")[0]
    wanted = (
        "ledgermill-probe-arm64-v8a+armeabi-v7a.apk"
        if primary in {"arm64-v8a", "armeabi-v7a", "armeabi"}
        else "ledgermill-probe-x86_64.apk"
    )
    path = APKS / wanted
    if not path.is_file():
        raise SystemExit(f"{path} is missing; build it with `uv run inv ledgermill-android-probe`.")
    return path


class Collector:
    """Reassembles the app's ``LEDGERMILL_BENCH_*`` lines into one report."""

    def __init__(self) -> None:
        self.partial: dict[tuple[str, int], dict[int, str]] = {}
        self.start: dict[str, Any] = {}
        self.smoke: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []
        self.done: dict[str, Any] | None = None
        self.failed: str | None = None
        self.planned = 0

    def feed(self, line: str) -> None:
        position = line.find(TAG)
        if position < 0:
            return
        text = line[position:].rstrip()
        chunk = CHUNKED.match(text)
        if chunk:
            tag, sequence, index, count, payload = chunk.groups()
            pieces = self.partial.setdefault((tag, int(sequence)), {})
            pieces[int(index)] = payload
            if len(pieces) < int(count):
                return
            del self.partial[(tag, int(sequence))]
            payload = "".join(pieces[number] for number in sorted(pieces))
        else:
            tag, _, payload = text.partition(" ")
        value = json.loads(payload)
        match tag.removeprefix(TAG):
            case "START":
                self.start = value
            case "SMOKE":
                self.smoke = value
            case "PLAN":
                self.planned = value["configurations"]
            case "RESULT":
                self.results.append(value)
                label = f"{value.get('mode')} {value.get('variant')} {value.get('journal')}"
                outcome = (
                    value.get("error") or f"{value.get('cold_s', value.get('load_s', 0)):.2f}s"
                )
                print(f"[{len(self.results)}/{self.planned}] {label}: {outcome}", flush=True)
            case "DONE":
                self.done = value
            case "FAILED":
                self.failed = value


def run(args: argparse.Namespace) -> int:
    if shutil.which("adb") is None:
        print("adb is not installed or not on PATH.\n\n" + PENDING)
        return 0
    subprocess.run(["adb", "start-server"], capture_output=True, check=False)
    devices = connected()
    ready = [serial for serial, state in devices if state == "device"]
    if args.serial:
        ready = [serial for serial in ready if serial == args.serial]
    for serial, state in devices:
        if state != "device":
            print(f"{serial}: {state} (accept the USB debugging prompt on the phone)")
    if not ready:
        print(PENDING)
        return 0
    if len(ready) > 1:
        raise SystemExit(f"Several devices connected ({ready}); pick one with --serial.")
    serial = ready[0]
    info = describe(serial)
    if info["serial_is_emulator"] and not args.allow_emulator:
        print(
            f"{serial} is an emulator ({info['model']}). Emulator numbers must not be reported as "
            "a phone's; pass --allow-emulator to measure it anyway (it is labelled as such)."
        )
        return 0
    kind = "emulator" if info["serial_is_emulator"] else "device"
    apk = choose_apk(info["abis"], args.apk)
    print(
        f"{serial}: {info['manufacturer']} {info['model']}, Android {info['android_release']}, "
        f"ABIs {info['abis']}; installing {apk.name}"
    )
    adb(serial, "install", "-r", str(apk), timeout=600)
    stay = (
        adb(
            serial, "shell", "settings", "get", "global", "stay_on_while_plugged_in", check=False
        ).stdout.strip()
        or "0"
    )
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = (
        re.sub(r"[^A-Za-z0-9]+", "-", f"{info['manufacturer']}-{info['model']}").strip("-").lower()
    )
    raw = ROOT / f"build/ledgermill/{kind}-{slug}-{stamp}.log"
    collector = Collector()
    logcat = None
    try:
        adb(serial, "shell", "settings", "put", "global", "stay_on_while_plugged_in", "7")
        adb(serial, "shell", "input", "keyevent", "KEYCODE_WAKEUP", check=False)
        adb(serial, "shell", "am", "force-stop", PACKAGE, check=False)
        adb(serial, "logcat", "-G", "16M", check=False)  # a 40-minute run must not wrap the log
        adb(serial, "logcat", "-c")
        logcat = subprocess.Popen(
            ["adb", "-s", serial, "logcat", "-v", "raw", "-s", "flet.python:I"],
            stdout=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        started = adb(serial, "shell", "am", "start", "-W", "-n", f"{PACKAGE}/.MainActivity")
        cold_start = re.search(r"TotalTime: (\d+)", started.stdout)
        deadline = time.monotonic() + args.timeout * 60
        assert logcat.stdout is not None
        with raw.open("w", encoding="utf-8") as stream:
            while time.monotonic() < deadline and not (collector.done or collector.failed):
                line = logcat.stdout.readline()
                if not line:
                    break
                stream.write(line)
                collector.feed(line)
        if not (collector.done or collector.failed):
            alive = adb(serial, "shell", "pidof", PACKAGE, check=False).stdout.strip()
            print(
                "The benchmark did not finish:", "timed out" if alive else "the app is not running"
            )
    finally:
        if logcat is not None:
            logcat.terminate()
        adb(
            serial,
            "shell",
            "settings",
            "put",
            "global",
            "stay_on_while_plugged_in",
            stay,
            check=False,
        )
    if collector.failed:
        print("The app reported a failure:\n", collector.failed)
    report = {
        "schema": "ledgermill-bench/2",
        "kind": kind,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "profile": collector.start.get("profile", {}),
        "device": {
            **collector.start.get("device", {}),
            "adb": info,
            "app_cold_start_ms": int(cold_start.group(1)) if cold_start else None,
        },
        "journals": collector.start.get("journals", {}),
        "smoke": collector.smoke,
        "notes": [f"serial {serial}", f"fork isolation: {collector.start.get('fork')}"],
        "results": collector.results,
        "complete": collector.done is not None,
    }
    target = ROOT / f"build/ledgermill/{kind}-{slug}-{stamp}.json"
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nJSON: {target}\nraw log: {raw}\n")
    if report["results"]:
        print(bench_report.render(report))
    return 0 if collector.done else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--serial", help="adb serial when several devices are connected")
    parser.add_argument("--apk", help="APK to install instead of the one for the device's ABI")
    parser.add_argument("--timeout", type=float, default=240, help="minutes to wait")
    parser.add_argument("--allow-emulator", action="store_true", help="measure an emulator")
    args = parser.parse_args()
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()
