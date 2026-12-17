"""Build and inspect the relocatable Linux AppImage from Flet's bundled output."""

import contextlib
import hashlib
import os
import platform
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

LINUXDEPLOY_URL = (
    "https://github.com/linuxdeploy/linuxdeploy/releases/download/"
    "1-alpha-20251107-1/linuxdeploy-x86_64.AppImage"
)
LINUXDEPLOY_SHA256 = "c20cd71e3a4e3b80c3483cef793cda3f4e990aca14014d23c544ca3ce1270b4d"
APPIMAGETOOL_URL = (
    "https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
)
APPIMAGETOOL_SHA256 = "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
GTK_PLUGIN_URL = (
    "https://raw.githubusercontent.com/linuxdeploy/linuxdeploy-plugin-gtk/"
    "7a3fbc31a9e5075073ff8790f26effbac5f84453/linuxdeploy-plugin-gtk.sh"
)
GTK_PLUGIN_SHA256 = "b0f4cbc684a0103a9651f0955b635eaea0096b3a66c0f5a2c2aa337960375171"
GTK_THEME_SETUP = Path(__file__).with_name("appimage_gtk_theme.sh")
RUNNER_NAME = "textmoney"
# linuxdeploy's GTK hook keeps the AppImage on GDK's X11 backend, also under
# Wayland sessions (XWayland), so its windows carry an X11 WM_CLASS.
FORCED_X11_BACKEND = "export GDK_BACKEND=x11"
# g_application_id_is_valid(): two or more dot-separated elements of ASCII
# letters, digits, `_` and `-`, none starting with a digit.
_APPLICATION_ID = re.compile(r"[A-Za-z_-][A-Za-z0-9_-]*(?:\.[A-Za-z_-][A-Za-z0-9_-]*)+")
_WM_CLASS = re.compile(r'^WM_CLASS\(STRING\) = "([^"]*)", "([^"]*)"$', re.MULTILINE)


def application_id(bundle_dir: Path) -> str:
    """Return the GTK application ID compiled into Flet's Linux runner.

    Flet names the bundle's desktop entry after the runner's APPLICATION_ID,
    which the runner also gives GApplication and g_set_prgname().
    """
    entries = sorted((bundle_dir / "share/applications").glob("*.desktop"))
    if len(entries) != 1:
        raise RuntimeError(
            f"Expected one Flet desktop entry naming the application ID in {bundle_dir}."
        )
    app_id = entries[0].stem
    if len(app_id) > 255 or not _APPLICATION_ID.fullmatch(app_id):
        raise RuntimeError(f"Flet Linux bundle names an invalid application ID: {app_id!r}")
    runner = bundle_dir / RUNNER_NAME
    if not runner.is_file() or app_id.encode("ascii") + b"\0" not in runner.read_bytes():
        raise RuntimeError(f"Flet Linux runner does not use the application ID {app_id!r}.")
    return app_id


def x11_window_class(app_id: str) -> str:
    """Return the WM_CLASS class GTK 3 gives the runner's X11 windows.

    The instance part is the program name, which the runner sets to the
    application ID; gdk_get_program_class() is that name with its first
    character in ASCII upper case. Desktops match StartupWMClass against it.
    """
    return app_id[:1].upper() + app_id[1:]


def desktop_entry(path: Path) -> dict[str, str]:
    """Return the keys of a desktop file's [Desktop Entry] group."""
    values: dict[str, str] = {}
    group = None
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            group = line[1:-1]
        elif group == "Desktop Entry" and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def _patch_gtk_hook(app_dir: Path) -> None:
    hook = app_dir / "apprun-hooks/linuxdeploy-plugin-gtk.sh"
    if hook.is_symlink() or not hook.is_file():
        raise RuntimeError("linuxdeploy GTK hook is missing or is a symlink.")
    source = hook.read_text(encoding="utf-8")
    start = '\nCOLOR_SCHEME="'
    end = FORCED_X11_BACKEND
    data_dirs = (
        'export XDG_DATA_DIRS="$APPDIR/usr/share:/usr/share:$XDG_DATA_DIRS" '
        "# g_get_system_data_dirs() from GLib\n"
    )
    expected = (
        'APPIMAGE_GTK_THEME="${APPIMAGE_GTK_THEME:-"Adwaita:$GTK_THEME_VARIANT"}"',
        'export GTK_DATA_PREFIX="$APPDIR"',
        'export GTK_THEME="$APPIMAGE_GTK_THEME" # Custom themes are broken',
    )
    if (
        source.count(start) != 1
        or source.count(end) != 1
        or source.count(data_dirs) != 1
        or source.index(start) >= source.index(end)
        or any(source.count(line) != 1 for line in expected)
    ):
        raise RuntimeError("linuxdeploy GTK theme hook changed; review the pinned plugin patch.")
    setup = GTK_THEME_SETUP.read_text(encoding="utf-8")
    source = source[: source.index(start)] + setup + "\n" + source[source.index(end) :]
    hook.write_text(source.replace(data_dirs, ""), encoding="utf-8")


def _validate_gtk_hook(app_dir: Path) -> None:
    hook = app_dir / "apprun-hooks/linuxdeploy-plugin-gtk.sh"
    if not hook.is_file() or GTK_THEME_SETUP.read_text(encoding="utf-8") not in hook.read_text(
        encoding="utf-8"
    ):
        raise RuntimeError("AppImage is missing the system GTK theme integration hook.")


def _validate_window_class(app_dir: Path, app_id: str) -> None:
    hook = app_dir / "apprun-hooks/linuxdeploy-plugin-gtk.sh"
    if not re.search(
        rf"^{re.escape(FORCED_X11_BACKEND)}\b", hook.read_text(encoding="utf-8"), re.M
    ):
        raise RuntimeError(
            "AppImage no longer forces GDK's X11 backend; review its StartupWMClass, "
            "which assumes an X11 WM_CLASS."
        )
    expected = x11_window_class(app_id)
    declared = desktop_entry(app_dir / f"{app_id}.desktop").get("StartupWMClass")
    if declared != expected:
        raise RuntimeError(
            f"AppImage desktop entry declares StartupWMClass={declared}, but its windows "
            f"use the X11 class {expected}; desktops would not match them."
        )


def run_command(
    *args: str,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    process_env = os.environ | (env or {})
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            env=process_env,
            check=False,
            text=True,
            capture_output=capture,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required Linux packaging command not found: {args[0]}") from exc


def _download_verified(url: str, expected_sha256: str, destination: Path) -> None:
    if destination.is_symlink():
        raise RuntimeError(f"Refusing to replace tool symlink: {destination}")
    if destination.is_file() and _sha256(destination) == expected_sha256:
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    digest = hashlib.sha256()
    try:
        with (
            urllib.request.urlopen(url, timeout=90) as response,
            tempfile.NamedTemporaryFile(
                mode="wb", dir=destination.parent, prefix=f".{destination.name}.", delete=False
            ) as stream,
        ):
            temporary = Path(stream.name)
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if digest.hexdigest() != expected_sha256:
            raise RuntimeError(f"SHA-256 verification failed for {destination.name}")
        temporary.chmod(0o755)
        temporary.replace(destination)
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(
            f"Could not download verified Linux packaging tool {destination.name}"
        ) from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_toolchain(tool_dir: Path) -> tuple[Path, Path, Path]:
    if platform_architecture() != "x86_64":
        raise RuntimeError("TextMoney AppImage packaging currently supports Linux x86_64 only.")
    if not shutil.which("mksquashfs") or not shutil.which("unsquashfs"):
        raise RuntimeError("Install squashfs-tools (mksquashfs and unsquashfs) to build AppImages.")
    if not shutil.which("desktop-file-validate"):
        raise RuntimeError("Install desktop-file-utils to validate the AppImage desktop entry.")
    if not shutil.which("file"):
        raise RuntimeError("The `file` utility is required to validate AppImage architecture.")

    linuxdeploy_appimage = tool_dir / "linuxdeploy-x86_64.AppImage"
    appimagetool = tool_dir / "appimagetool-x86_64.AppImage"
    gtk_plugin = tool_dir / "linuxdeploy-plugin-gtk"
    _download_verified(LINUXDEPLOY_URL, LINUXDEPLOY_SHA256, linuxdeploy_appimage)
    _download_verified(APPIMAGETOOL_URL, APPIMAGETOOL_SHA256, appimagetool)
    _download_verified(GTK_PLUGIN_URL, GTK_PLUGIN_SHA256, gtk_plugin)
    for path in (linuxdeploy_appimage, appimagetool, gtk_plugin):
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    extraction_dir = tool_dir / "linuxdeploy-extract"
    if extraction_dir.is_symlink():
        raise RuntimeError("Refusing to replace the linuxdeploy extraction symlink.")
    if extraction_dir.exists():
        shutil.rmtree(extraction_dir)
    extraction_dir.mkdir()
    extracted = run_command(
        str(linuxdeploy_appimage), "--appimage-extract", cwd=extraction_dir, capture=True
    )
    if extracted.returncode:
        raise RuntimeError("Could not extract the verified linuxdeploy AppImage.")
    linuxdeploy_root = extraction_dir / "squashfs-root"
    linuxdeploy = linuxdeploy_root / "usr/bin/linuxdeploy"
    bundled_strip = linuxdeploy_root / "usr/bin/strip"
    host_strip = shutil.which("strip")
    if not linuxdeploy.is_file() or not bundled_strip.is_file() or host_strip is None:
        raise RuntimeError("Verified linuxdeploy bundle lacks its executable or host strip tool.")
    shutil.copy2(host_strip, bundled_strip)
    linuxdeploy.chmod(0o755)
    return linuxdeploy, appimagetool, gtk_plugin


def platform_architecture() -> str:
    return platform.machine()


def _runtime_from_tool(appimagetool: Path, runtime_path: Path) -> None:
    result = run_command(
        str(appimagetool),
        "--appimage-offset",
        env={"APPIMAGE_EXTRACT_AND_RUN": "1"},
        capture=True,
    )
    if result.returncode:
        raise RuntimeError("Could not inspect the verified appimagetool runtime.")
    try:
        offset = int(result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError("appimagetool returned an invalid AppImage runtime offset.") from exc
    if offset < 4096 or offset >= appimagetool.stat().st_size:
        raise RuntimeError("appimagetool returned an out-of-range AppImage runtime offset.")
    with appimagetool.open("rb") as source, runtime_path.open("wb") as target:
        target.write(source.read(offset))
    runtime_path.chmod(0o755)
    if runtime_path.read_bytes()[:4] != b"\x7fELF":
        raise RuntimeError("The extracted AppImage runtime is not an ELF executable.")


def _write_appdir(build_dir: Path, app_dir: Path) -> tuple[Path, Path, Path]:
    binary = build_dir / RUNNER_NAME
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise RuntimeError(f"Flet Linux executable is missing or not executable: {binary}")
    app_id = application_id(build_dir)
    icon = build_dir / f"share/icons/hicolor/512x512/apps/{app_id}.png"
    if not icon.is_file():
        raise RuntimeError(f"Linux application icon is missing: {icon}")
    if app_dir.is_symlink():
        raise RuntimeError("Refusing to replace the AppDir symlink.")
    if app_dir.exists():
        shutil.rmtree(app_dir)

    executable_dir = app_dir / "usr/bin"
    executable_dir.parent.mkdir(parents=True)
    shutil.copytree(build_dir, executable_dir)
    app_icon = app_dir / f"{app_id}.png"
    shutil.copyfile(icon, app_icon)
    # The file name is the application ID: GNOME finds the entry by it when an
    # integration tool keeps it. Gear Lever renames the entry it installs, so
    # windows are matched through StartupWMClass instead; it must name the
    # class the runner's windows really carry.
    desktop_file = app_dir / f"{app_id}.desktop"
    desktop_file.write_text(
        "[Desktop Entry]\n"
        "Name=TextMoney\n"
        "Comment=Offline-first personal finance journal\n"
        f"Exec={RUNNER_NAME}\n"
        f"Icon={app_id}\n"
        "Terminal=false\n"
        "Type=Application\n"
        "Categories=Office;Utility;\n"
        f"StartupWMClass={x11_window_class(app_id)}\n",
        encoding="utf-8",
    )
    return executable_dir / RUNNER_NAME, desktop_file, app_icon


def build_appimage(
    *,
    build_dir: Path,
    project_root: Path,
    version: str,
) -> Path:
    dist_dir = project_root / "dist/linux"
    tool_dir = project_root / "build/linux-appimage-tools"
    app_dir = project_root / "build/linux-appimage.AppDir"
    runtime_path = tool_dir / "runtime-x86_64"
    dist_dir.mkdir(parents=True, exist_ok=True)
    linuxdeploy, appimagetool, gtk_plugin = ensure_toolchain(tool_dir)
    executable, desktop_file, icon = _write_appdir(build_dir, app_dir)

    validation = run_command("desktop-file-validate", str(desktop_file), capture=True)
    if validation.returncode:
        raise RuntimeError("Generated AppImage desktop entry failed desktop-file-validate.")

    tool_env = {
        "APPIMAGE_EXTRACT_AND_RUN": "1",
        "ARCH": "x86_64",
        "PATH": f"{gtk_plugin.parent}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    deployment = run_command(
        str(linuxdeploy),
        "--appdir",
        str(app_dir),
        "--executable",
        str(executable),
        "--desktop-file",
        str(desktop_file),
        "--icon-file",
        str(icon),
        "--plugin",
        "gtk",
        env=tool_env,
    )
    if deployment.returncode:
        raise RuntimeError(f"linuxdeploy failed with exit code {deployment.returncode}.")
    if not (app_dir / "AppRun").is_file():
        raise RuntimeError("linuxdeploy did not create an AppRun launcher.")
    _patch_gtk_hook(app_dir)
    _validate_window_class(app_dir, application_id(executable.parent))

    _runtime_from_tool(appimagetool, runtime_path)
    artifact = dist_dir / f"TextMoney-{version}-x86_64.AppImage"
    artifact.unlink(missing_ok=True)
    packaging = run_command(
        str(appimagetool),
        "--runtime-file",
        str(runtime_path),
        "--no-appstream",
        str(app_dir),
        str(artifact),
        env=tool_env,
        cwd=project_root,
    )
    if packaging.returncode:
        raise RuntimeError(f"appimagetool failed with exit code {packaging.returncode}.")
    if not artifact.is_file() or artifact.stat().st_size == 0:
        raise RuntimeError("appimagetool did not produce a nonempty AppImage.")
    artifact.chmod(0o755)
    return artifact


def validate_appimage(artifact: Path, *, version: str, project_root: Path) -> Path:
    expected_name = f"TextMoney-{version}-x86_64.AppImage"
    if artifact.name != expected_name or not artifact.is_file() or artifact.stat().st_size == 0:
        raise RuntimeError(f"Expected nonempty AppImage artifact {expected_name}.")
    if not os.access(artifact, os.X_OK):
        raise RuntimeError("AppImage artifact is not executable.")

    file_result = run_command("file", str(artifact), capture=True)
    if (
        file_result.returncode
        or "ELF 64-bit" not in file_result.stdout
        or "x86-64" not in file_result.stdout
    ):
        raise RuntimeError("AppImage runtime is not a 64-bit x86-64 ELF executable.")

    offset_result = run_command(
        str(artifact),
        "--appimage-offset",
        env={"APPIMAGE_EXTRACT_AND_RUN": "1"},
        capture=True,
    )
    if offset_result.returncode:
        raise RuntimeError("AppImage runtime could not report its embedded filesystem offset.")
    try:
        offset = int(offset_result.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError) as exc:
        raise RuntimeError("AppImage returned an invalid embedded filesystem offset.") from exc

    extracted = project_root / "build/linux-appimage-validated"
    if extracted.is_symlink():
        raise RuntimeError("Refusing to replace the AppImage validation symlink.")
    if extracted.exists():
        shutil.rmtree(extracted)
    extracted.mkdir(parents=True)
    unpack = run_command(
        "unsquashfs",
        "-no-progress",
        "-offset",
        str(offset),
        "-dest",
        str(extracted),
        str(artifact),
        capture=True,
    )
    if unpack.returncode:
        raise RuntimeError(f"unsquashfs failed with exit code {unpack.returncode}.")

    app_dir = extracted
    app_id = application_id(app_dir / "usr/bin")
    required = (
        app_dir / "AppRun",
        app_dir / f"{app_id}.desktop",
        app_dir / f"{app_id}.png",
        app_dir / "usr/bin" / RUNNER_NAME,
        app_dir / "usr/bin/lib/libflutter_linux_gtk.so",
        app_dir / "usr/bin/lib/libpython3.14.so.1.0",
        app_dir / "usr/bin/app/app/.release.json",
        app_dir / "usr/bin/site-packages/textmoney_engine/_native.abi3.so",
        app_dir / "usr/bin/app/app/locale/en/LC_MESSAGES/textmoney.mo",
    )
    missing = [str(path.relative_to(app_dir)) for path in required if not path.is_file()]
    if missing:
        raise RuntimeError(f"Extracted AppImage is missing required files: {', '.join(missing)}")
    _validate_gtk_hook(app_dir)
    _validate_window_class(app_dir, app_id)
    desktop_check = run_command(
        "desktop-file-validate", str(app_dir / f"{app_id}.desktop"), capture=True
    )
    if desktop_check.returncode:
        raise RuntimeError("Extracted AppImage desktop entry failed desktop-file-validate.")
    print(f"Validated {artifact} ({artifact.stat().st_size} bytes); extracted bundled runtime.")
    return app_dir


def smoke_test_appimage(artifact: Path, app_dir: Path, *, timeout_seconds: int = 20) -> None:
    """Run the AppImage on a private X server and compare its window to its desktop entry.

    `app_dir` is the artifact's validated extraction. The app must stay up for
    the whole timeout, and its window must carry the application ID as its
    WM_CLASS instance and the entry's StartupWMClass as its class, which is how
    desktops tie the running window to the installed launcher and its icon.
    """
    xvfb = shutil.which("Xvfb")
    xprop = shutil.which("xprop")
    if xvfb is None or xprop is None:
        raise RuntimeError("AppImage startup smoke test requires Xvfb and xprop (x11-utils).")
    app_id = application_id(app_dir / "usr/bin")
    entry = desktop_entry(app_dir / f"{app_id}.desktop")
    deadline = time.monotonic() + timeout_seconds
    with _virtual_display(xvfb) as display:
        env = os.environ | {"APPIMAGE_EXTRACT_AND_RUN": "1", "DISPLAY": display}
        env.pop("WAYLAND_DISPLAY", None)
        app = subprocess.Popen([str(artifact)], env=env, start_new_session=True)
        try:
            window_class = _wait_for_window_class(xprop, display, entry["Name"], app, deadline)
            try:
                exit_code: int | None = app.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                exit_code = None
        finally:
            _stop_process_group(app)
    if exit_code is not None:
        raise RuntimeError(
            f"AppImage did not remain running during the {timeout_seconds}s GUI smoke test "
            f"(exit code {exit_code})."
        )
    expected = (app_id, entry.get("StartupWMClass"))
    if window_class != expected:
        raise RuntimeError(
            f"AppImage window has WM_CLASS {window_class}, but its desktop entry expects "
            f"{expected}; desktops would not match the window to its launcher."
        )
    print(
        f"AppImage stayed running for the {timeout_seconds}s Xvfb startup smoke test; "
        f"its window class {window_class[1]} matches StartupWMClass."
    )


@contextlib.contextmanager
def _virtual_display(xvfb: str) -> Iterator[str]:
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, "rb") as ready_pipe:
        try:
            server = subprocess.Popen(
                [
                    xvfb,
                    "-displayfd",
                    str(write_end),
                    "-nolisten",
                    "tcp",
                    "-screen",
                    "0",
                    "1280x800x24",
                ],
                pass_fds=(write_end,),
            )
        finally:
            os.close(write_end)
        try:
            ready, _, _ = select.select([ready_pipe], [], [], 15)
            number = ready_pipe.readline().strip() if ready else b""
            if not number.isdigit():
                raise RuntimeError("Xvfb did not start a display for the AppImage smoke test.")
            yield f":{number.decode('ascii')}"
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def _wait_for_window_class(
    xprop: str, display: str, title: str, app: subprocess.Popen[bytes], deadline: float
) -> tuple[str, str]:
    while time.monotonic() < deadline:
        if app.poll() is not None:
            raise RuntimeError(
                f"AppImage exited with code {app.returncode} before showing its window."
            )
        result = run_command(xprop, "-display", display, "-name", title, "WM_CLASS", capture=True)
        if result.returncode == 0 and (match := _WM_CLASS.search(result.stdout)):
            return match.group(1), match.group(2)
        time.sleep(0.5)
    raise RuntimeError(f"AppImage showed no window titled {title!r} during the smoke test.")


def _stop_process_group(process: subprocess.Popen[bytes]) -> None:
    # The AppImage runtime runs the app as a child; stop the whole session.
    if sys.platform == "win32":  # AppImage smoke tests are Linux-only; this also narrows types.
        raise RuntimeError("Process groups are not available on Windows.")
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        try:
            process.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue
    process.wait()
