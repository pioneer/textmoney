import asyncio
import json
from dataclasses import replace
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import httpx
import pytest

import app.ui.notification_ai as notification_ai_ui
from app.domain.ledger import Ledger
from app.domain.notification_rules import Pattern, Rule, first_match, preview_transaction
from app.infrastructure.ai import AIError, AIService, AISettings, Capability, Model, Provider
from app.infrastructure.notification_ai import draft_notification_rule, rule_instructions
from app.infrastructure.notification_store import IncomingNotification
from app.infrastructure.preferences import DesktopPreferences
from app.ui.notification_ai import NotificationAIConsent


class Credentials:
    async def get(self, key: str) -> str:
        return "test-key"

    async def contains_key(self, key: str) -> bool:
        return True

    async def set(self, key: str, value: str) -> None:
        pass

    async def remove(self, key: str) -> None:
        pass


def test_ai_draft_requires_confirmation_and_returns_disabled_rule(tmp_path) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/responses"
        request_body = json.loads(request.content)
        requests.append(request_body)
        response = {
            "name": "Declined payments",
            "action": "ignore",
            "title": None,
            "body": "Payment {amount} declined",
            "mapping": None,
        }
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(response)}],
                    }
                ]
            },
        )

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError, match="notification_consent_required"):
            await draft_notification_rule(
                service,
                app_id="bank.app",
                title="Bank",
                body="Payment 5 EUR declined",
                confirmed=False,
                expected_model_id="openai:gpt-5.4-mini",
            )
        assert not requests
        with pytest.raises(AIError, match="ai_model_changed"):
            await draft_notification_rule(
                service,
                app_id="bank.app",
                title="Bank",
                body="Payment 5 EUR declined",
                confirmed=True,
                expected_model_id="openai:another-model",
            )
        assert not requests
        rule = await draft_notification_rule(
            service,
            app_id="bank.app",
            title="Bank",
            body="Payment 5 EUR declined",
            confirmed=True,
            expected_model_id="openai:gpt-5.4-mini",
            currencies=("UAH", "USD"),
        )
        assert rule.name == "Declined payments" and not rule.enabled and rule.app_id == "bank.app"
        assert rule.action == "ignore"
        assert requests[0]["store"] is False
        assert json.loads(requests[0]["input"][1]["content"][0]["text"]) == {
            "title": "Bank",
            "body": "Payment 5 EUR declined",
        }
        assert "bank.app" not in json.dumps(requests[0])
        instructions = requests[0]["input"][0]["content"][0]["text"]
        assert "UAH, USD" in instructions
        assert "optional spaces" in instructions
        assert "passive evidence" in instructions
        assert "provider-, bank-," in instructions
        assert "English (en)" in instructions
        assert "EXAMPLE BANK" not in instructions and "EXAMPLE_P2P" not in instructions

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("language", "name"),
    [("en", "English"), ("uk", "Українська"), ("ru", "Русский")],
)
def test_ai_rule_prompt_uses_the_active_interface_language_for_the_name(
    tmp_path, language: str, name: str
) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        response = {
            "name": "Declined payments",
            "action": "ignore",
            "title": None,
            "body": "Payment {amount} declined",
            "mapping": None,
        }
        return httpx.Response(
            200,
            json={
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(response)}],
                    }
                ]
            },
        )

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        rule = await draft_notification_rule(
            service,
            app_id="bank.app",
            title="Bank",
            body="Payment 5 EUR declined",
            confirmed=True,
            expected_model_id="openai:gpt-5.4-mini",
            currencies=("UAH",),
            language=language,
        )
        assert rule.name == "Declined payments"
        assert rule.body is not None and rule.body.source == "Payment {amount} declined"

    asyncio.run(exercise())
    instructions = requests[0]["input"][0]["content"][0]["text"]
    assert f"{name} ({language})" in instructions
    assert "Only the name follows that language" in instructions
    assert "UAH" in instructions
    assert json.loads(requests[0]["input"][1]["content"][0]["text"]) == {
        "title": "Bank",
        "body": "Payment 5 EUR declined",
    }


@pytest.mark.parametrize(
    "answer",
    [
        "not json",
        '{"name":"X","name":"Y","action":"ignore","title":"{x}","body":null,"mapping":null}',
        json.dumps(
            {"name": "X", "action": "ignore", "title": "{x}{y}", "body": None, "mapping": None}
        ),
        json.dumps(
            {
                "name": "X",
                "action": "ignore",
                "title": "{x}",
                "body": None,
                "mapping": None,
                "app_id": "other",
            }
        ),
        json.dumps(
            {
                "name": "X",
                "action": "ignore",
                "title": None,
                "body": "does not match",
                "mapping": None,
            }
        ),
    ],
)
def test_ai_invalid_rules_are_rejected_without_changing_configuration(
    tmp_path, answer: str
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": answer}]}
                ]
            },
        )

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError) as exc:
            await draft_notification_rule(
                service,
                app_id="bank.app",
                title=None,
                body="declined",
                confirmed=True,
                expected_model_id="openai:gpt-5.4-mini",
                currencies=(),
            )
        assert exc.value.code.startswith("notification_ai_")
        assert await settings.selection(Capability.NOTIFICATION_RULE) == "openai:gpt-5.4-mini"
        assert await settings.selection(Capability.UNDERSTAND) == ""

    asyncio.run(exercise())


def _draft_from_reply(
    tmp_path, body: str, pattern: str, date_format: str, mapped: dict[str, str]
) -> Rule:
    """Draft a rule from a synthetic model reply that maps `mapped` fields to captures."""
    captures = {"amount": "amount", "currency": "currency", **mapped}
    reply = {
        "name": "Synthetic payment",
        "action": "suggest",
        "title": None,
        "body": pattern,
        "mapping": {
            "fields": {
                "kind": {"text": "expense", "captured": False},
                **{field: {"text": name, "captured": True} for field, name in captures.items()},
            },
            "decimal_separator": ".",
            "grouping_separator": None,
            "date_format": date_format,
            "currency_symbols": [],
        },
    }
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        content = [{"type": "output_text", "text": json.dumps(reply)}]
        return httpx.Response(200, json={"output": [{"type": "message", "content": content}]})

    async def exercise() -> Rule:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        return await draft_notification_rule(
            AIService(settings, transport=httpx.MockTransport(handle)),
            app_id="bank.app",
            title=None,
            body=body,
            confirmed=True,
            expected_model_id="openai:gpt-5.4-mini",
        )

    return asyncio.run(exercise())


def test_ai_rule_instructions_ask_for_separate_date_and_time() -> None:
    instructions = " ".join(rule_instructions((), None).split())

    assert "Capture a date and a time separately, never together as one value." in instructions
    assert "{date} {time}, {date}, {time} or {date}T{time}" in instructions
    assert "When only one of them is present, map only that field" in instructions
    assert "with a month name, without a year, with AM or PM or with a time zone" in instructions
    # Merchants and other text still get the broad capture; dates and times no longer do.
    assert "For all other text, use the broadest useful capture" in instructions


@pytest.mark.parametrize(
    ("body", "pattern", "date_format", "mapped", "expected"),
    [
        (
            "Paid 9.50 EUR at 2026-11-20 10:15",
            "Paid {amount} {currency} at {date} {time}",
            "%Y-%m-%d",
            {"date": "date", "time": "time"},
            (date(2026, 11, 20), "10:15"),
        ),
        (
            "Paid 9.50 EUR on 20.11.2026, 10:15",
            "Paid {amount} {currency} on {date}, {time}",
            "%d.%m.%Y",
            {"date": "date", "time": "time"},
            (date(2026, 11, 20), "10:15"),
        ),
        (
            "Paid 9.50 EUR at 2026-11-20T10:15",
            "Paid {amount} {currency} at {date}T{time}",
            "%Y-%m-%d",
            {"date": "date", "time": "time"},
            (date(2026, 11, 20), "10:15"),
        ),
        (
            "Paid 9.50 EUR on 2026-11-20",
            "Paid {amount} {currency} on {date}",
            "%Y-%m-%d",
            {"date": "date"},
            (date(2026, 11, 20), None),
        ),
        (
            "Paid 9.50 EUR at 10:15",
            "Paid {amount} {currency} at {time}",
            "%Y-%m-%d",
            {"time": "time"},
            (None, "10:15"),
        ),
        (
            "Paid 9.50 EUR on 20 Nov 10:15",
            "Paid {amount} {currency} on {date_text} {time}",
            "%Y-%m-%d",
            {"time": "time"},
            (None, "10:15"),
        ),
        (
            "Paid 9.50 EUR on 2026-11-20 09:15 PM",
            "Paid {amount} {currency} on {date} {time_text}",
            "%Y-%m-%d",
            {"date": "date"},
            (date(2026, 11, 20), None),
        ),
        (
            "Paid 9.50 EUR on 20 Nov 9:15 PM",
            "Paid {amount} {currency} on {date_time_text}",
            "%Y-%m-%d",
            {},
            (None, None),
        ),
    ],
    ids=["space", "comma", "iso", "date-only", "time-only", "month-name", "pm", "neither"],
)
def test_ai_draft_fills_date_and_time_from_separate_captures(
    tmp_path,
    body: str,
    pattern: str,
    date_format: str,
    mapped: dict[str, str],
    expected: tuple[date | None, str | None],
) -> None:
    rule = _draft_from_reply(tmp_path, body, pattern, date_format, mapped)

    match = first_match((replace(rule, enabled=True),), "bank.app", None, body)
    assert match is not None
    draft = preview_transaction(match, Ledger(), today=date(2026, 11, 23))
    assert (draft.date, draft.time) == expected
    # An unset date is left for the review; nothing is reported as misread.
    problems = [error for error in draft.errors if error[0] in ("date", "time")]
    assert problems == ([] if expected[0] else [("date", "Required for import.")])


def test_ai_draft_naming_an_unreadable_date_date_is_refused(tmp_path) -> None:
    with pytest.raises(AIError, match="notification_ai_sample_mismatch"):
        _draft_from_reply(
            tmp_path,
            "Paid 9.50 EUR on 20 Nov 10:15",
            "Paid {amount} {currency} on {date} {time}",
            "%Y-%m-%d",
            {"date": "date", "time": "time"},
        )


def test_ai_provider_failure_does_not_fall_back(tmp_path) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429)

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError, match="provider_rate_limit") as exc:
            await draft_notification_rule(
                service,
                app_id="bank.app",
                title="Bank",
                body="Paid",
                confirmed=True,
                expected_model_id="openai:gpt-5.4-mini",
            )
        assert exc.value.provider == Provider.OPENAI and calls == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("provider", "response"),
    [
        (
            Provider.OPENAI,
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "JSON"}]}]},
        ),
        (
            Provider.XAI,
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "JSON"}]}]},
        ),
        (Provider.ANTHROPIC, {"content": [{"type": "text", "text": "JSON"}]}),
        (
            Provider.GEMINI,
            {"candidates": [{"content": {"parts": [{"text": "JSON"}]}}]},
        ),
        (Provider.MISTRAL, {"choices": [{"message": {"content": "JSON"}}]}),
        (Provider.DEEPSEEK, {"choices": [{"message": {"content": "JSON"}}]}),
    ],
)
def test_ai_rule_drafting_supports_every_text_provider(
    tmp_path, provider: Provider, response: dict
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())
    model = next(model for model in ai_models(provider))
    proposed = {
        "name": "Card payment",
        "action": "suggest",
        "body": "Payment {amount}{currency}. Fee {fee}{fee_currency}",
        "mapping": {
            "fields": {
                "kind": {"text": "expense", "captured": False},
                "amount": {"text": "{amount}", "captured": True},
                "currency": {"text": "{currency}", "captured": True},
                "fee": {"text": "fee", "captured": True},
                "fee_currency": {"text": "fee_currency", "captured": True},
                "fee_mode": {"text": "added", "captured": False},
                "provider_specific_fee": {"text": "1", "captured": False},
            },
        },
    }
    encoded = json.dumps(proposed)

    def replace_json(value: object) -> object:
        if value == "JSON":
            return f"```json\n{encoded}\n```"
        if isinstance(value, dict):
            return {key: replace_json(item) for key, item in value.items()}
        if isinstance(value, list):
            return [replace_json(item) for item in value]
        return value

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=replace_json(response))

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, model.id)
        service = AIService(settings, transport=httpx.MockTransport(handle))
        rule = await draft_notification_rule(
            service,
            app_id="bank.app",
            title=None,
            body="Payment 5EUR. Fee 0.25EUR",
            confirmed=True,
            expected_model_id=model.id,
        )
        assert rule.name == "Card payment"
        assert rule.action == "suggest"
        assert rule.title is None
        assert rule.mapping is not None
        assert rule.mapping.amount is not None
        assert rule.mapping.amount.text == "amount"
        assert rule.mapping.amount.captured
        assert rule.mapping.fee is not None and rule.mapping.fee.text == "fee"
        assert rule.mapping.fee_currency is not None and rule.mapping.fee_currency.captured
        assert rule.mapping.fee_mode is not None and rule.mapping.fee_mode.text == "added"

    asyncio.run(exercise())


def ai_models(provider: Provider) -> tuple[Model, ...]:
    from app.infrastructure.ai import MODELS

    return tuple(
        model for model in MODELS[Capability.NOTIFICATION_RULE] if model.provider == provider
    )


def test_ai_dialog_sends_only_edited_sample_after_explicit_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule = Rule("Draft", "bank.app", "ignore", body=Pattern("Declined"), enabled=False)
    send = AsyncMock(return_value=rule)
    monkeypatch.setattr(notification_ai_ui, "draft_notification_rule", send)
    page = MagicMock(spec=ft.Page)
    callback = MagicMock()
    language = ["en"]
    dialog = NotificationAIConsent(
        page,
        lambda key, **values: key,
        MagicMock(spec=AIService),
        Model(Provider.OPENAI, "gpt-5.4-mini"),
        "bank.app",
        title="Bank",
        body="Private value",
        on_draft=callback,
        currencies=("UAH", "usd", "UAH", "EURO", "USD"),
        language=lambda: language[0],
    )
    send.assert_not_awaited()
    dialog.title.value = " Bank "
    dialog.body.value = " Redacted \n"
    language[0] = "uk"
    asyncio.run(dialog._send(MagicMock()))
    send.assert_awaited_once_with(
        dialog.service,
        app_id="bank.app",
        title="Bank",
        body="Redacted",
        confirmed=True,
        expected_model_id="openai:gpt-5.4-mini",
        currencies=("UAH", "USD"),
        language="en",
    )
    callback.assert_called_once_with(rule, "Bank", "Redacted")
    page.pop_dialog.assert_called_once()


def test_ai_dialog_can_select_an_available_notification() -> None:
    dialog = NotificationAIConsent(
        MagicMock(spec=ft.Page),
        lambda key, **values: key,
        MagicMock(spec=AIService),
        Model(Provider.ANTHROPIC, "claude-sonnet-5-5"),
        "bank.app",
        title=None,
        body=None,
        on_draft=MagicMock(),
        samples=(
            IncomingNotification(
                "bank.app",
                "key",
                100,
                "v1",
                "Example Bank online",
                "Payment: Merchant. Sum 130.00EUR.",
            ),
        ),
    )
    assert dialog.sample_choice.visible
    dialog.sample_choice.value = "0"
    dialog._sample_selected(MagicMock())
    assert dialog.title.value == "Example Bank online"
    assert dialog.body.value == "Payment: Merchant. Sum 130.00EUR."


def test_ai_dialog_preselects_the_notification_it_was_started_from() -> None:
    first = IncomingNotification(
        "bank.app", "one", 100, "v1", "Synthetic sender", "Synthetic first body"
    )
    second = IncomingNotification(
        "bank.app", "two", 200, "v1", "Synthetic sender two", "Synthetic second body"
    )
    dialog = NotificationAIConsent(
        MagicMock(spec=ft.Page),
        lambda key, **values: key,
        MagicMock(spec=AIService),
        Model(Provider.ANTHROPIC, "claude-sonnet-5-5"),
        "bank.app",
        title=first.title,
        body=first.body,
        on_draft=MagicMock(),
        samples=(first, second),
    )

    assert dialog.origin == "0"
    assert dialog.sample_choice.value == "0"
    assert dialog.sample_choice.label == "notification_rule_sample_choice"
    assert dialog.sample_choice.helper_text == "notification_rule_source_origin"

    dialog.sample_choice.value = "1"
    dialog._sample_selected(MagicMock())
    assert (dialog.title.value, dialog.body.value) == (second.title, second.body)
    assert dialog.sample_choice.helper_text == "notification_rule_source_saved"

    dialog.body.value = "Synthetic second body, edited"
    dialog._sample_edited(MagicMock())
    assert dialog.sample_choice.value == ""
    assert dialog.sample_choice.helper_text == "notification_rule_source_own"
    assert dialog.body.value == "Synthetic second body, edited"


def test_ai_dialog_treats_unknown_text_as_the_users_own() -> None:
    sample = IncomingNotification(
        "bank.app", "one", 100, "v1", "Synthetic sender", "Synthetic saved body"
    )
    dialog = NotificationAIConsent(
        MagicMock(spec=ft.Page),
        lambda key, **values: key,
        MagicMock(spec=AIService),
        Model(Provider.ANTHROPIC, "claude-sonnet-5-5"),
        "bank.app",
        title="Synthetic typed title",
        body="Synthetic typed body",
        on_draft=MagicMock(),
        samples=(sample,),
    )

    assert dialog.origin is None
    assert dialog.sample_choice.value == ""
    assert dialog.sample_choice.helper_text == "notification_rule_source_own"


def test_ai_dialog_failure_keeps_sample_and_cancel_stops_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send = AsyncMock(side_effect=AIError("provider_refusal", provider=Provider.OPENAI))
    monkeypatch.setattr(notification_ai_ui, "draft_notification_rule", send)
    page = MagicMock(spec=ft.Page)
    callback = MagicMock()
    dialog = NotificationAIConsent(
        page,
        lambda key, **values: key,
        MagicMock(spec=AIService),
        Model(Provider.OPENAI, "gpt-5.4-mini"),
        "bank.app",
        title=None,
        body="Redacted",
        on_draft=callback,
    )
    asyncio.run(dialog._send(MagicMock()))
    assert dialog.status.value == ("notification_ai_refused\nnotification_ai_error_code")
    assert dialog.body.value == "Redacted"
    callback.assert_not_called()
    page.pop_dialog.assert_not_called()

    async def cancel_request() -> None:
        started = asyncio.Event()

        async def pending(*args: object, **kwargs: object) -> Rule:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("Cancelled request resumed")

        monkeypatch.setattr(notification_ai_ui, "draft_notification_rule", pending)
        task = asyncio.create_task(dialog._send(MagicMock()))
        await started.wait()
        await dialog._cancel(MagicMock())
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_request())
    callback.assert_not_called()
    assert dialog.body.value == "Redacted"


def _ignore_answer() -> httpx.Response:
    answer = {"name": "Declined", "action": "ignore", "body": "Payment declined"}
    return httpx.Response(
        200,
        json={
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(answer)}],
                }
            ]
        },
    )


def _consent(service: AIService, **kwargs: object) -> NotificationAIConsent:
    options: dict = {
        "title": None,
        "body": "Payment declined",
        "on_draft": MagicMock(),
        "currencies": ("UAH", "USD"),
        "language": lambda: "uk",
    }
    options.update(kwargs)
    return NotificationAIConsent(
        MagicMock(spec=ft.Page),
        lambda key, **values: " ".join([key, *map(str, values.values())]),
        service,
        Model(Provider.OPENAI, "gpt-5.4-mini"),
        "bank.app",
        **options,
    )


@pytest.mark.parametrize(
    ("currencies", "language", "currency_marker", "language_marker"),
    [
        (("UAH",), "en", True, True),
        ((), "en", False, True),
        (("UAH",), None, True, False),
        ((), None, False, False),
    ],
)
def test_ai_rule_request_can_leave_each_context_item_out(
    tmp_path,
    currencies: tuple[str, ...],
    language: str | None,
    currency_marker: bool,
    language_marker: bool,
) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return _ignore_answer()

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        await draft_notification_rule(
            service,
            app_id="bank.app",
            title=None,
            body="Payment declined",
            confirmed=True,
            expected_model_id="openai:gpt-5.4-mini",
            currencies=currencies,
            language=language,
        )

    asyncio.run(exercise())
    instructions = requests[0]["input"][0]["content"][0]["text"]
    assert ("operating currencies" in instructions) is currency_marker
    assert ("interface language" in instructions) is language_marker
    assert ("English (en)" in instructions) is language_marker


def test_ai_dialog_has_no_context_or_instruction_controls() -> None:
    dialog = _consent(MagicMock(spec=AIService))

    for attribute in (
        "currencies_row",
        "language_row",
        "send_currencies",
        "send_language",
        "instructions",
        "instructions_section",
    ):
        assert not hasattr(dialog, attribute)
    assert not any(
        isinstance(control, (ft.Checkbox, ft.ExpansionTile, ft.ListTile))
        for control in dialog.form.controls
    )


def test_ai_dialog_sends_currencies_and_language_without_choices(tmp_path) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return _ignore_answer()

    dialog = _consent(AIService(settings, transport=httpx.MockTransport(handle)))
    assert dialog.currencies == ("UAH", "USD")
    assert dialog.language == "uk"
    assert not requests

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        await dialog._send(MagicMock())

    asyncio.run(exercise())
    assert len(requests) == 1
    instructions, sample = (item["content"][0]["text"] for item in requests[0]["input"])
    assert "UAH, USD" in instructions
    assert "Українська (uk)" in instructions
    assert "Only the name follows that language" in instructions
    assert json.loads(sample) == {"title": None, "body": "Payment declined"}


def test_ai_dialog_without_operating_currencies_still_drafts(tmp_path) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return _ignore_answer()

    dialog = _consent(
        AIService(settings, transport=httpx.MockTransport(handle)),
        currencies=(),
        language=lambda: "en",
    )
    assert dialog.currencies == ()
    assert not requests

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        await dialog._send(MagicMock())

    asyncio.run(exercise())
    assert len(requests) == 1
    instructions = requests[0]["input"][0]["content"][0]["text"]
    assert "operating currencies" not in instructions
    assert "English (en)" in instructions


def test_ai_dialog_failure_retries_with_the_same_fixed_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = _consent(MagicMock(spec=AIService))

    async def fail(*args: object, **kwargs: object) -> Rule:
        assert kwargs["currencies"] == ("UAH", "USD")
        assert kwargs["language"] == "uk"
        raise AIError("provider_rate_limit", provider=Provider.OPENAI)

    send = AsyncMock(side_effect=fail)
    monkeypatch.setattr(notification_ai_ui, "draft_notification_rule", send)
    for _attempt in range(2):
        asyncio.run(dialog._send(MagicMock()))

    assert send.await_count == 2
    assert dialog.currencies == ("UAH", "USD")
    assert dialog.language == "uk"
