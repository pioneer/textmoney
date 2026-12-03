"""Shared text normalization for notification content shown in the UI."""


def compact_notification_text(value: str | None) -> str:
    """Strip blank lines so notification previews render without paragraph gaps."""
    if value is None:
        return ""
    return "\n".join(line.strip() for line in value.splitlines() if line.strip())
