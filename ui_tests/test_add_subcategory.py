"""#160: add a subcategory from its parent, driven through a real window in both layouts.

Desktop rows have their own icon; on the phone the action is in the row's tap menu. The tester
cannot press Enter, so the form is saved with its button.
"""

import pytest

from app.ui.finance import QUICK_CATEGORY_NAME_KEY
from ui_tests.driver import Driver, label

pytestmark = pytest.mark.asyncio

# Desktop icons in tree order: Groceries, Transport, then Salary under Income.
ROW_ICON = {"Groceries": 0, "Salary": 2}
NAME = "Synthetic snacks"


async def open_form(app: Driver, parent: str) -> None:
    await app.navigate("categories")
    await app.wait_for_text(parent)
    if app.phone:
        await app.tap_text(parent)
        await app.tap_option(label("add_subcategory"))
    else:
        await app.tap_tooltip(label("add_subcategory"), index=ROW_ICON[parent])
    await app.wait_for_text(label("category_form_title"))
    await app.pump(300)


async def create(app: Driver) -> str:
    """Type the name, save, and return the journal once the form is gone."""
    before = app.journal_text()
    await app.enter_text(QUICK_CATEGORY_NAME_KEY, NAME)
    # The screen's own button has the same text; the form is over it.
    await app.tap_option(label("create_category"))
    text = await app.wait_for_journal(lambda text: text != before, "the new category")
    await app.wait_for_gone(label("category_form_title"))
    return text


def added_category(before: str, after: str) -> str:
    """The one `open` line that is new, after checking that nothing else changed."""
    old = before.splitlines()
    new = [line for line in after.splitlines() if line not in old]
    assert all(line in after.splitlines() for line in old), "existing lines were changed"
    assert [line.strip() for line in new if line.strip() and " open " not in line] == [
        f'name: "{NAME}"'
    ]
    (opened,) = [line for line in new if " open " in line]
    return opened.split()[2]


@pytest.mark.parametrize(
    ("parent", "identifier"), [("Groceries", "Expenses:Food"), ("Salary", "Income:Salary")]
)
async def test_add_subcategory_saves_under_its_parent_and_shows_it(
    app: Driver, parent: str, identifier: str
) -> None:
    before = app.journal_text()

    await open_form(app, parent)
    after = await create(app)

    assert added_category(before, after).startswith(f"{identifier}:")
    # The parent is open: the new row shows without a tap on its arrow.
    await app.wait_for_text(NAME)


async def test_add_subcategory_cancel_writes_nothing(app: Driver) -> None:
    before = app.journal_bytes()

    await open_form(app, "Groceries")
    await app.enter_text(QUICK_CATEGORY_NAME_KEY, NAME)
    await app.tap_option(label("crud_cancel"))
    await app.wait_for_gone(label("category_form_title"))
    await app.pump(1000)

    assert app.journal_bytes() == before
    assert await app.count(NAME) == 0


@pytest.mark.parametrize("layout", ["desktop"])
async def test_add_subcategory_from_a_heading_creates_a_top_level_category(app: Driver) -> None:
    before = app.journal_text()
    await app.navigate("categories")
    await app.wait_for_text("Salary")

    # The Expenses heading is first and the Income heading second.
    await app.tap_tooltip(label("create_category"), index=1)
    await app.wait_for_text(label("category_form_title"))
    await app.pump(300)
    after = await create(app)

    identifier = added_category(before, after)
    assert identifier.startswith("Income:") and identifier.count(":") == 1
    await app.wait_for_text(NAME)
