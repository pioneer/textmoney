"""Show on a notification's transaction form which fields still block saving."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Protocol

import flet as ft

from app.domain.notification_review import Gap, arrival_time
from app.domain.notification_rules import Draft
from app.ui.dialogs import show_dialog

Translate = Callable[..., str]

_FEE_ERRORS = {"fee", "fee_currency", "fee_mode"}


class LineMarks(Protocol):
    """The split's line editor, as the review marks and focuses it."""

    def flag(self, index: int | None, part: str | None) -> None: ...

    def target(self, index: int | None, part: str | None) -> ft.TextField | ft.Dropdown | None: ...


# The order in which a person fills the form in: Amount first, then top to bottom.
_FILL_ORDER = (
    "amount",
    "currency",
    "account",
    "category",
    "lines",
    "destination",
    "destination_amount",
    "date",
    "time",
    "fee",
    "fee_category",
    "fee_currency",
)


class ReviewMarks:
    """Error states, the remaining-fields summary and notes for one review form.

    Add ``summary`` and ``fee_note`` to the form. ``fields`` maps gap names to the
    inputs they mark; the transaction type is marked on ``sign`` and ``sign_hint``.
    A split's lines are one gap, ``"lines"``, marked on the line editor set as ``lines``;
    ``money`` writes an amount the way the form shows it.
    """

    def __init__(
        self,
        translate: Translate,
        *,
        sign: ft.SegmentedButton,
        sign_hint: ft.Text,
        fields: Mapping[str, ft.TextField | ft.Dropdown],
        clock: ft.TextField,
        money: Callable[[str], str] = str,
    ) -> None:
        self._tr = translate
        self._sign = sign
        self._sign_style = sign.style or ft.ButtonStyle()
        self._sign_hint = sign_hint
        self._fields = dict(fields)
        self._clock = clock
        self._money = money
        self.lines: LineMarks | None = None
        self._estimate: str | None = None
        for control in self._fields.values():
            if isinstance(control, ft.TextField):
                control.error_max_lines = 3
        self._summary_text = ft.Text(color=ft.Colors.ON_ERROR_CONTAINER, expand=True)
        self.summary = ft.Container(
            data="review_gaps",
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.WARNING_AMBER, color=ft.Colors.ON_ERROR_CONTAINER),
                    self._summary_text,
                ]
            ),
            bgcolor=ft.Colors.ERROR_CONTAINER,
            border_radius=8,
            padding=10,
            visible=False,
        )
        self.fee_note = ft.Text(
            translate("notification_fee_unread"), data="fee_note", visible=False
        )

    def read(self, draft: Draft, posted: int, zone: str) -> str:
        """Note what a freshly read draft left out and return the time to show."""
        self._estimate = arrival_time(posted, draft.date, draft.time, zone)
        self.fee_note.visible = any(name in _FEE_ERRORS for name, _ in draft.errors)
        return draft.time or self._estimate or ""

    def first_to_fill(self, gaps: tuple[Gap, ...]) -> ft.TextField | ft.Dropdown | None:
        """The first field the user still has to fill in, or None when there is none.

        The transaction type is a button group, not an input, so it is never chosen.
        """
        found = {gap.name: gap for gap in gaps}
        for name in _FILL_ORDER:
            if name not in found:
                continue
            gap = found[name]
            control = (
                self.lines.target(gap.line, gap.part)
                if name == "lines" and self.lines is not None
                else self._fields.get(name)
            )
            if control is not None and control.visible is not False and not control.disabled:
                return control
        return None

    def show(self, gaps: tuple[Gap, ...]) -> None:
        problems = {gap.name: self._message(gap) for gap in gaps}
        for name, control in self._fields.items():
            if isinstance(control, ft.TextField):
                control.error = problems.get(name)
            else:
                control.error_text = problems.get(name)
        kind = problems.get("kind")
        self._sign.style = replace(
            self._sign_style, side=ft.BorderSide(color=ft.Colors.ERROR) if kind else None
        )
        self._sign_hint.color = ft.Colors.ERROR if kind else None
        if kind:
            self._sign_hint.value = kind
        self._clock.helper = (
            self._tr("notification_time_from_arrival")
            if self._estimate is not None and self._clock.value == self._estimate
            else None
        )
        if self.lines is not None:
            line = next((gap for gap in gaps if gap.name == "lines"), None)
            self.lines.flag(line.line if line else None, line.part if line else None)
        self.summary.visible = bool(gaps)
        self._summary_text.value = self._tr(
            "notification_gap_summary", fields=", ".join(self._label(gap) for gap in gaps)
        )

    def explain(self, page: ft.Page, gaps: tuple[Gap, ...]) -> None:
        """Name every remaining field at once over the form."""
        show_dialog(
            page,
            ft.AlertDialog(
                modal=True,
                scrollable=True,
                title=self._tr("notification_gap_title"),
                content=ft.Column(
                    [ft.Text(f"• {self._label(gap)}: {self._message(gap)}") for gap in gaps],
                    tight=True,
                    spacing=8,
                ),
                actions=[
                    ft.TextButton(self._tr("keep_editing"), on_click=lambda _: page.pop_dialog())
                ],
            ),
        )

    def _message(self, gap: Gap) -> str:
        values = dict(gap.values)
        if gap.message == "notification_gap_date_format":
            values["format"] = self._tr("date_hint")
        if gap.name == "lines" and "amount" in values:
            values["amount"] = self._money(values["amount"])
        return self._tr(gap.message, **values)

    def _label(self, gap: Gap) -> str:
        if gap.name == "lines":
            return self._tr("split_categories")
        control = self._fields.get(gap.name)
        if control is None:
            return self._tr("notification_gap_type_label")
        return str(control.label)
