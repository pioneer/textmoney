"""#108: one transaction as Beancount text, driven through a real window in both layouts.

The journal is the synthetic one plus an expense with three decimals, which only the new
engine opens and the transaction form cannot edit.
"""

import pytest

from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY
from app.ui.transaction_source import TRANSACTION_SOURCE_KEY
from ui_tests.driver import Driver, label, transactions
from ui_tests.journal import BAKERY, BAKERY_AMOUNT, CURRENCY, synthetic_journal, today
from ui_tests.test_main_flows import bakery_text, open_bakery_editor, turn_on_beancount_features

pytestmark = pytest.mark.asyncio

PRECISE = "Synthetic precise"


@pytest.fixture
def journal_text() -> str:
    return (
        synthetic_journal()
        + f'\n{today()} * "{PRECISE}"\n  Expenses:Food 12.345 {CURRENCY}\n'
        + f"  Assets:Wallet -12.345 {CURRENCY}\n"
    )


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


async def open_text_editor(app: Driver) -> tuple[str, str]:
    """Open the seeded expense on its Beancount view; return the journal and the entry's text."""
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(BAKERY)
    before = app.journal_text()
    await open_bakery_editor(app)
    await app.tap_text(label("source_view_beancount"))
    await app.wait_for_text(label("source_text_label"))
    return before, bakery_text(before)


async def form_is_open(app: Driver) -> bool:
    return (await app.tester.find_by_key(TRANSACTION_AMOUNT_KEY)).count == 1


async def test_the_editor_has_no_source_view_while_the_setting_is_off(app: Driver) -> None:
    await app.wait_for_text(BAKERY)
    await open_bakery_editor(app)
    assert await app.count(label("source_view_beancount")) == 0
    assert await app.count(label("source_view_form")) == 0


async def clipboard_text(app: Driver) -> str | None:
    # The clipboard service binds to the page inside Flet's own task context.
    return await app.view.page.run_task(app.view._paste_from_clipboard)


async def test_copy_takes_the_text_as_shown_and_writes_nothing(app: Driver) -> None:
    before, original = await open_text_editor(app)
    # The clipboard outlives an app, so start from something that is not the entry.
    await app.view.page.run_task(app.view._copy_to_clipboard, "Synthetic earlier text")
    await app.tap_text(label("source_copy"))
    await app.wait_for_text(label("source_copied"))
    assert await clipboard_text(app) == original

    # An edit that is not saved yet is copied too, and "Copied" no longer stands for it.
    edited = original.replace(BAKERY_AMOUNT, "1.00")
    await app.enter_text(TRANSACTION_SOURCE_KEY, edited)
    await app.wait_for_gone(label("source_copied"))
    await app.tap_text(label("source_copy"))
    await app.wait_for_text(label("source_copied"))
    assert await clipboard_text(app) == edited
    assert app.journal_bytes() == before.encode()


async def test_cancelling_after_editing_the_text_writes_nothing(app: Driver) -> None:
    before, original = await open_text_editor(app)
    await app.enter_text(TRANSACTION_SOURCE_KEY, original.replace(BAKERY_AMOUNT, "1.00"))
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()
    await app.wait_for_text(BAKERY)


async def test_a_refused_text_is_explained_under_the_field_and_nothing_is_written(
    app: Driver,
) -> None:
    before, original = await open_text_editor(app)
    await app.enter_text(
        TRANSACTION_SOURCE_KEY, original.replace(f"-{BAKERY_AMOUNT}", "-not-a-number")
    )
    await app.tap_text(label("crud_save"))
    await app.wait_for_text_containing(label("source_error_line", line=4, reason="").rstrip())
    # The editor stays open with the text, and the file is untouched.
    assert await app.count(label("crud_save")) == 1
    assert app.journal_bytes() == before.encode()


async def test_unchanged_text_closes_without_writing(app: Driver) -> None:
    before, _original = await open_text_editor(app)
    await app.tap_text(label("crud_save"))
    await app.wait_for_gone(label("crud_save"))
    await app.pump(1000)
    assert app.journal_bytes() == before.encode()


async def test_switching_back_without_a_change_shows_the_same_form(app: Driver) -> None:
    before, _original = await open_text_editor(app)
    await app.tap_text(label("source_view_form"))
    await app.wait_for_text(label("crud_description_label"))
    await app.wait_until(lambda: form_is_open(app), "the form to show")
    assert app.journal_bytes() == before.encode()


async def test_text_the_form_cannot_show_is_warned_about(app: Driver) -> None:
    before, original = await open_text_editor(app)
    # Paying the amount into another account makes it a transfer: not this form's type.
    await app.enter_text(TRANSACTION_SOURCE_KEY, original.replace("Expenses:Food", "Assets:Card"))
    await app.tap_text(label("source_view_form"))
    await app.wait_for_text(label("source_form_warning_title"))
    await app.wait_for_text(label("source_form_kind_changed"))

    # Keep editing: the text and its view stay.
    await app.tap_text(label("keep_editing"))
    await app.wait_for_gone(label("source_form_warning_title"))
    await app.wait_for_text(label("source_text_label"))

    # Discard: the form as it was, with the file untouched.
    await app.tap_text(label("source_view_form"))
    await app.wait_for_text(label("source_form_warning_title"))
    await app.tap_text(label("source_discard"))
    await app.wait_for_gone(label("source_form_warning_title"))
    await app.wait_until(lambda: form_is_open(app), "the form to show again")
    assert app.journal_bytes() == before.encode()


async def test_details_of_a_transaction_the_form_cannot_open_edit_it_as_text(app: Driver) -> None:
    await turn_on_beancount_features(app)
    await app.navigate("home")
    await app.wait_for_text(PRECISE)
    before = app.journal_text()
    if app.phone:
        await app.tap_text(PRECISE)
    else:
        await app.tap_tooltip(f"Actions for {PRECISE}")
    await app.tap_option(label("details"))
    await app.wait_for_text(label("source_edit"))

    await app.tap_text(label("source_edit"))
    await app.wait_for_text(label("source_text_label"))
    # The form is not an option here, and the help says why.
    await app.wait_for_text(label("source_form_unavailable"))
    entry = "\n".join(line for line in before.split("\n")[-4:] if line.strip())
    await app.enter_text(TRANSACTION_SOURCE_KEY, entry.replace("12.345", "12.5"))
    await app.tap_text(label("crud_save"))

    after = await app.wait_for_journal(lambda text: text != before, "the edited text")
    assert after == before.replace("12.345", "12.5")
    assert len(transactions(after)) == len(transactions(before))
