"""#156: add and edit popups are wider in desktop windows, checked in a real window.

Widths are the ones the Flutter side reports after layout, not the values set in Python.
"""

import flet as ft
import pytest

from app.ui.dialogs import EDITOR_WIDTH
from app.ui.finance import NEW_ENGINE_KEY, TRANSACTION_AMOUNT_KEY, TRANSACTION_DESCRIPTION_KEY
from app.ui.transaction_source import TransactionSourceView
from ui_tests.driver import Driver, label
from ui_tests.test_transaction_source import open_text_editor

pytestmark = pytest.mark.asyncio

# A 390-pixel phone window minus the full-screen editor's two 16-pixel paddings.
PHONE_FORM = 390 - 32
# Too narrow for the full form: the window minus the dialog's margin (80) and padding (48).
NARROW_WINDOW = 640
NARROW_FORM = NARROW_WINDOW - 128

DESCRIPTION = "Synthetic draft"
AMOUNT = "17.25"


@pytest.fixture
def extra_preferences() -> dict[str, str]:
    return {NEW_ENGINE_KEY: "on"}


def form_width(app: Driver) -> int:
    return PHONE_FORM if app.phone else EDITOR_WIDTH


def top_dialog(app: Driver) -> ft.AlertDialog:
    dialog = app.app.page._dialogs.controls[-1]
    assert isinstance(dialog, ft.AlertDialog)
    return dialog


def editor_form(app: Driver) -> ft.Column:
    form = getattr(top_dialog(app), "form", None)
    assert isinstance(form, ft.Column)
    return form


def watch_width(app: Driver, control: ft.LayoutControl) -> list[float]:
    """Record the rendered width of `control`, now and whenever the layout changes it."""
    widths: list[float] = []
    control.on_size_change = lambda event: widths.append(event.width)
    app.app.page.update()
    return widths


async def wait_for_width(app: Driver, widths: list[float], width: float) -> None:
    async def reached() -> bool:
        return bool(widths) and abs(widths[-1] - width) <= 1

    await app.wait_until(reached, f"a width of {width:g} pixels (got {widths})")


async def resize(app: Driver, width: int) -> None:
    window = app.app.page.window
    window.width = width
    window.update()

    async def resized() -> bool:
        return app.app.page.width == width

    await app.wait_until(resized, f"the window to be {width} pixels wide")


async def open_add_transaction(app: Driver) -> None:
    await app.tap_text_until(label("add_transaction"), label("crud_description_label"))
    # A dialog needs several frames to open.
    await app.pump(500)


async def cancel(app: Driver) -> None:
    await app.tap_text(label("crud_cancel"))
    await app.wait_for_gone(label("crud_cancel"))


async def test_add_transaction_has_the_wider_form(app: Driver) -> None:
    before = app.journal_bytes()
    await open_add_transaction(app)
    await wait_for_width(app, watch_width(app, editor_form(app)), form_width(app))
    await cancel(app)
    assert app.journal_bytes() == before


@pytest.mark.parametrize("layout", ["desktop"])
async def test_a_narrower_window_shrinks_the_form_and_keeps_what_was_typed(app: Driver) -> None:
    before = app.journal_bytes()
    window_width = app.app.page.width
    assert window_width is not None
    await open_add_transaction(app)
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    await app.enter_text(TRANSACTION_AMOUNT_KEY, AMOUNT)
    widths = watch_width(app, editor_form(app))
    await wait_for_width(app, widths, EDITOR_WIDTH)

    await resize(app, NARROW_WINDOW)
    await wait_for_width(app, widths, NARROW_FORM)
    await app.wait_for_text(DESCRIPTION)
    await app.wait_for_text(AMOUNT)

    await resize(app, int(window_width))
    await wait_for_width(app, widths, EDITOR_WIDTH)
    await app.wait_for_text(DESCRIPTION)
    await app.wait_for_text(AMOUNT)
    await cancel(app)
    assert app.journal_bytes() == before


async def test_create_category_is_as_wide_as_the_form_behind_it(app: Driver) -> None:
    before = app.journal_bytes()
    await open_add_transaction(app)
    await app.enter_text(TRANSACTION_DESCRIPTION_KEY, DESCRIPTION)
    behind = watch_width(app, editor_form(app))
    await wait_for_width(app, behind, form_width(app))

    await app.tap_tooltip(label("create_category"))
    await app.wait_for_text(label("category_form_title"))
    await app.pump(500)
    # The popup's content sits inside the listener for Escape and Enter.
    listener = top_dialog(app).content
    assert isinstance(listener, ft.KeyboardListener)
    column = listener.content
    assert isinstance(column, ft.Column)
    widths = watch_width(app, column)

    async def measured() -> bool:
        return bool(widths)

    await app.wait_until(measured, "Create category to be measured")
    if app.phone:
        # Over the full-screen editor it stays an ordinary popup, narrower than the form.
        assert widths[-1] < behind[-1]
    else:
        await wait_for_width(app, widths, behind[-1])

    await app.tap_text(label("crud_cancel"), index=1)
    await app.wait_for_gone(label("category_form_title"))
    await app.wait_for_text(DESCRIPTION)
    await cancel(app)
    assert app.journal_bytes() == before


async def test_the_beancount_text_is_as_wide_as_the_form(app: Driver) -> None:
    before, _original = await open_text_editor(app)
    await app.pump(500)
    form = editor_form(app)
    view = next(c for c in form.controls if isinstance(c, TransactionSourceView))
    widths = watch_width(app, view.field)
    await wait_for_width(app, widths, form_width(app))
    await cancel(app)
    assert app.journal_bytes() == before.encode()


async def test_opening_balance_fields_fill_the_form(app: Driver) -> None:
    before = app.journal_bytes()
    # An opening balance is titled by its account.
    title = f"{label('kind_opening')} → Wallet"
    await app.wait_for_text(title)
    if app.phone:
        await app.tap_text(title)
    else:
        # Its menu is named after the kind of entry alone.
        await app.tap_tooltip(f"Actions for {label('kind_opening')}")
    await app.tap_option(label("crud_edit"))
    await app.wait_for_text(label("opening_balance_date"))
    await app.pump(500)
    amount = editor_form(app).controls[1]
    assert isinstance(amount, ft.TextField)
    await wait_for_width(app, watch_width(app, amount), form_width(app))
    await cancel(app)
    assert app.journal_bytes() == before


async def test_other_suggestions_for_a_category_fill_the_form(app: Driver) -> None:
    before = app.journal_bytes()
    await app.navigate("categories")
    await app.tap_text_until(label("create_category"), label("category_form_title"))
    await app.pump(500)
    # A name that has more than one code to offer.
    app.view.category_name.value = "Продукти"
    app.view._category_attributes_changed(None)
    await app.wait_for_text(label("code_suggestion_alternatives"))
    dropdown = app.view.category_suggestion_alternatives
    await wait_for_width(app, watch_width(app, dropdown), form_width(app))
    await cancel(app)
    assert app.journal_bytes() == before
