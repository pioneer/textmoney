"""The sole task interface: uv run inv --list."""

import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from base64 import b64decode, b64encode
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from flet_cli.utils.android_sdk import AndroidSDK
from invoke.context import Context
from invoke.exceptions import Exit
from invoke.tasks import task
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from tools import (
    android_emulator,
    engine_build,
    linux_appimage,
    release_notes,
    ui_test_host,
    windows_installer,
)
from tools import release as release_tools

ROOT = Path(__file__).resolve().parent
HOSTS = {"linux": "Linux", "windows": "Windows", "macos": "Darwin"}
# Flet otherwise prompts before installing Flutter/Android SDKs, which fails without a TTY.
UNATTENDED = "--yes"
LINUX_DEV_APP_ID = "dev.textmoney.app"
STOCK_CLIENT_APP_ID = b"com.appveyor.flet"
UI_TEST_HOST = ROOT / "build/ui-test-host"
UI_TEST_BUILD_MODE = "profile"
UI_TEST_HOST_BINARY = (
    UI_TEST_HOST / f"build/linux/x64/{UI_TEST_BUILD_MODE}/bundle/{ui_test_host.PROJECT_NAME}"
)
UI_TEST_HOST_MARKER = UI_TEST_HOST / ".textmoney-ui-host"
UI_TEST_TIMEOUT_SECONDS = 300
ANDROID_UI_TESTS = "ui_tests/android_app"
ANDROID_UI_OUTPUT = ROOT / "build/ui-test-android"
# A screen dump takes seconds, so one flow on the emulator can take five minutes.
ANDROID_UI_TEST_TIMEOUT_SECONDS = 600
ANDROID_ICON_CANVAS_SIZE = 620
ANDROID_ICON_BACKGROUND = "#E0F8EF"
ANDROID_SIGNING_ENV = (
    "FLET_ANDROID_SIGNING_KEY_STORE",
    "FLET_ANDROID_SIGNING_KEY_ALIAS",
    "FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD",
    "FLET_ANDROID_SIGNING_KEY_PASSWORD",
)
# Eight workers come close to the speed of twelve on a 6-core/12-thread laptop while
# using less memory and leaving threads for other applications.
MAX_TEST_WORKERS = 8
WORKERS_HELP = (
    f"pytest-xdist workers: a number, 'auto' or 0 for one process. "
    f"Default: CPU count, at most {MAX_TEST_WORKERS}."
)
COMMAND_PROGRESS_INTERVAL_SECONDS = 15.0
ANDROID_BUILD_ATTEMPTS = 3
ANDROID_BUILD_RETRY_SECONDS = 60
ANDROID_TRANSIENT_BUILD_MARKERS = (
    "Received status code 429 from server",
    "Too Many Requests",
)


class RetryableCommandFailure(Exit):
    """A command failed with a known transient error."""


def progress(message: str, *, stderr: bool = False) -> None:
    """Print a timestamped task-stage line in the same style as Flet's output."""
    print(
        f"[{datetime.now():%H:%M:%S}] {message}",
        file=sys.stderr if stderr else sys.stdout,
        flush=True,
    )


def format_elapsed(seconds: float) -> str:
    whole = max(0, int(seconds))
    minutes, seconds = divmod(whole, 60)
    return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"


def execute(
    *args: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    unset_env: tuple[str, ...] = (),
    progress_label: str = "",
    progress_interval: float = COMMAND_PROGRESS_INTERVAL_SECONDS,
    retryable_failure_markers: tuple[str, ...] = (),
) -> None:
    sys.stdout.flush()
    process_env = os.environ | (env or {})
    for name in unset_env:
        process_env.pop(name, None)
    if not progress_label:
        try:
            subprocess.run(args, cwd=cwd or ROOT, env=process_env, check=True)
        except FileNotFoundError as exc:
            raise Exit(f"Required command not found: {args[0]}", code=1) from exc
        except subprocess.CalledProcessError as exc:
            raise Exit(
                f"{args[0]} failed with exit code {exc.returncode}", code=exc.returncode
            ) from exc
        return

    started = time.monotonic()
    output_lines: list[str] = []
    output_thread: threading.Thread | None = None
    try:
        process = subprocess.Popen(
            args,
            cwd=cwd or ROOT,
            env=process_env,
            stdout=subprocess.PIPE if retryable_failure_markers else None,
            stderr=subprocess.STDOUT if retryable_failure_markers else None,
            text=bool(retryable_failure_markers),
            errors="replace" if retryable_failure_markers else None,
        )
        if retryable_failure_markers:
            assert process.stdout is not None

            def forward_output() -> None:
                assert process.stdout is not None
                for line in process.stdout:
                    output_lines.append(line)
                    print(line, end="", flush=True)

            output_thread = threading.Thread(target=forward_output, daemon=True)
            output_thread.start()
    except FileNotFoundError as exc:
        raise Exit(f"Required command not found: {args[0]}", code=1) from exc
    try:
        while True:
            try:
                returncode = process.wait(timeout=progress_interval)
                break
            except subprocess.TimeoutExpired:
                progress(
                    f"{progress_label} still running "
                    f"({format_elapsed(time.monotonic() - started)} elapsed)...",
                    stderr=True,
                )
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        if output_thread is not None:
            output_thread.join()
    elapsed = format_elapsed(time.monotonic() - started)
    if returncode:
        failure = subprocess.CalledProcessError(returncode, args)
        output = "".join(output_lines)
        if any(marker in output for marker in retryable_failure_markers):
            raise RetryableCommandFailure(
                f"{args[0]} failed with exit code {returncode} after a transient error",
                code=returncode,
            ) from failure
        raise Exit(f"{args[0]} failed with exit code {returncode}", code=returncode) from failure
    progress(f"{progress_label} finished in {elapsed}.")


def require_host(target: str) -> None:
    expected = "Darwin" if target in {"ipa", "ios-simulator", "ios"} else HOSTS.get(target)
    if expected and platform.system() != expected:
        raise Exit(f"{target} requires {expected}; current host is {platform.system()}.", code=1)


def debug_env(debug: bool) -> dict[str, str]:
    return {
        "APP_DEBUG": "1" if debug else "0",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def stage_assets(*, linux: bool = False, windows: bool = False, android: bool = False) -> None:
    progress("Validating application icon...")
    validate_icon()
    progress("Compiling translations...")
    compile_translations()
    # Flet's exclusions match exact paths, so nested development caches can leak.
    progress("Removing stale bytecode caches...")
    for cache in (ROOT / "src").rglob("__pycache__"):
        if cache.is_symlink():
            cache.unlink()
        else:
            shutil.rmtree(cache)
    progress("Staging release metadata...")
    stage_release()
    progress("Copying application assets...")
    destination = ROOT / "src/assets"
    if destination.is_symlink():
        raise Exit("src/assets must not be a symlink; it is generated by Invoke.", code=1)
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(ROOT / "assets", destination)
    if android:
        # A platform-specific source prevents Flet from adding padding a second time.
        progress("Generating Android adaptive icon...")
        android_icon().save(destination / "icon_android.png")
    for target, enabled in (("linux", linux), ("windows", windows)):
        if enabled:
            progress(f"Generating {target} window icon...")
            desktop_icon().save(destination / f"icon_{target}.png")


def android_icon() -> Image.Image:
    """Keep the canonical artwork inside Android's adaptive safe circle."""
    validate_icon()
    with Image.open(ROOT / "assets/icon.png") as source:
        image = source.convert("RGBA")
    size = ANDROID_ICON_CANVAS_SIZE
    result = Image.new("RGBA", (1024, 1024), ANDROID_ICON_BACKGROUND)
    result.alpha_composite(
        image.resize((size, size), Image.Resampling.LANCZOS),
        ((1024 - size) // 2, (1024 - size) // 2),
    )
    result.putalpha(image.getchannel("A"))
    return result


def desktop_icon() -> Image.Image:
    """Frame the complete canonical badge without replacing its artwork."""
    validate_icon()
    with Image.open(ROOT / "assets/icon.png") as source:
        artwork = source.convert("RGBA").resize((944, 944), Image.Resampling.LANCZOS)
    result = Image.new("RGBA", (1024, 1024))
    result.alpha_composite(artwork, (40, 40))
    return result


def release_identity() -> tuple[str, int]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return project["project"]["version"], project["tool"]["flet"]["build_number"]


def android_release_configuration() -> tuple[str, str, str]:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return (
        project["tool"]["flet"]["bundle_id"],
        project["tool"]["textmoney"]["android_release"]["signing_alias"],
        project["tool"]["textmoney"]["android_release"]["certificate_sha256"],
    )


def release_setup_command(
    *args: str, body: bytes | None = None, env: dict[str, str] | None = None
) -> bytes:
    """Capture tool output so signing failures cannot expose secret inputs."""
    try:
        result = subprocess.run(
            args,
            cwd=ROOT,
            input=body,
            capture_output=True,
            env=os.environ | (env or {}),
            check=False,
        )
    except FileNotFoundError as exc:
        raise Exit(f"Required command not found: {args[0]}.", code=1) from exc
    if result.returncode:
        raise Exit(
            f"{args[0]} {args[1]} failed (exit {result.returncode}); "
            "check credentials, permissions, and tool configuration. "
            "Tool output was withheld to protect signing credentials.",
            code=1,
        )
    return result.stdout


def check_android_release_tools() -> None:
    for command in ("java", "keytool", "gh"):
        if shutil.which(command) is None:
            raise Exit(
                f"Missing {command}. On Manjaro, run in your console:\n"
                "sudo pacman -S --needed jdk17-openjdk github-cli\n"
                "Then authenticate with: gh auth login",
                code=1,
            )
    result = subprocess.run(["java", "-version"], capture_output=True, text=True, check=False)
    match = re.search(r'version "(\d+)', result.stdout + result.stderr)
    if result.returncode or match is None or int(match[1]) < 17:
        raise Exit(
            "JDK 17 or newer is required. On Manjaro, run in your console:\n"
            "sudo pacman -S --needed jdk17-openjdk\n"
            "archlinux-java status\n"
            "sudo archlinux-java set java-17-openjdk\n"
            "java -version",
            code=1,
        )
    for tool in ("apksigner", "aapt"):
        android_build_tool(tool)
    release_setup_command("gh", "auth", "status")
    print("Java, keytool, Android Build Tools, and GitHub authentication checked.")


@task
def setup_android_release(
    context: Context,
    keystore: str = "",
    upload_secrets: bool = False,
) -> None:
    """Check the production key; optionally upload signing secrets to GitHub."""
    check_android_release_tools()
    key_path = (
        Path(keystore or "~/.local/share/pioneer-signing/android-release.jks")
        .expanduser()
        .resolve()
    )
    if not key_path.is_file():
        raise Exit("Existing production keystore not found; no key was created.", code=1)
    if platform.system() != "Windows" and key_path.stat().st_mode & 0o077:
        raise Exit(
            "Keystore permissions are too broad; restrict it to its owner (chmod 600).",
            code=1,
        )
    if not sys.stdin.isatty():
        raise Exit("Run setup in an interactive terminal for private password prompts.", code=1)
    _, alias, fingerprint = android_release_configuration()
    store_password = getpass.getpass("Keystore password: ")
    key_password = getpass.getpass("Private-key password: ")
    if not store_password or not key_password:
        raise Exit("Both passwords are required; no secrets were uploaded.", code=1)
    secret_env = {
        "TEXTMONEY_SETUP_STORE_PASSWORD": store_password,
        "TEXTMONEY_SETUP_KEY_PASSWORD": key_password,
    }
    key_args = (
        "-keystore",
        str(key_path),
        "-alias",
        alias,
        "-storepass:env",
        "TEXTMONEY_SETUP_STORE_PASSWORD",
    )
    certificate = release_setup_command("keytool", "-exportcert", *key_args, env=secret_env)
    if hashlib.sha256(certificate).hexdigest() != fingerprint.replace(":", "").lower():
        raise Exit("Existing key does not match the pinned production certificate.", code=1)
    release_setup_command(
        "keytool",
        "-certreq",
        *key_args,
        "-keypass:env",
        "TEXTMONEY_SETUP_KEY_PASSWORD",
        env=secret_env,
    )
    print("Production certificate and private-key password verified; keystore unchanged.")
    if not upload_secrets:
        print("No secrets uploaded. Use --upload-secrets to configure GitHub signing secrets.")
        return
    repository = "pioneer/textmoney"
    environment = "android-production"
    release_setup_command("gh", "api", f"repos/{repository}/environments/{environment}")
    print(
        f"Target: {repository}, environment {environment}.\n"
        f"Review protection rules first: https://github.com/{repository}/settings/environments\n"
        "This replaces all three Android signing secrets; it does not change protection rules.\n"
        "Uploads are not atomic; if one fails, rerun setup to finish all three."
    )
    if input("Type UPLOAD to confirm: ").strip() != "UPLOAD":
        raise Exit("Cancelled; no signing secrets were uploaded.", code=1)
    secrets = {
        "ANDROID_KEYSTORE_BASE64": b64encode(key_path.read_bytes()),
        "ANDROID_KEYSTORE_PASSWORD": store_password.encode(),
        "ANDROID_KEY_PASSWORD": key_password.encode(),
    }
    for name, value in secrets.items():
        release_setup_command(
            "gh",
            "secret",
            "set",
            name,
            "--repo",
            repository,
            "--env",
            environment,
            body=value,
        )
        print(f"Uploaded {name}.")
    print("Signing secrets configured. No APK built, tag pushed, or release published.")


def validate_android_signing_environment() -> dict[str, str]:
    values = {name: os.environ.get(name, "").strip() for name in ANDROID_SIGNING_ENV}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise Exit(
            "Production signing is not configured; missing environment variable(s): "
            + ", ".join(missing),
            code=1,
        )

    bundle_id, expected_alias, _ = android_release_configuration()
    if values["FLET_ANDROID_SIGNING_KEY_ALIAS"] != expected_alias:
        raise Exit(
            f"Production signing alias must be {expected_alias!r} for {bundle_id}.",
            code=1,
        )
    keystore = Path(values["FLET_ANDROID_SIGNING_KEY_STORE"]).expanduser()
    if not keystore.is_file():
        raise Exit(
            "The configured Android release keystore does not exist or is not a file.", code=1
        )
    values["FLET_ANDROID_SIGNING_KEY_STORE"] = str(keystore)
    return values


def capture_command(*args: str) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise Exit(f"Required command not found: {args[0]}", code=1) from exc
    if result.returncode:
        raise Exit(f"{args[0]} failed with exit code {result.returncode}.", code=result.returncode)
    return result.stdout


def previous_release_build_number(
    tag: str, *, platforms: tuple[str, ...] = release_tools.PLATFORMS
) -> int:
    """Return the Android version code of the prior release.

    A release without Android does not rebuild the APKs, so it must not require the
    candidate build number to advance. It still reports the previous code so the
    scheduled version change keeps a monotonic value.
    """
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repository:
        repository = capture_command(
            "gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"
        ).strip()
    try:
        releases = json.loads(
            capture_command(
                "gh",
                "release",
                "list",
                "--limit",
                "100",
                "--json",
                "tagName,isDraft,isPrerelease",
            )
        )
    except json.JSONDecodeError as exc:
        raise Exit("GitHub returned invalid release metadata.", code=1) from exc
    if not isinstance(releases, list):
        raise Exit("GitHub returned an invalid release list.", code=1)
    if any(
        isinstance(release, dict)
        and release.get("tagName") == tag
        and release.get("isDraft") is False
        for release in releases
    ):
        raise Exit(f"Release tag {tag} is already published; refusing to rebuild it.", code=1)
    published = [
        release
        for release in releases
        if isinstance(release, dict)
        and release.get("isDraft") is False
        and isinstance(release.get("tagName"), str)
        and release["tagName"] != tag
    ]
    requested = release_tools.parse_version(tag.removeprefix("v"))
    if any(
        release_tools.parse_version(release["tagName"].removeprefix("v")) >= requested
        for release in published
    ):
        raise Exit(
            "The candidate version must exceed every published release, including prereleases.",
            code=1,
        )
    previous_tag = max(
        published,
        key=lambda release: release_tools.parse_version(release["tagName"].removeprefix("v")),
        default=None,
    )
    if previous_tag is None:
        raise Exit("Could not find a prior published GitHub Release.", code=1)
    previous_tag = previous_tag["tagName"]

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise Exit("Could not determine a valid GitHub repository identifier.", code=1)
    content = capture_command(
        "gh",
        "api",
        f"repos/{repository}/contents/pyproject.toml?ref={previous_tag}",
        "--jq",
        ".content",
    )
    try:
        encoded_content = "".join(content.split())
        previous_project = tomllib.loads(b64decode(encoded_content, validate=True).decode("utf-8"))
        build_number = previous_project["tool"]["flet"]["build_number"]
        previous_bundle_id = previous_project["tool"]["flet"]["bundle_id"]
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise Exit(
            f"Could not read the Android version code from prior release {previous_tag}.", code=1
        ) from exc
    if not isinstance(build_number, int) or build_number < 1:
        raise Exit(f"Prior release {previous_tag} has an invalid Android version code.", code=1)
    if "android" not in platforms:
        return build_number
    current_bundle_id, _, _ = android_release_configuration()
    if previous_bundle_id != current_bundle_id:
        raise Exit(
            f"Android application ID changed since prior release {previous_tag}; "
            "in-place updates cannot be verified.",
            code=1,
        )
    return build_number


def validate_android_release_version(
    tag: str, *, platforms: tuple[str, ...] = release_tools.PLATFORMS
) -> None:
    version, build_number = release_identity()
    expected_tag = f"v{version}"
    if tag != expected_tag:
        raise Exit(
            f"Release tag {tag!r} must match the project version tag {expected_tag!r}.", code=1
        )
    if build_number < 1:
        raise Exit("Android version code must be a positive integer.", code=1)
    if "android" not in platforms:
        return
    previous_build_number = previous_release_build_number(tag, platforms=platforms)
    if build_number <= previous_build_number:
        raise Exit(
            f"Android version code {build_number} must be greater than the prior release "
            f"version code {previous_build_number}.",
            code=1,
        )


def android_build_tool(name: str) -> str:
    executable = name + (".exe" if platform.system() == "Windows" else "")
    sdk = AndroidSDK.android_home_dir()
    if sdk is not None:
        build_tools = sdk / "build-tools"
        if build_tools.is_dir():
            for version in sorted(build_tools.iterdir(), reverse=True):
                candidate = version / executable
                if candidate.is_file():
                    return str(candidate)
    if path := shutil.which(name):
        return path
    raise Exit(f"{name} is required; install Android SDK Build Tools or add it to PATH.", code=1)


def verify_android_release_apk(apk: Path, abi: str) -> None:
    version, build_number = release_identity()
    bundle_id, _, expected_fingerprint = android_release_configuration()
    abis = release_tools.android_abis(version)
    if abi not in abis:
        raise Exit(f"Unsupported release APK architecture: {abi}.", code=1)
    expected_filename = release_tools.android_apk_names(version)[abis.index(abi)]
    if apk.name != expected_filename:
        raise Exit(f"Release APK must be named {expected_filename}.", code=1)
    if not apk.is_file() or apk.stat().st_size == 0:
        raise Exit("The release APK is missing or empty.", code=1)

    expected_digest = re.sub(r"[^0-9a-f]", "", expected_fingerprint.lower())
    if (
        not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){31}[0-9a-fA-F]{2}", expected_fingerprint)
        or len(expected_digest) != 64
    ):
        raise Exit("The pinned Android release certificate fingerprint is invalid.", code=1)

    signer_output = capture_command(
        android_build_tool("apksigner"), "verify", "--verbose", "--print-certs", str(apk)
    )
    signer_digests = re.findall(
        r"certificate SHA-256 digest:\s*([0-9a-fA-F:]+)", signer_output, flags=re.IGNORECASE
    )
    if not signer_digests or any(
        re.sub(r"[^0-9a-f]", "", digest.lower()) != expected_digest for digest in signer_digests
    ):
        raise Exit("APK signer does not match the pinned production certificate.", code=1)

    badging = capture_command(android_build_tool("aapt"), "dump", "badging", str(apk))
    package = re.search(
        r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'",
        badging,
        flags=re.MULTILINE,
    )
    if package is None:
        raise Exit("Could not read package identity and version metadata from the APK.", code=1)
    actual_bundle, actual_build, actual_version = package.groups()
    if actual_bundle != bundle_id:
        raise Exit(f"APK application ID is {actual_bundle!r}, expected {bundle_id!r}.", code=1)
    if int(actual_build) != build_number or actual_version != version:
        raise Exit(
            f"APK version metadata is {actual_version}/{actual_build}; "
            f"expected {version}/{build_number}.",
            code=1,
        )
    try:
        with ZipFile(apk) as archive:
            native_files = {
                name
                for name in archive.namelist()
                if name.startswith("lib/") and name.endswith(".so")
            }
    except (OSError, BadZipFile) as exc:
        raise Exit("Could not inspect the release APK's native libraries.", code=1) from exc
    observed_abis = {name.split("/")[1] for name in native_files}
    if observed_abis != {abi}:
        raise Exit(
            f"APK native architectures are {sorted(observed_abis)!r}; expected only {abi}.", code=1
        )
    if f"lib/{abi}/libtextmoney_engine-_native.so" not in native_files:
        raise Exit("Release APK is missing the accounting engine library.", code=1)
    required = {f"lib/{abi}/libapp.so", f"lib/{abi}/libflutter.so"}
    if not required <= native_files or not any(
        name.startswith(f"lib/{abi}/libpython") for name in native_files
    ):
        raise Exit("Release APK is missing the Flutter app, engine or Python runtime.", code=1)
    print(
        f"Verified {apk} ({apk.stat().st_size} bytes): {bundle_id} "
        f"{version} ({build_number}), {abi}, production signer {expected_fingerprint}."
    )


def stage_release() -> None:
    version, build = release_identity()
    (ROOT / "src/app").mkdir(parents=True, exist_ok=True)
    (ROOT / "src/app/.release.json").write_text(
        json.dumps({"version": version, "build_number": build}) + "\n", encoding="utf-8"
    )


def validate_icon() -> None:
    icon = ROOT / "assets/icon.png"
    if not icon.is_file():
        raise Exit("Missing canonical assets/icon.png; see docs/branding.md.", code=1)
    with Image.open(icon) as image:
        if image.format != "PNG" or image.size != (1024, 1024):
            raise Exit("assets/icon.png must be a 1024 x 1024 PNG.", code=1)
        image.verify()


def find_adb() -> str | None:
    if found := shutil.which("adb"):
        return found
    sdk = AndroidSDK.android_home_dir()
    if sdk is None:
        return None
    adb = sdk / "platform-tools" / ("adb.exe" if platform.system() == "Windows" else "adb")
    return str(adb) if adb.is_file() else None


def build_target(
    target: str,
    *extra: str,
    signing: bool = False,
    env: dict[str, str] | None = None,
    retry_transient_network_errors: bool = False,
) -> None:
    if signing and target != "apk":
        raise Exit("Production signing is supported only for Android APK builds.", code=1)
    require_host(target)
    (ROOT / "src/app/.debug-mode").unlink(missing_ok=True)
    progress(f"Staging assets for {target}...")
    stage_started = time.monotonic()
    stage_assets(
        linux=target == "linux", windows=target == "windows", android=target in {"apk", "aab"}
    )
    progress(
        f"Assets staged in {format_elapsed(time.monotonic() - stage_started)}; "
        f"starting Flet {target} build..."
    )
    build_env = debug_env(False) | (env or {})
    if wheels := engine_build.build_wheels(target, extra, execute):
        build_env["PIP_FIND_LINKS"] = str(wheels)
    execute(
        "flet",
        "build",
        target,
        UNATTENDED,
        *extra,
        env=build_env,
        unset_env=() if signing else ANDROID_SIGNING_ENV,
        progress_label=f"Flet {target} build",
        retryable_failure_markers=(
            ANDROID_TRANSIENT_BUILD_MARKERS if retry_transient_network_errors else ()
        ),
    )
    if target == "apk":
        version, _ = release_identity()
        progress("Naming the versioned APK...")
        (ROOT / "build/apk/textmoney.apk").replace(ROOT / f"build/apk/textmoney-{version}.apk")
    if target in {"linux", "windows", "macos"}:
        (ROOT / "build" / target / ".textmoney-client").write_text(
            web_client_fingerprint(), encoding="ascii"
        )


def prepare_linux_dev_client(bundle: Path | None = None) -> Path:
    """Brand an isolated client without changing its source bundle."""
    import flet_desktop

    validate_icon()
    stock = bundle if bundle is not None else flet_desktop.ensure_client_cached() / "flet"
    original = (b"com.pioneer.textmoney" if bundle is not None else STOCK_CLIENT_APP_ID) + b"\0"
    replacement = (LINUX_DEV_APP_ID.encode("ascii") + b"\0").ljust(len(original), b"\0")
    binary = (stock / ("textmoney" if bundle is not None else "flet")).read_bytes()
    if len(original) != len(replacement) or binary.count(original) != 1:
        raise Exit(
            "Flet Linux client identity changed; update the development icon adapter.", code=1
        )

    destination = ROOT / "build/linux-dev-client"
    if destination.is_symlink():
        raise Exit("build/linux-dev-client must not be a symlink.", code=1)
    if destination.exists():
        shutil.rmtree(destination)
    (destination / "data").mkdir(parents=True)
    (destination / "lib").symlink_to(stock / "lib", target_is_directory=True)
    for item in (stock / "data").iterdir():
        if item.name != "app_icon.png":
            (destination / "data" / item.name).symlink_to(item, target_is_directory=item.is_dir())
    icon_image = desktop_icon()
    icon_bytes = icon_image.tobytes()
    icon = destination / "data" / f"app_icon-{hashlib.sha256(icon_bytes).hexdigest()}.png"
    icon_image.save(icon)
    (destination / "data/app_icon.png").symlink_to(icon.name)
    executable = destination / "flet"
    executable.write_bytes(binary.replace(original, replacement))
    executable.chmod(0o755)

    data_home = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share")))
    entry = data_home / "applications" / f"{LINUX_DEV_APP_ID}.desktop"
    entry.parent.mkdir(parents=True, exist_ok=True)
    root = str(ROOT).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    entry.write_text(
        "[Desktop Entry]\nType=Application\nName=TextMoney (development)\n"
        f'Exec=uv --directory "{root}" run inv run\n'
        f"Icon={icon}\nTerminal=false\nNoDisplay=true\n"
        f"StartupWMClass={LINUX_DEV_APP_ID}\n",
        encoding="utf-8",
    )
    return destination


def web_client_fingerprint() -> str:
    paths = [ROOT / "pyproject.toml", ROOT / "uv.lock"]
    for extension in (
        "browser-history-bridge",
        "finance-saf",
        "notification-bridge",
        "popup-keyboard",
    ):
        base = ROOT / "extensions" / extension
        paths.append(base / "pyproject.toml")
        flutter = base / "src/flutter"
        paths.extend(sorted(flutter.glob("*/pubspec.yaml")))
        paths.extend(sorted(flutter.glob("*/lib/**/*")))
        paths.extend(
            sorted(
                path
                for path in flutter.glob("*/android/**/*")
                if ".gradle" not in path.relative_to(flutter).parts
                and "build" not in path.relative_to(flutter).parts
            )
        )
    digest = hashlib.sha256()
    for path in paths:
        if path.is_file():
            digest.update(str(path.relative_to(ROOT)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def require_web_dev_client() -> Path:
    client = ROOT / "build/web-dev-client"
    marker = client / ".textmoney-client"
    if (
        not (client / "index.html").is_file()
        or not (client / "main.dart.js").is_file()
        or not marker.is_file()
        or marker.read_text(encoding="ascii").strip() != web_client_fingerprint()
    ):
        raise Exit("Web preview client missing or stale. Run uv run inv build-web-client.", code=1)
    return client


def require_desktop_client() -> None:
    host = platform.system()
    target = next((name for name, system in HOSTS.items() if system == host), None)
    if target is None:
        raise Exit(f"Unsupported host: {host}", code=1)
    directory = ROOT / "build" / target
    marker = directory / ".textmoney-client"

    def ready() -> bool:
        executable = (
            (directory / "textmoney").is_file()
            if target == "linux"
            else (directory / "textmoney.exe").is_file()
            if target == "windows"
            else any(
                binary.is_file()
                for bundle in directory.glob("*.app")
                for binary in bundle.glob("Contents/MacOS/*")
            )
        )
        if not executable or not marker.is_file():
            return False
        try:
            fingerprint = marker.read_text(encoding="ascii")
        except UnicodeError:
            return False
        return fingerprint == web_client_fingerprint()

    if ready():
        return
    print(f"Desktop client missing or stale; building {target} client...", flush=True)
    marker.unlink(missing_ok=True)
    fingerprint = web_client_fingerprint()
    verified = False
    try:
        build_target(target)
        if web_client_fingerprint() != fingerprint:
            raise Exit(
                "Desktop client inputs changed during the build. Run the task again.", code=1
            )
        if not ready():
            raise Exit(
                f"The {target} build did not produce a current desktop client. "
                "Check the build output.",
                code=1,
            )
        verified = True
    finally:
        if not verified:
            marker.unlink(missing_ok=True)


@task
def build_web_client(context: Context) -> None:
    """Build the extension-enabled client for dynamic web hot reload."""
    import flet_web

    build_target("web")
    source = ROOT / "build/web"
    destination = ROOT / "build/web-dev-client"
    if destination.is_symlink():
        raise Exit("build/web-dev-client must not be a symlink.", code=1)
    if destination.exists():
        if not (destination / ".textmoney-client").is_file():
            raise Exit("Refusing to replace an unrecognized web preview client directory.", code=1)
        shutil.rmtree(destination)
    shutil.copytree(source, destination)
    # Flet's dynamic server patches its unconfigured index with WebSocket settings.
    shutil.copyfile(Path(flet_web.__file__).parent / "web/index.html", destination / "index.html")
    (destination / ".textmoney-client").write_text(web_client_fingerprint(), encoding="ascii")


def flutter_executable() -> Path:
    """Flet's own Flutter SDK, the one the desktop client is built with."""
    from flet.version import flutter_version
    from flet_cli.utils.flutter import get_flutter_dir

    executable = Path(get_flutter_dir(flutter_version)) / "bin/flutter"
    if not executable.is_file():
        raise Exit(
            f"Flutter {flutter_version} not found at {executable}. "
            "Run uv run inv run once; it installs Flutter while building the desktop client.",
            code=1,
        )
    return executable


def ui_test_host_inputs() -> tuple[str, str, str]:
    """The generated pubspec, extension list and the fingerprint of everything they build from."""
    from flet.version import flet_version, flutter_version

    root = ROOT / "build/flutter-packages"
    packages = {
        path.name: path.resolve()
        for path in sorted(root.iterdir() if root.is_dir() else [])
        if (path / "pubspec.yaml").is_file()
    }
    if not packages:
        raise Exit(
            "build/flutter-packages is missing. Run uv run inv run once to build the client.",
            code=1,
        )
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    overrides = project["tool"]["flet"]["flutter"]["pubspec"]["dependency_overrides"]
    pubspec = ui_test_host.pubspec(
        flet_version=flet_version, packages=packages, overrides=overrides
    )
    extensions = ui_test_host.extensions_dart(packages)
    digest = hashlib.sha256()
    for text in (flet_version, flutter_version, pubspec, extensions, web_client_fingerprint()):
        digest.update(text.encode("utf-8"))
    sources = sorted((ROOT / "ui_tests/flutter_host").rglob("*"))
    for package in packages.values():
        sources += sorted(package.glob("pubspec.yaml")) + sorted(package.glob("lib/**/*"))
    for path in sources:
        if path.is_file():
            digest.update(str(path).encode("utf-8"))
            digest.update(path.read_bytes())
    return pubspec, extensions, digest.hexdigest()


def prepare_ui_test_host() -> Path:
    """Build the Flutter host of the UI tests unless it is current; return its executable."""
    flutter = flutter_executable()
    pubspec, extensions, fingerprint = ui_test_host_inputs()
    if (
        UI_TEST_HOST_BINARY.is_file()
        and UI_TEST_HOST_MARKER.is_file()
        and UI_TEST_HOST_MARKER.read_text(encoding="ascii") == fingerprint
    ):
        return UI_TEST_HOST_BINARY

    progress("UI test host missing or stale; building it...")
    UI_TEST_HOST_MARKER.unlink(missing_ok=True)
    if UI_TEST_HOST.is_symlink():
        raise Exit("build/ui-test-host must not be a symlink.", code=1)
    if UI_TEST_HOST.exists() and not (UI_TEST_HOST / "linux").is_dir():
        raise Exit("Refusing to reuse an unrecognized build/ui-test-host directory.", code=1)
    env = {"PATH": f"{flutter.parent}{os.pathsep}{os.environ.get('PATH', '')}", "CI": "true"}
    if not UI_TEST_HOST.exists():
        execute(
            str(flutter),
            "create",
            "--platforms=linux",
            "--org",
            "com.pioneer",
            "--project-name",
            ui_test_host.PROJECT_NAME,
            str(UI_TEST_HOST),
            env=env,
        )
    shutil.rmtree(UI_TEST_HOST / "test", ignore_errors=True)
    shutil.rmtree(UI_TEST_HOST / "lib", ignore_errors=True)
    shutil.rmtree(UI_TEST_HOST / "integration_test", ignore_errors=True)
    shutil.copytree(ROOT / "ui_tests/flutter_host", UI_TEST_HOST, dirs_exist_ok=True)
    (UI_TEST_HOST / "pubspec.yaml").write_text(pubspec, encoding="utf-8")
    (UI_TEST_HOST / "lib/extensions.dart").write_text(extensions, encoding="utf-8")
    # The app's own resolution is the one known to build with this Flutter SDK.
    lock = ROOT / "build/flutter/pubspec.lock"
    if lock.is_file():
        shutil.copyfile(lock, UI_TEST_HOST / "pubspec.lock")
    execute(str(flutter), "pub", "get", cwd=UI_TEST_HOST, env=env, progress_label="Flutter pub get")
    execute(
        str(flutter),
        "build",
        "linux",
        f"--{UI_TEST_BUILD_MODE}",
        "-t",
        "integration_test/app_test.dart",
        cwd=UI_TEST_HOST,
        env=env | {"FLET_NO_IMPELLER": "1"},
        progress_label="UI test host build",
    )
    if not UI_TEST_HOST_BINARY.is_file():
        raise Exit("The UI test host build did not produce its executable.", code=1)
    UI_TEST_HOST_MARKER.write_text(fingerprint, encoding="ascii")
    return UI_TEST_HOST_BINARY


def run_app(
    *, web: bool = False, debug: bool = False, port: int = 8550, mobile: bool = False
) -> None:
    compile_translations()
    stage_release()
    args = [
        "flet",
        "run",
        str(ROOT / "src/main.py"),
        "--recursive",
        "--assets",
        str(ROOT / "assets"),
        "--ignore-dirs",
        ".flet,__pycache__",
    ]
    if web:
        args += ["--web", "--host", "127.0.0.1", "--port", str(port)]
    if debug:
        args += ["-v"]
    env = debug_env(debug) | {"APP_MOBILE_PREVIEW": "1" if mobile else "0"}
    if web:
        env["FLET_WEB_PATH"] = str(require_web_dev_client())
    if not web:
        require_desktop_client()
    if not web and platform.system() == "Linux":
        env["FLET_VIEW_PATH"] = str(prepare_linux_dev_client(ROOT / "build/linux"))
        env["FLET_APP_ID"] = LINUX_DEV_APP_ID
        # `flet run` reads pyproject.toml beside src/main.py, so it misses the
        # project's `[tool.flet.linux] impeller = false`; the client honours this.
        env["FLET_NO_IMPELLER"] = "1"
        # Select the branded, extension-enabled copy rather than cwd/build/linux.
        execute(*args, env=env, cwd=ROOT / "src")
    else:
        execute(*args, env=env)


@task
def setup(context: Context) -> None:
    """Synchronize the locked development environment."""
    execute("uv", "sync", "--locked")


@task
def verify_flet(context: Context) -> None:
    """Verify diagnostic APIs through the configured Flet MCP stdio server."""
    execute(sys.executable, "tools/verify_flet.py")


@task
def engine_notices(context: Context) -> None:
    """Regenerate the accounting engine's licence notices (needs Rust)."""
    print(f"Wrote {engine_build.write_notices()}.")


@task
def probe_beancount(context: Context) -> None:
    """Inspect both pure-Python parsers and official desktop engine on synthetic fixtures."""
    execute(sys.executable, "tools/probe_beancount.py")


@task
def beancount_diagnostics(context: Context) -> None:
    """Run the same bundled pure-Python experiment as the Android button."""
    execute(
        sys.executable, "-m", "app.beancount_diagnostics", env={"PYTHONPATH": str(ROOT / "src")}
    )


@task
def check_beancount_apk(context: Context) -> None:
    """Check APK parser resources and smoke-test its payload on Flet's host CPython."""
    execute(sys.executable, "-m", "tools.check_beancount_apk")


@task
def probe_beancount_android(context: Context) -> None:
    """Check official engine wheel availability without installing or building it."""
    execute(
        sys.executable,
        "-m",
        "pip",
        "install",
        "--dry-run",
        "--ignore-installed",
        "--only-binary=:all:",
        "--no-deps",
        "--platform",
        "android_24_arm64_v8a",
        "--python-version",
        "3.14",
        "--implementation",
        "cp",
        "--abi",
        "cp314",
        "--index-url",
        "https://pypi.org/simple",
        "--extra-index-url",
        "https://pypi.flet.dev",
        "beancount==3.2.3",
    )


@task
def app_icon(context: Context, source: str = "") -> None:
    """Import a circular PNG badge, or validate the current canonical icon."""
    if not source:
        validate_icon()
        return
    try:
        with Image.open(source) as original:
            if (
                original.format != "PNG"
                or original.width != original.height
                or original.width < 1024
            ):
                raise Exit("Source icon must be a square PNG of at least 1024 pixels.", code=1)
            image = original.convert("RGBA")
    except OSError as exc:
        raise Exit("Could not read the source icon PNG.", code=1) from exc
    red, green, blue, alpha = image.split()
    visible = ImageChops.lighter(ImageChops.lighter(red, green), blue).point([0] * 41 + [255] * 215)
    visible = ImageChops.multiply(visible, alpha).point([0] + [255] * 255)
    for point in (
        (0, 0),
        (image.width - 1, 0),
        (0, image.height - 1),
        (image.width - 1, image.height - 1),
    ):
        if visible.getpixel(point) == 0:
            ImageDraw.floodfill(visible, point, 128)
    # Remove only corner-connected matte; retain dark currency strokes and shadows.
    matte_alpha = visible.point([0 if value == 128 else 255 for value in range(256)])
    matte_alpha = matte_alpha.filter(ImageFilter.MinFilter(5))
    alpha = ImageChops.multiply(alpha, matte_alpha)
    bounds = alpha.getbbox()
    if bounds is None:
        raise Exit("Source icon contains no visible badge.", code=1)
    left, top, right, bottom = bounds
    # Inset the measured badge to exclude its black-matted edge before resampling.
    diameter = min(right - left, bottom - top) - 4
    if diameter <= 0:
        raise Exit("Source icon contains no usable circular badge.", code=1)
    x = (left + right - diameter) // 2
    y = (top + bottom - diameter) // 2
    image.putalpha(alpha)
    image = image.crop((x, y, x + diameter, y + diameter))
    circle = Image.new("L", (diameter * 3, diameter * 3))
    ImageDraw.Draw(circle).ellipse((0, 0, circle.width - 1, circle.height - 1), fill=255)
    image.putalpha(
        ImageChops.multiply(
            image.getchannel("A"),
            circle.resize(image.size, Image.Resampling.LANCZOS),
        )
    )
    image = image.resize((1024, 1024), Image.Resampling.LANCZOS)
    (ROOT / "assets").mkdir(parents=True, exist_ok=True)
    image.save(ROOT / "assets/icon.png")


@task(help={"mobile": "Start at phone width with mobile UI behavior on desktop."})
def run(context: Context, mobile: bool = False) -> None:
    """Desktop hot reload with INFO application logging."""
    run_app(mobile=mobile)


@task
def run_web(context: Context, port: int = 8550) -> None:
    """Dynamic web hot reload on localhost."""
    run_app(web=True, port=port)


@task
def screenshots_setup(context: Context) -> None:
    """Install Playwright's Chromium for documentation screenshots."""
    execute(sys.executable, "-m", "playwright", "install", "chromium")


@task
def version(context: Context) -> None:
    """Print the highest published stable GitHub release version (X.Y.Z)."""
    try:
        print(release_tools.published_release_version(ROOT))
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def screenshots(context: Context, release: str = "", next_release: bool = False) -> None:
    """Regenerate README/user-guide screenshots and version caption."""
    from tools.screenshots import capture_release, documentation_scenes

    if release and next_release:
        raise Exit("Use either --release or --next-release, not both.", code=1)
    try:
        version = (
            release_tools.published_release_version(ROOT, next_patch=True)
            if next_release
            else capture_release(release_identity()[0], release)
        )
        documentation_scenes(ROOT)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc
    client = require_web_dev_client()
    compile_translations()
    execute(
        sys.executable,
        "-m",
        "tools.screenshots",
        "--release",
        version,
        "--client",
        str(client),
        env={"PYTHONPATH": str(ROOT / "src")},
    )


@task(
    help={
        "target": "Empty or missing directory for the journal and preferences.",
        "profile": "tiny, realistic (about 3,800 transactions) or large (about 36,600).",
        "icons": "none, catalogue (bundled icons) or raster (96 px synthetic pictures).",
        "end": "Last journal date (YYYY-MM-DD); fix it for comparable runs.",
    }
)
def perf_journal(
    context: Context, target: str, profile: str = "realistic", icons: str = "none", end: str = ""
) -> None:
    """Write a synthetic journal for performance measurements."""
    execute(
        sys.executable,
        "-m",
        "tools.perf_journal",
        "--target",
        target,
        "--profile",
        profile,
        "--icons",
        icons,
        *(("--end", end) if end else ()),
        env={"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT)},
    )


@task
def debug(context: Context) -> None:
    """Desktop hot reload with DEBUG logging and verbose Flet CLI."""
    run_app(debug=True)


@task
def debug_web(context: Context, port: int = 8550) -> None:
    """Dynamic web with DEBUG diagnostics."""
    run_app(web=True, debug=True, port=port)


def debug_mobile(target: str, device: str, list_devices: bool) -> None:
    require_host(target)
    if not device and not list_devices:
        raise Exit("Specify --device=DEVICE_ID or use --list-devices first.", code=1)
    stage_assets(android=target == "android")
    args = ["flet", "debug", target, UNATTENDED, "-v", "--no-compile-app"]
    args += ["--device-id", device or "discover"]
    if list_devices:
        args += ["--show-devices"]
    marker = ROOT / "src/app/.debug-mode"
    try:
        marker.write_text("1\n", encoding="ascii")
        execute(*args, env=debug_env(True))
    finally:
        marker.unlink(missing_ok=True)


@task
def debug_android(context: Context, device: str = "", list_devices: bool = False) -> None:
    """Official Android debugging workflow; optional --device or --list-devices."""
    debug_mobile("android", device, list_devices)


@task
def debug_ios(context: Context, device: str = "", list_devices: bool = False) -> None:
    """Official iOS debugging workflow (macOS)."""
    debug_mobile("ios", device, list_devices)


@task
def logs_android(context: Context, device: str = "") -> None:
    """Stream only Flet Python logcat messages; uses PATH or Flet's Android SDK."""
    adb = find_adb()
    if adb is None:
        raise Exit(
            "adb is missing. Run uv run inv build-android once to let Flet install the "
            "Android SDK, or set ANDROID_HOME to an SDK with platform-tools.",
            code=1,
        )
    args = [adb] + (["-s", device] if device else [])
    execute(*args, "logcat", "-s", "flet.python")


@task
def doctor(context: Context) -> None:
    """Report host/tool availability and official Flet diagnostics."""
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    print(f"Host: {platform.system()} {platform.machine()}")
    print(f"adb: {find_adb() or 'not installed (optional)'}")
    execute("uv", "--version")
    execute("flet", "--version")
    execute("flet", "doctor")


def default_test_workers() -> str:
    return str(min(MAX_TEST_WORKERS, os.process_cpu_count() or 1))


@task(help={"workers": WORKERS_HELP})
def test(context: Context, workers: str = "") -> None:
    """Run all non-GUI regression tests, in parallel by default."""
    compile_translations()
    execute("pytest", "-n", workers or default_test_workers(), "--dist", "worksteal")


@task(help={"probes": "Also classify the issue #104 construct probes (Ledgermill experiment)."})
def check_compat(
    context: Context, strict: bool = False, rustfava_appimage: str = "", probes: bool = False
) -> None:
    """Compare synthetic Beancount behavior across installed engines."""
    args = [sys.executable, "-m", "tools.check_compat"]
    if strict:
        args.append("--strict")
    if probes:
        args.append("--probes")
    if rustfava_appimage:
        args += ["--rustfava-appimage", rustfava_appimage]
    execute(*args, env={"PYTHONPATH": str(ROOT / "src")})


@task(
    help={
        "count": "Generated journals to compare (about 25,000 a minute on 6 processes).",
        "seed": "Seed of the generated journals; use a new one for each run.",
        "workers": "Processes to use; 1 runs in the current one.",
        "replay": "SEED:INDEX[:hand] of one generated journal to print instead of running.",
    }
)
def engine_check(
    context: Context,
    count: int = 3000,
    seed: int = 134,
    workers: int = 4,
    replay: str = "",
) -> None:
    """Compare the shipped accounting engine with official Beancount on many journals."""
    execute(
        sys.executable,
        "-m",
        "tools.engine_check",
        "--count",
        str(count),
        "--seed",
        str(seed),
        "--workers",
        str(workers),
        *(("--replay", replay) if replay else ()),
        env={"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT)},
    )


LEDGERMILL_EXPERIMENT = ROOT / "experiments/ledgermill"


@task(
    help={
        "android": "Also build Android wheels: comma-separated ABIs, or 'all'.",
        "no_host": "Skip the host wheel and native benchmark.",
    }
)
def ledgermill_build(context: Context, android: str = "", no_host: bool = False) -> None:
    """Build the issue #104 Ledgermill experiment into build/ledgermill (needs Rust)."""
    args = [sys.executable, str(LEDGERMILL_EXPERIMENT / "tools/build.py")]
    if no_host:
        args.append("--no-host")
    if android:
        args += ["--android", *([] if android == "all" else android.split(","))]
    execute(*args)


@task(
    help={
        "arch": "Comma-separated Android ABIs for the probe APK.",
        "stage_only": "Stage the probe app without running flet build.",
        "profile": "Benchmark profile built into the APK: standard or quick.",
    }
)
def ledgermill_android_probe(
    context: Context, arch: str = "x86_64", stage_only: bool = False, profile: str = "standard"
) -> None:
    """Build the isolated issue #104 Android probe APK (synthetic journals only)."""
    execute(
        sys.executable,
        str(LEDGERMILL_EXPERIMENT / "tools/android_probe.py"),
        "--arch",
        arch,
        "--profile",
        profile,
        *(("--stage-only",) if stage_only else ()),
    )


@task(
    help={
        "serial": "adb serial when several devices are connected.",
        "apk": "APK to install instead of the one matching the device's ABI.",
        "timeout": "Minutes to wait for the benchmark to finish.",
        "allow_emulator": "Also measure an emulator (labelled as one, never as a phone).",
    }
)
def ledgermill_device_bench(
    context: Context,
    serial: str = "",
    apk: str = "",
    timeout: int = 240,
    allow_emulator: bool = False,
) -> None:
    """Run the issue #104 benchmark APK on a connected Android device and collect JSON."""
    execute(
        sys.executable,
        str(LEDGERMILL_EXPERIMENT / "tools/device_bench.py"),
        "--timeout",
        str(timeout),
        *(("--serial", serial) if serial else ()),
        *(("--apk", apk) if apk else ()),
        *(("--allow-emulator",) if allow_emulator else ()),
    )


@task(help={"workers": WORKERS_HELP})
def ledgermill_shadow(context: Context, workers: str = "") -> None:
    """Run the tests with every journal parse also checked by the Ledgermill codec."""
    compile_translations()
    log = ROOT / "build/ledgermill/shadow.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.unlink(missing_ok=True)
    log.with_suffix(".paths").unlink(missing_ok=True)
    execute(
        "pytest",
        "-p",
        "experiments.ledgermill.tools.shadow_plugin",
        "-n",
        workers or default_test_workers(),
        env={"LEDGERMILL_SHADOW_LOG": str(log)},
    )


@task(
    help={
        "journals": "Comma-separated journal paths (perf-journal output).",
        "runs": "Fresh-process runs per engine and journal.",
        "engines": "Comma-separated subset; empty for every installed engine.",
    }
)
def engine_bench(context: Context, journals: str, runs: int = 5, engines: str = "") -> None:
    """Time and cross-check Beancount engines on synthetic journals (issue #104)."""
    execute(
        sys.executable,
        str(LEDGERMILL_EXPERIMENT / "tools/engine_bench.py"),
        "--runs",
        str(runs),
        *(("--engines", engines) if engines else ()),
        *journals.split(","),
        env={"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT)},
    )


@task(
    help={
        "journals": "Comma-separated perf-journal names under build/ledgermill/journals.",
        "profile": "standard (5 processes per configuration) or quick.",
        "kind": "Label stored in the result (desktop, emulator, ...).",
        "only": "Comma-separated modes to run: load, edit.",
    }
)
def conversion_bench(
    context: Context,
    journals: str = "tiny,realistic,large",
    profile: str = "standard",
    kind: str = "desktop",
    only: str = "",
) -> None:
    """Compare the current engine, Ledgermill and the Rust-rows codec, one process per run."""
    execute(
        sys.executable,
        str(LEDGERMILL_EXPERIMENT / "tools/conversion_bench.py"),
        "--journals",
        journals,
        "--profile",
        profile,
        "--kind",
        kind,
        *(("--only", only) if only else ()),
        env={"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT)},
    )


@task(
    help={
        "count": "Inputs to generate.",
        "seed": "Seed text; input N is rebuilt from seed:N alone.",
        "semantic": "Also compare every accepted input with official Beancount.",
        "workers": "Parallel worker processes (default: CPUs minus one).",
        "replay": "SEED:INDEX: print that input.",
        "reduce": "SEED:INDEX: shrink that input to a minimal one with the same outcome.",
    }
)
def ledgermill_fuzz(
    context: Context,
    count: int = 100000,
    seed: str = "104",
    semantic: bool = False,
    workers: int = 0,
    replay: str = "",
    reduce: str = "",
) -> None:
    """Fuzz the Ledgermill binding and codecs (issue #104, robustness and semantic checks)."""
    execute(
        sys.executable,
        str(LEDGERMILL_EXPERIMENT / "tools/fuzz.py"),
        "--count",
        str(count),
        "--seed",
        seed,
        *(("--semantic",) if semantic else ()),
        *(("--workers", str(workers)) if workers else ()),
        *(("--replay", replay) if replay else ()),
        *(("--reduce", reduce) if reduce else ()),
        env={"PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT)},
    )


def compile_translations() -> None:
    execute(sys.executable, "tools/locales.py", "compile")


@task
def translations_validate(context: Context) -> None:
    """Validate gettext keys, placeholders, plural forms and the POT template."""
    execute(sys.executable, "tools/locales.py", "validate")


@task
def translations_compile(context: Context) -> None:
    """Compile PO catalogs for source runs and packaged applications."""
    compile_translations()


@task
def translations_template(context: Context) -> None:
    """Refresh messages.pot from the English base PO catalog."""
    execute(sys.executable, "tools/locales.py", "template")


@task
def translations_init(context: Context, language: str) -> None:
    """Create a new language PO catalog from messages.pot."""
    execute(sys.executable, "tools/locales.py", "init", language)


@task
def lint(context: Context) -> None:
    """Run Ruff lint checks."""
    execute("ruff", "check", ".")


@task(name="format")
def format_code(context: Context) -> None:
    """Format Python sources with Ruff."""
    execute("ruff", "format", ".")


@task
def format_check(context: Context) -> None:
    """Check Ruff formatting without modifying files."""
    execute("ruff", "format", "--check", ".")


@task
def typecheck(context: Context, platform: str = "") -> None:
    """Run Pyright for the host, one platform, or --platform=All (Windows, Linux, Darwin)."""
    if platform and platform not in {"Windows", "Linux", "Darwin", "All"}:
        raise Exit("Pyright platform must be Windows, Linux, Darwin, or All.", code=1)
    if platform == "All":
        for each in ("Linux", "Windows", "Darwin"):
            execute("pyright", "--pythonplatform", each)
    else:
        execute("pyright", *(["--pythonplatform", platform] if platform else []))


@task
def test_popup_keyboard(context: Context, flutter: str = "flutter") -> None:
    """Run real Flutter popup/dropdown keyboard regressions (requires Flutter SDK)."""
    directory = ROOT / "extensions/popup-keyboard/src/flutter/popup_keyboard"
    execute(flutter, "pub", "get", cwd=directory)
    execute(flutter, "analyze", cwd=directory)
    execute(flutter, "test", "--no-pub", cwd=directory)


def ui_test_env(binary: Path) -> dict[str, str]:
    """Settings that run the Flutter host without a window, on software rendering."""
    return {
        "FLET_TEST_DEVICE_MODE": "0",
        "FLET_TEST_FLUTTER_APP_DIR": str(UI_TEST_HOST),
        "FLET_TEST_APP_BINARY": str(binary),
        "FLET_TEST_DISABLE_FVM": "1",
        "FLET_NO_IMPELLER": "1",
        "LIBGL_ALWAYS_SOFTWARE": "true",
        "GALLIUM_DRIVER": "llvmpipe",
        "GDK_BACKEND": "x11",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def ui_test_command(*, keyword: str, report: Path) -> list[str]:
    command = [
        "xvfb-run",
        "-a",
        "-s",
        "-screen 0 1600x1200x24",
        sys.executable,
        "-m",
        "pytest",
        "ui_tests",
        "-p",
        "no:xdist",
        "-p",
        "no:cacheprovider",
        f"--timeout={UI_TEST_TIMEOUT_SECONDS}",
        f"--junitxml={report}",
    ]
    return command + (["-k", keyword] if keyword else [])


def ui_test_summary(report: Path) -> tuple[int, int, list[str]]:
    """Passed and failed counts and the failing test ids of one JUnit report."""
    import xml.etree.ElementTree as ElementTree

    try:
        suites = ElementTree.parse(report).getroot().iter("testcase")
    except (OSError, ElementTree.ParseError):
        return 0, 0, []
    passed = 0
    failed: list[str] = []
    for case in suites:
        if case.find("skipped") is not None:
            continue
        if case.find("failure") is not None or case.find("error") is not None:
            failed.append(f"{case.get('classname', '')}::{case.get('name', '')}")
        else:
            passed += 1
    return passed, len(failed), failed


def run_ui_tests(
    runs: int,
    prepare: Callable[[int, Path], tuple[list[str], dict[str, str]]],
    *,
    unset_env: tuple[str, ...] = (),
    cannot_continue: Callable[[], str] = lambda: "",
) -> None:
    """Run UI tests `runs` times, report each run and fail if any run failed.

    `prepare` gets the run number and the JUnit report path and returns the command
    and its environment. `cannot_continue` is asked after each run; a reason it gives
    ends the runs.
    """
    results: list[tuple[int, float, int, int, list[str], int]] = []
    stopped = ""
    with tempfile.TemporaryDirectory(prefix="textmoney-ui-") as scratch:
        for number in range(1, runs + 1):
            report = Path(scratch) / f"run-{number}.xml"
            command, env = prepare(number, report)
            started = time.monotonic()
            code = 0
            try:
                execute(*command, env=env, unset_env=unset_env)
            except Exit as failure:
                code = failure.code or 1
            elapsed = time.monotonic() - started
            passed, failed, names = ui_test_summary(report)
            results.append((number, elapsed, passed, failed, names, code))
            if runs > 1:
                progress(
                    f"run {number}/{runs}: {format_elapsed(elapsed)}, "
                    f"{passed} passed, {failed} failed"
                    + (f" ({', '.join(names)})" if names else "")
                )
            if stopped := cannot_continue():
                break
    if runs > 1:
        total = sum(item[1] for item in results)
        bad = [item for item in results if item[3] or item[5]]
        done = len(results)
        progress(
            f"{done if done == runs else f'{done} of {runs}'} runs in {format_elapsed(total)} "
            f"(average {format_elapsed(total / done)}); {len(bad)} with failures."
        )
    if stopped:
        raise Exit(stopped, code=1)
    if any(item[3] or item[5] for item in results):
        raise Exit("UI tests failed.", code=1)


@task(
    help={
        "runs": "Run the UI tests this many times and report each run.",
        "keyword": "Only tests matching this pytest -k expression.",
    }
)
def test_ui(context: Context, runs: int = 1, keyword: str = "") -> None:
    """Drive the real app in a hidden window (Linux only; not part of check)."""
    if runs < 1:
        raise Exit("--runs must be at least 1.", code=1)
    if platform.system() != "Linux":
        raise Exit(f"test-ui runs on Linux only; this host is {platform.system()}.", code=1)
    if shutil.which("xvfb-run") is None:
        raise Exit("xvfb-run not found. Install the xvfb package.", code=1)
    compile_translations()
    require_desktop_client()
    binary = prepare_ui_test_host()
    env = ui_test_env(binary)
    run_ui_tests(
        runs,
        lambda number, report: (ui_test_command(keyword=keyword, report=report), env),
        unset_env=("WAYLAND_DISPLAY",),
    )


def android_test_command(*, keyword: str, report: Path) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        ANDROID_UI_TESTS,
        "-p",
        "no:xdist",
        "-p",
        "no:cacheprovider",
        f"--timeout={ANDROID_UI_TEST_TIMEOUT_SECONDS}",
        "--durations=0",
        f"--junitxml={report}",
    ]
    return command + (["-k", keyword] if keyword else [])


def android_apk_report(record: android_emulator.ApkRecord, apk: Path) -> None:
    changes = "with" if record.uncommitted else "without"
    progress(f"APK {apk.name}: commit {record.commit[:12]}, {changes} uncommitted changes.")
    head = android_emulator.source_state(ROOT)[0]
    if record.commit != head:
        progress(
            f"Warning: the APK was built from another commit than HEAD ({head[:12]}).", stderr=True
        )


@task(
    help={
        "apk": "Dev APK to test instead of the one of the current version in build/apk.",
        "keyword": "Only tests matching this pytest -k expression.",
        "runs": "Run the tests this many times and report each run.",
        "serial": "Use this running emulator (emulator-NNNN) and leave it running.",
    }
)
def test_ui_android(
    context: Context, apk: str = "", keyword: str = "", runs: int = 1, serial: str = ""
) -> None:
    """Drive the Dev APK on an Android emulator (Linux only; not part of check)."""
    if runs < 1:
        raise Exit("--runs must be at least 1.", code=1)
    if platform.system() != "Linux":
        raise Exit(f"test-ui-android runs on Linux only; this host is {platform.system()}.", code=1)
    version, _ = release_identity()
    path = Path(apk).expanduser() if apk else ROOT / f"build/apk/textmoney-dev-{version}.apk"
    try:
        if serial:
            android_emulator.require_emulator_serial(serial)
        record = android_emulator.read_apk_record(path)
        sdk = android_emulator.require_sdk(AndroidSDK.android_home_dir(), start=not serial)
        identity = android_emulator.apk_identity(
            capture_command(android_build_tool("aapt"), "dump", "badging", str(path))
        )
        if not serial:
            android_emulator.require_memory()
        compile_translations()
        android_apk_report(record, path)
        if serial:
            emulator = android_emulator.named_emulator(sdk, serial)
        else:
            if android_emulator.ensure_avd(sdk):
                progress(f"Created the {android_emulator.AVD_NAME} emulator.")
            progress("Starting the emulator without a window...")
            emulator = android_emulator.running_emulator(sdk, ANDROID_UI_OUTPUT / "emulator.log")
        with emulator as adb:
            progress(f"{adb.serial} is ready; installing the app...")
            android_emulator.install(adb, path, identity)

            def prepare(number: int, report: Path) -> tuple[list[str], dict[str, str]]:
                artifacts = ANDROID_UI_OUTPUT / (f"run-{number}" if runs > 1 else "")
                env = {
                    "TEXTMONEY_UI_ANDROID_SERIAL": adb.serial,
                    "TEXTMONEY_UI_ANDROID_ADB": adb.executable,
                    "TEXTMONEY_UI_ANDROID_ARTIFACTS": str(artifacts),
                    "PYTHONDONTWRITEBYTECODE": "1",
                }
                return android_test_command(keyword=keyword, report=report), env

            def lost_emulator() -> str:
                if android_emulator.is_responding(adb):
                    return ""
                log = ANDROID_UI_OUTPUT / "emulator.log"
                return f"The emulator {adb.serial} stopped answering during the tests; see {log}."

            try:
                run_ui_tests(runs, prepare, cannot_continue=lost_emulator)
            finally:
                android_apk_report(record, path)
    except android_emulator.EmulatorError as exc:
        raise Exit(str(exc), code=1) from exc


@task(help={"workers": WORKERS_HELP})
def check(context: Context, workers: str = "") -> None:
    """Run format-check, lint, typecheck (all platforms), test in order; stop on failure."""
    translations_validate(context)
    compile_translations()
    for operation in (format_check, lint):
        operation(context)
    # CI type-checks on Windows and macOS too; POSIX-only calls must not slip past the release.
    typecheck(context, platform="All")
    test(context, workers=workers)


RELEASE_NOTES_HELP = {
    "auto_notes": "Draft the notes with the configured agent, then ask before publishing.",
    "notes": "Use this Markdown file as the release notes.",
    "no_notes": "Publish with GitHub's default body instead of release notes.",
    "yes": "With --auto-notes, publish without asking to approve the drafted notes.",
}


def notes_mode(auto_notes: bool, notes: str, no_notes: bool, yes: bool) -> str:
    """Return the release-notes mode named by the flags, rejecting contradictions."""
    if auto_notes + bool(notes) + no_notes > 1:
        raise Exit("Choose only one of --auto-notes, --notes and --no-notes.", code=1)
    if yes and not auto_notes:
        raise Exit("--yes only applies to --auto-notes.", code=1)
    if auto_notes:
        return "auto"
    if notes:
        return "path"
    return "none" if no_notes else "default"


@task(help=RELEASE_NOTES_HELP)
def release(
    context: Context,
    version: str = "",
    resume: bool = False,
    with_screenshots: bool = False,
    prerelease: str = "",
    platforms: str = "",
    auto_notes: bool = False,
    notes: str = "",
    no_notes: bool = False,
    yes: bool = False,
) -> None:
    """Release all platforms, or a temporary subset, at the next patch or a chosen version."""
    mode = notes_mode(auto_notes, notes, no_notes, yes)
    try:
        if prerelease:
            version = release_tools.staged_release_version(
                ROOT, prerelease, base=version, resume=resume
            )
        selected = release_tools.selected_platforms(platforms or None)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc

    def capture(selected_version: str) -> tuple[str, ...]:
        from tools.screenshots import documentation_scenes

        scenes = documentation_scenes(ROOT)
        build_web_client(context)
        screenshots(context, release=selected_version)
        return tuple(f"docs/screenshots/{scene.filename}" for scene in scenes) + (
            "docs/user-guide.md",
        )

    def prepare(
        repo: str, selected_version: str, releases: list[release_tools.ReleaseSummary], resume: bool
    ) -> Path | None:
        return release_notes.prepare_notes(
            ROOT,
            repo,
            selected_version,
            releases,
            mode=mode,
            path=Path(notes).expanduser().resolve() if notes else None,
            assume_yes=yes,
            interactive=sys.stdin.isatty(),
            check_head=not resume,
        )

    try:
        release_tools.start_release(
            ROOT,
            version,
            resume=resume,
            check=lambda: check(context),
            previous_build=lambda tag: previous_release_build_number(tag, platforms=selected),
            capture_screenshots=capture if with_screenshots else None,
            platforms=selected,
            notes=prepare,
        )
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task(
    name="release-notes",
    help={
        "version": "Release version, or the base of a prerelease. Default: the next release.",
        "prerelease": "Describe the next alpha, beta or rc of the version.",
        "context_only": "Only write the context file; do not run the agent.",
    },
)
def release_notes_task(
    context: Context, version: str = "", prerelease: str = "", context_only: bool = False
) -> None:
    """Prepare the release-notes context, and draft the notes with the configured agent."""
    try:
        root_release = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        repo = release_tools.repository(ROOT)
        release_tools.run(ROOT, "git", "fetch", "origin", "main", "--tags")
        releases = release_tools.release_summaries(ROOT, repo)
        if prerelease:
            version = release_tools.staged_release_version(ROOT, prerelease, base=version)
        elif not version:
            version = release_tools.automatic_release_version(
                root_release["project"]["version"], releases
            )
        else:
            release_tools.version_numbers(version)
        path = release_notes.gather_context(ROOT, repo, version, releases)
        print(f"Context for v{version}: {path}")
        if not context_only:
            print(f"Notes for v{version}: {release_notes.draft_notes(ROOT, version, path)}")
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def validate_release(context: Context, tag: str, sha: str = "", platforms: str = "") -> None:
    """Validate an exact candidate or legacy tag checkout; emit metadata for CI."""
    try:
        release_tools.version_numbers(tag.removeprefix("v"))
        selected = release_tools.selected_platforms(platforms or None)
        validate_android_release_version(tag, platforms=selected)
        if sha:
            release_tools.validate_candidate(ROOT, sha)
        else:
            sha = capture_command("git", "rev-parse", "HEAD").strip()
            tagged = capture_command("git", "rev-parse", f"refs/tags/{tag}^{{commit}}").strip()
            if sha != tagged:
                raise Exit("The checkout must match the exact release tag commit.", code=1)
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"tag={tag}\nversion={tag[1:]}\nsha={sha}\n")
                stream.write(f"platforms={','.join(selected)}\n")
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def publish_release(
    context: Context,
    tag: str,
    directory: str = "dist/release",
    sha: str = "",
    platforms: str = "",
) -> None:
    """Tag and publish the selected platform artifacts after verifying their digests."""
    validate_release(context, tag, sha, platforms)
    try:
        release_tools.publish_release(
            ROOT, ROOT / directory, tag, release_tools.selected_platforms(platforms or None)
        )
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def clean(context: Context) -> None:
    """Remove generated output and caches, never the uv environment or source assets."""
    (ROOT / "src/app/.debug-mode").unlink(missing_ok=True)
    (ROOT / "src/app/.release.json").unlink(missing_ok=True)
    for relative in ("build", "dist", "src/assets", ".pytest_cache", ".ruff_cache", ".pyright"):
        path = ROOT / relative
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    for base in (ROOT / "src", ROOT / "tests"):
        for path in base.rglob("__pycache__"):
            shutil.rmtree(path)
    shutil.rmtree(ROOT / "__pycache__", ignore_errors=True)


@task
def build_local(context: Context) -> None:
    """Build the native desktop target for this host."""
    target = next((name for name, host in HOSTS.items() if host == platform.system()), None)
    if target is None:
        raise Exit(f"Unsupported host: {platform.system()}", code=1)
    build_target(target)


def normalize_prefix(prefix: str) -> str:
    prefix = prefix.strip("/")
    if prefix and (
        not re.fullmatch(r"[A-Za-z0-9_./-]+", prefix)
        or any(part in {"", ".", ".."} for part in prefix.split("/"))
    ):
        raise Exit("Web base URL must be a relative path without dot or empty segments.", code=1)
    return prefix


@task
def build_web(context: Context, base_url: str = "/") -> None:
    """Build static web; --base-url=/prefix/ supports subdirectory hosting."""
    prefix = normalize_prefix(base_url)
    build_target("web", "--base-url", f"/{prefix}/" if prefix else "/")


@task
def serve_web(context: Context, port: int = 8000) -> None:
    """Serve build/web with the official Flet static server."""
    if not (ROOT / "build/web/index.html").is_file():
        raise Exit("No static build. Run uv run inv build-web first.", code=1)
    execute("flet", "serve", "build/web", "--port", str(port))


@task
def build_android(context: Context) -> None:
    """Build Android APK on Linux, Windows, or macOS."""
    build_target("apk")


def apk_source() -> android_emulator.ApkRecord:
    """What a Dev APK built now is made from, for the record beside it."""
    try:
        commit, uncommitted = android_emulator.source_state(ROOT)
    except android_emulator.EmulatorError as exc:
        raise Exit(str(exc), code=1) from exc
    return android_emulator.ApkRecord(commit, uncommitted)


@task(help={"upload_telegram": "Upload the completed APK to Telegram Saved Messages."})
def build_android_dev(context: Context, upload_telegram: bool = False) -> None:
    """Build a standalone TextMoney Dev APK; optionally upload it to Telegram."""
    # Read before the build, so edits made while it runs are not attributed to it.
    record = apk_source()
    build_target("apk", "--bundle-id", android_emulator.PACKAGE, "--product", "TextMoney Dev")
    version, _ = release_identity()
    output = ROOT / "build/apk"
    apk = output / f"textmoney-dev-{version}.apk"
    progress(f"Preparing development APK {apk.name}...")
    android_emulator.record_path(apk).unlink(missing_ok=True)
    (output / f"textmoney-{version}.apk").replace(apk)
    android_emulator.write_apk_record(apk, record)
    progress(f"Built {apk}.")
    if upload_telegram:
        upload_telegram_file(apk)


def telegram_credentials(session_dir: Path) -> tuple[int, str]:
    api_id_text = os.environ.get("TELEGRAM_API_ID", "")
    api_hash = os.environ.get("TELEGRAM_API_HASH", "")
    provided = bool(api_id_text or api_hash)
    credentials_file = session_dir / "credentials.json"
    if provided and not (api_id_text and api_hash):
        raise Exit("Set both TELEGRAM_API_ID and TELEGRAM_API_HASH, or neither.", code=1)
    if not provided:
        try:
            credentials = json.loads(credentials_file.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise Exit(
                "Set TELEGRAM_API_ID and TELEGRAM_API_HASH to upload to Saved Messages.",
                code=1,
            ) from exc
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise Exit("Cannot read saved Telegram credentials.", code=1) from exc
        if not isinstance(credentials, dict):
            raise Exit("Saved Telegram credentials are invalid.", code=1)
        api_id_text = credentials.get("api_id")
        api_hash = credentials.get("api_hash")
        if not isinstance(api_id_text, str) or not isinstance(api_hash, str) or not api_hash:
            raise Exit("Saved Telegram credentials are invalid.", code=1)
    try:
        api_id = int(api_id_text)
    except ValueError as exc:
        raise Exit("TELEGRAM_API_ID must be an integer.", code=1) from exc
    if api_id <= 0:
        raise Exit("TELEGRAM_API_ID must be a positive integer.", code=1)
    if provided:
        temporary: Path | None = None
        try:
            session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            session_dir.chmod(0o700)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=session_dir, prefix=".credentials-", delete=False
            ) as file:
                temporary = Path(file.name)
                json.dump({"api_id": api_id_text, "api_hash": api_hash}, file)
            os.replace(temporary, credentials_file)
        except OSError as exc:
            raise Exit("Cannot save Telegram credentials.", code=1) from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return api_id, api_hash


def upload_telegram_file(apk: Path) -> None:
    if not apk.is_file():
        raise Exit(f"APK not found: {apk}", code=1)
    session_dir = Path.home() / ".local/share/textmoney/telegram"
    api_id, api_hash = telegram_credentials(session_dir)
    try:
        from telethon import TelegramClient
        from telethon.errors import RPCError
    except ImportError as exc:
        raise Exit(
            "Telethon is unavailable; run uv sync to install development dependencies.", code=1
        ) from exc

    session_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    session_dir.chmod(0o700)
    session = session_dir / "session"

    client = TelegramClient(str(session), api_id, api_hash)
    last_progress = -5

    def report_progress(current: int, total: int) -> None:
        nonlocal last_progress
        percent = int(current * 100 / total) if total else 100
        if percent >= last_progress + 5 or percent == 100:
            print(
                f"Telegram upload: {current / 1024**2:.1f}/{total / 1024**2:.1f} MiB ({percent}%)",
                flush=True,
            )
            last_progress = percent

    try:
        client.start()
        print(
            f"Uploading {apk.name} ({apk.stat().st_size / 1024**2:.1f} MiB) "
            "to Telegram Saved Messages.",
            flush=True,
        )
        client.loop.run_until_complete(
            client.send_file("me", str(apk), progress_callback=report_progress)
        )
        uploaded_at = datetime.now().astimezone().isoformat(timespec="seconds")
    except RPCError as exc:
        raise Exit("Telegram rejected the APK upload; check Telegram API access.", code=1) from exc
    except OSError as exc:
        raise Exit("Telegram upload failed due to a local file or network error.", code=1) from exc
    finally:
        client.disconnect()
    session_file = session.with_suffix(".session")
    if session_file.exists():
        session_file.chmod(0o600)
    print(f"Uploaded {apk.name} to Telegram Saved Messages at {uploaded_at}.")


@task
def upload_telegram(context: Context, apk: str = "") -> None:
    """Upload a built dev APK, or the specified APK, to Telegram Saved Messages."""
    version, _ = release_identity()
    apk_path = (
        Path(apk).expanduser() if apk else ROOT / "build/apk" / f"textmoney-dev-{version}.apk"
    )
    upload_telegram_file(apk_path)


@task
def validate_android_release(context: Context, tag: str = "") -> None:
    """Check release tag and version code against the latest stable release."""
    release_tag = tag or os.environ.get("GITHUB_REF_NAME", "")
    if not release_tag:
        raise Exit("Supply the release tag with --tag or set GITHUB_REF_NAME.", code=1)
    validate_android_release_version(release_tag)


def build_android_abi(abi: str, env: dict[str, str]) -> None:
    # Shared CI runners are occasionally rate-limited by Maven repositories (HTTP 429).
    for attempt in range(1, ANDROID_BUILD_ATTEMPTS + 1):
        try:
            build_target(
                "apk",
                "--arch",
                abi,
                signing=True,
                env=env,
                retry_transient_network_errors=True,
            )
            return
        except RetryableCommandFailure as exc:
            if attempt == ANDROID_BUILD_ATTEMPTS:
                raise
            delay = ANDROID_BUILD_RETRY_SECONDS * attempt
            progress(
                f"Android {abi} build failed (attempt {attempt} of {ANDROID_BUILD_ATTEMPTS}): "
                f"{exc}. "
                f"Retrying in {delay}s...",
                stderr=True,
            )
            time.sleep(delay)


@task
def build_android_release(context: Context, tag: str = "") -> None:
    """Build and verify standalone production APKs, one per architecture of the release."""
    release_tag = tag or os.environ.get("GITHUB_REF_NAME", "")
    if not release_tag:
        raise Exit("Supply the release tag with --tag or set GITHUB_REF_NAME.", code=1)
    validate_android_release_version(release_tag)
    signing_env = validate_android_signing_environment()
    version, _ = release_identity()
    output = ROOT / "dist/android"
    output.mkdir(parents=True, exist_ok=True)
    for abi, name in zip(
        release_tools.android_abis(version),
        release_tools.android_apk_names(version),
        strict=True,
    ):
        # Single-ABI builds retain the project version code, unlike --split-per-abi.
        build_android_abi(abi, signing_env)
        apk = output / name
        (ROOT / "build/apk" / f"textmoney-{version}.apk").replace(apk)
        verify_android_release_apk(apk, abi)


@task
def build_android_aab(context: Context) -> None:
    """Build Android App Bundle on Linux, Windows, or macOS."""
    build_target("aab")


@task
def build_ios(context: Context) -> None:
    """Build an iOS IPA on macOS; signing must be configured locally."""
    build_target("ipa")


@task
def build_ios_simulator(context: Context) -> None:
    """Build an unsigned iOS Simulator app on macOS."""
    build_target("ios-simulator")


@task
def build_windows(context: Context) -> None:
    """Build Windows desktop on Windows."""
    build_target("windows")


@task
def build_windows_installer(context: Context) -> None:
    """Build a Windows x64 per-user EXE installer using Inno Setup 6."""
    require_host("windows")
    build_target("windows")
    try:
        artifact = windows_installer.build_installer(ROOT)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc
    print(f"Built {artifact} ({artifact.stat().st_size} bytes).")


@task
def smoke_windows_installer(context: Context) -> None:
    """Test install/reinstall/startup/uninstall on a disposable Windows CI runner."""
    require_host("windows")
    try:
        windows_installer.smoke_installer(ROOT)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def build_linux(context: Context) -> None:
    """Build the portable Linux x86_64 AppImage."""
    build_linux_appimage(context)


@task
def build_linux_appimage(context: Context) -> None:
    """Build a portable Linux x86_64 AppImage."""
    require_host("linux")
    build_target("linux")
    version, _ = release_identity()
    try:
        artifact = linux_appimage.build_appimage(
            build_dir=ROOT / "build/linux",
            project_root=ROOT,
            version=version,
        )
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc
    print(f"Built Linux AppImage: {artifact}")


@task
def validate_linux_appimage(context: Context) -> None:
    """Extract and structurally validate the versioned Linux AppImage."""
    version, _ = release_identity()
    artifact = ROOT / "dist/linux" / f"TextMoney-{version}-x86_64.AppImage"
    try:
        linux_appimage.validate_appimage(artifact, version=version, project_root=ROOT)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def smoke_linux_appimage(context: Context, timeout: int = 20) -> None:
    """Launch the Linux AppImage under Xvfb and verify startup and its window class."""
    version, _ = release_identity()
    artifact = ROOT / "dist/linux" / f"TextMoney-{version}-x86_64.AppImage"
    try:
        app_dir = linux_appimage.validate_appimage(artifact, version=version, project_root=ROOT)
        linux_appimage.smoke_test_appimage(artifact, app_dir, timeout_seconds=timeout)
    except RuntimeError as exc:
        raise Exit(str(exc), code=1) from exc


@task
def build_macos(context: Context) -> None:
    """Build macOS desktop on macOS."""
    build_target("macos")


@task
def icon_placeholder(context: Context) -> None:
    """Create the neutral template icon only if no canonical icon exists."""
    path = ROOT / "assets/icon.png"
    if path.exists():
        raise Exit("assets/icon.png already exists; refusing to overwrite branding.", code=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 1023, 1023), outline="#525252", width=64)
    draw.line((0, 0, 1023, 1023), fill="#a3a3a3", width=100)
    draw.line((1023, 0, 0, 1023), fill="#a3a3a3", width=100)
    image.save(path, format="PNG")


@task
def icon_check(context: Context) -> None:
    """Validate canonical icon format and dimensions."""
    validate_icon()
