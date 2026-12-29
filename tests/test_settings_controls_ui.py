"""Controls on Settings keep receiving the window's values after the screen is refreshed.

Flet drops a control it loses track of from its session without an error: the window still
shows the tap, while Python keeps and saves the old value. These tests use Flet's real
session, so they depend on its pinned internals. Each runs inside `asyncio.run`, which
keeps the session's current-page context from reaching later tests.
"""

import asyncio
from unittest.mock import MagicMock

import flet as ft
import msgpack
import pytest
from flet.messaging.protocol import configure_encode_object_for_msgpack
from flet.messaging.session import Session

from app.ui.finance import FinanceView


class Updates:
    """Stands in for the update panel, which only release builds create."""

    def __init__(self) -> None:
        self.control = ft.TextButton("Check now")

    def render(self) -> None:
        pass

    def available_update(self) -> None:
        return None


def open_settings(monkeypatch: pytest.MonkeyPatch) -> tuple[Session, FinanceView]:
    connection = MagicMock()
    encode = configure_encode_object_for_msgpack(ft.BaseControl)
    connection.send_message.side_effect = lambda message: msgpack.packb(message, default=encode)
    session = Session(connection)
    session.page.platform = ft.PagePlatform.LINUX
    session.page.width = 1200
    msgpack.packb(session.get_page_patch(), default=encode)
    monkeypatch.setattr(FinanceView, "page", property(lambda _: session.page))
    monkeypatch.setattr(FinanceView, "_start_visit_at_top", lambda _: None)
    monkeypatch.setattr(FinanceView, "did_mount", lambda _: None)
    view = FinanceView()
    view.startup_complete = True
    view.updates = Updates()  # type: ignore[assignment]
    session.page.views[0].controls = [view]
    session.page.update()
    view._navigate("settings")
    return session, view


def refresh(session: Session, view: FinanceView) -> None:
    view._refresh()
    session.page.update()


def test_the_beancount_switches_take_the_windows_value_after_a_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        session, view = open_settings(monkeypatch)
        for _ in range(2):
            refresh(session, view)
            # Without a journal folder this row is disabled, and Flet ignores taps on it.
            view.beancount_toggle.disabled = view.beancount_toggle_tile.disabled = False
            for switch in (view.new_engine_toggle, view.beancount_toggle):
                # Python's own change must be sent before the client's value counts.
                switch.value = False
                switch.update()
                session.apply_patch(switch._i, {"value": True})
                assert switch.value is True

    asyncio.run(scenario())


def test_the_buttons_of_rebuilt_sections_stay_known_after_a_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        session, view = open_settings(monkeypatch)
        assert view.updates is not None
        for _ in range(2):
            refresh(session, view)
            for button in (view.journal_viewer_open, view.updates.control):
                assert button._i in session.index

    asyncio.run(scenario())
