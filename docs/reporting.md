# Financial reports

The **Reports** screen shows the financial overview described here.
Monthly budget reports and definitions are on the separate **Budgets** screen;
see [Category budgets](budgets.md) for its calculations and filters.

Reports are derived in memory from the currently validated `Ledger`; the
Beancount journal remains the only source of financial data. Overview offers
the current month, previous month, year to date, and an inclusive custom date
range. Changing or reloading the ledger invalidates the small in-memory report
cache.

The month label and left/right arrows browse calendar months, matching the
Budgets navigation. They disappear for year-to-date and custom ranges.
Browsing adds the selected month to the period dropdown; choosing Current month
or Previous month returns to the corresponding relative preset. The current
month ends today; other browsed months include their last calendar day.
The browsed month and custom date drafts survive refreshes, language changes
and navigation within the app.

Income and expense amounts come from `Income:` and `Expenses:` postings, not
transaction-kind labels. Income postings are shown as positive values.
Reimbursements remain expense postings with their recorded date and reduce the
category they credit; a negative net expense is valid. Transfer and exchange
principal, loan principal, opening balances and balance adjustments use asset,
liability or equity accounts and are not counted. Expense postings for transfer
fees are counted once. A category line balanced by an equity account, such as a manual
year-end closing entry, counts as written.

Totals are calculated independently per currency using `Decimal`; the
application does not infer exchange rates or convert amounts. Category parents
show their own postings plus descendants as a display subtotal in Overview.
This does not add automatic parent rows to the Budgets report. Only direct
category postings contribute to the overall metric, preventing hierarchy
roll-ups from double-counting. Uncategorized postings are shown separately.
Each currency has one card: Income, Expenses and Net result (with a `+` for a
profit) above the expense and income category lists. Every level of each list is
ordered by that currency's amount, largest first, then by name; Uncategorized
stays last. In a window whose content is at least 1000 logical pixels wide the
two lists sit side by side; otherwise they stack. The two lists switch layout
when the window is resized, without reopening the screen.
Category headers and leaves use the same compact 40-pixel row minimum in
Overview and Accounting categories, without extra expandable-header padding.
Inactive labels and larger text can grow the row to avoid clipping.
Use **Open in Operations** on a category or Uncategorized row to browse its
contributing transactions for that currency and inclusive reporting period.
Parent categories include descendants, not similarly named siblings.
The handoff clears unrelated Operations filters and preserves categorized versus
Uncategorized posting semantics. Each whole source transaction appears once,
even when multiple postings contribute. Normal supported edit/delete actions are
available. The shared **Back** navigation restores the selected report period and drafts.
Unlike the read-only budget preview, this drill-down opens the full browser directly.

The report is an operational summary, not a full accounting statement. It does
not calculate FX gains/losses, historical valuations, or balances in a reporting
currency.

## Account balances

Overview ends with every account that is open by the period end, grouped by
account currency in operating-currency order. Each row shows the balance at the
period end, with the balance before the first day and the signed change within
the inclusive range underneath; an account whose balance did not change has no
second line. Wide windows show the currency cards two per row. The list stays visible for periods without
income or expenses. Inactive accounts appear only when they had a balance or a
movement. As on Home and the normal accounts list, negative liability balances
are labeled **Outstanding debt** with a positive amount. Zero is zero outstanding
debt; a positive liability balance is labeled **Credit balance** (overpayment),
not debt. Opening balances use the same labels; the period's change stays signed
in Beancount terms (a positive change reduces debt). The journal is unchanged.

Operations starts with a one-line strip of today's total balance per currency:
the signed sum of all account balances, so liabilities reduce it. Amounts in
different currencies are never combined; the line scrolls horizontally when it
does not fit.

While creating or editing a transaction, each selected account shows
`Balance: now → after`. The after value applies the draft with the same
commission and exchange rules as the journal builders. When editing, the
original transaction is excluded first. It shows only the current balance until
the draft is valid. A negative asset result is highlighted. Saving remains
allowed, as with other negative-balance warnings.
Liability hints use the same debt/credit labels for both values on separate lines,
including drafts that repay the debt completely or overpay it. Negative liabilities never trigger
an insufficient-funds warning; the asset funding a repayment still can.

## Daily Operations summaries

Operations uses one 50-operation page with Newer/Older navigation at both ends
and Latest when browsing older history. It discards the previous page rather
than accumulating loaded rows. Unchanged polling preserves its controls;
external reloads keep the first operation where it can be matched, or use the
nearest remaining chronological page if it was removed. Filters restart at
their newest matching operations. Explicit page navigation scrolls to the
full page top, including its header and paging links; it is not continuous or
item-anchored infinite scrolling.
Failures retain the previous page and show an error with Retry.

Operations supports account, category subtree, inclusive start/end dates, currency
and case-insensitive payee/description search. Dates use the displayed localized
input format; invalid dates/ranges show an error and retain the last applied
scope. Visible removable chips describe applied filters even when the filter
panel is collapsed. **Clear all filters** stays beside the filter toggle, even
when the panel is collapsed; it removes every restriction, clears invalid date
drafts and returns to the latest page without changing navigation history.
It is disabled when there is nothing to clear.
Account/Category links and Home's transaction shortcut
clear scope restrictions from earlier drill-downs.
When a category and currency are selected, both must match the same posting;
an unrelated currency elsewhere in a split transaction does not qualify.

Below each date in Operations, a compact clickable block shows **net expenses**
and **income** separately for every currency. It follows the same posting-based
rules as Overview: commissions on purchases, receipts and transfers are expenses;
reimbursements reduce expenses on their recorded accounting date. Income is not
reduced by its commission. There is no cross-currency combined total. Days with
only transfers, opening balances or adjustments show no expenses or income.
A day split across pages repeats its complete filtered-day totals, never a
partial-page subtotal. With a category (or report drill-down) selected, summaries
and their popups total only the postings that match it, so a split payment counts
once per category and the figures agree with Reports; a parent category sums its
matching lines and a fee category only the fee. Without a category selection,
summaries include whole matching transactions and all their currencies. An
on-screen explanation says so.

Rows follow the same rule, for split payments, incomes and refunds alike. Unfiltered, a
split with two or more non-fee categories
shows stacked category icons (first category in front, at most three) and its first
category with "+N"; a fee never adds an icon. With a category selected, a row shows
the matching part as its amount, the payment total beneath it when they differ, and
a split mark on the icon if the payment has two or more categories. Account filters
and text search do not narrow rows.
The top balance strip is also unchanged by transaction filters.
Balances, Reports and budgets still use the complete
validated ledger. Paging bounds additional Operations UI memory; it does not
bound the existing journal/ledger memory as a book grows.

Click the block to open a scrollable, read-only category report for that date.
Expense and income trees are separate, retain inactive categories and include
descendant subtotals without double-counting, largest first as in Overview. On narrow screens, category names
sit above their amounts and percentages. Close, Escape or Enter dismisses
the popup without writing to the journal. The popup is a snapshot of the
currently loaded ledger; reopen it after changes. List totals refresh after
edits, deletions and external journal reloads.

Daily blocks appear only in Operations, not in the truncated Home activity
list or filtered budget transaction details. Compact totals scan each day's
entries once; category trees are built only when a daily report is opened.
