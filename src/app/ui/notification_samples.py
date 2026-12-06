"""Shared naming for the example notification offered by rule drafting."""

from collections.abc import Mapping
from typing import Protocol

from app.localization import format_epoch_compact

_SNIPPET_LENGTH = 40


class SampleNotification(Protocol):
    @property
    def posted(self) -> int: ...

    @property
    def title(self) -> str | None: ...

    @property
    def body(self) -> str | None: ...


def sample_snippet(text: str) -> str:
    """One line that tells saved notifications apart in a dropdown."""
    line = " ".join(text.split())
    return line if len(line) <= _SNIPPET_LENGTH else f"{line[: _SNIPPET_LENGTH - 1].rstrip()}…"


def sample_option_text(item: SampleNotification, language: str) -> str:
    """The visible label for one saved notification."""
    return (
        f"{format_epoch_compact(item.posted, language)} · "
        f"{sample_snippet(item.body or item.title or '')}"
    )


def sample_origin(
    samples: Mapping[str, SampleNotification], title: str | None, body: str | None
) -> str | None:
    """The saved notification that the given example was taken from, if any."""
    return next(
        (
            key
            for key, item in samples.items()
            if (title or body)
            and (item.title or "") == (title or "")
            and (item.body or "") == (body or "")
        ),
        None,
    )


def sample_source_key(choice: str, origin: str | None) -> str:
    """The helper text key that says where the example notification came from."""
    if not choice:
        return "notification_rule_source_own"
    if choice == origin:
        return "notification_rule_source_origin"
    return "notification_rule_source_saved"
