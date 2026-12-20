import random
import re
import time
from datetime import date
from decimal import Decimal

import pytest

from app.domain.ledger import Account, Category, Ledger
from app.domain.notification_rules import (
    MAX_NOTIFICATION_LENGTH,
    NotificationRuleError,
    Pattern,
    Rule,
    TransactionMapping,
    Value,
    _amount_capture,
    _Capture,
    _currency_capture,
    _Wildcard,
    first_match,
    parse_amount,
    preview_transaction,
)


def test_ordered_rules_ignore_declines_before_suggesting_purchases() -> None:
    ignored = Rule(
        "Declined", "bank.app", "ignore", body=Pattern.parse("Payment {amount} declined")
    )
    purchase = Rule(
        "Purchase",
        "bank.app",
        "suggest",
        body=Pattern.parse("Paid {amount} {currency} at {payee}, card *1234"),
    )
    rules = (ignored, purchase)
    decline = first_match(rules, "bank.app", None, "Payment 12.34 EUR declined")
    assert decline is not None and decline.rule == ignored
    assert decline.captures == {"amount": "12.34 EUR"}
    match = first_match(rules, "bank.app", None, "Paid 12.34 EUR at Example Shop, card *1234")
    assert match is not None and match.rule == purchase
    assert match.captures == {"amount": "12.34", "currency": "EUR", "payee": "Example Shop"}
    assert first_match(rules, "other.app", None, "Payment 12.34 EUR declined") is None


def test_title_and_body_conditions_require_distinct_captures() -> None:
    with pytest.raises(NotificationRuleError, match="distinct"):
        Rule("Both", "bank", "suggest", Pattern.parse("{value}"), Pattern.parse("{value}"))
    rule = Rule("Both", "bank", "suggest", Pattern.parse("Card {card}"), Pattern.parse("{amount}"))
    assert first_match((rule,), "bank", "Card 1", None) is None
    match = first_match((rule,), "bank", "Card 1", "25")
    assert match is not None and match.captures == {"card": "1", "amount": "25"}


def test_disabled_and_overlapping_rules_use_first_enabled_match() -> None:
    pattern = Pattern.parse("{value}")
    disabled = Rule("Disabled", "bank", "ignore", body=pattern, enabled=False)
    first = Rule("First", "bank", "suggest", body=pattern)
    second = Rule("Second", "bank", "ignore", body=pattern)
    result = first_match((disabled, first, second), "bank", None, "message")
    assert result is not None and result.rule == first


def test_pattern_literal_braces_anchoring_and_size_limit() -> None:
    pattern = Pattern.parse("{{bank}} {amount} EUR")
    assert pattern.match("{bank} 5 EUR") == {"amount": "5"}
    assert pattern.match("Prefix {bank} 5 EUR") is None
    assert pattern.match("{bank} 5 EUR extra") is None
    assert pattern.match("{bank}  EUR") is None
    with pytest.raises(NotificationRuleError, match="size"):
        pattern.match("x" * (MAX_NOTIFICATION_LENGTH + 1))


def test_rule_preview_captures_optional_commission() -> None:
    ledger = Ledger(
        accounts=(Account("Assets:Bank:UAH", "Bank", ("UAH",), date(2020, 1, 1)),),
        categories=(Category("Expenses:Other", "Other", date(2020, 1, 1)),),
    )
    rule = Rule(
        "Payment",
        "bank.app",
        "suggest",
        body=Pattern.parse("Payment {amount}{currency}. Fee {fee}{fee_currency}. Date {date}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Bank:UAH"),
            category=Value("Expenses:Other"),
            fee=Value("fee", captured=True),
            fee_currency=Value("fee_currency", captured=True),
            fee_mode=Value("added"),
            date=Value("date", captured=True),
            date_format="%d.%m.%Y",
        ),
    )

    match = first_match(
        (rule,),
        "bank.app",
        None,
        "Payment 438UAH. Fee 4.38UAH. Date 01.12.2026",
    )
    assert match is not None
    draft = preview_transaction(match, ledger, today=date(2026, 12, 1))
    assert draft.amount == Decimal("438")
    assert draft.fee == Decimal("4.38")
    assert draft.fee_currency == "UAH"
    assert draft.fee_mode == "added"
    assert draft.errors == ()


def test_pattern_ignores_notification_line_wrapping_and_outer_whitespace() -> None:
    pattern = Pattern.parse("Transfer {amount}{currency} on {date} to external recipient")

    assert pattern.match(" \nTransfer  10.00 UAH\non 2026-12-01 to external   recipient\n ") == {
        "amount": "10.00",
        "currency": "UAH",
        "date": "2026-12-01",
    }


def test_pattern_wildcards_and_backtracking_match_a_synthetic_payment() -> None:
    body = (
        "Payment: Example Streaming 05.03.2026 13:45:00. "
        "Card ****0000. Sum 12.50EUR. Available 1000.00EUR. "
        "Details: example.test"
    )
    pattern = Pattern.parse("Payment: {payee} {date} {time}.*Sum {amount}{currency}.*")
    expected = {
        "payee": "Example Streaming",
        "date": "05.03.2026",
        "time": "13:45:00",
        "amount": "12.50",
        "currency": "EUR",
    }
    assert pattern.match(body) == expected
    assert pattern.match(body.replace("12.50EUR", "12.50 EUR")) == expected
    assert Pattern.parse("Payment: {code} {name} {date} {time}.*Sum {amount}EUR.*").match(body) == {
        "code": "Example",
        "name": "Streaming",
        "date": "05.03.2026",
        "time": "13:45:00",
        "amount": "12.50",
    }


@pytest.mark.parametrize(
    "source",
    ["", "{bad name}", "{unclosed", "extra}", "{a}{b}", "{a} and {a}", "{0}", "x" * 513],
)
def test_invalid_patterns_are_rejected(source: str) -> None:
    with pytest.raises(NotificationRuleError):
        Pattern.parse(source)


@pytest.mark.parametrize(
    ("text", "decimal", "group", "expected"),
    [
        ("1,234.56", ".", ",", Decimal("1234.56")),
        ("-1.234,56", ",", ".", Decimal("-1234.56")),
        ("+1 234,50", ",", " ", Decimal("1234.50")),
        ("12", ".", None, Decimal("12")),
        ("0,01", ",", None, Decimal("0.01")),
    ],
)
def test_explicit_amount_formats(
    text: str, decimal: str, group: str | None, expected: Decimal
) -> None:
    assert parse_amount(text, decimal_separator=decimal, grouping_separator=group) == expected


@pytest.mark.parametrize(
    ("text", "decimal", "group"),
    [
        ("1,23.45", ".", ","),
        ("1,234", ".", None),
        ("1.234", ".", ","),
        ("1.2.3", ".", ","),
        ("1.2", ".", "."),
        ("1e3", ".", None),
        ("9999999999999", ".", None),
        ("1.", ".", None),
    ],
)
def test_ambiguous_or_invalid_amounts_are_not_guessed(
    text: str, decimal: str, group: str | None
) -> None:
    with pytest.raises(NotificationRuleError):
        parse_amount(text, decimal_separator=decimal, grouping_separator=group)


def test_preview_maps_sample_without_writing_or_guessing() -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(Account("Assets:Bank", "Bank", ("EUR",), opened),),
        categories=(Category("Expenses:Food", "Food", opened),),
    )
    rule = Rule(
        "Card",
        "bank.app",
        "suggest",
        body=Pattern.parse("Paid {amount} {currency} at {payee} on {date}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Bank"),
            category=Value("Expenses:Food"),
            payee=Value("payee", captured=True),
            date=Value("date", captured=True),
            date_format="%d.%m.%Y",
            currency_symbols=(("€", "EUR"),),
        ),
    )
    match = first_match((rule,), "bank.app", None, "Paid 12.34 € at Example Shop on 20.11.2026")
    assert match is not None
    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))
    assert draft.errors == ()
    assert (draft.kind, draft.amount, draft.currency, draft.account, draft.category) == (
        "expense",
        Decimal("12.34"),
        "EUR",
        "Assets:Bank",
        "Expenses:Food",
    )
    assert draft.payee == "Example Shop"
    assert draft.date == date(2026, 11, 20)
    assert not ledger.transactions


def test_preview_reports_missing_and_unavailable_mappings() -> None:
    rule = Rule(
        "Card",
        "bank",
        "suggest",
        body=Pattern.parse("Paid {amount} {currency}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Missing"),
            category=Value("Expenses:Missing"),
            payee=Value("missing_capture", captured=True),
        ),
    )
    match = first_match((rule,), "bank", None, "Paid -5 $")
    assert match is not None
    draft = preview_transaction(match, Ledger(), today=date(2026, 11, 23))
    assert draft.amount is None and draft.currency is None and draft.date is None
    assert {field for field, _ in draft.errors} == {
        "amount",
        "currency",
        "date",
        "account",
        "category",
        "payee",
    }


def test_transfer_preview_checks_accounts_and_currency_without_guessing_destination() -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(accounts=(Account("Assets:Bank", "Bank", ("EUR",), opened),))
    rule = Rule(
        "Transfer",
        "bank",
        "suggest",
        body=Pattern.parse("{amount}"),
        mapping=TransactionMapping(
            kind=Value("transfer"),
            amount=Value("amount", captured=True),
            currency=Value("USD"),
            account=Value("Assets:Bank"),
            destination=Value("Assets:Bank"),
            date=Value("2026-11-20"),
        ),
    )
    match = first_match((rule,), "bank", None, "10.00")
    assert match is not None
    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))
    assert {field for field, _ in draft.errors} == {"account", "destination"}


def test_exchange_preview_requires_an_explicit_destination_amount() -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(
            Account("Assets:Euro", "Euro", ("EUR",), opened),
            Account("Assets:Dollar", "Dollar", ("USD",), opened),
        )
    )
    rule = Rule(
        "Exchange",
        "bank",
        "suggest",
        body=Pattern.parse("{amount}"),
        mapping=TransactionMapping(
            kind=Value("transfer"),
            amount=Value("amount", captured=True),
            currency=Value("EUR"),
            account=Value("Assets:Euro"),
            destination=Value("Assets:Dollar"),
            date=Value("2026-11-20"),
        ),
    )
    match = first_match((rule,), "bank", None, "10.00")
    assert match is not None
    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))
    assert draft.destination_amount is None
    assert {field for field, _ in draft.errors} == {"destination_amount"}


def _expense_preview(ledger: Ledger, currency: str, account: str = "Assets:Wallet"):  # noqa: ANN202
    rule = Rule(
        "Expense",
        "bank",
        "suggest",
        body=Pattern.parse("{amount}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value(currency),
            account=Value(account),
            category=Value("Expenses:Food"),
            date=Value("2026-11-20"),
        ),
    )
    match = first_match((rule,), "bank", None, "10.00")
    assert match is not None
    return preview_transaction(match, ledger, today=date(2026, 11, 23))


def test_preview_accepts_each_declared_currency_of_an_account_and_refuses_others() -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(
            Account("Assets:Wallet", "Wallet", ("EUR", "USD"), opened),
            Account("Assets:Any", "Any", (), opened),
        ),
        categories=(Category("Expenses:Food", "Food", opened),),
    )

    assert _expense_preview(ledger, "EUR").errors == ()
    assert _expense_preview(ledger, "USD").errors == ()
    assert {field for field, _ in _expense_preview(ledger, "GBP").errors} == {"account"}
    assert _expense_preview(ledger, "CHF", "Assets:Any").errors == ()


def test_exchange_preview_into_an_account_of_several_currencies_names_the_destination() -> None:
    opened = date(2020, 1, 1)
    ledger = Ledger(
        accounts=(
            Account("Assets:Euro", "Euro", ("EUR",), opened),
            Account("Assets:Wallet", "Wallet", ("USD", "GBP"), opened),
        )
    )
    rule = Rule(
        "Exchange",
        "bank",
        "suggest",
        body=Pattern.parse("{amount}"),
        mapping=TransactionMapping(
            kind=Value("transfer"),
            amount=Value("amount", captured=True),
            currency=Value("EUR"),
            account=Value("Assets:Euro"),
            destination=Value("Assets:Wallet"),
            date=Value("2026-11-20"),
        ),
    )
    match = first_match((rule,), "bank", None, "10.00")
    assert match is not None
    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))

    assert "destination" in {field for field, _ in draft.errors}


def test_invalid_rule_mapping_and_ignore_preview_are_rejected() -> None:
    with pytest.raises(NotificationRuleError, match="separators"):
        TransactionMapping(decimal_separator=".", grouping_separator=".")
    with pytest.raises(NotificationRuleError, match="unique"):
        TransactionMapping(currency_symbols=(("$", "USD"), ("$", "CAD")))
    rule = Rule("Ignore", "bank", "ignore", body=Pattern.parse("{body}"))
    match = first_match((rule,), "bank", None, "declined")
    assert match is not None
    with pytest.raises(NotificationRuleError, match="ignored"):
        preview_transaction(match, Ledger(), today=date(2026, 11, 23))


def _reference_match(pattern: Pattern, text: str) -> dict[str, str] | None:
    """Backtracking regex that the bounded matcher replaced, kept only as a test oracle."""
    expression: list[str] = []
    for index, token in enumerate(pattern.tokens):
        following = pattern.tokens[index + 1] if index + 1 < len(pattern.tokens) else None
        previous = pattern.tokens[index - 1] if index else None
        if isinstance(token, str):
            expression.extend(
                r"\s+" if part.isspace() else re.escape(part)
                for part in re.split(r"(\s+)", token)
                if part
            )
        elif isinstance(token, _Wildcard):
            expression.append(r"\..*?")
        else:
            normalized = token.name.casefold()
            if normalized in {"date", "occurred_date", "payment_date"}:
                quantifier = r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{2,4})"
            elif normalized in {"time", "occurred_time", "payment_time"}:
                quantifier = r"\d{1,2}:\d{2}(?::\d{2})?"
            elif (
                _amount_capture(token.name)
                and isinstance(following, _Capture)
                and _currency_capture(following.name)
            ):
                quantifier = r"[+-]?\d+(?:[., \u00a0\u202f]\d+)*"
            elif _currency_capture(token.name):
                quantifier = r"(?:[A-Za-z]{3}|[^\d\s.,]+)"
            else:
                quantifier = ".+?"
            prefix = (
                r"\s*"
                if isinstance(previous, _Capture)
                and _amount_capture(previous.name)
                and _currency_capture(token.name)
                else ""
            )
            expression.append(f"{prefix}(?P<{token.name}>{quantifier})")
    compiled = "".join(expression)
    candidates = (text, text.strip()) if text != text.strip() else (text,)
    for candidate in candidates:
        matched = re.fullmatch(compiled, candidate, flags=re.DOTALL)
        if matched is not None:
            return matched.groupdict()
    return None


_FUZZ_ALPHABET = "aEUR10 \n\t.,/-:+!$\u00a0\u202f\u00e9\u0661"
_FUZZ_PIECES = (
    "a",
    "ab",
    ".",
    ",",
    "/",
    "-",
    ":",
    " ",
    "  ",
    "a b",
    "!",
    "{{",
    "$",
    "EUR",
    ".*",
    ".*",
    "{x}",
    "{y}",
    "{z}",
    "{amount}{currency}",
    "{amount} {currency}",
    "{amount}",
    "{currency}",
    "{date}",
    "{time}",
    "{fee}{fee_currency}",
)
_FUZZ_AMOUNTS = (
    "12",
    "12.50",
    "1 234,50",
    "-3",
    "+1.5",
    "1\u00a0000",
    "1,2,3",
    "1 2 ",
    "\u0661\u0662",
)
_FUZZ_CURRENCIES = ("EUR", "$", "\u20ac", "z\u0142", "ab", "EURO", "E", "e1")
_FUZZ_DATES = ("2024-01-05", "5.1.24", "05/01/2024", "1.2.34567", "2024-1-5", "12.12.12")
_FUZZ_TIMES = ("9:05", "09:05:30", "9:05:3", "23:59:59")


def _fuzz_text(rng: random.Random, low: int, high: int) -> str:
    return "".join(rng.choice(_FUZZ_ALPHABET) for _ in range(rng.randint(low, high)))


def _fuzz_fill(rng: random.Random, token: object) -> str:
    if isinstance(token, str):
        return "".join(
            rng.choice((" ", "  ", "\n", "\u00a0", "\t")) if char.isspace() else char
            for char in token
        )
    if isinstance(token, _Wildcard):
        return "." + _fuzz_text(rng, 0, 4)
    assert isinstance(token, _Capture)
    name = token.name
    if name == "date":
        return rng.choice(_FUZZ_DATES)
    if name == "time":
        return rng.choice(_FUZZ_TIMES)
    if _amount_capture(name):
        return rng.choice(_FUZZ_AMOUNTS)
    if _currency_capture(name):
        return rng.choice(_FUZZ_CURRENCIES)
    return _fuzz_text(rng, 1, 5)


def _fuzz_sample(rng: random.Random, pattern: Pattern) -> str:
    chars = list("".join(_fuzz_fill(rng, token) for token in pattern.tokens))
    for _ in range(rng.choice((0, 0, 1, 2))):
        position = rng.randint(0, len(chars))
        action = rng.choice(("insert", "delete", "replace"))
        if action == "insert" or not chars:
            chars.insert(position, rng.choice(_FUZZ_ALPHABET))
        elif action == "delete":
            del chars[min(position, len(chars) - 1)]
        else:
            chars[min(position, len(chars) - 1)] = rng.choice(_FUZZ_ALPHABET)
    text = "".join(chars)
    if rng.random() < 0.3:
        text = rng.choice(("", " ", "\n", "\u00a0 ")) + text + rng.choice(("", " ", "\n", "\t"))
    return text


def test_bounded_matcher_returns_the_captures_of_the_backtracking_regex() -> None:
    rng = random.Random(54)
    matched = checked = 0
    while checked < 6000:
        source = "".join(rng.choice(_FUZZ_PIECES) for _ in range(rng.randint(1, 5)))
        try:
            pattern = Pattern.parse(source)
        except NotificationRuleError:
            continue
        for _ in range(4):
            text = _fuzz_sample(rng, pattern) if rng.random() < 0.8 else _fuzz_text(rng, 0, 24)
            expected = _reference_match(pattern, text)
            assert pattern.match(text) == expected, (source, text)
            checked += 1
            matched += expected is not None
    assert matched > checked // 5


@pytest.mark.parametrize(
    ("source", "text", "expected"),
    [
        ("{a} {b} {c} {d} {e}!", "x " * 40, None),
        ("{a} {b} {c} {d} {e}!", "x " * 60, None),
        ("{a} {b} {c} {d} {e}!", "x " * 80, None),
        (".*" * 8 + "!", "." * 60, None),
        ("{a} {b} {c} {d} {e} {f} {g} {h}!", "x " * 2048, None),
        (".*" * 256, "." * 4096, {}),
        (".*" * 256, "." * 255 + "x" * 3841, None),
        (".*" * 255 + "!", "." * 4096, None),
        (".*" * 255 + "!", "." * 4095 + "!", {}),
        ("a " * 256, "a " * 2048, None),
        ("a " * 256, "a " * 256, {}),
        ("{amount}{currency}", "1 " * 2048, None),
        ("{amount} {currency}", "1 " * 2048, None),
        (
            "{amount}{currency}",
            "1 " * 2046 + "1EUR",
            {"amount": "1 " * 2046 + "1", "currency": "EUR"},
        ),
        ("{amount}{currency}", "1" * 4093 + " EU", {"amount": "1" * 4093, "currency": "EU"}),
        ("{date} {time}", "1" * 4096, None),
        ("{x}.{y}.{z}.{date}", "." * 4096, None),
    ],
    ids=[
        "five-captures-80",
        "five-captures-120",
        "five-captures-160",
        "eight-wildcards",
        "eight-captures-4096",
        "wildcards-match",
        "wildcards-short-of-dots",
        "wildcards-missing-bang",
        "wildcards-bang",
        "words-mismatch",
        "words-match",
        "amount-currency-unmatched",
        "amount-space-currency-unmatched",
        "amount-currency-groups",
        "amount-digit-run",
        "date-time-digits",
        "capture-dots",
    ],
)
@pytest.mark.timeout(10)
def test_pathological_patterns_stay_bounded_at_the_supported_limits(
    source: str, text: str, expected: dict[str, str] | None
) -> None:
    pattern = Pattern.parse(source)
    variants = [text]
    if expected is None:
        variants.append("\n " + text[: MAX_NOTIFICATION_LENGTH - 4] + " \n")
    for variant in variants:
        started = time.perf_counter()
        assert pattern.match(variant) == expected
        assert time.perf_counter() - started < 1.0


@pytest.mark.timeout(10)
def test_full_size_notification_extracts_every_capture() -> None:
    pattern = Pattern.parse("Paid {amount} {currency} at {payee} on {date} {time}.*")
    payee = "p " * 1899 + "p"
    text = f"Paid 1 234,50 EUR at {payee} on 05.03.2026 13:45:00. Ref 1"
    text += "." * (MAX_NOTIFICATION_LENGTH - len(text))
    assert len(text) == MAX_NOTIFICATION_LENGTH
    started = time.perf_counter()
    assert pattern.match(text) == {
        "amount": "1 234,50",
        "currency": "EUR",
        "payee": payee,
        "date": "05.03.2026",
        "time": "13:45:00",
    }
    assert pattern.match(" \n" + text[:-4] + "\n ") is not None
    assert time.perf_counter() - started < 1.0


def _closing_rule(date_value: Value | None) -> Rule:
    return Rule(
        "Card",
        "bank.app",
        "suggest",
        body=Pattern.parse("Paid {amount} {currency} on {date}"),
        mapping=TransactionMapping(
            kind=Value("expense"),
            amount=Value("amount", captured=True),
            currency=Value("currency", captured=True),
            account=Value("Assets:Bank"),
            category=Value("Expenses:Food"),
            date=date_value,
            date_format="%d.%m.%Y",
            currency_symbols=(("€", "EUR"),),
        ),
    )


@pytest.mark.parametrize(
    ("sample", "unavailable"),
    [
        ("Paid 5 € on 01.11.2026", False),
        ("Paid 5 € on 02.11.2026", True),
    ],
)
def test_preview_refuses_accounts_and_categories_closed_before_the_date(
    sample: str, unavailable: bool
) -> None:
    closing = date(2026, 11, 1)
    ledger = Ledger(
        accounts=(Account("Assets:Bank", "Bank", ("EUR",), date(2020, 1, 1), closed=closing),),
        categories=(Category("Expenses:Food", "Food", date(2020, 1, 1), closed=closing),),
    )
    match = first_match((_closing_rule(Value("date", captured=True)),), "bank.app", None, sample)
    assert match is not None

    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))

    assert {field for field, _ in draft.errors} == (
        {"account", "category"} if unavailable else set()
    )
    assert all("not open on this date" in message for _, message in draft.errors)


def test_preview_without_a_date_judges_closing_against_today() -> None:
    ledger = Ledger(
        accounts=(
            Account("Assets:Bank", "Bank", ("EUR",), date(2020, 1, 1), closed=date(2026, 11, 1)),
        ),
        categories=(Category("Expenses:Food", "Food", date(2020, 1, 1)),),
    )
    match = first_match((_closing_rule(None),), "bank.app", None, "Paid 5 € on 02.11.2026")
    assert match is not None

    draft = preview_transaction(match, ledger, today=date(2026, 11, 23))

    assert ("account", "Account is not open on this date.") in draft.errors
