"""Manual notification checking and explicit, journal-safe review saves."""

import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import date

from app.domain.ledger import Ledger, LedgerError, money
from app.domain.notification_rules import (
    Draft,
    Match,
    Rule,
    first_match,
    preview_transaction,
)
from app.domain.storage import ConflictError
from app.infrastructure.android_storage import AndroidFolder
from app.infrastructure.notification_store import (
    SAMPLE_AGE,
    Dismissal,
    Evaluation,
    ImportedTransaction,
    IncomingNotification,
    IntakeResult,
    NotificationJournalMismatch,
    NotificationStore,
    NotificationStoreError,
    Outcome,
    QueueItem,
)
from app.infrastructure.notifications_android import AndroidNotifications
from app.journal import Journal
from app.notification_sharing import NotificationSharing

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CheckResult:
    recorded: int = 0
    updated: int = 0
    changed: int = 0
    duplicates: int = 0
    excluded: int = 0
    # Still in Android but posted before the app's cut-off, so not added by a check.
    older: int = 0
    capacity: int = 0
    skipped: int = 0


@dataclass(frozen=True)
class RulePreview:
    snapshot: str
    evaluation: Evaluation
    captures: dict[str, str]
    previous_draft: dict[str, object] | None


@dataclass(frozen=True)
class RuleTest:
    proposed_matched: bool
    winning_rule_id: str | None
    previous_evaluation: Evaluation
    evaluation: Evaluation
    captures: dict[str, str]


@dataclass(frozen=True)
class RecentRulePreview:
    item: QueueItem
    preview: RulePreview


@dataclass(frozen=True)
class RecentOutcomeChange:
    """What the current rules would make of one retained sample."""

    item_id: int
    outcome: Outcome
    rule_name: str | None
    # The stored outcome, unmatched or ignored, that this would replace.
    before: Outcome

    @property
    def rule_only(self) -> bool:
        """The outcome stays; only the deciding rule differs."""
        return self.outcome == self.before


async def set_manual_monitoring(
    bridge: AndroidNotifications, store: NotificationStore, *, enabled: bool
) -> None:
    """Apply the privacy boundary before enabling or disabling the native listener."""
    store.set_mode("manual" if enabled else "off")
    if enabled:
        await bridge.enable()
    else:
        await bridge.disable()


async def open_notification_access_settings(bridge: AndroidNotifications) -> None:
    """Make the listener available to Android settings without changing capture mode."""
    await bridge.enable()
    await bridge.open_settings()


def test_rule(
    store: NotificationStore,
    rule_id: str,
    rule: Rule,
    position: int,
    *,
    title: str | None,
    body: str | None,
    ledger: Ledger | None,
    today: date,
) -> RuleTest:
    """Test a proposed rule at a priority without persisting or replaying anything."""
    if rule.app_id not in store.selected_apps():
        raise NotificationStoreError("The notification's source app is not selected.")
    if not rule_id or len(rule_id) > 1024 or any(ord(char) < 32 for char in rule_id):
        raise NotificationStoreError("Rule identity is invalid.")
    existing = list(store.rules(rule.app_id))
    previous_evaluation, _ = _evaluate(
        tuple(entry.rule for entry in existing),
        rule.app_id,
        title,
        body,
        ledger,
        today=today,
        journal_id=None,
    )
    without_proposal = [entry for entry in existing if entry.id != rule_id]
    if type(position) is not int or not 0 <= position <= len(without_proposal):
        raise NotificationStoreError("Rule position is invalid.")
    proposed = replace(rule, enabled=True)
    entries = [(entry.id, entry.rule) for entry in without_proposal]
    entries.insert(position, (rule_id, proposed))
    rules = tuple(entry_rule for _, entry_rule in entries)
    winning = first_match(rules, rule.app_id, title, body)
    winner = next(
        (entry_id for entry_id, value in entries if winning and value is winning.rule), None
    )
    evaluation, captures = _evaluate(
        rules, rule.app_id, title, body, ledger, today=today, journal_id=None
    )
    return RuleTest(
        proposed_matched=first_match((proposed,), rule.app_id, title, body) is not None,
        winning_rule_id=winner,
        previous_evaluation=previous_evaluation,
        evaluation=evaluation,
        captures=captures,
    )


def read_review_draft(item: QueueItem) -> Draft:
    """Decode a pending notification's stored draft."""
    if item.status != "pending":
        raise NotificationStoreError("Stored notification draft is invalid.")
    return decode_review_draft(item.draft)


def decode_review_draft(data: dict[str, object] | None) -> Draft:
    """Decode a preview without substituting defaults for unavailable fields."""
    fields = {
        "kind",
        "amount",
        "currency",
        "account",
        "destination",
        "destination_amount",
        "fee",
        "fee_currency",
        "fee_mode",
        "category",
        "payee",
        "description",
        "date",
        "time",
        "errors",
    }
    required = fields - {"fee", "fee_currency", "fee_mode"}
    if not isinstance(data, dict) or not required.issubset(data) or not set(data).issubset(fields):
        raise NotificationStoreError("Stored notification draft is invalid.")

    def text(key: str) -> str | None:
        value = data[key]
        if value is not None and (not isinstance(value, str) or len(value) > 4096):
            raise NotificationStoreError("Stored notification draft is invalid.")
        return value

    kind = text("kind")
    if kind not in (None, "expense", "income", "transfer"):
        raise NotificationStoreError("Stored notification draft is invalid.")
    errors = data["errors"]
    # A draft that has not been stored yet still holds tuples.
    if (
        not isinstance(errors, list | tuple)
        or len(errors) > 50
        or any(
            not isinstance(pair, list | tuple)
            or len(pair) != 2
            or any(not isinstance(part, str) or len(part) > 4096 for part in pair)
            for pair in errors
        )
    ):
        raise NotificationStoreError("Stored notification draft is invalid.")
    amount = text("amount")
    destination_amount = text("destination_amount")
    raw_fee = data.get("fee")
    if raw_fee is not None and (not isinstance(raw_fee, str) or len(raw_fee) > 4096):
        raise NotificationStoreError("Stored notification draft is invalid.")
    raw_fee_currency = data.get("fee_currency")
    if raw_fee_currency is not None and (
        not isinstance(raw_fee_currency, str) or len(raw_fee_currency) > 4096
    ):
        raise NotificationStoreError("Stored notification draft is invalid.")
    raw_fee_mode = data.get("fee_mode")
    if raw_fee_mode not in (None, "added", "deducted"):
        raise NotificationStoreError("Stored notification draft is invalid.")
    occurred = text("date")
    try:
        parsed_amount = money(amount) if amount is not None else None
        parsed_destination = money(destination_amount) if destination_amount is not None else None
        parsed_fee = money(raw_fee) if raw_fee is not None else None
        parsed_date = date.fromisoformat(occurred) if occurred is not None else None
        if (
            (parsed_amount is not None and parsed_amount <= 0)
            or (parsed_destination is not None and parsed_destination <= 0)
            or (parsed_fee is not None and parsed_fee < 0)
        ):
            raise ValueError("Invalid draft amount.")
    except (LedgerError, ValueError) as exc:
        raise NotificationStoreError("Stored notification draft is invalid.") from exc
    return Draft(
        kind,
        parsed_amount,
        text("currency"),
        text("account"),
        text("destination"),
        parsed_destination,
        parsed_fee,
        raw_fee_currency,
        raw_fee_mode,
        text("category"),
        text("payee"),
        text("description"),
        parsed_date,
        text("time"),
        tuple((pair[0], pair[1]) for pair in errors),
    )


def _evaluate(
    rules: tuple[Rule, ...],
    app_id: str,
    title: str | None,
    body: str | None,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str | None,
) -> tuple[Evaluation, dict[str, str]]:
    match = first_match(rules, app_id, title, body)
    outcome, rule_name = _outcome(match)
    if match is None:
        return Evaluation(outcome), {}
    if outcome == "ignored":
        return Evaluation(outcome, rule_name), match.captures
    preview = preview_transaction(match, ledger or Ledger(), today=today)
    draft = asdict(preview)
    for key in ("amount", "destination_amount", "fee", "date"):
        if draft[key] is not None:
            draft[key] = str(draft[key])
    return Evaluation(outcome, rule_name, draft, journal_id=journal_id), match.captures


def _outcome(match: Match | None) -> tuple[Outcome, str | None]:
    if match is None:
        return "unmatched", None
    return ("ignored" if match.rule.action == "ignore" else "pending"), match.rule.name


def preview_re_evaluation(
    store: NotificationStore,
    item: QueueItem,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str | None = None,
) -> RulePreview:
    """Preview the current winning rule without changing the saved item."""
    _check_previewable(store, item)
    if item.journal_id is not None and journal_id != item.journal_id:
        raise NotificationJournalMismatch("Draft targets another journal.")
    return _preview(store, item, ledger, today=today, journal_id=journal_id)


def preview_split(
    store: NotificationStore,
    item: QueueItem,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str | None = None,
) -> RulePreview:
    """Preview a linked re-post as a notification of its own; write nothing.

    The split record is new, so it targets the current journal whatever the record
    it is linked to is bound to.
    """
    _check_previewable(store, item)
    if not item.repost_count:
        raise NotificationStoreError("Notification has no linked re-post.")
    return _preview(store, item, ledger, today=today, journal_id=journal_id)


def _check_previewable(store: NotificationStore, item: QueueItem) -> None:
    if item.status not in ("pending", "unmatched", "ignored", "uncertain"):
        raise NotificationStoreError("Notification is unavailable for re-evaluation.")
    if item.app_id not in store.selected_apps():
        raise NotificationStoreError("The notification's source app is not selected.")
    if item.title is None and item.body is None:
        raise NotificationStoreError("The original notification content is unavailable.")


def _preview(
    store: NotificationStore,
    item: QueueItem,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str | None,
) -> RulePreview:
    rules = tuple(entry.rule for entry in store.rules(item.app_id))
    evaluation, captures = _evaluate(
        rules, item.app_id, item.title, item.body, ledger, today=today, journal_id=journal_id
    )
    return RulePreview(item.snapshot, evaluation, captures, item.draft)


def matching_rule_id(store: NotificationStore, item: QueueItem) -> str | None:
    """Identify a pending draft's winning rule only while its source and rules are unchanged."""
    current = next(
        (
            candidate
            for candidate in store.items(("pending",), app_id=item.app_id)
            if candidate.id == item.id
        ),
        None,
    )
    if (
        current is None
        or current.review_snapshot != item.review_snapshot
        or current.changed
        or current.stale_rule
        or current.app_id not in store.selected_apps()
    ):
        return None
    entries = store.rules(current.app_id)
    match = first_match(
        tuple(entry.rule for entry in entries), current.app_id, current.title, current.body
    )
    if match is None or match.rule.action != "suggest" or match.rule.name != current.rule_name:
        return None
    return next(entry.id for entry in entries if entry.rule is match.rule)


def deciding_rule_id(store: NotificationStore, item: QueueItem) -> str | None:
    """The rule that sorted a notification, while the current rules still agree."""
    if item.rule_name is None:
        return None
    entries = store.rules(item.app_id)
    match = first_match(tuple(entry.rule for entry in entries), item.app_id, item.title, item.body)
    if match is None or match.rule.name != item.rule_name:
        return None
    return next(entry.id for entry in entries if entry.rule is match.rule)


def dismiss_notification(
    store: NotificationStore, item: QueueItem, decision: Dismissal, *, now: int
) -> None:
    """Close a notification without a journal write, recording how."""
    store.skip(
        item.id,
        snapshot=item.review_snapshot,
        decision=decision,
        now=now,
        rule_id=deciding_rule_id(store, item),
    )


def _recent_changes(
    store: NotificationStore, *, now: int
) -> Iterator[tuple[QueueItem, RecentOutcomeChange]]:
    """Retained, selected, non-duplicate samples whose outcome or rule would differ."""
    store.check_clock(now)
    selected = set(store.selected_apps())
    rules: dict[str, tuple[Rule, ...]] = {}
    for item in store.items(("unmatched", "ignored"), with_content=True, newest_first=True):
        if item.app_id not in selected or not item.first_seen <= now < item.first_seen + SAMPLE_AGE:
            continue
        if item.app_id not in rules:
            rules[item.app_id] = tuple(entry.rule for entry in store.rules(item.app_id))
        outcome, rule_name = _outcome(
            first_match(rules[item.app_id], item.app_id, item.title, item.body)
        )
        if (outcome, rule_name) != (item.status, item.rule_name):
            before: Outcome = "ignored" if item.status == "ignored" else "unmatched"
            yield item, RecentOutcomeChange(item.id, outcome, rule_name, before)


def recent_outcome_changes(
    store: NotificationStore, *, now: int
) -> tuple[RecentOutcomeChange, ...]:
    """Say which recent samples the current rules would sort differently; write nothing."""
    return tuple(change for _, change in _recent_changes(store, now=now))


def preview_recent_re_evaluation(
    store: NotificationStore,
    ledger: Ledger | None,
    *,
    now: int,
    today: date,
    journal_id: str | None = None,
) -> tuple[RecentRulePreview, ...]:
    """Preview changed outcomes for retained, selected, non-duplicate samples."""
    return tuple(
        RecentRulePreview(
            item,
            preview_re_evaluation(store, item, ledger, today=today, journal_id=journal_id),
        )
        for item, _ in _recent_changes(store, now=now)
    )


class SharedHistoryIncomplete(LedgerError):
    """Some shared files are missing; saving needs the user's acknowledgement."""


class NotificationProcessedElsewhere(LedgerError):
    """Another install decided the notification while it was being reviewed."""


async def _check_shared_history(
    store: NotificationStore,
    sharing: NotificationSharing,
    item_id: int,
    *,
    acknowledged_incomplete: bool,
) -> None:
    status = await sharing.sync()
    if store.decided_elsewhere(item_id):
        raise NotificationProcessedElsewhere("notification_sharing_processed_elsewhere")
    if not status.complete and not acknowledged_incomplete:
        raise SharedHistoryIncomplete("notification_sharing_save_incomplete")


def journal_identity(journal: Journal) -> str:
    """Bind drafts to the exact selected Android document without storing its URI."""
    folder = journal.storage.folder
    if not isinstance(folder, AndroidFolder):
        raise ValueError("Notification imports require an Android journal.")
    identity = json.dumps([folder.uri, folder.filename], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(identity).hexdigest()


async def save_reviewed_notification(
    store: NotificationStore,
    item_id: int,
    journal: Journal,
    save: Callable[[], Awaitable[str | None]],
    *,
    snapshot: str,
    now: Callable[[], int] = lambda: int(time.time()),
    sharing: NotificationSharing | None = None,
    acknowledged_incomplete: bool = False,
) -> str | None:
    """Reserve one candidate and resolve it only after the journal save succeeds."""
    if not journal.ready or not journal.storage.loaded or journal.storage.draft != journal.source:
        raise LedgerError("Reload a valid journal first. Unsaved form input is retained.")
    if sharing is not None:
        # What another install has done by now must stop a second import.
        await _check_shared_history(
            store, sharing, item_id, acknowledged_incomplete=acknowledged_incomplete
        )
    identity = journal_identity(journal)
    item = next((entry for entry in store.items(("pending",)) if entry.id == item_id), None)
    rule_id = None if item is None else deciding_rule_id(store, item)
    store.begin_import(item_id, journal_id=identity, snapshot=snapshot)
    original = journal.source
    try:
        backup = await save()
    except (LedgerError, ConflictError):
        if (
            journal.ready
            and journal.storage.loaded
            and journal.source == original
            and journal.storage.draft == original
        ):
            store.finish_import(item_id, saved=False)
        raise
    store.finish_import(
        item_id,
        saved=True,
        now=now(),
        rule_id=rule_id,
        transaction=_imported_transaction(journal, original),
    )
    return backup


def _imported_transaction(journal: Journal, original: str) -> ImportedTransaction | None:
    """What the verified save appended. Without it the import cannot be undone."""
    try:
        appended = journal.appended_transaction(original)
    except Exception:
        # The journal is already written; failing here would only strand the record.
        logger.exception("An imported transaction could not be fingerprinted")
        return None
    if appended is None:
        logger.warning("An imported transaction could not be identified")
        return None
    return ImportedTransaction(appended[0], appended[1].isoformat())


async def resolve_reviewed_import(
    store: NotificationStore,
    item: QueueItem,
    journal: Journal,
    *,
    source_hash: str,
    saved: bool,
) -> None:
    """Resolve an uncertain save only against the reviewed, unchanged journal."""
    if not journal.ready or not journal.storage.loaded or journal.storage.draft != journal.source:
        raise LedgerError("Reload a valid journal first.")
    if item.status != "saving":
        raise NotificationStoreError("There is no unresolved import for this notification.")
    if item.journal_id != journal_identity(journal):
        raise NotificationJournalMismatch("Unresolved import targets another journal.")
    if (
        len(source_hash) != 64
        or hashlib.sha256(journal.source.encode("utf-8")).hexdigest() != source_hash
    ):
        raise NotificationStoreError("Journal changed; review it again.")
    if await journal.poll() or (
        not journal.ready
        or not journal.storage.loaded
        or journal.storage.draft != journal.source
        or hashlib.sha256(journal.source.encode("utf-8")).hexdigest() != source_hash
    ):
        raise NotificationStoreError("Journal changed; review it again.")
    store.finish_import(
        item.id,
        saved=saved,
        journal_id=item.journal_id,
        snapshot=item.review_snapshot,
        now=int(time.time()),
    )


def rules_evaluator(
    store: NotificationStore,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str | None,
) -> Callable[[IncomingNotification], Evaluation]:
    """Sort incoming notifications by each source app's current rules."""
    rules: dict[str, tuple[Rule, ...]] = {}

    def evaluate(item: IncomingNotification) -> Evaluation:
        if item.app_id not in rules:
            rules[item.app_id] = tuple(entry.rule for entry in store.rules(item.app_id))
        return _evaluate(
            rules[item.app_id],
            item.app_id,
            item.title,
            item.body,
            ledger,
            today=today,
            journal_id=journal_id,
        )[0]

    return evaluate


def refresh_stale_suggestions(
    store: NotificationStore,
    ledger: Ledger,
    *,
    today: date,
    journal_id: str,
    skip_ids: frozenset[int] = frozenset(),
) -> int:
    """Give suggestions made under older rules the current rules' result."""
    rules: dict[str, tuple[Rule, ...]] = {}

    def evaluate(app_id: str, title: str | None, body: str | None) -> Evaluation:
        if app_id not in rules:
            rules[app_id] = tuple(entry.rule for entry in store.rules(app_id))
        return _evaluate(
            rules[app_id], app_id, title, body, ledger, today=today, journal_id=journal_id
        )[0]

    return store.refresh_stale_suggestions(evaluate, journal_id=journal_id, skip_ids=skip_ids)


def resort_waiting_notifications(
    store: NotificationStore,
    ledger: Ledger | None,
    *,
    today: date,
    journal_id: str,
    skip_ids: frozenset[int] = frozenset(),
) -> int:
    """Sort what waits by the open folder's rules, after the folder brought other ones."""
    rules: dict[str, tuple[Rule, ...]] = {}

    def evaluate(app_id: str, title: str | None, body: str | None) -> Evaluation:
        if app_id not in rules:
            rules[app_id] = tuple(entry.rule for entry in store.rules(app_id))
        return _evaluate(
            rules[app_id], app_id, title, body, ledger, today=today, journal_id=journal_id
        )[0]

    return store.resort_waiting(evaluate, skip_ids=skip_ids)


def recover_old_notification(
    store: NotificationStore,
    item: IncomingNotification,
    ledger: Ledger | None,
    *,
    now: int,
    today: date,
    journal_id: str | None = None,
) -> int:
    """Retain one old notification the user has acknowledged as a possible duplicate."""
    return store.recover_old(
        item,
        now=now,
        confirm_possible_duplicate=True,
        evaluate=rules_evaluator(store, ledger, today=today, journal_id=journal_id),
    )


async def check_notifications(
    bridge: AndroidNotifications,
    store: NotificationStore,
    ledger: Ledger | None,
    *,
    now: int,
    today: date,
    journal_id: str | None = None,
    before_intake: Callable[[], None] = lambda: None,
) -> CheckResult:
    """Perform one explicit check; never write to the user's financial journal.

    `before_intake` runs once the visible notifications are read and before the
    first one is recorded, so a caller can settle writes it is still holding.
    A completed check also records which notifications are no longer in Android.
    """
    if store.mode() == "off":
        raise ValueError("Enable notification checking before checking.")
    selected = store.selected_apps()
    if not selected:
        raise ValueError("Select at least one source app before checking.")
    reading = await bridge.read(selected)
    notifications = reading.notifications
    before_intake()
    evaluate = rules_evaluator(store, ledger, today=today, journal_id=journal_id)
    results: list[IntakeResult] = [
        store.intake(item, now=now, source="manual", evaluate=evaluate) for item in notifications
    ]
    store.record_check(now, selected, reading.shown)
    return CheckResult(
        # A possible duplicate is a new card; a linked re-post is the same notification.
        recorded=results.count("recorded") + results.count("uncertain"),
        updated=results.count("updated"),
        changed=results.count("changed"),
        duplicates=results.count("duplicate") + results.count("reposted"),
        excluded=sum(results.count(kind) for kind in ("off", "unselected", "too_old", "empty")),
        older=results.count("too_old"),
        capacity=results.count("capacity"),
        skipped=reading.skipped,
    )


def capture_background_notification(
    store: NotificationStore,
    item: IncomingNotification,
    *,
    now: int,
    today: date,
) -> IntakeResult:
    """Evaluate one eligible listener event without opening or writing a journal."""

    evaluate = rules_evaluator(store, None, today=today, journal_id=None)
    return store.intake(item, now=now, source="background", evaluate=evaluate)
