"""Verify that a probe APK carries the freshly built binding, not a cached older one.

``uv run python experiments/ledgermill/tools/verify_apk.py build/ledgermill/apk/<name>.apk``

For every ABI in the APK it checks, against the wheels in ``build/ledgermill/wheels/android``:

* the native library in the APK is byte for byte the library inside the wheel of that ABI
  (Gradle strips it with the NDK's ``llvm-strip --strip-unneeded``; the wheel's copy is stripped
  the same way before the comparison, and the plain comparison is accepted too);
* the wheel was built after the binding's Rust sources last changed (its library is newer than
  ``lib.rs`` and ``rows.rs``);
* the library contains the panic-containment strings and the newer entry points;
* the Python files in the wheel equal the repository's, and the APK carries them: Flet ships
  compiled ``.pyc`` for the APK's own Python (3.14), so the check is that every string literal
  of the source file (at least 8 characters; docstrings are dropped by Flet's compile) occurs
  in the ``.pyc``, as
  does every defined function and class name. Both the binding's files and the benchmark app
  files are checked this way.

Exit status 1 if any check fails; every check is printed.
"""

import ast
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WHEELS = ROOT / "build/ledgermill/wheels/android"
SOURCES = [
    ROOT / "experiments/ledgermill/binding/src/lib.rs",
    ROOT / "experiments/ledgermill/binding/src/rows.rs",
]
MARKERS = {
    "engine panic containment": b"engine-panic",
    "Ledgermill stopped message": b"Ledgermill stopped unexpectedly",
    "parser panic containment": b"the parser stopped unexpectedly",
    "row builder panic containment": b"the row builder panicked",
    "rows entry point": b"rows need exactly one file and its syntax pass",
    "oversized-line refusal": b"input-refused",
    "syntax-pass stack guard": b"no thread for the syntax pass",
    "light syntax status": b"syntax_status",
    "light spans": b"spans",
}
BINDING = ROOT / "experiments/ledgermill/binding/python/textmoney_ledgermill"
PYTHON_FILES = ["__init__.py", "codec.py", "codec_rows.py", "editing.py"]
APP_FILES = {
    "bench_worker.py": ROOT / "experiments/ledgermill/android_probe/bench_worker.py",
    "main.py": ROOT / "experiments/ledgermill/android_probe/main.py",
    "bench_report.py": ROOT / "experiments/ledgermill/tools/bench_report.py",
}
ABI_WHEEL = {"arm64-v8a": "arm64_v8a", "armeabi-v7a": "armeabi_v7a", "x86_64": "x86_64"}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stripped(data: bytes) -> bytes | None:
    """``data`` as the NDK's ``llvm-strip --strip-unneeded`` leaves it, or None without the NDK."""
    tools = sorted(Path.home().glob("Android/sdk/ndk/*/toolchains/llvm/prebuilt/*/bin/llvm-strip"))
    if not tools:
        return None
    with tempfile.TemporaryDirectory() as directory:
        source, target = Path(directory, "in.so"), Path(directory, "out.so")
        source.write_bytes(data)
        subprocess.run(
            [str(tools[-1]), "--strip-unneeded", "-o", str(target), str(source)], check=True
        )
        return target.read_bytes()


def missing_from(pyc: bytes, source: bytes) -> list[str]:
    """Identifiers and string literals of ``source`` that the compiled ``pyc`` lacks."""
    tree = ast.parse(source)
    wanted: set[str] = set()
    docstrings = {
        id(node.body[0].value)  # Flet compiles with -OO, which drops docstrings
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and len(node.value) >= 8
            and id(node) not in docstrings
        ):
            wanted.add(node.value)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            wanted.add(node.name)
    return sorted(text for text in wanted if text.encode() not in pyc)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    apk_path = Path(sys.argv[1])
    failures = 0

    def check(ok: bool, text: str) -> None:
        nonlocal failures
        failures += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {text}")

    apk = zipfile.ZipFile(apk_path)
    print(
        f"{apk_path} {apk_path.stat().st_size / 2**20:.1f} MiB, "
        f"sha256 {sha(apk_path.read_bytes())[:16]}"
    )
    newest_source = max(path.stat().st_mtime for path in SOURCES)
    libraries = {
        name.split("/")[1]: name
        for name in apk.namelist()
        if name.startswith("lib/") and name.endswith("libtextmoney_ledgermill-_native.so")
    }
    check(bool(libraries), f"native libraries in the APK: {sorted(libraries)}")
    site = zipfile.ZipFile(io.BytesIO(apk.read("assets/sitepackages.zip")))
    app = zipfile.ZipFile(io.BytesIO(apk.read("assets/app.zip")))
    for abi, name in sorted(libraries.items()):
        wheel_path = next(WHEELS.glob(f"*android_24_{ABI_WHEEL[abi]}.whl"))
        wheel = zipfile.ZipFile(wheel_path)
        native = next(
            n
            for n in wheel.namelist()
            if n.startswith("textmoney_ledgermill/_native") and n.endswith(".so")
        )
        library, built = apk.read(name), wheel.read(native)
        check(
            library == built or library == stripped(built),
            f"{abi}: APK library == wheel library after the NDK's strip ({sha(library)[:16]})",
        )
        check(
            wheel_path.stat().st_mtime > newest_source,
            f"{abi}: wheel built after the last Rust source change",
        )
        for label, marker in MARKERS.items():
            check(marker in library, f"{abi}: contains {label} ({marker.decode()!r})")
        for python in PYTHON_FILES:
            member = f"textmoney_ledgermill/{python}"
            source = (BINDING / python).read_bytes()
            check(wheel.read(member) == source, f"{abi}: {python} in the wheel == repository")
    compiled = [
        n for n in site.namelist() if n.startswith("textmoney_ledgermill/") and n.endswith(".pyc")
    ]
    for python in PYTHON_FILES:
        found = next((n for n in compiled if n.endswith(python.replace(".py", ".pyc"))), None)
        lacking = (
            missing_from(site.read(found), (BINDING / python).read_bytes())
            if found
            else ["(no .pyc)"]
        )
        check(
            not lacking,
            f"APK {python}: every identifier and string literal of the source is present "
            f"{lacking[:3] or ''}",
        )
    for member, source in APP_FILES.items():
        pyc = member.replace(".py", ".pyc")
        lacking = (
            missing_from(app.read(pyc), source.read_bytes())
            if pyc in app.namelist()
            else ["(no .pyc)"]
        )
        check(not lacking, f"APK app file {pyc}: matches the repository source {lacking[:3] or ''}")
    for member in (
        "bench-config.json",
        "journals/tiny.beancount",
        "journals/realistic.beancount",
        "journals/large.beancount",
    ):
        check(member in app.namelist(), f"app contains {member}")
    config = json.loads(app.read("bench-config.json"))
    check(
        config.get("profile") in ("standard", "quick"),
        f"benchmark profile in the APK: {config.get('profile')!r}",
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
