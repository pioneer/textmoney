# Issue #104 Ledgermill experiment: handoff

Status on 2026-12-16, after the first next step of REVIEW.md (README, "Phase 3 follow-up");
sections 1, 7 and 8 below are updated for it, the rest describes the end of phase 2. This document is for whoever continues the experiment and for whoever
reviews it before the final recommendation on issue #104. Read [README.md](README.md) first.
It holds the measured numbers. This file holds the state of the work, the rules, the decisions
and what is left.

## 1. State

- Issue #104 status is **In progress**. Nothing is committed or pushed. No comment has been
  posted on the issue. A draft results comment is in the git-ignored
  `build/notes/issue-104-ledgermill-comment-draft.md` (maintainer machine only). It was rewritten
  after the review and waits for the maintainer's approval.
- **Phase 1** ran experiments 1–8 of the first brief. **Phase 2** (this handoff) ran five
  engineering experiments: Rust-side conversion (variant E), Android rebuild, a reproducible
  device benchmark, editing coverage and fuzzing. README section "Phase 2" has every number.
  The final recommendation is in [REVIEW.md](REVIEW.md).
- **Phase 3 follow-up (2026-12-16).** Done: Beancount mode forced for every file name; both
  passes, the row builder and `parse_syntax` on 64 MiB threads, sequential, `parallel` removed
  everywhere; links refused as metadata values; a `RecursionError` leak in the codecs fixed;
  fuzzer runs on a 1 MiB thread with a long-chain case (seed 108 clean); host wheel, Android
  wheels and both APKs rebuilt and verified (43 and 28 checks); desktop and emulator
  benchmarks rerun, including edits. REVIEW.md conditions 1 and 2 are met in the experiment;
  the recommendation is unchanged. **Phone run done:** Motorola Signature, arm64, Android 17: E is 8.9× (realistic, 0.34 s) and
  14.0× (large, 5.2 s) faster than A, edits 8–37×, ledgers identical, smoke checks ok (README,
  "Phone result"). **Windows CI done:** `.github/workflows/ledgermill-experiment.yml` is green on
  `windows-latest` and `ubuntu-latest` (175 tests each, run 49700039152). Since then the maintainer fixed #124 in production (commit bf14745) and decided
  to use the MPL-2.0 `lazy_format` crate unmodified (ship its notice with the app). The x86_64 APK now carries the `quick` profile, the arm
  APK `standard`. Nothing is committed, pushed or posted.
- **Phase 2 outcome in three lines (before the follow-up; the parallel/emulator finding is now
  fixed by running the passes sequentially).** On desktop E loads the large journal in 1.58 s (C 3.13 s,
  A 37.2 s) with identical domain objects. On the Android emulator E is no faster than C
  because the two native passes run 2× slower in parallel than one after the other.
  The physical-phone run was pending then; it is done now (see the follow-up bullet above).
- **Checks.** `uv run inv check` passed at the end of this phase, run once in the background after the last code change: format-check, Ruff, Pyright on all three platforms (0 errors), 4,578 tests passed, 1 skipped (a Windows-only test). The experiment tests run because the host binding was built; without it they are skipped. The final APKs were rebuilt after that change and verified (`verify_apk.py`: 28 and 43 checks, 0 failures) and the emulator run in the README used them.
- No emulator or fuzz process is left running. The Android emulator was stopped with
  `adb emu kill` (again after the follow-up run); no physical phone was used.
- The experiment stays isolated: nothing under `src/` imports `textmoney_ledgermill`, and the
  production editor and domain code are untouched. `codec.py` got one helper (`iso_date`).

## 2. Rules that bound this work

From the issue brief and `AGENTS.md`; they apply to every follow-up task:

- Beancount stays the only journal format. One production engine on all five platforms. No GPL
  code in the shipped runtime. Official Beancount and RustLedger are development oracles only.
- Ledgermill is a candidate, not selected. Use it unmodified from crates.io with exact pins.
  No fork, no patches, no upstream contact, no reliance on unreleased or promised upstream
  features. A fork stays a contingency.
- The experiment stays isolated and removable (see the README's first paragraph). It is not a
  production dependency: the app must not import `textmoney_ledgermill`. No production
  migration, no editor replacement, no journal format change, no licence choice, no
  multi-engine architecture.
- Never ignore an unsupported construct silently. Never show balances that may be wrong as
  authoritative. Never run arbitrary plugin code. Do not copy GPL implementations (Beancount,
  hledger) when closing gaps.
- Do not change test expectations to make Ledgermill pass.
- Synthetic data only; no private journals in the repository, issues or logs. Do not commit
  generated binaries, wheels, APKs or large journals (they live in `build/ledgermill/`).
- `uv run inv …` is the only task runner. Run affected tests while working; finish with
  `uv run inv check` in the background with a log under `/tmp`.
- Never claim a device result that was not run on that device. Emulator is not phone.

## 3. Accounting correctness and source preservation

These are acceptance requirements for any engine path, and what the tests check:

1. **Exact decimals.** Numbers cross the Rust/Python boundary as decimal text and become
   `Decimal`. Never `float`. Arithmetic expressions are evaluated with Beancount's 28-digit
   context in Python because the parser rounds `(10/3)` to the operands' precision
   (`textmoney_ledgermill.number`).
2. **Oracle agreement.** Balances must equal official Beancount 3.2.3 per account and currency,
   exactly. Any construct whose result differs from Beancount without an error is a blocker
   for that construct (today: same-date lot booking under FIFO/LIFO).
3. **Refuse, never guess.** Any Ledgermill error finding, parse failure or Rust panic blocks
   loading. The message names the line, the code, says the original bytes are preserved and
   that saving is blocked (`LedgermillCodec._raise`). Warnings are kept, not dropped.
4. **Same domain model.** `LedgermillCodec.parse(text)` must equal `JournalCodec.parse(text)`
   field for field, including transaction ids (`source-{index}-line-{line}`, where the line
   skips back over column-0 comment lines exactly like autobean) and error messages.
5. **Byte preservation.** An edit changes only the edited directive's owned region (header
   line plus following indented non-blank lines). Every other byte stays identical, CRLF and
   LF alike. Deleting a directive keeps its comments (moved to column 0).
6. **Identity is not file and line.** A reference carries the file's sha256 and the exact
   directive bytes. If the file changed, the edit re-anchors only when those bytes occur
   exactly once, otherwise `ConflictError`. Writing re-checks the on-disk bytes, then writes a
   temporary file, fsyncs it and replaces the original atomically.
7. **Pre-existing versus new findings.** The candidate journal is fully re-checked after every
   edit. Findings already present before the edit do not block it; new ones do.
8. **Valid output.** Every journal the editor writes must pass bean-check (tests do this).

## 4. Completed experiments and evidence

Numbers are in the README; evidence files are git-ignored under `build/ledgermill/`.

| # | Experiment | Result | Evidence |
| --- | --- | --- | --- |
| 1 | Reproducible setup | Invoke tasks, exact pins, deterministic journals (sha256 identical on regeneration) | `tasks.py`, `Cargo.lock`, README |
| 2 | Compatibility | fixture exact; probes 36 same / 17 rejected / 1 accepted-but-different / 1 diagnostic-only / 1 missed (`document` file check); random 997/1,000 same, 3 = same-date lots; shadow suite 4,477 passed, 8 disagreements, all where today's engine is laxer than bean-check; fuzz 20,000 inputs, 6 panics in one parser line, now contained | `uv run inv check-compat --probes`, `random/`, `shadow.jsonl` |
| 3 | PyO3 binding | builds; GIL released; parallel second parse for spans and metadata; codec equals current engine on all journals | `tests/test_ledgermill_experiment.py` |
| 4 | Packaging | Linux wheel; Android wheels for 3 ABIs; x86_64 APK run on emulator; arm64+armv7 APK built, **not run**; macOS `cargo check` only; Windows and iOS blocked by missing SDKs | `wheels/`, `apk/`, `android-emulator-x86_64.json` |
| 5 | Span editing | `SpanEditor` delete/replace/insert/edit with revision checks, atomic writes, finding comparison | tests, README |
| 6 | Performance | desktop: targets met (load 6.8–12.7×, large edits 14–29×, memory halved, tiny not slower); emulator: 3.5–3.7× on realistic/large, target missed | `bench-*.json`, README |
| 7 | Gaps | table in README | README |
| 8 | Dependencies | cargo-deny: only `lazy_format` (MPL-2.0) fails the licence policy; advisories, bans, sources pass | `deny.toml` |

## 5. Files

New (all untracked):

- `experiments/ledgermill/`: `Cargo.toml`, `Cargo.lock`, `.cargo/config.toml`, `.gitignore`,
  `deny.toml`, `README.md`, this file.
- `binding/` (`Cargo.toml`, `pyproject.toml`, `src/lib.rs`, `src/rows.rs`): the PyO3 module.
  `rows.rs` is phase-2 code: it builds flat transaction rows in Rust. `python/textmoney_ledgermill/`
  holds `__init__.py`, `_native.pyi`, `codec.py` (variant C, the baseline binding),
  `codec_rows.py` (variant E, the Rust-built-rows codec) and `editing.py`.
- `native/` (`Cargo.toml`, `src/main.rs`): variant B benchmark binary.
- `tools/`: `binding.py`, `build.py`, `android_probe.py`, `engine_bench.py`, `probe_matrix.py`,
  `random_journals.py`, `shadow_plugin.py`; phase 2: `conversion_bench.py` (desktop driver),
  `bench_report.py` (Markdown renderer), `device_bench.py` (adb driver), `verify_apk.py`
  (APK content check), `fuzz.py` (robustness and semantic fuzzer).
- `android_probe/`: `main.py` (the Flet benchmark app) and `bench_worker.py` (one measured run
  per process, schema `ledgermill-bench/2`).
- `probes/*.beancount`: 55 probes plus `include-part.beancount`.
- `tests/test_ledgermill_experiment.py` (variants C and E, 50 tests), `tests/test_ledgermill_editing.py`
  (59 `SpanEditor` workflow tests) and `tests/test_ledgermill_bench_tools.py` (benchmark tooling).
  All are skipped when the binding is not built.

Modified (tracked):

- `tasks.py`: tasks `ledgermill-build`, `ledgermill-android-probe` (`--profile`), `ledgermill-shadow`,
  `engine-bench`, `conversion-bench`, `ledgermill-device-bench`, `ledgermill-fuzz`;
  `check-compat --probes`.
- `tools/check_compat.py`: optional, never-required Ledgermill posting comparison;
  `--probes`; disables Beancount/RustLedger load caches for the run (RustLedger 0.25 otherwise
  writes `.compatibility.beancount.cache` into `tests/fixtures`).
- `pyproject.toml`: Pyright includes `experiments` and the binding's Python path.
- `docs/beancount-compatibility.md`, `docs/testing.md`: short pointers to the experiment.

Git-ignored notes: `build/notes/issue-104-engines-and-formats.md` (section 19 corrects the
earlier research), `build/notes/issue-104-engine-research.md`, the comment draft.

## 6. Reproduction

Prerequisites on Linux:

- Rust 1.100+ as `/usr/bin/cargo` (Arch package) or rustup.
- For Android: Rust targets `aarch64-linux-android`, `armv7-linux-androideabi` and
  `x86_64-linux-android`; the Android SDK at `~/Android/sdk` with NDK 28.2.13676358; and
  Flet's CPython cache, which any `flet build apk` creates.
- For the oracle comparisons: RustLedger (`rledger`), hledger and Ledger, all optional.

This phase used a throwaway rustup in the session scratchpad for the cross targets, so the
system toolchain stayed untouched. Recreate it like this:

```sh
T=$PWD/build/toolchain   # git-ignored
curl -sSfLO https://static.rust-lang.org/rustup/dist/x86_64-unknown-linux-gnu/rustup-init  # check its .sha256
CARGO_HOME=$T/cargo RUSTUP_HOME=$T/rustup sh -c 'chmod +x rustup-init && ./rustup-init -y \
  --no-modify-path --profile minimal --default-toolchain 1.100.0 \
  --target aarch64-linux-android,armv7-linux-androideabi,x86_64-linux-android,x86_64-pc-windows-msvc,aarch64-apple-darwin,aarch64-apple-ios'
export CARGO_HOME=$T/cargo RUSTUP_HOME=$T/rustup RUSTUP_AUTO_INSTALL=0 PATH=$T/cargo/bin:$PATH
export ANDROID_HOME=$HOME/Android/sdk                   # then run the tasks below
# Trap: running $T/cargo/bin/rustc without RUSTUP_HOME makes rustup install a toolchain into ~/.rustup.
```

Commands (all outputs under `build/ledgermill/`):

```sh
uv run inv ledgermill-build [--android=all|arm64-v8a,...]
uv run pytest tests/test_ledgermill_experiment.py
uv run inv check-compat --probes
uv run inv ledgermill-shadow
uv run python experiments/ledgermill/tools/random_journals.py --count 1000 --seed 104
for p in tiny realistic large; do
  uv run inv perf-journal --profile $p --end 2026-12-01 --target build/ledgermill/journals/$p
done
uv run inv engine-bench --journals build/ledgermill/journals/tiny/journal/textmoney.beancount,build/ledgermill/journals/realistic/journal/textmoney.beancount,build/ledgermill/journals/large/journal/textmoney.beancount
uv run inv conversion-bench --profile standard --kind desktop   # variants A, C, E; JSON under build/ledgermill/
uv run inv ledgermill-android-probe --arch x86_64            # or arm64-v8a,armeabi-v7a; --profile quick|standard
uv run python experiments/ledgermill/tools/verify_apk.py     # APK libraries == wheel libraries
uv run inv ledgermill-device-bench [--allow-emulator]        # adb; PENDING when no authorised device
uv run inv ledgermill-fuzz --count 100000 --seed 104 [--semantic]
uv run pytest tests/test_ledgermill_editing.py tests/test_ledgermill_bench_tools.py
(cd experiments/ledgermill && cargo deny check)              # cargo-deny 0.22.3
```

Android emulator run (the one used for the README numbers):

```sh
export ANDROID_HOME=~/Android/sdk
echo no | $ANDROID_HOME/cmdline-tools/latest/bin/avdmanager create avd -n ledgermill-probe \
  -k 'system-images;android-35;google_apis;x86_64'
$ANDROID_HOME/emulator/emulator -avd ledgermill-probe -no-window -no-audio -no-boot-anim \
  -gpu swiftshader_indirect -memory 4096 -no-snapshot &
adb wait-for-device
adb install -r build/ledgermill/apk/ledgermill-probe-x86_64.apk
adb shell am start -W -n dev.textmoney.ledgermillprobe/.MainActivity
adb logcat -d -s 'flet.python' | grep LEDGERMILL_PROBE      # quote the tag in zsh
adb -s emulator-5554 emu kill
```

Phone run: README, "Android device test".

## 7. Known failures and what was tried

| Problem | Cause | Resolution |
| --- | --- | --- |
| `cargo fmt` silently installed a 1.5 GB rustup toolchain | `~/.cargo/bin` rustup proxies shadow `/usr/bin` cargo subcommands | toolchain removed; call `/usr/bin/rustfmt --edition 2024` and `/usr/bin/cargo-clippy clippy` directly |
| maturin wrote a 1.2 GB `experiments/ledgermill/target` | Cargo reads `.cargo/config.toml` from the working directory, not the manifest | `build.py` sets `CARGO_TARGET_DIR`; `.gitignore` covers `/target/` |
| maturin Android: no sysconfig; armv7 "Failed to determine Android API level" | cross builds have no target interpreter | PyO3 config file pointing at Flet's `libpython3.14.so`; `ANDROID_API_LEVEL=24` |
| Parser panics (`types.rs:1701` on non-ASCII currency in an option; `(1 / 0)`) | upstream parser bugs | `catch_unwind` in both passes; reported as `engine-panic` error; tested |
| Expression `(10/3)` gives `3` | parser rounds to operand precision | binding returns `=`-prefixed expression text; Python evaluates it |
| Metadata, tag and link order random | parser stores them in hash maps | sorted by span in the binding |
| Transaction ids off by comment lines | autobean attaches leading comments to the directive | `identity_line()` walks back over column-0 comments |
| Windows `cargo check` fails in `stacker`/`psm` | C parts need `windows.h` (Windows SDK) | not solved on Linux; needs a Windows runner |
| iOS `cargo check` fails in `psm` | needs `xcrun` (Xcode) | not solved; needs macOS |
| `.<name>.beancount.cache` files appear next to journals | RustLedger 0.25 writes a load cache (honours `BEANCOUNT_DISABLE_LOAD_CACHE`) | the comparison tools set that variable; earlier RustLedger timings in the first benchmark run were cached and were re-measured |
| Benchmark edit cycle failed on tiny | fixed date before the account's open date | edits use the latest transaction date |
| Logcat wait loop never matched | zsh globbed an unquoted `flet.python:*` | quote the filter |
| Docker image for cargo-deny missing | no official image | release binary 0.22.3, sha256 verified |
| Throwaway toolchain's `rustc` installed a toolchain into `~/.rustup` | run without `RUSTUP_HOME` | removed that one toolchain; always export `CARGO_HOME`, `RUSTUP_HOME`, `RUSTUP_AUTO_INSTALL=0` |
| Rebuilt APK would crash on start | `stage()` reused the loop variable `profile` and wrote `large` as the profile | fixed; regression test; `verify_apk.py` reports the profile |
| First emulator run failed "A, C and E build the same ledger" | the smoke journal had an inferred posting, which E correctly sends to the reference path | journal gets explicit amounts; run 1 kept as `emulator-run1-smoke-journal-defect.json` |
| SIGSEGV on a flat expression of 9,027 or more terms (fuzz) | the syntax pass recursed on a 2 MiB thread stack | 64 MiB stack, `MAX_LINE` 256 KiB refusal (`input-refused`), tests, device smoke checks. **Fixed in the follow-up** for the engine pass, the row builder and `parse_syntax` too (REVIEW.md, finding 2) |
| `ValueError: year 0` from both codecs on `0000-01-01` (fuzz) | the engine accepts a date `datetime` cannot hold | `iso_date()` raises `LedgerError` |
| Different first syntax error between runs (fuzz, E ≠ C once) | upstream reports unbalanced `pushtag` in hash order | errors sorted by position in the binding |
| Fuzz "crashes" (19 + 3) in `--semantic` runs | Beancount 3.2.3's own `load_string` segfaults, e.g. on `2026-1-5priceR (1/0)SD` | not our code; `fuzz_classify.py` proves it by loading with Beancount alone |
| Fuzz "hangs" (49 + 4) | 30,000-transaction generated journals take up to 55 s under a 30 s stall rule | stall rule 180 s; classifier verdict `slow` |
| A timed run during a closed laptop lid | the machine suspended; wall-clock timing and timeouts were meaningless | the earlier runs finished before the suspend; later runs hold `systemd-inhibit --what=sleep:handle-lid-switch` |
| E no faster than C on the emulator | the engine and the syntax pass take 2.5–3 s each alone but 13–21 s side by side (5.8–7 s one after the other) | passes now always sequential (follow-up): E large 6.2 s, A 66.4 s on the emulator; cause of the side-by-side slowdown still unknown |

Pre-existing TextMoney issues found (not fixed, outside scope; report to the maintainer):

- Deleting a transaction whose indented comment follows a blank line leaves an orphaned
  indented comment; bean-check rejects the journal (`tests/test_incoming.py` delete case).
- The current engine accepts `-90 EUR @@ 100 USD`, which Beancount 3.2.3 rejects
  (`probes/price-negative-total.beancount`).
- The current engine accepts an indented comment after a column-0 comment and a note before
  its account opens; bean-check rejects both.
- Production domain code rebuilds the account set on every call of `_infer_transaction_kind`
  and `cashflow_details`, and `Ledger.balances()` sorts with `datetime.fromisoformat`: about a
  third of the remaining load time on the desktop (observed, not changed).

## 8. Remaining work

### Routine (implementation, packaging, testing, benchmarking)

Done in phase 2: Rust-side conversion prototype (E), benchmark hygiene (one process per run,
at least 5 desktop runs, medians and spread), edit coverage (59 tests, 21 workflows), rebuilt
Android wheels and APKs, 330,000 fuzz inputs. What is left:

1. **Phone measurement.** `adb devices`, then `uv run inv ledgermill-device-bench`
   (standard profile, about 40 minutes). It installs the arm64+armv7 APK, runs the smoke checks and
   the plan, and writes `build/ledgermill/device-<model>-<time>.json` and a Markdown report that
   includes the parallel versus sequential native call. If the phone is 64-bit only, armv7
   stays untested: say so. **Done 2026-12-16** on one arm64-only phone; armv7 is untested.
2. **Windows build.** Add a manual or experiment-only CI job (Windows runner, Rust 1.100,
   `uvx --from maturin==1.16.0 maturin build --release -m experiments/ledgermill/binding/Cargo.toml`),
   then run `tests/test_ledgermill_experiment.py` and the codec parity there. Do not make it
   part of required CI. Pushing needs the maintainer's permission.
3. **macOS/iOS evidence.** Same on a macOS runner if one is approved; otherwise keep
   "compile check only".
4. ~~Decide the native schedule~~ Settled: sequential everywhere (REVIEW.md, answer 10); the
   `parallel` option no longer exists.
5. **Move the rest of the conversion into Rust** if the phone makes it worthwhile: accounts,
   budgets, prices, pragmas (about 3 % of the large load) and the account-set hoisting in the
   production domain code. Arithmetic expressions and inferred amounts still fall back.
6. **Longer fuzz batches** after any change to `lib.rs` or `rows.rs`
   (`uv run inv ledgermill-fuzz --count 100000 --seed <new> --semantic`, then
   `fuzz_classify.py`). Seeds 104–107 are used.
7. **Characterise the 26 false `parse-error` refusals** (Ledgermill refuses what Beancount accepts)
   found in seed 107; only counted, not reduced.
8. Keep `uv run inv check` green and the experiment removable.

### Needs architectural judgement

1. Is **conditional go** right, or is the fallback (current engine plus a faster parser for
   spans) the better risk given one upstream developer and no API stability?
2. **Phone performance**: what is acceptable if the phone shows less than 5× after the Rust
   conversion? Is 5× on load enough when edits are 14–29× faster?
3. **The same-date lot defect**: keep lot booking refused permanently, fix it in a fork, or
   implement booking on our side? This decides whether lot features (#105-type work) can use
   Ledgermill at all.
4. **MPL-2.0 `lazy_format`** (**decided 2026-12-16: accepted, unmodified**): accept (file-level copyleft, unmodified) or replace, which
   implies forking the parser.
5. **Where the engine boundary sits.** `JournalCodec.parse → Ledger` is enough for loading.
   Editing needs spans and revisions, which the domain model does not carry. Options: an
   infrastructure-level edit service next to the codec, or domain ids that carry source
   identity. This affects the source view (#108) and multi-file journals (#106).
6. **Two parses.** The binding parses twice to get spans and metadata. Accept it, build our
   own crate on the parser fork's public API, or fork Ledgermill to expose spans?
7. **Gap ownership.** `include`, tolerance options and validation plugins must be written on our
   side (clean room). Decide which are needed before migration and which can wait while those
   journals are refused.
8. **Diagnostics.** The parser stops at the first syntax error. Is that acceptable for the
   source view, or is error recovery required?
9. **Fallback trigger.** Which measurable result should end the Ledgermill path (for example a
   new accepted-but-different construct in core features, or a phone result under a threshold)?

### New in phase 2 (also for the architectural review)

10. **Parallel or sequential native passes.** The desktop hides the second parse behind
    Ledgermill's own time; the emulator (4 vCPUs) shows 13–21 s parallel against 5.8–7 s sequential
    on the large journal (five runs). Do you want one schedule, or a per-platform default decided by the
    phone run? Is a 2× native effect on a device worth a second code path?
11. **Is the emulator a valid proxy at all?** Phase 1 and 2 both show it behaving unlike the host
    in ways we could not explain. If the phone agrees with the emulator, the main cost is
    Ledgermill plus the syntax pass themselves, and only removing the second parse (own crate or
    upstream API) helps further. Is that the point to fork or extend?
12. **Parser leniency.** Ledgermill accepts inputs Beancount rejects (a link as a metadata value,
    year-0 dates, undeclared account roots, a `document` file that does not exist) and refuses a
    few that Beancount accepts (26 `parse-error` per 30,000 inputs, `{{` forms, `AVERAGE`). Is
    "accept exactly what Beancount accepts" a requirement, or is it enough that valid TextMoney
    journals load identically?
13. **The refusal limit.** Lines over 256 KiB are refused (stack safety for the parser's
    recursion). Is that acceptable as a documented limit?
14. **Editing byte parity.** `SpanEditor` matches the current editor byte for byte in 26 of 42
    replays and differs only in blank-line spacing in the other 16. Is blank-line parity needed,
    or is "same directives, same bytes elsewhere" the contract?
15. **Fuzzing in CI.** The fuzzer found a SIGSEGV on its first 300 inputs. Should a short seeded
    run (a few thousand inputs, about a minute) join the optional experiment tests?

## 9. Answers

[REVIEW.md](REVIEW.md) answers every numbered question in section 8, gives the recommendation
(conditional go, with six conditions) and lists the next steps. Where it differs from this file,
REVIEW.md is right.
