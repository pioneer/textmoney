# TextMoney user guide

TextMoney records everyday finances in a single local Beancount journal: a new
`textmoney.beancount`, or [a file you already have](#open-a-journal). Core tracking works offline, without sign-up, a backend service or
app-managed cloud storage. Icon search uses the bundled catalogue and does not
make network requests. The app makes no network requests unless you turn on
**Check for new versions** or use the optional AI features, which require
internet access and your own provider API key. Before opening an existing Beancount book, check the
[supported journal format](journal-format.md); not every valid book is supported.

TextMoney is in beta. Keep an independent backup and follow
[sequential synchronization](synchronization.md) when using several devices.
For release-file selection and platform caveats, see
[platform requirements and troubleshooting](platform-notes.md).

## Find your way around

On desktop, the sidebar opens Home, Transactions, Budgets, Reports, Accounts,
Categories and Settings, and **Add transaction** is at the top right of the screen,
where it stays while the screen scrolls. A narrow desktop window uses the bottom bar
instead. On a phone, the bottom bar shows Home, Transactions,
the add button (**+**), Budgets and Reports. **More** (⋯) at the top right opens
Accounts, Categories and Settings, with Settings separated from the
journal-management entries. In the notification inbox, the same entries are at
the bottom of its menu. Opening or dismissing the menu does not change your
current screen.
On the desktop app, shared **Back** and **Forward** header arrows retrace visits;
unavailable directions stay visible but disabled. Use **Alt+Left/Right** on
Windows/Linux, or **Command+[/]** on macOS. Operations visits restore their own
filters and transaction page, using current journal data rather than stale cached
transactions. Editing filters or opening a popup does not add a visit.
The mobile Back arrow returns through screens visited in this session. On Android,
system Back first dismisses the keyboard or an open menu, including a dropdown
in a screen or dialog. It then dismisses the active dialog before returning through
screen history; at the beginning it uses the usual platform behavior. A different
destination after going Back discards later visits. There is no mobile Forward
control. Resizing preserves the current screen and form state.

<img src="screenshots/navigation-mobile.png" alt="Bottom More menu with Accounts, Categories and Settings" width="360">

Screenshots use synthetic data from TextMoney v0.4.33 (build 99), not a personal
journal. Compact screenshots are browser-rendered mobile-layout previews, not
physical Android captures.

### Item actions

On Android, **tap an item's label or body** to open its actions menu: transactions
(including Home's recent activity), accounts, categories, budget cards/history,
report category rows, notification rule cards (Settings, Notification imports)
and processed notification rows. A rule card's menu edits, duplicates, moves or
deletes the rule; its switch and drag handle keep working on their own.
Edit/Delete and other per-item buttons are not shown inline. Tap outside the
menu or use system Back to dismiss it without changing
anything. Choose an action to open the existing editor, confirmation or scoped
transaction view. Menus open at the tap location, adjusted to fit screen edges,
and actions retain the same icons as their desktop controls.

Category expansion arrows remain separate from the tappable label. On mobile,
tap anywhere within a budget card or history item, including its figures,
progress bar and padding, for actions. Budget text remains selectable on desktop.
Tappable mobile elements show feedback within the touched element; item menus
use a bounded ripple on the original row/card. Scrolling cancels the tap without
opening a menu.
Multi-currency budget menus identify each definition by currency and effective
date. Read-only transaction previews have no mutation menu; unsupported
transactions offer details rather than editing, and deletion stays unavailable.
Accounts/categories with history still cannot be deleted; use Edit to change
their active state.

On a category that can be a parent, **Add subcategory** comes first; see
[adding categories](#add-accounts-categories-and-opening-balances).

On an account, **Check balance** opens the [balance check](#check-an-accounts-balance)
unless the new engine is turned off; it appears with the other account actions.

Windows/Linux retain their familiar inline action icons/buttons, including in
narrow windows. Mobile action presentation is platform-based, not width-based,
so Android keeps tap menus in landscape and on tablets. iOS selects mobile
menus and macOS desktop controls; web follows the reported operating system.
Those targets are not released or device-validated.

## Set up with the assistant

On a fresh install, TextMoney opens a short setup assistant instead of the
empty app. It has four steps (records folder, accounts, categories, review) and,
on Android, an optional step for notification import. **Back** returns to the
previous step; **Skip** leaves out accounts or categories; **Skip setup** closes
the assistant. Run it again at any time from **Settings → Storage → Run setup
assistant**, or from **Set up with assistant** on Home while there are no accounts.

- **Folder:** **Start new records** uses `textmoney.beancount` in the folder you
  pick. **I already have records** chooses your journal the way
  [Open another journal](#open-a-journal) does. The file's contents then decide
  what happens: a missing or empty journal gets new records; one with records
  opens as it is and skips the account and category steps, and the assistant
  never adds to or changes existing records. If a folder has backups or settings
  but no journal, another device may still be syncing it: wait for syncing to
  finish and choose **Check again**.
- **Accounts:** the suggested accounts are Cash, Bank card and Credit card. The
  main currency comes from the device region and can be changed; each account
  can also have its own currency. Tap an account's pencil to rename it, mark it
  as money you owe, or enter its current balance. Balances are optional.
- **Categories:** a recommended set of spending and income categories in your
  language. Untick what you do not need, add your own, or choose **Start empty**.
  Rename, nest or deactivate them later under **Categories**. Under **Fees**,
  pick the **Category for fees** from the spending categories you kept, where bank
  and card charges are recorded; **Bank fees** is picked to begin with. Choose
  **Not now** to decide later. Add more fee categories in **Settings → Defaults**.
- **Review:** the start date (today by default) is used for the new accounts,
  categories and balances, and the fee category is shown. **Create** saves
  everything in one journal save, then shares the chosen fee category, as the only
  fee category and the default, with every device that uses the folder. Fee settings already in the folder are never
  replaced. If they cannot be saved, setup still finishes and tells you to choose
  them in **Settings → Defaults**. With **Not now**, fee settings stay as they are.

Codes for new accounts and categories are chosen automatically and follow the
[code display setting](shared-settings.md#showing-codes). Your progress is kept
on this device, so closing the app mid-way resumes where you left off. If the
folder gains records in the meantime, for example from a sync, nothing is written
and the assistant shows the records it found.

## Open a journal

**Settings → Your data → Open another journal** (**Open a journal** while none is
open) shows the journals opened before, up to ten, with the open one ticked. Tap
one to switch to it. The **×** only takes a journal off this list; its files stay
where they are. Below the list:

- **Open a journal file** (Windows and Linux): pick any `.beancount` or `.bean` file.
- **Open from a folder** (Android): pick the folder that holds the journal. A
  folder with one journal opens it at once; with several, choose from the list,
  where likely sync conflict copies are marked. Android gives no access to the
  `Download` folder itself, so move a journal that lies directly in it.
- **New journal in a folder:** starts `textmoney.beancount` there, or opens it if
  the folder already has one.

The first time Android opens a file that TextMoney has never saved, it says how
many transactions it found and asks before opening. A backup copy is made first;
the journal is not changed.

Your file keeps its name, and other Beancount tools can go on using it, one
writer at a time.

### A journal of several files

If your journal is split with `include` lines, open the main file. Balances,
transactions and budgets come from all the files.

- When you add a transaction, move money, paste Beancount text, add several
  transactions or save an imported notification, **Save to** chooses the file. It
  starts on the file you chose last.
- Editing or deleting an entry changes the file it is in. The entry shows the
  file's name.
- A new account, category, budget or balance check goes to the file that holds
  the others, and the message names it.
- If a file is missing or cannot be read, TextMoney names it and shows no
  balances until it is fixed.
- A few actions that would change several files are refused, such as moving a
  category used in several of them. Do those in a text editor.

On Android all files must be inside the folder you choose, and its subfolders.
TextMoney does not create new files or add `include` lines.

### A journal that was moved or renamed

If the journal is not where it was, TextMoney says so and changes nothing. It
never starts an empty journal in its place. Choose **Find it** and pick the file
(on Android, its folder) where it is now, then confirm that it is the same
journal: waiting notifications and import history stay with it. **Try again**
is for storage that was only disconnected for a while. Android cannot follow a
folder on the phone's own storage by itself, so this step is needed after every
move or rename.

## Add accounts, categories and opening balances

1. Choose a dedicated local folder for your records.
2. Open **Accounts**, create an account with its currency, and optionally enter
   its opening balance and effective date. An account you create has one currency.
   With the new accounting engine, a journal may also hold accounts with no
   currency or several: Home and Accounts show such an account in each currency
   it holds, and a new transaction on it lets you choose the currency.
3. Open **Categories** and add expense categories, nesting them under a parent
   if useful. Set the availability date to control when transactions can use
   the category; edit that date later in the category's **Edit** dialog. Select
   the Income category type to create income categories. On mobile, Accounts
   and Categories are under **More**.

To add a subcategory, use the parent itself: on Windows and Linux choose **+**
(**Add subcategory**) on its row; on Android tap the category and choose **Add
subcategory**. The form opens with the type and parent filled in and the cursor
in the name. Type a name and press Enter on desktop, or Done on the Android
keyboard. The list then shows the new category under its open parent. On desktop,
**+** beside **Expenses** or **Income** creates a top-level category. Inactive and
closed categories do not offer the action.

Account/category creation offers **Choose icon** with a preview. The same picker
is available in an existing item's Edit dialog and when creating a category
inside a transaction. Canceling creation does not save the icon or lose the
unsaved transaction. The picker also offers optional AI icon generation after
[AI setup](#configure-optional-ai-features). See [icons and imports](entity-icons.md)
for validation, offline attribution and storage.

Opening balances are not current income or expenses. Their transaction rows use
**Opening balance**, including when the account has an icon. For an existing
debt, use the [debt workflow](#track-and-repay-debt) below.

## Record an expense

1. Choose **Add transaction**.
2. Enter a description in the first field, then a positive amount.
3. Select the account and expense category, or create a category beside the selector.
4. Check the date, balance preview and sign hint, then save.

The default **−** records spending; the hint explains money leaving the account.
Date stays visible. Time and optional shop/recipient are under **Advanced**.
The collapsed **Advanced** line lists what it holds (fee, time, shop/recipient) and
shows each value once you fill it in.
Changing modes never changes the numeric amounts you entered.

Negative cash/bank balances, including historical overdrafts, show a warning
but do not prevent a valid save. Invalid amounts, accounts, currencies, dates
or accounting still block saving.

<img src="screenshots/expense-mobile.png" alt="Editing an expense with account and category icons" width="360">

### Split a purchase, an income or a refund between categories

One payment can cover several categories. Under the category, choose **Split
between categories**. The amount becomes the **Total** the bank shows, and the
first line takes the category and amount you had entered. Pick a category and
amount for each further line, or choose **Add category** to add a line filled with
what is left. Until you type into its amount, the first line always shows what is
left to assign, so entering the other lines adjusts it. The counter shows what is **left to assign** or the amount you are
**over by**; **Save** stays disabled until the lines plus any fee equal the total.
A fee you enter under **Advanced** is included in the total. Drag a line by its
handle to reorder; reopening shows the same order. Remove lines with ×; with one
line left you are back to the usual form. A category can be used on one line only.
Splitting is not offered when adding several transactions.

An income splits the same way, for example salary and a bonus. Choose **+**, then
**Split between categories** under the category. The **Total** is what arrives in the
account, and each line takes an income category. The lines add up to the total
**plus** the fee, because the fee is taken off before the money arrives: salary 2,500
and a bonus 500 with a 50 fee mean 2,950 arrives. The counter then reads "Fully
assigned, after 50.00 fee", and under the fee the form says "Taken off before 2,950.00
arrived". Expenses, income and refunds keep their own lines while you switch between
them.

A refund can be split too. Choose **+**, then **Advanced → Money received → Expense
reimbursement**, and **Split between categories** under the category. The **Total** is
what arrives in the account and the lines add up to exactly that amount, with no fee;
the counter then reads "Fully assigned". Choosing a split expense as the original
expense fills the refund with one line per expense category and the total of them;
trim a line or an amount for a partial refund. Once an expense is linked, the
category choices (single or per line) are limited to that expense's categories. A
saved refund keeps the categories it already has. Splitting is not offered for
**Balance adjustment**.

In lists a split payment or income shows one overlapping icon tile per category, the first
category in front and at most three, with the first category's name and "+N" for
the rest. A fee never adds an icon. When Operations, a budget preview or a daily
summary is filtered by a category, each row shows only that category's part, the
whole payment beneath it ("of −502.00 EUR", or "of +2,950.00 EUR" for an income) and a
small split mark on its icon.

Existing purchases whose entry has several expense categories, incomes with
several income categories, and refunds with several expense categories also open as
lines.
Which category counts as a fee comes from the fee categories in Settings, so
changing them changes only how an entry opens, never its amounts, reports or budgets.

## Add several similar transactions

In **Add transaction**, choose an ordinary expense or income without a fee,
then select **Add multiple…**. Entered details become the first row, and its
original description also prefills each new row. Clear any drafts in other
transaction modes before switching. Set the shared account and category once;
the optional payee is under **Advanced**. Enter a date, amount and optional
description for each transaction. **Add row** beside each row's details appends
a row, carries forward the last row's date, and scrolls to the new row's actions.
Under **Row details**, override shared values for a particular row or switch back
to the shared value; opening a row's details scrolls the row's options into view.

Review the rows and currency totals, then choose **Save N transactions**.
Each row becomes a separate transaction in Operations. Correct any errors
shown on the rows before saving; your draft remains available if a save fails.
If the save outcome is uncertain, choose **Reload and check**. Retry only when
the journal is unchanged; otherwise check Operations before starting another
batch.
Transfers, exchanges, reimbursements, adjustments and fees still use the
single-transaction form.

## Add income, a refund or an adjustment

- Switch to **+** for ordinary income. The amount stays positive and unchanged;
  the selector shows income categories.
- For a refund or partial reimbursement, use **Advanced → Money received →
  Expense reimbursement**. Choose the expense category to reduce, or split the
  refund between several categories. The money can arrive in a different account
  from the original purchase; linking that expense is optional, and limits the
  categories to the ones it has.
- Choose **Balance adjustment** for receipts that should affect neither income
  nor current expenses, such as recovery of a pre-tracking purchase.

Reimbursements reduce expenses on the date received, so net expenses can be
negative for that period. A linked expense is a reference, not tracked debt:
it does not cap reimbursement amounts or update/delete linked entries for you.
Reimbursements and adjustments remain fee-free.
See [transaction semantics](journal-format.md#transactions-and-editing).

## Move money between accounts

Choose **↔** beside **− / +**. Transfer mode requires a **source** and
**destination** account, rather than the single account used for expenses and
income. Check the direction preview and enter the amount.

For same-currency transfers, enable an optional fee under **Advanced** and
choose whether it is added on top or deducted from the entered amount.
Choose its category for that transfer, or configure a shared default in Settings.
The initial bank-fee category is created automatically on its first nonzero use.
Only fees are expenses; moving your own money does not count as income or spending.

To reverse a transfer, explicitly swap its source/destination and amounts.
Switching the selected mode does not reverse it or recalculate entered amounts.

## Exchange currencies

For accounts in different currencies, enter **Total debited** and
**Actually credited**. Neither actual amount is calculated or replaced.

If there is a fee, select its currency under **Advanced**:

- A source-currency fee is included in the debited total.
- A destination-currency fee has already been withheld from the credited amount.

The preview derives the exchanged principal and rate excluding fees. For
example, 105 USD debited including a 5 USD fee and 4200 UAH credited means
100 USD exchanged at 42 UAH/USD. Fees cannot use a third currency.
Transaction rows show the received amount above the smaller, minus-prefixed
debited amount at the same right edge; on narrow screens the debit stays beside
the account labels rather than dropping to a third line.
See [exchange representation and precision](journal-format.md#transfers-and-exchange-precision).

## Track and repay debt

1. Choose **Loan / credit** when creating a credit-card, loan or personal-debt
   account. Enter any existing debt as a positive opening amount owed, with its
   opening date; that opening debt is not an expense.
2. Record credit-funded purchases and manually charged interest as ordinary
   categorized expenses using that account.
3. Repay it with a transfer from a cash/bank account, not another expense.
   Only an optional repayment fee affects spending or budgets.

Negative native `Liabilities:` balances appear as positive **Outstanding debt**.
Zero is zero debt; an overpayment appears as **Credit balance**. Home, Accounts,
balance hints and Reports use these labels, while journal/per-currency totals
retain signed Beancount values. See [liability examples](journal-format.md#liability-accounts).

## Add fees and choose defaults

Ordinary expenses and income support an optional fixed-amount commission under
**Advanced**, added on top or deducted from the entered amount. The preview shows
the purchase/gross income and actual debit/net credit. The fee uses the selected
account's currency; percentage fees are not supported.

Any active expense category can be a fee category; `Expenses:Bank-Fees` is only
the initial default. Select commission branches (including descendants) and a
separate default in Settings. Fee selectors show hierarchy, with all expense
categories available until the list is narrowed. Choose **No default fee category**
to start a new fee with no category selected; you then pick one for each fee.
Older app versions cannot read fee settings saved without a default and report
the shared settings as invalid until they are updated, so update every device
before using this.

**Save** publishes commission branches/default together for the selected journal,
independently of the default transaction account. New forms use shared defaults;
existing drafts and saved transactions retain their choices. To disable account
preselection, choose **No default account** and Save.
See [shared-settings publication and conflicts](shared-settings.md) for the primary
instructions. Purchases and fees stay in one transaction, identified by posting
order rather than fee-mode metadata; see [accounting examples](journal-format.md#purchase-and-income-commissions).

## Edit or remove records

Use the pencil or trash icon on a transaction. Deletion requires confirmation.
The same form opens for editing, with its operation type fixed to preserve the
accounting treatment; transfer direction can still be reversed. Advanced starts
collapsed with a summary of saved fees, payee and time. Opening balances can be
edited from the account or its opening transaction. Some readable, externally
authored transactions have no editor/deleter, among them those with an amount of more than
two decimals and those dated after today; see [format limits](journal-format.md).

Accounts/categories with history can be deactivated and reactivated without
losing records. Deleting one with history, or a category with children, opens an
explanation instead of its editor: choose **Edit** to change its Active checkbox.
An account or category that the journal has closed (a Beancount `close` line) shows **Closed** with
its date and keeps its history and reports, but is not offered for new entries; Home leaves a
closed account out once its balance is zero.
An amount that a `pad` line in the journal fills in for a balance check is shown as **Filled in for
a balance check** with **Calculated**. It has no Edit or Delete: **Details** explains it, and it
changes only by changing the `pad` or `balance` lines in the file.
Cancel or Escape leaves it unchanged. With **Show Beancount features** on, a transaction's editor
also offers the transaction as Beancount text; see [Edit a transaction as Beancount
text](#edit-a-transaction-as-beancount-text). Unused items have a permanent-deletion
confirmation. A display-name edit does not rename posting codes; guarded desktop
[category migration](journal-format.md#moving-and-renaming-an-existing-category)
is a separate operation.

### Edit a transaction as Beancount text

With **Settings → Beancount → Show Beancount features** on, the editor of an existing
transaction opens on **Form** and has a **Form | Beancount** choice at its top. **Beancount**
shows the transaction's own text: its date line and the indented lines under it. Comments
above it and the blank lines after it are not part of it and are never changed. The text is
checked as you type, and **Copy** puts it on the clipboard. **Save** writes exactly what is in
the field in place of that transaction and nothing else in the journal. A text the journal
does not accept is refused with the line inside the transaction, under the field, and nothing
is written. Saving text identical to the transaction's own closes the editor without a
backup. Cancel, Escape or Back leaves the journal unchanged. The field must hold exactly one
transaction; to remove one, use Delete.

Changes carry over when you switch. From the form, **Beancount** shows the text the form's
unsaved changes would write. From the text, **Form** fills the form from what you typed and keeps
what the form does not show (tags, links, metadata, comments) for the save. If the form cannot
show the text (a price or cost, more than two decimals, a date after today, other postings, or a
different type of transaction), a warning offers **Keep editing** or **Discard text changes**,
which returns to the form as it was. If saving the form would also add a category to the
journal, the text cannot show that: save the form first.

A transaction the form cannot open has **Details** with **Edit as Beancount**, which opens the
same editor on the text only. A calculated amount that fills a balance check is not text in the
file and has no such action. On desktop, **Enter** in the text starts a new line;
**Ctrl+Enter** (**Cmd+Enter** on macOS) saves and **Escape** cancels.

### Add transactions as Beancount text

With **Show Beancount features** on, unless **Open journals with the new engine** is turned off, the editor
for a new transaction has the same **Form | Beancount** choice. **Beancount** starts empty and
takes one or more transactions written as in a Beancount file. **Paste** puts the text on the
clipboard into the field, after one blank line when the field already has text. The form's draft
is kept while you look at the text, and the text while you look at the form. The button reads
**Add** instead of **Save**. Nothing is converted between the two views.

**Add** writes the text exactly as written at the end of the journal, in the order given, with
left-out amounts, prices, tags, links, metadata and comments kept. Blank lines around the text
are dropped. Only transactions and comments are accepted; any other directive (an `open`, a
`balance`, an `option` and so on) is refused with its line. The new engine reads the journal
with the text added, so a transaction is accepted exactly when it would be accepted in the
file; it may use inactive accounts and categories and `Equity:` accounts, but not an unknown or
closed account, a currency the account does not take, an unbalanced transaction or a cost
(`{…}`). A transaction with more than two decimals is read-only once added, and one dated
after today is shown as upcoming, as when written by hand.

All or nothing: one refused transaction adds none of them, the error under the field names the
line of the text, and the journal is not changed. Everything is written in one conflict-checked,
backed-up save, and the message says how many transactions were added. If a transaction is
identical to one already in the journal (the same content, whatever the layout), a warning asks
first: **Keep editing** or **Add anyway**. Cancel, Escape or Back closes the editor without
writing. On desktop, **Enter** starts a new line and **Ctrl+Enter** (**Cmd+Enter** on macOS)
adds.

On wider layouts, a subtle row-wide hover highlight connects actions to the
account, category, transaction or budget. **Escape** cancels the active desktop
popup; **Enter** submits through its normal checks, except in the AI icon prompt,
where it starts generation rather than saving the picker. **Shift+Enter** adds a line
in multiline descriptions. Focused buttons/dropdowns keep their normal keyboard
actions and disabled actions cannot be submitted. Validation errors in account,
category and transaction edit dialogs appear in an error popup; dismiss it to
correct the retained draft. They do not replace persistent journal or storage
status on other screens.
If an external change makes an edit stale, follow [review steps](synchronization.md#reviewing-external-changes)
rather than resubmitting the old form.

## Review balances, budgets and spending

Home groups balances by currency and recent transactions by date. With the new engine, a
transaction dated after today appears under an **Upcoming** day heading and is left out of the
balances until its day; reports and budgets count it by its date.
Assigned category icons lead expense, income and reimbursement rows; transfers
use the destination-account icon and opening balances the opened-account icon.
These leading icons are not repeated beside their movement label.

Expense amounts carry a minus sign and income amounts a plus sign; income is
also tinted. Transfers have neither. An operation without a description is named
by its payee. Suggested transactions in the
[notification import inbox](#import-transactions-from-notifications-android-beta) read the
same way. A still-unset category is named in the error colour; other values that
are still missing use `—`.

Home also previews the current month's budgets below balances in the wide left
column, or after recent activity in a single column. The heading arrows open
the full screens. See [Home budget preview](budgets.md#home-budget-preview) for
ranking, row limits, currencies, empty states and the Settings toggle.

<img src="screenshots/home-mobile.png" alt="Single-column Home with balances, recent activity and budget preview" width="360">

Use **Budgets** to create and review limits, browse months, filter categories or
overspending, drill into transactions and open **Budget history**. Dated changes
preserve earlier limits, and **Budget order** arranges categories across months.
See [budgeting](budgets.md) and [shared budget ordering](shared-settings.md#budget-ordering)
for detailed behavior.

![Budgets with dated limits and category actions](screenshots/budgets-desktop.png)

Use **Reports** for income, net expenses and net result over the current/previous
month, year to date or a custom range, plus category and account breakdowns.
Reimbursements reduce expenses on their recorded dates; fees remain expenses.
Transfer/loan principal and balance adjustments are excluded. Different currencies
are always separate; reports do not infer exchange rates.
Transactions also has clickable per-day summaries.
It shows up to 50 operations at a time. Use the quiet **Older** and **Newer**
links above or below the list to browse history; **Latest** returns to recent
operations. Changing pages scrolls to the top of the screen. Account/category,
date range, currency and payee/description filters search the entire history,
not just the current page. Applied filters have removable chips.
**Clear all filters**, beside the filter toggle, clears all restrictions and
date-entry errors and returns to the latest page. It stays visible with the
filter panel collapsed, and is disabled when there is nothing to clear.
Report category buttons open this full browser with the report scope selected.
Budget transaction buttons retain a read-only preview (up to 50 matches), with
**Open in Operations** for the complete matching list and editing. The handoff
preserves the preview's month, category, currency and search. Shared Back
navigation preserves the originating Budgets or Reports view.
A date's summary
includes all matching operations on that day, even when they span several pages.
With a category selected, it totals only that category's postings, as Reports do;
other filters keep whole transactions in the summary.
See [reporting](reporting.md) for calculations and report scope.

![Monthly report with currency-specific totals and category breakdowns](screenshots/reports-desktop.png)

## Check an account's balance

A journal whose entries balance can still miss a transaction or hold one twice. A **balance
check** compares what TextMoney holds for an account with the real balance (the bank app, a
statement, the wallet) and keeps the comparison in the journal, so a later change that breaks it
is noticed. Balance checks need the new engine; with **Settings → Beancount → Open journals with
the new engine** turned off the action is not shown.

On **Accounts**, choose **Check balance** on an account (on a phone, tap the account and choose it
from the menu). Pick the day and type the actual balance **at the end of that day**; today is
preselected. A debt is typed as the amount owed (**Actual debt**), and a minus sign means below
zero, or a credit on a debt. TextMoney shows its own balance for that day and the difference:

- **Matches** enables **Save check**. The check is saved as a standard Beancount line dated the
  day after the one you picked, because Beancount checks the balance at the start of the day
  written (`2026-12-20 balance Assets:Wallet 187.60 EUR` for the end of 19 December). Entries
  added later for the checked day make a check for today fail; the dialog says so.
- A **difference** means nothing is saved. Find the missing or duplicate entries, then check
  again. **Show transactions** opens the account's transactions up to that day.

A day that already has a check for the account is replaced instead of getting a second line; the
dialog says so first. The dialog lists the account's **earlier checks**, newest first, five at a
time, with **Change** (day and amount) and **Delete** (after a confirmation). Notes and tolerance
written by hand on a line are kept when it is changed.

The account's row shows its last check, or the latest one that fails, in the error colour with the
difference. A line above every screen names the checks that fail, so a journal changed on another
device or in an editor shows them as soon as it is opened. When you change an older entry so that
a check no longer holds, the change is saved and the message says which check differs and by how
much. Fix the entry (or the check) to clear it.

Checks written by hand open too, including checks on categories, which are named in the warning
line when they fail. A check is judged as Beancount judges it: the check passes when the balance is
within one unit of the last written decimal place (`187.60` allows 0.01) or the written `~`
tolerance. TextMoney asks for an exact match when it writes a check. Journals with a balance check
before the account opens, in a currency the account does not declare, or with two different
amounts for one account and day stay closed at that line. Turning the new engine off closes a
journal that has balance checks.

## Adjust appearance and display settings

Settings offers a color theme (Mint, Teal, Grey, Sunflower, Tangerine, Berry,
Violet or Espresso), system/light/dark appearance and system or explicit
timezones. A color theme changes the whole app at once. Over-budget amounts stay
red in every theme.
Translations are English, German, Spanish, French, Japanese, Portuguese, Russian, Ukrainian and Simplified Chinese. Only English, Ukrainian and Russian have been proofread by native speakers; the other translations still need review, and feedback from native speakers is welcome. Language, color theme, appearance, motion, clock timezone,
backup cleanup and the Home-budget toggle remain device-local.
The Settings page labels device settings separately from journal-shared defaults.
The **Beancount** section at the end holds **Show Beancount features**, which is off by
default (see below). AI settings are an expandable section.
Timezone selection affects the default clock and current report/budget periods,
not saved transaction dates or times.

Use **Settings → Device settings → Motion** to control TextMoney’s animations.
**System default** follows the device’s reduced-motion preference when Flet
reports it. **Reduced motion** skips app-controlled transitions and jumps
directly to items the app needs to reveal. **Full motion** uses TextMoney’s
standard animations. The operating system can still reduce motion in native
controls. Tap, focus, and status feedback remain visible in every mode.

**Settings → Home → Journal display currencies** controls Home balance
section order and how compatible apps organize amounts. Account currencies not
listed appear afterward alphabetically; currencies without accounts do not add
empty sections. Save to apply it. This does not exchange currencies or combine
balances. See [journal display settings](journal-format.md#journal-display-settings-and-preserved-directives).

**Settings → Beancount → Show Beancount features** is for people who already use
Beancount. It is off by default. When it is on, account and category codes appear
next to names in lists, selectors and rule choices (creating or editing an account
or category always shows its code), **View journal file** appears below the
switch, and the transaction editor offers the transaction as Beancount text and, with the new
engine, adding transactions as Beancount text. The choice belongs to the journal folder, so it follows the folder to other
devices; a folder where codes were shown before keeps showing them.

For a read-only source view, turn the switch on, then choose **View journal
file**. **Journal file** shows the open journal with line
numbers and syntax highlighting; select source text with the platform's normal
controls to copy an excerpt without the line numbers. Refresh reads a new
snapshot. The screen never edits the journal, and normal background loading does
not replace the displayed snapshot.

**Settings → Beancount → Open journals with the new engine** is on by default on Android, Linux
and Windows and applies to this device only. It is shown whether **Show Beancount features** is
on or off. The new engine opens journals faster and checks them as Beancount does; balances,
budgets and transactions stay the same, and nothing in the journal changes when you switch. It also
opens journals with closed accounts and journals where an amount is left out for Beancount to work
out, and shows the worked-out amount; the file keeps it left out until you change that transaction
in TextMoney, which then writes its amounts.

Because it is stricter, a journal that opened before an update may now open read-only, with the
faulty line named; see [what is refused](journal-format.md#journals-that-now-open-read-only).
Correct the line, or for now turn the switch off to open the journal as before.

The app version/build appear in the Settings header and in **About**.
Translation maintenance is documented in [localization](localization.md).

### Updating

TextMoney is installed from GitHub, so nothing updates it for you. In a release
build for Android, Windows or Linux, **Settings → About** has **Check for new
versions**, off by default. Turned on, TextMoney asks GitHub once a day (at
start-up or when you return to the app) which version is newest. The request is
the one any browser makes to read the public release list: GitHub sees your
connection's address and the app version, and nothing else. No account, device
identifier or data from your records is sent, and there is no background service
or system notification. **Check now** asks once, even with the switch off.
**Include test versions** adds alpha, beta and release-candidate builds, which
may have more bugs; it starts on only when you already run one.

When a newer version has a file for your device, a snackbar announces it once, a
small dot appears on **More** and **Settings**, and **About** shows **Download**
and **What's new**. **View** in the snackbar lists the release notes. **Download**
opens that file in your browser (the APK for your phone's processor, the Windows
installer or the Linux AppImage); install it over the app and do not uninstall
TextMoney first, so your records and settings stay as they are. **Skip this
version** hides the dot until a newer version appears. A failed automatic check
only shows in **About**; the dot also disappears once you update. Source runs,
the development build and the browser preview do not check.

## Configure optional AI features

Open **Settings → AI**. Choose a provider, enter and save its API key, then
choose an image-generation model from that provider. Open an account or category's
**Choose icon** picker and expand **Create with AI**. Describe the icon and
choose **Generate icon**; review the result and choose **Save icon** to apply it.
The **Reference icon (optional)** field defaults to **No reference**. Tap it to
choose the icon present when this dialog opened, or an icon from another entry in
the same journal, to request a modification based on it. Icons are arranged on
**Categories** and **Accounts** tabs as trees, and one search by name covers both.
Choosing a reference does not change the icon selected for saving. Choose No
reference again to disable it. You can also use the offline catalogue without
configuring AI.

To make an icon from your own picture, such as a logo with a caption, choose
**My picture…** in the same chooser and pick a PNG, JPEG or WebP file up to
10 MiB. Tap **Whole picture** or **Trimmed margins**, or choose
**Cut out emblem (AI)** to get an **Emblem only** tile; a description helps point
at the wanted part. **Generate icon** redraws the picture instead. Review the
selected icon and choose **Save icon**. The cut-out needs an image-understanding model;
see [your own picture](entity-icons.md#your-own-picture) for limits.

**Adapt generated icons to the theme** is on by default in Settings → AI.
Neutral parts follow the theme while colored accents keep their colors.
Adaptation is heuristic; turn it off to preserve the generated image's original
colors. This setting affects future generations, not existing icons or imports.

Generation sends your description and the app's hidden instructions to the
selected provider; it sends a reference image too only when one is selected.
Reference category/account names and codes are not sent, and the journal is not
uploaded. Provider terms and charges apply. Generated-image rights are not
verified; check your rights, including those concerning any reference icon, before use. OpenAI,
Google Gemini and xAI image-generation models are available. The separate
image-understanding model is used for emblem cut-outs; it does not currently
provide receipt parsing. On Android, once notification imports are switched on,
**Settings → AI** also offers a **Notification rule model**, used only to
[draft an import rule](#draft-a-rule-with-ai) from one notification you choose.

API keys and model choices stay on the device, not in the journal or shared
settings. Key management requires the platform's secure storage; on Linux this
means a working Secret Service. Browser previews cannot manage keys. Saving a
key does not verify it with the provider. See [icons and AI](entity-icons.md)
for details.

## Import transactions from notifications (Android, beta)

Notification imports turn the notifications of your bank or payment apps into
suggested transactions that you review. The feature is in beta and exists
only in the Android app; other platforms do not have it. It stays hidden until
you turn on **Settings → Notification imports (beta)**.

TextMoney reads notifications only when you tap **Check now**. It does not
watch for notifications in the background, never dismisses or changes a
notification in Android, and changes your journal only when you choose **Save**
on a reviewed suggestion or confirm **Undo import**. The examples below use
made-up apps and amounts.

### Set up

1. In **Settings**, turn on **Enable notification imports**.
2. Choose **Enable checking**. If Android has not given TextMoney
   access, TextMoney explains what that access means first. **Continue** opens
   Android's notification access screen, where you allow TextMoney; then return
   to the app.
3. Choose **Apps to monitor** and tick the apps to read. Search by name; up to
   200 apps can be chosen.
4. Choose **Import notifications**.

The status card shows whether access is connected, that checking is on
and when notifications were last checked. Its refresh icon reads the status
again. One button is highlighted at a time, the next step: **Enable checking**, **Refresh status** (only while the status is unknown), **Open Android
settings**, **Apps to monitor**, then **Import notifications**.

**Import notifications** opens the inbox without checking anything, and Back
returns to the same place in Settings. It is disabled, with a reason, while no
app is chosen and nothing was ever captured. You can also open the inbox from the
inbox icon at the top of **Transactions**, where a badge counts suggestions
waiting for you, or from the banner that appears there when something is waiting.
**Check now** (⟳) next to it checks without leaving **Transactions** and reports
the result at the bottom of the screen.
**About notification access** repeats the explanation at any time.

Android's permission covers the notifications of every app. Choosing apps limits
only what TextMoney processes and keeps. **Turn off** stops checking but
does not change Android's permission; manage that in Android's settings.

### Check and review

**Check now** reads the notifications that Android is showing right now for the
chosen apps. Afterwards a short message says how many are new, changed, left out
because their text is too long, not added because the queue is full, or left out
as older notifications you may have handled already. In the last case it offers
**Review**, which opens **Add older notifications**. A notification you already
dismissed in Android cannot be read.

**Not processed** lists cards in this order:

- **Needs attention**: saves that were interrupted. The card says **Save outcome
  needs review**. Choose **Review save**, check your journal and say whether the
  transaction was saved. A wrong answer can create a duplicate or hide an unsaved
  transaction.
- **Suggested transactions**: a rule matched and produced a suggestion. The card
  starts with the signed amount and lists what is still missing. **Review** (or
  **Complete**) opens the usual transaction form, filled in from the
  notification. Fix any marked field and choose **Save**. **Skip** asks for
  confirmation and offers the review instead.
- **Ignored by rules**: an ignore rule matched. **Accept** (or **Accept all**,
  for two or more) confirms that nothing is to be imported. Its card also leaves
  once you dismiss the notification in Android; suggestions and unmatched
  notifications stay.
- **No matching rule**: no rule decided. Choose **Create rule** or **Skip**.
  A **Possible duplicate** card (see below) offers **Apply rules** and **Skip**.

Saving a suggestion needs a transaction type, amount, currency, account, category
(for expenses and income), date and time. A suggested expense, income or refund can
be split between categories like any transaction. Until the lines add up to the
**Total** and each has a category and an amount, **Categories** is listed among the
fields still to complete, the line at fault is outlined, and **Save** says what is
missing instead of saving. Going back and reopening the card keeps the split, and
applying a changed rule keeps it too: the rule's amount and fee become the total and the
preview says "Your split between categories stays." When the notification has no time but
its date is the day it arrived, the form offers the arrival time and says so.
Accounts and categories are checked against the journal that is open when you
review.

**Accept**, **Skip** and **Mark as already entered** move the notification to
**Processed** and erase TextMoney's copy of its text; the notification stays in
Android and the journal is unchanged. For five seconds a message offers **Undo**,
and nothing is written before it closes. If the app ends first, the
notifications are still in **Not processed**.

When an app posts the same text again under the same notification, the first
card gets a **Posted again** row instead of a new card. Tap it to add the repeat
as a separate purchase, which needs your confirmation. A notification with
different text becomes a new card that names the one it replaced. The same text
after you processed the first becomes a **Possible duplicate** card that says
why.

### Similar journal entries

If your journal already holds a transaction with the same amount and currency,
dated the same day or one day earlier or later, the suggestion shows **May
already be entered**. Money spent is compared with money that left an account,
and money received with money that arrived. For a transfer, either side counts,
and the sending side matches with or without its fee; an expense split across
categories is compared by its total, without the fee. **Review** and **Skip** open the **Similar journal
entries** sheet too.

The sheet lists each match with its date, time and account, and says what
matches, including how many minutes apart the times are, even across midnight.
Choose **Mark as already entered**, **Import as a separate transaction**, or
**Cancel**. Opened from **Skip**, the sheet also offers **Skip**, which asks
for confirmation as usual. **Cancel**, Back, a tap above the sheet and swiping
the sheet down leave the card as it was. The sheet does not appear for a
suggestion that belongs to another journal.

### Which journal

Each suggestion names the **Journal** it is for, by its folder and, unless it is
`textmoney.beancount`, its file name; its review says where **Save** writes. A
suggestion made before any journal was open is for whichever journal you save it
to. A red **not the open journal** line means another journal is open now.
**Review** then offers **Open another journal**, to switch back, or **Use open
journal**, to save it here instead; accounts and categories this journal lacks
are left for you to choose. An interrupted save can only be checked in the
journal where it started.

### Rules

A rule belongs to one app and sorts that app's notifications. In **Settings →
Notification imports**, each chosen app lists its rules as numbered cards with
a badge (**Suggest a transaction** or **Ignore notification**) and a switch.
Rules are tried in order and the first enabled match wins. Deselecting an app
keeps its rules but hides them.

On Android, tap a rule card for a menu: **Edit**, **Duplicate**, **Move up**,
**Move down**, **Delete**. The first rule cannot move up and the last cannot
move down. **Delete** asks for confirmation; it deletes only the rule. The drag
handle also reorders, and the switch turns a rule on or off.

**Add rule** (or **Create rule** on a card) opens the editor. A new, duplicated
or AI-drafted rule starts switched off: test it, then tick **Enable this rule**
or use the card's switch.

- **Patterns.** A **Title pattern** and/or **Text pattern** must match the whole
  title or text. Letters must match exactly, including capitals, and a run of
  spaces matches any run of whitespace. `{name}` captures part of the text, so
  `Paid {amount} {currency} at {shop}` matches `Paid 12.50 EUR at Corner Cafe`
  with amount `12.50`, currency `EUR` and shop `Corner Cafe`. Use `.*` to skip a
  period and everything after it, and `{{` or `}}` for a literal brace. A pattern
  has up to 512 characters and 8 captures; names use letters, digits and
  underscores, and two captures need text between them, except an amount followed
  directly by its currency, as in `{amount}{currency}`.
- **Special names.** Some names read a particular shape. `date`,
  `occurred_date` and `payment_date` read a date such as `2026-01-05`;
  `time`, `occurred_time` and `payment_time` read a time such as `14:30`;
  `currency`, or a name ending in `_currency`, reads a three-letter code or a
  currency symbol; and `amount` (also `balance`, `total`, `fee`, `commission`, or
  names ending in `_amount`, `_fee` or `_commission`) reads a number when a
  currency capture follows it directly, as in `{amount}{currency}`. Any other
  capture takes the shortest text that lets the rest of the pattern match.
- **Ignore rules.** Choose **Ignore notification** for notifications that never
  hold a transaction, such as a balance reminder. Ignore rules map nothing.
- **Transaction fields.** For a suggestion, each of type, amount, currency,
  account, destination account, destination amount, fee, fee currency, fee
  mode, category, payee, description, date and time is **Not set**, **Fixed** or
  **From text** (one of the captures). Choose the amount's **Decimal separator**
  and **Grouping separator**, the **Date format**, and map currency symbols such
  as `€=EUR`, one per line. The account's currency must match the notification's
  currency, and the date must be between 1970-01-01 and today. Required fields
  left unset are asked for at review.
- **Priority.** **Priority (1 is highest)** sets the rule's place in the order.
- **Test rule.** Pick an example notification from those saved for the app or
  type one, then choose **Test rule**. It says whether the rule matches, which
  rule wins at that priority, and previews the suggested transaction. Testing
  imports and changes nothing.

Saving or changing a rule never re-sorts notifications already in the inbox. The
next check uses it for new notifications. After **Create rule** on a card,
a dialog previews what your saved rules would do to that one notification and
changes it only when you confirm; a switched-off rule changes nothing. If you
saved the rule switched off, TextMoney says so and how to turn it on.

### Apply rules to recent notifications

When the current rules would sort differently some unmatched or ignored
notifications from the last seven days that still have their text, the
**Not processed** tab shows a notice with a count. **Review** opens **Apply
rules to recent notifications**; **Apply rules again** in the inbox menu opens
the same preview, and **Not now** hides the notice.

The dialog groups the notifications by the rule that would apply, suggestions
first, and shows for each what changes, what it was before, its full text and,
for a suggestion, the whole transaction with its problems. Notifications that
only get a different rule follow under **Only the rule changes**. Nothing
changes until you choose **Apply changes**, which applies everything listed at
once. It never touches suggestions, possible duplicates or finished
notifications, and writes nothing to the journal. If the journal in use has
changed since the preview, nothing is applied; preview again.

### Draft a rule with AI

AI can draft a rule from one notification. It is optional and needs a
**Notification rule model** and the provider's API key saved in **Settings → AI**
([setup](#configure-optional-ai-features)). Without them, the places that offer
drafting point to AI settings instead.

Choose **Fill in with AI** in the rule editor, or **Draft rule with AI** in a
card's menu. A dialog shows a notification title and text, which you can pick
from the notifications TextMoney holds or that Android currently shows for the
app, or type yourself, and edit or redact. Nothing is sent until you choose
**Send this sample**, and each draft asks again.

A request sends that title and text as shown, TextMoney's built-in instructions,
the journal's operating currencies (when it has any) and the app language. It
does not send your journal, accounts, categories, other notifications or the
source app's name. The provider may charge for each request, under its own terms
and with your key; TextMoney shows no price.

The draft opens full screen, switched off. TextMoney checks that its pattern
matches your sample, and you read it, choose **Test rule** and **Save** it. The
rule name follows the app language; patterns keep the notification's own words.
The AI is asked to take the date and the time separately. A date or time
TextMoney cannot read, such as one with a month name or with AM/PM, is left for
you to fill in.
Cancelling keeps the rule you were editing.

### What TextMoney keeps

TextMoney keeps notification data in private app storage that Android does not
back up, apart from your journal. Limits count from when TextMoney first saw a
notification:

- **Suggestions and interrupted saves:** their text and draft are kept for up to
  30 days. An unreviewed suggestion then expires: its text is removed and it moves
  to **Processed**, and a notice counts the expired ones until you choose
  **Acknowledge**. Cards warn seven days ahead. At most 500 suggestions and
  interrupted saves wait at once; more are not added until you process some.
- **Notifications without a suggestion** (no matching rule, ignored, possible
  duplicates): their text is kept for up to 7 days, and only for the newest 200.
  Their text is then removed and they move to **Processed** as **Captured content
  cleared**.
- **A short record** of each processed notification, without its text, keeps it
  from being suggested again: 90 days, and at most 10,000 records. Past that the
  record is forgotten and TextMoney remembers a cutoff time for the app, so older
  notifications that are still in Android are not suggested again.

Nothing is removed by TextMoney while **Enable notification imports** is off; the
limits apply again after you turn it on. Skipped, accepted and imported
notifications keep no text.

### Delete captured data and reset history

Both buttons are under **Data on this device**, in **Settings → Notification
imports**, and ask for confirmation. Neither changes Android's notifications or
your journal.

- **Delete captured data** erases all captured notification text and suggested
  transactions, which cannot be undone. Suggestions and samples move to
  **Processed** as **Captured content cleared**. Interrupted saves lose their
  text and amount details but stay to be resolved, so resolve them before
  deleting. Rules, app choices and the records that prevent duplicates are kept.
  If anything was captured, the same deletion is offered when you **Turn off** or
  switch imports off (all data), or deselect an app (that app's data); **Keep**
  leaves everything as it is.
- **Reset import history** deletes every record: suggestions, samples and
  processed entries. Ordinary checks will not suggest notifications posted
  before the reset. Rules and app choices are kept, and decisions already shared
  with other installs stay in the data folder. It is refused while an interrupted
  save or an unfinished undo exists. To bring back one older notification that
  Android still shows, use **Add older notifications** in the inbox menu; confirm
  that it could be a duplicate and compare it with your journal first.

### Processed and undo

**Processed** lists imported, accepted, skipped, already-entered, expired and
cleared notifications by the day they were posted, but only while Android still
shows them. TextMoney gets no removal event. A successful check hides the
entries of the chosen apps that Android no longer shows, and an entry that
returns is listed again. A failed check changes nothing. Hiding never deletes
the record, and the notification is not offered again.

Tap an entry for a menu. **Undo** returns an accepted, skipped or already-entered
notification to **Not processed**, sorted again by the current rules.
**Undo import** also removes the imported transaction from the journal it was
saved to. Both need the notification to be still in Android. **Undo import**
needs that journal open and without unsaved changes, and exactly one
transaction identical to the imported one; otherwise it explains why and changes
nothing. **Delete entry** hides the entry behind a five-second **Undo** and keeps
the notification from being offered again; the import can then no longer be
undone.

### TextMoney apps sharing a folder

TextMoney apps on one phone, such as TextMoney and TextMoney Dev, that open the
same data folder share the apps to monitor, rules and their order, and which
notifications were processed, through the `textmoney-phone-notifications` folder
next to the journal. A journal with another name has its own such folder, named
after it. Other phones and computers using the folder neither get nor
change any of it, so a new phone starts without rules. The phone is recognised by
its make, model and device name: after renaming it, an app kept installed carries
its data over, but a newly installed one does not find the earlier data.

The files are not encrypted. They hold app identifiers, hashed notification keys,
post times, decisions, rule names and patterns, the fingerprints and dates of
imported transactions and each install's name, but no notification text, drafts
or API keys. An app that already has rules asks you to confirm **Merge rules**
when the folder's rules differ. Settings and **Import notifications** mention
sharing only then, or when shared files cannot be read or a change has not reached
the folder. Version 0.4.31 and the 0.4.32 alphas used a `textmoney-notifications`
folder, which is no longer read; update the app you already use rather than
reinstalling it, so that its rules carry over.

### When access or the journal changes

- **Access revoked or listener disconnected.** The inbox shows a banner with a
  button to Settings, and the status card in Settings explains the problem and
  offers **Open Android settings**. **Check now** fails with a message that it
  could not read notifications, and changes nothing: nothing is deleted or
  hidden, and the data already captured stays until the limits above remove it.
  Grant access again, or use the refresh icon, then check.
- **A different journal is open.** Suggestions stay tied to the journal they
  were made for; see [Which journal](#which-journal).
- **A folder with other rules or apps is open.** The apps to monitor and the
  rules are the open folder's. A new folder has no rules until you add them, and
  keeps the apps you had ticked until you change them there.
  Waiting notifications stay listed and are sorted again by the open folder's
  rules, so a suggestion can become unsorted in a folder without that rule. The
  same happens when another TextMoney app on the phone changes the rules.
- **The journal changed.** Review uses the journal as it is now: fields that no
  longer fit, such as a closed account, are marked as still to complete, and the
  similar-entries check reads the current entries. Saving needs a journal that
  is loaded and free of unsaved changes, and stale forms follow the usual
  [review steps](synchronization.md#reviewing-external-changes). A card says when
  the rules changed after the suggestion was made, or when the app changed the
  notification, and asks for a careful review.
- **The phone's clock moved back.** Checks are refused until the time passes the
  last retention run.

### Android limits

- **Notification access** is a system-wide Android permission and can be
  withdrawn at any time. TextMoney cannot read notifications without it.
- **Low-RAM devices on Android 10 or earlier.** Android does not give
  notification access to apps on such devices, so imports cannot work there.
- **Work profiles.** Android ignores notification listeners running in a work
  profile, and a device policy can block notifications that come from a work
  profile.
- **Sensitive content.** Android 15 stops apps like TextMoney from reading the
  content of a notification where it detects a one-time passcode. TextMoney does
  not detect or work around that, so such a notification may arrive with that
  content hidden and match no rule. Android's documentation describes the change
  for Android 15; other versions and manufacturers have not been checked.
- **Only active notifications**, and only for the chosen apps. A title or text
  longer than 4,096 characters is left out and counted. A bundle's summary is
  ignored when it has individual notifications, and a notification with several
  text lines becomes one entry per line.
- **Not available:** background detection, other platforms, and recovery of
  notifications you dismissed in Android.

See Android's
[notification listener reference](https://developer.android.com/reference/android/service/notification/NotificationListenerService)
and [Android 15 behavior changes](https://developer.android.com/about/versions/15/behavior-changes-all#otp_redaction)
for the platform details.

## When a journal cannot be opened

If TextMoney finds something in the file that it cannot read, Main, Transactions,
Budgets, Accounts, Categories and Reports all show **This journal can't be opened**
instead of figures. Nothing is changed and nothing can be saved.

The file's text is shown read-only, starting just above the faulty line, with the
reason under that line. In a journal of several files it is the file with the
fault, or the one whose `include` line cannot be followed. **Show earlier lines** and **Show more lines** move
through the rest. Sometimes TextMoney cannot tell which line is wrong; it then
says so and shows the file from the start.

Correct the file in a text editor, then tap **Reload data**. You can also choose
**Open another journal**. Settings keeps working, and restarting the app shows the same
view until the file is corrected.

While the new engine is in use, the view also says that a journal which opened before an update
can be opened as before, and names the switch to turn off: **Settings → Beancount → Open journals
with the new engine**.

Unless that switch is turned off, a journal can
be refused because of an indented comment with no entry above it. Older TextMoney
versions left such comments behind when they deleted an entry. The view then
shows **TextMoney can repair this** with a **Repair…** button. It lists each line
as it is and as it will be, and changes nothing until you confirm. A backup is
made first. The repair only moves those comments to the start of the line; their
text stays. Afterwards the journal opens. If it has another problem, it stays
read-only and shows that one, which still has to be corrected in a text editor.

## Backups and next steps

Follow [sync between devices](synchronization.md) and
[backups and interrupted-save recovery](data-safety.md) before relying on
multi-device editing. Backups are not automatic undo or a substitute for an
independent copy.
Published version history is in [GitHub Releases](https://github.com/pioneer/textmoney/releases).

Priorities and scope may change during beta, with no release dates promised.
