"""Validated Android notification-bridge responses, without UI or journal access."""

import base64
import binascii
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from app.infrastructure.notification_store import MAX_SELECTED_APPS, IncomingNotification


class NotificationBridgeError(RuntimeError):
    """The native notification service is unavailable or returned invalid data."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class Bridge(Protocol):
    async def call(self, method: str, **arguments: object) -> object: ...


@dataclass(frozen=True)
class NotificationAccess:
    granted: bool
    connected: bool


@dataclass(frozen=True)
class NotificationApp:
    id: str
    name: str
    icon: bytes | None = None


@dataclass(frozen=True)
class NotificationReading:
    """What one read of the visible notifications brought back.

    `skipped` counts notifications the native side left out because their text
    exceeded the supported size; their content is never transferred.
    `shown` holds the occurrences `(app_id, key, posted_millis)` Android showed for
    the selected apps, including those left out. `None` means the reading did not
    report it, and nothing may be treated as removed.
    """

    notifications: tuple[IncomingNotification, ...] = ()
    skipped: int = 0
    shown: frozenset[tuple[str, str, int]] | None = None


class AndroidNotifications:
    def __init__(self, bridge: Bridge) -> None:
        self.bridge = bridge

    async def _call(self, method: str, **arguments: object) -> object:
        response = await self.bridge.call(method, **arguments)
        if not isinstance(response, dict) or type(response.get("ok")) is not bool:
            raise NotificationBridgeError("invalid_response")
        if not response["ok"]:
            code = response.get("error")
            if not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,64}", code):
                raise NotificationBridgeError("invalid_response")
            raise NotificationBridgeError(code)
        if "value" not in response:
            raise NotificationBridgeError("invalid_response")
        return response["value"]

    async def status(self) -> NotificationAccess:
        result = await self._call("status")
        if (
            not isinstance(result, dict)
            or type(result.get("access")) is not bool
            or type(result.get("connected")) is not bool
            or (result["connected"] and not result["access"])
        ):
            raise NotificationBridgeError("invalid_response")
        return NotificationAccess(result["access"], result["connected"])

    async def open_settings(self) -> None:
        if await self._call("open_settings") is not None:
            raise NotificationBridgeError("invalid_response")

    async def enable(self) -> None:
        if await self._call("enable") is not None:
            raise NotificationBridgeError("invalid_response")

    async def disable(self) -> None:
        if await self._call("disable") is not None:
            raise NotificationBridgeError("invalid_response")

    async def storage_dir(self) -> Path:
        result = await self._call("storage_dir")
        # The bridge reports an Android POSIX path, but Path.is_absolute() is
        # host-dependent and rejects "/data/..." on Windows. Accept a path that is
        # absolute in either form so the Android path and host-native test paths work.
        if (
            not isinstance(result, str)
            or not result
            or not (PurePosixPath(result).is_absolute() or Path(result).is_absolute())
        ):
            raise NotificationBridgeError("invalid_response")
        return Path(result)

    async def apps(self, icons: tuple[str, ...] = ()) -> tuple[NotificationApp, ...]:
        if (
            len(icons) > MAX_SELECTED_APPS
            or any(not item or len(item) > 1024 for item in icons)
            or len(set(icons)) != len(icons)
        ):
            raise NotificationBridgeError("invalid_apps")
        result = await self._call("apps", icons=list(icons))
        if not isinstance(result, list) or len(result) > 10_000:
            raise NotificationBridgeError("invalid_response")
        apps: list[NotificationApp] = []
        seen: set[str] = set()
        for item in result:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not isinstance(item.get("name"), str)
                or not item["id"]
                or len(item["id"]) > 1024
                or not item["name"].strip()
                or len(item["name"]) > 512
                or (
                    item.get("icon") is not None
                    and (not isinstance(item["icon"], str) or len(item["icon"]) > 64 * 1024)
                )
                or item["id"] in seen
            ):
                raise NotificationBridgeError("invalid_response")
            seen.add(item["id"])
            icon = None
            if item.get("icon") is not None:
                try:
                    decoded = base64.b64decode(item["icon"], validate=True)
                except (binascii.Error, ValueError):
                    raise NotificationBridgeError("invalid_response") from None
                if (
                    not decoded
                    or len(decoded) > 48 * 1024
                    or not decoded.startswith(b"\x89PNG\r\n\x1a\n")
                ):
                    raise NotificationBridgeError("invalid_response")
                icon = decoded
            apps.append(NotificationApp(item["id"], item["name"], icon))
        return tuple(apps)

    async def active(self, selected: tuple[str, ...]) -> tuple[IncomingNotification, ...]:
        return (await self.read(selected)).notifications

    async def read(self, selected: tuple[str, ...]) -> NotificationReading:
        if (
            not selected
            or len(selected) > MAX_SELECTED_APPS
            or any(not item or len(item) > 1024 for item in selected)
            or len(set(selected)) != len(selected)
        ):
            raise NotificationBridgeError("invalid_apps")
        response = await self._call("active", apps=list(selected))
        if (
            not isinstance(response, dict)
            or set(response) != {"notifications", "skipped", "shown"}
            or not isinstance(response["notifications"], list)
            or len(response["notifications"]) > 10_000
            or not isinstance(response["skipped"], list)
            or len(response["skipped"]) > 10_000
            or not isinstance(response["shown"], list)
            or len(response["shown"]) > 10_000
        ):
            raise NotificationBridgeError("invalid_response")
        shown: set[tuple[str, str, int]] = set()
        for entry in response["shown"]:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"app_id", "key", "posted_millis"}
                or entry["app_id"] not in selected
                or not isinstance(entry["key"], str)
                or not entry["key"]
                or len(entry["key"]) > 1024
                or type(entry["posted_millis"]) is not int
                or entry["posted_millis"] <= 0
            ):
                raise NotificationBridgeError("invalid_response")
            shown.add((entry["app_id"], entry["key"], entry["posted_millis"]))
        shown_keys = {(app_id, key) for app_id, key, _ in shown}
        for entry in response["skipped"]:
            if (
                not isinstance(entry, dict)
                or set(entry) != {"app_id", "key"}
                or entry["app_id"] not in selected
                or not isinstance(entry["key"], str)
                or not entry["key"]
                or len(entry["key"]) > 1024
                or (entry["app_id"], entry["key"]) not in shown_keys
            ):
                raise NotificationBridgeError("invalid_response")
        result = response["notifications"]
        notifications: list[IncomingNotification] = []
        for item in result:
            if (
                not isinstance(item, dict)
                or item.get("app_id") not in selected
                or not isinstance(item.get("key"), str)
                or not item["key"]
                or len(item["key"]) > 1024
                or type(item.get("posted")) is not int
                or item["posted"] <= 0
                or type(item.get("posted_millis")) is not int
                or item["posted_millis"] // 1000 != item["posted"]
                or not isinstance(item.get("version"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", item["version"])
                or any(
                    item.get(field) is not None
                    and (not isinstance(item[field], str) or len(item[field]) > 4096)
                    for field in ("title", "body")
                )
                or "title" not in item
                or "body" not in item
                or (item["app_id"], item["key"], item["posted_millis"]) not in shown
            ):
                raise NotificationBridgeError("invalid_response")
            notifications.append(
                IncomingNotification(
                    item["app_id"],
                    item["key"],
                    item["posted"],
                    item["version"],
                    item["title"],
                    item["body"],
                    item["posted_millis"],
                )
            )
        return NotificationReading(tuple(notifications), len(response["skipped"]), frozenset(shown))
