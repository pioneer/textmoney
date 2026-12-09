from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def private_icon_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Path:
    """Keep icon cache files written by native-page tests out of the user's cache."""
    directory = tmp_path_factory.mktemp("icon-cache")
    monkeypatch.setenv("FLET_APP_STORAGE_CACHE", str(directory))
    return directory
