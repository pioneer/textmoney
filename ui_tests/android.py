"""Drive the Dev APK from outside, over adb and Android's own UI tree.

The tests cannot read the app's state: they check what the screen shows and what
reached the journal folder. A screen dump takes a few seconds, can fail while
something animates and can still show the previous screen right after a tap, so
every read waits for what it expects.
"""

import re
import shlex
import tempfile
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from app.journal import FILENAME
from tools.android_emulator import PACKAGE, Adb, EmulatorError
from ui_tests.driver import label

DOCUMENTS = "/sdcard/Documents"
# The one folder the tests own on the device; it is emptied before each test.
TEST_FOLDER = "TextMoneyUI"
JOURNAL_DIRECTORY = f"{DOCUMENTS}/{TEST_FOLDER}/Books"
DUMP_FILE = "/sdcard/textmoney-ui-dump.xml"
TIMEOUT_SECONDS = 30.0
POLL_SECONDS = 0.3


@dataclass(frozen=True)
class Node:
    """One element of a screen dump."""

    text: str
    description: str
    hint: str
    kind: str
    focused: bool
    bounds: tuple[int, int, int, int]
    identifier: str = ""
    checked: bool = False

    def matches(self, label: str) -> bool:
        """Exactly the text or description, or the first line of the description.

        Flutter joins a tile's title and subtitle with a newline. Parts of a line and
        other letter case do not count: "ALLOW" must not hit "Allow TextMoney...".
        """
        return label in (self.text, self.description, self.description.split("\n", 1)[0])

    def inside(self, other: "Node") -> bool:
        left, top, right, bottom = other.bounds
        x, y = self.center
        return left <= x <= right and top <= y <= bottom

    @property
    def center(self) -> tuple[int, int]:
        left, top, right, bottom = self.bounds
        return (left + right) // 2, (top + bottom) // 2


def parse_screen(xml: str) -> list[Node]:
    """The visible elements of a `uiautomator dump`, in the order Android lists them."""
    nodes = []
    for element in ElementTree.fromstring(xml).iter("node"):
        match = re.fullmatch(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", element.get("bounds", ""))
        if match is None:
            continue
        left, top, right, bottom = (int(value) for value in match.groups())
        if right <= left or bottom <= top:
            continue
        nodes.append(
            Node(
                text=element.get("text", ""),
                description=element.get("content-desc", ""),
                hint=element.get("hint", ""),
                kind=element.get("class", ""),
                focused=element.get("focused") == "true",
                bounds=(left, top, right, bottom),
                identifier=element.get("resource-id", ""),
                checked=element.get("checked") == "true",
            )
        )
    return nodes


def shown_labels(nodes: list[Node]) -> list[str]:
    """What the screen says, for a failure message."""
    found = []
    for node in nodes:
        found += [value for value in (node.text, node.description) if value]
    return found


def input_text_argument(value: str) -> str:
    """`value` as `adb shell input text` takes it: it types ASCII and reads %s as a space."""
    if not value or not value.isascii() or not value.isprintable() or "%s" in value:
        raise ValueError(f"adb cannot type {value!r}; use printable ASCII without '%s'.")
    return value.replace(" ", "%s")


class Android:
    """The app on one emulator."""

    def __init__(self, adb: Adb, package: str = PACKAGE) -> None:
        self.adb = adb
        self.package = package

    # Screen ---------------------------------------------------------------------

    def dump(self) -> str:
        """The current screen as XML, or an empty string while Android cannot give one."""
        script = (
            f"rm -f {DUMP_FILE}; uiautomator dump {DUMP_FILE} >/dev/null 2>&1; "
            f"cat {DUMP_FILE} 2>/dev/null"
        )
        result = self.adb.run("exec-out", script, check=False)
        return result.stdout.decode("utf-8", "replace")

    def screen(self) -> list[Node]:
        xml = self.dump()
        if not xml:
            return []
        try:
            return parse_screen(xml)
        except ElementTree.ParseError:
            return []

    def wait_until(
        self,
        condition: Callable[[list[Node]], Node | bool | None],
        description: str,
        timeout: float = TIMEOUT_SECONDS,
    ) -> Node | bool:
        """Read the screen until `condition` returns something truthy."""
        deadline = time.monotonic() + timeout
        while True:
            nodes = self.screen()
            if found := condition(nodes):
                return found
            if time.monotonic() > deadline:
                raise AssertionError(
                    f"Timed out after {timeout:g} s waiting for {description}. "
                    f"On screen: {shown_labels(nodes)}"
                )
            time.sleep(POLL_SECONDS)

    def wait_for(
        self, label: str, *, index: int | None = None, timeout: float = TIMEOUT_SECONDS
    ) -> Node:
        """The one element with this label; several need a deliberate `index`."""
        matches: list[Node] = []

        def one(nodes: list[Node]) -> Node | None:
            matches[:] = [node for node in nodes if node.matches(label)]
            if index is None:
                return matches[0] if len(matches) == 1 else None
            return matches[index] if -len(matches) <= index < len(matches) else None

        try:
            found = self.wait_until(one, f"{label!r}", timeout)
        except AssertionError as exc:
            if index is None and len(matches) > 1:
                raise AssertionError(
                    f"{len(matches)} elements show {label!r}; pass index= to choose."
                ) from exc
            raise
        assert isinstance(found, Node)
        return found

    def wait_for_any(self, *labels: str, timeout: float = TIMEOUT_SECONDS) -> str:
        """The first of `labels` that is on the screen."""
        seen: list[str] = []

        def any_of(nodes: list[Node]) -> bool:
            seen[:] = [label for label in labels if any(node.matches(label) for node in nodes)]
            return bool(seen)

        self.wait_until(any_of, " or ".join(repr(label) for label in labels), timeout)
        return seen[0]

    def wait_for_gone(self, label: str, timeout: float = TIMEOUT_SECONDS) -> None:
        def gone(nodes: list[Node]) -> bool:
            # An unreadable screen says nothing about what is on it.
            return bool(nodes) and not any(node.matches(label) for node in nodes)

        self.wait_until(gone, f"{label!r} to disappear", timeout)

    # Input ----------------------------------------------------------------------

    def tap_node(self, node: Node) -> None:
        x, y = node.center
        self.adb.shell("input", "tap", str(x), str(y))

    def tap(
        self, label: str, *, index: int | None = None, timeout: float = TIMEOUT_SECONDS
    ) -> None:
        self.tap_node(self.wait_for(label, index=index, timeout=timeout))

    def tap_until(
        self,
        label: str,
        expected: str,
        *,
        index: int | None = None,
        attempts: int = 3,
        wait: float = 10.0,
    ) -> None:
        """Tap `label` until `expected` shows. A tap can be lost on a busy computer.

        A retry is reported as a warning, so a test never hides a flake it had to repeat.
        It taps again only while `label` is still there: otherwise the tap did land and
        the next screen is merely slow.
        """
        self.tap(label, index=index)
        for attempt in range(1, attempts + 1):
            try:
                self.wait_for_any(expected, timeout=wait)
            except AssertionError:
                if attempt == attempts:
                    raise
                nodes = self.screen()
                again = [node for node in nodes if node.matches(label)]
                if not again or any(node.matches(expected) for node in nodes):
                    continue
                warnings.warn(
                    f"Tapping {label!r} did not show {expected!r}; tapping again.", stacklevel=2
                )
                self.tap_node(again[index or 0])
            else:
                return

    def type_text(self, value: str) -> None:
        self.adb.shell("input", "text", input_text_argument(value))

    def back(self) -> None:
        self.adb.shell("input", "keyevent", "KEYCODE_BACK")

    def keyboard_shown(self) -> bool:
        # The whole dump is some 700 KB and adb has failed while sending it (exit 255),
        # so only the one line leaves the device.
        state = self.adb.output(
            "shell", "dumpsys input_method | grep -o 'mInputShown=[a-z]*'"
        ).split()
        if not state:
            raise EmulatorError("Android did not say whether the on-screen keyboard is up.")
        return "mInputShown=true" in state

    def hide_keyboard(self) -> None:
        """Back only while the keyboard is up; without it, Back would close the form."""
        if self.keyboard_shown():
            self.back()
            deadline = time.monotonic() + TIMEOUT_SECONDS
            while self.keyboard_shown():
                if time.monotonic() > deadline:
                    raise AssertionError("The on-screen keyboard did not close.")
                time.sleep(POLL_SECONDS)

    def swipe_up(self) -> None:
        self._swipe(3, 1)

    def swipe_down(self) -> None:
        self._swipe(1, 3)

    def _swipe(self, start: int, end: int) -> None:
        """Drag between two quarters of the screen's height."""
        width, height = self.size()
        x = str(width // 2)
        self.adb.shell(
            "input", "swipe", x, str(height * start // 4), x, str(height * end // 4), "400"
        )

    def size(self) -> tuple[int, int]:
        match = re.findall(r"(\d+)x(\d+)", self.adb.shell("wm", "size"))
        if not match:
            raise EmulatorError("Could not read the emulator's screen size.")
        # An override, when set, is listed last.
        return int(match[-1][0]), int(match[-1][1])

    def scroll_to(self, label: str, *, up: bool = False, swipes: int = 10) -> Node:
        """Swipe until `label` is on the screen, for long screens such as Settings.

        `up` looks back towards the top.
        """
        for _ in range(swipes):
            if found := [node for node in self.screen() if node.matches(label)]:
                return found[0]
            self.swipe_down() if up else self.swipe_up()
        return self.wait_for(label, index=0, timeout=5)

    # Forms ----------------------------------------------------------------------

    def scroll_to_field(self, identifier: str, *, up: bool = False, swipes: int = 6) -> None:
        """Scroll a long form until the field shows; `up` looks back towards its top."""
        for _ in range(swipes):
            if any(node.identifier == identifier for node in self.screen()):
                return
            self.swipe_down() if up else self.swipe_up()
        self.wait_for_field(identifier, timeout=5)

    def wait_for_field(self, identifier: str, *, timeout: float = TIMEOUT_SECONDS) -> Node:
        """The field with this identifier: Android is given no label for a text field.

        The app sets identifiers with `ft.Semantics(identifier=...)`.
        """

        def field(nodes: list[Node]) -> Node | None:
            return next((node for node in nodes if node.identifier == identifier), None)

        found = self.wait_until(field, f"the field {identifier!r}", timeout)
        assert isinstance(found, Node)
        return found

    def fill(self, identifier: str, value: str, *, replacing: str = "") -> None:
        """Type `value` into a field and close the on-screen keyboard.

        The field is empty, or holds `replacing`, which is deleted first.
        """
        input_text_argument(value)
        self.tap_node(self.wait_for_field(identifier))

        def focused(nodes: list[Node]) -> bool:
            fields = [node for node in nodes if node.identifier == identifier]
            return any(node.focused and node.inside(fields[0]) for node in nodes if fields)

        # Text typed before the field has the focus is lost or goes elsewhere.
        self.wait_until(focused, f"{identifier!r} to take the focus")
        if replacing:
            erase = ["KEYCODE_DEL"] * len(replacing)
            self.adb.shell("input", "keyevent", "KEYCODE_MOVE_END", *erase)
        self.type_text(value)
        self.wait_until(
            lambda nodes: any(node.text == value for node in nodes), f"{value!r} in {identifier!r}"
        )
        self.hide_keyboard()

    def choose(self, identifier: str, option: str) -> None:
        """Open the dropdown with this identifier and pick an entry by its label."""
        self.tap_node(self.wait_for_field(identifier))
        # The open menu is listed last, after anything else with the same words.
        self.tap(option, index=-1)

    def save(self) -> None:
        """Save the open editor and wait until it has closed."""
        self.tap(label("crud_save"))
        self.wait_for_gone(label("crud_save"))

    def cancel(self) -> None:
        self.tap(label("crud_cancel"))
        self.wait_for_gone(label("crud_cancel"))

    def wait_for_home(self) -> None:
        self.wait_for(label("add_transaction"), timeout=60)

    def restart(self) -> None:
        """Stop the app, start it again and wait for Home."""
        self.force_stop()
        self.start()
        self.wait_for_home()

    # Android's folder picker ----------------------------------------------------

    def pick_journal_folder(self) -> None:
        """Choose Documents/TextMoneyUI/Books in Android's picker and allow access.

        The picker opens at the storage root or in the folder used last; its labels
        are Android's own.
        """
        path = ["Documents", TEST_FOLDER, "Books"]
        self.wait_for_any("USE THIS FOLDER", timeout=60)
        # The journal file shows only inside the folder; otherwise start at the deepest
        # part of the path on the screen.
        step = self.wait_for_any(FILENAME, *reversed(path))
        while step != FILENAME:
            following = path[path.index(step) + 1] if step != path[-1] else FILENAME
            self.tap_until(step, following, index=-1)
            step = following
        self.tap_until("USE THIS FOLDER", "ALLOW")
        self.tap("ALLOW")

    # App ------------------------------------------------------------------------

    def start(self) -> None:
        resolved = self.adb.shell(
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
            self.package,
        )
        component = resolved.splitlines()[-1] if resolved else ""
        if not component.startswith(f"{self.package}/"):
            raise EmulatorError(f"{self.package} is not installed: {resolved!r}")
        self.adb.shell("am", "start", "-n", component)

    def force_stop(self) -> None:
        self.adb.shell("am", "force-stop", self.package)

    def reset(self) -> None:
        """A new install as far as the app knows, and an empty test folder."""
        self.adb.shell("pm", "clear", self.package)
        self.adb.shell("rm", "-rf", f"{DOCUMENTS}/{TEST_FOLDER}")

    # Files ----------------------------------------------------------------------

    def push_text(self, path: str, text: str) -> None:
        self.adb.shell("mkdir", "-p", path.rsplit("/", 1)[0])
        with tempfile.TemporaryDirectory(prefix="textmoney-android-") as scratch:
            source = Path(scratch) / "file"
            source.write_text(text, encoding="utf-8", newline="")
            self.adb.run("push", str(source), path)

    def list_files(self, directory: str) -> list[str]:
        """The files under `directory`, as paths relative to it."""
        found = self.adb.shell("find", directory, "-type", "f")
        return sorted(line.removeprefix(directory + "/") for line in found.splitlines())

    def read_bytes(self, path: str) -> bytes:
        result = self.adb.run("exec-out", f"cat {shlex.quote(path)}", check=False)
        if result.returncode:
            raise EmulatorError(f"Could not read {path} from {self.adb.serial}.")
        return result.stdout

    def read_text(self, path: str) -> str:
        return self.read_bytes(path).decode("utf-8")

    # Evidence -------------------------------------------------------------------

    def clear_log(self) -> None:
        self.adb.run("logcat", "-c", check=False)

    def save_evidence(self, directory: Path) -> list[str]:
        """Screenshot, screen contents, log and journal folder; returns what failed.

        Each part is saved on its own, so one that cannot be read does not lose the rest.
        """
        directory.mkdir(parents=True, exist_ok=True)

        def files() -> None:
            folder = f"{DOCUMENTS}/{TEST_FOLDER}"
            # A test may fail before it puts anything on the device.
            if self.adb.run("shell", f"test -d {folder}", check=False).returncode:
                return
            for name in self.list_files(folder):
                target = directory / "files" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.read_bytes(f"{folder}/{name}"))

        parts: list[tuple[str, Callable[[], object]]] = [
            (
                "screenshot",
                lambda: (directory / "screen.png").write_bytes(
                    self.adb.run("exec-out", "screencap -p").stdout
                ),
            ),
            ("screen contents", lambda: (directory / "screen.xml").write_text(self.dump())),
            (
                "log",
                lambda: (directory / "logcat.txt").write_bytes(
                    self.adb.run("logcat", "-d", "-v", "time").stdout
                ),
            ),
            ("journal folder", files),
        ]
        failed = []
        for name, save in parts:
            try:
                save()
            except (EmulatorError, OSError) as exc:
                failed.append(f"{name}: {exc}")
        return failed


@dataclass(frozen=True)
class Journal:
    """The journal folder on the emulator, as the app left it."""

    android: Android
    folder: str = JOURNAL_DIRECTORY

    def read_bytes(self, name: str = FILENAME) -> bytes:
        return self.android.read_bytes(f"{self.folder}/{name}")

    def text(self, name: str = FILENAME) -> str:
        return self.read_bytes(name).decode("utf-8")

    def wait_for(
        self,
        predicate: Callable[[str], bool],
        description: str,
        *,
        timeout: float = 15.0,
        name: str = FILENAME,
    ) -> str:
        """Saving is asynchronous: read the file until `predicate(text)`."""
        deadline = time.monotonic() + timeout
        while True:
            text = self.text(name)
            if predicate(text):
                return text
            if time.monotonic() > deadline:
                raise AssertionError(f"Timed out after {timeout:g} s waiting for {description}.")
            time.sleep(POLL_SECONDS)


def open_journal(android: Android, text: str, files: dict[str, str]) -> Journal:
    """Put a synthetic journal on the emulator and open it as a new user would."""
    journal = Journal(android)
    for name, content in {FILENAME: text, **files}.items():
        android.push_text(f"{journal.folder}/{name}", content)
    android.start()
    android.wait_for(label("setup_existing_records"), timeout=90)
    android.tap_until(label("setup_existing_records"), "USE THIS FOLDER", wait=30)
    android.pick_journal_folder()
    confirm = label("journal_first_title", name=FILENAME)
    choose = label("journal_choose_title")
    # A folder with several journal files at its top asks which one, with none preselected.
    if android.wait_for_any(choose, confirm, timeout=60) == choose:
        android.tap(FILENAME)
        android.tap_until(label("journal_open_action"), confirm, wait=30)
    # "Open" confirms a journal TextMoney has not saved before.
    android.tap_until(label("journal_open_action"), label("setup_open_records"), wait=30)
    android.tap_until(label("setup_open_records"), label("setup_next"))
    android.tap_until(label("setup_next"), label("setup_go_home"))
    android.tap(label("setup_go_home"))
    android.wait_for_home()
    return journal
