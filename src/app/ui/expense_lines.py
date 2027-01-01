"""Category lines of one split expense, income or refund: reorderable rows plus the counter."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

import flet as ft

from app.domain.ledger import ZERO, LedgerError, lines_remaining, money
from app.localization import format_amount
from app.ui.fields import FieldSurface, mark_input
from app.ui.tree_style import CategoryMenuAnchor

ROW_HEIGHT = 64


def split_amount_key(index: int) -> str:
    """The key of the amount field of the line now at ``index``."""
    return f"split-amount-{index}"


def split_category_identifier(index: int) -> str:
    """What Android calls the category menu of the line now at ``index``."""
    return f"split-category-{index}"


@dataclass
class LineRow:
    category: ft.Dropdown
    category_semantics: ft.Semantics
    amount: ft.TextField
    amount_semantics: ft.Semantics
    remove: ft.IconButton
    control: ft.Container


class ExpenseLines:
    """Imperative editor for the category lines; the dialog owns total, fee and saving.

    ``kind`` is ``"expense"``, ``"income"`` or ``"reimbursement"``. It decides how the
    lines add up to the total (an income total arrives after its fee was taken off; a
    refund has no fee, so its lines add up to the total) and the wording.

    A *following* line, set with ``set_lines(follow=...)``, always shows what is left to
    assign until the user types into its amount or removes it. A review marks the line a
    problem lies in through ``flag``; rows are fixed-height, so the mark is an outline and
    the explanation lives in the review's summary and dialog.
    """

    def __init__(
        self,
        *,
        tr: Callable[..., str],
        language: Callable[[], str],
        currency: Callable[[], str],
        totals: Callable[[], tuple[Decimal | None, Decimal | None]],
        options: Callable[[], list[ft.DropdownOption]],
        anchor: Callable[[ft.Dropdown], ft.Dropdown | CategoryMenuAnchor],
        icon: Callable[[str], ft.Control | None],
        changed: Callable[[], None],
        collapsed: Callable[[str | None], None],
    ) -> None:
        self.tr = tr
        self.language = language
        self.currency = currency
        self.totals = totals
        self.options = options
        self.anchor = anchor
        self.icon = icon
        self.changed = changed
        self.collapsed = collapsed
        self.kind = "expense"
        self.rows: list[LineRow] = []
        self._follower: LineRow | None = None
        self._flagged: tuple[int, str] | None = None
        self.listing = ft.ReorderableListView(
            show_default_drag_handles=False,
            item_extent=ROW_HEIGHT,
            spacing=0,
            height=0,
            on_reorder=self._reorder,
        )
        self.add = ft.TextButton(
            self.tr("split_add_category"),
            icon=ft.Icons.ADD,
            data="split_add",
            on_click=lambda _: self.append(None, self._prefill()),
        )
        self.counter = ft.Text(size=12, text_align=ft.TextAlign.END)
        self.control = ft.Container(
            ft.Column(
                [
                    ft.Text(self.tr("split_categories"), size=12, color=ft.Colors.OUTLINE),
                    self.listing,
                    ft.Row(
                        [
                            self.add,
                            ft.Container(
                                self.counter, expand=True, alignment=ft.Alignment.CENTER_RIGHT
                            ),
                        ],
                        spacing=0,
                    ),
                ],
                spacing=4,
                tight=True,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER,
            border_radius=8,
            padding=ft.Padding.only(left=4, top=8, right=8, bottom=4),
            visible=False,
            data="split_lines",
        )

    # -- content ---------------------------------------------------------------------------

    def set_lines(self, lines: Sequence[tuple[str | None, str]], follow: int | None = None) -> None:
        """Show ``lines``; the one at ``follow``, if any, takes what the others leave."""
        self.rows.clear()
        for category, amount in lines:
            self.rows.append(self._make_row(category, amount))
        self._follower = (
            self.rows[follow] if follow is not None and follow < len(self.rows) else None
        )
        self._layout()

    def follower_index(self) -> int | None:
        """Where the following line is now, or None when no line follows."""
        return self.rows.index(self._follower) if self._follower in self.rows else None

    def flag(self, index: int | None, part: str | None) -> None:
        """Outline the category (``"category"``) or amount of line ``index``; None clears."""
        self._flagged = (index, part) if index is not None and part is not None else None
        self._paint()

    def target(self, index: int | None, part: str | None) -> ft.Dropdown | ft.TextField | None:
        """The field of a line to fill, or the last line's amount when no line is at fault."""
        if not self.rows:
            return None
        if index is None or not 0 <= index < len(self.rows):
            return self.rows[-1].amount
        return self.rows[index].category if part == "category" else self.rows[index].amount

    def append(self, category: str | None, amount: str) -> None:
        self.rows.append(self._make_row(category, amount))
        self._layout()
        self.changed()

    def values(self) -> list[tuple[str, str]]:
        return [(row.category.value or "", row.amount.value or "") for row in self.rows]

    def refresh_options(self) -> None:
        for row in self.rows:
            row.category.options = self.options()

    def remaining(self, total: Decimal, fee: Decimal, amounts: Sequence[Decimal]) -> Decimal:
        return lines_remaining(total, fee, amounts, self.kind)

    def _make_row(self, category: str | None, amount: str) -> LineRow:
        dropdown = ft.Dropdown(
            data="split_category",
            expand=True,
            label=self.tr("income_category" if self.kind == "income" else "expense_category"),
            value=category,
            options=self.options(),
            leading_icon=self.icon(category or ""),
            on_select=self._category_selected,
        )
        field = ft.TextField(
            data="split_amount",
            width=112,
            label=self.currency(),
            value=amount,
            text_align=ft.TextAlign.END,
            on_change=self._amount_typed,
        )
        remove = ft.IconButton(
            ft.Icons.CLOSE,
            data="split_remove",
            tooltip=self.tr("split_remove_line"),
            on_click=self._remove,
        )
        handle = ft.ReorderableDragHandle(
            ft.Container(
                ft.Icon(ft.Icons.DRAG_INDICATOR, semantics_label=self.tr("split_drag")),
                width=32,
                height=48,
                alignment=ft.Alignment.CENTER,
            )
        )
        # Android gets no label for a menu or a field; `_layout` numbers them.
        category_semantics = ft.Semantics(content=FieldSurface(self.anchor(dropdown)), expand=True)
        amount_semantics = ft.Semantics(content=FieldSurface(field))
        row = LineRow(
            dropdown,
            category_semantics,
            field,
            amount_semantics,
            remove,
            ft.Container(
                ft.Row(
                    [handle, category_semantics, amount_semantics, remove],
                    spacing=4,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                height=ROW_HEIGHT,
                alignment=ft.Alignment.CENTER_LEFT,
            ),
        )
        return row

    def _layout(self) -> None:
        self._flagged = None  # Positions moved, so the next check marks them again.
        for index, row in enumerate(self.rows):
            row.amount.key = split_amount_key(index)
            row.amount_semantics.identifier = split_amount_key(index)
            row.category_semantics.identifier = split_category_identifier(index)
        self.listing.controls = [row.control for row in self.rows]
        self.listing.height = ROW_HEIGHT * len(self.rows)

    # -- events ----------------------------------------------------------------------------

    def _amount_typed(self, event: ft.Event[ft.TextField]) -> None:
        if self._follower is not None and self._follower.amount is event.control:
            self._follower = None  # Typing into the line makes its amount the user's.
        self.changed()

    def _category_selected(self, event: ft.Event[ft.Dropdown]) -> None:
        event.control.leading_icon = self.icon(event.control.value or "")
        self.changed()

    def _remove(self, event: ft.Event[ft.IconButton]) -> None:
        row = next((item for item in self.rows if item.remove is event.control), None)
        if row is None:
            return
        self.rows.remove(row)
        if row is self._follower:
            self._follower = None
        self._layout()
        if len(self.rows) <= 1:
            self.collapsed(self.rows[0].category.value if self.rows else None)
            return
        self.changed()

    def _reorder(self, event: ft.OnReorderEvent) -> None:
        old, new = event.old_index, event.new_index
        if (
            old is None
            or new is None
            or not (0 <= old < len(self.rows) and 0 <= new < len(self.rows))
        ):
            return
        self.rows.insert(new, self.rows.pop(old))
        self._layout()
        self.changed()

    # -- balance ---------------------------------------------------------------------------

    def _amounts(self) -> list[Decimal | None]:
        parsed: list[Decimal | None] = []
        for row in self.rows:
            text = (row.amount.value or "").strip()
            try:
                parsed.append(money(text) if text else None)
            except LedgerError:
                parsed.append(None)
        return parsed

    def _prefill(self) -> str:
        total, fee = self.totals()
        if total is None or fee is None:
            return ""
        left = self.remaining(total, fee, [a for a in self._amounts() if a is not None])
        return str(left) if left > ZERO else ""

    def duplicated(self) -> set[int]:
        """Indexes of lines whose category an earlier line already uses."""
        seen: set[str] = set()
        duplicates: set[int] = set()
        for index, row in enumerate(self.rows):
            if row.category.value in seen:
                duplicates.add(index)
            if row.category.value:
                seen.add(row.category.value)
        return duplicates

    def balanced(self) -> bool:
        total, fee = self.totals()
        amounts = self._amounts()
        if total is None or fee is None or total <= ZERO or len(self.rows) < 2:
            return False
        return (
            all(row.category.value for row in self.rows)
            and all(a is not None and a > ZERO for a in amounts)
            and not self.duplicated()
            and self.remaining(total, fee, [a for a in amounts if a is not None]) == ZERO
        )

    def _follow(self) -> None:
        """Give the following line what the other lines leave, if the totals are readable."""
        total, fee = self.totals()
        follower = self._follower
        if follower is None or total is None or fee is None or follower not in self.rows:
            return
        others = [
            amount
            for row, amount in zip(self.rows, self._amounts(), strict=True)
            if row is not follower and amount is not None
        ]
        left = self.remaining(total, fee, others)
        follower.amount.value = str(left) if left > ZERO else ""

    def _paint(self) -> None:
        """Outline duplicate categories and the line a review flagged."""
        duplicates = self.duplicated()
        flagged, part = self._flagged or (None, None)
        for index, row in enumerate(self.rows):
            marked = index in duplicates or (index == flagged and part == "category")
            mark_input(row.category, error=marked)
            mark_input(row.amount, error=index == flagged and part == "amount")

    def refresh(self) -> None:
        """Update the following line, the counter and the error marks from the values."""
        self._follow()
        duplicates = self.duplicated()
        self._paint()
        total, fee = self.totals()
        language, currency = self.language(), self.currency()
        if duplicates:
            self.counter.value = self.tr("split_duplicate")
            self.counter.color = ft.Colors.ERROR
        elif total is None or fee is None:
            self.counter.value = ""
        else:
            left = self.remaining(total, fee, [a for a in self._amounts() if a is not None])
            if left > ZERO:
                self.counter.value = self.tr(
                    "split_left", amount=format_amount(left, language, currency)
                )
                self.counter.color = ft.Colors.ERROR
            elif left < ZERO:
                self.counter.value = self.tr(
                    "split_over", amount=format_amount(-left, language, currency)
                )
                self.counter.color = ft.Colors.ERROR
            else:
                self.counter.value = (
                    self.tr(
                        "split_assigned_after_fee"
                        if self.kind == "income"
                        else "split_assigned_fee",
                        fee=format_amount(fee, language, currency),
                    )
                    if fee
                    else self.tr("split_assigned")
                )
                self.counter.color = ft.Colors.PRIMARY
