"""Stage and build the issue #104 Android probe APK (``uv run inv ledgermill-android-probe``).

The probe is its own app (bundle id ``dev.textmoney.ledgermillprobe``), so it never replaces
TextMoney on a phone. It bundles a copy of TextMoney's ``app`` package (for the current codec
and the domain model), synthetic ``perf-journal`` journals and the binding wheel, which
``flet build`` installs from ``build/ledgermill/wheels/android`` through ``PIP_FIND_LINKS``:
serious_python's pip inherits the environment, so no index or Flet setting is involved.

Run ``uv run inv ledgermill-build --android=<abis>`` first. The APK lands in
``build/ledgermill/apk/ledgermill-probe-<abis>.apk``. It runs the benchmark profile staged with
``--profile`` (see ``bench_worker.PROFILES``) and carries the reference digests of every journal.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "build/ledgermill"
STAGE = OUT / "android-probe"
JOURNAL_END = "2026-12-01"
PROFILES = ("tiny", "realistic", "large")
PYPROJECT = """[project]
name = "ledgermill-probe"
version = "0.0.1"
description = "Issue #104 Ledgermill Android probe (synthetic data only)"
requires-python = ">=3.13"
dependencies = [
    "flet==1.1.4",
    "autobean-refactor==0.3.1",
    "lark==1.3.1",
    "babel==2.18.0",
    "textmoney-ledgermill==0.0.0",
]

[tool.flet]
product = "Ledgermill probe"
org = "dev.textmoney"
bundle_id = "dev.textmoney.ledgermillprobe"
company = "TextMoney experiments"
build_number = 1

[tool.flet.app]
path = "src"
module = "main"
exclude = ["__pycache__"]

[tool.flet.android]
# The current codec's parsers and Babel open data files through __file__-relative paths.
extract_packages = ["autobean_refactor", "lark", "babel"]
"""


def journal(profile: str) -> Path:
    """A synthetic journal from ``tools.perf_journal``, generated once with a fixed end date."""
    target = OUT / "journals" / profile
    path = target / "journal/textmoney.beancount"
    if not path.is_file():
        env = os.environ | {"PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)])}
        subprocess.run(
            [
                sys.executable,
                "-m",
                "tools.perf_journal",
                "--target",
                str(target),
                "--profile",
                profile,
                "--icons",
                "none",
                "--end",
                JOURNAL_END,
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
    return path


def stage(profiles: list[str], profile: str) -> None:
    if STAGE.exists():
        shutil.rmtree(STAGE)
    source = STAGE / "src"
    shutil.copytree(
        ROOT / "src/app",
        source / "app",
        ignore=shutil.ignore_patterns("__pycache__", ".debug-mode", ".release.json"),
    )
    shutil.copy(ROOT / "experiments/ledgermill/android_probe/main.py", source / "main.py")
    shutil.copy(ROOT / "experiments/ledgermill/android_probe/bench_worker.py", source)
    shutil.copy(ROOT / "experiments/ledgermill/tools/bench_report.py", source)
    (source / "journals").mkdir()
    for name in profiles:
        shutil.copy(journal(name), source / "journals" / f"{name}.beancount")
    from conversion_bench import reference_digests

    expected = {name: reference_digests(name) for name in profiles}
    (source / "bench-config.json").write_text(
        json.dumps({"profile": profile, "journals": profiles, "expected": expected}, indent=2),
        encoding="utf-8",
    )
    (STAGE / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--arch", default="x86_64", help="comma-separated Android ABIs")
    parser.add_argument("--profiles", default=",".join(PROFILES), help="journals to bundle")
    parser.add_argument("--profile", default="standard", help="benchmark profile: standard|quick")
    parser.add_argument("--stage-only", action="store_true")
    args = parser.parse_args()
    wheels = OUT / "wheels/android"
    abis = args.arch.split(",")
    missing = [
        abi for abi in abis if not list(wheels.glob(f"*android_24_{abi.replace('-', '_')}.whl"))
    ]
    if missing:
        raise SystemExit(f"No binding wheel for {missing}; run inv ledgermill-build --android.")
    stage(args.profiles.split(","), args.profile)
    if args.stage_only:
        print(f"staged: {STAGE}")
        return
    flet = shutil.which("flet", path=str(Path(sys.executable).parent)) or "flet"
    arch = [item for abi in abis for item in ("--arch", abi)]
    subprocess.run(
        [flet, "build", "apk", "--yes", *arch],
        cwd=STAGE,
        env=os.environ | {"PIP_FIND_LINKS": str(wheels)},
        check=True,
    )
    # Restaging removes the stage folder, so each build is kept under its ABIs' name.
    kept = OUT / "apk"
    kept.mkdir(exist_ok=True)
    for apk in sorted((STAGE / "build/apk").glob("*.apk")):
        target = kept / f"ledgermill-probe-{'+'.join(abis)}.apk"
        shutil.copy2(apk, target)
        print(f"{target} {target.stat().st_size / 2**20:.1f} MiB")


if __name__ == "__main__":
    main()
