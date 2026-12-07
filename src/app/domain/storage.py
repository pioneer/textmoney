import hashlib
import unicodedata

MAX_FOLDER_LABEL = 120


class ConflictError(Exception):
    """The current file no longer matches the last explicit read."""


def digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def folder_label(value: object) -> str | None:
    """A data folder's display name, or None if it cannot be shown as one line."""
    if not isinstance(value, str):
        return None
    label = value.strip()
    if not 0 < len(label) <= MAX_FOLDER_LABEL:
        return None
    if any(unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in label):
        return None
    return label
