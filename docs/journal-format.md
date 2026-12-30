# Supported journal format and editing

This is the current format contract, not the original MVP profile. TextMoney uses
`autobean-refactor` for lossless parsing and targeted edits, with its own bounded
accounting model. It is not a full Beancount loader or booking engine.
Fava and official Beancount are development-time references, not runtime engines.

## One journal

TextMoney opens one UTF-8 financial journal at a time. New journals are called
`textmoney.beancount`; an existing file opens under its own name if it ends in
`.beancount` or `.bean` (any letter case). Names with path parts or control
characters, very long names, TextMoney's own backup copies, `storage-test.beancount`
and symbolic links are refused.
A journal is that main file and everything it
[includes](#journals-of-several-files). Declarations, transactions, journal
options and budgets live in those files. There is no private working ledger,
database or separate budget store. Backups and Android recovery records are
described in [Data safety](data-safety.md).
Storage diagnostics use a separate `storage-test.beancount` file and backup
namespace; legacy `poc-test.beancount` files are not migrated or rewritten.

### Journals of several files

`include` lines work as they do in Beancount:

- The main file is read first, then what it includes in order, then what those
  files include.
- The name is relative to the folder of the file the line stands in. It may be a
  pattern (`*`, `?`, `[…]`, `**`). Names that start with a dot match only a
  pattern part that starts with a dot.
- A name or pattern that matches nothing is an error, and so is a file reached
  twice, also through a cycle.
- Each file is parsed on its own: a quoted text or an entry cannot continue in the
  next file.
- In included files, `plugin` lines are ignored, and so are the options Beancount
  ignores there; `operating_currency` adds to the main file's. TextMoney still
  refuses an unknown option, a value Beancount refuses and the five account root
  options, in any file.
- TextMoney does not open `.gpg` or `.asc` files, and no include may match one of
  its own backups. At most 1000 files can be included.
- On Windows and Linux an include may name a file outside the journal's folder.
  On Android it cannot, because the app can only see the chosen folder.

Every listed file must be readable. Otherwise the journal is not opened, no
balances are shown, and the message names the file and the `include` line.
Dates decide what counts first, as usual; entries of one day are listed in
reading order of their files.

Where TextMoney writes:

| Change | File |
|---|---|
| New transaction, transfer or imported notification | The one chosen under **Save to**, which starts on the file chosen last on this device. A new fee category goes with it. |
| Edit or delete | The entry's own file, also when its date changes. |
| New account, category, budget, balance check or `operating_currency` | The file that holds the last entry of that kind, else the main file. |

One save can change up to three files, such as a refund and the expense it links
to. Files are written one after another, and only in an order where stopping
halfway is harmless: after each file but the last, the journal still opens with
the same balances. When there is no such order, nothing is written. Moving a
category that is used in several files is refused for this reason.

TextMoney does not create, rename or split journal files and does not add
`include` lines. Nothing about files is written into the journal.

Example using the current output conventions:

```beancount
option "operating_currency" "UAH"

2026-01-01 open Assets:Cash UAH
  name: "Wallet"
2026-01-01 open Expenses:Food
  name: "Food"
2026-01-01 open Equity:Opening-Balances

2026-01-01 * "Opening balance"
  time: "09:00:00"
  Assets:Cash 100.00 UAH
  Equity:Opening-Balances -100.00 UAH

2026-01-02 * "Synthetic shop" "Lunch"
  time: "12:30:00"
  Expenses:Food 12.34 UAH
  Assets:Cash -12.34 UAH

2026-01-01 custom "budget" Expenses:Food "monthly" 1000 UAH
```

Budget dates may be in the future. Accounting transactions may be too, with the new engine only;
forms save dates up to today. Budget
allocation follows effective dates, not the directive's physical position in the
file. See [Category budgets](budgets.md) for intervals, precision and history.

## Accounts, categories and dates

- Ordinary accounts are `Assets:` or `Liabilities:`. TextMoney creates each with
  exactly one currency code (three capital letters with the established reader; with the
  accounting engine any code Beancount accepts, such as `VT` or `BRK.B`). With the accounting engine, an
  account in a journal may declare none (any currency) or several, and a category
  may declare currencies; the declaration is never changed when other entries are
  edited. Negative liability balances represent debt.
- Categories are hierarchical `Expenses:` or `Income:` declarations.
  Technical codes use colon-separated ASCII segments starting with `A-Z`;
  display names support Unicode and use `name` metadata on `open`.
  This follows [refried's display-name convention](https://github.com/scauligi/refried#customization),
  matching Beancount's commodity `name` metadata.
- `Equity:Opening-Balances` offsets opening balances.
  `Equity:Balance-Adjustments` offsets balance-only receipts, which are neither
  income nor expenses. These are the only equity accounts TextMoney writes to.
  With the accounting engine, a journal may also declare other `Equity:` accounts, with
  currencies and a `close`: they are read-only, named in the transactions that use them, and
  never counted as income or expenses.
- New declaration dates default to today and can be backdated. Opening-balance
  effective dates are separate and cannot predate the account. A child category
  cannot become available before its declared parent.
- New reserved equity declarations use the effective transaction date and move
  earlier only when a new backdated posting requires it. Existing historical
  dates, including `1970-01-01`, are not normalized on load.
- An absent `textmoney-active` means active. Explicit boolean `TRUE` and `FALSE`
  remain supported; this is visibility/reactivation, not an accounting `close`.
  An inactive category parent makes its descendants unavailable for new entries.
- With the new accounting engine, a `close` gives its account or category a closing date: the
  closing day still counts as open, later transactions are refused, and the item is not offered
  for new entries after it. The `close` line is read and kept as written, closing a parent does
  not close its children, and a balance may remain. `Equity:Opening-Balances` and
  `Equity:Balance-Adjustments` cannot be closed, because TextMoney records opening balances and
  adjustments there. TextMoney does not write `close`.
- With the new accounting engine, a `balance` line is a balance check: the account (and its
  sub-accounts) must hold that amount of that currency at the start of the day written, counting
  transactions dated before that day. The engine judges it by Beancount's rules (the written `~`
  tolerance, else one unit of the last written decimal place), and a failing check opens and is
  shown. A check before its account opens, in a currency it does not declare, or with a different
  amount than another check of the same account, currency and day refuses the journal at that
  line. Lines are read and kept as written, including checks on categories and other accounts.
  **Check balance** writes `YYYY-MM-DD balance Assets:Name 187.60 EUR` with no tolerance: the day is
  the day after the one the user picked, and the number has the currency's decimal places (a
  liability's debt is written as a negative amount). Changing a check updates its date and number
  only, so metadata, comments and a hand-written `~` stay. Deleting one removes its entry.
- Accounts/categories with history cannot be deleted; deactivate them instead.
  Children and other directive references can also prevent deletion.

The [setup assistant](user-guide.md#set-up-with-the-assistant) writes only these
standard constructs: `operating_currency` options, account and category `open`
declarations with `name`, `Equity:Opening-Balances` and opening-balance
transactions, all dated on the chosen start date. It writes only when the journal
is missing or empty. Suggested items use fixed English codes (for example
`Assets:Cash:UAH`, `Expenses:Groceries` and the existing `Expenses:Bank-Fees`) with
localized display names.

New codes are suggested from names and existing conventions, but remain editable
before creation. Existing codes are not automatically renamed when display names change.
Inline category creation retains the unsaved transaction form.

### Moving and renaming an existing category

Ordinary **Edit** changes a category's display name and visibility; historical
screens resolve the new name without rewriting posting codes. To change the
technical code or parent, open **Edit → Advanced: change category code or hierarchy →
Move or rename category branch**. Choose an active existing parent (or no parent)
within the same Expenses/Income type and enter one new code component.

The separate review shows the source/destination and affected category,
transaction, budget and reference counts. Read the warning, stop all other
writers and pause synchronization, then acknowledge it to enable migration.
Cancel changes nothing. Unsaved display-name/visibility edits in the original
editor are not applied by this separate operation.

Migration moves the entire subtree, including inactive descendants, preserving
display names, declaration dates, amounts, posting order, tags, links, comments,
formatting and line endings. All typed Beancount account references and both
bare/quoted Fava budget category references are migrated. Unrelated quoted
strings and arbitrary app-specific string conventions are not interpreted or
globally replaced. Existing accounting/format restrictions still apply.

There are no merges, Expenses/Income conversions or moves into the branch itself.
An already referenced destination subtree is rejected, even without an explicit
declaration. Candidate validation can also reject a new parent whose declaration
date is later than the child. Settings drafts and commission branches/defaults follow the move;
moving a subbranch outside a selected ancestor retains its fee eligibility.
Shared commission branches/defaults follow the migration through the settings
sidecar after the journal commit. Other devices receive those references when
the whole folder synchronizes; missing references remain explicit until both arrive.

This feature requires desktop filesystem storage and
[atomic replacement with a verified backup](data-safety.md#category-migration).
It is blocked on Android SAF, not silently replaced by a non-atomic write.

## Transactions and editing

Transactions require balanced postings in declared accounts/categories
and cannot predate their declarations. An amount may be left out (a posting's number or currency,
or a price's number or currency) only when the journal is opened with the
[new engine](beancount-compatibility.md#accounting-engine-in-the-apps), which works it out as
Beancount does; the established reader refuses it. Posting amounts use Decimal, with at most
12 integer digits; the established reader also holds them to two fractional digits, while the new
engine keeps every decimal, and a transaction with more than two is read-only. App transaction
forms accept positive amounts of at most two decimals and dates from `1970-01-01` through today,
using the selected default clock timezone.

Bulk entry writes each ordinary expense or income as a separate standard
transaction in one conflict-checked journal save; it adds no batch metadata.

With **Show Beancount features** and the new engine on, text with one or more transactions can be
pasted into the editor for a new transaction. It is appended to the end of the journal exactly as
written, after one blank line, in one conflict-checked save, and only when the new engine reads the
journal with it added. Only transactions and comments are accepted. The app adds no metadata, `time`
or other data to it; a transaction that is identical to one already there is asked about first.

Supported operations include expenses, income, reimbursements, opening balances,
balance adjustments and transfers, including bounded currency exchanges.
Settings offers an optional **Default transaction account**, shared through the
selected journal folder's [settings sidecar](shared-settings.md), not in the journal.
It preselects an active asset/liability
account for new expenses and receipts, or the source account of a transfer;
the destination still requires a separate choice. The form remains editable,
and open forms retain their drafts; editing saved transactions always uses their own accounts. Choose
**No default account** and save to disable preselection. Missing/inactive defaults
leave new forms unselected and show an explanation in Settings; they are not
silently replaced. The setting belongs to that journal folder and applies only
when its account code is active in the currently selected journal.

Reimbursements credit an expense category on the receipt date; they are not
income. An optional native shared link can associate one with an expense.
This does not track outstanding debt, cap reimbursement amounts or cascade edits
and deletions into linked records.

Transaction kind is inferred from postings, not an app metadata flag. Recognized
hand-written transactions can be edited without an app-generated ID. Source
positions identify entries only within the captured unchanged journal.
Unrecognized transactions can remain readable if they satisfy the supported
accounting validation, but their transaction editor/deleter is unavailable.
An expense or income split between several categories is recognized and editable;
see [Purchase and income commissions](#purchase-and-income-commissions).
Opening balances use their separate guarded editor. Editing keeps the transaction
kind fixed; it does not turn an expense into income.

With **Show Beancount features** on, any written transaction can also be edited as text, the
form-less ones included. The text is its own lines (a column-0 comment above or below it and the
blank lines after it are not part of it) and is written as typed, in place of the transaction,
after the chosen reader has accepted the whole journal with it; only the user's own text is
written, so no metadata is generated. Everything else in the file stays byte for byte,
and a CRLF journal keeps CRLF.

Negative asset balances, including historical overdrafts caused by backdated
changes, produce warnings rather than blocking a valid save. Balanced amounts,
declarations, currencies and date validation remain mandatory. Negative
liability debt balances are not overdraft warnings.

### Times and metadata

Transaction `time` is a quoted local `"HH:MM"` or `"HH:MM:SS"` wall-clock string.
If absent, the reader uses midnight without adding metadata on load. There is no
stored creation instant or offset. Changing the default clock timezone does not
convert saved transaction times; it changes the default clock and current
report/budget periods. Manually entered wall times in DST gaps or
overlaps are accepted as wall-clock labels, not resolved into instants.
Native date-picker transport separately uses the device timezone to preserve the
selected calendar day.

New entries do not generate `id`, `timestamp`, `textmoney-kind`,
`textmoney-expense-id` or `textmoney-fee-mode` metadata. Fee-category defaults are
shared sidecar settings, not journal metadata. Unrelated existing user metadata,
tags, links and comments are preserved; legacy app fields are not globally
migrated, stripped or used as authoritative transaction identities.
Any further journal extension requires explicit maintainer approval.

### Liability accounts

Credit cards, loans, and personal debts all use native `Liabilities:` accounts.
Choose **Loan / credit** when creating an account and enter any existing debt
as a positive opening amount owed. The existing opening-date workflow writes a
negative liability posting balanced by `Equity:Opening-Balances`; it does not
affect expenses, income, or budgets. No credit-specific metadata or directives
are needed.

Purchases and manually charged interest use ordinary expense categories.
Repayment is a transfer from an asset account, not a second expense. For example,
with the referenced accounts declared:

```beancount
2026-11-03 * "Opening debt"
  Liabilities:CreditCards:Bank -78317.92 UAH
  Equity:Opening-Balances 78317.92 UAH

2026-11-04 * "Groceries"
  Expenses:Food:Groceries 500.00 UAH
  Liabilities:CreditCards:Bank -500.00 UAH

2026-11-05 * "Credit card repayment"
  Assets:Bank:Debit -2000.00 UAH
  Liabilities:CreditCards:Bank 2000.00 UAH

2026-11-06 * "Credit card interest"
  Expenses:Financial:Interest 300.00 UAH
  Liabilities:CreditCards:Bank -300.00 UAH
```

The final liability balance is **-77,117.92 UAH**; the UI shows
**Outstanding debt: 77,117.92 UAH**. Expenses total **800 UAH**. The opening
and repayment do not consume expense budgets. Optional transaction fees are
expenses under the existing commission rules. Refunds credited to a liability
reduce the expense category through **Expense reimbursement**; use **Balance
adjustment** only for receipts that should affect neither income nor expenses.
Liabilities can also be either side of the existing cross-currency transfer.

Zero means no outstanding debt. A positive liability balance is an overpayment,
displayed as **Credit balance**, never as debt. Underlying balances and
per-currency totals remain signed, so debt reduces net worth without combining
unrelated currencies. Negative liabilities do not trigger insufficient-funds
warnings; negative asset balances retain their normal warning behavior.

### Purchase and income commissions

Ordinary expenses and income support an optional fixed-amount commission in the
selected account's currency, in the same transaction. No percentages, separate
fee currency or fee-mode metadata are used. With amount 100 and fee 5:

| Kind / mode | Primary category | Account movement | Fee expense |
| --- | --- | --- | --- |
| Expense / added | Expenses +100 | -105 | +5 |
| Expense / deducted | Expenses +95 | -100 | +5 |
| Income / added | Income -105 | +100 | +5 |
| Income / deducted | Income -100 | +95 | +5 |

Purchase, income and transfer commissions may use any active expense category.
Settings offers a hierarchical multi-select of commission category branches;
selecting a parent includes all descendants, including future ones. All expense
categories remain available until this list is narrowed. The separate default must
belong to a selected branch; it initially falls back to `Expenses:Bank-Fees`.
Branches and default are published together as one journal-folder sidecar setting,
with no journal metadata. Older local/default-only preferences are unsaved draft
seeds only; explicit Save publishes them. See [Shared defaults](shared-settings.md)
for sequential synchronization, conflict review and failure semantics.
Fee selectors (including the Settings default) use path order and nesting
indentation. An existing transaction's fee remains available when editing even if
later excluded; inactive categories retain the existing save validation.
The transaction fee picker can create an expense category inside the commission
branches available to that draft, without changing the saved branches or default.
Budget Add, Edit, and New version can create an expense or income category;
Stop budget and report filters only select existing categories. Inline creation
saves the category immediately and selects it without submitting the parent draft.
A missing `Expenses:Bank-Fees`
is declared only on first nonzero use, in the same guarded save.

Recognition requires one ordinary account and, for an expense, one or more
`Expenses:` postings with nonnegative amounts, balanced in one currency without
price annotations. Every expense posting is a **category line**, except that the
**last** expense posting is the **fee** when its category is a fee category in the
shared fee settings and at least one other expense posting has a positive amount.
A plain bank charge (account −5, `Expenses:Bank-Fees` 5) is therefore an ordinary
one-category expense. While the fee branches are not narrowed (the initial setting
lists every expense category), only the default fee category counts as a fee, and
with no default no posting is a fee. Once the branches are narrowed, any category
inside them counts. Posting order carries the roles and no app metadata is written.

The app writes the category lines in form order, then the account, then the fee.
A one-category purchase is written exactly as before:

```beancount
2026-12-10 * "Supermarket"
  time: "18:42"
  Expenses:Food:Cafes        12.50 EUR
  Expenses:Food:Groceries   320.00 EUR
  Expenses:Household        167.50 EUR
  Assets:Bank:Everyday     -502.00 EUR
  Expenses:Bank-Fees          2.00 EUR
```

In a split the amount is the total the bank shows, with the fee inside it. Editing
keeps per-posting metadata and comments on the line they belong to, leaves the
account where it is when the order is unchanged, and places a new line after the
last existing one. A removed line that carries metadata or a comment is retained at
zero, hidden from the form and preserved by later saves; other removed lines are
deleted. Changing the fee settings only changes how an existing entry **opens**
(fee field or category line); balances, reports and budgets sum the postings and
are unaffected. A form keeps the settings it opened with until it closes.
Income and transfer fees have distinct accounting roots and do not need the fee
convention. Reopening a one-category purchase uses canonical Added
presentation (purchase principal or net income); the original mode cannot be
recovered from native postings. Removing an annotated fee retains its posting at
zero, preserving its role and annotations.
Reimbursements and balance adjustments do not support commissions.

An income is split the same way, with native postings only. Recognition requires one
ordinary account that receives money, and `Income:` postings that are each zero or
negative with at least one negative, plus at most one `Expenses:` posting that is zero
or positive. That posting is the fee wherever it stands, so no fee setting applies.
Several expense postings, a negative one next to income lines (see below), or any
other posting leaves the entry read-only, as hand-written entries of those shapes
already were. The app writes
the account first, then the income lines in form order, then the fee. The amount of a
split income is what arrives in the account, and the lines add up to that amount
**plus** the fee, because the fee is taken off before the money arrives. A one-line
income is written exactly as before. Editing keeps metadata, comments and unchanged
order and retains an annotated removed line at zero, as for expenses.

```beancount
2026-12-01 * "Employer" "December pay"
  Assets:Bank:Everyday        2950.00 EUR
  Income:Salary              -2500.00 EUR
  Income:Bonus                -500.00 EUR
  Expenses:Bank-Fees            50.00 EUR
```

A refund (**Expense reimbursement**) is split the same way. Recognition requires one
ordinary account that receives money and only `Expenses:` postings, each zero or
negative with at least one negative; the lines are those postings in journal order.
A positive `Expenses:` posting would be a fee, and refunds take none, so such an entry
stays read-only. The app writes the account first, then the refund lines in form
order. The amount of a split refund is what arrives in the account, and the lines add
up to exactly that amount. A one-category refund is written exactly as before, and
editing keeps metadata, comments and unchanged order and retains an annotated removed
line at zero, as for expenses.

```beancount
2026-12-03 * "Local market" "Refund"
  Assets:Bank:Everyday     30.00 EUR
  Expenses:Groceries      -20.00 EUR
  Expenses:Household      -10.00 EUR
```

A refund linked to an expense by a shared link may use only that expense's categories:
the form offers no others, and the journal service refuses a save that adds one. A
refund already written with a category the expense lacks keeps it, so it still saves
unchanged. Receipts that combine income with a refund are not supported.

### Transfers and exchange precision

Same-currency transfers move principal between accounts; only explicit fee
postings affect expenses. Without an available default fee category,
`Expenses:Bank-Fees` is declared when first needed for a nonzero fee.
Fee presentation is reconstructed from postings rather than saved as metadata.

For exchanges, enter actual total debited and net credited amounts. A fee may use
either account's currency. The app writes a total price (`@@`) on the converted
source principal. For example, a 105 USD debit including a 5 USD fee:

```beancount
2026-01-10 * "Exchange with a source-currency fee"
  time: "10:00:00"
  Assets:Dollar -100.00 USD @@ 4200.00 UAH
  Assets:Bank 4200.00 UAH
  Expenses:Bank-Fees 5.00 USD
  Assets:Dollar -5.00 USD
```

This excerpt requires the three referenced accounts/categories to be declared.
For a 5 UAH destination fee, the source price is still `4200.00 UAH`, the
destination gets `4195.00 UAH` and the expense is `5.00 UAH`. Balances sum units;
exchange validation uses price weights. Serialization keeps two decimal places.
The derived rate uses 50-digit Decimal arithmetic; its preview is approximate,
not an input used to round postings.

Bounded externally authored unit-price (`@`) exchanges are also readable: one
priced negative source with supported fees, or a fee-free priced positive
destination. Transactions containing `@` are read-only in the transaction
editor/deleter. Unrelated edits retain their original text. Multiple prices,
third-currency fees, costs/lots and arbitrary exchange shapes are not supported.

## Journal display settings and preserved directives

**Settings → Home → Journal display currencies** writes standard
`option "operating_currency"` entries. New account creation appends a missing
currency in the same backed-up save. Loading alone does not add options.
Home balance sections follow the configured currency order; this never converts
or combines amounts. Account currencies not listed follow alphabetically;
currencies without accounts do not create empty sections. Save the display
setting to apply changes.

Supported descriptive directives such as `note`, `event`, `document`,
`commodity`, `price` and `custom` are retained. Native budget directives are
interpreted; commodity precision and applicable Fava options inform budget
formatting/reference calculations as described in [Category budgets](budgets.md).
Preservation of other custom data does not implement its external semantics.

## Unsupported accounting and failure behavior

Plugins in the main file, inherited tag/metadata context, `pad` directives, `balance` assertions
(with the established reader only: the new engine reads them, and a `pad` as the transaction
it works out),
`close` directives (with the established reader only: the new engine reads them), booking methods, inferred postings (with the established reader only: the new
engine works out left-out amounts), costs/lots, unsupported
account types/options (the new engine reads `query` lines and the options listed in
[Beancount compatibility](beancount-compatibility.md), and refuses any other option naming it) and
unknown syntax block normal loading/saving. Invalid
budgets or supported-accounting validation failures also block saving.
There is no automatic conversion to the supported subset or silent data removal.
Fix or restore the journal externally, then reload.

### Journals that now open read-only

The Android, Linux and Windows apps open journals with the
[accounting engine](beancount-compatibility.md#accounting-engine-in-the-apps) by default. It is
stricter than the reader used before, so a journal that opened earlier may now open read-only,
with the line named. The file is not changed. Indented comments left behind by an old deletion can
be repaired in the app. For now, **Settings → Beancount → Open journals with the new engine** can
be turned off to open the journal as before.

Refused, as Beancount refuses it:

- an indented comment that belongs to no entry;
- a `note` dated before its account opens;
- the same metadata key twice in one entry;
- a negative amount with a total price (`@@`) that does not balance exactly;
- a line holding only `*` or `#`;
- an unindented comment between an entry's first line and its indented lines;
- a backslash at the end of a line inside quoted text.

Refused although Beancount accepts it:

- a letter as a transaction flag, such as `P`;
- an amount ending in a dot, such as `2.`.

Limits of the engine:

- a line over 256 KiB;
- a number over 28 digits, or a calculation too large to evaluate;
- a year of more than four digits;
- `\0`–`\7`, `\u`, `\v` or `\x` in quoted text;
- a second `option "title"` with another value.

TextMoney reports one problem at a time: the first syntax error it finds. Correct it and reload to
see the next.

Lossless edits preserve unrelated bytes, including comments and LF/CRLF line
endings. A candidate is validated before storage changes, but preservation alone
is not full Beancount compatibility. See [Data safety](data-safety.md) for backup,
conflict and recovery behavior, [Reports](reporting.md) for currency-separated
totals, and [Compatibility testing](beancount-compatibility.md) for reference scope.
