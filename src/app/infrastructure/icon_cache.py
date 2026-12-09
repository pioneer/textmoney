"""Content-addressed copies of entity icons that the Flutter client reads by path.

Sending an icon's bytes with every row made each screen switch re-send and re-decode
every picture. A file path is sent instead; Flutter caches the decoded image per path.
"""

import hashlib
import os
import re
import sys
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path

VERSION_DIRECTORY = "entity-icons-v1"
_NAME = re.compile(r"[0-9a-f]{64}\.(?:png|svg)")
_TEMPORARY_PREFIX = ".partial-"


class IconCacheError(Exception):
    """The icon cache directory could not be read or written."""


def default_cache_root(
    environ: Mapping[str, str] | None = None, platform: str | None = None
) -> Path:
    """The app's private cache directory.

    Packaged Flet apps, including Android, export it as `FLET_APP_STORAGE_CACHE`.
    Development runs fall back to the platform's per-user cache directory.
    """
    values = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if values.get("FLET_APP_STORAGE_CACHE"):
        return Path(values["FLET_APP_STORAGE_CACHE"])
    home = Path(values.get("HOME", Path.home()))
    if platform == "win32":
        return Path(values.get("LOCALAPPDATA", home / "AppData" / "Local")) / "textmoney"
    if platform == "darwin":
        return home / "Library" / "Caches" / "textmoney"
    return Path(values.get("XDG_CACHE_HOME") or home / ".cache") / "textmoney"


def _extension(data: bytes) -> str:
    # Matches the SVG detection in app.icons.normalize_image.
    return ".svg" if data.lstrip().startswith((b"<svg", b"<?xml")) else ".png"


class IconFileCache:
    def __init__(self, root: Path) -> None:
        self.directory = root / VERSION_DIRECTORY

    def path_for(self, data: bytes) -> str:
        """Absolute path of a file holding exactly these bytes, written once."""
        path = self.directory / (hashlib.sha256(data).hexdigest() + _extension(data))
        try:
            if path.is_file():
                return str(path)
            self.directory.mkdir(parents=True, exist_ok=True)
            handle, temporary = tempfile.mkstemp(prefix=_TEMPORARY_PREFIX, dir=self.directory)
            try:
                with os.fdopen(handle, "wb") as file:
                    file.write(data)
                os.replace(temporary, path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise IconCacheError("icon_cache_write") from exc
        return str(path)

    def prune(self, keep: Iterable[str]) -> None:
        """Remove this cache's own files that no current icon uses."""
        kept = {Path(path).name for path in keep}
        try:
            if not self.directory.is_dir():
                return
            for path in self.directory.iterdir():
                ours = _NAME.fullmatch(path.name) or path.name.startswith(_TEMPORARY_PREFIX)
                if ours and path.name not in kept and path.is_file():
                    path.unlink()
        except OSError as exc:
            raise IconCacheError("icon_cache_prune") from exc
