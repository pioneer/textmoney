# Issue #104: architectural review and recommendation

Reviewed 2026-12-15, from the phase 1 and 2 results in [README.md](README.md), the code, and
the extra checks listed below. This replaces the README's earlier preliminary assessment.

## Recommendation: conditional go

Develop Ledgermill 0.3.0, unmodified and pinned, as TextMoney's single engine for loading and
checking journals. Keep the current engine in production until the conditions below are met.

Why go:

- It produces the same ledger as today's engine on every perf journal and the same balances as
  Beancount, apart from lot booking, which TextMoney refuses.
- On desktop the large journal loads in about 1.5–2 s instead of 37 s, and an edit takes about
  1.5 s instead of 39–107 s. Tuning the current parser is unlikely to close that gap.
- It checks journals more strictly than today's engine, in line with Beancount.

What it does not give: new accounting features. The codec mirrors today's supported subset, and
the domain model still has no lots or balance assertions. Those need domain work either way.

## Conditions before production use

| # | Condition | Done when | Status (2026-12-16) |
| --- | --- | --- | --- |
| 1 | Beancount mode is forced | The binding never passes a real file name that lacks `.beancount` or `.bean`; a test covers `.txt`, `.journal` and no extension | **Met in the experiment.** `load` gives Ledgermill `file-N.beancount` for every file and reports the real names; covered for `.txt`, `.journal`, no extension and upper case, including a failed `balance` assertion, through the binding, both codecs and `SpanEditor` |
| 2 | No input can kill the process | Both passes and `parse_syntax` run one after the other on one thread with a 64 MiB stack; tests run from a 1 MiB thread at the line limit | **Met in the experiment.** The engine pass, the syntax pass and the row builder run one after the other on one 64 MiB thread, and `parse_syntax` on a 64 MiB thread of its own; a subprocess test runs from a 1 MiB thread at 10,000, 100,000 and 131,062 terms (the longest line not refused), and the fuzzer now runs every input on a 1 MiB thread |
| 3 | No one is locked out of their journal | The delete bug that orphans an indented comment is fixed in production first; journals that only the new engine refuses open read-only with the line and the reason | **Half met.** The delete bug is fixed in production (#124, commit bf14745). Still open: journals that only the new engine refuses must open read-only with the line and the reason |
| 4 | A real phone is fast enough | arm64 phone, sequential passes: at least 5× faster than today on the realistic and large journals, identical ledgers | **Met on one phone (2026-12-16).** Motorola Signature, arm64, Android 17: E against today's engine is 8.9× on the realistic journal (0.34 s against 3.00 s) and 14.0× on the large one (5.2 s against 72.9 s), ledgers identical, edits 8–37× faster. Limits: one high-end device, armv7 untested, large-journal spread about 17 % (README, "Phone result") |
| 5 | Windows works | The binding builds in CI and the experiment tests pass there | **Met (2026-12-16).** `.github/workflows/ledgermill-experiment.yml`, run 49700039152 on commit 7fbcb9d: the binding builds on `windows-latest` (MSVC; the `psm`/`stacker` C code compiles) and all 175 experiment tests pass there and on Linux. Not a required check |
| 6 | The MPL-2.0 decision is recorded | The maintainer accepts unmodified `lazy_format` and its notice ships with the app. I recommend accepting | **Met (2026-12-16).** The maintainer decided to use MPL-2.0 `lazy_format`, unmodified. What remains is shipping its notice with the app when Ledgermill goes into production |

Conditions 1 and 2 are defects in the experimental binding. They are small and come first, because
the phone APK must be rebuilt with them. Both are fixed and the host wheel, the three Android
wheels and both APKs were rebuilt and verified on 2026-12-16; see "Phase 3 follow-up" in
[README.md](README.md) for the checks and the rerun benchmarks. Two further defects found while
fixing condition 2 are listed there too.

**Phone result:** 5× or more meets condition 4. Between 3× and 5×, go on only if loading and saving
the realistic journal each take under 2 s. Below 3×, stop and use the fallback.

**Stop and use the fallback** (current engine, faster parser for spans) also if a construct TextMoney
supports is found to give a wrong result without an error and cannot be refused in the binding.

## What the review checked

| Check | Result |
| --- | --- |
| A, C and E build the same ledger (equality and `repr`, three journals) | confirmed |
| E on the desktop | confirmed: 1.48 s large, 0.13 s realistic |
| Experiment tests | 117 passed; `src/` untouched |
| Lot differences in fuzzing | 41, not 40; the codec refuses all of them |
| Engine accepts, Beancount rejects (seed 107) | the codec refuses 69 of 71. Of the other two, one is a link as a metadata value and one is an error raised inside Beancount's own `pad` plugin |
| Beancount accepts, engine refuses (the 65 sampled in seed 107) | today's engine refuses 52 of them too. It accepts the other 13, which are generated files with one 2 MB line, refused by our own 256 KiB line limit. Of the 26 parse errors, most are hundreds of nested parentheses; the rest are rare forms such as `2026-1-1` dates or non-breaking spaces |

### New finding 1: the file name switches validation off

Ledgermill uses its Beancount rules only for names ending in `.beancount` or `.bean`. Other names go
through a different parser that accepts simple Beancount text. The same journals, with only the name
changed:

| Problem in the journal | `my.beancount` | `my.txt` or `my` |
| --- | --- | --- |
| Account never opened, or used before its open date | error | **accepted** |
| Currency the account does not allow | error | **accepted** |
| Failed `balance` assertion | error | **accepted** |
| Unbalanced transaction | error | error |

The codecs always pass `textmoney.beancount`, so the results so far stand. `SpanEditor` passes real
names, and #106 (included files) and #107 (any file name) would run into this.

**Fixed 2026-12-16:** the binding hands every file to Ledgermill as `file-N.beancount` and puts the
real name back in findings, transactions, postings and prices.

### New finding 2: long expressions still crash the process

Phase 2 gave only the syntax pass a 64 MiB stack. The engine runs on the caller's thread, and
`parse_syntax` has no large stack either. Both still end in SIGSEGV:

| Expression (`1+1+…`) | 1 MiB thread | 8 MiB thread | 64 MiB thread |
| --- | --- | --- | --- |
| 10,000 terms (20 KB) | **crash** | ok | not run |
| 100,000 terms (200 KB, under the line limit) | **crash** | **crash** | ok |
| 130,900 terms (at the line limit) | not run | not run | ok |

Such journals are not realistic, but a damaged or hostile file must not close the app.

**Fixed 2026-12-16:** one 64 MiB thread runs the engine pass, the syntax pass and the row builder
one after the other, and `parse_syntax` runs on its own 64 MiB thread. The same test that ended
the process with the engine on the caller's thread now passes from a 1 MiB thread.

### New finding 3: TextMoney can write a journal the new engine refuses

Deleting a transaction with an indented comment between its metadata and postings leaves the
comment behind. Today's engine reopens the file; Beancount and Ledgermill refuse it. Switching
engines without condition 3 would lock those users out.

## Answers to the open questions

Numbers follow HANDOFF.md, section 8.

| # | Question | Decision |
| --- | --- | --- |
| 1 | Go or fallback? | Conditional go, as above. One young upstream project is an accepted risk: exact pins, vendorable sources, and the differential tests kept |
| 2 | Acceptable phone speed? | See "Phone result" |
| 3 | Same-date lots | Keep refusing lots. Not a blocker now; decide between a booking fix and our own booking when a lot feature is planned. #105 (balance assertions) does not need lots |
| 4 | MPL-2.0 | Accept it unmodified; replacing it would mean forking the parser |
| 5 | Where the engine boundary sits | Loading stays behind `JournalCodec.parse → Ledger`. Editing becomes an infrastructure service beside it that owns spans and file revisions. The domain never sees spans |
| 6 | Two parses | Accept. The second costs about 0.25 s on the desktop and 2.3 s on the emulator for the large journal. Not worth a fork |
| 7 | Gaps | None is needed for the switch, since today's engine refuses the same constructs. Add `include` with #106 and the rest on demand |
| 8 | First syntax error only | Enough for loading and for #108's single-transaction editor |
| 9 | Fallback trigger | See "Stop and use the fallback" |
| 10 | Parallel or sequential | Sequential everywhere. It costs about 0.5 s on the large desktop journal and 0.03 s on the realistic one, and avoids the 2–4× slowdown on the emulator. One code path, and it also fixes finding 2 |
| 11 | Is the emulator a valid proxy? | Not for speed. Use it for correctness only. Its sequential totals are derived, not measured: large 8–10 s against 59–76 s today |
| 12 | Parser leniency | Required: a journal TextMoney accepts must be valid Beancount. Refuse link metadata values in the codec |
| 13 | 256 KiB line limit | Accept and document. It is the only case found where the new engine refuses valid Beancount that today's engine opens, and no real journal has such a line |
| 14 | Blank-line parity in edits | Not needed. The contract is that bytes outside the edited entry do not change and the result is valid Beancount |
| 15 | Fuzzing in CI | Not in required CI. Run it when the binding or a pin changes, and add long expressions on a 1 MiB thread, which it missed |

## Next steps

1. Fix findings 1 and 2, drop the `parallel` option, refuse link metadata values, then rebuild the
   wheels and APKs and rerun the tests. **Done 2026-12-16** (README, "Phase 3 follow-up").
2. Fix the orphaned-comment bug in production (#124). **Done** (commit bf14745). It was worth doing whatever happens
   to #104.
3. Run the phone benchmark. **Done 2026-12-16**, see condition 4. No cable is needed: Android 11 and later supports wireless debugging
   (`adb pair`, then `adb connect`). Keep the phone on a charger.
4. Add the Windows CI job. **Done 2026-12-16** (`.github/workflows/ledgermill-experiment.yml`: builds the binding and runs the experiment tests on Windows, with Linux as the control, on `workflow_dispatch` and on pushes that touch the experiment; not a required check). Green on Windows and Linux, 175 tests each.
5. If conditions 1–6 hold, plan the production change as separate tickets: loading first behind a
   development switch, then editing.

For production keep **one** conversion path, based on variant E. The experiment falls back to variant
C on any exception; that is useful for comparison, but in the app it would hide defects. Anything the
fast path cannot handle must be supported there or refused with a clear error.
