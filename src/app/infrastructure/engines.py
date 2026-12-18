"""Which engine reads a journal: the established parser, or the new one where the build has it."""

import importlib
import logging
from collections.abc import Callable
from datetime import date
from functools import cache
from typing import Literal, Protocol

from app.domain.ledger import Ledger
from app.infrastructure.beancount_journal import JournalCodec
from app.infrastructure.journal_rules import SourceIndex

logger = logging.getLogger(__name__)

NewEngineStatus = Literal["available", "missing", "broken"]


class JournalReader(Protocol):
    def parse(self, text: str) -> Ledger: ...

    def read(self, text: str) -> tuple[Ledger, SourceIndex]: ...


type ReaderFactory = Callable[[Callable[[], date]], JournalReader]


def codec_reader(today: Callable[[], date]) -> JournalReader:
    return JournalCodec(today=today)


@cache
def new_engine_status() -> NewEngineStatus:
    """Whether the new engine can be used here; a broken one is logged once."""
    try:
        importlib.import_module("textmoney_engine")
    except ModuleNotFoundError as exc:
        if exc.name == "textmoney_engine":
            return "missing"
        logger.exception("The new accounting engine could not start")
        return "broken"
    except Exception:
        logger.exception("The new accounting engine could not start")
        return "broken"
    return "available"


def reader_factory(new_engine: bool) -> ReaderFactory:
    if not new_engine:
        return codec_reader
    # Imported here only, so that the app starts in builds without the engine.
    from app.infrastructure.ledgermill_journal import LedgermillReader

    return lambda today: LedgermillReader(today=today)
