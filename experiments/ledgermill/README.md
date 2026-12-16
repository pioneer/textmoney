# Ledgermill feasibility experiments (issue #104)

This folder holds an isolated experiment. It tests whether
[Ledgermill](https://crates.io/crates/ledgermill), a permissively licensed Rust Beancount
engine, could become TextMoney's single accounting engine on every platform. Nothing here is
imported by the app, and nothing here is a runtime dependency. Deleting the folder, the
`ledgermill-*`/`engine-bench` tasks in `tasks.py`, the optional Ledgermill check in
`tools/check_compat.py`, `tests/test_ledgermill_experiment.py`, `tests/test_ledgermill_editing.py`,
`tests/test_ledgermill_bench_tools.py` and the Pyright paths in `pyproject.toml` removes it
completely.

Ledgermill is used unmodified from crates.io. There is no fork and no patch.

## Pinned versions

| Component | Version |
| --- | --- |
| ledgermill | 0.3.0 (crates.io, `=` pin, `Cargo.lock`) |
| ledgermill-beancount-parser (lib `beancount_parser_lima`) | 0.16.4 |
| ledgermill-beancount-booking | 0.10.6 |
| PyO3 | 0.30.1, `abi3-py313` |
| maturin | 1.16.0 (run through `uvx`, not a project dependency) |
| Rust | 1.100.0 |
| Android NDK | 28.2.13676358, API level 24 |
| Flet / Android CPython | 1.1.4 / 3.14.10 |
| cargo-deny | 0.22.3 (release binary) |
| Oracles | Beancount 3.2.3, RustLedger 0.25.0 on this machine (dev-only; CI pins 0.24.0) |

## Layout

| Path | Purpose |
| --- | --- |
| `binding/` | PyO3 extension `textmoney_ledgermill._native` plus Python helpers |
| `binding/python/textmoney_ledgermill/codec.py` | `LedgermillCodec`: Ledgermill to TextMoney's domain `Ledger` (variant C) |
| `binding/python/textmoney_ledgermill/codec_rows.py` | `LedgermillRowsCodec`: the Rust-built-rows codec (variant E), falls back to C visibly |
| `binding/src/rows.rs` | row building in Rust: ids, `time`, decimal places, Python tuples (Phase 2) |
| `binding/python/textmoney_ledgermill/editing.py` | `SpanEditor`: source-preserving edits (variant D) |
| `native/` | `ledgermill-native-bench`, Ledgermill with no Python (variant B) |
| `probes/` | 55 small synthetic probe journals, one construct each (plus one included part) |
| `tools/build.py` | host and Android wheel builds |
| `tools/probe_matrix.py` | classify each probe against Beancount and RustLedger |
| `tools/random_journals.py` | seeded random differential journals |
| `tools/shadow_plugin.py` | pytest plugin: re-parse every test journal with Ledgermill |
| `tools/engine_bench.py` | variant A–D timings and balance cross-check |
| `tools/android_probe.py`, `android_probe/` | isolated Flet benchmark app for Android (`main.py`) and its one-run worker (`bench_worker.py`) |
| `tools/conversion_bench.py`, `tools/bench_report.py` | desktop benchmark driver and the Markdown report shared with the device run |
| `tools/device_bench.py` | adb driver: install, run, collect logcat, JSON, report; pending message without a device |
| `tools/verify_apk.py` | checks an APK holds the freshly built libraries and sources |
| `tools/fuzz.py`, `tools/fuzz_classify.py` | seeded fuzzer (robustness and semantic) and the crash/hang classifier |
| `deny.toml` | cargo-deny licence, source and advisory policy |

Every output goes to the ignored `build/ledgermill/` folder (Cargo target, wheels, unpacked
site, journals, APKs, JSON results).

## Reproducing

Rust 1.100 or later is required. Android builds also need the NDK under
`$ANDROID_HOME/ndk/28.2.13676358`, the rustup targets `aarch64-linux-android`,
`armv7-linux-androideabi` and `x86_64-linux-android`, and Flet's Android Python cache
(`~/.flet/cache/python-build/v3.14.*`, created by any `flet build apk`).

```sh
uv run inv ledgermill-build                       # host wheel, site and native benchmark
uv run inv ledgermill-build --android=all         # plus Android wheels per ABI
uv run pytest tests/test_ledgermill_experiment.py # skipped when the binding is not built
uv run inv check-compat --probes                  # fixture parity plus the probe matrix
uv run inv ledgermill-shadow                      # whole test suite with Ledgermill shadowing
uv run python experiments/ledgermill/tools/random_journals.py --count 1000 --seed 104
for p in tiny realistic large; do
  uv run inv perf-journal --profile $p --end 2026-12-01 --target build/ledgermill/journals/$p
done
uv run inv engine-bench --journals build/ledgermill/journals/tiny/journal/textmoney.beancount,build/ledgermill/journals/realistic/journal/textmoney.beancount,build/ledgermill/journals/large/journal/textmoney.beancount
uv run inv ledgermill-android-probe --arch arm64-v8a,armeabi-v7a [--profile quick]
(cd experiments/ledgermill && cargo deny check)

# Phase 2
uv run inv conversion-bench --profile standard --kind desktop     # A, C and E; JSON in build/ledgermill/
uv run pytest tests/test_ledgermill_editing.py tests/test_ledgermill_bench_tools.py
uv run python experiments/ledgermill/tools/verify_apk.py build/ledgermill/apk/<name>.apk
uv run inv ledgermill-device-bench [--allow-emulator]             # phone (or emulator) run over adb
uv run inv ledgermill-fuzz --count 100000 --seed 105 --semantic   # also --replay/--reduce SEED:INDEX
uv run python experiments/ledgermill/tools/fuzz_classify.py build/ledgermill/fuzz/105/summary-100000-semantic.json
```

Android builds need a rustup with the three Android targets. This machine's system Rust has
none, so a throwaway one lives in `build/toolchain`; set `CARGO_HOME`, `RUSTUP_HOME`,
`RUSTUP_AUTO_INSTALL=0` and `ANDROID_HOME` first (HANDOFF.md, section 6, has the commands). Running
that toolchain's `rustc` without `RUSTUP_HOME` makes rustup install a toolchain into `~/.rustup`.
Long timed runs need a machine that stays awake: wrap them in `systemd-inhibit
--what=sleep:handle-lid-switch`.

The perf journals regenerate byte for byte (sha256 checked against an earlier run).

### Android device test (for the maintainer)

The probe APK is the benchmark app described under "Experiment 3: reproducible device benchmark"
below. One command installs it, runs it and collects the result:

```sh
adb devices                                  # the phone must be listed as `device`
uv run inv ledgermill-device-bench           # standard profile: about 40 minutes on a phone
```

To install and watch by hand: `adb install -r 'build/ledgermill/apk/ledgermill-probe-arm64-v8a+armeabi-v7a.apk'`,
then `adb logcat -s 'flet.python' | grep LEDGERMILL_BENCH`. To force the armv7 libraries on a
64-bit phone, install with `adb install -r --abi armeabi-v7a …`. A failure prints
`LEDGERMILL_BENCH_FAILED` with a traceback.

## Results

### Experiment 2: compatibility

**Fixture parity.** `check-compat` passes for Ledgermill. It produces the same 35 posting rows
and 12 balances as official Beancount, exactly.

**Probe matrix** (55 probes and the compatibility fixture; official Beancount 3.2.3 is the
oracle; RustLedger 0.25.0 is shown for reference):

| Class | Ledgermill | Constructs |
| --- | --- | --- |
| Same result | 36 | transactions, costs and prices, pad/balance, tolerances from numbers, arithmetic, tags/links/metadata, notes, events, queries, custom, push/pop tag and meta, CRLF, Unicode names, `auto_accounts`, `implicit_prices` |
| Explicitly rejected | 17 | `include`; AVERAGE booking; options `inferred_tolerance_default`, `inferred_tolerance_multiplier`, `infer_tolerance_from_cost`, unknown options; plugins `check_closing`, `check_commodity`, `close_tree`, `leafonly`, `noduplicates`, `nounused`, `onecommodity`, `sellgains`, `unique_prices`, plugins with config strings, third-party plugins |
| Missed error | 1 | `document` with a missing file (Ledgermill has no file-system access, by design) |
| Accepted but different | 1 | same-date lots under FIFO/LIFO (below) |
| Different diagnostic only | 1 | BOM: both reject it, on different lines |

`include` is the one rejection that the binding can work around today. The experiment's
source provider inlines included files, and then the result equals Beancount's. Production use
would need real multi-file spans.

Ledgermill 0.3.0 runs exactly two plugins, `auto_accounts` and `implicit_prices`; four more
exist only on its unreleased main branch. RustLedger accepts a BOM and a negative `@@` total
that Beancount rejects, so it is not a perfect oracle either. TextMoney's current engine
also accepts that negative `@@` total (`probes/price-negative-total.beancount`), while
Beancount and Ledgermill reject it. This is a pre-existing difference, not caused by
Ledgermill.

**Random differential.** 1,000 seeded journals (seed 104; about 40% valid, the rest carry
injected errors): 997 identical to Beancount, 3 different. All 3 are the same defect:

> **Accepted but different (blocker for lot booking).** When several lots share a date,
> FIFO/LIFO in `ledgermill-beancount-booking` 0.10.6 reduces them in a different order from
> Beancount (and RustLedger, which agrees with Beancount). The realised gain differs, with no
> error. Minimal case: `probes/booking-same-day-lots.beancount`. TextMoney does not book lots
> today, so current journals are unaffected.

**Shadow test suite.** All 4,477 tests passed with every journal parse also run through the
Ledgermill codec. 8 disagreements remain, from 7 tests, and in each one the current engine is more lenient
than bean-check while Ledgermill agrees with bean-check: an indented comment after a column-0
comment, a note before the account opens, and an `@@` total that does not balance.

One of them exposes a **pre-existing TextMoney bug** unrelated to Ledgermill: deleting a
transaction whose indented comment follows a blank line leaves that comment orphaned, and
bean-check rejects the result. The existing test only checks validity after the later edit.

**Fuzzing.** 20,000 mutated journals: no crash, but 6 Rust panics, all at one parser line
(`types.rs:1701`, byte length mixed with character count for a non-ASCII currency in
`option "operating_currency"`). Parsing `(1 / 0)` also panics. The binding catches both and
reports an `engine-panic` error, so the journal is refused, never misread. The slowest input
took 0.063 s.

### Experiment 3: Python binding

`load()` releases the GIL and runs Ledgermill and then a second parse of the same text, one after
the other on one thread with a 64 MiB stack (see "Phase 3 follow-up" for why). Every file is given
to Ledgermill as Beancount whatever its name. The second parse supplies what Ledgermill's public model lacks: directive spans as UTF-8 byte
offsets, metadata, tags, links and non-transaction directives. Numbers cross the boundary as
decimal strings and become `Decimal` in Python. Never floats.

`LedgermillCodec.parse` returns a domain `Ledger` equal to `JournalCodec.parse` on the
compatibility fixture and on the tiny, realistic and large perf journals, with identical
transaction ids and error messages. Any Ledgermill error finding blocks loading with the
original bytes preserved.

The `JournalCodec.parse → Ledger` boundary is enough to swap engines for loading, but it is
not where the time goes. On the realistic journal, native loading takes 0.05 s of C's 0.42 s;
building Python dicts and domain objects takes about 0.32 s. A production integration needs
the domain conversion in Rust, returning ready rows, not a generic object tree.

Limits found in the upstream parser: it fails the whole file on the first syntax error, it
rounds arithmetic results to the operands' precision (`(10/3)` gives `3`), so the binding
re-evaluates expressions in Python with Beancount's 28-digit context, and metadata order is
not preserved in its model.

### Experiment 4: packaging

| Target | Result |
| --- | --- |
| Linux x86_64 | wheel `cp313-abi3-linux_x86_64`, 1.58 MB (4.2 MB `.so`) |
| Android arm64-v8a / armeabi-v7a / x86_64 | wheels `cp313-abi3-android_24_*`, 1.54 / 1.41 / 1.60 MB; the libraries link `libpython3.14.so` |
| Android APK | `flet build apk` takes local wheels through `PIP_FIND_LINKS`. x86_64 probe APK 75.9 MiB; arm64+armv7 probe APK 112.9 MiB (both include 40 MB of synthetic journals) |
| Android run | **emulator only** (x86_64, Android 15): imports and runs, results below. Not run on a physical phone or on armv7. |
| macOS arm64 / x86_64 | `cargo check` passes |
| Windows x86_64 (MSVC, GNU) | not buildable on this Linux machine (the `psm`/`stacker` crates compile C and need the Windows SDK). **Built and tested on a GitHub `windows-latest` runner since 2026-12-16** (MSVC; see "Phase 3 follow-up"); GNU not tried. |
| iOS / iOS simulator | not built: `psm` needs Xcode (`xcrun`). Flet's iOS package index already ships PyO3 wheels, so the route exists, but it is untested here. |

### Experiment 5: source-preserving editing

`SpanEditor` edits by byte span:

- Each reference carries the file's sha256 revision and the exact bytes of the directive.
- If the file changed outside the app, the edit is re-anchored only when those bytes occur
  exactly once; otherwise it refuses with a conflict.
- Writes go to a temporary file, then fsync, then an atomic replace, after checking that the
  on-disk bytes are still the ones that were read.
- Only the edited directive's own lines change. Tests confirm that every other byte stays
  identical for LF and CRLF files, and that a deletion keeps the directive's comments.
- After each edit the candidate text is re-checked. Findings that already existed are kept
  apart from new ones, and only new ones block the edit.

### Experiment 6: performance

Desktop: Linux x86_64, Intel i7-8750H, 30 GiB, CPython 3.13. Five fresh processes per engine,
median ± standard deviation, peak RSS of the process. Cold times include interpreter start-up
and imports. Every variant and reference engine produced balances identical to Beancount's on
all three journals. Raw data: `build/ledgermill/bench-*.json`.

Journals: tiny 11 KiB, realistic 401 KiB (about 3,800 transactions), large 3.9 MiB (about
36,600 transactions).

| Cold load, s (peak MiB) | tiny | realistic | large |
| --- | --- | --- | --- |
| A current (`Journal.load`) | 0.726 ± 0.080 (38) | 4.215 ± 0.137 (131) | 40.58 ± 1.32 (963) |
| C Ledgermill codec | 0.323 ± 0.055 (32) | 0.618 ± 0.059 (80) | 3.197 ± 0.132 (525) |
| B' binding, flat balances only | 0.097 ± 0.028 (18) | 0.263 ± 0.017 (35) | 0.868 ± 0.060 (204) |
| B native Rust, no Python | 0.008 ± 0.001 (14) | 0.166 ± 0.048 (22) | 0.797 ± 0.068 (164) |
| **A / C** | **2.2×** | **6.8×** | **12.7×** |

Reference engines on the same journals, uncached (`BEANCOUNT_DISABLE_LOAD_CACHE=1`, which
RustLedger also honours): large journal Beancount 3.53 ± 0.17 s, RustLedger 0.89 ± 0.31 s,
hledger 3.26 s, Ledger 1.18 s; all balances identical to Beancount. RustLedger 0.25 otherwise
writes a `.<name>.beancount.cache` next to the journal and then loads the large one in 0.21 s.

In-process (warm) load and edit cycles. A edit = `Journal.delete_transaction` /
`Journal.add_expense`, which re-parse the whole journal. D edit = `SpanEditor` delete or insert,
full Ledgermill re-check of the candidate, write, and conversion to the domain `Ledger`:

| Journal | Variant | warm load s | retained MiB | delete s | add s |
| --- | --- | --- | --- | --- | --- |
| tiny | A | 0.056 | 1 | 0.149 | 0.052 |
| tiny | C/D | 0.005 | 3 | 0.005 | 0.004 |
| realistic | A | 2.786 | 100 | 8.504 | 3.230 |
| realistic | C/D | 0.240 | 70 | 0.316 | 0.300 |
| large | A | 37.00 ± 2.57 | 934 | 104.5 ± 3.6 | 40.79 ± 1.82 |
| large | C/D | 2.58 ± 0.20 | 466 | 3.66 ± 0.28 | 2.98 ± 0.09 |

Against the targets on desktop: end-to-end load 6.8–12.7× faster on realistic and large;
large-journal edit cycles 14× (add) and 29× (delete) faster; retained memory halved on the large
journal; no small-journal regression (2.2× faster). `balances()` query time is unchanged,
because it is the same domain code.

Android emulator (x86_64 AVD on the same machine; not a phone), one process per run:

| Journal | B' binding + balances | C Ledgermill codec | A current | C = A | A / C |
| --- | --- | --- | --- | --- | --- |
| tiny | 0.010 s | 0.022 s | 0.422 s | yes | 19.1× |
| realistic | 0.300 s | 1.512 s | 5.593 s | yes | 3.7× |
| large | 2.967 s | 19.671 s | 69.741 s | yes | 3.5× |

Binding import 0.32 s. Cold app start (`am start -W` TotalTime) 2.2–2.6 s. Peak RSS 1,357 MiB,
with all variants loaded in one process.

**The emulator misses the 5× target for realistic and large journals.** Compared with the host, A
ran 1.7× slower on the emulator but C 6× slower and B' 3.4× slower. The cause was not known in
Phase 1 and conversion in Python was suspected. **Phase 2 corrects that**: moving the conversion
into Rust (variant E) removed most of the Python time and changed little on the emulator, because
the two native passes run 2× slower side by side than one after the other there (see "Phase 2",
Experiment 2). A physical phone measurement is still the deciding number.

### Experiment 8: dependencies

`cargo deny check`: advisories, bans and sources pass. Licences fail on exactly one crate:
`lazy_format` 2.0.3 (**MPL-2.0**), pulled in by the parser fork for formatting macros. MPL is
file-level copyleft and app-store compatible. **Decision (2026-12-16): the maintainer accepts it,
unmodified;** the notice must ship with the app when Ledgermill goes into production.
`unescaper` is offered as MIT OR GPL-3.0-only; MIT applies. No GPL text is linked into the
binaries. Ledgermill, its parser and booking forks are the work of one developer, a few months
old, with no API stability promise. A fork stays a contingency, not a plan.

### Experiment 7: gaps

| Gap | Today | Work it implies |
| --- | --- | --- |
| `include` | refused | parse each file separately and merge; the source provider here shows the result matches Beancount |
| Tolerance options | refused | implement `inferred_tolerance_default`, `inferred_tolerance_multiplier`, `infer_tolerance_from_cost` on our side, tested against Beancount |
| Plugins | 2 of the official ones, no config strings | native re-implementations written from documented behaviour and black-box tests, never from GPL code; no arbitrary plugin execution |
| Validation plugins (`check_commodity`, `noduplicates`, `leafonly`, …) | refused | same, as above |
| Lot booking | same-date tie order differs | lot booking stays refused until fixed and tested against Beancount |
| Diagnostics | stops at the first syntax error, panics on two inputs | panics are caught; partial parsing would need parser work |
| Metadata, tags, links, spans | missing from the public model | the binding parses twice; one pass would need either upstream API or our own crate on the parser |
| Queries (BQL) | none | not needed by TextMoney; `balances()` stays in the domain |

None of these depend on upstream work. Each can be done in our own code around an unmodified
Ledgermill, or, if that proves impossible, in a fork kept as a contingency.

## Phase 2: optimised conversion, editing coverage, fuzzing

Phase 2 followed the questions Phase 1 left open. It changed nothing in `src/`. The baseline
binding (variant C) is kept as the reference and as the fallback of the new codec (variant E).
Everything in Phases 1 and 2 below is **desktop or emulator**; no physical phone was available
then. The phone was measured on 2026-12-16 ("Phase 3 follow-up").

Variants: **A** current engine (`JournalCodec`), **C** baseline binding (Ledgermill, then Python
builds dicts and domain objects), **E** Rust-built rows codec (`LedgermillRowsCodec`).

### Phase 2, experiment 1: Rust-side conversion (variant E)

**What E does.** `load(files, rows=True)` runs the engine and the syntax pass (no GIL; side by side in Phase 2, one after the other since the follow-up),
then `rows::build_rows` builds the transactions in Rust: sorted by source position, the
transaction id, the `time` metadata, the timestamp, exact decimal places per currency, and
`=(-X)` rewritten as `-X` for plain literals. One call then creates the Python objects:
a 9-tuple per transaction with a tuple of 6-tuples for its postings; `Decimal` values are built
from text, and dates, strings and timestamps are shared objects. Accounts, budgets, prices and
other directives stay on the baseline dict path. The Python side builds `Posting` and `Transaction`
with positional arguments and a hoisted account set for the common two-posting kinds, and calls
the production `_infer_transaction_kind` for everything else.

**What stays the same.** E returns exactly the objects C returns: equal and identical `repr`
(so `Decimal` digits, exponents and signs match) on every journal tested. Floats never appear.

**Fallback, always visible.** E answers only when every part of the file is regular. Otherwise it
runs the baseline conversion, which raises the original error; `last_path` is `"fast"` or
`"reference (<reason>)"`. Reasons: arithmetic expressions, duplicate metadata keys, a posting
without a number or currency (inferred amounts) or with a cost, a currency that is not three
uppercase ASCII letters, a price without amount or currency, an unusual `time` or date, a syntax
failure or error finding, a panic in the row builder, more than one file.
In the fuzz corpus E took the fast path for 3.9 % of inputs, because most are deliberately
broken; on every perf journal it took it.

**Second parse.** Not removed. The syntax pass supplies spans, metadata, tags, links and the
non-transaction directives, and Ledgermill's public model has none of them; removing the pass
needs upstream API or our own crate on the parser, which is out of scope here. On desktop it is
hidden: Ledgermill alone takes 0.51–0.75 s on the large journal, the syntax pass 0.23–0.29 s, and
the pair 0.56–0.6 s. **On the emulator it is not hidden; see below.**

**Desktop results.** Linux x86_64, i7-8750H (12 threads), 31 GiB, CPython 3.13.15. One fresh
process per run, five runs per configuration, variants interleaved per repetition. Raw data:
`build/ledgermill/conversion-desktop-20261215-045104.json` (54 runs, schema `ledgermill-bench/2`).
Median (min–max); cv in the raw data.

| Cold load, s | tiny | realistic | large |
| --- | --- | --- | --- |
| A current | 0.082 (0.069–0.101) | 3.250 (2.763–3.692) | 37.18 (31.07–46.60) |
| C baseline binding | 0.006 (0.005–0.010) | 0.253 (0.242–0.383) | 3.128 (2.704–4.290) |
| **E rows codec** | **0.004** (0.004–0.008) | **0.144** (0.124–0.204) | **1.582** (1.330–2.011) |
| E vs C | 1.5× | 1.8× | 2.0× |
| E vs A | 19× | 23× | 24× |

Peak RSS added by the load, MiB (retained after): A 991 (780), C 562 (497), E 415 (350) on large;
A 114 (86), C 73 (62), E 60 (49) on realistic. Warm in-process loads are within noise of cold
ones.

Where the time goes (median s, one load, `phases` of the worker):

| journal | variant | native call | parse / rows / materialise | engine alone / syntax alone | crossing | domain objects | `balances()` | total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| realistic | C | 0.061 | – | – | 0.023 | 0.152 | 0.018 | 0.254 |
| realistic | E | 0.068 | 0.054 / 0.003 / 0.009 | – | – | 0.028 | 0.016 | 0.111 |
| large | C | 0.665 | – | – | 0.235 | 1.969 | 0.170 | 3.039 |
| large | E | 0.787 | 0.633 / 0.034 / 0.094 | – | – | 0.431 | 0.172 | 1.390 |

(The engine-alone and syntax-alone columns were added later and appear in the emulator table.)
E removes 2.7 of C's 3.0 s outside the native parse on the large journal: the dict conversion
(0.235 s) disappears and the Python domain step drops from 1.97 s to 0.43 s. What remains is
Ledgermill's own time (0.6 s), the domain objects (0.43 s) and `balances()` (0.17 s). Python
object construction from ready tuples has a floor of about 0.21 s on large (measured with no
parsing at all), so E is within 0.2 s of it.

Edit and validation latency (delete one transaction, then add one; `SpanEditor`, full candidate
check before writing, then conversion to a `Ledger`):

| journal | A delete / add | C delete / add | **E delete / add** | E validate (delete / add) | E convert |
| --- | --- | --- | --- | --- | --- |
| tiny | 0.178 / 0.068 | 0.009 / 0.007 | **0.004 / 0.004** | 0.002 / 0.002 | 0.001 |
| realistic | 8.862 / 3.280 | 0.335 / 0.288 | **0.148 / 0.136** | 0.077 / 0.080 | 0.049 |
| large | 107.4 / 39.05 | 3.250 / 2.791 | **1.654 / 1.410** | 0.825 / 0.804 | 0.511 |

E uses light syntax status and spans for the validation re-load and builds rows only for the
candidate that is written. Large-journal A edits ran 3 cycles, everything else 5.

**Equivalence.** The three variants produced identical ledgers on all 45 desktop loads, and the
balances of every journal equal official Beancount's (`expected.json` oracle). The shadow suite
(`uv run inv ledgermill-shadow`: the whole test suite's journals re-parsed by C and E) passed
4,477 tests with **0 E-versus-C disagreements over 6,881 parses** (fast path 6,841, reference
path 40), and the same 8 known disagreements between the current engine and Ledgermill as before
(5 parse errors, 2 unopened accounts, 1 unbalanced; the current engine is the lax one).
`tests/test_ledgermill_experiment.py` (50 tests) pins exact `repr` equality for about 21
constructs, CRLF, visible fallback, panic containment in the row builder, GIL release and the
absence of floats.

**Findings that are not about E.**

- Production domain code costs most of what is left: `_infer_transaction_kind` and
  `cashflow_details` rebuild the account set per call, `Ledger.balances()` sorts with
  `datetime.fromisoformat`, and `dataclasses.replace` costs about 11 µs. E hoists the first only
  for the common kinds. These were observed, not changed.
- Turning the garbage collector off during a load helps C by about 18 % and E by about 6 %.
  It is a knob, not part of the codec.
- Pragmas (`pragma_entries`) cost about 33 ms of 1.2 s on large and could move to Rust.

### Phase 2, experiment 2: Android wheels and APKs, rebuilt

The old Android hashes were recorded first. Wheels and APKs were rebuilt from the current source
with the existing Invoke tasks and a throwaway rustup (nothing changed in the user's toolchain or
in production packaging).

| Artefact (`build/ledgermill/…`) | Before (sha256) | Rebuilt (sha256, bytes) |
| --- | --- | --- |
| `wheels/android/…android_24_arm64_v8a.whl` | `5ca68be1…4916` | `57459eef…`, 1,584,271 |
| `wheels/android/…android_24_armeabi_v7a.whl` | `8c0b31be…49e6` | `12c95d11…`, 1,453,272 |
| `wheels/android/…android_24_x86_64.whl` | `431e8af4…2fd3` | `23c86b5d…`, 1,655,467 |
| `apk/ledgermill-probe-arm64-v8a+armeabi-v7a.apk` | `3f3d8cfa…4c80` | `b0adf4a6…`, 118,549,890 (113.1 MiB) |
| `apk/ledgermill-probe-x86_64.apk` | `6a73f6b3…901c` | `96dc5457…`, 79,727,513 (76.0 MiB) |

The previous APKs are kept in `apk/previous/`. The ARM APK carries the `standard` profile (five
processes per configuration, about 40 minutes on a phone); the x86_64 APK carries `quick`, which
is what the emulator used.

`tools/verify_apk.py <apk>` checks, for every ABI in the APK: the native library equals the
wheel's library after the NDK's `llvm-strip --strip-unneeded` (Gradle's strip), the wheel is newer
than the Rust sources, the library contains the panic-containment, refusal and light-API markers,
the binding's Python files in the wheel equal the repository's, and every string literal and
function name of the binding's and the app's sources occur in the `.pyc` files the APK ships
(Flet compiles for CPython 3.14 with docstrings stripped). Both final APKs pass all checks; the
verifier caught two real defects in the first rebuilds (see "What the verification found").

> **Superseded.** The emulator numbers and the `parallel` option below belong to the Phase 2
> binding. Since the follow-up the passes always run one after the other and the emulator was
> measured again ("Phase 3 follow-up"); read these as history.

**Emulator rerun and its smoke tests.** x86_64 AVD `ledgermill-probe` (Android 15, 4 CPUs,
3.9 GiB, CPython 3.14.10), quick profile, 3 processes per configuration, 36 runs, fork
isolation on, run on the final, verified x86_64 APK. **This is an emulator on the same Linux
machine, not a phone**; its times are not a prediction for any phone. All eight smoke checks
pass: engine panic is an error finding; parser panic is an explicit syntax error; a panicking
input is refused identically by C and E; an irregular journal falls back and equals the
reference; a 20,000-term expression does not overflow the stack; a line over 256 KiB is refused
with `input-refused`; A, C and E build the same ledger. Ledgers are identical across all 27 load
runs and the balances equal Beancount's. Raw data:
`build/ledgermill/emulator-google-sdk-gphone64-x86-64-20261215-225225.json`.

Cold load, s, median (min–max), 3 runs, final run:

| journal | A current | C baseline binding | E rows codec |
| --- | --- | --- | --- |
| tiny | 0.243 (0.139–0.257) | 0.064 (0.040–0.090) | 0.053 (0.049–0.062) |
| realistic | 5.753 (4.969–6.470) | 1.932 (1.605–3.034) | 2.250 (1.564–2.656) |
| large | 66.51 (58.91–68.60) | 26.98 (16.45–27.71) | 19.50 (18.74–20.69) |

The emulator is noisy (variation between runs 2–39 %), so one run says little. Across the five
emulator runs made with successive builds, the large-journal cold loads were: E 12.9–20.7 s,
C 12.1–27.7 s, A 52.6–76.6 s. **There is no consistent difference between E and C on the
emulator**, and both are 2.5–4× faster than A: the 5× target is missed here, as in Phase 1.
The phase split shows why. Median seconds on the large journal, final run:

| | native call (parallel) | engine alone | syntax pass alone | native call, one after the other | domain objects | `balances()` | total | total if sequential (derived) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| C | 21.43 | 2.99 | 2.48 | **5.76** | 3.50 | 0.29 | 25.64 | 9.98 |
| E | 17.93 | 2.85 | 2.31 | **5.91** | 0.81 | 0.28 | 19.02 | 7.00 |

E does its job: the Python domain step falls from 3.50 s to 0.81 s. But the native call is the
bulk, and it is **not Ledgermill's time**: the two passes alone take about 2.5–3 s each, yet
running them side by side takes 18–21 s, **three times as long as running them one after the
other** (5.8–5.9 s). In the earlier runs the parallel call took 13–15 s, so the size of the effect
varies (2.2× to 3.6×) but its direction never did. On the desktop the same two passes overlap
for free. A cause is not established: thread contention in the allocator or the scheduler of the
emulated 4-CPU guest are candidates, and the Phase 1 guess that Python conversion was the
bottleneck was wrong for this device. `parallel=False` (binding option, and
`LedgermillRowsCodec(parallel=False)`) runs the passes one after the other.
The "total if sequential" column is the measured total with the parallel native call replaced by
the measured sequential call, so it is derived, not an end-to-end measurement of a sequential
codec. On this emulator it would put E at 7.0 s for the large journal against C 10.0 s and A
66.5 s. The default is still parallel, because the desktop favours it; **which schedule is right
for a phone is exactly what the phone run decides**, and every device run records both.

Edit cycles on the emulator (large journal, s): E delete 23.5 / add 21.7 against C 25.8 / 23.5
and A 212.6 / 71.3 (one cycle). The validation re-load inside an edit uses the same parallel
passes (20–22 s), so edits show the same effect; a sequential schedule was not measured for
edits. On tiny and realistic journals E edits are 1.1–3× faster than C's.

Memory (emulator, large): peak RSS added by the load A 934 MiB, C 535 MiB, E 462 MiB; retained
A 692, C 496, E 348.

The earlier emulator runs (with the first smoke journal, and before the stack and line-length
guards) are kept in `build/ledgermill/`; the first is named
`emulator-run1-smoke-journal-defect.json`.

### Phase 2, experiment 3: reproducible device benchmark

The probe app (`android_probe/main.py`, `bench_worker.py`) runs smoke checks, then every
configuration of the plan, each in its own `os.fork` child with a timeout (`isolated: false` if
fork is unavailable). Per configuration it records cold and warm load, import time, the native
and Python phases, edit cycles, peak RSS and retained memory, and a ledger digest. The digest of
every journal is compared with variant A and with official Beancount's balances on the host.
Results are printed to logcat as chunked `LEDGERMILL_BENCH_*` lines. `device_bench.py` collects
them with one `adb logcat` stream, writes the JSON and a Markdown report, records model, Android
version, ABI, CPU count and memory, refuses emulators unless `--allow-emulator` (then labelled
"emulator"), picks the APK by the primary ABI, keeps the screen on while plugged in and restores
the setting, and exits with a PENDING message when no authorised device is attached.

Minimal manual work on the phone:

```sh
uv run inv ledgermill-build --android=arm64-v8a,armeabi-v7a   # skip: wheels are already built
adb devices                                                   # authorise the phone once
uv run inv ledgermill-device-bench                            # installs, runs ~40 min, writes JSON
```

Add `--serial <id>` if several devices are attached, `--apk <path>` to force an APK. The result is
`build/ledgermill/device-<model>-<time>.json` plus a `.log` and a Markdown report on stdout; the
JSON has an `equivalence` section. To compare it with the desktop run, paste both JSON paths
into `tools/bench_report.py`.

**Pending at the time of Phase 2: the physical-phone run.** It was done afterwards; see "Phase 3
follow-up", "Phone result". No number in Phases 1 and 2 comes from a phone.

### Phase 2, experiment 4: `SpanEditor` against real TextMoney workflows

`tests/test_ledgermill_editing.py` (59 tests) replays what TextMoney's own `Journal` does and
applies the same change through `SpanEditor` edits, for LF and CRLF files. It checks, per
workflow: official Beancount accepts the result, the engine reports no new problem, the three
codecs agree on the domain `Ledger`, the balances equal Beancount's and the current editor's,
and every byte outside the edited directives is unchanged.

| Area | Covered |
| --- | --- |
| Amounts and dates | edit amount and date |
| Categories, accounts | change category and account; rename an account and change its opening balance |
| Splits | split expense; split income |
| Transfers | same-currency; cross-currency; with a fee |
| Reimbursement, opening balance, adjustment | each, including the new account an opening balance creates |
| Accounts | open; deactivate (`textmoney-active`); delete an unused category; native `close` |
| Budgets | create, edit, delete (Fava `custom "budget"`) |
| Options | set operating currencies |
| Decorations | edit and delete a transaction with a comment, tag, link and user metadata |
| Bytes | LF, CRLF, mixed endings, a BOM, messy whitespace, multiple files |
| Sequences | repeated edits on one editor, stale references re-anchored by exact bytes, conflicts refused, refusals (unbalanced, unknown account, wrong currency, broken syntax, date before open) |

Results: 59 passed. Of the 42 replays (21 workflows × 2 line endings), 26 are **byte-identical**
to the current editor's output and 16 differ only in blank-line spacing (a trailing blank line, or
one blank line between directives), which I confirmed by comparing the two outputs with blank
lines removed. The delete-with-comment workflow is compared with the output the current editor
meant to write (the comment at column 0; see discrepancy 1). Every replay is valid Beancount and
equal in the domain model, and no workflow introduced a new validation problem. The
machine-readable matrix is written by
`LEDGERMILL_EDITING_REPORT=build/ledgermill/editing-report.json uv run pytest tests/test_ledgermill_editing.py`.

**Existing TextMoney discrepancies found (documented, not fixed; production is untouched).**

1. **Deleting a transaction that has its own indented comment between its metadata and its
   postings** leaves that comment indented where the transaction was. Beancount rejects the
   journal ("unexpected INDENT"). `SpanEditor` moves such comments to column 0. The test lists it
   as a known production defect.
2. The current engine is laxer than Beancount in 8 places of the shadow suite (listed above);
   Ledgermill matches Beancount.
3. `-90 EUR @@ 100 USD` is read differently by the current engine (see the shadow results).

### Phase 2, experiment 5: fuzzing and randomised testing

`tools/fuzz.py` (`uv run inv ledgermill-fuzz`). Input *N* of seed *S* is rebuilt from
`random.Random("S:N")` alone, so any input is reproducible from two words. The corpus is the 55
probes, the compatibility fixture, 40 random journals, the tiny perf journal and a hand-written
journal; 14 mutation operators (truncation, line and character edits, whitespace and line
endings, numbers, dates, accounts, currencies, metadata, pragmas, strings, garbage) are stacked,
and 6 % of the inputs are generated large or deep constructs (long chains and nested
expressions, 30,000-transaction journals). Workers are subprocesses with a 6 GiB address-space
limit; a worker that dies or stalls for 180 s is restarted over the same range with that input
skipped, so every other input is counted once.

Robustness fuzzing (does it crash, hang or misreport) is kept apart from semantic differential
testing (`--semantic`: for every input Ledgermill accepts, compare acceptance and the
per-account balances with official Beancount).

Four runs, 330,000 inputs in all (a fifth, seed 108, follows the table). Every input is reproducible from its seed and index:
`uv run inv ledgermill-fuzz --replay <seed>:<index>`, shrunk with `--reduce <seed>:<index>`.

| Seed | Mode | Inputs | Binding build | Time | Load: accepted / engine error / parser panic / syntax error | Codec C = E | Contained panic sites | Crashes of the binding | Hangs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 104 | robustness | 100,000 | before the `pushtag` ordering fix | 835 s | 7,156 / 9,711 / 5,366 / 77,767 | 1 difference, see below | 3 | 0 | 0 |
| 105 | robustness + semantic | 100,000 | final Rust code | 1,468 s | 7,073 / 9,757 / 5,379 / 77,723 | 0 differences | 3 | 0 | 0 real (49 slow) |
| 106 | robustness | 100,000 | final Rust code | 2,215 s (APK builds ran alongside) | 7,211 / 9,696 / 5,439 / 77,650 | 0 differences | 3 | 0 | 0 real (4 slow) |
| 107 | robustness + semantic | 30,000 | final Rust code, with the `parallel` option (default on) | 501 s | 2,174 / 3,015 / 1,652 / 23,156 | 0 differences | 3 | 0 | 0 |

Seed 108 (follow-up, 20,000 inputs, robustness only, every input on a 1 MiB thread, 200 long
chains): 1,601 accepted / 1,929 engine error / 1,000 parser panic / 15,470 syntax error; C = E on
every input; no crash, no hang, no exception; the same three panic sites; 226 s.

(Seeds 105 to 107 ran on the final Rust code of the fixes below; the `parallel` option only
changes the schedule and came before seed 107.) Peak worker memory was 568–595 MiB; the 6 GiB limit was never reached. The codecs accepted 4.1 % of inputs
(the corpus is deliberately broken) and E took the fast path on 3.9 %.

**Contained panics: three unique sites, identical across all four runs.** Each becomes an
explicit error, never a crash. Minimal repros (shrunk by `--reduce`):

| Site (upstream crate) | Cause | Minimal input |
| --- | --- | --- |
| `rust_decimal` `arithmetic_impls.rs:219` | division by zero in an amount expression | `2026-01-05custom""Expenses:F""1/0` |
| `ledgermill-beancount-parser` `types.rs:1701` | `unwrap()` on `None` for a non-ASCII currency in `option "operating_currency"` | `option"operating_currency""É"` |
| `rust_decimal` `arithmetic_impls.rs:232` | multiplication overflow of a 28-digit literal | `2026-01-02*""` then ` Assets:M 101010101010101010101010100*1010` |

The first two sites print about 18,000 panic messages per 100,000 inputs (one input can panic in
several passes). They are the same two found in Phase 1, and no new site appeared in 330,000
inputs. A contained panic refuses the journal; the original bytes stay.

**Uncontained crashes.** None in these runs after the fixes (the review found one they missed, see
below). Three kinds of
problem were reported and classified one input at a time with `tools/fuzz_classify.py`:

| Reported | Verdict | Detail |
| --- | --- | --- |
| 19 crashes (seed 105), 3 (seed 107) | **crash in Beancount, the oracle** | Beancount 3.2.3's own `loader.load_string` segfaults on the same text without any of our code. Minimal input: `2026-1-5priceR (1/0)SD`. Not a Ledgermill or binding problem; it only occurs in `--semantic` runs, which call Beancount. |
| 49 hangs (seed 105), 4 (seed 106) | **slow, not hung** | Every one finishes alone, between 4 and 55 s: generated 30,000-transaction journals under a 30 s stall rule and 11 parallel workers. The rule is now 180 s. |
| 1 E ≠ C (seed 104) | **upstream nondeterminism, fixed in the binding** | Two unbalanced `pushtag` lines come back in hash order, so the first error line varies between runs (line 9 in 60 % of 200 runs). Errors are now sorted by position. |

**Real crash found before the runs above, fixed.** Seed `smoke` input 221: a flat chain of 9,027
or more terms in one amount, with every operator, killed the process with SIGSEGV: the syntax
pass recursed on a 2 MiB thread stack. It now has 64 MiB (limit measured at about 300,000 terms
for chains and over 2,000,000 for nested parentheses) and lines over 256 KiB are refused. **Correction
from the review:** this covers only the syntax pass. The engine pass and `parse_syntax` still run on
the caller's stack and still crash on long chains; see [REVIEW.md](REVIEW.md), finding 2
(**fixed in "Phase 3 follow-up"**). Regression tests: `test_a_deep_expression_*`,
`test_a_line_over_the_limit_*`, and two device smoke checks.

**Hangs and memory.** No input ran away: the slowest took 55 s alone (a 30,000-transaction
journal, 2.7 s of it native). 109–163 memory jumps per 100,000 inputs are the generated large
journals.

**Semantic differential results (seeds 105 and 107, 130,000 inputs).** For every input Ledgermill
accepts, acceptance and per-account balances are compared with Beancount.

| Outcome | 105 | 107 |
| --- | --- | --- |
| Same acceptance and balances | 6,856 | 2,093 |
| Different balances | 32 | 9 |
| Accepted by Ledgermill, rejected by Beancount | 184 | 71 |
| Beancount raised an exception | 1 | 1 |
| Refused by Ledgermill, accepted by Beancount (every 7th refusal sampled) | 229 of 12,429 | 65 of 3,718 |

- **Different balances** are all the known same-date FIFO/LIFO booking defect (31 of 32 inputs
  derive from `booking-same-day-lots`, the rest from the booking-method option probe). The TextMoney
  codec refuses lots, so the defect cannot reach a ledger; the engine on its own still differs.
  No workaround and no fork was attempted.
- **Accepted but rejected by Beancount** are leniencies of the parser, not wrong numbers: a
  `document` directive whose file does not exist (56 of 184), year `0000` dates (the codec now
  refuses them), a link as a metadata value (`key: ^link`), a posting whose account starts with
  a colon, accounts with an undeclared root name (`Actifs:Cash`), and a few single-character
  mutations. Official Beancount rejects each (breakdown from seed 105); whether TextMoney's codec lets
  each one through was not checked case by case. Whether the app needs Beancount's strictness
  here is a question for the review.
- **Refused but accepted by Beancount** (false refusals, characterised on seed 107): 26 are
  `parse-error` on text Beancount parses, 13 are my 256 KiB line guard on 2 MB lines, 4 `AVERAGE`
  booking, 3 `{{` total-cost forms, 2 unsupported options, 1 unsupported plugin, 1 number too
  large, 1 close-without-open. The unsupported ones are the documented gaps; the 26 parse errors
  are not broken down further.

Reproduce: `uv run inv ledgermill-fuzz --count 100000 --seed 105 --semantic` (about 25 minutes on 11
workers), then `uv run python experiments/ledgermill/tools/fuzz_classify.py
build/ledgermill/fuzz/105/summary-100000-semantic.json`. Summaries are
`build/ledgermill/fuzz/<seed>/summary-<count>[-semantic].json`.

### What the verification and the fuzzer found

Each of these is a defect of the experimental binding or tooling, found by a check added in this
phase, fixed, and covered by a regression test.

1. **The APK staging overwrote the benchmark profile** with the last journal name (`large`), so
   the first rebuilt APKs would have failed on start with a `KeyError`. Caught by `verify_apk.py`.
2. **The smoke journal was not eligible for the fast path** (an inferred posting), so the on-device
   "A, C and E build the same ledger" check failed on the first emulator run. Fixed in the journal;
   the first run's JSON is kept as `emulator-run1-smoke-journal-defect.json`.
3. **A flat chain of about 9,000 terms in one amount killed the process with SIGSEGV.** The
   parser recurses on expression depth and the syntax pass ran on a 2 MiB thread stack. The pass
   now has a 64 MiB stack (the measured limit moved to about 300,000 terms) and lines over 256 KiB
   are refused with an `input-refused` finding. The engine pass was not covered then
   ([REVIEW.md](REVIEW.md), finding 2); it is since the follow-up.
4. **A date such as `0000-01-01`** made both codecs raise a bare `ValueError`; it is now a
   `LedgerError` refusal like any other.
5. **Unbalanced `pushtag` errors came back in hash order**, so the first error line changed from
   run to run on identical input. Syntax errors are now sorted by position in the binding.
6. **The wheels held a stale copy of a Python file** after a lint fix reordered one import; the
   verifier's wheel-versus-repository check failed, and the wheels and APKs were rebuilt and the
   emulator rerun on the verified ones. The repository and the shipped APKs agree.

### Phase 2 summary

**Completed.** E (Rust-built rows, exact `Decimal`, identical domain objects, visible fallback);
profiling before and after on three deterministic journals; Android wheels for three ABIs and
both APKs rebuilt and verified; an adb benchmark tool, run on an emulator; 59 editing tests
across 21 TextMoney workflows; 330,000 fuzz inputs; five binding or tooling defects found and
fixed.

**Measured (desktop).** E loads the large journal in 1.58 s (C 3.13 s, A 37.2 s); realistic 0.144 s
(C 0.253 s, A 3.25 s); edit cycles on the large journal 1.4–1.7 s (C 2.8–3.3 s, A 39–107 s).
**Measured (emulator, not a phone).** Large journal, final run: E 19.5 s, C 27.0 s, A 66.5 s (five runs
range E 13–21, C 12–28, A 53–77); the native call dominates and runs about 3× slower with the two
passes in parallel than one after the other.

**Failed or not done.**

- The second parse is still there. Removing it needs Ledgermill API or our own crate on the
  parser (not "straightforward without modifying Ledgermill").
- E gives no gain on the emulator over C, as described above. The cause of the parallel slowdown
  is not established and `parallel=False` was only measured as a native call.
- Arithmetic expressions, inferred posting amounts, costs, accounts, budgets and prices are not
  built in Rust; they take the dict path or the reference codec.
- Lot booking: unchanged, still refused by the codec; the engine still differs from Beancount on
  same-date lots.
- Windows, macOS and iOS packaging: not part of this phase, still untested (macOS passes
  `cargo check` only).

**Pending maintainer actions.**

1. Run the phone benchmark. **Done 2026-12-16** ("Phase 3 follow-up", "Phone result").
2. Meet the conditions in [REVIEW.md](REVIEW.md), which answers the open questions.
3. Nothing was committed, pushed or posted to issue #104; the files are untracked or modified in the
   working tree for review.

**Remaining blockers for the architectural review.** A physical arm64 phone measurement (and
armv7 if still supported); (the parallel versus sequential decision was settled in REVIEW.md and
implemented in the follow-up); same-date lot
booking. (Windows CI has since passed; the MPL-2.0 `lazy_format` decision was made on 2026-12-16: accepted,
unmodified, with its notice shipped with the app.)

**Files changed in Phase 2** (all under `experiments/ledgermill/` unless noted):
`binding/src/lib.rs` (rows, timings, light syntax API, stack, line guard, error order,
`parallel`), `binding/src/rows.rs`, `binding/python/textmoney_ledgermill/{__init__,codec,codec_rows,editing}.py`
and `_native.pyi`, `android_probe/{main,bench_worker}.py`,
`tools/{android_probe,conversion_bench,bench_report,device_bench,verify_apk,fuzz,fuzz_classify,shadow_plugin}.py`,
`tests/test_ledgermill_{experiment,editing,bench_tools}.py` (repository `tests/`), `tasks.py`
(`conversion-bench`, `ledgermill-device-bench`, `ledgermill-fuzz`, `--profile`),
`pyproject.toml` (Pyright paths), this README and HANDOFF.md. Production `src/` is untouched.
`codec.py` changed only to refuse unrepresentable dates (`iso_date`).

## Phase 3 follow-up: conditions 1 and 2 of the review (2026-12-16)

Scope: the first next step of [REVIEW.md](REVIEW.md). Ledgermill is unmodified and `src/` is
untouched. Nothing was committed, pushed or posted. The earlier phases above describe the
binding as it was then (including the `parallel` option); this section describes what replaced it.

**What changed**

1. **Beancount mode for every file name** (condition 1). `load` passes Ledgermill the name
   `file-N.beancount` for file N and maps it back, so findings, transactions, postings and prices
   carry the real name. `LedgermillCodec(name=...)` and `LedgermillRowsCodec(name=...)` take the
   journal's name (default `textmoney.beancount`); `SpanEditor` already passed real names and
   needs no change. Because the choke point is the binding, no caller can pick the lax parser.
   Tests: the five problems of the review's table (unopened account, use before the open date,
   disallowed currency, failed `balance` assertion, unbalanced transaction) for six names
   (`.beancount`, `.bean`, `.txt`, `.journal`, none, `A.TXT`); names reported in every view; both
   codecs refuse the same journal under every name; `SpanEditor` refuses edits that break
   accounting in `.txt`, `.journal` and extension-less files and reports the real name in findings.
2. **No input can end the process through the stack** (condition 2). The engine pass, the syntax
   pass of every file and the row builder run one after the other on one thread with a 64 MiB
   stack; `parse_syntax` runs on a 64 MiB thread of its own. Nothing recursive runs on the
   caller's thread any more. The `parallel` option is removed from the binding, the stub, both
   codecs, the benchmark worker and the report (which loses its "if sequential (derived)"
   column; the native call now *is* the sequential one). Test: a subprocess runs both passes,
   `parse_syntax` and both codecs from a **1 MiB thread** on a balanced chain of 10,000, 100,000
   and 131,062 terms (one byte under the 256 KiB line limit). With the passes on the caller's
   thread the same script exits with SIGSEGV at all three sizes (checked by building that variant
   once); with the fix it passes.
3. **Links are refused as metadata values.** Beancount's grammar has no link there (checked
   against Beancount 3.2.3 for directive metadata, posting metadata and `custom` values, all
   syntax errors); Ledgermill reads them. `validate_entry` now refuses them with "A link is not a
   valid metadata value." in both codecs; E sends such a transaction to the reference path. A
   link on the directive itself and a tag as a value stay valid.
4. **Found while fixing 2:** both codecs let a bare `RecursionError` escape on a valid but deep
   expression (the Python evaluator recurses; 10,000 terms were enough). The evaluator now raises
   `ArithmeticError` and `_ledger` turns it into the existing, line-numbered refusal
   "Invalid monetary expression." The stack test asserts it.
5. The fuzzer runs the binding and both codecs on a 1 MiB thread for every input and generates
   the long chain (10,000, 100,000 and 131,062 terms) for 1 % of the inputs from a separate random
   stream, so every other input of seeds 104–108 is unchanged. **Seed 108, 20,000 inputs
   (about 200 long chains): no crash, no hang, no binding or codec exception, C = E on every
   input**, the same three contained panic sites as before.

**Builds and verification.** Host wheel, Android wheels (arm64-v8a, armeabi-v7a, x86_64) and both
APKs were rebuilt from the final sources; `verify_apk.py`: arm64+armv7 APK 43 checks, x86_64 APK 28
checks, 0 failures (the binding's Python files in the wheels equal the repository's; the libraries
are newer than the Rust sources). The arm APK carries the `standard` benchmark profile, the
x86_64 APK the `quick` one (3 processes per configuration, as for the earlier emulator run).
Experiment tests (binding and codecs, editing, benchmark tooling): 175 passed.

**Desktop rerun** (`conversion-bench`, standard profile, 54 runs, 5 processes per configuration;
`build/ledgermill/conversion-desktop-20261216-012139.json`). The machine was not idle (browser,
chat and file manager open), so spreads are wider than in Phase 2: A realistic varied 36 %.
Cold load, s, median (min–max):

| journal | A current | C baseline binding | E rows codec | E vs A |
| --- | --- | --- | --- | --- |
| tiny | 0.077 | 0.006 | 0.005 | 15.7× |
| realistic | 4.407 (2.97–6.89) | 0.637 (0.47–0.84) | 0.335 (0.23–0.37) | 13.2× |
| large | 40.26 (34.0–51.3) | 3.785 (3.43–4.75) | 2.185 (1.81–2.51) | 18.4× |

Edit cycles, s (delete / add, median; A has 3 cycles on large, the others 5):

| journal | A current | C | E |
| --- | --- | --- | --- |
| realistic | 13.8 / 5.1 | 0.80 / 0.72 | 0.42 / 0.40 |
| large | 148.6 / 63.1 | 4.81 / 4.12 | 2.49 / 2.24 |

Ledgers are identical across all 45 load runs and balances equal Beancount's. Against Phase 2 E
on the large journal went from 1.58 s to 2.19 s: about 0.5 s is the passes running one after the
other, the rest is the busier machine (A also ran 8 % slower). `engine-bench` (3 runs, large):
A 45.8 s, C 4.18 s, B' (binding without domain model) 1.19 s, B (native, no Python) 0.87 s;
warm edit on large A 124.5 / 62.2 s against C/D 6.39 / 5.76 s
(`build/ledgermill/bench-20261216-020918.json`).

**Emulator rerun. This is an emulator, not a phone.** x86_64 AVD (Android 15, 4 CPUs, 3.9 GiB,
CPython 3.14.10), quick profile, 36 runs including edit cycles
(`build/ledgermill/emulator-google-sdk-gphone64-x86-64-20261216-021410.json`). All eight smoke
checks pass; ledgers identical across all 27 load runs and balances equal Beancount's.
Cold load, s, median (min–max), 3 runs:

| journal | A current | C baseline binding | E rows codec | E vs A |
| --- | --- | --- | --- | --- |
| tiny | 0.192 | 0.068 | 0.055 | 3.5× |
| realistic | 6.082 (6.05–6.23) | 1.501 (1.04–1.51) | 0.971 (0.76–0.98) | 6.3× |
| large | 66.41 (60.1–71.3) | 9.142 (9.09–10.5) | 6.180 (5.82–6.39) | 10.7× |

Large journal, native call: C 5.15 s, E 5.51 s (E: parse 5.27 s). The engine alone takes 2.5 s
and the syntax pass alone 2.5 s, so the sequential call is the sum of the two, which is what it
should be. Phase 2 measured 18–21 s for the same call side by side, and E's large load was 12.9–20.7 s
over five runs; now it is 5.8–6.4 s. Edit cycles, large, s (delete / add): E 6.7 / 6.4, C 10.4 / 9.4,
A 160.6 / 59.9 (one cycle); realistic: E 1.29 / 1.20, C 1.78 / 1.45, A 15.2 / 6.0. Memory on
large: peak RSS added A 934, C 442, E 321 MiB; retained A 692, C 403, E 277 MiB.

These numbers do not meet or fail condition 4: REVIEW.md rules the emulator out as a speed proxy.
They only show that the sequential schedule removes the emulator slowdown (this time as a measured
end-to-end result, not a derived total).

**Windows CI, green (2026-12-16, run 49700039152 on commit 7fbcb9d, 175 tests on Windows and on
Linux; the first run's one failure was a test bug, not a Windows problem):**
`.github/workflows/ledgermill-experiment.yml` builds the binding
(`uv run inv ledgermill-build`), checks that it imports, and runs the three experiment test files
on `windows-latest` with `ubuntu-latest` as the control, on manual dispatch and on pushes that
touch the experiment. It is not part of `ci.yml` and not a required check. The `psm`/`stacker`
C build, the editor's atomic replace and the stack tests all work on Windows. The phone benchmark ran later the same day (below). #124 has since been
fixed in production (commit bf14745) and the maintainer decided to use the MPL-2.0 `lazy_format`
crate unmodified.
The 26 false `parse-error` refusals are still only counted.

**Phone result (2026-12-16): a physical arm64 phone.** Motorola Signature (Snapdragon SM8845, 8
CPUs, 15 GiB RAM, Android 17, SDK 37, `arm64-v8a` only, CPython 3.14.10), arm64+armv7 `standard`
APK, run over wireless debugging with the phone on a charger. 54 runs, complete; all eight smoke
checks `ok`; ledgers identical and balances equal to Beancount's on all 45 load runs; E took the
fast path on every run. Raw data: `build/ledgermill/device-motorola-motorola-signature-20261216-025925.json`
and its `.log` (git-ignored). App cold start 280 ms. Cold load, s, median (min–max), 5 runs:

| journal | A current | C baseline binding | E rows codec | E vs A |
| --- | --- | --- | --- | --- |
| tiny | 0.067 | 0.022 (0.018–0.034) | 0.021 (0.018–0.037) | 3.2× |
| realistic | 3.004 (2.99–3.52) | 0.474 (0.46–0.53) | 0.336 (0.32–0.38) | **8.9×** |
| large | 72.95 (72.7–73.2) | 8.295 (4.72–8.37) | 5.193 (3.29–5.36) | **14.0×** |

Edit cycles, s (delete / add, median): realistic A 9.88 / 3.66, C 0.54 / 0.50, E 0.455 / 0.439
(22× / 8× faster than A); large A 226.6 / 82.1 (3 cycles), C 10.4 / 9.6, E 6.17 / 5.88 (37× / 14×).
Large journal, native call: E 4.16 s (engine alone 2.48 s, syntax pass alone 1.72 s), then 0.81 s
for the domain objects. Peak RSS added by a large load: A 929, C 374, E 363 MiB; retained
A 687, C 243, E 101 MiB.

Reading it: REVIEW.md condition 4 asks for 5× or more on the realistic and large journals with
identical ledgers; both hold (8.9× and 14.0×), and the realistic journal loads in 0.34 s and
takes 0.45 s per edit, far under the 2 s that the 3–5× clause would have required. Limits of this
evidence: **one high-end phone** (a mid-range or older device is untested); **armv7 not run**
(the phone is 64-bit only); the large journal is noisy (E 3.3–5.4 s, C 4.7–8.4 s over five
runs, about 17 %; realistic varies under 10 %); and the phone is slower than the desktop on the
large journal (E 5.2 s against 2.2 s, A 73 s against 40 s). It also shows the sequential schedule
holds on a real phone: the native call is the sum of its two passes.

**Phone benchmark: full steps** (used for the run above)

*Where the APKs are.* They are build output, git-ignored, and exist only on the maintainer's
machine, in `build/ledgermill/apk/` (rebuilt 2026-12-16 from the final sources and verified with
`verify_apk.py`):

| File | For | Profile |
| --- | --- | --- |
| `ledgermill-probe-arm64-v8a+armeabi-v7a.apk` (113 MiB) | **any phone** (it carries the 64-bit and the 32-bit ARM library) | `standard`, about 40 minutes |
| `ledgermill-probe-x86_64.apk` (76 MiB) | the emulator only | `quick` |

They are a separate app (`dev.textmoney.ledgermillprobe`, "Ledgermill benchmark"). It never
touches TextMoney or its data, and it uses only synthetic journals bundled in the APK. To
recreate them: `uv run inv ledgermill-build --android=all --no-host`, then
`uv run inv ledgermill-android-probe --arch arm64-v8a,armeabi-v7a` (needs the Android SDK, NDK and
the throwaway Rust toolchain from HANDOFF.md, section 6), then
`uv run python experiments/ledgermill/tools/verify_apk.py <apk>`.

*Run it, with adb (recommended: it collects the JSON and all tables).*

1. On the phone, turn on Developer options: Settings > About phone > tap "Build number" 7 times.
   Keep it **on a charger**, unlocked, and close other apps. A phone that is hot or in battery
   saver gives slower numbers; say so if it was.
2. Connect it. **USB:** enable Developer options > "USB debugging", plug in, accept the "Allow
   USB debugging?" prompt. **Wireless (Android 11+, no cable):** Developer options > "Wireless
   debugging" > on > "Pair device with pairing code"; then on this machine:
   ```sh
   adb pair <ip>:<pairing-port>        # type the 6-digit code shown on the phone
   adb connect <ip>:<port>             # the port on the main Wireless debugging screen, not the pairing one
   ```
3. Check: `adb devices` must list the phone as `device` (not `unauthorized` or `offline`).
4. Run (about 40 minutes, unattended; the tool keeps the screen on and restores your setting):
   ```sh
   export ANDROID_HOME=~/Android/sdk PATH=$ANDROID_HOME/platform-tools:$PATH
   uv run inv ledgermill-device-bench --timeout 300
   ```
   It picks the APK by the phone's ABI, installs it, starts the app, follows its logcat and, at
   the end, prints the comparison tables. Add `--serial <serial>` if several devices are
   attached. Do not touch the phone while it runs; if the screen locks, wake it and leave the app
   in the foreground.
5. Results: `build/ledgermill/device-<manufacturer>-<model>-<time>.json` (the data) and the
   `.log` next to it. Check at the top of the output: "complete", all eight smoke checks `ok`,
   "ledgers identical, balances match Beancount" for every journal, and the **path** column
   showing `fast` for E. A failed check or a `reference` path for E means the numbers are not
   comparable; do not report them.
6. Compare with the desktop and emulator tables above. The deciding numbers for REVIEW.md
   condition 4 are the **cold load of E against A on the realistic and large journals** (5× or
   more is a pass; 3–5× only if realistic loads and saves in under 2 s; under 3× stop). Report
   the phone model, Android version, whether it was on a charger, and that armv7 was not tested
   if the phone is 64-bit only.
7. Clean up: `adb uninstall dev.textmoney.ledgermillprobe`. For wireless debugging also
   `adb disconnect` and turn the setting off.

*Without adb (sideload, results only on screen).* Copy the arm APK to the phone (USB file
transfer, a cloud drive or `adb install -r <apk>`), open it in the phone's file manager and allow
"install unknown apps" for that file manager when asked. Open "Ledgermill benchmark": it starts at
once, shows `n/m: ...` progress, and after about 40 minutes the tables. Take screenshots of them
(they are synthetic data only). This path gives no JSON and no equivalence check beyond the
"ok" lines in the smoke section, so use adb when you can.

*If it fails.* `adb logcat -d -s 'flet.python:I' | grep LEDGERMILL_BENCH` (quote the tag in zsh)
shows the app's own lines; `LEDGERMILL_BENCH_FAILED` carries a traceback. An app that dies at
start on an old phone is worth reporting with its Android version and ABI list
(`adb shell getprop ro.product.cpu.abilist`).

## Recommendation

Conditional go. The decision, its conditions, the answers to the open questions and the next steps
are in [REVIEW.md](REVIEW.md).
