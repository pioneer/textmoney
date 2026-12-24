import json

import pytest

from app.domain.backups import backup_name, backup_time, is_backup_name
from app.domain.journals import (
    MAX_JOURNALS,
    JournalList,
    JournalRef,
    backup_prefix,
    conflict_copies,
    decode_journals,
    document_hash,
    encode_journals,
    journal_candidates,
    notification_label,
    only_journal,
    valid_journal_name,
)
from app.domain.recovery import RecoveryState, SaveRecord
from app.domain.storage import MAX_FOLDER_LABEL, folder_label


@pytest.mark.parametrize(
    "name",
    [
        "books.beancount",
        "books.bean",
        "BOOKS.BEANCOUNT",
        "Книги 2026.beancount",
        "a (1).bean",
        "books.bean.beancount",
        "x" * 170 + ".beancount",
    ],
)
def test_ordinary_names_of_both_extensions_can_be_opened(name: str) -> None:
    assert valid_journal_name(name)


@pytest.mark.parametrize(
    "name",
    [
        ".beancount",
        ".bean",
        "books",
        "books.txt",
        "books.beancount.bak",
        "../books.beancount",
        "a/books.beancount",
        "a\\books.beancount",
        "books\n.beancount",
        "books\u2028.beancount",
        "x" * 171 + ".beancount",
        "ж" * 86 + ".beancount",
    ],
)
def test_unusable_names_are_refused(name: str) -> None:
    assert not valid_journal_name(name)


def test_backup_prefixes_keep_the_old_names_and_stay_unique_in_a_folder() -> None:
    assert backup_prefix("textmoney.beancount") == "textmoney"
    assert backup_prefix("storage-test.beancount") == "storage-test"
    names = [
        "books.beancount",
        "books.bean",
        "books.bean.beancount",
        "books.beancount.beancount",
        "books.BEANCOUNT",
    ]
    prefixes = [backup_prefix(name) for name in names]
    assert prefixes == [
        "books",
        "books.bean",
        "books.bean.beancount",
        "books.beancount.beancount",
        "books.BEANCOUNT",
    ]
    for name, prefix in zip(names, prefixes, strict=True):
        generated = backup_name(prefix)
        assert is_backup_name(generated)
        assert [other for other in prefixes if backup_time(generated, other, pending=True)] == [
            prefix
        ], name


def test_candidates_leave_out_backups_diagnostics_and_other_files() -> None:
    backup = backup_name("books").replace("-pending.", "-committed.")
    names = ["trip.bean", "books.beancount", backup, "storage-test.beancount", "notes.txt"]
    assert journal_candidates(names) == ["books.beancount", "trip.bean"]


def test_conflict_copies_beside_one_journal_do_not_make_a_choice() -> None:
    names = [
        "books (conflicted copy 2026-01-01).beancount",
        "books (1).beancount",
        "books-2.beancount",
        "books.beancount",
    ]
    assert conflict_copies("books.beancount", names) == sorted(names[:3])
    assert only_journal(journal_candidates(names)) == "books.beancount"
    assert only_journal(["books.beancount", "trip.beancount"]) is None
    assert only_journal([]) is None
    # A lone file is opened even if its name looks like a copy.
    assert only_journal(["books-2.beancount"]) == "books-2.beancount"


def test_the_list_keeps_the_open_journal_first_and_is_limited() -> None:
    journals = JournalList()
    for number in range(MAX_JOURNALS + 2):
        journals = journals.opened(JournalRef("folder", f"{number}.beancount"))
    assert len(journals.journals) == MAX_JOURNALS
    assert journals.journals[0].filename == f"{MAX_JOURNALS + 1}.beancount"
    again = journals.opened(JournalRef("folder", "5.beancount", known=True))
    assert again.journals[0] == JournalRef("folder", "5.beancount", known=True)
    assert len(again.journals) == MAX_JOURNALS
    fewer = again.forgotten(JournalRef("folder", "5.beancount"))
    assert len(fewer.journals) == MAX_JOURNALS - 1


def test_a_reconnected_journal_keeps_its_identity_and_the_old_place_gets_another() -> None:
    old = JournalRef("content://old", "books.beancount", known=True)
    new = JournalRef("content://new", "books.beancount", known=True)
    third = JournalRef("content://third", "books.beancount")
    journals = JournalList((old,))
    original = document_hash(old.location, old.filename)
    moved = journals.reconnected(old, new)
    assert moved.journals == (new,)
    assert moved.identity(new) == original
    # Another journal put at the old place is not taken for the one that left.
    assert moved.identity(old) != original
    # A second move, and forgetting the entry, keep the identity.
    again = moved.reconnected(new, third).forgotten(third)
    assert again.identity(third) == original
    # Moving back to the first place finds the same identity.
    assert moved.reconnected(new, old).identity(old) == original


def test_the_list_round_trips_through_one_preference() -> None:
    old = JournalRef("content://old", "Книги.bean", folder="Books", known=True)
    journals = JournalList((old,)).reconnected(
        old, JournalRef("content://new", "Книги.bean", folder="Money", known=True)
    )
    assert decode_journals(encode_journals(journals)) == journals


@pytest.mark.parametrize(
    "value",
    [
        None,
        "not json",
        "[]",
        json.dumps({"version": 2, "journals": [], "moved": {}}),
        json.dumps({"version": 1, "journals": {}, "moved": {}}),
        json.dumps({"version": 1, "journals": [], "moved": {"a": "b"}}),
        json.dumps({"version": 1, "journals": ["x"], "moved": {}}),
        json.dumps(
            {
                "version": 1,
                "journals": [{"location": "f", "filename": "../x.beancount", "known": True}],
                "moved": {},
            }
        ),
    ],
)
def test_a_damaged_list_is_refused(value: object) -> None:
    with pytest.raises(ValueError):
        decode_journals(value)


def test_notifications_name_the_file_only_when_it_is_unusual() -> None:
    assert notification_label("Books", "textmoney.beancount") == "Books"
    assert notification_label(None, "textmoney.beancount") is None
    assert notification_label("Books", "trip.bean") == "Books/trip.bean"
    assert notification_label(None, "trip.bean") == "trip.bean"
    assert notification_label("b" * 119, "trip.bean") == "trip.bean"
    long = notification_label("Books", "t" * 140 + ".bean")
    assert long is not None and len(long) == MAX_FOLDER_LABEL
    assert folder_label(long) == long


def test_first_open_is_only_a_file_with_no_trace_of_saving() -> None:
    def state(**changes: object) -> RecoveryState:
        values: dict[str, object] = {
            "current": b"x",
            "marker": None,
            "pending": (),
            "record": None,
            "backup": None,
        }
        return RecoveryState(**(values | changes))  # type: ignore[arg-type]

    assert state().first_open and state().required
    record = SaveRecord("0" * 64, "0" * 64, None)
    assert not state(current=None).first_open
    assert not state(marker=b"{}", damaged=True).first_open
    assert not state(marker=b"{}", record=record).first_open
    assert not state(pending=(backup_name("textmoney"),)).first_open


def test_the_chosen_file_is_remembered_with_its_journal() -> None:
    ref = JournalRef("/books", "main.beancount")
    journals = JournalList().opened(ref).with_destination(ref, "2026/02.beancount")
    # Opening it again, by a reference that knows of no choice, keeps the choice.
    journals = journals.opened(ref)
    assert journals.journals[0].destination == "2026/02.beancount"
    assert decode_journals(encode_journals(journals)) == journals
    without = JournalList().opened(ref)
    assert "destination" not in encode_journals(without)
    assert decode_journals(encode_journals(without)) == without


def test_included_files_of_any_name_keep_their_own_backups() -> None:
    names = ["2026", "2026.beancount", "2026.bean", "2026.BEANCOUNT", "2026.txt"]
    assert len({backup_prefix(name) for name in names}) == len(names)
    assert backup_prefix("2026") == "2026.beancount"
    assert conflict_copies("2026", ["2026 1", "2026-1.beancount"]) == []
