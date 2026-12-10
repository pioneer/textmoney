# Linux desktop responsiveness: measurements and techniques from Vommet

Investigation for #65. Measurements were taken on 2026-12-09 on a synthetic journal; no
application behaviour was changed.

## Summary

Most of the delay after a click comes from the Python side, not from Flutter
rasterisation. Each screen switch spends 150–330 ms in Python building, diffing and
serialising a whole screen (9–160 KB). The transaction dialog builds a hidden list of
every expense in the journal, and scales quadratically: 0.65 s with 3.8k transactions,
40 s with 36k. Picture icons are re-sent as bytes in every row and option, which inflates
a screen switch to 2.7 MB and 1.7 s. Rendering is limited by Flutter's Linux embedder:
even a bare spinner reaches only ~55 fps in a 1280×720 window and ~38 fps when
maximised on a 4K screen, with either renderer. Flutter 3.50.2, first shipped in
Flet 1.2.0.dev1, holds 57–60 fps maximised; see the
[Flutter 3.50 re-measurement](#flutter-350-re-measurement-44).

From Vommet, three ideas carry over with verified Flet mechanisms: build rarely used
option lists only when they are needed, keep image identity stable instead of
re-sending pixels, and render with Skia instead of Impeller on Linux (2 s faster start).

## Environment

| Item | Value |
| --- | --- |
| OS / session | Manjaro, kernel 6.6.162, GNOME on Wayland, 3840×2160 at 60 Hz, scale 2 |
| GPU | Intel UHD 630 and NVIDIA GTX 1050 Ti Mobile (default, no PRIME offload) |
| TextMoney | `main` at a24255c (0.4.32-alpha1), release client built by `uv run inv build-linux` |
| Flet / Flutter | Flet 1.1.4, Flutter 3.47.9, Python 3.13.15 |
| Vommet | Flatpak `im.nether.chat`, branch master, remote `https://flatpak.vommet.app/repo/`, commit `cf937514f9ac5461d3f40a136c0daa88771d281952cbda63f37ca15922a2f47a` (2026-12-04), version 0.5.2 build 1017, GNOME Platform 51, Flutter 3.47.9 |
| Vommet source studied | `https://nether.codes/nether/vommet` at c13d048 (2026-12-08) |

The machine was shared with other work (load average 4–6, about 20 GB of swap in use).
Figures are medians of two runs where available; differences below ~20% are noise.

## How the measurements were made

The harness lives in the ignored `build/perf/` directory; the journal generator is
`uv run inv perf-journal` ([testing](testing.md#performance-measurements)).

- `gen_journal.py` writes a deterministic synthetic journal and preferences into an empty
  directory. *Realistic*: 2 years, 3,768 transactions, 9 accounts, 32 categories,
  411 KB. *Large*: 10 years, 36,652 transactions, 92 categories, 4.1 MB. Optional
  `--icons catalogue|raster` assigns a bundled icon or a 96 px synthetic picture
  (~16.6 KB) to every account and category through the app's own icon store.
- `run_probe.sh <profile> <label> [scenario]` isolates `XDG_CONFIG_HOME`,
  `XDG_DATA_HOME` and `XDG_CACHE_HOME`, starts the real app with the release client
  (`build/linux/textmoney`) and records the client's Wayland traffic
  (`WAYLAND_DEBUG=client`). `drive.py` scripts navigation, Operations paging,
  opening and closing the transaction dialog, theme switches and animated scrolling.
  It also records Python patch time and outgoing message sizes.
- Each Flutter frame is one `wl_surface.commit` on the EGL queue. *Python ms* is the
  synchronous handler time, including diffing and serialisation. *First frame* is the time
  from the action to the next Flutter frame.
- `baseline.py` / `run_baseline.sh` measure the same client without TextMoney code: a
  spinner, then 1,000 rows in a `Column`, a `ListView` and a `ListView` with
  `item_extent`.
- `drive_profile.py` adds `cProfile` per step and saves messages above 20 KB.
- Knobs: `FLET_NO_IMPELLER=1` (Skia), `PROBE_MAXIMIZE=1`, `PROBE_MOTION=reduced`,
  `PROBE_ICONS=raster`. `analyze.py` and `summary.py` produce the tables below.

Reproduce, from the checkout root: `uv run inv build-linux`, then
`build/perf/matrix.sh`, then
`python3 build/perf/analyze.py build/perf/results/<label>`.

## Measurements before any change

### Startup

| Journal | Renderer | Client connected | App ready |
| --- | --- | --- | --- |
| Realistic | Impeller | 3.7–3.9 s | 8.9 s |
| Realistic | Skia | 1.7–2.1 s | 6.2–7.1 s |
| Large | Impeller | 5.4 s | 50.7 s |
| Large | Skia | 1.8 s | 52.0 s |

Measured from process launch, including `uv` and interpreter start. Loading the journal
alone, outside the UI, takes 4.6 s (realistic) and about 55 s (large). Under `cProfile`,
70% of that time is autobean-refactor's parser. A further 13% (realistic) grows to 18%
(large) in `transaction_identity` → `get_position`, which is superlinear.

### Interactions (realistic journal, 1280×720 window)

| Action | Impeller Python ms | Impeller first frame ms | Skia Python ms | Skia first frame ms | Sent |
| --- | --- | --- | --- | --- | --- |
| Switch to Home | 250 | 361 | 241 | 366 | 20 KB |
| Switch to Transactions | 236 | 414 | 207 | 392 | 74 KB |
| Switch to Budgets | 148 | 449 | 251 | 534 | 86 KB |
| Switch to Reports | 246 | 416 | 245 | 392 | 14 KB |
| Switch to Accounts | 182 | 278 | 126 | 206 | 9 KB |
| Switch to Categories | 282 | 156¹ | 263 | 227¹ | 156 KB |
| Switch to Settings | 254 | 349 | 271 | 418 | 73 KB |
| Operations: Older | 459² | 160¹ | 424² | 144¹ | 52 KB |
| Open transaction dialog | 654 | 947 | 712 | 950 | 368 KB |
| Close transaction dialog | 171 | 219 | 177 | 217 | <1 KB |
| Theme light → dark | 72 | 312 | 72 | 282 | <1 KB |

¹ An early small patch (selection or busy label) renders before the screen content.
² Includes awaiting the paging worker thread.

The large journal changes two rows. Opening the dialog takes **40.5 s** of blocked
Python and sends **3.5 MB**. Closing it takes 535 ms. Navigation grows by 0–100 ms;
Categories sends 449 KB.

### Icons (realistic journal, Impeller)

| Action | No icons | Catalogue icons | 96 px picture icons |
| --- | --- | --- | --- |
| Switch to Transactions | 74 KB, first frame 414 ms | 180 KB, 596 ms | **2.7 MB, 1,696 ms** |
| Switch to Settings | 73 KB, 349 ms | 114 KB, 442 ms | **1.3 MB, 1,396 ms** |
| Switch to Home | 20 KB, 361 ms | 37 KB, 272 ms | 482 KB, 748 ms |

### Frame rate

| Scenario (1.5 s animated scroll unless noted) | 1280×720 | Maximised (1920×985 logical) |
| --- | --- | --- |
| Bare spinner, no TextMoney code | 55–57 fps | 37–39 fps |
| 1,000 rows in a scrolling `Column` | 10–13 fps, ~200 ms before the first frame | 8–10 fps |
| 1,000 rows in `ListView` | 23–35 fps | 23–28 fps |
| 1,000 rows in `ListView` with `item_extent` | 34–37 fps | 23–28 fps |
| TextMoney Transactions (one 50-row page) | 29–37 fps, p95 frame gap 35–48 ms | 13–21 fps, p95 61–67 ms |
| TextMoney theme switch | 4–6 frames over ~400 ms | — |
| Theme switch with Reduce Motion | 2 frames | — |

Impeller and Skia are within noise of each other for every frame-rate row. Window size
matters much more. There are no idle frames, and GTK did not draw extra frames of its
own during any step.

## What Vommet does differently

| Technique in Vommet | Where | Portable? |
| --- | --- | --- |
| Skia instead of Impeller on Linux | `commet/linux/my_application.cc:48` | Yes, see P3 |
| Context-menu items built only when opened; caches for repeated derived values | commit 06e8566844f "main-thread caches for slow machines" | Yes, see P1 |
| Images keep identity and free codecs when replaced | commit c82e84bcc6d; level-of-detail image completer | Yes, see P2 |
| Granular updates with stable child identity in a virtualised timeline (`SliverList`, `findChildIndexCallback`, no keep-alives) | `commet/lib/ui/molecules/room_timeline_widget/room_timeline_widget_view.dart:434–568` | Partly, see P4 and P6 |
| Parsing and database work on isolates; Rust FFI | `matrix_native_implementations.dart:18`, `matrix_database_io.dart` | Partly, see P5 |
| No GTK header bar; opaque Flutter view | `commet/linux/my_application.cc`, commit 8c676cf62cb | Not portable, see below |
| Patched GTK 3.24.52 `libgdk` setting `EGL_RENDERABLE_TYPE` | Flatpak manifest, commit ee9eef1bcd4 | Not relevant, see below |
| Frame and GTK-repaint counters | commit 633a50464da | Diagnostic only; replaced here by the Wayland trace |
| Optional smooth wheel scrolling (off by default) | commit abaac79ad50 | Not a speed technique |

## Proposals, ranked by gain per effort

### P1. Build the reimbursement reference list only when it is needed

- **Vommet:** builds menu entries when a menu opens rather than with its parent
  (06e8566844f).
- **Cause here:** the transaction dialog fills the hidden "reference" dropdown with every
  expense in the journal (`src/app/ui/finance.py`, `_transaction_dialog`), even when
  editing, where the dropdown is disabled. 3,600 of the dialog's ~3,870 controls are
  these options. Each option also calls `Journal.expense_for_edit`, which scans all
  transactions (`src/app/journal.py:537`), so building the list is O(n²).
- **Flet mechanism:** fill `Dropdown.options` in the handler that reveals the field and
  call `update()` on it, or use a bounded, searchable choice. Both are standard Flet;
  `Dropdown.options` is a plain list property. Replace the per-option lookup with one
  pass or an id index.
- **Expected gain:** dialog open goes from 650 ms to under 150 ms of Python, and the first
  frame from ~950 ms to about 300 ms. The message shrinks from 368 KB to under 30 KB. On
  the large journal, 40 s becomes under 0.5 s. Close drops from 171/535 ms to under 50 ms.
- **Risk / effort:** low / small.

### P2. Reference entity icons by file instead of sending their bytes

- **Vommet:** keeps image identity stable and caches decoded images
  (c82e84bcc6d).
- **Cause here:** `icon_image` sets `ft.Image(src=asset.data)`, so every row, card and
  dropdown option carries the full image bytes in every patch. Flutter then decodes
  them as a new `MemoryImage` each time.
- **Flet mechanism:** `Image.src` accepts a path. In Flet 1.1.4's Dart client
  (`flet-1.1.4/lib/src/utils/images_io.dart:61`), an existing absolute local path
  becomes `Image.file`, cached by path. Write each icon once, named by its hash, into the
  app's cache directory and pass that path. Optionally set `Image.cache_width` /
  `cache_height` (verified via the Flet MCP) to the displayed size.
- **Expected gain:** with picture icons, Transactions drops from 2.7 MB to about 80 KB,
  and its first frame from 1.7 s to about 0.45 s, close to the no-icon figure. Settings
  drops from 1.4 s to about 0.4 s. Catalogue icons gain about 100–180 ms.
- **Risk / effort:** low–medium / small–medium. The Android path must be checked
  (the client and Python share the app sandbox). Web would still need bytes, but web is
  not a released platform.

### P3. Render with Skia on Linux

- **Vommet:** `fl_dart_project_set_enable_impeller(project, FALSE)`. Flutter 3.47.9
  enables Impeller by default, and Flet's runner keeps it unless told otherwise.
- **Flet mechanism:** `flet build linux --no-impeller` (verified with `flet build
  --help`). Do not use `impeller = false` in `[tool.flet]`: it also switches Android.
  For `inv run`, set `FLET_NO_IMPELLER=1`; Flet's runner and `flet_desktop` honour it.
- **Measured gain:** the client is ready about 2 s sooner (3.8 → 1.9 s), and the app
  ready time falls from ~8.9 s to ~6.6 s. Interactions and frame rate are unchanged.
- **Risk / effort:** small text or antialiasing differences, and Skia is Flutter's
  legacy path on desktop. Windows should be measured separately. Effort is minimal.

### P4. Stop re-serialising whole screens on every switch

- **Vommet:** granular updates and stable child identity instead of rebuilding
  subtrees.
- **Cause here:** `_show_screen` replaces the screen frame
  (`body.controls[-1] = self._screen_frame()`) and calls `page.update()`. Flet then
  diffs the whole page and re-sends the whole screen. Profiles show the time is spent in
  Flet's generic `encode_object_for_msgpack` and dataclass diffing, not in TextMoney
  logic.
- **Flet mechanism:** keep screens mounted and toggle `visible`; call
  `control.update()` on the changed subtree instead of `page.update()`. Both are core
  Flet APIs.
- **Expected gain:** screen switches go from 150–330 ms of Python to under 60 ms, and
  payloads from 9–160 KB to under 2 KB. The first frame should drop from ~350–450 ms to
  ~150 ms. This is the largest gain for everyday clicking.
- **Risk / effort:** medium–high / medium–large. `docs/architecture.md` records that
  the frame is recreated to avoid a stale offscreen list diff seen in Flet 1.1.2. That
  must be re-tested on 1.1.4 first. Hidden screens also need explicit refreshes after
  journal changes.

### P5. Shorten journal loading

- **Cause here:** `transaction_identity` calls `get_position` per transaction, and the
  cost grows faster than the journal. The rest is autobean-refactor's parser.
- **Mechanism:** compute positions in one pass over the token stream. This is plain
  Python, with no Flet involvement. Vommet's isolates map to a worker process for the
  parser, since a thread still holds the GIL. Caching a parsed ledger, as Vommet starts
  from a local database, is a larger change with data-safety implications and needs its
  own investigation.
- **Expected gain:** about 0.5 s (realistic) and 8–10 s (large) from the one-pass
  change.
- **Risk / effort:** low / small–medium for the one-pass change.

### P6. Virtualise lists that can grow without bound

- **Vommet:** a `SliverList` timeline without keep-alives.
- **Flet mechanism:** `ListView` with `build_controls_on_demand` (the default) and
  `item_extent` or `prototype_item`, verified via the Flet MCP.
- **Expected gain:** for 1,000 rows, scrolling runs about 3× faster (12 → 35 fps) and
  starts 200 ms sooner. TextMoney's Operations page is already bounded at 50 rows,
  however, and Categories at 92 entries showed no stall. The gain today is small.
- **Risk / effort:** medium / medium, because all screens share one scroll view. Do this
  only where a list can grow without a bound.

## Not portable or not proposed

- **Engine frame pacing and window size.** The bare-spinner baseline loses about a third
  of its frame rate when maximised, with either renderer. This is Flutter's GTK
  embedder (flutter/flutter#191245, flutter/flutter#191425) and cannot be fixed from
  Python. Flutter 3.50.2 removes the window-size penalty; see the
  [Flutter 3.50 re-measurement](#flutter-350-re-measurement-44).
- **No GTK header bar; opaque view and default visual.** Flet's Linux runner uses a
  header bar on GNOME and an RGBA visual with a transparent Flutter view. Vommet uses
  neither. Changing this needs a forked build template (`flet build --template`).
  No cost was measured (GTK drew no frames of its own), so it is not worth a fork.
- **Patched `libgdk`.** This fixes a black window under Flatpak with Mesa 26.2.8, a
  correctness issue rather than speed. TextMoney ships an AppImage that uses the host
  GTK. Revisit only if TextMoney is ever packaged as a Flatpak.
- **Rust FFI and isolates.** There is no Flet equivalent beyond threads or processes in
  Python; this is covered under P5.
- **Native hover colour.** Flet's `Container` has no hover colour, only `on_hover`
  (verified via the MCP), so row hover stays a Python round-trip. No stall was
  attributed to it.
- **Smooth wheel scrolling.** It adds animation rather than removing work.

## Decision on #44

The Reduce Motion setting proposed in #44 already exists (2c64d92). Measured, it cuts
the theme transition to 2 frames but does not change navigation or dialog latency, which
is bound by Python and serialisation. Recommendation: narrow #44 to tracking the
upstream Flutter Linux pacing issues, with the spinner baseline above as the repeat
measurement. Carry the remaining work in new tickets P1–P5.

## Licences

Vommet is AGPL-3.0 (its `LICENSE`; Flatpak metadata says AGPL-3.0-only), as is its
upstream Commet. TextMoney itself is Apache-2.0 (its `LICENSE`). Only ideas were
reimplemented; no Vommet code, comments or structure were copied into TextMoney, and
none should be. Copying AGPL code would require TextMoney to adopt an AGPL-compatible
licence. The GTK patch Vommet carries is upstream GTK (LGPL) work and is not used here.

## Not measured

- Vommet's own frame rate and latency. That would mean scripting input into a signed-in
  messaging client. A manual comparison would scroll a long room in Vommet and the
  Transactions screen in TextMoney, at the same window size, while recording
  `WAYLAND_DEBUG=client` for each.
- The GNOME `enable-animations` toggle. Changing desktop settings was out of scope.
- Windows, Android and NVIDIA PRIME offload.

## Follow-up tickets

Opened as #95 (P3), #96 (P1), #97 (P5), #98 (P2) and #99 (P4). #44 was narrowed to
tracking upstream Flutter frame pacing. Targets as filed:


1. **Opening a transaction is slow on journals with many expenses.** Target: first frame
   under 300 ms with 3.8k transactions and under 500 ms with 36k; dialog message under
   30 KB. (P1)
2. **Screens with picture icons take over a second to appear.** Target: switching to
   Transactions with 41 picture icons sends under 100 KB and draws within 500 ms. (P2)
3. **Start faster on Linux by rendering with Skia.** Target: Linux client ready in under
   2.5 s on the reference machine, with no visible rendering regressions. (P3)
4. **Switching screens re-sends the whole screen.** Target: under 60 ms of Python and
   under 2 KB per switch on the realistic journal. Re-test the Flet 1.1.2 stale-diff
   workaround first. (P4)
5. **Large journals load slowly.** Target: remove the superlinear position lookup; the
   large synthetic journal loads at least 8 s faster. (P5)

## After the follow-ups

Measured on 2026-12-10 with the release Linux client from `uv run inv build-linux`, which
now renders with Skia. "Before" is `main` at a470ce1 in a temporary checkout, run with the
same client. Before and after runs alternated so both saw the same machine load (load
average 3–8, from other work on the machine). Medians of two runs; the large journal ran
once per side. Raw results are in the ignored `build/perf/results*` directories.

| Action | Before | After | Target | Met |
| --- | --- | --- | --- | --- |
| Open transaction dialog, realistic: Python / first frame / message | 1,194 ms / 1,538 ms / 368 KB | 215 ms / 363 ms / 31 KB | first frame ≤ 300 ms, ≤ 30 KB | close |
| Open transaction dialog, large: first frame / message | 46.7 s / 3.5 MB | 0.56 s / 99 KB | ≤ 500 ms | close |
| Close transaction dialog, realistic: Python | 174 ms | 28 ms | ≤ 60 ms | yes |
| Switch to Transactions with picture icons: message / first frame | 2,768 KB / not drawn within 2 s | 142 KB / 655 ms | ≤ 100 KB, ≤ 500 ms | no |
| Switch to Settings with picture icons: message / first frame | 1,301 KB / 924 ms | 83 KB / 316 ms | ≤ 500 ms | yes |
| Switch to Budgets with picture icons: message / first frame | 1,141 KB / 963 ms | 105 KB / 536 ms | — | — |
| Switch to Settings, no icons: message | 73 KB | 62 KB | ≤ 2 KB | no |
| Other screen switches, no icons | 130–225 ms Python, 9–156 KB | unchanged (headless A/B within 5%) | ≤ 60 ms, ≤ 2 KB | no |
| Load large journal outside the UI | 45–57 s | 40–50 s | 8 s faster | about 5–8 s |
| Large journal, app ready in the GUI | 63.4 s | 49.8 s | — | — |
| Linux client ready (from the 2026-12-09 runs) | 3.7–3.9 s with Impeller | 1.7–2.1 s with Skia | ≤ 2.5 s | yes |

Notes:

- The dialog targets were set from figures taken at load average 4–6. The after values
  are within measurement noise of them, while the before values doubled under the same
  load, so the change itself meets its intent.
- Picture icons are now cached files (#98). Transactions still sends 142 KB with 41
  picture icons, because every row and filter option carries an absolute path and a
  tooltip; before, each carried the whole picture.
- Screen switching (#99) stopped at the spike's go/no-go rule. Keeping every screen
  mounted made every switch send 86 KB and the first page 268 KB, because
  `_refresh_labels` rebuilds the wrapper controls of all screens on each call. Only the
  timezone options were trimmed (they now rely on Flutter showing the key as the label).
  Reaching the target needs screen wrappers that are built once and reused; that is a
  larger refactor of `_build_screens` and is left for a separate decision.
- Remaining load time is autobean-refactor's parser, out of scope by decision D5.

## Flutter 3.50 re-measurement (#44)

Flet 1.2.0.dev1 (pre-release, 2026-12-09) is the first Flet that ships Flutter 3.50.2
([`.fvmrc`](https://github.com/flet-dev/flet/blob/v1.2.0.dev1/.fvmrc)). Flutter 3.50
renders into a Wayland subsurface, and 3.50.2 carries the cherry-picked
[flutter/flutter#195287](https://github.com/flutter/flutter/pull/195287), which stops
redrawing the GTK window on every frame.

Measured on 2026-12-10 on the machine above with `baseline.py`, Skia, each Flet's stock
desktop client and no TextMoney code. Three runs per cell, with the versions alternated.
Load average 4–6. Both versions were maximised to the same 1920×1032 logical window.
CPU is a percentage of one core over five seconds of spinner, read from `/proc`.

| Bare spinner | Flet 1.1.4, Flutter 3.47.9 | Flet 1.2.0.dev1, Flutter 3.50.2 |
| --- | --- | --- |
| fps, 1280×720 | 53–55 | 59–60 |
| fps, maximised | 37–52 | 57–60 |
| p95 frame gap, maximised | 28–36 ms | 18 ms |
| Client CPU | 64–70% | 10–20% |
| gnome-shell CPU | 12–25% | 17–31% |

One maximised run of the 1,000-row scrolling lists:

| Animated scroll, maximised | Flutter 3.47.9 | Flutter 3.50.2 |
| --- | --- | --- |
| `Column` | 9 fps | 14 fps |
| `ListView` | 19–33 fps | 48 fps |
| `ListView` with `item_extent` | 25–27 fps | 52–54 fps |

The window-size penalty in the spinner is gone, and the client uses about a quarter of
the CPU. gnome-shell is within noise. The 3.50 client created a desynchronised
`wl_subsurface`, confirming the new path. There was no black window or hang.

TextMoney itself was measured with `run_probe.sh` on the realistic journal and Skia. Each
version used its own extension-enabled client from `uv run inv build-linux`, Flet 1.2
from a trial upgrade that is not on `main`. Medians of two alternating runs at load
average 3–6, plus one maximised run each:

| Realistic journal | 1280×720, Flet 1.1.4 → 1.2.0.dev1 | Maximised, Flet 1.1.4 → 1.2.0.dev1 |
| --- | --- | --- |
| Screen switch, first frame | 278–498 → 189–377 ms | 198–684 → 160–435 ms |
| Theme switch, first frame | 281–322 → 194–222 ms | 322–394 → 155–207 ms |
| Open transaction dialog, first frame | 360 → 272 ms | 287 → 360 ms |
| Scroll Transactions, fps | 18–28 → 29–45 | 15–22 → 25–43 |
| Scroll Categories, fps | 17–37 → 21–59 | 14–36 → 17–57 |
| Scroll start, first frame | 37–59 → 11–15 ms | 43–70 → 14–19 ms |

Python time per action and app start are unchanged within noise. Flutter 3.50 shortens
what happens after Python is done, not the Python work that #99 tracks.

What remains upstream does not affect this 60 Hz display.
[flutter/flutter#191245](https://github.com/flutter/flutter/issues/191245) still tracks a
fixed 60 Hz frame clock, with display-driven VSync in review as
[flutter/flutter#196776](https://github.com/flutter/flutter/pull/196776).
[flutter/flutter#191425](https://github.com/flutter/flutter/issues/191425) is still open
but was reported against 3.47. Flutter 3.50 also brings new Wayland issues:
start-up or resize hangs
([flutter/flutter#196529](https://github.com/flutter/flutter/issues/196529),
[flutter/flutter#196663](https://github.com/flutter/flutter/issues/196663)) and a stale
scale when a window moves between monitors
([flutter/flutter#196476](https://github.com/flutter/flutter/issues/196476)).

Reproduce: create a separate environment with `flet==1.2.0.dev1` and
`flet-desktop==1.2.0.dev1`. Run `baseline.py` with `FLET_NO_IMPELLER=1`,
`WAYLAND_DEBUG=client` and optionally `PROBE_MAXIMIZE=1`, once with each environment's
Python. Summarise with `analyze.py`.
