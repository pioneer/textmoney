"""The monitored apps the installs on this phone share through a data folder.

The app table stays what the rest of the app reads. A choice made here is recorded
in the same SQLite transaction, and choices of the other installs are applied to the
table when they arrive. Every method runs in the caller's transaction.
"""

import json
import sqlite3
from collections.abc import Callable, Iterable, Mapping

from app.domain.notification_sharing import (
    AppChoice,
    choice_data,
    merge_choice,
    next_stamp,
    parse_choice,
)


class AppChoices:
    def __init__(
        self,
        db: sqlite3.Connection,
        *,
        install_id: Callable[[], str],
        clock: Callable[[], int],
        touch: Callable[[str], None],
        drop_captured: Callable[[str], None],
        limit: int,
    ) -> None:
        self._db = db
        self._install_id = install_id
        self._clock = clock
        self._touch = touch
        # What unticking an app does to the text captured from it.
        self._drop_captured = drop_captured
        self._limit = limit
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS notification_app_scope (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                scope TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notification_app_choices (
                scope TEXT NOT NULL,
                app_id TEXT NOT NULL,
                data TEXT NOT NULL,
                PRIMARY KEY (scope, app_id)
            );
            """
        )

    @property
    def scope(self) -> str | None:
        """The folder whose list the app table holds; None before joining."""
        row = self._db.execute("SELECT scope FROM notification_app_scope").fetchone()
        return row["scope"] if row else None

    def state(self, scope: str) -> dict[str, AppChoice]:
        rows = self._db.execute(
            "SELECT app_id, data FROM notification_app_choices WHERE scope = ?", (scope,)
        )
        return {row["app_id"]: parse_choice(json.loads(row["data"])) for row in rows}

    def _selected(self) -> set[str]:
        rows = self._db.execute("SELECT app_id FROM notification_apps WHERE selected = 1")
        return {row["app_id"] for row in rows}

    def _select(self, app_id: str, selected: bool) -> None:
        if selected and len(self._selected()) >= self._limit:
            return
        self._db.execute(
            "INSERT INTO notification_apps (app_id, selected) VALUES (?, ?) "
            "ON CONFLICT(app_id) DO UPDATE SET selected = excluded.selected",
            (app_id, int(selected)),
        )

    def _put(self, scope: str, choice: AppChoice) -> None:
        self._db.execute(
            "INSERT INTO notification_app_choices (scope, app_id, data) VALUES (?, ?, ?) "
            "ON CONFLICT(scope, app_id) DO UPDATE SET data = excluded.data",
            (scope, choice.app_id, json.dumps(choice_data(choice), sort_keys=True)),
        )

    def _choose(self, scope: str, app_id: str, selected: bool, held: AppChoice | None) -> None:
        previous = (held.stamp,) if held else ()
        stamp = next_stamp(previous, self._install_id(), self._clock())
        self._put(scope, AppChoice(app_id, selected, stamp))
        self._touch(scope)

    def record(self, app_id: str, selected: bool) -> None:
        """Record a local choice."""
        scope = self.scope
        if scope is None:
            return
        held = self.state(scope).get(app_id)
        if held is None or held.selected != selected:
            self._choose(scope, app_id, selected, held)

    def adopt(self, scope: str) -> bool:
        """Take this folder's list.

        A folder without a list takes the ticks as they are. The first folder joined
        gets both lists combined, so nothing is unticked. Later ones replace the list
        without erasing captured text. Reports whether another folder's list replaced
        a different one.
        """
        previous = self.scope
        if previous == scope:
            return False
        shared = self.state(scope)
        local = self._selected()
        wanted = {app_id for app_id, choice in shared.items() if choice.selected}
        if previous is None or not shared:
            for app_id in sorted(local - wanted):
                self._choose(scope, app_id, True, shared.get(app_id))
        else:
            for app_id in sorted(local - wanted):
                self._select(app_id, False)
        for app_id in sorted(wanted - local):
            self._select(app_id, True)
        self._db.execute(
            "INSERT INTO notification_app_scope (id, scope) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET scope = excluded.scope",
            (scope,),
        )
        return previous is not None and self._selected() != local

    def merge(self, scope: str, copies: Iterable[Mapping[str, AppChoice]]) -> None:
        """Merge other installs' lists, and tick or untick what they changed."""
        held = self.state(scope)
        arrived: dict[str, bool] = {}
        for choices in copies:
            for app_id, choice in choices.items():
                mine = held.get(app_id)
                merged = merge_choice(mine, choice) if mine else choice
                if merged != mine:
                    held[app_id] = merged
                    self._put(scope, merged)
                    arrived[app_id] = merged.selected
        if self.scope != scope:
            return
        selected = self._selected()
        # Unticks first, which makes room for the ticks.
        for app_id, wanted in sorted(arrived.items(), key=lambda item: item[::-1]):
            if wanted and app_id not in selected:
                self._select(app_id, True)
            elif not wanted and app_id in selected:
                self._select(app_id, False)
                self._drop_captured(app_id)
