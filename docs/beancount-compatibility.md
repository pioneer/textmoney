# Beancount ecosystem compatibility

Use only disposable journals for these checks. Automated comparisons, basic
loading and verified GUI/report behavior are different levels of evidence.
See [the supported journal profile](journal-format.md) before testing an existing
book. External-tool setup below is separate from TextMoney's
[development environment](development.md#setup-and-run).

## Prepare external tools

Install Python tools in a separate Python 3.13 environment; this does not modify
TextMoney's project environment or system Python.

**Ubuntu:** use uv's
[official standalone installer](https://docs.astral.sh/uv/getting-started/installation/).
Inspect the installer before running it if desired:

```sh
sudo apt update
sudo apt install curl
curl -LsSf https://astral.sh/uv/install.sh | sh
. "$HOME/.local/bin/env"
```

**Arch Linux:** use the official repository package:

```sh
sudo pacman -Syu uv
```

On either distribution:

```sh
uv python install 3.13
COMPAT="$HOME/.local/share/textmoney-compat-venv"
uv venv --python 3.13 "$COMPAT"
uv pip install --python "$COMPAT/bin/python" \
  'beancount>=3,<4' beanquery fava
```

Check versions and executable provenance:

```sh
COMPAT="$HOME/.local/share/textmoney-compat-venv"
"$COMPAT/bin/python" -c \
  'from importlib.metadata import version; print(*(f"{name} {version(name)}" for name in ("beancount", "beanquery", "fava")), sep="\n")'
"$COMPAT/bin/bean-check" --version
"$COMPAT/bin/bean-query" --version
"$COMPAT/bin/fava" --version
command -v rledger && rledger --version
```

The official query executable is `bean-query` with a hyphen.
Use the environment's explicit `bean-check` path: RustLedger may install
`bean-*` compatibility wrappers, so an unqualified command can select a
different implementation. These unpinned external installs may be newer than
the [verified baseline](#verified-tool-provenance-and-limits).

### RustLedger

**Ubuntu:** in a separate download directory, download the Linux x86_64 GNU
archive and matching `.sha256` from
[RustLedger v0.24.0](https://github.com/rustledger/rustledger/releases/tag/v0.24.0),
the version used in compatibility CI. Verify the checksum before extracting:

```sh
sha256sum -c rustledger-v0.24.0-x86_64-unknown-linux-gnu.tar.gz.sha256
```

Only after verification succeeds:

```sh
tar -xzf rustledger-v0.24.0-x86_64-unknown-linux-gnu.tar.gz
install -Dm755 /path/to/extracted/rledger "$HOME/.local/bin/rledger"
```

Replace the source path with the extracted executable and put `~/.local/bin`
on `PATH`. This is an upstream binary, not an Ubuntu repository package.

**Arch Linux:** the community-maintained
[rustledger-bin AUR package](https://aur.archlinux.org/packages/rustledger-bin)
provides prebuilt binaries. Review its build files before using an already
configured AUR helper, for example:

```sh
yay -S rustledger-bin
```

### RustFava

The compatibility command searches `RUSTFAVA_APPIMAGE`, `~/Applications` and
`~/AppImages` for a rustfava AppImage. Set the environment variable when yours
is elsewhere. Its `--appimage-version` output identifies the AppImage runtime,
not the application's version. Launch needs GTK; `--help` and `--version` are
not headless validation commands. Discovery/runtime checks do not verify GUI
loading or reports; use the [manual checklist](#manual-gui-checklist).

## Test a disposable journal copy

Never point tools at a live or actively synchronized journal. Make a local copy:

```sh
SOURCE=/path/to/textmoney.beancount
TEST_DIR="$(mktemp -d)"
cp -- "$SOURCE" "$TEST_DIR/textmoney.beancount"
JOURNAL="$TEST_DIR/textmoney.beancount"
```

Then check and query that copy with explicit tools:

```sh
COMPAT="$HOME/.local/share/textmoney-compat-venv"
"$COMPAT/bin/bean-check" "$JOURNAL"
"$COMPAT/bin/bean-query" "$JOURNAL" \
  'SELECT account, currency, SUM(number) GROUP BY account, currency'
rledger --version
rledger check "$JOURNAL"
rledger report --format json "$JOURNAL" balances
```

To open Fava locally:

```sh
"$COMPAT/bin/fava" "$JOURNAL" --host 127.0.0.1 --port 5000
```

Open `http://127.0.0.1:5000` while it runs. Compare currency-specific balances
and reports across engines and follow the manual GUI checklist below.
Passing `bean-check` establishes syntax and Beancount validation, not safe
TextMoney editing of every valid feature or equivalent reports in another engine.
Parser/loading success alone does not verify Accounts, Journal, Balance Sheet
or Income Statement screens. Fava and RustFava require separate verification.

Before sharing, replace payees, narrations, display names and institution-specific
account path components consistently **in the copy**. Preserve posting
relationships, hierarchy, currencies, amounts, precision, dates, IDs and relevant
metadata types. A merely renamed journal can still expose financial information;
never commit real financial data.
Stop the tools and remove only your temporary test directory when finished.

## Current automated baseline

Category budgets have a separate, mandatory reference suite in
[`tests/test_budgets.py`](../tests/test_budgets.py), run by `uv run inv check`.
It compares native directives, daily allocations, direct/aggregate/cumulative
reports, actuals, conversions and display precision against pinned **Fava
1.30.16**. Fava/Beancount are development-only references; production retains
TextMoney's explicit-posting model and lossless parser. See
[Budgeting](budgets.md). The optional cross-engine baseline below is unrelated
to the budgeting runtime and does not replace these parity assertions.

Run the synthetic cross-engine checks with:

```sh
uv run inv check-compat
RUSTFAVA_APPIMAGE="$HOME/AppImages/rustfava.appimage" uv run inv check-compat --strict
```

`check-compat` validates one synthetic, single-file journal only. It compares
all 35 explicit posting rows and 12 account/currency balances across TextMoney,
official Beancount, Beanquery and RustLedger. It also checks Fava's public
annual interval-report API. The fixture covers ordinary income and expenses,
a partial reimbursement, opening and adjustment equity, inactive categories,
same-currency transfers, both exchange directions using `@`, an existing `@@`
exchange, source- and destination-currency transfer fees, and loan principal.
All amounts remain currency-separated and Decimal-exact in the comparisons.

Verified results:

| Measure | Result |
| --- | --- |
| Income for 2026 | 500 UAH |
| Expenses for 2026 | 84.25 UAH; 1 USD |
| Closing bank balances | 1382.50 UAH; 219.50 USD |
| Cash balance | 55 UAH |
| Loan liability balance | -90 UAH |
| Category balances | Groceries 80 UAH; inactive category 3 UAH; fees 1.25 UAH and 1 USD |

The suite reports optional engines as `SKIPPED`, never as a pass. Strict mode
requires Beanquery, Fava, RustLedger and a discoverable rustfava AppImage. It
checks that the AppImage runtime responds, but **does not test the RustFava GUI**.
CI installs RustLedger 0.24.0 with Rust 1.96.0 and runs the non-strict suite;
it does not install GUI applications or require a user AppImage.

When the experimental Ledgermill binding from issue #104 has been built
(`uv run inv ledgermill-build`), `check-compat` also compares its posting rows
with official Beancount and labels the result experimental. It is never required,
even with `--strict`. `uv run inv check-compat --probes` additionally classifies
the small probe journals in `experiments/ledgermill/probes` across Beancount,
RustLedger, Ledgermill and TextMoney. See
[the experiment's README](../experiments/ledgermill/README.md).

### Verified tool provenance and limits

| Engine | Version and executable | Automated result |
| --- | --- | --- |
| Official Beancount | 3.2.3; project Python package in `.venv` (the loader module path is printed by the command) | Loader validation, posting rows and unit balances pass |
| Beanquery | 0.2.0; `.venv/bin/bean-query` | CSV posting rows match official Beancount exactly |
| Fava | 1.30.16; `.venv/bin/fava` / `FavaLedger` API | No load errors; annual income and expense trees match the golden totals |
| RustLedger | 0.24.0; `/usr/bin/rledger` | Check, exact BQL posting rows and balances/income report commands pass |
| rustfava | AppImage at `~/AppImages/rustfava.appimage` | Runtime metadata available; journal loading and GUI reports not automated |

`rledger report --format json` can round fractional display values. The suite
therefore uses RustLedger's exact BQL query results for numeric comparisons,
while also checking that its balances and income report commands complete.
This avoids mistaking report formatting for a ledger discrepancy.

The RustFava AppImage was discovered without reinstalling it. Its
`--appimage-version` output identifies the AppImage runtime
(`type2-runtime` commit `75849dc`), not the RustFava application version.
Neither `--help` nor `--version` provides a headless CLI; both require GTK.
The current display-less environment could not launch its GUI. The user
previously reported opening the real journal in RustFava without visible errors;
that is user-reported evidence of basic loading only and was not independently
retested here. Do not infer report equivalence from that observation.

### Manual GUI checklist

Fava GUI pages and RustFava GUI reports have not been visually verified.
Perform these checks independently in each GUI:

1. Open only a disposable copy of the synthetic compatibility fixture.
2. Confirm the account hierarchy and representative entries in Accounts and
   Journal.
3. Check the Balance Sheet in UAH and USD separately.
4. Check the Income Statement for period totals and fee categories.
5. Inspect both `@` exchange directions, the `@@` exchange, and both fee cases.
6. Confirm custom TextMoney metadata and inactive historical categories load
   without visible errors.

The application does not claim support for all valid Beancount books. Its
production parser supports explicit-unit postings and a bounded form of
cross-currency exchange: one `@` annotation on the negative source posting,
including the app's explicit fee representation, or a fee-free `@` annotation
on the positive destination posting. `Posting.unit_price` keeps `@` distinct
from `Posting.total_price` (`@@`); valuation uses posting units multiplied by
the unit price with Decimal arithmetic and the posting sign. Ambiguous
multi-price exchanges, costs/lots, inferred amounts, plugins and
other unsupported accounting directives remain blocked. Transactions carrying
`@` are read-only in TextMoney's transaction editor/deleter so an unrelated edit
cannot silently rewrite them; with **Show Beancount features** on they can be edited as Beancount
text from **Details**. Transactions pasted as Beancount text follow the file's own rules (new
engine only; costs stay refused). The lossless directive-splice/append paths retain
their original text. New TextMoney exchange serialization remains `@@`; it was
not changed.

Real-journal regression remains a manual, disposable-copy procedure from the
prior audit. The private journal is not part of the compatibility command or
public CI. Never point checks at a live or actively synchronized journal; see the
[safe-copy instructions](#test-a-disposable-journal-copy).

## Stage 2 history

This section preserves the original experiment and its device-test findings.
Old package IDs, synthetic filenames, build numbers and checksums below describe
those historical builds, not the current release. Module/task references and
links use current diagnostic names. See
[current version metadata](development.md#version-metadata).

**Verdict: PASS for the bounded fixture profile (user-confirmed Android phone
test, 2026-10-18).** At the start of Stage 3 the user confirmed both PoCs passed.
The supplied screenshot shows Python 3.14.7 on Android completing the bundled
parser, Decimal balances, metadata, edit and append checks. This does not establish
a complete Beancount engine: the scope and unsupported accounting below remain.

Stage 1 storage is **PASS, user-confirmed on a physical phone on 2026-10-18**.
Its implementation, package ID, preference key and native SAF bridge are
preserved. In Stage 3 both original screens remain under **Technical diagnostics**.
The **Run Beancount diagnostics** button accesses only bundled synthetic fixtures, never the
selected folder or real financial files.

## Libraries evaluated

| Library | Evidence and capability | Decision |
| --- | --- | --- |
| LaunchPlatform `beancount-parser` **1.2.3** | MIT; pure `py3-none-any` wheel; only dependency Lark. Latest release/repository push 2024-05-09. Flat Lark syntax tree with comments/source positions, not grouped accounting objects or a validator. Basic fixture parses, but valid `pushtag`/`pushmeta` fixture fails at line 7. | Useful syntax candidate/control, not preferred for new production parsing. Older maintenance activity and incomplete tested Beancount 3 syntax. |
| `autobean-refactor` **0.3.1** | MIT; release/repository push 2026-05-17. Pure `py3-none-any` wheel; Lark and typing-extensions. Typed, lossless token/tree model; basic and advanced fixtures round-trip exactly. No booking, balancing validation or complete accounting engine. | Preferred tested candidate for source-aware reading/editing; bounded Android device test passed. |
| Lark **1.3.1** | MIT, pure Python. Exact version pinned because autobean uses Lark internals. No optional native regex backend required by this experiment. | Shared runtime parser dependency; revalidate on upgrades. |
| Official `beancount` **3.2.3** | Full desktop loader, booking, validation and inventory calculations. Depends on click, python-dateutil and regex; parser is a native `_parser...so` here. Published wheels cover Linux/macOS/Windows, not Android. | Desktop development/test oracle only; **not** in APK dependencies. |

These are tested versions, not a claim of full Beancount 3 conformance. Source
inspection confirmed the official loader unconditionally imports its native
parser. Many inventory/booking modules are Python, but a supported complete
pure-Python loader/engine was **not verified** among these candidates.

### Official engine on Android

`uv run inv probe-beancount-android` performs pip's binary-only dry run for
CPython 3.14 / `android_24_arm64_v8a`, checking PyPI and Flet's wheel index.
It returns the expected failure: **No matching distribution found for
beancount==3.2.3**. PyPI release inspection also showed no Android wheels.
Linux manylinux wheels cannot substitute for Android/Bionic wheels.

The upstream source build uses Meson, a C toolchain and Flex/Bison-generated
parser sources. No source cross-compilation was attempted: Android wheels for
the chosen CPython/ABIs, dependency compatibility and device validation would
be a separate native-packaging effort. Alternatively, translating lossless
models to official engine directives and repackaging selected Python modules
would require substantial semantic/integration work, not a drop-in supported
engine. Neither route is implemented or claimed successful here.

### Accounting engine in the apps

The Android, Linux and Windows apps contain the [accounting engine](../engine/README.md)
(Ledgermill 0.3.0, not the official Beancount). **Settings → Beancount → Open journals with the new
engine** opens journals with it; it is on by default, and turning the switch off goes back to
TextMoney's own reader. Changes are written the same way with either
reader: only the changed entries are parsed again, and the chosen reader checks the whole result.
**Run Beancount diagnostics** also checks it, on synthetic journals built in the code.

With the engine, a transaction may leave out one amount, a posting's currency, or a price's number
or currency, as Beancount allows (`Assets:Cash` with no amount, `Expenses:Food 4.50`,
`Assets:Cash EUR`, `-10 USD @ EUR`, `USD @ 0.92 EUR`). TextMoney shows the amounts Beancount works
out and counts them in balances, reports and budgets, and opening or changing other entries never
writes them into the file. A posting that works out to exactly zero is not a posting, as in
Beancount. Changing such a transaction in a form writes its amounts in full, on the lines the form
sets, and keeps its comments, metadata, tags and links. The established reader still refuses these
journals, and shares or currency bought at a recorded cost (`{...}`) stay refused either way.

With the engine, an account or category may be closed with `close` (`2026-03-01 close Assets:Old`).
It is shown as closed with its date, keeps its history and reports, and is not offered for new
entries once its closing day is past. A transaction dated after the closing day is refused, in a
form with a message and in a hand-written journal at its line; the closing day itself still counts
as open. Closing a parent does not close its children, and a balance may stay on a closed account.
Closing is separate from the Active setting, which only hides an item and can be turned back on.
The `close` lines are never changed when other entries are edited, and Beancount's own rules apply
to a `close` of an account that was never opened, dated before its `open`, or given twice (the
journal stays closed at that line). The established reader still refuses `close`.

With the engine, a `balance` line is a balance check, judged by the engine with Beancount's rules: it
looks at transactions dated before the written day, counts sub-accounts, only the check's currency
and a tolerance of the written `~` or one unit of the last written decimal place. A check that fails
does not close the journal: it is shown on the account, in the warning line above the screens and
after a change that breaks it. A check before its account's `open`, in a currency the account does
not declare, or two different amounts for one account, currency and day, close the journal at that
line, as Beancount reports them as errors. The **Check balance** dialog asks for an exact match
before it writes a line, which is stricter than Beancount's tolerance: a later one-unit change to
the history of a check written with two decimals still passes. Its figure is worked out in Python
with the same rules; the engine reads the candidate journal before anything is written, and a
disagreement writes nothing. The established reader still refuses `balance`.

With the engine, a `pad` line is read as Beancount reads it: it fills the gap between an account's
transactions and the next `balance` check of that account (often an opening balance), and the account
holds what the check says. The amount appears in the account's history on the pad's day as **Filled in
for a balance check**, marked **Calculated**. It is worked out by the engine on every read, never written
to the file, and cannot be edited or deleted; **Details** names the `pad` and `balance` lines, which are
changed in the file. The `pad` and `balance` lines stay as written when other entries are edited. A
`pad` that fills nothing (no later check of its account, a check that already holds, a second `pad`
before the same check, a `pad` on the day of its check) closes the journal at the `pad` line, as
Beancount reports it, and so does a change in TextMoney that would leave one with nothing to fill.
With the engine, an account may declare no currency (it takes any) or several, and a category may
declare currencies. The written order of the codes on the `open` line is kept, and a posting or
`balance` in a currency the account or category does not declare closes the journal at its line, as
in Beancount. The established reader still refuses these declarations. In the app, an account holds
a separate balance for each currency and appears in each currency's card on Home and Accounts;
Accounts ends with a "No currency yet" card for accounts that declare none and hold nothing.
A transaction that mixes currencies without a price stays refused (#148). The engine reads `open` currencies in
no fixed order, so TextMoney puts them back in the written order; it refuses a currency listed twice
on one `open` line (`EUR,EUR`) as a syntax error, where Beancount reads it as one.

With the engine, any `Equity:` account opens, under the code Beancount accepts, with currencies and
a `close`. TextMoney lists none of them, offers none in a form and never writes to them: their
transactions are shown read-only and named (the `name` metadata, else the last part of the code),
in the list and in the history of the other account, and they change account balances. An equity
posting is never income or an expense, but a category line in the same transaction counts as written,
so a manual closing entry from an income category to an equity account reduces that month's income,
as Fava shows it. Currencies declared on `Equity:Opening-Balances` and `Equity:Balance-Adjustments`
are kept: a posting in another currency closes the journal at its line, and an opening balance or a
balance adjustment in another currency is not saved. TextMoney never changes either declaration, and
neither can be closed. The established reader still refuses these declarations and other equity
accounts.

With the engine, currency codes follow Beancount's syntax: `VT`, `BRK.B`, `VANGUARD` and `/ABC`
open, are shown as written, and are offered by the currency menus of the forms; a new account and
**Journal display currencies** take any such code. Notification rules, the notification review form
and first-run setup keep three-letter codes. Amounts keep all their decimals (up to 12 integer
digits) and are shown without rounding, at least two decimals: `0.125`, `1.500` shown as `1.50`. A
transaction with an amount of more than two decimals, or a price of that kind, is read-only
(**Details** only, with **Edit as Beancount** while **Show Beancount features** is on), and so is an account's opening balance of that kind: the forms keep two
decimals, so nothing is ever rounded. Transactions dated after today open and are checked in full.
Today's balances on Home and Accounts leave them out until their day, they are listed under an
**Upcoming** day heading and are read-only, and reports and budgets count them by their date, as
Fava does. An exchange written with a total price (`@@`) whose other amount is left out is still refused
when the total does not divide evenly by the units: Beancount works the left-out amount out with
rounding noise (`490.5599999999999999999999998` for `490.56`), which no longer matches the written
total exactly. The established reader still refuses all of these.

With the engine, `query` lines (saved queries) and these options open, and TextMoney never changes
them: `title`, `operating_currency`, `render_commas`, `documents`, `booking_method`,
`long_string_maxlines`, `conversion_currency`, `account_previous_balances`,
`account_previous_earnings`, `account_previous_conversions`, `account_current_earnings`,
`account_current_conversions`, `account_unrealized_gains` and `account_rounding`. They are the
options that change nothing in how TextMoney reads postings. Every other option closes the journal
at its line with a message that names the option, among them the ones that rename the account
roots (`name_assets` and the like), `display_precision`, `tolerance_multiplier` and the tolerance
options the engine refuses. An option line written again with the same value opens. A supported
option the engine's parser refuses (`render_commas "maybe"`, or a second `title` or other
single-value option with another value) is refused as a syntax error at its line, although
Beancount accepts it. `option "documents"` pointing at a missing folder opens, as a `document` of a
missing file does. The established reader still refuses `query` and all options but `title` and
`operating_currency`.

A padding is refused like any other transaction when it is dated before the account's `open` or
after its `close`. Dated after today it is upcoming, like a transaction. Changing an earlier transaction
changes the calculated amount, so the check still passes: a transaction missing before the check
therefore stays unnoticed. TextMoney does not add, edit or remove `pad` lines. The established reader
still refuses `pad`.

A journal the established reader opens gives the same accounts, categories, transactions, budgets,
prices and balances with the engine, and `check-compat` compares both on the fixture. A heading on
the first line, dates such as `2026-1-2` or `2026/01/02`, other backslash escapes such as `\q` in
quoted text, a lowercase `option "operating_currency"` and a last line of only spaces or tabs with
no line break after it open as with the established reader:
TextMoney gives the engine an adjusted copy with the same lines, and the file is not changed. The
engine follows Beancount more closely in places, so with the engine the following journals stay
closed, unchanged, with the line named:

| Journal | Note |
| --- | --- |
| The same metadata key twice on one entry | Beancount refuses it too |
| A `note` dated before its account opens, or a whole-number `@@` total that does not balance exactly | Beancount reports these errors; the established reader does not check them |
| A line holding only `*` or `#` | Beancount refuses it too |
| An indented comment with no entry above it (after a blank line, a heading, an option or an unindented comment) | Beancount refuses it too; TextMoney offers to repair it (#131) |
| A letter used as a flag, such as `P`, or a number ending in a decimal point, such as `2.` | Refused on purpose, with its own message |
| A date whose year has more than four digits, such as `02026-01-03` | |
| An unindented comment between an entry's first line and its indented lines | Beancount refuses it too |
| `close` of `Equity:Opening-Balances` or `Equity:Balance-Adjustments` | Refused on purpose: TextMoney records opening balances and adjustments there |
| A `balance` with a negative tolerance, such as `~ -0.5` | Refused as a syntax error at its line; Beancount reads it and always fails the check |
| Two `balance` lines for one account, currency and day with different amounts | Beancount reports an error; the journal stays closed at the later line |
| A line over 256 KiB | |
| Numbers over 28 digits, and calculations too large to evaluate | |
| A transaction that leaves out an amount Beancount cannot work out, such as two postings without amounts in one currency | Beancount refuses it too; the message says a left-out amount cannot be worked out from the other postings (#138) |
| One posting without an amount in a transaction that uses several currencies and has no exchange price | Beancount splits it into one posting per currency; TextMoney refuses it as it refuses the same transaction written out in full (#148) |
| A transaction that balances only within Beancount's tolerance, such as `1.5 EUR` and `2.25 EUR` with the rest left out | Refused as when the amounts are written, since TextMoney wants an exact balance |
| `\0`–`\7`, `\u`, `\v` or `\x` in quoted text, or a backslash at the end of a line inside quoted text | The engine reads the first as other characters; Beancount refuses the last |

Both readers refuse the rest alike. The wording can differ: an unknown account type or a word such
as `NULL` in place of a currency gives the syntax message, a division by zero in a price or metadata
names its line, the column of a syntax error may differ, and a journal with two separate faults may
name the other one (for example, an `include` before an earlier faulty transaction).

## Fixtures and verified behavior

Six small [synthetic files](../src/app/fixtures/beancount) are bundled:

- `main` includes `accounts`, `january`, `february`: 11 accounts, 14 transactions,
  opening balances, salary, expenses, UAH/USD/EUR, cash transfers, conversions
  with `@` and `@@`, fees, loan receipt/principal/interest, refund and split expense.
- IDs and ISO timestamps are **custom metadata conventions** (timestamps remain
  strings, not native intraday Beancount transaction dates). Tested metadata:
  strings, bool, date, Decimal, account token; tags, links, posting metadata,
  inline/block comments and descriptive custom/event/note/price directives.
- `advanced`: plugin declaration, inherited tag/metadata, inferred amount,
  cost lot, pad and balance assertion. Official engine loads it without errors;
  lossless parsing/editing preserves it; our small calculator **refuses** it.
- `unknown`: unknown dated `quantum` directive, rejected by both candidates and
  official Beancount. Rejection produces no rewritten output.

The [shared experiment](../src/app/beancount_diagnostics.py) does only syntax, editing and
explicit posting-quantity aggregation using `Decimal` (local precision 50).
It sums units by **account and currency**, with half-open date ranges
`[start, end)`. Price annotations are preserved, **not used for valuation**.
No currency mixing, floating-point arithmetic, inferred postings or lot-booking
rules are implemented.

Desktop comparisons use official `loader.load_file` (zero errors for both valid
books) and `ops.summarize.balance_by_account`. All account/currency balances and
period totals, account declarations, transactions and tested metadata agree.
Official booking may reorder postings by currency; comparisons use account/unit
identity rather than assuming source order. Autobean's account-valued metadata
is a typed `Account` token, while official metadata is a string; tests explicitly
normalize that known model difference.

| Result | Shared Decimal result = official Beancount 3 |
| --- | --- |
| Closing Bank / Cash | 47180 UAH / 1750 UAH |
| Closing USD / EUR | 150 USD / 85 EUR |
| Loan liability | -4000 UAH |
| January net expenses / signed income | 1120 UAH / -30000 UAH |
| February net expenses / signed income | 400 UAH / -10000 UAH |
| After appending 12.34 UAH expense | Bank 47167.66 UAH; Food 1112.34 UAH |

Credit-sign income is negative, per Beancount conventions. The refund reduces
expenses. These are **unit balances/movements**, not a converted net-worth report.

## Safe writing and editing scope

- A new synthetic transaction is built with autobean's model/Decimal APIs and
  appended without reserializing the original text. Tests write this to temporary
  files and re-load it with the official engine. Android checks the same operation
  in memory only. Append preserves even unknown text but cannot make invalid
  input valid; it is not validation.
- Existing transaction narration is edited by a unique `id`. Tests compare the
  entire result to a single expected string replacement: comments, whitespace,
  metadata, tags, include lines and unsupported accounting directives are
  otherwise identical. LF and CRLF preservation are tested. Missing/duplicate
  IDs and unknown syntax explicitly refuse editing.
- No complete rewriter, arbitrary field editing, merge, file mutation action or
  new storage integration was added. A future save must still use Stage 1
  conflict checks/backups and validate the resulting book.
- The calculator refuses plugins, pad/balance directives, inherited context,
  cost lots and missing/partial posting amounts, even outside the requested
  period. In this compatibility check, includes resolve only literal relative
  names in an explicit in-memory bundle; missing files, cycles, absolute/traversal
  paths and globs fail explicitly. The app itself follows includes by
  [Beancount's rules](journal-format.md#journals-of-several-files), also through
  Android folder access.
- Neither pure parser validates accounting. A regression deliberately supplies
  an unbalanced transaction: parsers and unit summation accept it; the official
  engine rejects it. This is an important boundary, not a complete engine PASS.

## Commands and results

All project commands ran through uv/Invoke; package additions used `uv add`.
Host-specific SDK executable paths are omitted below.

| Command | Result |
| --- | --- |
| `uv add 'beancount-parser==1.2.3' 'autobean-refactor==0.3.1' 'lark==1.3.1'` | Pure runtime candidates added and locked |
| `uv add --dev 'beancount==3.2.3'` | Desktop oracle installed |
| `uv run inv probe-beancount-android` | Initially missing pip; after `uv add --dev 'pip>=25,<27'`, expected no Android binary distribution |
| `uv sync` | Successful; lock retained |
| `uv run inv probe-beancount` | Basic/advanced/unknown capability matrix; official main: 30 entries, 0 errors; advanced: 18 entries, 0 errors; unknown: 1 lexer error |
| `uv run inv beancount-diagnostics` | Bounded experiment PASS on Linux CPython 3.13.15 |
| `uv run inv format check` / `uv run inv check` | Final format/lint/Pyright pass; **94 tests passed**, including 28 new parser/packaging tests and existing storage regressions |
| `uv run inv build-android` | Build 3 succeeded; then rebuilt with grammar-resource extraction (below) |
| `uv run inv check-beancount-apk` | Initial APK failed grammar-extraction check; final APK passed and its exact Python payload executed successfully on host CPython 3.14.7 |
| `aapt dump badging`, `apksigner verify --print-certs`, `sha256sum` on final APK | App identity/build 3 verified, same debug signing certificate, checksum below |
| `adb devices -l` | No connected Android device; no phone parser run |

Flet MCP verified Button/Text APIs and build CLI; documentation search for async
handlers had no indexed results, so the pinned imperative event pattern was reused.

### Android packaging finding

Flet 1.0.1 uses zipimport for pure packages on Android. Both parsers open `.lark`
grammar files through **filesystem-relative `__file__` paths**, which fails when
their code/data exist only in a ZIP. Lark also loads grammar resources.
The first compiled APK revealed this issue during payload inspection.

The supported `[tool.flet.android].extract_packages` setting now lists
`autobean_refactor`, `beancount_parser`, `lark`. Final APK inspection proves these
packages and grammars are in `assets/extract.zip`, not just sitepackages.zip.
All six fixtures and compiled action code are in `assets/app.zip`.
`check-beancount-apk` checks this layout and runs those **exact APK archives**
with Flet's host CPython 3.14.7, including zipped application-resource reads.
This provides packaging/Python-version evidence, **not Android runtime evidence**.

Official Beancount, regex and pip remain development-only and are not required
by the button. Android packaging succeeded for ARM64, ARMv7 and x86_64. Windows
wheels exist for the official oracle, but Windows execution was not tested.

## Recommendation and remaining effort

1. **Use Beancount 3 text as the candidate interchange/source format**, with
   autobean-refactor for source-aware parsing and narrow lossless edits. Allow
   roughly **2-4 days** to integrate a deliberately restricted format profile,
   source addressing and the already-tested save protections after phone success.
2. For **general accounting**, prefer the official engine over recreating its
   interpolation, balancing tolerances, inventories, booking, plugins and cost
   semantics. Keep it as the desktop validator/oracle. Next investigate building
   supported Android wheels: estimate **3-7 engineering days for initial
   feasibility**, **1-2 weeks** including ABI/device hardening, with uncertainty.
   Review upstream GPL-2.0-only distribution obligations before production.
3. A shared pure-Python layer is practical for **explicit-unit balances and
   bounded period totals**. A complete shared pure-Python Beancount 3 engine is
   **not established** by this PoC. Do not promote this accumulator to one.
   If Android native packaging is unacceptable, explicitly choose a restricted
   accounting profile or reassess architecture; a parser-to-official-Python-core
   adapter would need several weeks of conformance work, not this small PoC.

The immediate phone-execution blocker was resolved by the user-confirmed PASS.
General engine/native packaging limitations above remain. Stage 3's restricted
expense journal is documented separately in [MVP 0.1](mvp-0.1.md).

## Historical Stage 2 APK and phone test

These build 3 results describe the successful PoC. The output path is reused by
newer builds. [MVP 0.1](mvp-0.1.md) is another historical report, not the current
APK guide. Use [published releases](https://github.com/pioneer/textmoney/releases/latest)
and [current device checks](testing.md#transaction-and-device-checklist).

- Historical local APK produced in `build/apk/`, approximately 135 MiB.
- Version 0.1.0, build **3**, package `com.pioneer.financepoc`, Android 7.0+.
- SHA-256: `d1dde3d771bc5df82d08e840dfccba5e5f97128110264760f4971761dd1ef8a7`.

1. Open TextMoney and tap **Run Beancount diagnostics** (under **Technical diagnostics** in MVP).
   No folder selection
   or real files are needed. Allow several seconds for parser construction.
2. Expect **PASS: bounded Beancount fixture experiment**, versions, 4 files /
   11 accounts / 14 transactions, metadata, balances, period totals, lossless edit,
   append and explicit unsupported/unknown-feature diagnostics.
3. Repeat once; confirm the same results and that existing Storage PoC controls
   still work. Its selected folder/draft are not used by the parser experiment.
4. Share PASS/FAIL text, phone model/Android version and logs on failure:
   `adb logcat -v time -s flet.python flutter AndroidRuntime`. Do not share real
   financial contents. Unexpected failures show FAIL and retain traceback logging.

Even a phone PASS certifies only this **bounded fixture profile**, not arbitrary
Beancount books or availability of the official Android engine. The user has
confirmed this bounded test passed; no commits or pushes were made.

Sources: [LaunchPlatform parser](https://github.com/LaunchPlatform/beancount-parser),
[parser 1.2.3 metadata](https://pypi.org/pypi/beancount-parser/1.2.3/json),
[autobean-refactor](https://github.com/SEIAROTg/autobean-refactor),
[autobean 0.3.1 metadata](https://pypi.org/pypi/autobean-refactor/0.3.1/json),
[official Beancount](https://github.com/beancount/beancount),
[official 3.2.3 wheel metadata](https://pypi.org/pypi/beancount/3.2.3/json),
[Flet wheel index](https://pypi.flet.dev/),
[pinned Flet packaging source](https://github.com/flet-dev/flet/blob/v1.0.1/sdk/python/packages/flet-cli/src/flet_cli/commands/build_base.py).
