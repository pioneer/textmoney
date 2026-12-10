import pytest

from app.localization import translate


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_undo_dialog_buttons_do_not_read_alike(language: str) -> None:
    # "Cancel" closes the dialog, so confirming must not use the same word or stem.
    cancel = translate(language, "crud_cancel").casefold()
    confirm = translate(language, "notification_undo_confirm").casefold()
    assert confirm[:5] != cancel[:5]
