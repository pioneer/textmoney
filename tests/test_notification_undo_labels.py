import pytest

from app.localization import LANGUAGES, translate


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_undo_dialog_buttons_do_not_read_alike(language: str) -> None:
    # "Cancel" closes the dialog, so confirming must not use the same word or stem.
    cancel = translate(language, "crud_cancel").casefold()
    confirm = translate(language, "notification_undo_confirm").casefold()
    assert confirm[:5] != cancel[:5]


@pytest.mark.parametrize("language", LANGUAGES)
def test_undo_import_body_names_no_journal(language: str) -> None:
    # The dialog must not fill in a journal, folder or install name.
    body = translate(language, "notification_undo_import_body")
    assert "{" not in body and "}" not in body


@pytest.mark.parametrize(
    ("language", "body"),
    [
        (
            "en",
            "Removes this transaction from the journal and returns the notification "
            "to Not processed.",
        ),
        (
            "uk",
            "Видаляє цю операцію з журналу й повертає сповіщення в «Необроблені».",
        ),
        (
            "ru",
            "Удаляет эту операцию из журнала и возвращает уведомление в «Необработанные».",
        ),
    ],
)
def test_undo_import_body_is_worded_without_a_name(language: str, body: str) -> None:
    assert translate(language, "notification_undo_import_body") == body
