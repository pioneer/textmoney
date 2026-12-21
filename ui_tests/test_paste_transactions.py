"""#144: adding transactions written as Beancount, driven through a real window in both layouts."""

import pytest

from app.ui.finance import NEW_ENGINE_KEY
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY
from ui_tests.driver import Driver, label, transactions
from ui_tests.journal import BAKERY, CURRENCY, today
from ui_tests.test_main_flows import bakery_text, turn_on_beancount_features

pytestmark = pytest.mark.asyncio

FIRST = "Synthetic pasted one"
SECOND = "Synthetic pasted two"


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def two_transactions() -> str:
    # The first leaves out the wallet's amount, which the engine works out; a comment sits between.
    return (
        f'{today()} * "{FIRST}"\n  Expenses:Food 5.00 {CURRENCY}\n  Assets:Wallet\n'
        f"; between the two\n"
        f'{today()} * "{SECOND}" #synthetic\n  Expenses:Transport 3.00 {CURRENCY}\n'
        f"  Assets:Wallet -3.00 {CURRENCY}"
    )


async def open_text_to_add(app: Driver) -> str:
    """Open Add transaction on its Beancount view; return the journal as it was."""
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))
    await app.wait_for_text(label("paste_help"))
    # Adding is its own action here, and the form's Save is gone.
    await app.wait_for_text(label("paste_add"))
    assert await app.count(label("crud_save")) == 0
    return before


async def test_pasted_transactions_are_added_as_written(app: Driver) -> None:
    before = await open_text_to_add(app)
    text = two_transactions()
    await app.enter_text(TRANSACTION_SOURCE_KEY, f"\n{text}\n\n")
    await app.tap_text(label("paste_add"))

    after = await app.wait_for_journal(lambda written: FIRST in written, "the pasted text")
    # Appended after what was there, byte for byte, with one blank line between.
    assert after == before.rstrip("\n") + "\n\n" + text + "\n"
    assert len(transactions(after)) == len(transactions(before)) + 2
    await app.wait_for_gone(label("paste_add"))
    await app.wait_for_text(label("paste_saved", count=2))
    await app.wait_for_text(FIRST)
    await app.wait_for_text(SECOND)


async def test_a_refused_paste_is_explained_at_its_line_and_nothing_is_written(app: Driver) -> None:
    before = await open_text_to_add(app)
    bad = (
        f'{today()} * "{FIRST}"\n  Expenses:Food 5.00 {CURRENCY}\n  Assets:Wallet\n\n'
        f'{today()} * "{SECOND}"\n  Expenses:Nowhere 1.00 {CURRENCY}\n  Assets:Wallet'
    )
    await app.enter_text(TRANSACTION_SOURCE_KEY, bad)
    await app.tap_text(label("paste_add"))
    await app.wait_for_text_containing(label("paste_error_line", line=5, reason="").rstrip())
    # The editor stays with its text, and not even the good transaction was written.
    assert await app.count(label("paste_add")) == 1
    assert app.journal_bytes() == before.encode()


async def test_other_directives_and_empty_text_are_refused_under_the_field(app: Driver) -> None:
    before = await open_text_to_add(app)
    await app.tap_text(label("paste_add"))
    await app.wait_for_text(label("paste_empty"))
    await app.enter_text(TRANSACTION_SOURCE_KEY, f"{today()} open Assets:Other {CURRENCY}")
    await app.tap_text(label("paste_add"))
    await app.wait_for_text(
        label("paste_error_line", line=1, reason=label("paste_only_transactions"))
    )
    assert app.journal_bytes() == before.encode()


async def test_cancelling_after_typing_writes_nothing(app: Driver) -> None:
    before = await open_text_to_add(app)
    await app.enter_text(TRANSACTION_SOURCE_KEY, two_transactions())
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("paste_add"))
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    await app.wait_for_text(BAKERY)


async def test_a_transaction_already_in_the_journal_is_asked_about(app: Driver) -> None:
    before = await open_text_to_add(app)
    existing = bakery_text(before)
    await app.enter_text(TRANSACTION_SOURCE_KEY, existing)
    await app.tap_text(label("paste_add"))
    await app.wait_for_text(label("paste_duplicates_title"))
    assert app.journal_bytes() == before.encode()

    # Keep editing: the warning goes, the editor stays, nothing is written.
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("paste_duplicates_title"))
    await app.wait_for_text(label("paste_add"))
    assert app.journal_bytes() == before.encode()

    # Add anyway writes it a second time.
    await app.tap_text(label("paste_add"))
    await app.wait_for_text(label("paste_duplicates_title"))
    await app.tap_text(label("paste_add_anyway"))
    after = await app.wait_for_journal(lambda text: text != before, "the second copy")
    assert after.count(f'"{BAKERY}"') == 2
    assert len(transactions(after)) == len(transactions(before)) + 1
    await app.wait_for_text(label("paste_saved", count=1))


async def test_switching_back_to_the_form_keeps_the_text(app: Driver) -> None:
    before = await open_text_to_add(app)
    await app.enter_text(TRANSACTION_SOURCE_KEY, two_transactions())
    await app.tap_text(label("source_view_form"))
    await app.wait_for_text(label("crud_description_label"))
    await app.wait_for_text(label("crud_save"))
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("paste_add"))
    await app.wait_for_text_containing(FIRST)
    assert app.journal_bytes() == before.encode()


async def test_paste_takes_the_text_on_the_clipboard(app: Driver) -> None:
    before = await open_text_to_add(app)
    text = two_transactions()
    # The clipboard service binds to the page inside Flet's own task context.
    await app.view.page.run_task(app.view._copy_to_clipboard, text)
    await app.tap_text(label("paste_button"))
    await app.wait_for_text_containing(FIRST)
    assert app.journal_bytes() == before.encode()
    await app.tap_text(label("paste_add"))
    after = await app.wait_for_journal(lambda written: SECOND in written, "the pasted text")
    assert after.endswith(text + "\n")
