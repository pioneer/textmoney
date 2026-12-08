import asyncio
import base64
from pathlib import Path
from xml.etree import ElementTree

import pytest

from app.infrastructure.notifications_android import AndroidNotifications, NotificationBridgeError


class FakeBridge:
    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def call(self, method: str, **arguments: object) -> object:
        self.calls.append((method, arguments))
        return self.response


def test_bridge_reads_only_selected_app_notifications() -> None:
    bridge = FakeBridge(
        {
            "ok": True,
            "value": {
                "notifications": [
                    {
                        "app_id": "bank.app",
                        "key": "key:1000",
                        "posted": 1,
                        "posted_millis": 1000,
                        "version": "a" * 64,
                        "title": "Bank",
                        "body": "Paid 5 EUR",
                    }
                ],
                "skipped": [],
                "shown": [{"app_id": "bank.app", "key": "key:1000", "posted_millis": 1000}],
            },
        }
    )
    items = asyncio.run(AndroidNotifications(bridge).active(("bank.app",)))
    assert len(items) == 1 and items[0].body == "Paid 5 EUR"
    assert bridge.calls == [("active", {"apps": ["bank.app"]})]
    with pytest.raises(NotificationBridgeError, match="invalid_response"):
        asyncio.run(AndroidNotifications(bridge).active(("another.app",)))


def test_bridge_reports_oversized_notifications_without_failing_the_read() -> None:
    bridge = FakeBridge(
        {
            "ok": True,
            "value": {
                "notifications": [
                    {
                        "app_id": "bank.app",
                        "key": "kept",
                        "posted": 1,
                        "posted_millis": 1000,
                        "version": "a" * 64,
                        "title": "Bank",
                        "body": "Paid 5 EUR",
                    }
                ],
                "skipped": [
                    {"app_id": "bank.app", "key": "large-1"},
                    {"app_id": "bank.app", "key": "large-2"},
                ],
                "shown": [
                    {"app_id": "bank.app", "key": key, "posted_millis": 1000}
                    for key in ("kept", "large-1", "large-2", "summary")
                ],
            },
        }
    )
    reading = asyncio.run(AndroidNotifications(bridge).read(("bank.app",)))
    assert [item.key for item in reading.notifications] == ["kept"]
    assert reading.skipped == 2
    assert reading.shown == frozenset(
        ("bank.app", key, 1000) for key in ("kept", "large-1", "large-2", "summary")
    )
    assert asyncio.run(AndroidNotifications(bridge).active(("bank.app",))) == reading.notifications


def _shown(**changes: object) -> dict[str, object]:
    return {"app_id": "bank.app", "key": "k", "posted_millis": 1000, **changes}


def _answer(**changes: object) -> dict[str, object]:
    return {"notifications": [], "skipped": [], "shown": [], **changes}


_NOTIFICATION = {
    "app_id": "bank.app",
    "key": "k",
    "posted": 1,
    "posted_millis": 1000,
    "version": "a" * 64,
    "title": "Bank",
    "body": "Paid 5 EUR",
}


@pytest.mark.parametrize(
    "value",
    [
        [],
        {"notifications": []},
        {"notifications": [], "skipped": []},
        _answer(skipped=1),
        _answer(skipped=[{"app_id": "another.app", "key": "k"}], shown=[_shown()]),
        _answer(skipped=[{"app_id": "bank.app", "key": ""}], shown=[_shown()]),
        _answer(skipped=[{"app_id": "bank.app", "key": "k", "body": "x"}], shown=[_shown()]),
        _answer(skipped=["k"], shown=[_shown()]),
        {"notifications": [], "skipped": []},
        _answer(shown=1),
        _answer(shown=[_shown()] * 10_001),
        _answer(shown=["k"]),
        _answer(shown=[_shown(body="x")]),
        _answer(shown=[{"app_id": "bank.app", "key": "k"}]),
        _answer(shown=[_shown(app_id="another.app")]),
        _answer(shown=[_shown(key="")]),
        _answer(shown=[_shown(key="k" * 1025)]),
        _answer(shown=[_shown(posted_millis=True)]),
        _answer(shown=[_shown(posted_millis=0)]),
        _answer(shown=[_shown(posted_millis="1000")]),
        _answer(notifications=[_NOTIFICATION]),
        _answer(notifications=[_NOTIFICATION], shown=[_shown(posted_millis=1001)]),
        _answer(skipped=[{"app_id": "bank.app", "key": "k"}], shown=[_shown(key="other")]),
    ],
    ids=[
        "old-list",
        "no-skipped",
        "no-shown",
        "skipped-count",
        "other-app",
        "empty-key",
        "extra",
        "bare-key",
        "shown-missing",
        "shown-not-a-list",
        "shown-too-long",
        "shown-bare-key",
        "shown-content",
        "shown-no-time",
        "shown-other-app",
        "shown-empty-key",
        "shown-long-key",
        "shown-bool-time",
        "shown-zero-time",
        "shown-text-time",
        "notification-not-shown",
        "notification-shown-at-another-time",
        "skipped-not-shown",
    ],
)
def test_bridge_rejects_malformed_active_responses(value: object) -> None:
    bridge = FakeBridge({"ok": True, "value": value})
    with pytest.raises(NotificationBridgeError, match="invalid_response"):
        asyncio.run(AndroidNotifications(bridge).read(("bank.app",)))


def test_bridge_reads_validated_app_icons() -> None:
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    bridge = FakeBridge(
        {
            "ok": True,
            "value": [
                {
                    "id": "bank.app",
                    "name": "Bank",
                    "icon": base64.b64encode(png).decode("ascii"),
                }
            ],
        }
    )

    apps = asyncio.run(AndroidNotifications(bridge).apps(("bank.app",)))

    assert apps[0].icon == png
    assert bridge.calls == [("apps", {"icons": ["bank.app"]})]
    bridge.response = {
        "ok": True,
        "value": [{"id": "bank.app", "name": "Bank", "icon": "not-base64"}],
    }
    with pytest.raises(NotificationBridgeError, match="invalid_response"):
        asyncio.run(AndroidNotifications(bridge).apps())


@pytest.mark.parametrize(
    "response",
    [
        {"ok": True, "value": {"access": False, "connected": True}},
        {"ok": True, "value": {"access": 1, "connected": False}},
        {"ok": False, "error": "private text / not an error code"},
        {"ok": True},
    ],
)
def test_invalid_bridge_responses_fail_explicitly(response: object) -> None:
    with pytest.raises(NotificationBridgeError, match="invalid_response"):
        asyncio.run(AndroidNotifications(FakeBridge(response)).status())


def test_permission_failure_is_preserved_as_a_stable_error_code() -> None:
    bridge = FakeBridge({"ok": False, "error": "access_required"})
    with pytest.raises(NotificationBridgeError, match="access_required"):
        asyncio.run(AndroidNotifications(bridge).active(("bank.app",)))


def test_listener_can_be_disabled_and_reports_failures() -> None:
    bridge = FakeBridge({"ok": True, "value": None})
    asyncio.run(AndroidNotifications(bridge).disable())
    assert bridge.calls == [("disable", {})]
    bridge.response = {"ok": False, "error": "listener_unavailable"}
    with pytest.raises(NotificationBridgeError, match="listener_unavailable"):
        asyncio.run(AndroidNotifications(bridge).disable())


def test_storage_directory_requires_an_absolute_native_path() -> None:
    bridge = FakeBridge({"ok": True, "value": "/data/user/0/app/no_backup"})
    assert asyncio.run(AndroidNotifications(bridge).storage_dir()).name == "no_backup"
    bridge.response = {"ok": True, "value": "relative"}
    with pytest.raises(NotificationBridgeError, match="invalid_response"):
        asyncio.run(AndroidNotifications(bridge).storage_dir())


def test_storage_directory_accepts_android_posix_paths_on_any_host() -> None:
    # The bridge reports Android paths; Path.is_absolute() is host-dependent and
    # rejects "/data/..." on Windows, so validation must accept the POSIX form.
    bridge = FakeBridge({"ok": True, "value": "/data/user/0/app/no_backup"})
    assert asyncio.run(AndroidNotifications(bridge).storage_dir()) == Path(
        "/data/user/0/app/no_backup"
    )
    for rejected in ("", "relative", "data/user/0/app"):
        bridge.response = {"ok": True, "value": rejected}
        with pytest.raises(NotificationBridgeError, match="invalid_response"):
            asyncio.run(AndroidNotifications(bridge).storage_dir())


def test_native_listener_is_disabled_until_explicitly_enabled() -> None:
    manifest = (
        Path(__file__).resolve().parents[1]
        / "extensions/notification-bridge/src/flutter/notification_bridge/android"
        / "src/main/AndroidManifest.xml"
    )
    root = ElementTree.parse(manifest).getroot()
    android = "{http://schemas.android.com/apk/res/android}"
    service = root.find("./application/service")
    assert service is not None
    assert service.get(f"{android}enabled") == "false"
    assert service.get(f"{android}permission") == (
        "android.permission.BIND_NOTIFICATION_LISTENER_SERVICE"
    )
