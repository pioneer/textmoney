"""Package the Flet Windows bundle; keep installer identity in pyproject.toml."""

import json
import os
import shutil
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path

from PIL import Image


def run(*args: str, capture: bool = True) -> str:
    try:
        result = subprocess.run(
            args, check=True, text=True, stdout=subprocess.PIPE if capture else None
        )
        return "" if result.stdout is None else result.stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(
            f"Windows packaging command failed: {args[0]}. See tool diagnostics."
        ) from exc


def installer_name(version: str) -> str:
    return f"TextMoney-{version}-windows-x64-setup.exe"


def display_version(version: str) -> str:
    """Drop a prerelease suffix: Inno stores AppVersion in the uninstall registry."""
    return version.partition("-")[0]


def compiler_path() -> Path:
    if compiler := shutil.which("ISCC.exe"):
        return Path(compiler)
    candidate = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    candidate /= "Inno Setup 6/ISCC.exe"
    if not candidate.is_file():
        raise RuntimeError("Inno Setup 6 is required; ISCC.exe was not found.")
    return candidate


def runtime_directory() -> Path:
    base = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
    vswhere = base / "Microsoft Visual Studio/Installer/vswhere.exe"
    installation = run(
        str(vswhere),
        "-latest",
        "-products",
        "*",
        "-requires",
        "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-property",
        "installationPath",
    )
    if not installation:
        raise RuntimeError("Visual Studio with the x64 C++ workload was not found.")
    candidates = list((Path(installation) / "VC/Redist/MSVC").glob("*/x64/Microsoft.VC*.CRT"))
    if not candidates:
        raise RuntimeError("Visual Studio x64 redistributable DLLs were not found.")
    return max(candidates, key=lambda path: tuple(int(p) for p in path.parents[1].name.split(".")))


def build_installer(root: Path) -> Path:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    identity = project["tool"]["flet"]
    source = root / "build/windows"
    for relative in ("textmoney.exe", "flutter_windows.dll", "data/flutter_assets"):
        if not (source / relative).exists():
            raise RuntimeError(f"Windows bundle is incomplete: missing {relative}. Build it first.")
    icon_source = root / "src/assets/icon_windows.png"
    if not icon_source.is_file():
        raise RuntimeError("The staged Windows desktop icon is missing. Build through Invoke.")
    output = root / "dist/windows"
    output.mkdir(parents=True, exist_ok=True)
    artifact = output / installer_name(version)
    artifact.unlink(missing_ok=True)
    staging = root / "build/windows-installer"
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as temporary:
        stage = Path(temporary)
        bundle = stage / "bundle"
        shutil.copytree(source, bundle)
        runtime = runtime_directory()
        for name in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
            if not (runtime / name).is_file():
                raise RuntimeError(f"Visual Studio runtime is incomplete: missing {name}.")
        for dll in runtime.glob("*.dll"):
            shutil.copy2(dll, bundle / dll.name)
        icon = stage / "setup.ico"
        with Image.open(icon_source) as image:
            image.save(icon, format="ICO", sizes=[(n, n) for n in (16, 32, 48, 64, 128, 256)])
        defines = {
            "AppId": identity["bundle_id"],
            "AppName": identity["product"],
            "AppPublisher": identity["company"],
            "AppVersion": display_version(version),
            "SourceDir": str(bundle),
            "SetupIcon": str(icon),
            "OutputDir": str(output),
            "OutputName": artifact.stem,
        }
        run(
            str(compiler_path()),
            *(f"/D{key}={value}" for key, value in defines.items()),
            str(root / "tools/windows-installer.iss"),
            capture=False,
        )
    if not artifact.is_file() or artifact.stat().st_size == 0:
        raise RuntimeError("Inno Setup did not produce a nonempty installer.")
    return artifact


def _run_process_tree(executable: Path, arguments: str) -> None:
    if os.name != "nt":
        raise RuntimeError("Windows process-tree waiting requires native Windows.")

    import ctypes
    from ctypes import wintypes

    class StartupInfo(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("reserved", wintypes.LPWSTR),
            ("desktop", wintypes.LPWSTR),
            ("title", wintypes.LPWSTR),
            ("x", wintypes.DWORD),
            ("y", wintypes.DWORD),
            ("x_size", wintypes.DWORD),
            ("y_size", wintypes.DWORD),
            ("x_count_chars", wintypes.DWORD),
            ("y_count_chars", wintypes.DWORD),
            ("fill_attribute", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("show_window", wintypes.WORD),
            ("reserved_2_size", wintypes.WORD),
            ("reserved_2", wintypes.LPBYTE),
            ("standard_input", wintypes.HANDLE),
            ("standard_output", wintypes.HANDLE),
            ("standard_error", wintypes.HANDLE),
        ]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [
            ("process", wintypes.HANDLE),
            ("thread", wintypes.HANDLE),
            ("process_id", wintypes.DWORD),
            ("thread_id", wintypes.DWORD),
        ]

    class JobAccountingInformation(ctypes.Structure):
        _fields_ = [
            ("total_user_time", ctypes.c_longlong),
            ("total_kernel_time", ctypes.c_longlong),
            ("this_period_total_user_time", ctypes.c_longlong),
            ("this_period_total_kernel_time", ctypes.c_longlong),
            ("total_page_fault_count", wintypes.DWORD),
            ("total_processes", wintypes.DWORD),
            ("active_processes", wintypes.DWORD),
            ("total_terminated_processes", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(StartupInfo),
        ctypes.POINTER(ProcessInformation),
    ]
    kernel32.CreateProcessW.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryInformationJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise RuntimeError("Could not create a Windows process job.") from ctypes.WinError(
            ctypes.get_last_error()
        )

    startup = StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    process = ProcessInformation()
    command_line = subprocess.list2cmdline([str(executable)])
    if arguments:
        command_line = f"{command_line} {arguments}"
    mutable_command_line = ctypes.create_unicode_buffer(command_line)
    completed = False
    create_suspended = 0x00000004

    try:
        if not kernel32.CreateProcessW(
            str(executable),
            mutable_command_line,
            None,
            None,
            False,
            create_suspended,
            None,
            None,
            ctypes.byref(startup),
            ctypes.byref(process),
        ):
            raise RuntimeError("Could not start the Windows process.") from ctypes.WinError(
                ctypes.get_last_error()
            )

        if not kernel32.AssignProcessToJobObject(job, process.process):
            raise RuntimeError("Could not track the Windows process tree.") from ctypes.WinError(
                ctypes.get_last_error()
            )

        if kernel32.ResumeThread(process.thread) == 0xFFFFFFFF:
            raise RuntimeError("Could not resume the Windows process.") from ctypes.WinError(
                ctypes.get_last_error()
            )

        if kernel32.WaitForSingleObject(process.process, 0xFFFFFFFF) == 0xFFFFFFFF:
            raise RuntimeError("Could not wait for the Windows process.") from ctypes.WinError(
                ctypes.get_last_error()
            )

        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(process.process, ctypes.byref(exit_code)):
            raise RuntimeError(
                "Could not read the Windows process exit code."
            ) from ctypes.WinError(ctypes.get_last_error())

        accounting = JobAccountingInformation()
        while True:
            if not kernel32.QueryInformationJobObject(
                job,
                1,
                ctypes.byref(accounting),
                ctypes.sizeof(accounting),
                None,
            ):
                raise RuntimeError(
                    "Could not inspect the Windows descendant processes."
                ) from ctypes.WinError(ctypes.get_last_error())
            if accounting.active_processes == 0:
                break
            time.sleep(0.05)

        completed = True
        if exit_code.value:
            raise RuntimeError(f"Windows process exited with code {exit_code.value}.")
    finally:
        if not completed:
            if process.process:
                kernel32.TerminateProcess(process.process, 1)
            kernel32.TerminateJobObject(job, 1)
        if process.thread:
            kernel32.CloseHandle(process.thread)
        if process.process:
            kernel32.CloseHandle(process.process)
        kernel32.CloseHandle(job)


def uninstall(executable: Path, log: Path) -> None:
    # Inno's original process can exit before its temporary uninstaller child.
    _run_process_tree(executable, f'/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="{log}"')


def smoke_installer(root: Path) -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise RuntimeError("Installer smoke testing is restricted to disposable GitHub runners.")
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    artifact = root / "dist/windows" / installer_name(project["project"]["version"])
    if not artifact.is_file():
        raise RuntimeError("Build the Windows installer before running its smoke test.")
    with tempfile.TemporaryDirectory(prefix="textmoney-installer-") as temporary:
        stage = Path(temporary)
        install = stage / "installed"
        data = stage / "journal"
        data.mkdir()
        journal = data / "textmoney.beancount"
        original = b'; Synthetic installer smoke-test journal.\noption "operating_currency" "EUR"\n'
        journal.write_bytes(original)
        preferences = stage / "config/textmoney/preferences.json"
        preferences.parent.mkdir(parents=True)
        preferences.write_text(
            json.dumps({"textmoney.folder.v1": str(data), "textmoney.language.v1": "en"}),
            encoding="utf-8",
        )
        settings_before = preferences.read_bytes()
        executable = install / "textmoney.exe"
        for _ in range(2):
            run(
                str(artifact),
                "/VERYSILENT",
                "/SUPPRESSMSGBOXES",
                "/NORESTART",
                "/SP-",
                f"/DIR={install}",
                f"/LOG={stage / 'install.log'}",
            )
            if not executable.is_file():
                raise RuntimeError("The installer did not install textmoney.exe.")
        if not (install / "site-packages/textmoney_engine/_native.pyd").is_file():
            raise RuntimeError("The installer did not install the accounting engine.")
        env = os.environ | {
            "APPDATA": str(stage / "config"),
            "LOCALAPPDATA": str(stage / "local"),
        }
        with subprocess.Popen([str(executable)], env=env, cwd=install) as process:
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Installed application exited during startup.")
                    ready = run(
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        f"$p=Get-Process -Id {process.pid} -ErrorAction Stop; "
                        "if ($p.MainWindowHandle -ne 0 -and $p.Responding "
                        "-and $p.MainWindowTitle -eq 'TextMoney') { 'ready' }",
                    )
                    if ready == "ready":
                        break
                    time.sleep(1)
                else:
                    raise RuntimeError("Installed application did not open a responsive window.")
                time.sleep(5)
                if process.poll() is not None:
                    raise RuntimeError("Installed application exited after opening its window.")
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=15)
        uninstall(install / "unins000.exe", stage / "uninstall.log")
        if executable.exists():
            raise RuntimeError("Uninstall left the application executable installed.")
        if journal.read_bytes() != original or preferences.read_bytes() != settings_before:
            raise RuntimeError("Install/reinstall/startup/uninstall changed the test data.")
    print("Windows installer install/reinstall, responsive-window and uninstall smoke test passed.")
