"""Build the accounting engine's wheels for ``flet build`` and write its licence notices.

``tasks.build_target`` calls :func:`build_wheels` and points pip at the result. Android wheels are
linked against the ``libpython`` that Flet bundles, so its version is pinned here and checked.
"""

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from zipfile import ZipFile

from flet_cli.utils import python_versions
from flet_cli.utils.android_sdk import AndroidSDK
from invoke.exceptions import Exit

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "engine"
OUT = ROOT / "build/engine"
WHEELS = OUT / "wheels"
NOTICES = ROOT / "src/app/notices/engine.txt"
MATURIN = "maturin==1.16.0"

PYTHON_VERSION = "3.14.10"
PYTHON_BUILD_DATE = "20261027"
PYTHON_LIBRARY = "libpython3.14.so"
PYTHON_URL = (
    "https://github.com/flet-dev/python-build/releases/download/"
    "{date}/python-android-dart-{version}-{abi}.tar.gz"
)
ANDROID_PYTHON_SHA256 = {
    "arm64-v8a": "526ad2692fc312c65c2be8ebaacff9da358b4503195fd01b3771ce28954a8675",
    "armeabi-v7a": "4b3e2a7fbaccb161f00022cb20939e4db0cd77d04cd78db23435845d505df65d",
    "x86_64": "2c23a4303c53d00697834e4bee6ef7023978c2a90bf60b7e375755c9cccb1763",
}

NDK_VERSION = "28.2.13676358"
ANDROID_API = 24
# ABI: Rust target, clang prefix, pointer width.
ANDROID_TARGETS = {
    "arm64-v8a": ("aarch64-linux-android", "aarch64-linux-android", 64),
    "armeabi-v7a": ("armv7-linux-androideabi", "armv7a-linux-androideabi", 32),
    "x86_64": ("x86_64-linux-android", "x86_64-linux-android", 64),
}
# 16 KiB pages: required of 64-bit libraries by current Android devices.
ANDROID_PAGE_ALIGNMENT = 0x4000

SHIPPED_TARGETS = (
    "x86_64-unknown-linux-gnu",
    "x86_64-pc-windows-msvc",
    *(target for target, _, _ in ANDROID_TARGETS.values()),
)

Execute = Callable[..., None]


def capture(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    try:
        result = subprocess.run(
            args,
            cwd=cwd or ROOT,
            env=os.environ | (env or {}),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except FileNotFoundError as exc:
        raise Exit(f"Required command not found: {args[0]}", code=1) from exc
    if result.returncode:
        raise Exit(
            f"{Path(args[0]).name} failed with exit code {result.returncode}:\n"
            f"{result.stderr.strip()}",
            code=result.returncode,
        )
    return result.stdout


def android_abis(extra: Sequence[str]) -> list[str]:
    """The ABIs after ``--arch`` in the ``flet build`` arguments, or all of them."""
    if "--arch" not in extra:
        return list(ANDROID_TARGETS)
    abis = []
    for value in extra[extra.index("--arch") + 1 :]:
        if value.startswith("-"):
            break
        abis.append(value)
    if not abis or any(abi not in ANDROID_TARGETS for abi in abis):
        raise Exit(f"--arch must name one of: {', '.join(ANDROID_TARGETS)}.", code=1)
    return abis


def build_wheels(target: str, extra: Sequence[str], execute: Execute) -> Path | None:
    """Build what ``flet build <target>`` installs; ``None`` for targets without the engine."""
    if target not in {"apk", "aab", "linux", "windows"}:
        return None
    if WHEELS.exists():
        shutil.rmtree(WHEELS)
    WHEELS.mkdir(parents=True)
    if target in {"linux", "windows"}:
        execute("uv", "build", "--wheel", str(ENGINE), "--python", "3.13", "-o", str(WHEELS))
    else:
        build_android_wheels(android_abis(extra), execute)
    return WHEELS


def check_flet_python() -> None:
    """Stop when Flet bundles another Python than the one the Android wheels link against."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    requires = project["project"]["requires-python"]
    release = python_versions.resolve_python_version(None, lambda _: requires)
    date = (
        os.environ.get(python_versions.RELEASE_DATE_ENV)
        or python_versions.PYTHON_BUILD_RELEASE_DATE
    )
    if (release.standalone, date) != (PYTHON_VERSION, PYTHON_BUILD_DATE):
        raise Exit(
            f"Flet bundles Python {release.standalone} (python-build {date}), but the engine's "
            f"Android wheels are pinned to {PYTHON_VERSION} ({PYTHON_BUILD_DATE}). Update "
            "PYTHON_VERSION, PYTHON_BUILD_DATE, PYTHON_LIBRARY and ANDROID_PYTHON_SHA256 in "
            "tools/engine_build.py.",
            code=1,
        )


def android_ndk_bin() -> Path:
    sdk = AndroidSDK.android_home_dir()
    ndk = None if sdk is None else sdk / "ndk" / NDK_VERSION
    if ndk is None or not ndk.is_dir():
        raise Exit(
            f"The Android NDK {NDK_VERSION} is missing. Install it with the SDK's sdkmanager:\n"
            f'sdkmanager "ndk;{NDK_VERSION}"',
            code=1,
        )
    host = {"Linux": "linux", "Darwin": "darwin", "Windows": "windows"}[platform.system()]
    return ndk / "toolchains/llvm/prebuilt" / f"{host}-x86_64/bin"


def rust_environment() -> dict[str, str]:
    """Use the project's own toolchain under build/toolchain when there is one."""
    local = ROOT / "build/toolchain"
    binaries = local / "cargo/bin"
    if not (binaries / ("cargo.exe" if platform.system() == "Windows" else "cargo")).is_file():
        return {}
    return {
        "CARGO_HOME": str(local / "cargo"),
        "RUSTUP_HOME": str(local / "rustup"),
        "RUSTUP_AUTO_INSTALL": "0",
        "PATH": str(binaries) + os.pathsep + os.environ.get("PATH", ""),
    }


def require_rust_targets(targets: Sequence[str], env: dict[str, str]) -> None:
    channel = tomllib.loads((ENGINE / "rust-toolchain.toml").read_text(encoding="utf-8"))
    version = channel["toolchain"]["channel"]
    rustup = shutil.which("rustup", path=env.get("PATH"))
    if rustup is None:
        raise Exit(
            "Android builds need Rust installed with rustup (https://rustup.rs); "
            "rustup is not on PATH.",
            code=1,
        )
    prefix = "".join(
        f"{name}={env[name]} " for name in ("CARGO_HOME", "RUSTUP_HOME") if name in env
    )
    try:
        installed = capture(rustup, "target", "list", "--installed", cwd=ENGINE, env=env).split()
    except Exit as exc:
        raise Exit(
            f"Rust {version} is not usable. Install it with:\n"
            f"{prefix}{rustup} toolchain install {version}\n{exc}",
            code=1,
        ) from exc
    if missing := [target for target in targets if target not in installed]:
        raise Exit(
            "Missing Rust targets for Android. Run:\n"
            f"{prefix}{rustup} target add --toolchain {version} {' '.join(missing)}",
            code=1,
        )


def android_python(abi: str) -> Path:
    """The folder with Flet's ``libpython`` for ``abi``, downloaded and checked."""
    folder = OUT / "python" / abi
    folder.mkdir(parents=True, exist_ok=True)
    url = PYTHON_URL.format(date=PYTHON_BUILD_DATE, version=PYTHON_VERSION, abi=abi)
    archive = folder / url.rsplit("/", 1)[1]
    expected = ANDROID_PYTHON_SHA256[abi]

    def digest(path: Path) -> str:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    if not archive.is_file() or digest(archive) != expected:
        print(f"Downloading {url}", flush=True)
        partial = archive.with_suffix(".part")
        try:
            with urllib.request.urlopen(url, timeout=60) as response, partial.open("wb") as out:
                shutil.copyfileobj(response, out)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            raise Exit(f"Could not download {url}: {exc}", code=1) from exc
        if digest(partial) != expected:
            partial.unlink()
            raise Exit(f"Checksum mismatch for {url}; nothing was extracted.", code=1)
        partial.replace(archive)
    with tarfile.open(archive) as bundle:
        source = bundle.extractfile(f"./{PYTHON_LIBRARY}")
        if source is None:
            raise Exit(f"{archive.name} has no {PYTHON_LIBRARY}.", code=1)
        (folder / PYTHON_LIBRARY).write_bytes(source.read())
    return folder


def verify_android_wheel(wheel: Path, abi: str, readelf: Path) -> None:
    """Refuse a library that would not load on a phone."""
    with ZipFile(wheel) as archive, tempfile.TemporaryDirectory() as folder:
        libraries = [name for name in archive.namelist() if name.endswith(".so")]
        if len(libraries) != 1:
            raise Exit(f"{wheel.name} should hold exactly one native library.", code=1)
        library = archive.extract(libraries[0], folder)
        if f"[{PYTHON_LIBRARY}]" not in capture(str(readelf), "-d", library):
            raise Exit(f"{wheel.name} does not declare NEEDED {PYTHON_LIBRARY}.", code=1)
        if ANDROID_TARGETS[abi][2] != 64:
            return
        alignments = [
            int(fields[-1], 16)
            for line in capture(str(readelf), "-lW", library).splitlines()
            if (fields := line.split())[:1] == ["LOAD"]
        ]
        if not alignments or min(alignments) < ANDROID_PAGE_ALIGNMENT:
            raise Exit(f"{wheel.name} is not aligned for 16 KiB memory pages.", code=1)


def build_android_wheels(abis: Sequence[str], execute: Execute) -> None:
    check_flet_python()
    binaries = android_ndk_bin()
    rust = rust_environment()
    require_rust_targets([ANDROID_TARGETS[abi][0] for abi in abis], rust)
    windows = platform.system() == "Windows"
    for abi in abis:
        target, clang_prefix, width = ANDROID_TARGETS[abi]
        python = android_python(abi)
        config = python / "pyo3.cfg"
        # PyO3 cannot read the Android CPython's sysconfig, so it is described explicitly.
        # abi3-py313 sets `version`; the library is the one Flet ships.
        config.write_text(
            "implementation=CPython\nversion=3.13\nshared=true\nabi3=true\n"
            f"lib_name={PYTHON_LIBRARY[3:-3]}\nlib_dir={python.as_posix()}\n"
            f"pointer_width={width}\nbuild_flags=\nsuppress_build_script_link_lines=false\n",
            encoding="utf-8",
        )
        clang = str(binaries / f"{clang_prefix}{ANDROID_API}-clang{'.cmd' if windows else ''}")
        variable = target.replace("-", "_")
        env = rust | {
            "PYO3_CONFIG_FILE": str(config),
            # maturin reads the API level from the linker name, which fails for armv7a.
            "ANDROID_API_LEVEL": str(ANDROID_API),
            f"CARGO_TARGET_{variable.upper()}_LINKER": clang,
            f"CC_{variable}": clang,
            f"AR_{variable}": str(binaries / f"llvm-ar{'.exe' if windows else ''}"),
        }
        execute(
            "uvx",
            "--from",
            MATURIN,
            "maturin",
            "build",
            "--release",
            "--locked",
            "--target",
            target,
            "--out",
            str(WHEELS),
            # Cargo reads engine/.cargo/config.toml and rust-toolchain.toml from here.
            cwd=ENGINE,
            env=env,
        )
        tag = f"android_{ANDROID_API}_{abi.replace('-', '_')}"
        wheels = list(WHEELS.glob(f"*-{tag}.whl"))
        if len(wheels) != 1:
            raise Exit(f"maturin did not produce one {tag} wheel.", code=1)
        verify_android_wheel(wheels[0], abi, binaries / f"llvm-readelf{'.exe' if windows else ''}")


def lock_digest() -> str:
    """SHA-256 of Cargo.lock read as text, so Windows line endings do not matter."""
    return hashlib.sha256((ENGINE / "Cargo.lock").read_text(encoding="utf-8").encode()).hexdigest()


def shipped_crates() -> list[dict]:
    """Crates linked into any shipped library: no build dependencies or procedural macros."""
    found: dict[tuple[str, str], dict] = {}
    for target in SHIPPED_TARGETS:
        metadata = json.loads(
            capture(
                "cargo",
                "metadata",
                "--locked",
                "--format-version",
                "1",
                "--filter-platform",
                target,
                cwd=ENGINE,
            )
        )
        packages = {package["id"]: package for package in metadata["packages"]}
        nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
        seen: set[str] = set()
        pending = [metadata["resolve"]["root"]]
        while pending:
            for dependency in nodes[pending.pop()]["deps"]:
                key = dependency["pkg"]
                if key in seen or not any(kind["kind"] is None for kind in dependency["dep_kinds"]):
                    continue
                package = packages[key]
                if any("proc-macro" in item["kind"] for item in package["targets"]):
                    continue
                seen.add(key)
                pending.append(key)
                found[package["name"], package["version"]] = package
    return [found[key] for key in sorted(found)]


def licence_texts(crate: dict) -> list[str]:
    """The text of the licence we use: MIT where offered, plus Unicode's where also required."""
    folder = Path(crate["manifest_path"]).parent
    files = {path.name.upper(): path for path in folder.iterdir() if path.is_file()}
    expression = crate["license"] or ""
    names = ["LICENSE-MIT", "LICENSE"] if "MIT" in expression else ["LICENSE"]
    chosen = [next((files[name] for name in names if name in files), None)]
    if "AND Unicode-3.0" in expression:
        chosen.append(files.get("LICENSE-UNICODE"))
    if None in chosen:
        raise Exit(
            f"{crate['name']} {crate['version']} ({expression}) has no licence file to ship; "
            "review it in tools/engine_build.py.",
            code=1,
        )
    return [path.read_text(encoding="utf-8").strip() for path in chosen if path is not None]


RUST_LICENCE = """Copyright (c) The Rust Project Contributors

Permission is hereby granted, free of charge, to any
person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the
Software without restriction, including without
limitation the rights to use, copy, modify, merge,
publish, distribute, sublicense, and/or sell copies of
the Software, and to permit persons to whom the Software
is furnished to do so, subject to the following
conditions:

The above copyright notice and this permission notice
shall be included in all copies or substantial portions
of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF
ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED
TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT
SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY
CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR
IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
DEALINGS IN THE SOFTWARE."""


def write_notices() -> Path:
    entries = [("Rust standard library", "MIT OR Apache-2.0", [RUST_LICENCE])]
    for crate in shipped_crates():
        texts = licence_texts(crate)
        if crate["name"] == "lazy_format":
            texts.insert(
                0,
                f"Source code: https://crates.io/crates/lazy_format/{crate['version']}. "
                "Used without changes.",
            )
        entries.append((f"{crate['name']} {crate['version']}", crate["license"], texts))
    parts = [
        f"Cargo.lock SHA-256: {lock_digest()}\n\n"
        "Licence notices of TextMoney's accounting engine and the components built into it.\n"
        "Generated by `uv run inv engine-notices`; do not edit."
    ]
    parts += [
        "\n\n".join([f"{'=' * 78}\n{name}\nLicence: {expression}", *texts])
        for name, expression, texts in entries
    ]
    NOTICES.parent.mkdir(parents=True, exist_ok=True)
    NOTICES.write_text("\n\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    return NOTICES
