import contextlib
import hashlib
import io
import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from tools import linux_appimage


def test_appimagetool_uses_versioned_release_not_moving_continuous_build() -> None:
    assert re.fullmatch(
        r"https://github\.com/AppImage/appimagetool/releases/download/"
        r"\d+\.\d+\.\d+/appimagetool-x86_64\.AppImage",
        linux_appimage.APPIMAGETOOL_URL,
    )


APP_ID = "org.example.Ledger"
# What `xprop WM_CLASS` prints for a GTK 3 window of a program named APP_ID.
XPROP_WM_CLASS = 'WM_CLASS(STRING) = "org.example.Ledger", "Org.example.Ledger"\n'
FORCED_X11 = "export GDK_BACKEND=x11 # Crash with Wayland backend on Wayland\n"


def _flet_bundle(bundle: Path, app_id: str = APP_ID) -> Path:
    """Write the parts of Flet's Linux bundle that carry its application ID."""
    bundle.mkdir(parents=True, exist_ok=True)
    runner = bundle / "textmoney"
    runner.write_bytes(b"\x7fELF\0" + app_id.encode() + b"\0runner")
    runner.chmod(0o755)
    entry = bundle / f"share/applications/{app_id}.desktop"
    entry.parent.mkdir(parents=True)
    entry.write_text(f"[Desktop Entry]\nName=Ledger\nStartupWMClass={app_id}\n")
    icon = bundle / f"share/icons/hicolor/512x512/apps/{app_id}.png"
    icon.parent.mkdir(parents=True)
    icon.write_bytes(b"png")
    return bundle


def _valid_appdir(app_dir: Path, startup_wm_class: str = "Org.example.Ledger") -> Path:
    _flet_bundle(app_dir / "usr/bin")
    files = (
        "AppRun",
        f"{APP_ID}.png",
        "usr/bin/lib/libflutter_linux_gtk.so",
        "usr/bin/lib/libpython3.14.so.1.0",
        "usr/bin/app/app/.release.json",
        "usr/bin/app/app/locale/en/LC_MESSAGES/textmoney.mo",
        "usr/bin/site-packages/textmoney_engine/_native.abi3.so",
    )
    for relative in files:
        path = app_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")
    (app_dir / f"{APP_ID}.desktop").write_text(
        f"[Desktop Entry]\nName=Ledger\nStartupWMClass={startup_wm_class}\n"
    )
    hook = app_dir / "apprun-hooks/linuxdeploy-plugin-gtk.sh"
    hook.parent.mkdir()
    hook.write_text(linux_appimage.GTK_THEME_SETUP.read_text() + FORCED_X11)
    return app_dir


def test_write_appdir_supports_paths_with_spaces_and_unicode(tmp_path: Path) -> None:
    root = tmp_path / "Finance records ö"
    build = _flet_bundle(root / "build/linux")

    executable, desktop, icon = linux_appimage._write_appdir(build, root / "dist/TextMoney.AppDir")

    assert executable == root / "dist/TextMoney.AppDir/usr/bin/textmoney"
    assert executable.read_bytes() == (build / "textmoney").read_bytes()
    assert icon == desktop.parent / f"{APP_ID}.png"
    assert icon.read_bytes() == b"png"
    contents = desktop.read_text(encoding="utf-8")
    assert "Name=TextMoney\n" in contents
    assert "Exec=textmoney\n" in contents
    assert "Categories=Office;Utility;\n" in contents


@pytest.mark.parametrize("app_id", ["org.example.Ledger", "io.example.ledger_app", "_x.y-z"])
def test_desktop_entry_follows_the_runner_application_id(tmp_path: Path, app_id: str) -> None:
    build = _flet_bundle(tmp_path / "build/linux", app_id)

    _, desktop, icon = linux_appimage._write_appdir(build, tmp_path / "AppDir")

    assert desktop.name == f"{app_id}.desktop"
    assert icon.name == f"{app_id}.png"
    entry = linux_appimage.desktop_entry(desktop)
    assert entry["Icon"] == app_id
    assert entry["StartupWMClass"] == linux_appimage.x11_window_class(app_id)


def test_desktop_entry_declares_the_class_a_running_window_reports(tmp_path: Path) -> None:
    build = _flet_bundle(tmp_path / "build/linux")
    _, desktop, _ = linux_appimage._write_appdir(build, tmp_path / "AppDir")
    match = linux_appimage._WM_CLASS.search(XPROP_WM_CLASS)

    assert match is not None
    instance, window_class = match.groups()
    assert instance == linux_appimage.application_id(build)
    assert linux_appimage.desktop_entry(desktop)["StartupWMClass"] == window_class


def test_x11_window_class_upper_cases_only_an_ascii_first_letter() -> None:
    assert linux_appimage.x11_window_class("com.example.app") == "Com.example.app"
    assert linux_appimage.x11_window_class("Com.example.app") == "Com.example.app"
    assert linux_appimage.x11_window_class("_x.y") == "_x.y"


def test_application_id_comes_from_the_runner_and_its_entry(tmp_path: Path) -> None:
    bundle = _flet_bundle(tmp_path / "bundle")
    assert linux_appimage.application_id(bundle) == APP_ID

    (bundle / "textmoney").write_bytes(b"\x7fELF\0org.example.Other\0")
    with pytest.raises(RuntimeError, match="does not use the application ID"):
        linux_appimage.application_id(bundle)

    two = _flet_bundle(tmp_path / "two")
    (two / "share/applications/org.example.Other.desktop").write_text("[Desktop Entry]\n")
    with pytest.raises(RuntimeError, match="Expected one Flet desktop entry"):
        linux_appimage.application_id(two)

    invalid = _flet_bundle(tmp_path / "invalid", "1nvalid.example")
    with pytest.raises(RuntimeError, match="invalid application ID"):
        linux_appimage.application_id(invalid)


def test_desktop_entry_reads_only_the_desktop_entry_group(tmp_path: Path) -> None:
    path = tmp_path / "entry.desktop"
    path.write_text(
        "# StartupWMClass=comment\n[Desktop Entry]\nName = Ledger\nExec=a=b\n"
        "[Desktop Action New]\nName=New\n"
    )
    assert linux_appimage.desktop_entry(path) == {"Name": "Ledger", "Exec": "a=b"}


def test_download_verified_pins_download_and_rejects_bad_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"verified packaging tool"
    destination = tmp_path / "cache/tool"
    opener = MagicMock(side_effect=lambda *args, **kwargs: io.BytesIO(payload))
    monkeypatch.setattr(linux_appimage.urllib.request, "urlopen", opener)

    linux_appimage._download_verified(
        "https://example.invalid/tool",
        hashlib.sha256(payload).hexdigest(),
        destination,
    )

    assert destination.read_bytes() == payload
    assert os.access(destination, os.X_OK)
    opener.assert_called_once()
    with pytest.raises(RuntimeError, match="SHA-256 verification failed"):
        linux_appimage._download_verified(
            "https://example.invalid/tool",
            "0" * 64,
            tmp_path / "cache/bad-tool",
        )


def test_download_verified_refuses_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.write_bytes(b"keep")
    destination = tmp_path / "tool"
    destination.symlink_to(real)
    with pytest.raises(RuntimeError, match="symlink"):
        linux_appimage._download_verified("unused", "0" * 64, destination)
    assert real.read_bytes() == b"keep"


def test_build_appimage_orchestrates_pinned_toolchain_and_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Finance folder ö"
    build = _flet_bundle(root / "build/linux")
    tool_dir = root / "build/linux-appimage-tools"
    linuxdeploy = tool_dir / "linuxdeploy.AppImage"
    appimagetool = tool_dir / "appimagetool.AppImage"
    gtk_plugin = tool_dir / "linuxdeploy-plugin-gtk"
    for path in (linuxdeploy, gtk_plugin):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"tool")
    appimagetool.write_bytes(b"\x7fELF" + b"x" * 8192)
    monkeypatch.setattr(
        linux_appimage,
        "ensure_toolchain",
        lambda directory: (linuxdeploy, appimagetool, gtk_plugin),
    )

    def run(*args: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[1:] == ("--appimage-offset",):
            return subprocess.CompletedProcess(args, 0, "4096\n", "")
        if args[0] == str(linuxdeploy):
            (root / "build/linux-appimage.AppDir/AppRun").write_text("#!/bin/sh\n")
            directory = root / "build/linux-appimage.AppDir/apprun-hooks"
            directory.mkdir()
            (directory / "linuxdeploy-plugin-gtk.sh").write_text(
                '#! /usr/bin/env bash\n\nCOLOR_SCHEME="synthetic"\n'
                'APPIMAGE_GTK_THEME="${APPIMAGE_GTK_THEME:-"Adwaita:$GTK_THEME_VARIANT"}"\n'
                'export GTK_DATA_PREFIX="$APPDIR"\n'
                'export GTK_THEME="$APPIMAGE_GTK_THEME" # Custom themes are broken\n'
                "export GDK_BACKEND=x11\n"
                'export XDG_DATA_DIRS="$APPDIR/usr/share:/usr/share:$XDG_DATA_DIRS" '
                "# g_get_system_data_dirs() from GLib\n"
                'export GTK_PATH="$APPDIR/usr/lib/gtk-3.0"\n'
            )
        if args[0] == str(appimagetool):
            assert args[1:4] == (
                "--runtime-file",
                str(tool_dir / "runtime-x86_64"),
                "--no-appstream",
            )
            hook = root / "build/linux-appimage.AppDir/apprun-hooks/linuxdeploy-plugin-gtk.sh"
            assert linux_appimage.GTK_THEME_SETUP.read_text() in hook.read_text()
            assert 'export GTK_PATH="$APPDIR/usr/lib/gtk-3.0"' in hook.read_text()
            Path(args[-1]).write_bytes(b"AppImage")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(linux_appimage, "run_command", run)
    artifact = linux_appimage.build_appimage(build_dir=build, project_root=root, version="1.2.3")

    assert artifact == root / "dist/linux/TextMoney-1.2.3-x86_64.AppImage"
    assert artifact.read_bytes() == b"AppImage"
    assert (root / "build/linux-appimage-tools/runtime-x86_64").read_bytes() == (
        b"\x7fELF" + b"x" * (4096 - 4)
    )


def test_validate_appimage_extracts_and_checks_bundled_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifact = tmp_path / "TextMoney-1.2.3-x86_64.AppImage"
    artifact.write_bytes(b"AppImage")
    artifact.chmod(0o755)

    def run(*args: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if args[0] == "file":
            return subprocess.CompletedProcess(args, 0, "ELF 64-bit LSB pie executable, x86-64", "")
        if args[1:] == ("--appimage-offset",):
            return subprocess.CompletedProcess(args, 0, "4096\n", "")
        if args[0] == "unsquashfs":
            destination = Path(args[args.index("-dest") + 1])
            _valid_appdir(destination)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(linux_appimage, "run_command", run)

    app_dir = linux_appimage.validate_appimage(artifact, version="1.2.3", project_root=tmp_path)

    assert app_dir == tmp_path / "build/linux-appimage-validated"


def test_validate_appimage_rejects_wrong_name_and_architecture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrong_name = tmp_path / "textmoney.AppImage"
    wrong_name.write_bytes(b"not empty")
    with pytest.raises(RuntimeError, match="Expected nonempty AppImage"):
        linux_appimage.validate_appimage(wrong_name, version="1.2.3", project_root=tmp_path)

    artifact = tmp_path / "TextMoney-1.2.3-x86_64.AppImage"
    artifact.write_bytes(b"AppImage")
    artifact.chmod(0o755)
    monkeypatch.setattr(
        linux_appimage,
        "run_command",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, "ELF 64-bit LSB pie executable, aarch64", ""
        ),
    )
    with pytest.raises(RuntimeError, match="x86-64"):
        linux_appimage.validate_appimage(artifact, version="1.2.3", project_root=tmp_path)


def test_validate_hook_refuses_an_unpatched_package(tmp_path: Path) -> None:
    directory = tmp_path / "apprun-hooks"
    directory.mkdir()
    (directory / "linuxdeploy-plugin-gtk.sh").write_text('export GTK_THEME="Adwaita:light"\n')
    with pytest.raises(RuntimeError, match="system GTK theme"):
        linux_appimage._validate_gtk_hook(tmp_path)


@pytest.mark.parametrize(
    ("declared", "hook", "message"),
    [
        # The packaged entry once named the bare ID, which X11 windows never carry as class.
        ("org.example.Ledger", FORCED_X11, "StartupWMClass=org.example.Ledger"),
        ("Org.example.Ledger", "# export GDK_BACKEND=x11\n", "no longer forces GDK's X11"),
    ],
)
def test_validate_window_class_rejects_an_entry_desktops_cannot_match(
    tmp_path: Path, declared: str, hook: str, message: str
) -> None:
    app_dir = _valid_appdir(tmp_path / "AppDir", startup_wm_class=declared)
    (app_dir / "apprun-hooks/linuxdeploy-plugin-gtk.sh").write_text(hook)
    with pytest.raises(RuntimeError, match=message):
        linux_appimage._validate_window_class(app_dir, APP_ID)


class _FakeApp:
    def __init__(self, exit_code: int | None) -> None:
        self.pid = 4242
        self.returncode: int | None = None
        self.exit_code = exit_code
        self.signals: list[int] = []

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None and self.exit_code is not None:
            self.returncode = self.exit_code
        if self.returncode is None:
            raise subprocess.TimeoutExpired("AppImage", timeout or 0)
        return self.returncode


def _run_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    declared: str = "Org.example.Ledger",
    reported: str = XPROP_WM_CLASS,
    exit_code: int | None = None,
) -> tuple[_FakeApp, MagicMock]:
    if sys.platform == "win32":
        pytest.skip("The AppImage smoke test stops process groups, which Windows lacks.")
    app_dir = _valid_appdir(tmp_path / "AppDir", startup_wm_class=declared)
    app = _FakeApp(exit_code)
    popen = MagicMock(return_value=app)

    @contextlib.contextmanager
    def display(xvfb: str) -> Iterator[str]:
        yield ":42"

    def killpg(pid: int, sig: int) -> None:
        assert pid == app.pid
        app.signals.append(sig)
        if app.returncode is None:
            app.returncode = -sig

    monkeypatch.setattr(linux_appimage.shutil, "which", lambda command: f"/usr/bin/{command}")
    monkeypatch.setattr(linux_appimage, "_virtual_display", display)
    monkeypatch.setattr(linux_appimage.subprocess, "Popen", popen)
    monkeypatch.setattr(linux_appimage.os, "killpg", killpg)
    monkeypatch.setattr(
        linux_appimage,
        "run_command",
        MagicMock(return_value=subprocess.CompletedProcess([], 0, reported, "")),
    )
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    linux_appimage.smoke_test_appimage(tmp_path / "TextMoney.AppImage", app_dir)
    return app, popen


def test_smoke_test_checks_the_running_window_against_the_desktop_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, popen = _run_smoke(tmp_path, monkeypatch)

    assert app.signals == [signal.SIGTERM]
    environment = popen.call_args.kwargs["env"]
    assert environment["DISPLAY"] == ":42"
    assert environment["APPIMAGE_EXTRACT_AND_RUN"] == "1"
    assert "WAYLAND_DISPLAY" not in environment
    assert popen.call_args.kwargs["start_new_session"] is True
    xprop = linux_appimage.run_command
    assert isinstance(xprop, MagicMock)
    assert xprop.call_args.args[1:] == ("-display", ":42", "-name", "Ledger", "WM_CLASS")


def test_smoke_test_rejects_a_window_class_the_entry_does_not_declare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(RuntimeError, match="desktops would not match the window"):
        _run_smoke(tmp_path, monkeypatch, declared="org.example.Ledger")


def test_smoke_test_rejects_a_window_named_after_another_application(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reported = 'WM_CLASS(STRING) = "textmoney", "Org.example.Ledger"\n'
    with pytest.raises(RuntimeError, match="desktops would not match the window"):
        _run_smoke(tmp_path, monkeypatch, reported=reported)


def test_smoke_test_requires_app_to_remain_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(RuntimeError, match=r"did not remain running.*exit code 1"):
        _run_smoke(tmp_path, monkeypatch, exit_code=1)


def test_smoke_test_requires_xvfb_and_xprop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linux_appimage.shutil, "which", lambda command: None)
    with pytest.raises(RuntimeError, match="Xvfb and xprop"):
        linux_appimage.smoke_test_appimage(tmp_path / "TextMoney.AppImage", tmp_path)


@pytest.mark.parametrize("workflow", ["ci.yml", "release.yml"])
def test_workflows_install_what_appimage_packaging_needs(workflow: str) -> None:
    path = Path(__file__).resolve().parents[1] / ".github/workflows" / workflow
    install = path.read_text(encoding="utf-8").split("apt-get install", 1)[1].split("\n      - ")[0]
    assert {
        "desktop-file-utils",
        "file",
        "libgirepository1.0-dev",
        "librsvg2-dev",
        "squashfs-tools",
    } <= set(install.split())
