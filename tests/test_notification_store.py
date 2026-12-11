import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

import app.infrastructure.notification_store as notification_store
from app.domain.notification_rules import Pattern, Rule, TransactionMapping, Value
from app.infrastructure.notification_rule_codec import RuleCodecError, decode_rule, encode_rule
from app.infrastructure.notification_store import (
    DAY,
    CapturedData,
    Evaluation,
    IncomingNotification,
    NotificationCapacityError,
    NotificationJournalMismatch,
    NotificationStore,
    NotificationStoreError,
    QueueItem,
)

NOW = 200 * DAY
JOURNAL = "a" * 64
OTHER = "b" * 64


@pytest.fixture
def store(tmp_path: Path):
    database = NotificationStore(tmp_path / "notifications.sqlite")
    try:
        yield database
    finally:
        database.close()


def incoming(
    key: str = "key",
    *,
    app: str = "bank.app",
    posted: int = NOW - 1,
    version: str = "v1",
    body: str = "Paid 5 EUR",
) -> IncomingNotification:
    return IncomingNotification(app, key, posted, version, "Bank", body)


def pending(_: IncomingNotification) -> Evaluation:
    return Evaluation("pending", "Purchases", {"amount": "5", "currency": "EUR"})


def bind(store: NotificationStore, item_id: int, journal_id: str = JOURNAL) -> None:
    """Leave a draft as a refused save does: pending and bound to that journal."""
    store.begin_import(item_id, journal_id=journal_id)
    store.finish_import(item_id, saved=False)


def intake(store: NotificationStore, item: IncomingNotification, *, now: int = NOW) -> str:
    return store.intake(item, now=now, source="manual", evaluate=pending)


def test_off_and_unselected_apps_are_not_evaluated_or_retained(store: NotificationStore) -> None:
    calls: list[IncomingNotification] = []

    def evaluate(item: IncomingNotification) -> Evaluation:
        calls.append(item)
        return pending(item)

    item = incoming()
    store.set_mode("manual")
    assert store.intake(item, now=NOW, source="manual", evaluate=evaluate) == "unselected"
    store.set_app_selected(item.app_id, True)
    assert store.intake(item, now=NOW, source="background", evaluate=evaluate) == "off"
    store.set_mode("off")
    assert store.intake(item, now=NOW, source="manual", evaluate=evaluate) == "off"
    assert calls == []
    assert store.items(("pending", "ignored", "unmatched")) == ()


def test_selected_app_limit_matches_native_bridge(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notification_store, "MAX_SELECTED_APPS", 2)
    store.set_app_selected("one.app", True)
    store.set_app_selected("two.app", True)
    store.set_app_selected("one.app", True)
    with pytest.raises(NotificationStoreError, match="capacity"):
        store.set_app_selected("three.app", True)
    assert store.selected_apps() == ("one.app", "two.app")
    store.set_app_selected("one.app", False)
    store.set_app_selected("three.app", True)
    assert store.selected_apps() == ("three.app", "two.app")


def test_last_check_migrates_existing_store_and_rejects_stale_settings(tmp_path: Path) -> None:
    path = tmp_path / "notifications.sqlite"
    with sqlite3.connect(path) as database:
        database.execute(
            "CREATE TABLE notification_settings (id INTEGER PRIMARY KEY, mode TEXT NOT NULL, "
            "last_prune INTEGER NOT NULL, expired_count INTEGER NOT NULL DEFAULT 0)"
        )
        database.execute("INSERT INTO notification_settings VALUES (1, 'manual', 0, 0)")
    store = NotificationStore(path)
    try:
        assert store.last_checked() is None
        store.set_app_selected("bank.app", True)
        store.record_check(100, ("bank.app",))
        store.set_app_selected("bank.app", False)
        with pytest.raises(NotificationStoreError, match="settings changed"):
            store.record_check(101, ("bank.app",))
        assert store.last_checked() == 100
    finally:
        store.close()
    reopened = NotificationStore(path)
    try:
        assert reopened.last_checked() == 100
    finally:
        reopened.close()


def test_delete_rule_rejects_stale_review(store: NotificationStore) -> None:
    store.set_app_selected("bank.app", True)
    rule = Rule("Declined", "bank.app", "ignore", body=Pattern("Declined"))
    store.save_rule("first", rule)
    revision = store.rule_revision("bank.app")
    store.save_rule("second", rule)
    with pytest.raises(NotificationStoreError, match="changed"):
        store.delete_rule("first", expected_revision=revision)
    assert [entry.id for entry in store.rules("bank.app")] == ["first", "second"]
    store.delete_rule("first", expected_revision=store.rule_revision("bank.app"))
    assert [entry.id for entry in store.rules("bank.app")] == ["second"]


def test_skip_requires_the_reviewed_notification_snapshot(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    intake(store, incoming())
    item = store.items(("pending",))[0]
    intake(store, incoming(version="v2", body="Paid 6 EUR"))
    with pytest.raises(NotificationStoreError, match="changed"):
        store.skip(item.id, snapshot=item.review_snapshot)
    current = store.items(("pending",))[0]
    store.skip(current.id, snapshot=current.review_snapshot)
    assert len(store.items(("skipped",))) == 1


def test_recent_batch_respects_capacity_expiry_and_never_partially_applies(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for key in ("first", "second"):
        store.intake(
            incoming(key),
            now=NOW,
            source="manual",
            evaluate=lambda _: Evaluation("unmatched"),
        )
    samples = store.items(("unmatched",))
    batch = tuple((item.id, item.snapshot, pending(incoming(item.key))) for item in samples)
    monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
    with pytest.raises(NotificationStoreError, match="capacity"):
        store.apply_recent_evaluations(batch, now=NOW)
    assert store.count(("unmatched",)) == 2
    assert store.count(("pending",)) == 0
    with pytest.raises(NotificationStoreError, match="expired"):
        store.apply_recent_evaluations(batch, now=NOW + 7 * DAY)
    assert store.count(("unmatched",)) == 2


def test_notification_pages_are_bounded_and_newest_first(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for index in range(3):
        intake(store, incoming(key=str(index)), now=NOW + index)
    assert store.count(("pending",)) == 3
    assert [item.key for item in store.items(("pending",), limit=2, newest_first=True)] == [
        "2",
        "1",
    ]
    assert [
        item.key for item in store.items(("pending",), limit=2, offset=2, newest_first=True)
    ] == ["0"]
    with pytest.raises(NotificationStoreError, match="page"):
        store.items(("pending",), limit=0)


def recover(
    store: NotificationStore,
    item: IncomingNotification,
    *,
    confirm: bool = True,
    now: int = NOW + 1,
    evaluate=pending,
) -> int:
    return store.recover_old(item, now=now, confirm_possible_duplicate=confirm, evaluate=evaluate)


def test_old_history_recovery_requires_explicit_duplicate_review(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.reset_history(NOW)
    item = incoming(posted=NOW - 10)
    assert intake(store, item, now=NOW + 1) == "too_old"
    with pytest.raises(NotificationStoreError, match="possible duplicate"):
        recover(store, item, confirm=False)
    item_id = recover(store, item)
    (recovered,) = store.items(("pending",))
    assert recovered.id == item_id and recovered.body == item.body
    assert recovered.origin == "recovered" and recovered.previous_id is None
    assert recovered.rule_name == "Purchases" and not recovered.stale_rule
    with pytest.raises(NotificationStoreError, match="retained"):
        recover(store, item)


def test_recovery_of_a_seen_key_stays_a_possible_duplicate(store: NotificationStore) -> None:
    selected(store)
    store.reset_history(NOW)
    first = recover(store, incoming(posted=NOW - 20))
    evaluated: list[IncomingNotification] = []

    def evaluate(item: IncomingNotification) -> Evaluation:
        evaluated.append(item)
        return pending(item)

    item = incoming(posted=NOW - 10)
    item_id = recover(store, item, evaluate=evaluate)

    (recovered,) = store.items(("uncertain",))
    assert recovered.id == item_id and recovered.draft is None and evaluated == []
    assert recovered.origin == "recovered" and recovered.previous_id == first
    assert recovered.previous_status == "pending" and recovered.previous_posted == NOW - 20
    with pytest.raises(NotificationStoreError, match="possible duplicate"):
        store.apply_evaluation(recovered.id, recovered.snapshot, pending(item))
    store.apply_evaluation(
        recovered.id, recovered.snapshot, pending(item), confirm_possible_duplicate=True
    )
    assert len(store.items(("pending",))) == 2


def test_old_recovery_candidates_are_visible_selected_and_not_already_retained(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.reset_history(NOW)
    retained = incoming(key="retained", posted=NOW - 20)
    recover(store, retained)
    old = incoming(key="old", posted=NOW - 10)
    new = incoming(key="new", posted=NOW + 1)
    other = incoming(key="other", app="other.app", posted=NOW - 10)
    empty = replace(old, key="empty", title=None, body=None)
    blank = replace(old, key="blank", title=" ", body="")
    candidates = (old, retained, old, new, other, empty, blank)
    assert store.old_recovery_candidates(candidates, now=NOW + 1) == (old,)
    assert len(store.items(("pending",))) == 1
    recover(store, old)
    assert store.old_recovery_candidates((old,), now=NOW + 1) == ()
    store.set_mode("off")
    with pytest.raises(NotificationStoreError, match="Enable"):
        store.old_recovery_candidates((old,), now=NOW + 1)


def test_recovery_refuses_a_linked_repost_and_exhausted_capacity(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected(store)
    first, again = incoming(posted=NOW - 20), incoming(posted=NOW - 10)
    intake(store, first)
    assert intake(store, again) == "reposted"
    # Another notification's forgotten record can leave a linked one behind the cutoff.
    store._db.execute("UPDATE notification_apps SET cutoff = ?", (NOW,))

    assert store.old_recovery_candidates((again,), now=NOW + 1) == ()
    with pytest.raises(NotificationStoreError, match="retained"):
        recover(store, again)

    monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
    with pytest.raises(NotificationCapacityError):
        recover(store, incoming("other", posted=NOW - 10))
    assert store.count(("pending",)) == 1


def test_duplicate_checks_precede_evaluation_and_distinct_occurrences_are_kept(
    store: NotificationStore,
) -> None:
    store.set_mode("background")
    store.set_app_selected("bank.app", True)
    calls = 0

    def evaluate(item: IncomingNotification) -> Evaluation:
        nonlocal calls
        calls += 1
        return pending(item)

    first = incoming()
    assert store.intake(first, now=NOW, source="background", evaluate=evaluate) == "recorded"
    assert store.intake(first, now=NOW, source="manual", evaluate=evaluate) == "duplicate"
    second = incoming("another-key", posted=NOW)
    assert store.intake(second, now=NOW, source="background", evaluate=evaluate) == "recorded"
    assert calls == 2
    assert len(store.items(("pending",))) == 2


def test_reused_key_with_new_post_time_is_a_linked_new_occurrence(
    store: NotificationStore,
) -> None:
    selected(store)
    assert intake(store, incoming()) == "recorded"
    assert intake(store, incoming(posted=NOW, version="v2")) == "recorded"
    first, second = store.items(("pending",))
    assert not first.changed and not second.changed
    assert first.origin is None and first.previous_id is None
    assert second.origin == "reposted" and second.previous_id == first.id
    assert second.previous_status == "pending" and second.previous_posted == NOW - 1
    assert not second.previous_same_text


def test_separate_occurrences_within_a_second_are_linked_and_stay_importable(
    store: NotificationStore,
) -> None:
    selected(store)
    first = replace(incoming(posted=NOW), posted_millis=NOW * 1000)
    second = replace(first, posted_millis=NOW * 1000 + 1)
    assert intake(store, first) == "recorded"
    assert intake(store, second) == "reposted"
    (item,) = store.items(("pending", "uncertain"))
    assert item.repost_count == 1 and item.last_repost_millis == NOW * 1000 + 1

    new_id = split(store, item)

    assert [entry.posted_millis for entry in store.items(("pending",))] == [
        NOW * 1000,
        NOW * 1000 + 1,
    ]
    assert intake(store, first) == "duplicate"
    assert intake(store, second) == "duplicate"
    assert new_id != item.id


def test_uncertain_update_refreshes_sample_without_reviving_cleared_content(
    store: NotificationStore,
) -> None:
    selected(store)
    assert intake(store, incoming()) == "recorded"
    store.skip(store.items(("pending",))[0].id)
    second = incoming(posted=NOW)
    assert intake(store, second) == "uncertain"
    original = store.items(("uncertain",))[0]
    changed = replace(second, version="v3", body="Paid 7 EUR")
    assert intake(store, changed) == "changed"
    refreshed = store.items(("uncertain",))[0]
    assert refreshed.body == "Paid 7 EUR"
    with pytest.raises(NotificationStoreError, match="changed"):
        store.apply_evaluation(
            original.id, original.snapshot, pending(second), confirm_possible_duplicate=True
        )
    store.clear_captured()
    assert intake(store, replace(changed, version="v4"), now=NOW) == "changed"
    assert store.items(("uncertain",)) == ()
    cleared = next(item for item in store.items(("cleared",)) if item.id == refreshed.id)
    assert cleared.title is None and cleared.body is None


def test_updates_preserve_editing_and_do_not_reopen_imported_items(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item = store.items(("pending",))[0]
    bind(store, item.id)
    store.set_editing(item.id, True)
    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "changed"
    retained = store.items(("pending",))[0]
    assert retained.body == "Paid 5 EUR" and retained.changed
    store.set_editing(item.id, False)

    def pending_bound(item: IncomingNotification) -> Evaluation:
        return Evaluation("pending", "Purchases", pending(item).draft, JOURNAL)

    assert (
        store.intake(
            incoming(version="v2", body="Paid 6 EUR"),
            now=NOW,
            source="manual",
            evaluate=pending_bound,
        )
        == "updated"
    )
    assert store.items(("pending",))[0].body == "Paid 6 EUR"
    store.begin_import(item.id, journal_id=JOURNAL)
    store.finish_import(item.id, saved=True)
    assert intake(store, incoming(version="v3", body="Paid 7 EUR")) == "changed"
    imported = store.items(("imported",))[0]
    assert imported.changed and imported.body is None and imported.draft is None


def test_uncertain_saves_survive_restart_and_require_resolution(tmp_path: Path) -> None:
    path = tmp_path / "notifications.sqlite"
    store = NotificationStore(path)
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item_id = store.items(("pending",))[0].id
    store.begin_import(item_id, journal_id=JOURNAL)
    store.close()
    store = NotificationStore(path)
    try:
        assert store.items(("saving",))[0].id == item_id
        with pytest.raises(NotificationStoreError):
            store.begin_import(item_id, journal_id=JOURNAL)
        with pytest.raises(NotificationStoreError):
            store.reset_history(NOW)
        store.finish_import(item_id, saved=False)
        assert store.items(("pending",))[0].id == item_id
        store.begin_import(item_id, journal_id=JOURNAL)
        store.finish_import(item_id, saved=True)
        assert store.items(("imported",))[0].draft is None
    finally:
        store.close()


def _recorded(store: NotificationStore) -> int:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    return store.items(("pending",))[0].id


def test_pending_draft_cannot_be_silently_retargeted(store: NotificationStore) -> None:
    item_id = _recorded(store)
    bind(store, item_id)
    with pytest.raises(NotificationJournalMismatch):
        store.begin_import(item_id, journal_id=OTHER)
    assert intake(store, incoming(version="v2", body="Paid 7 EUR")) == "changed"
    item = store.items(("pending",))[0]
    assert item.body == "Paid 5 EUR"
    assert item.journal_id == JOURNAL


def test_saving_binds_an_unassigned_draft_and_a_refused_save_keeps_it_bound(
    store: NotificationStore,
) -> None:
    item_id = _recorded(store)
    item = store.items(("pending",))[0]
    review = store.begin_review(item_id, item.review_snapshot, journal_id=JOURNAL)
    assert review.journal_id is None
    store.begin_import(item_id, journal_id=JOURNAL, snapshot=review.review_snapshot)
    saving = store.items(("saving",))[0]
    assert saving.journal_id == JOURNAL
    with pytest.raises(NotificationJournalMismatch):
        store.finish_import(item_id, saved=False, journal_id=OTHER)
    store.finish_import(item_id, saved=False)
    assert store.items(("pending",))[0].journal_id == JOURNAL
    # Binding is the one change an open review may carry into its retry.
    assert store.bound_review(item_id, review.review_snapshot) is None
    store.set_editing(item_id, True)
    bound = store.bound_review(item_id, review.review_snapshot)
    assert bound is not None and bound.journal_id == JOURNAL
    assert intake(store, incoming(version="v2", body="Paid 7 EUR")) == "changed"
    assert store.bound_review(item_id, review.review_snapshot) is None


def test_retargeting_moves_only_an_unchanged_suggestion_and_keeps_its_draft(
    store: NotificationStore,
) -> None:
    item_id = _recorded(store)
    bind(store, item_id)
    before = store.items(("pending",))[0]
    refused = (
        (before.review_snapshot, OTHER, JOURNAL),
        ("0" * 64, JOURNAL, OTHER),
        (before.review_snapshot, "bad", OTHER),
        (before.review_snapshot, JOURNAL, "bad"),
    )
    for snapshot, from_id, to_id in refused:
        with pytest.raises(NotificationStoreError):
            store.retarget_journal(item_id, snapshot, from_id=from_id, to_id=to_id)
    assert store.items(("pending",))[0] == before

    store.retarget_journal(item_id, before.review_snapshot, from_id=JOURNAL, to_id=OTHER)

    after = store.items(("pending",))[0]
    assert after.journal_id == OTHER
    assert (after.draft, after.rule_name, after.changed, after.stale_rule) == (
        before.draft,
        before.rule_name,
        before.changed,
        before.stale_rule,
    )
    store.begin_import(item_id, journal_id=OTHER)
    saving = store.items(("saving",))[0]
    with pytest.raises(NotificationStoreError):
        store.retarget_journal(item_id, saving.review_snapshot, from_id=OTHER, to_id=JOURNAL)
    assert store.items(("saving",))[0].journal_id == OTHER


def test_journal_names_are_validated_updated_and_joined_to_items(
    store: NotificationStore,
) -> None:
    item_id = _recorded(store)
    assert store.items(("pending",))[0].journal_label is None
    store.remember_journal(JOURNAL, "  Household  ", now=NOW)
    # An unassigned draft has no journal to name, and neither does an unknown one.
    assert store.items(("pending",))[0].journal_label is None
    bind(store, item_id)
    item = store.items(("pending",))[0]
    assert item.journal_label == "Household"

    store.remember_journal(JOURNAL, "Renamed", now=NOW + 1)
    renamed = store.items(("pending",))[0]
    assert renamed.journal_label == "Renamed"
    # A renamed folder must not invalidate an open review.
    assert (renamed.snapshot, renamed.review_snapshot) == (item.snapshot, item.review_snapshot)
    store.retarget_journal(item_id, renamed.review_snapshot, from_id=JOURNAL, to_id=OTHER)
    assert store.items(("pending",))[0].journal_label is None

    for label in ("", "   ", "x" * 121, "two\nlines", "bell\a"):
        with pytest.raises(NotificationStoreError):
            store.remember_journal(JOURNAL, label, now=NOW)
    with pytest.raises(NotificationStoreError):
        store.remember_journal("bad", "Household", now=NOW)


def _journal_names(store: NotificationStore) -> set[str]:
    return {row[0] for row in store._db.execute("SELECT label FROM notification_journals")}


def test_pruning_keeps_names_in_use_drops_stale_ones_and_stays_bounded(
    store: NotificationStore,
) -> None:
    bind(store, _recorded(store))
    old = NOW - notification_store.PENDING_AGE
    store.remember_journal(JOURNAL, "In use", now=old)
    store.remember_journal(OTHER, "Unused", now=old)
    store.remember_journal("c" * 64, "Recent", now=old + 1)
    store.prune(NOW)
    assert _journal_names(store) == {"In use", "Recent"}

    for number in range(notification_store.MAX_JOURNALS + 5):
        store.remember_journal(f"{number:064x}", f"Folder {number}", now=NOW + number)
    store.prune(NOW + 100)
    names = _journal_names(store)
    assert len(names) == notification_store.MAX_JOURNALS
    assert "Folder 24" in names and "Folder 0" not in names


def test_opening_an_older_store_adds_journal_names_and_keeps_its_rows(tmp_path: Path) -> None:
    path = tmp_path / "notifications.sqlite"
    store = NotificationStore(path)
    _recorded(store)
    store.close()
    with sqlite3.connect(path) as database:
        database.execute("DROP TABLE notification_journals")
    database.close()
    store = NotificationStore(path)
    try:
        item = store.items(("pending",))[0]
        assert item.body == "Paid 5 EUR" and item.journal_label is None
        store.remember_journal(JOURNAL, "Household", now=NOW)
    finally:
        store.close()


def test_begin_import_rejects_a_changed_review_snapshot(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item = store.items(("pending",))[0]
    bind(store, item.id)
    store.set_editing(item.id, True)
    item = store.items(("pending",))[0]
    assert intake(store, incoming(version="v2", body="Paid 7 EUR")) == "changed"
    with pytest.raises(NotificationStoreError, match="changed"):
        store.begin_import(item.id, journal_id=JOURNAL, snapshot=item.review_snapshot)
    assert store.items(("pending",))[0].changed


def test_begin_review_protects_only_the_presented_candidate_without_binding_it(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item = store.items(("pending",))[0]
    assert intake(store, incoming(version="v2", body="Paid 7 EUR")) == "updated"
    with pytest.raises(NotificationStoreError, match="changed"):
        store.begin_review(item.id, item.review_snapshot, journal_id=JOURNAL)
    current = store.items(("pending",))[0]
    reviewed = store.begin_review(current.id, current.review_snapshot, journal_id=JOURNAL)
    # Cancelling leaves it free for whichever journal the user saves it to.
    assert reviewed.journal_id is None
    assert store.begin_review(reviewed.id, reviewed.review_snapshot, journal_id=OTHER)
    bind(store, reviewed.id)
    store.set_editing(reviewed.id, True)
    bound = store.items(("pending",))[0]
    with pytest.raises(NotificationJournalMismatch):
        store.begin_review(bound.id, bound.review_snapshot, journal_id=OTHER)
    assert intake(store, incoming(version="v3", body="Paid 9 EUR")) == "changed"
    assert store.items(("pending",))[0].body == "Paid 7 EUR"


def test_rule_edit_does_not_invalidate_a_pending_transaction_review(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item = store.items(("pending",))[0]
    assert not item.stale_rule
    bound = store.begin_review(item.id, item.review_snapshot, journal_id=JOURNAL)
    store.save_rule(
        "new-rule", Rule("New rule", "bank.app", "ignore", body=Pattern.parse("{message}"))
    )
    refreshed = store.items(("pending",))[0]
    assert refreshed.stale_rule
    assert refreshed.review_snapshot == bound.review_snapshot
    store.begin_import(bound.id, journal_id=JOURNAL, snapshot=bound.review_snapshot)
    assert len(store.items(("saving",))) == 1


def test_stale_suggestions_take_the_current_rules_result(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for key in ("fresh", "editing", "held", "elsewhere", "stopped"):
        assert intake(store, incoming(key)) == "recorded"
    by_key = {item.key: item for item in store.items(("pending",))}
    # Opening a suggestion marks it for good, so the mark alone must not hold it back.
    store.set_editing(by_key["editing"].id, True)
    bind(store, by_key["elsewhere"].id, OTHER)
    store.save_rule("new", Rule("New", "bank.app", "suggest", body=Pattern.parse("{message}")))

    def evaluate(app_id: str, title: str | None, body: str | None) -> Evaluation:
        assert (app_id, title, body) == ("bank.app", "Bank", "Paid 5 EUR")
        return Evaluation("pending", "New", {"amount": "6", "currency": "EUR"}, journal_id=JOURNAL)

    held = frozenset({by_key["held"].id})
    assert store.refresh_stale_suggestions(evaluate, journal_id=JOURNAL, skip_ids=held) == 3
    refreshed = {item.key: item for item in store.items(("pending",))}
    for key in ("fresh", "editing", "stopped"):
        assert refreshed[key].rule_name == "New" and not refreshed[key].stale_rule
        assert refreshed[key].draft == {"amount": "6", "currency": "EUR"}
        assert refreshed[key].journal_id == JOURNAL
    for key in ("held", "elsewhere"):
        assert refreshed[key].rule_name == "Purchases" and refreshed[key].stale_rule

    # Once the held suggestion is free it follows; a rule that no longer suggests changes nothing.
    assert store.refresh_stale_suggestions(evaluate, journal_id=JOURNAL) == 1
    store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern.parse("{message}")))
    ignoring = Evaluation("ignored", "New")
    assert store.refresh_stale_suggestions(lambda *_: ignoring, journal_id=JOURNAL) == 0
    assert all(item.stale_rule for item in store.items(("pending",)))


def test_legacy_pending_rule_revision_is_unknown_until_re_evaluated(tmp_path: Path) -> None:
    path = tmp_path / "notifications.sqlite"
    store = NotificationStore(path)
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    intake(store, incoming())
    store.close()
    with sqlite3.connect(path) as database:
        database.execute("ALTER TABLE notification_items DROP COLUMN rule_revision")
    store = NotificationStore(path)
    try:
        item = store.items(("pending",))[0]
        assert item.stale_rule
        store.apply_evaluation(item.id, item.snapshot, pending(incoming()))
        assert not store.items(("pending",))[0].stale_rule
    finally:
        store.close()


def test_stale_rule_tracks_edits_deletion_and_explicit_re_evaluation(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.set_app_selected("other.app", True)
    rule = Rule("Purchases", "bank.app", "ignore", body=Pattern("Paid"))
    store.save_rule("bank-rule", rule)
    intake(store, incoming())
    item = store.items(("pending",))[0]
    assert not item.stale_rule

    store.save_rule("other-rule", Rule("Other", "other.app", "ignore", body=Pattern("Paid")))
    assert not store.items(("pending",))[0].stale_rule
    store.save_rule("bank-rule", replace(rule, name="Changed"))
    changed = store.items(("pending",))[0]
    assert changed.stale_rule
    assert changed.draft == item.draft
    assert changed.review_snapshot == item.review_snapshot

    store.apply_evaluation(changed.id, changed.snapshot, pending(incoming()))
    assert not store.items(("pending",))[0].stale_rule
    store.delete_rule("bank-rule")
    deleted = store.items(("pending",))[0]
    assert deleted.stale_rule
    assert deleted.draft == item.draft


def test_retention_and_cutoff_prevent_replay_after_history_is_pruned(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    item = incoming(posted=NOW - 5)
    assert intake(store, item) == "recorded"
    store.prune(NOW + 30 * DAY)
    assert store.expired_count() == 1
    assert store.items(("expired",))[0].body is None
    store.prune(NOW + 90 * DAY)
    assert store.items(("expired",)) == ()
    assert intake(store, item, now=NOW + 90 * DAY) == "too_old"
    store.acknowledge_expired(1)
    assert store.expired_count() == 0


def test_acknowledging_expired_requires_the_count_shown(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    intake(store, incoming("first"))
    store.prune(NOW + 30 * DAY)
    intake(store, incoming("second", posted=NOW + 30 * DAY), now=NOW + 30 * DAY)
    store.prune(NOW + 60 * DAY)
    with pytest.raises(NotificationStoreError, match="changed"):
        store.acknowledge_expired(1)
    assert store.expired_count() == 2
    store.acknowledge_expired(2)
    assert store.expired_count() == 0


def test_count_caps_do_not_evict_pending_and_advance_cutoff_for_records(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
    monkeypatch.setattr(notification_store, "MAX_RECORDS", 2)
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    first = incoming("1", posted=NOW - 4)
    assert intake(store, first) == "recorded"
    assert intake(store, incoming("2", posted=NOW - 3)) == "capacity"
    store.skip(store.items(("pending",))[0].id)
    assert intake(store, incoming("2", posted=NOW - 3)) == "recorded"
    store.skip(store.items(("pending",))[0].id)
    assert intake(store, incoming("3", posted=NOW - 2)) == "recorded"
    assert len(store.items(("pending", "skipped"))) == 2
    assert intake(store, first) == "too_old"


def test_samples_expire_and_deselect_drops_raw_samples(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    result = store.intake(
        incoming(), now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched")
    )
    assert result == "recorded"
    store.set_app_selected("bank.app", False)
    sample = store.items(("cleared",))[0]
    assert sample.title is None and sample.body is None
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "duplicate"


def unmatched(_: IncomingNotification) -> Evaluation:
    return Evaluation("unmatched")


@pytest.mark.parametrize(("title", "body"), [(None, None), ("", ""), ("  ", "\n")])
def test_notifications_without_text_are_never_recorded(
    store: NotificationStore, title: str | None, body: str | None
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    evaluated: list[IncomingNotification] = []

    def evaluate(item: IncomingNotification) -> Evaluation:
        evaluated.append(item)
        return Evaluation("unmatched")

    # Android re-creates a bundle summary under one key with a new post time.
    for posted in (NOW - 3, NOW - 2, NOW - 1):
        item = replace(incoming(posted=posted), title=title, body=body)
        assert store.intake(item, now=NOW, source="manual", evaluate=evaluate) == "empty"

    assert evaluated == []
    assert store.items(("pending", "unmatched", "ignored", "uncertain", "cleared")) == ()


@pytest.mark.parametrize(("title", "body"), [("Bank", None), (None, "Paid 5 EUR")])
def test_notifications_with_only_a_title_or_a_body_are_recorded(
    store: NotificationStore, title: str | None, body: str | None
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    item = replace(incoming(), title=title, body=body)

    assert store.intake(item, now=NOW, source="manual", evaluate=unmatched) == "recorded"


def test_textless_update_leaves_a_retained_notification_alone(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    before = store.items(("pending",))[0]

    assert intake(store, replace(incoming(version="v2"), title=None, body=None)) == "empty"

    assert store.items(("pending",)) == (before,)


def test_samples_that_lose_their_text_move_to_processed(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(incoming("unknown"), now=NOW, source="manual", evaluate=unmatched)
    store.intake(
        incoming("declined"), now=NOW, source="manual", evaluate=lambda _: Evaluation("ignored")
    )
    assert intake(store, incoming("suggested")) == "recorded"
    # Posted before the occurrence already seen under its key: a possible duplicate.
    assert intake(store, incoming("unknown", posted=NOW - 2)) == "uncertain"

    store.prune(NOW + notification_store.SAMPLE_AGE - 1)
    assert store.count(("unmatched", "ignored", "uncertain")) == 3
    store.prune(NOW + notification_store.SAMPLE_AGE)

    assert store.count(("unmatched", "ignored", "uncertain")) == 0
    cleared = store.items(("cleared",))
    assert len(cleared) == 3
    assert all(item.title is None and item.body is None for item in cleared)
    assert [item.key for item in store.items(("pending",))] == ["suggested"]
    assert store.expired_count() == 0


def test_blank_cards_recorded_earlier_move_to_processed(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(incoming(), now=NOW, source="manual", evaluate=unmatched)
    # Earlier versions recorded notifications that never had any text.
    store._db.execute("UPDATE notification_items SET title = NULL, body = NULL")

    store.prune(NOW)

    assert store.count(("unmatched",)) == 0
    assert store.count(("cleared",)) == 1


def test_samples_beyond_the_retained_limit_move_to_processed(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notification_store, "MAX_SAMPLES", 1)
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for key in ("first", "second"):
        store.intake(incoming(key), now=NOW, source="manual", evaluate=unmatched)

    assert [item.key for item in store.items(("unmatched",))] == ["second"]
    assert [item.key for item in store.items(("cleared",))] == ["first"]


def test_clearing_captured_content_moves_samples_to_processed(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(incoming(), now=NOW, source="manual", evaluate=unmatched)

    store.clear_captured()

    assert store.count(("unmatched",)) == 0
    assert store.count(("cleared",)) == 1


def test_clear_and_reset_do_not_replay_still_visible_notifications(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    item = incoming()
    assert intake(store, item) == "recorded"
    store.clear_captured()
    assert store.items(("cleared",))[0].draft is None
    assert intake(store, item) == "duplicate"
    store.reset_history(NOW)
    assert intake(store, item) == "too_old"
    assert intake(store, incoming("later", posted=NOW + 1), now=NOW + 1) == "recorded"


def test_clock_reversal_and_evaluation_failures_are_explicit_and_atomic(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)

    def fails(_: IncomingNotification) -> Evaluation:
        raise ValueError("rule failed")

    with pytest.raises(ValueError, match="rule failed"):
        store.intake(incoming(), now=NOW, source="manual", evaluate=fails)
    assert store.items(("pending", "unmatched", "ignored")) == ()
    assert intake(store, incoming()) == "recorded"
    with pytest.raises(NotificationStoreError, match="clock moved backwards"):
        store.prune(NOW - 1)


def test_rules_round_trip_and_reorder_without_replaying_samples(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    sample = incoming()
    assert (
        store.intake(sample, now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched"))
        == "recorded"
    )
    purchase = Rule(
        "Purchase",
        "bank.app",
        "suggest",
        body=Pattern.parse("Paid {amount}{currency}. Fee {fee}{fee_currency}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Bank"),
            fee=Value("fee", captured=True),
            fee_currency=Value("currency", captured=True),
            fee_mode=Value("added"),
        ),
    )
    ignored = Rule("Declined", "bank.app", "ignore", body=Pattern.parse("Declined {amount}"))
    assert decode_rule(encode_rule(purchase)) == purchase
    legacy = json.loads(encode_rule(purchase))
    for field in ("fee", "fee_currency", "fee_mode"):
        legacy["mapping"]["fields"].pop(field)
    decoded_legacy = decode_rule(json.dumps(legacy))
    assert decoded_legacy.mapping is not None
    assert decoded_legacy.mapping.fee is None
    store.save_rule("purchase", purchase)
    store.save_rule("ignored", ignored)
    store.reorder_rules("bank.app", ("ignored", "purchase"))
    assert [entry.rule for entry in store.rules("bank.app")] == [ignored, purchase]
    with pytest.raises(NotificationStoreError, match="once"):
        store.reorder_rules("bank.app", ("purchase", "purchase"))
    assert intake(store, sample) == "duplicate"
    store.delete_rule("ignored")
    assert [entry.id for entry in store.rules("bank.app")] == ["purchase"]


def test_save_rule_at_priority_is_atomic_and_does_not_change_other_rules(
    store: NotificationStore,
) -> None:
    store.set_app_selected("bank.app", True)
    first = Rule("First", "bank.app", "ignore", body=Pattern.parse("{message}"))
    second = Rule("Second", "bank.app", "ignore", body=Pattern.parse("Declined {amount}"))
    store.save_rule("first", first)
    store.save_rule("second", second, position=0)
    assert [entry.id for entry in store.rules("bank.app")] == ["second", "first"]
    revision = store.rule_revision("bank.app")
    with pytest.raises(NotificationStoreError, match="position"):
        store.save_rule("second", replace(second, name="Changed"), position=2)
    assert [entry.rule for entry in store.rules("bank.app")] == [second, first]
    store.save_rule("second", replace(second, name="Changed"), position=1)
    assert [entry.rule.name for entry in store.rules("bank.app")] == ["First", "Changed"]
    with pytest.raises(NotificationStoreError, match="changed"):
        store.save_rule("first", replace(first, name="Stale"), expected_revision=revision)
    assert [entry.rule.name for entry in store.rules("bank.app")] == ["First", "Changed"]


def test_reordering_rules_rejects_a_stale_revision_without_changing_order(
    store: NotificationStore,
) -> None:
    store.set_app_selected("bank.app", True)
    first = Rule("First", "bank.app", "ignore", body=Pattern("First"))
    second = Rule("Second", "bank.app", "ignore", body=Pattern("Second"))
    store.save_rule("first", first)
    store.save_rule("second", second)
    revision = store.rule_revision("bank.app")
    store.save_rule("first", replace(first, name="Changed"))

    with pytest.raises(NotificationStoreError, match="changed"):
        store.reorder_rules(
            "bank.app",
            ("second", "first"),
            expected_revision=revision,
        )

    assert [entry.id for entry in store.rules("bank.app")] == ["first", "second"]
    assert [entry.rule.name for entry in store.rules("bank.app")] == ["Changed", "Second"]


def test_saving_rule_rejects_a_source_deselected_during_edit(store: NotificationStore) -> None:
    store.set_app_selected("bank.app", True)
    rule = Rule("Declined", "bank.app", "ignore", body=Pattern("Declined"))
    store.save_rule("rule", rule)
    revision = store.rule_revision("bank.app")
    store.set_app_selected("bank.app", False)
    with pytest.raises(NotificationStoreError, match="Select the source app"):
        store.save_rule("rule", replace(rule, name="Edited"), expected_revision=revision)
    assert store.rules("bank.app")[0].rule == rule


def test_explicit_re_evaluation_requires_unchanged_preview_and_preserves_edits(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    sample = incoming()
    assert (
        store.intake(sample, now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched"))
        == "recorded"
    )
    original = store.items(("unmatched",))[0]
    store.apply_evaluation(original.id, original.snapshot, pending(sample))
    with pytest.raises(NotificationStoreError, match="preview"):
        store.apply_evaluation(original.id, original.snapshot, pending(sample))
    item = store.items(("pending",))[0]
    bind(store, item.id)
    store.set_editing(item.id, True)
    item = store.items(("pending",))[0]
    with pytest.raises(NotificationStoreError, match="Confirm"):
        store.apply_evaluation(item.id, item.snapshot, Evaluation("ignored", "Declined"))
    assert store.items(("pending",))[0].draft is not None
    store.apply_evaluation(
        item.id, item.snapshot, Evaluation("ignored", "Declined"), overwrite_edits=True
    )
    assert store.items(("pending",)) == ()
    assert store.items(("ignored",))[0].body == "Paid 5 EUR"


def test_re_evaluation_does_not_reopen_imported_or_retargeted_items(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    item_id = store.items(("pending",))[0].id
    bind(store, item_id)
    item = store.items(("pending",))[0]
    with pytest.raises(NotificationJournalMismatch):
        store.apply_evaluation(
            item.id,
            item.snapshot,
            Evaluation("pending", "Other", {"amount": "5"}, "b" * 64),
        )
    store.begin_import(item_id, journal_id=JOURNAL)
    store.finish_import(item_id, saved=True)
    imported = store.items(("imported",))[0]
    with pytest.raises(NotificationStoreError, match="unavailable"):
        store.apply_evaluation(imported.id, imported.snapshot, pending(incoming()))


def test_re_evaluation_rejects_rule_changes_since_preview(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    sample = incoming()
    assert (
        store.intake(sample, now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched"))
        == "recorded"
    )
    item = store.items(("unmatched",))[0]
    store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern.parse("{text}")))
    with pytest.raises(NotificationStoreError, match="preview"):
        store.apply_evaluation(item.id, item.snapshot, Evaluation("ignored", "Ignore"))
    assert store.items(("unmatched",))[0].id == item.id


def test_rule_codec_rejects_untrusted_or_unknown_structure() -> None:
    with pytest.raises(RuleCodecError):
        decode_rule('{"name":"incomplete"}')
    with pytest.raises(RuleCodecError):
        decode_rule("x" * 70_000)


def test_invalid_capture_mapping_can_be_saved_only_as_disabled_draft(
    store: NotificationStore,
) -> None:
    store.set_app_selected("bank.app", True)
    rule = Rule(
        "Purchase",
        "bank.app",
        "suggest",
        body=Pattern.parse("Paid {amount}"),
        mapping=TransactionMapping(amount=Value("missing", captured=True)),
    )
    with pytest.raises(NotificationStoreError, match="undefined capture"):
        store.save_rule("purchase", rule)
    store.save_rule("purchase", replace(rule, enabled=False))
    assert store.rules("bank.app")[0].rule.missing_captures() == ("missing",)


def test_change_marker_grows_with_writes_but_not_reads(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    marker = store.change_marker()

    def wrote() -> bool:
        nonlocal marker
        previous, marker = marker, store.change_marker()
        return marker > previous

    store.save_rule("ignore", Rule("Ignore", "bank.app", "ignore", body=Pattern("Other")))
    assert wrote()
    store.intake(incoming(), now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched"))
    assert wrote()
    (item,) = store.items(("unmatched",))
    store.rules("bank.app")
    store.count(("unmatched",))
    assert not wrote()
    store.skip(item.id)
    assert wrote()


def selected(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)


def test_identical_repost_of_pending_creates_no_second_card(store: NotificationStore) -> None:
    selected(store)
    assert intake(store, incoming(posted=NOW - 2)) == "recorded"
    assert intake(store, incoming()) == "reposted"
    (item,) = store.items(("pending", "uncertain"))
    assert item.status == "pending" and not item.changed


def test_reused_key_with_new_text_is_a_new_suggestion(store: NotificationStore) -> None:
    selected(store)
    assert intake(store, incoming(posted=NOW - 2)) == "recorded"
    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "recorded"
    assert [item.body for item in store.items(("pending",))] == ["Paid 5 EUR", "Paid 6 EUR"]
    assert store.items(("uncertain",)) == ()
    assert not any(item.changed for item in store.items(("pending",)))


def ignored(_: IncomingNotification) -> Evaluation:
    return Evaluation("ignored", "Declined")


def bound(item: IncomingNotification) -> Evaluation:
    return Evaluation("pending", "Purchases", pending(item).draft, JOURNAL)


def split(
    store: NotificationStore,
    item: QueueItem,
    evaluation: Evaluation | None = None,
    *,
    repost_millis: int | None = None,
    confirm: bool = True,
    now: int = NOW,
) -> int:
    millis = repost_millis if repost_millis is not None else item.last_repost_millis
    assert millis is not None
    return store.split_repost(
        item.id,
        repost_millis=millis,
        snapshot=item.snapshot,
        evaluation=evaluation or pending(incoming()),
        now=now,
        confirm_possible_duplicate=confirm,
    )


def only(store: NotificationStore, status: str) -> QueueItem:
    (item,) = store.items((status,))
    return item


def test_repeated_identical_reposts_are_counted_and_read_once(store: NotificationStore) -> None:
    selected(store)
    calls: list[IncomingNotification] = []

    def evaluate(item: IncomingNotification) -> Evaluation:
        calls.append(item)
        return pending(item)

    results = [
        store.intake(incoming(posted=posted), now=NOW, source="manual", evaluate=evaluate)
        for posted in (NOW - 3, NOW - 2, NOW - 2, NOW - 1)
    ]

    assert results == ["recorded", "reposted", "duplicate", "reposted"]
    assert len(calls) == 1
    item = only(store, "pending")
    assert item.repost_count == 2 and item.last_repost_millis == (NOW - 1) * 1000
    assert store.count(("uncertain",)) == 0


@pytest.mark.parametrize("status", ["unmatched", "ignored", "uncertain", "editing"])
def test_identical_repost_of_any_unprocessed_record_is_linked(
    store: NotificationStore, status: str
) -> None:
    selected(store)
    if status == "uncertain":
        store.reset_history(NOW - 10)
        recover(store, incoming(posted=NOW - 20), now=NOW - 5)
        recover(store, incoming(posted=NOW - 15), now=NOW - 5)
        store.skip(only(store, "pending").id)
        posted = NOW - 5
    else:
        outcome = {"unmatched": unmatched, "ignored": ignored, "editing": bound}[status]
        store.intake(incoming(posted=NOW - 5), now=NOW, source="manual", evaluate=outcome)
        posted = NOW - 1
    if status == "editing":
        store.set_editing(only(store, "pending").id, True)
    shown = "pending" if status == "editing" else status
    before = only(store, shown)

    assert intake(store, incoming(posted=posted)) == "reposted"

    after = only(store, shown)
    assert after.repost_count == 1
    assert (after.id, after.draft, after.changed, after.snapshot, after.review_snapshot) == (
        before.id,
        before.draft,
        before.changed,
        before.snapshot,
        before.review_snapshot,
    )
    if status == "editing":
        store.begin_import(before.id, journal_id=JOURNAL, snapshot=before.review_snapshot)


def processed(store: NotificationStore, status: str) -> int:
    """One record for the shared key in a processed or saving state."""
    store.intake(incoming(posted=NOW - 5), now=NOW, source="manual", evaluate=bound)
    item_id = only(store, "pending").id
    if status in ("imported", "saving"):
        store.begin_import(item_id, journal_id=JOURNAL)
        if status == "imported":
            store.finish_import(item_id, saved=True)
    elif status == "skipped":
        store.skip(item_id)
    elif status == "cleared":
        store.clear_captured()
    else:
        store.prune(NOW + 30 * DAY)
    return item_id


@pytest.mark.parametrize("status", ["imported", "saving", "skipped", "cleared", "expired"])
def test_identical_repost_of_a_processed_record_is_a_possible_duplicate(
    store: NotificationStore, status: str
) -> None:
    selected(store)
    item_id = processed(store, status)
    before = only(store, status)
    now = NOW + 30 * DAY if status == "expired" else NOW

    assert intake(store, incoming(posted=NOW), now=now) == "uncertain"

    after = only(store, status)
    assert (after.status, after.body, after.draft, after.changed) == (
        status,
        before.body,
        before.draft,
        False,
    )
    suspect = only(store, "uncertain")
    assert suspect.origin == "reposted" and suspect.previous_id == item_id
    assert suspect.previous_status == status and suspect.previous_same_text
    assert suspect.draft is None and suspect.journal_id is None and not suspect.changed
    assert store.count(("pending",)) == 0
    assert intake(store, incoming(posted=NOW), now=now) == "duplicate"


@pytest.mark.parametrize("status", ["imported", "skipped"])
def test_ignored_repost_of_a_processed_record_needs_no_warning(
    store: NotificationStore, status: str
) -> None:
    selected(store)
    item_id = processed(store, status)

    result = store.intake(incoming(posted=NOW), now=NOW, source="manual", evaluate=ignored)

    assert result == "recorded"
    sample = only(store, "ignored")
    assert sample.origin == "reposted" and sample.previous_id == item_id
    assert sample.rule_name == "Declined"
    assert store.count(("uncertain",)) == 0


def test_new_text_after_an_import_is_suggested_and_leaves_the_record_alone(
    store: NotificationStore,
) -> None:
    selected(store)
    processed(store, "imported")
    before = only(store, "imported")

    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "recorded"

    assert only(store, "imported") == before
    suggestion = only(store, "pending")
    assert suggestion.previous_id == before.id and suggestion.previous_status == "imported"


def test_changed_text_of_a_linked_repost_becomes_its_own_occurrence(
    store: NotificationStore,
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 2))
    assert intake(store, incoming()) == "reposted"
    first = only(store, "pending")

    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "recorded"

    unchanged, newer = store.items(("pending",))
    assert (unchanged.id, unchanged.body, unchanged.changed) == (first.id, "Paid 5 EUR", False)
    assert unchanged.repost_count == 0
    assert newer.previous_id == first.id and newer.posted_millis == (NOW - 1) * 1000
    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "duplicate"


def test_changed_linked_repost_stays_linked_while_the_queue_is_full(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 2))
    intake(store, incoming())
    monkeypatch.setattr(notification_store, "MAX_PENDING", 1)

    assert intake(store, incoming(version="v2", body="Paid 6 EUR")) == "capacity"

    assert only(store, "pending").repost_count == 1


@pytest.mark.parametrize(
    ("evaluate", "result", "status"),
    [(pending, "uncertain", "uncertain"), (ignored, "recorded", "ignored")],
)
def test_out_of_order_occurrence_is_a_possible_duplicate_unless_ignored(
    store: NotificationStore, evaluate, result: str, status: str
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 5))
    intake(store, incoming(posted=NOW - 1))
    first = only(store, "pending")
    item = incoming(posted=NOW - 3, version="v2", body="Paid 6 EUR")

    assert store.intake(item, now=NOW, source="manual", evaluate=evaluate) == result

    other = only(store, status)
    assert other.origin == "reposted" and other.previous_id == first.id
    assert only(store, "pending").repost_count == 1


def test_split_refuses_without_changing_anything(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 3))
    intake(store, incoming(posted=NOW - 2))
    stale = only(store, "pending")
    intake(store, incoming(posted=NOW - 1))
    item = only(store, "pending")

    with pytest.raises(NotificationStoreError, match="possible duplicate"):
        split(store, item, confirm=False)
    with pytest.raises(NotificationStoreError, match="preview again"):
        split(store, item, repost_millis=stale.last_repost_millis)
    with pytest.raises(NotificationStoreError, match="preview again"):
        split(store, replace(item, snapshot="0" * 64))
    with pytest.raises(NotificationStoreError, match="clock moved backwards"):
        split(store, item, now=NOW - 1)
    monkeypatch.setattr(notification_store, "MAX_PENDING", 1)
    with pytest.raises(NotificationCapacityError):
        split(store, item)
    store.set_app_selected("bank.app", False)
    with pytest.raises(NotificationStoreError, match="not selected"):
        split(store, item)
    assert only(store, "pending").repost_count == 2

    store.set_app_selected("bank.app", True)
    store._db.execute("UPDATE notification_items SET title = NULL, body = NULL")
    with pytest.raises(NotificationStoreError, match="content is unavailable"):
        split(store, only(store, "pending"))
    store.skip(item.id)
    with pytest.raises(NotificationStoreError, match="unavailable"):
        split(store, only(store, "skipped"))
    assert store.count(("pending", "unmatched", "ignored", "uncertain")) == 0


def test_split_refuses_a_preview_made_under_other_rules(store: NotificationStore) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 2))
    intake(store, incoming())
    item = only(store, "pending")
    store.save_rule("new", Rule("New", "bank.app", "ignore", body=Pattern("Paid")))

    with pytest.raises(NotificationStoreError, match="preview again"):
        split(store, item)


def test_splits_take_the_newest_link_and_both_purchases_can_be_imported(
    store: NotificationStore,
) -> None:
    selected(store)
    for posted in (NOW - 3, NOW - 2, NOW - 1):
        store.intake(incoming(posted=posted), now=NOW, source="manual", evaluate=bound)
    original = only(store, "pending")

    new_id = split(store, original, bound(incoming()))

    first, second = store.items(("pending",))
    assert second.id == new_id
    assert (second.posted, second.posted_millis) == (NOW - 1, (NOW - 1) * 1000)
    assert (second.key, second.version, second.title, second.body) == (
        first.key,
        first.version,
        first.title,
        first.body,
    )
    assert second.origin == "reposted" and second.previous_id == first.id
    assert second.previous_same_text and second.journal_id == JOURNAL
    assert not second.stale_rule and second.first_seen == NOW
    assert first.repost_count == 1 and first.last_repost_millis == (NOW - 2) * 1000
    assert intake(store, incoming(posted=NOW - 1)) == "duplicate"

    split(store, first, bound(incoming()))

    items = store.items(("pending",))
    assert len(items) == 3 and [item.repost_count for item in items] == [0, 0, 0]
    for item in items:
        store.begin_import(item.id, journal_id=JOURNAL)
        store.finish_import(item.id, saved=True)
    assert store.count(("imported",)) == 3


@pytest.mark.parametrize("outcome", ["ignored", "unmatched"])
def test_split_stores_the_previewed_outcome(store: NotificationStore, outcome) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 2))
    intake(store, incoming())
    rule_name = "Declined" if outcome == "ignored" else None

    new_id = split(store, only(store, "pending"), Evaluation(outcome, rule_name))

    sample = only(store, outcome)
    assert sample.id == new_id and sample.rule_name == rule_name
    assert sample.body == "Paid 5 EUR"


def test_forgetting_a_record_advances_the_cutoff_past_its_reposts(
    store: NotificationStore,
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 5))
    intake(store, incoming(posted=NOW - 1))
    store.skip(only(store, "pending").id)

    store.prune(NOW + 90 * DAY)

    assert store.count(("skipped",)) == 0
    assert intake(store, incoming(posted=NOW - 1), now=NOW + 90 * DAY) == "too_old"
    assert store._db.execute("SELECT COUNT(*) FROM notification_reposts").fetchone()[0] == 0


def test_reset_removes_links_and_clearing_or_deselecting_keeps_them(
    store: NotificationStore,
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 2))
    intake(store, incoming())
    store.set_app_selected("bank.app", False)
    store.set_app_selected("bank.app", True)
    assert only(store, "pending").repost_count == 1
    store.clear_captured()
    assert only(store, "cleared").repost_count == 1
    assert intake(store, incoming()) == "duplicate"

    store.reset_history(NOW)

    assert store._db.execute("SELECT COUNT(*) FROM notification_reposts").fetchone()[0] == 0


def test_linked_reposts_are_bounded_per_record(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notification_store, "MAX_REPOSTS", 2)
    selected(store)
    for posted in (NOW - 4, NOW - 3, NOW - 2, NOW - 1):
        intake(store, incoming(posted=posted))

    item = only(store, "pending")

    assert item.repost_count == 2 and item.last_repost_millis == (NOW - 1) * 1000
    links = store._db.execute("SELECT posted_millis FROM notification_reposts")
    assert sorted(row[0] for row in links) == [(NOW - 2) * 1000, (NOW - 1) * 1000]


def test_forgetting_the_earlier_record_unlinks_it_without_changing_the_later_one(
    store: NotificationStore,
) -> None:
    selected(store)
    intake(store, incoming(posted=NOW - 5))
    store.skip(only(store, "pending").id)
    later = NOW + 85 * DAY
    intake(store, incoming(posted=later), now=later)
    before = only(store, "uncertain")
    assert before.previous_id is not None

    store.prune(NOW + 90 * DAY)

    after = only(store, "uncertain")
    assert after.previous_id is None and after.previous_status is None
    assert after.previous_posted is None and not after.previous_same_text
    assert after.origin == "reposted"
    assert (after.snapshot, after.review_snapshot) == (before.snapshot, before.review_snapshot)


def test_store_from_before_reposts_migrates_and_keeps_possible_duplicates(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notifications.sqlite"
    with sqlite3.connect(path) as database:
        database.executescript(
            """
            CREATE TABLE notification_apps (
                app_id TEXT PRIMARY KEY, selected INTEGER NOT NULL,
                cutoff INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO notification_apps (app_id, selected) VALUES ('bank.app', 1);
            CREATE TABLE notification_items (
                id INTEGER PRIMARY KEY,
                app_id TEXT NOT NULL REFERENCES notification_apps(app_id),
                notification_key TEXT NOT NULL, posted INTEGER NOT NULL,
                posted_millis INTEGER NOT NULL, version TEXT NOT NULL,
                first_seen INTEGER NOT NULL, status TEXT NOT NULL, rule_name TEXT,
                rule_revision TEXT, title TEXT, body TEXT, draft TEXT, journal_id TEXT,
                editing INTEGER NOT NULL DEFAULT 0, changed INTEGER NOT NULL DEFAULT 0,
                UNIQUE (app_id, notification_key, posted_millis)
            );
            """
        )
        database.execute(
            "INSERT INTO notification_items (app_id, notification_key, posted, posted_millis, "
            "version, first_seen, status, title, body, changed) "
            "VALUES ('bank.app', 'key', ?, ?, 'v1', ?, 'uncertain', 'Bank', 'Paid 5 EUR', 1)",
            (NOW - 1, (NOW - 1) * 1000, NOW),
        )
    store = NotificationStore(path)
    try:
        legacy = only(store, "uncertain")
        assert legacy.origin is None and legacy.previous_id is None
        assert legacy.repost_count == 0 and legacy.changed
        store.apply_evaluation(
            legacy.id, legacy.snapshot, pending(incoming()), confirm_possible_duplicate=True
        )
        store.set_mode("manual")
        assert intake(store, incoming(posted=NOW)) == "reposted"
        assert only(store, "pending").repost_count == 1
    finally:
        store.close()
    NotificationStore(path).close()


def test_captured_data_is_counted_and_deleted_per_app(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.set_app_selected("other.app", True)
    assert not store.captured_data()
    assert intake(store, incoming("saving")) == "recorded"
    saving = store.items(("pending",))[0]
    store.begin_import(saving.id, journal_id=JOURNAL)
    assert intake(store, incoming("draft")) == "recorded"
    store.intake(
        incoming("sample"), now=NOW, source="manual", evaluate=lambda _: Evaluation("unmatched")
    )
    assert intake(store, incoming("kept", app="other.app")) == "recorded"

    assert store.captured_data("bank.app") == CapturedData(drafts=1, samples=1, saving=1)
    assert store.captured_data() == CapturedData(drafts=2, samples=1, saving=1)

    store.clear_captured("bank.app")

    assert not store.captured_data("bank.app")
    assert store.captured_data() == CapturedData(drafts=1)
    assert store.count(("cleared",)) == 2
    assert store.count(("saving",)) == 1
    # The records remain, so the same notifications are not suggested again.
    assert intake(store, incoming("draft")) == "duplicate"


PROCESSED = ("imported", "skipped", "expired", "cleared")


def occurrence(item: IncomingNotification) -> tuple[str, str, int]:
    return item.app_id, item.key, item.posted * 1000


def check_shade(store: NotificationStore, *shown: IncomingNotification) -> None:
    store.record_check(NOW, store.selected_apps(), frozenset(map(occurrence, shown)))


def skipped(store: NotificationStore, key: str = "key", *, app: str = "bank.app") -> QueueItem:
    store.set_mode("manual")
    store.set_app_selected(app, True)
    assert intake(store, incoming(key, app=app)) == "recorded"
    item = next(entry for entry in store.items(("pending",)) if entry.key == key)
    store.skip(item.id)
    return next(entry for entry in store.items(("skipped",)) if entry.key == key)


def processed_keys(store: NotificationStore) -> list[str]:
    keys = sorted(item.key for item in store.items(PROCESSED))
    assert store.count(PROCESSED) == len(keys)
    return keys


def absent_flags(store: NotificationStore) -> dict[str, int]:
    rows = store._db.execute("SELECT notification_key, absent FROM notification_items")
    return {row[0]: row[1] for row in rows}


def test_processed_records_are_listed_only_while_android_shows_them(
    store: NotificationStore,
) -> None:
    skipped(store, "kept")
    skipped(store, "gone")

    check_shade(store, incoming("kept"))

    assert processed_keys(store) == ["kept"]
    assert absent_flags(store) == {"kept": 0, "gone": 1}
    # A notification that comes back with the same identity is listed again.
    check_shade(store, incoming("kept"), incoming("gone"))
    assert processed_keys(store) == ["gone", "kept"]


def test_only_ignored_waiting_notifications_leave_with_their_notification(
    store: NotificationStore,
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    for key, evaluation in (
        ("ignored", Evaluation("ignored")),
        ("unmatched", Evaluation("unmatched")),
        ("due", Evaluation("pending", draft={"amount": "5"})),
    ):
        store.intake(
            incoming(key), now=NOW, source="manual", evaluate=lambda _, value=evaluation: value
        )
    waiting = ("ignored", "unmatched", "pending")

    check_shade(store)

    # What may still have to be recorded stays after it is swiped away.
    assert sorted(item.key for item in store.items(waiting)) == ["due", "unmatched"]
    assert store.count(waiting) == 2
    check_shade(store, incoming("ignored"))
    assert "ignored" in {item.key for item in store.items(waiting)}


@pytest.mark.parametrize(
    "shown",
    [("bank.app", "key", NOW * 1000), ("other.app", "key", (NOW - 1) * 1000)],
    ids=["another-post-time", "another-app"],
)
def test_presence_needs_the_whole_identity(
    store: NotificationStore, shown: tuple[str, str, int]
) -> None:
    skipped(store)

    store.record_check(NOW, store.selected_apps(), frozenset({shown}))

    assert processed_keys(store) == []


def test_a_linked_repost_keeps_its_record_listed(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    assert intake(store, incoming()) == "recorded"
    assert intake(store, incoming(posted=NOW)) == "reposted"
    store.skip(only(store, "pending").id)

    check_shade(store, incoming(posted=NOW))

    assert processed_keys(store) == ["key"]


@pytest.mark.parametrize("status", PROCESSED)
def test_every_processed_status_leaves_the_list_alike(
    store: NotificationStore, status: str
) -> None:
    skipped(store)
    store._db.execute("UPDATE notification_items SET status = ?", (status,))
    assert processed_keys(store) == ["key"]

    check_shade(store)

    assert processed_keys(store) == []
    assert absent_flags(store) == {"key": 1}


def test_deselected_apps_records_are_not_touched(store: NotificationStore) -> None:
    skipped(store, "listed", app="other.app")
    skipped(store, "gone", app="other.app")
    check_shade(store, incoming("listed", app="other.app"))
    skipped(store, "bank")
    store.set_app_selected("other.app", False)

    # Neither the listed record nor the absent one can be judged by this check.
    check_shade(store)

    assert absent_flags(store) == {"listed": 0, "gone": 1, "bank": 1}
    assert processed_keys(store) == ["listed"]


def test_a_check_without_a_shade_changes_nothing(store: NotificationStore) -> None:
    skipped(store, "listed")
    skipped(store, "gone")
    check_shade(store, incoming("listed"))

    store.record_check(NOW, store.selected_apps())

    assert absent_flags(store) == {"listed": 0, "gone": 1}


@pytest.mark.parametrize("change", ["selection", "mode", "clock"])
def test_a_refused_check_marks_nothing(store: NotificationStore, change: str) -> None:
    skipped(store)
    store.record_check(NOW, store.selected_apps())
    selected_before = store.selected_apps()
    if change == "selection":
        store.set_app_selected("other.app", True)
    elif change == "mode":
        store.set_mode("off")

    with pytest.raises(NotificationStoreError):
        store.record_check(NOW - 1 if change == "clock" else NOW, selected_before, frozenset())

    assert absent_flags(store) == {"key": 0}


def test_a_failure_while_marking_rolls_the_check_back(
    store: NotificationStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    skipped(store)

    def fail(*_: object) -> None:
        raise sqlite3.OperationalError("synthetic")

    monkeypatch.setattr(store, "_mark_presence", fail)
    with pytest.raises(sqlite3.OperationalError):
        check_shade(store)

    assert store.last_checked() is None and absent_flags(store) == {"key": 0}


@pytest.mark.parametrize("outcome", ["pending", "unmatched"])
def test_not_processed_is_unaffected_until_the_record_is_decided(
    store: NotificationStore, outcome: notification_store.Outcome
) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    draft: dict[str, object] | None = {"amount": "5"} if outcome == "pending" else None
    store.intake(
        incoming(),
        now=NOW,
        source="manual",
        evaluate=lambda _: Evaluation(outcome, draft=draft),
    )

    check_shade(store)

    assert store.count((outcome,)) == 1
    item = only(store, outcome)
    store.skip(item.id, snapshot=item.review_snapshot)
    assert processed_keys(store) == []


def test_an_unfinished_undo_stays_listed_while_absent(store: NotificationStore) -> None:
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    intake(store, incoming())
    pending_item = only(store, "pending")
    store.begin_import(pending_item.id, journal_id=JOURNAL)
    store.finish_import(
        pending_item.id,
        saved=True,
        now=NOW,
        transaction=notification_store.ImportedTransaction("c" * 64, "2026-01-01"),
    )
    item = only(store, "imported")
    store.begin_undo(item.id, snapshot=item.review_snapshot, journal_id=JOURNAL, now=NOW)

    check_shade(store)

    assert processed_keys(store) == ["key"]
    store.cancel_undo(item.id)
    assert processed_keys(store) == []


def test_deletion_and_absence_are_independent(store: NotificationStore) -> None:
    deleted = skipped(store, "deleted")
    skipped(store, "gone")
    store.hide(deleted.id, snapshot=deleted.review_snapshot, now=NOW)

    check_shade(store, incoming("deleted"))

    assert processed_keys(store) == []
    check_shade(store, incoming("deleted"), incoming("gone"))
    assert processed_keys(store) == ["gone"]


def test_presence_does_not_change_what_a_review_saw(store: NotificationStore) -> None:
    before = skipped(store)
    check_shade(store)
    check_shade(store, incoming())

    after = only(store, "skipped")
    assert (after.snapshot, after.review_snapshot) == (before.snapshot, before.review_snapshot)
    check_shade(store)
    # A row shown before the check can still be acted on.
    store.hide(before.id, snapshot=before.review_snapshot, now=NOW)


def test_an_absent_notification_is_never_offered_again(store: NotificationStore) -> None:
    skipped(store)
    check_shade(store)

    assert intake(store, incoming()) == "duplicate"
    assert intake(store, incoming(posted=NOW)) == "uncertain"
    assert store.count(("pending",)) == 0


def test_a_store_from_before_presence_was_recorded_lists_everything(tmp_path: Path) -> None:
    path = tmp_path / "notifications.sqlite"
    store = NotificationStore(path)
    skipped(store)
    store.close()
    database = sqlite3.connect(path)
    with database:
        database.execute("ALTER TABLE notification_items DROP COLUMN absent")
    database.close()

    store = NotificationStore(path)
    try:
        assert processed_keys(store) == ["key"] and absent_flags(store) == {"key": 0}
        check_shade(store)
        assert processed_keys(store) == []
    finally:
        store.close()


def test_needs_setup_until_an_app_is_selected_or_something_was_recorded(
    store: NotificationStore,
) -> None:
    assert store.needs_setup()
    store.set_app_selected("bank.app", True)
    assert not store.needs_setup()
    store.set_app_selected("bank.app", False)
    assert store.needs_setup()
    store.set_mode("manual")
    store.set_app_selected("bank.app", True)
    store.intake(
        incoming(),
        now=NOW,
        source="manual",
        evaluate=lambda _: Evaluation("pending", draft={"amount": "5"}),
    )
    assert store.count(("pending",)) == 1
    store.set_app_selected("bank.app", False)
    # Captured records keep the inbox meaningful even with no app selected.
    assert not store.needs_setup()
