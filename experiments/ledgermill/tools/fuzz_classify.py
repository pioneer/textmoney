"""Classify the crashes and hangs a fuzz run reported, one input at a time.

``uv run python experiments/ledgermill/tools/fuzz_classify.py <summary.json>``, a file
``build/ledgermill/fuzz/<seed>/summary-<count>[-semantic].json`` written by the fuzzer.

The fuzzer restarts a worker that dies or stalls, so a problem input is only a candidate. This
replays each one alone, with and without the comparison against official Beancount, and for every
crash also loads the same text with Beancount alone. The verdict per input is one of:

* ``binding-crash``: dies without Beancount involved (a finding about the binding or Ledgermill);
* ``beancount-crash``: dies only with Beancount, which then also dies when run alone (the oracle
  segfaults, not the engine under test);
* ``slow``: finishes alone (its seconds are printed); the 30 s stall rule was too tight for a
  large generated input under parallel load;
* ``not-reproduced``: finishes quickly alone and does not crash.

Run it on a machine that stays awake: it times each replay on the wall clock. The report is
written next to the summary as ``<summary>-classified.json``.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FUZZ = Path(__file__).with_name("fuzz.py")
SEGFAULT = (-11, 139)
# The text goes through a file: fuzz inputs contain NUL bytes, which an argument cannot carry.
BEANCOUNT = (
    "import sys\nfrom beancount import loader\n"
    "loader.load_string(open(sys.argv[1], encoding='utf-8', errors='replace').read())"
)
SLOW_SECONDS = 3.0


def worker(seed: str, index: int, semantic: bool, workdir: Path) -> tuple[int, float]:
    command = [
        sys.executable, str(FUZZ), "--worker", "--seed", seed, "--start", str(index),
        "--end", str(index + 1), "--progress", str(workdir / "progress"),
        "--stderr", str(workdir / "stderr"), "--skip", "",
    ] + (["--semantic"] if semantic else [])  # fmt: skip
    started = time.monotonic()
    try:
        run = subprocess.run(
            command,
            capture_output=True,
            timeout=600,
            env=dict(os.environ, PYTHONPATH=f"{ROOT / 'src'}:{ROOT}"),
        )
        return run.returncode, time.monotonic() - started
    except subprocess.TimeoutExpired:
        return -999, 600.0


def input_text(seed: str, index: int) -> str:
    run = subprocess.run(
        [sys.executable, str(FUZZ), "--replay", f"{seed}:{index}"],
        capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=f"{ROOT / 'src'}:{ROOT}"),
    )  # fmt: skip
    return run.stdout.split("\n", 1)[1]


def main() -> int:
    summary_path = Path(sys.argv[1])
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    seed = summary["seed"]
    problems = sorted(
        (event["kind"].split()[0], event["index"])
        for event in summary["events"]
        if event["kind"].split()[0] in {"crash", "hang"}
    )
    workdir = summary_path.parent / "classify"
    workdir.mkdir(exist_ok=True)
    results = []
    for kind, index in problems:
        robust, robust_seconds = worker(seed, index, False, workdir)
        semantic, semantic_seconds = worker(seed, index, True, workdir)
        verdict = "not-reproduced"
        if robust in SEGFAULT or robust < 0:
            verdict = "binding-crash"
        elif semantic in SEGFAULT or semantic < 0:
            sample = workdir / f"{seed}-{index}.beancount"
            sample.write_text(input_text(seed, index), encoding="utf-8", errors="replace")
            alone = subprocess.run(
                [sys.executable, "-c", BEANCOUNT, str(sample)],
                capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)),
            ).returncode  # fmt: skip
            verdict = "beancount-crash" if alone in SEGFAULT or alone < 0 else "binding-crash"
        elif max(robust_seconds, semantic_seconds) > SLOW_SECONDS:
            verdict = "slow"
        results.append(
            {
                "reported": kind,
                "index": index,
                "verdict": verdict,
                "robustness": [robust, round(robust_seconds, 1)],
                "semantic": [semantic, round(semantic_seconds, 1)],
            }
        )
        print(
            f"{seed}:{index} reported {kind}: {verdict} "
            f"({robust_seconds:.1f}s / {semantic_seconds:.1f}s)",
            flush=True,
        )
    target = summary_path.with_name(summary_path.stem + "-classified.json")
    target.write_text(json.dumps(results, indent=2), encoding="utf-8")
    counts: dict[str, int] = {}
    for result in results:
        counts[result["verdict"]] = counts.get(result["verdict"], 0) + 1
    print(json.dumps({"problems": len(results), "verdicts": counts, "written": str(target)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
