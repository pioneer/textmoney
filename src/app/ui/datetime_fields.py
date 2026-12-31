"""Shared manual and picker date/time controls for expense forms."""

from collections.abc import Callable
from datetime import date, datetime

import flet as ft

from app.domain.ledger import LedgerError
from app.localization import date_input, parse_date_input, translate
from app.timekeeping import local_datetime, picker_timestamp, wall_timestamp
from app.ui.fields import FieldSurface
from app.ui.locales import flet_locale


class DateTimeFields(ft.Column):
    def __init__(
        self,
        language: str,
        zone: str,
        occurred: date | None = None,
        timestamp: str | None = None,
        *,
        device_zone: str | None = "system",
        compact: bool = False,
        show_accounting_date: bool = False,
    ) -> None:
        super().__init__(spacing=8, width=320)
        self.language = language
        self.zone = zone
        self.device_zone = device_zone
        self.compact = compact
        self.time_controls = ft.Column(spacing=8)
        self._changed: Callable[[], None] | None = None
        stamp = (
            datetime.fromisoformat(timestamp).replace(tzinfo=None)
            if timestamp
            else local_datetime(datetime.now().astimezone(), zone).replace(tzinfo=None)
        )
        displayed_date = occurred if show_accounting_date and occurred else stamp.date()
        self.original_occurred = occurred or stamp.date()
        self.original_timestamp = stamp.isoformat(timespec="seconds")
        self.occurred = ft.TextField(value=date_input(displayed_date, language))
        self.clock = ft.TextField(value=stamp.strftime("%H:%M:%S"))
        self.original_fields = self._field_values()
        self.initial_values = self._field_values()
        self._labels()

    def _field_values(self) -> tuple[str | None, str | None]:
        return self.occurred.value, self.clock.value

    @property
    def pristine(self) -> bool:
        return self._field_values() == self.initial_values

    def watch(self, changed: Callable[[], None]) -> None:
        """Report every date or time edit, whether typed or picked."""
        self._changed = changed
        self.occurred.on_change = self.clock.on_change = lambda _: changed()

    def _picked(self) -> None:
        if self._changed is not None:
            self._changed()
        self.page.update()

    def set_device_zone(self, zone: str | None) -> None:
        self.device_zone = zone
        self._labels()

    def set_zone(self, zone: str) -> None:
        if zone == self.zone:
            return
        self.zone = zone
        self._labels()

    def tr(self, key: str, **values: object) -> str:
        return translate(self.language, key, **values)

    def _labels(self) -> None:
        self.clock.expand = True
        self.occurred.label = self.tr("date")
        self.occurred.hint_text = self.tr("date_hint")
        self.occurred.helper = self.tr("date_hint")
        self.clock.label = self.tr("time")
        self.clock.hint_text = self.tr("time_hint")
        self.time_controls.controls = [
            ft.Row(
                [
                    FieldSurface(self.clock),
                    ft.IconButton(
                        icon=ft.Icons.SCHEDULE,
                        tooltip=self.tr("pick_time"),
                        on_click=self._pick_time,
                    ),
                ],
                spacing=0,
            ),
            ft.Text(
                self.tr(
                    "timezone_current",
                    zone=self.zone
                    if self.zone != "system"
                    else (f"{self.tr('timezone_system')} ({datetime.now().astimezone():%Z %z})"),
                ),
                size=12,
            ),
        ]
        self.controls = [
            self._date_row(self.occurred),
            *([] if self.compact else self.time_controls.controls),
        ]

    def set_language(self, language: str) -> None:
        if language == self.language:
            return
        pristine = self.pristine
        try:
            value = parse_date_input(self.occurred.value or "", self.language)
        except LedgerError:
            # A partially typed date retains its original format and hint.
            return
        original_date = parse_date_input(self.original_fields[0] or "", self.language)
        self.occurred.value = date_input(value, language)
        self.original_fields = (date_input(original_date, language), self.original_fields[1])
        self.language = language
        if pristine:
            self.initial_values = self._field_values()
        self._labels()

    def values(self) -> tuple[str, str]:
        if self._field_values() == self.original_fields:
            return self.original_occurred.isoformat(), self.original_timestamp
        occurred = parse_date_input(self.occurred.value or "", self.language)
        return occurred.isoformat(), wall_timestamp(occurred, self.clock.value or "", self.zone)

    def _date_row(self, field: ft.TextField) -> ft.Row:
        field.expand = True

        def pick() -> None:
            try:
                value = parse_date_input(field.value or "", self.language)
            except LedgerError:
                value = local_datetime(datetime.now().astimezone(), self.zone).date()

            def selected(event: ft.Event[ft.DatePicker]) -> None:
                if isinstance(picker.value, (date, datetime)):
                    chosen = picker.value
                    field.value = date_input(
                        local_datetime(chosen, self.device_zone or "system").date()
                        if isinstance(chosen, datetime)
                        else chosen,
                        self.language,
                    )
                    self._picked()

            if self.device_zone is None:
                raise LedgerError("crud_timezone_unavailable")
            picker = ft.DatePicker(
                # Flet transports dates as instants; use client-local noon to avoid day shifts.
                value=datetime.fromisoformat(picker_timestamp(value, "12:00", self.device_zone)),
                first_date=datetime.fromisoformat(
                    picker_timestamp(date(1970, 1, 1), "12:00", self.device_zone)
                ),
                last_date=datetime.fromisoformat(
                    picker_timestamp(date(2100, 12, 31), "12:00", self.device_zone)
                ),
                locale=flet_locale(self.language),
                on_change=selected,
            )
            self.page.show_dialog(picker)

        return ft.Row(
            [
                FieldSurface(field),
                ft.IconButton(
                    icon=ft.Icons.CALENDAR_TODAY,
                    tooltip=self.tr(
                        "pick_date" if self.device_zone is not None else "crud_timezone_unavailable"
                    ),
                    on_click=pick,
                    disabled=self.device_zone is None,
                ),
            ],
            spacing=0,
        )

    def _pick_time(self) -> None:
        try:
            value = datetime.strptime(self.clock.value or "", "%H:%M:%S").time()
        except ValueError:
            try:
                value = datetime.strptime(self.clock.value or "", "%H:%M").time()
            except ValueError:
                value = local_datetime(datetime.now().astimezone(), self.zone).time()

        def selected() -> None:
            if picker.value is not None:
                self.clock.value = picker.value.strftime("%H:%M:%S")
                self._picked()

        picker = ft.TimePicker(
            value=value,
            hour_format=ft.TimePickerHourFormat.H24,
            locale=flet_locale(self.language),
            on_change=selected,
        )
        self.page.show_dialog(picker)
