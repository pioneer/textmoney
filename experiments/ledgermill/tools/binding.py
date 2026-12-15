"""Import the experiment's binding from ``build/ledgermill/site`` when it has been built."""

import importlib
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[3]
SITE = ROOT / "build/ledgermill/site"


def import_binding(module: str = "textmoney_ledgermill") -> ModuleType | None:
    """The module, or ``None`` when ``uv run inv ledgermill-build`` has not been run."""
    if SITE.is_dir() and str(SITE) not in sys.path:
        sys.path.insert(0, str(SITE))
    try:
        return importlib.import_module(module)
    except ImportError:
        return None
