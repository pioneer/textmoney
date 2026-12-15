"""Build the issue #104 Ledgermill experiment: host wheel, native benchmark, Android wheels.

Run through ``uv run inv ledgermill-build``. Outputs go to the git-ignored ``build/ledgermill``:

* ``wheels/host``: the host wheel; ``site``: the same wheel unpacked, which the experiment's
  tools and tests put on ``sys.path`` (the project environment and ``uv.lock`` stay untouched).
* ``target/release/ledgermill-native-bench``: benchmark variant B.
* ``wheels/android``: one wheel per ABI, tagged ``android_24_<abi>`` for Flet's CPython.

maturin is run as ``uvx --from maturin==1.16.0``. Android needs a Rust toolchain with the
Android targets (``rustup target add aarch64-linux-android armv7-linux-androideabi
x86_64-linux-android``), the NDK of the Android SDK and the CPython libraries ``flet build``
downloads into ``~/.flet/cache/python-build``.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = ROOT / "experiments/ledgermill"
OUT = ROOT / "build/ledgermill"
MATURIN = "maturin==1.16.0"
ANDROID_API = 24
ANDROID_PYTHON = "3.14"
ANDROID_TARGETS = {
    "arm64-v8a": ("aarch64-linux-android", "aarch64-linux-android", 64),
    "armeabi-v7a": ("armv7-linux-androideabi", "armv7a-linux-androideabi", 32),
    "x86_64": ("x86_64-linux-android", "x86_64-linux-android", 64),
}


def run(*args: str, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(args), flush=True)
    # Cargo reads .cargo/config.toml from the working directory, not the manifest's, so the
    # output folder is set here; it keeps build output out of the source tree.
    target = {"CARGO_TARGET_DIR": str(OUT / "target")}
    subprocess.run(args, cwd=ROOT, env=os.environ | target | (env or {}), check=True)


def maturin(*args: str, env: dict[str, str] | None = None) -> None:
    run(
        "uvx",
        "--from",
        MATURIN,
        "maturin",
        "build",
        "--release",
        "--manifest-path",
        str(EXPERIMENT / "binding/Cargo.toml"),
        *args,
        env=env,
    )


def unpack(wheel: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(target)


def build_host() -> None:
    out = OUT / "wheels/host"
    for old in out.glob("*.whl"):
        old.unlink()
    args = ["--out", str(out), "--interpreter", sys.executable]
    if sys.platform.startswith("linux"):
        args += ["--compatibility", "linux"]
    maturin(*args)
    (wheel,) = out.glob("*.whl")
    unpack(wheel, OUT / "site")
    run(
        "cargo",
        "build",
        "--release",
        "--manifest-path",
        str(EXPERIMENT / "Cargo.toml"),
        "-p",
        "ledgermill-native-bench",
    )
    print(f"host wheel: {wheel}\nunpacked: {OUT / 'site'}")


def android_ndk() -> Path:
    explicit = os.environ.get("ANDROID_NDK_HOME") or os.environ.get("ANDROID_NDK_ROOT")
    if explicit:
        return Path(explicit)
    sdk = Path(os.environ.get("ANDROID_HOME") or Path.home() / "Android/sdk")
    versions = sorted((sdk / "ndk").glob("*"), key=lambda path: path.name)
    if not versions:
        raise SystemExit(f"No Android NDK under {sdk / 'ndk'}; set ANDROID_NDK_HOME.")
    return versions[-1]


def android_python(abi: str) -> Path:
    """The directory holding Flet's ``libpython3.14.so`` for ``abi``, extracted once."""
    target = OUT / "pylib" / abi
    library = target / f"libpython{ANDROID_PYTHON}.so"
    if library.is_file():
        return target
    cache = Path.home() / ".flet/cache/python-build"
    bundles = sorted(cache.glob(f"v{ANDROID_PYTHON}.*/python-android-dart-*-{abi}.tar.gz"))
    if not bundles:
        raise SystemExit(
            f"No Flet CPython {ANDROID_PYTHON} bundle for {abi} in {cache}; run one "
            "`flet build apk` first or download it the same way."
        )
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(bundles[-1]) as archive:
        member = archive.getmember(f"./{library.name}")
        source = archive.extractfile(member)
        assert source is not None
        library.write_bytes(source.read())
    print(f"extracted {library} from {bundles[-1]}")
    return target


def build_android(abis: list[str]) -> None:
    host = "linux-x86_64" if sys.platform.startswith("linux") else "darwin-x86_64"
    bin_dir = android_ndk() / "toolchains/llvm/prebuilt" / host / "bin"
    out = OUT / "wheels/android"
    for abi in abis:
        target, clang_prefix, width = ANDROID_TARGETS[abi]
        python = android_python(abi)
        config = python / "pyo3.cfg"
        # PyO3 cannot read the Android CPython's sysconfig, so it is described explicitly.
        config.write_text(
            "implementation=CPython\nversion=3.13\nshared=true\nabi3=true\n"
            f"lib_name=python{ANDROID_PYTHON}\nlib_dir={python}\npointer_width={width}\n"
            "build_flags=\nsuppress_build_script_link_lines=false\n",
            encoding="utf-8",
        )
        clang = str(bin_dir / f"{clang_prefix}{ANDROID_API}-clang")
        variable = target.upper().replace("-", "_")
        env = {
            "PYO3_CONFIG_FILE": str(config),
            # maturin reads the API level from the linker name, which fails for armv7a.
            "ANDROID_API_LEVEL": str(ANDROID_API),
            f"CARGO_TARGET_{variable}_LINKER": clang,
            f"CC_{target.replace('-', '_')}": clang,
            f"AR_{target.replace('-', '_')}": str(bin_dir / "llvm-ar"),
        }
        maturin("--target", target, "--out", str(out), env=env)
    print(f"android wheels: {sorted(path.name for path in out.glob('*.whl'))}")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--android",
        nargs="*",
        choices=sorted(ANDROID_TARGETS),
        help="build Android wheels for these ABIs (all when none is named)",
    )
    parser.add_argument("--no-host", action="store_true", help="skip the host wheel")
    args = parser.parse_args()
    if not args.no_host:
        build_host()
    if args.android is not None:
        build_android(args.android or sorted(ANDROID_TARGETS))


if __name__ == "__main__":
    main()
