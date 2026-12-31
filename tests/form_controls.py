"""Stable control lookup for the universal transaction dialog's UI tests."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import cast
from unittest.mock import MagicMock

import flet as ft
import flet.canvas as fc
from popup_keyboard import CategoryMenuConnector, PopupMenuBackScope

from app.ui.datetime_fields import DateTimeFields
from app.ui.fields import FieldSurface, field_of


def unwrapped(control: ft.Control) -> ft.Control:
    """The control inside the wrappers that give a field its identifier and its box."""
    if isinstance(control, ft.Semantics):
        assert control.content is not None
        control = control.content
    if isinstance(control, ft.Card) and isinstance(control.content, ft.SegmentedButton):
        return control.content
    return control.wrapped if isinstance(control, FieldSurface) else control


def form_rows(dialog: ft.AlertDialog) -> list[ft.Control]:
    """The transaction form's controls from top to bottom."""
    assert isinstance(dialog.content, ft.Column)
    return [unwrapped(control) for control in dialog.content.controls]


def dropdown_field(control: ft.Control) -> ft.Control:
    return field_of(control)


def assert_deletion_title(dialog: ft.AlertDialog, title: str) -> None:
    assert dialog.icon is None
    assert isinstance(dialog.title, ft.Row)
    assert dialog.title.vertical_alignment == ft.CrossAxisAlignment.CENTER
    icon, label = dialog.title.controls
    assert isinstance(icon, ft.Icon) and icon.icon == ft.Icons.WARNING_AMBER
    assert icon.size == 26 and icon.color == ft.Colors.ERROR
    assert isinstance(label, ft.Text) and label.value == title and label.expand


def category_content(option: ft.DropdownOption) -> ft.Container:
    assert isinstance(option.content, (fc.Canvas, CategoryMenuConnector))
    assert isinstance(option.content.content, ft.Container)
    return option.content.content


def change(control: ft.Dropdown | ft.Checkbox | ft.SegmentedButton | ft.TextField) -> None:
    handler = control.on_select if isinstance(control, ft.Dropdown) else control.on_change
    assert handler is not None
    cast(Callable[[object], object], handler)(MagicMock(control=control))


def click(control: ft.Button | ft.IconButton | ft.OutlinedButton | ft.TextButton) -> object:
    assert control.on_click is not None
    return cast(Callable[[object], object], control.on_click)(MagicMock(control=control))


async def click_async(
    control: ft.Button | ft.IconButton | ft.OutlinedButton | ft.TextButton,
) -> None:
    assert control.on_click is not None
    await cast(Callable[[object], Awaitable[None]], control.on_click)(MagicMock())


@dataclass
class TransactionForm:
    sign: ft.SegmentedButton
    sign_hint: ft.Text
    account: ft.Dropdown
    category: ft.Dropdown
    category_create: ft.IconButton
    amount: ft.TextField
    second_account: ft.Dropdown
    second_amount: ft.TextField
    special: ft.Dropdown
    reference: ft.Dropdown
    description: ft.TextField
    payee: ft.TextField
    advanced: ft.ExpansionTile
    fee_enabled: ft.Checkbox
    fee: ft.TextField
    fee_mode: ft.Dropdown
    fee_currency: ft.Dropdown
    fee_category: ft.Dropdown
    fee_category_create: ft.IconButton
    preview: ft.Text
    when: DateTimeFields
    split_button: ft.TextButton
    split_lines: ft.Container
    fee_included: ft.Text
    currency_menu: ft.Dropdown
    received_currency: ft.Dropdown

    def split_rows(self) -> list[tuple[ft.Dropdown, ft.TextField, ft.IconButton]]:
        """Category dropdown, amount and remove button of every line, in display order."""
        assert isinstance(self.split_lines.content, ft.Column)
        listing = next(
            item for item in self.split_lines.content.controls if isinstance(item, ft.ListView)
        )
        rows = []
        for item in listing.controls:
            assert isinstance(item, ft.Container) and isinstance(item.content, ft.Row)
            _, anchor, amount_box, remove = item.content.controls
            dropdown, amount = field_of(anchor), field_of(amount_box)
            assert isinstance(dropdown, ft.Dropdown)
            assert isinstance(amount, ft.TextField) and isinstance(remove, ft.IconButton)
            rows.append((dropdown, amount, remove))
        return rows

    def choose(self, kind: str) -> None:
        """Exercise sign/advanced controls, not a hidden operation selector."""
        assert kind in {"expense", "income", "reimbursement", "adjustment"}
        self.sign.selected = {"-" if kind == "expense" else "+"}
        self.special.value = kind if kind != "expense" else "income"
        change(self.sign)


def transaction_form(dialog: ft.AlertDialog) -> TransactionForm:
    content = dialog.content
    if isinstance(content, (ft.KeyboardListener, PopupMenuBackScope)):
        content = content.content
    assert isinstance(content, ft.Column)
    controls: dict[str, ft.Control] = {}
    when: DateTimeFields | None = None

    def visit(control: ft.Control) -> None:
        nonlocal when
        if isinstance(control, DateTimeFields):
            when = control
        if isinstance(control.data, str):
            controls[control.data] = control
        if isinstance(control, (ft.Card, ft.Container, ft.Semantics, fc.Canvas)) and isinstance(
            control.content, ft.Control
        ):
            visit(control.content)
        if isinstance(control, (ft.Row, ft.Column, ft.ExpansionTile, ft.Stack)):
            for child in control.controls or []:
                visit(child)

    visit(content)

    def get[T: ft.Control](key: str, cls: type[T]) -> T:
        value = controls[key]
        assert isinstance(value, cls)
        return value

    assert when is not None
    return TransactionForm(
        sign=get("sign", ft.SegmentedButton),
        sign_hint=get("sign_hint", ft.Text),
        account=get("account", ft.Dropdown),
        category=get("category", ft.Dropdown),
        category_create=get("category_create", ft.IconButton),
        amount=get("amount", ft.TextField),
        second_account=get("second_account", ft.Dropdown),
        second_amount=get("second_amount", ft.TextField),
        special=get("special", ft.Dropdown),
        reference=get("reference", ft.Dropdown),
        description=get("description", ft.TextField),
        payee=get("payee", ft.TextField),
        advanced=get("advanced", ft.ExpansionTile),
        fee_enabled=get("fee_enabled", ft.Checkbox),
        fee=get("fee", ft.TextField),
        fee_mode=get("fee_mode", ft.Dropdown),
        fee_currency=get("fee_currency", ft.Dropdown),
        fee_category=get("fee_category", ft.Dropdown),
        fee_category_create=get("fee_category_create", ft.IconButton),
        preview=get("preview", ft.Text),
        when=when,
        split_button=get("split_start", ft.TextButton),
        split_lines=get("split_lines", ft.Container),
        fee_included=get("fee_included", ft.Text),
        currency_menu=get("currency_menu", ft.Dropdown),
        received_currency=get("received_currency", ft.Dropdown),
    )
