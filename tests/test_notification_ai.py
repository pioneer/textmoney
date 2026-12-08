import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import httpx
import pytest

import app.ui.notification_ai as notification_ai_ui
from app.domain.notification_rules import Pattern, Rule
from app.infrastructure.ai import AIError, AIService, AISettings, Capability, Model, Provider
from app.infrastructure.notification_ai import draft_notification_rule
from app.infrastructure.notification_store import IncomingNotification
from app.infrastructure.preferences import DesktopPreferences
from app.localization import LANGUAGES, translate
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
        currencies=(),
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


def _text(control: object) -> str:
    assert isinstance(control, ft.Text) and isinstance(control.value, str)
    return control.value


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


@pytest.mark.parametrize("send_currencies", [True, False])
@pytest.mark.parametrize("send_language", [True, False])
def test_ai_dialog_sends_exactly_the_context_it_shows(
    tmp_path, send_currencies: bool, send_language: bool
) -> None:
    requests: list[dict] = []
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), Credentials())

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return _ignore_answer()

    dialog = _consent(AIService(settings, transport=httpx.MockTransport(handle)))
    dialog.send_currencies.value = send_currencies
    dialog.send_language.value = send_language
    dialog._context_changed(MagicMock())
    shown = dialog.instructions.value
    assert not requests

    async def exercise() -> None:
        await settings.select(Capability.NOTIFICATION_RULE, "openai:gpt-5.4-mini")
        await dialog._send(MagicMock())

    asyncio.run(exercise())
    assert len(requests) == 1
    instructions, sample = (item["content"][0]["text"] for item in requests[0]["input"])
    assert instructions == shown
    assert json.loads(sample) == {"title": None, "body": "Payment declined"}
    sent = json.dumps(requests[0], ensure_ascii=False)
    for marker in ("UAH", "USD", "operating currencies"):
        assert (marker in sent) is send_currencies
    for marker in ("Українська", "(uk)", "interface language"):
        assert (marker in sent) is send_language


def test_ai_dialog_lists_the_extra_context_as_removable_rows() -> None:
    dialog = _consent(MagicMock(spec=AIService), currencies=("UAH", "usd", "UAH", "EURO"))

    assert dialog.currencies == ("UAH",)
    assert dialog.currencies_row.visible
    assert dialog.send_currencies.value and dialog.send_language.value
    assert _text(dialog.currencies_tile.title) == "notification_ai_currencies UAH"
    assert _text(dialog.language_tile.title) == "notification_ai_language Українська (uk)"
    for row, tile, checkbox in (
        (dialog.currencies_row, dialog.currencies_tile, dialog.send_currencies),
        (dialog.language_row, dialog.language_tile, dialog.send_language),
    ):
        # The whole row is the tap target and is announced as one control.
        assert row.content is tile and tile.leading is checkbox and tile.toggle_inputs
        assert row in dialog.form.controls
    assert dialog.instructions_section in dialog.form.controls
    assert dialog.instructions_section.controls == [dialog.instructions]

    assert dialog.language_tile.subtitle is None
    dialog.send_language.value = False
    dialog._context_changed(MagicMock())
    assert _text(dialog.language_tile.subtitle) == "notification_ai_language_omitted"
    dialog.send_language.value = True
    dialog._context_changed(MagicMock())
    assert dialog.language_tile.subtitle is None


def test_ai_dialog_without_currencies_offers_and_sends_none() -> None:
    dialog = _consent(MagicMock(spec=AIService), currencies=())

    assert not dialog.currencies_row.visible
    assert not dialog.send_currencies.value
    assert "operating currencies" not in _text(dialog.instructions)


def test_ai_dialog_failure_keeps_removed_context_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dialog = _consent(MagicMock(spec=AIService))
    dialog.send_currencies.value = False
    dialog.send_language.value = False
    dialog._context_changed(MagicMock())
    locked: list[bool] = []

    async def fail(*args: object, **kwargs: object) -> Rule:
        locked.extend(
            control.disabled
            for control in (
                dialog.currencies_tile,
                dialog.send_currencies,
                dialog.language_tile,
                dialog.send_language,
            )
        )
        assert kwargs["currencies"] == () and kwargs["language"] is None
        raise AIError("provider_rate_limit", provider=Provider.OPENAI)

    send = AsyncMock(side_effect=fail)
    monkeypatch.setattr(notification_ai_ui, "draft_notification_rule", send)
    for _attempt in range(2):
        asyncio.run(dialog._send(MagicMock()))

    assert send.await_count == 2
    assert locked == [True] * 8
    assert not dialog.send_currencies.value and not dialog.send_language.value
    assert not dialog.send_currencies.disabled and not dialog.language_tile.disabled


@pytest.mark.parametrize("language", LANGUAGES)
def test_ai_dialog_context_renders_with_the_real_translations(language: str) -> None:
    dialog = NotificationAIConsent(
        MagicMock(spec=ft.Page),
        # The same call shape as the app's translator.
        lambda key, **values: translate(language, key, **values),
        MagicMock(spec=AIService),
        Model(Provider.OPENAI, "gpt-5.4-mini"),
        "bank.app",
        title=None,
        body="Payment declined",
        on_draft=MagicMock(),
        currencies=("UAH", "USD"),
        language=lambda: language,
    )
    dialog.send_language.value = False
    dialog._context_changed(MagicMock())

    assert "UAH, USD" in _text(dialog.currencies_tile.title)
    assert f"({language})" in _text(dialog.language_tile.title)
    assert _text(dialog.language_tile.subtitle)
