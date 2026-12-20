"""The accounting engine checks: their verdicts, their reproducibility and their reports.

The long comparison itself (`uv run inv engine-check`) is not a test. Synthetic journals only.
"""

import logging
import sys
from collections import Counter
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
def quiet() -> None:
    logging.disable(logging.CRITICAL)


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
    import random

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


def run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *arguments: str) -> int:
    monkeypatch.setattr(checks, "OUTPUT", tmp_path / "out")
    monkeypatch.setattr(sys, "argv", ["engine_check", "--workers", "1", *arguments])
    return checks.main()


def test_a_run_without_differences_passes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(checks, "curated", lambda: iter(()))
    monkeypatch.setattr(
        checks, "check", lambda text, hand_written=False: [("engine", Outcome("same"))]
    )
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
