"""The accounting engine checks: their verdicts, their reproducibility and their reports.

The long comparison itself (`uv run inv engine-check`) is not a test. Synthetic journals only.
"""

import logging
import random
import sys
from collections import Counter
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from invoke.context import Context

import tasks
from tools import engine_check as checks
from tools.engine_check import Outcome, Result, Row


def row(account: str, number: str, cost: str | None = None) -> Row:
    return (
        "2026-01-02",
        account,
        "EUR",
        Decimal(number),
        Decimal(cost) if cost else None,
        "EUR" if cost else None,
    )


def result(*rows: Row, **fields: object) -> Result:
    return Result(rows=Counter(rows), **fields)  # type: ignore[arg-type]


SAME = (row("Assets:Cash", "-5"), row("Expenses:Food", "5"))


@pytest.fixture(autouse=True)
def quiet() -> Iterator[None]:
    before = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    yield
    # The checks switch logging off too; later tests in this process read the log.
    logging.disable(before)


def test_equal_postings_are_the_same() -> None:
    assert checks.classify_engine(result(*SAME), result(*SAME)).kind == "same"


def test_a_crash_is_a_failure_whatever_beancount_says() -> None:
    crashed = Result(crash="ValueError")
    assert checks.classify_engine(result(*SAME), crashed) == Outcome(
        "failure", "crash", "ValueError"
    )
    assert checks.classify_app(Result(errors={3}), crashed, False).kind == "failure"


def test_a_balance_that_differs_without_an_error_is_a_failure() -> None:
    other = result(row("Assets:Cash", "-6"), row("Expenses:Food", "6"))
    outcome = checks.classify_engine(result(*SAME), other)
    assert outcome.kind == "failure" and outcome.signature == "balances-differ"
    assert "Assets:Cash EUR: Beancount -5, engine -6" in outcome.detail


def test_a_check_that_passes_in_one_and_fails_in_the_other_is_a_failure() -> None:
    outcome = checks.classify_engine(result(*SAME, failed={7}), result(*SAME))
    assert outcome.kind == "failure" and outcome.signature == "balance-checks-differ"
    assert "[7]" in outcome.detail


def test_same_balances_with_other_postings_are_new_not_a_failure() -> None:
    # The same balance, written as two postings instead of one.
    split = result(row("Assets:Cash", "-5"), row("Expenses:Food", "2"), row("Expenses:Food", "3"))
    assert checks.classify_engine(result(*SAME), split) == Outcome("new", "postings-differ")


def test_lots_bought_on_one_day_may_be_sold_in_another_order() -> None:
    oracle = result(row("Assets:Broker", "-1", cost="3"), lots_same_day=True)
    found = result(row("Assets:Broker", "-1", cost="4"))
    assert checks.classify_engine(oracle, found) == Outcome("known", "lot-order")


def test_a_difference_in_lot_cost_without_same_day_lots_is_not_excused() -> None:
    oracle = result(row("Assets:Broker", "-1", cost="3"))
    found = result(row("Assets:Broker", "-1", cost="4"))
    assert checks.classify_engine(oracle, found).kind == "new"


def test_a_refusal_of_a_valid_journal_is_new_until_it_is_listed() -> None:
    refused = Result(errors={4}, refusal="parse-error")
    assert checks.classify_engine(result(*SAME), refused) == Outcome(
        "new", "refuses-valid-parse-error"
    )
    listed = Result(errors={4}, refusal="unsupported-syntax:number-too-large")
    assert checks.classify_engine(result(*SAME), listed).kind == "known"


def test_both_refusing_is_the_same_and_accepting_what_beancount_refuses_is_new() -> None:
    oracle = Result(errors={4}, kinds={"ReductionError"})
    assert checks.classify_engine(oracle, Result(errors={9})).kind == "same"
    outcome = checks.classify_engine(oracle, result(*SAME))
    assert outcome == Outcome("new", "accepts-invalid-ReductionError")


def test_textmoney_rules_are_known_only_for_generated_journals() -> None:
    refused = Result(errors={2}, refusal="cost-lots")
    assert checks.classify_app(result(*SAME), refused, hand_written=False).kind == "known"
    assert checks.classify_app(result(*SAME), refused, hand_written=True).kind == "new"


def test_refusal_wording_gives_a_stable_signature() -> None:
    message = "Line 12 (Transaction directive): Posting inference and cost lots require it."
    assert checks.refusal_signature(message) == "cost-lots"
    assert checks.refusal_signature("Line 3, column 4: Something odd 99. More") == "something odd"


def test_the_official_reading_separates_failed_checks_from_refusals() -> None:
    text = (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Income:Pay\n"
        '2026-01-02 * "x"\n  Assets:Cash 5 EUR\n  Income:Pay\n'
        "2026-01-03 balance Assets:Cash 9 EUR\n2026-01-03 balance Assets:Cash 0 USD\n"
    )
    found = checks.official(text)
    assert found.failed == {6} and found.errors == {7}
    assert found.balances == {("Assets:Cash", "EUR"): 5, ("Income:Pay", "EUR"): -5}


def test_both_readers_agree_on_a_plain_journal() -> None:
    text = (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"
        '2026-01-02 * "x"\n  Expenses:Food (10 / 4) EUR\n  Assets:Cash\n'
        "2026-01-03 balance Assets:Cash -2.5 EUR\n"
    )
    assert [outcome.kind for _, outcome in checks.check(text)] == ["same", "same"]


def test_both_readers_agree_on_a_last_line_of_spaces_with_no_line_break() -> None:
    text = (
        "2026-01-01 open Assets:Cash EUR\n2026-01-01 open Expenses:Food\n"
        '2026-01-08 * "Lunch"\n  Expenses:Food 5 EUR\n  Assets:Cash\n  '
    )
    assert [outcome.kind for _, outcome in checks.check(text)] == ["same", "same"]


def test_the_hand_written_journals_are_read_alike() -> None:
    journals = dict(checks.curated())
    assert len(journals) >= 10
    differences = {
        (name, where): outcome.label
        for name, text in journals.items()
        for where, outcome in checks.check(text, hand_written=True)
        if outcome.kind not in {"same", "known"}
    }
    assert differences == {}


def test_a_journal_is_rebuilt_from_its_seed_and_index_alone() -> None:
    assert checks.journal_at(134, 5) == checks.journal_at(134, 5)
    assert checks.journal_at(134, 5) != checks.journal_at(134, 6)
    assert checks.journal_at(1, 5) != checks.journal_at(134, 5)


def test_most_generated_journals_are_valid_before_they_are_edited() -> None:
    valid = [
        not checks.official(checks.generate(random.Random(f"test:{index}"))).errors
        for index in range(40)
    ]
    # The rest hold errors on purpose, such as a sale of lots that are not held.
    assert 0.4 < sum(valid) / len(valid) < 1


def test_a_reduced_journal_keeps_only_the_lines_that_show_the_difference() -> None:
    text = "\n".join(f"line {number}" for number in range(40))
    reduced = checks.reduce(
        text, lambda candidate: "line 13" in candidate and "line 29" in candidate
    )
    assert reduced.split("\n") == ["line 13", "line 29"]


def test_a_journal_with_windows_line_endings_is_reduced_to_whole_lines() -> None:
    text = "".join(f"line {number}\r\n" for number in range(20))
    seen: list[str] = []

    def still(candidate: str) -> bool:
        seen.append(candidate)
        return "line 13" in candidate

    assert checks.reduce(text, still) == "line 13"
    assert not any(candidate.endswith("\r") for candidate in seen)


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *arguments: str) -> int:
    monkeypatch.setattr(checks, "OUTPUT", tmp_path / "out")
    monkeypatch.setattr(sys, "argv", ["engine_check", "--workers", "1", *arguments])
    return checks.main()


def same_rewrite(base: str, rewritten: str) -> list[tuple[str, Outcome]]:
    return [(checks.HAND + "app", Outcome("same"))]


def test_a_run_without_differences_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "curated", lambda: iter(()))
    monkeypatch.setattr(
        checks, "check", lambda text, hand_written=False: [("engine", Outcome("same"))]
    )
    monkeypatch.setattr(checks, "check_rewrite", same_rewrite)
    assert run(monkeypatch, tmp_path, "--count", "60") == 0
    assert "PASS" in capsys.readouterr().out


def test_a_failure_fails_the_run_and_leaves_an_example_journal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "curated", lambda: iter(()))

    def verdict(text: str, hand_written: bool = False) -> list[tuple[str, Outcome]]:
        bad = '"Payee 3"' in text
        return [
            (
                "engine",
                Outcome("failure", "balances-differ", "Assets:Cash") if bad else Outcome("same"),
            )
        ]

    monkeypatch.setattr(checks, "check", verdict)
    monkeypatch.setattr(checks, "check_rewrite", same_rewrite)
    assert run(monkeypatch, tmp_path, "--count", "40") == 1
    shown = capsys.readouterr().out
    assert "FAIL" in shown and "balances-differ" in shown and "134:" in shown
    [example] = (tmp_path / "out").glob("failure-engine-balances-differ.beancount")
    assert '"Payee 3"' in example.read_text(encoding="utf-8")


def test_replay_prints_the_journal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(monkeypatch, tmp_path, "--replay", "134:5") == 0
    assert capsys.readouterr().out == checks.journal_at(134, 5)


def test_the_task_passes_its_options_to_the_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.engine_check(Context(), count=500, seed=9, workers=2)
    assert execute.call_args.args == (
        sys.executable,
        "-m",
        "tools.engine_check",
        "--count",
        "500",
        "--seed",
        "9",
        "--workers",
        "2",
    )
    assert "src" in execute.call_args.kwargs["env"]["PYTHONPATH"]


# --- hand-written forms -------------------------------------------------------------------

SMALL = (
    'option "operating_currency" "EUR"\n'
    "2026-01-01 open Assets:Cash EUR\n"
    "2026-01-01 open Expenses:Food\n"
    '; 2026-01-01 "a comment"\n'
    '** 2026-01-01 "a heading"\n'
    '2026-01-02 * "Cafe" "Lunch \\"here\\""\n'
    '  time: "09:30"\n'
    "  Expenses:Food 5 EUR\n"
    "  Assets:Cash\n"
    "2026-10-03 balance Assets:Cash -4 EUR\n"
)


def only(form: str, text: str = SMALL) -> str:
    return checks.rewrite(text, random.Random(1), [form])


def test_dates_lose_their_leading_zeros_and_comments_and_headings_stay() -> None:
    expected = (
        SMALL.replace("2026-01-01 open", "2026-1-1 open")
        .replace("2026-01-02 *", "2026-1-2 *")
        .replace("2026-10-03", "2026-10-3")
    )
    assert only("short-dates") == expected


def test_dates_are_written_with_slashes_and_may_be_short_too() -> None:
    expected = (
        SMALL.replace("2026-01-01 open", "2026/01/01 open")
        .replace("2026-01-02 *", "2026/01/02 *")
        .replace("2026-10-03", "2026/10/03")
    )
    assert only("slash-dates") == expected
    both = checks.rewrite(SMALL, random.Random(1), ["short-dates", "slash-dates"])
    assert "2026/1/2 * " in both and "2026/10/3 balance" in both


def test_a_date_inside_metadata_or_a_value_is_rewritten_too() -> None:
    text = '2026-01-05 custom "x" 2026-01-05 "2026-01-05"\n  since: 2026-01-05\n'
    assert only("short-dates", text) == (
        '2026-1-5 custom "x" 2026-1-5 "2026-01-05"\n  since: 2026-1-5\n'
    )


def test_the_operating_currency_is_written_in_lowercase_and_nothing_else() -> None:
    assert only("lowercase-currency") == SMALL.replace(
        '"operating_currency" "EUR"', '"operating_currency" "eur"'
    )


def test_line_endings_become_windows_ones_once() -> None:
    assert only("crlf") == SMALL.replace("\n", "\r\n")
    assert only("crlf", only("crlf")) == only("crlf")


def test_a_heading_goes_on_the_first_line_unless_that_would_break_the_journal() -> None:
    written = {checks.rewrite(SMALL, random.Random(n), ["heading"]) for n in range(40)}
    assert written == {f"{heading}\n{SMALL}" for heading in checks.HEADINGS}
    for indented in ("  ; note\n" + SMALL, "\t\n" + SMALL):
        assert only("heading", indented) == indented


def test_a_backslash_is_put_only_before_a_character_it_leaves_as_written() -> None:
    letters = "abcdefghijklmnopqrstuvwxyz"
    text = f'2026-01-01 note Assets:Cash "{letters} {letters.upper()} 0123456789 é \\" \\\\"\n'
    seen = set()
    for n in range(400):
        written = checks.rewrite(text, random.Random(n), ["backslashes"])
        at = next(i for i, (a, b) in enumerate(zip(written, text, strict=False)) if a != b)
        assert written[:at] + written[at + 1 :] == text
        seen.add(written[at + 1])
    assert "q" in seen and "é" in seen
    assert not seen & set('01234567uvxbfnrt"\\')


def test_text_without_an_ordinary_character_gets_no_backslash() -> None:
    text = '2026-01-01 open Assets:Cash EUR\n  time: "01:23"\n'
    assert only("backslashes", text) == text


@pytest.mark.parametrize("form", list(checks.FORMS))
def test_each_form_of_a_small_journal_is_read_like_the_original(form: str) -> None:
    written = only(form)

    assert written != SMALL
    assert [(where, outcome.label) for where, outcome in checks.check_rewrite(SMALL, written)] == [
        ("hand-written rewrite", "same"),
        ("hand-written engine", "same"),
        ("hand-written app", "same"),
    ]


def test_the_forms_keep_the_meaning_of_generated_journals() -> None:
    for index in range(30):
        base, written = checks.hand_journal_at(134, index)
        before, after = checks.official(base), checks.official(written)
        added = written.count("\n") - base.count("\n")
        assert checks.classify_rewrite(before, after, added) == Outcome("same"), index


def test_a_random_choice_of_forms_is_never_empty_and_reaches_every_form() -> None:
    written = [checks.rewrite(SMALL, random.Random(n)) for n in range(200)]

    assert SMALL not in written
    assert any("\r\n" in text for text in written)
    assert any(text.startswith(checks.HEADINGS) for text in written)
    assert any("2026/1/2 " in text for text in written)
    assert any('"eur"' in text for text in written)


def test_a_rewrite_beancount_reads_differently_is_a_failure() -> None:
    before = result(*SAME, failed={7})
    assert checks.classify_rewrite(before, result(*SAME, failed={8}), 1) == Outcome("same")
    assert checks.classify_rewrite(before, result(*SAME, failed={7}), 1) == Outcome(
        "failure", "meaning-changed", "balance checks"
    )
    other = result(row("Assets:Cash", "-6"), failed={7}, errors={2}, kinds={"ParserError"})
    assert checks.classify_rewrite(before, other, 0) == Outcome(
        "failure", "meaning-changed", "verdict, postings"
    )


def test_a_reader_that_refuses_only_the_rewritten_journal_is_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(checks, "app", lambda text: Result(errors={1}, refusal="parse-error"))

    outcomes = dict(checks.check_rewrite(SMALL, only("heading")))

    assert outcomes["hand-written app"] == Outcome("new", "refuses-valid-parse-error")


def test_a_journal_beancount_cannot_read_is_skipped_in_every_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(text: str) -> Result:
        raise ValueError

    monkeypatch.setattr(checks, "official", broken)

    assert {outcome.label for _, outcome in checks.check_rewrite(SMALL, only("crlf"))} == {
        "skipped: beancount-ValueError"
    }


def test_a_rewrite_beancount_can_no_longer_read_is_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = checks.official

    def broken(text: str) -> Result:
        if "\r\n" in text:
            raise ValueError
        return original(text)

    monkeypatch.setattr(checks, "official", broken)

    assert checks.check_rewrite(SMALL, only("crlf")) == [
        (
            "hand-written rewrite",
            Outcome("failure", "meaning-changed", "Beancount raises ValueError"),
        )
    ]


@pytest.mark.parametrize("where", ["rewrite", "app"])
def test_the_hand_written_pass_is_reported_apart_and_its_example_can_be_replayed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    monkeypatch.setattr(checks, "curated", lambda: iter(()))
    monkeypatch.setattr(
        checks, "check", lambda text, hand_written=False: [("app", Outcome("same"))]
    )
    bad = Outcome("failure", "crash" if where == "app" else "meaning-changed")
    monkeypatch.setattr(
        checks,
        "check_rewrite",
        lambda base, rewritten: [
            (checks.HAND + where, bad if "\r\n" in rewritten else Outcome("same"))
        ],
    )

    assert run(monkeypatch, tmp_path, "--count", "10") == 1

    shown = capsys.readouterr().out
    assert f"hand-written {where}:\n" in shown and "first seen in 134:" in shown
    assert shown.split("first seen in ")[1].split(")")[0].endswith(":hand")
    [example] = (tmp_path / "out").glob(f"failure-hand-written-{where}-*.beancount")
    written = example.read_bytes()
    assert b"\r\n" in written and b"\r\r" not in written


def test_replay_prints_the_hand_written_journal_byte_for_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    index = next(n for n in range(50) if "\r\n" in checks.hand_journal_at(134, n)[1])

    assert run(monkeypatch, tmp_path, "--replay", f"134:{index}:hand") == 0

    assert capsys.readouterr().out == checks.hand_journal_at(134, index)[1]
    assert checks.hand_journal_at(134, index) == checks.hand_journal_at(134, index)
    assert checks.hand_journal_at(134, index)[0].startswith(checks.journal_at(134, index))


def test_an_unknown_journal_name_is_refused() -> None:
    with pytest.raises(ValueError, match="SEED:INDEX"):
        checks.journal_named("134:5:other")
