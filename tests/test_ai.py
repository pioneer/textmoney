import asyncio
import base64
import json
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import httpx
import pytest
from PIL import Image

from app.infrastructure.ai import (
    MODELS,
    AIError,
    AIService,
    AISettings,
    Capability,
    Model,
    Provider,
)
from app.infrastructure.preferences import DesktopPreferences
from app.localization import translate
from app.ui.ai_settings import AISettingsPanel


class FakeCredentials:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def contains_key(self, key: str) -> bool:
        return key in self.values

    async def set(self, key: str, value: str) -> None:
        self.values[key] = value

    async def remove(self, key: str) -> None:
        self.values.pop(key, None)


@pytest.fixture
def photo() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (4, 4), "red").save(stream, format="PNG")
    return stream.getvalue()


def test_ai_settings_panel_persists_independent_selections_and_removes_keys(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    preferences = DesktopPreferences(tmp_path / "settings.json")
    credentials = FakeCredentials()
    settings = AISettings(preferences, credentials)
    panel = AISettingsPanel(lambda key: translate("en", key), lambda: settings)
    monkeypatch.setattr(
        AIService,
        "discover_provider_models",
        AsyncMock(
            side_effect=lambda provider: {
                capability: tuple(
                    model for model in MODELS[capability] if model.provider == provider
                )
                for capability in Capability
            }
        ),
    )

    async def exercise():
        event = ft.Event(name="change", control=panel.control, data=True)
        assert panel.control.on_change is not None
        await panel.control.on_change(event)  # type: ignore[misc]
        assert panel.form.visible
        assert panel.key.password and not panel.key.value
        assert panel.key_status_icon.icon == ft.Icons.KEY_OFF
        assert panel.key_status_banner.bgcolor == ft.Colors.SURFACE_CONTAINER_HIGH
        assert panel.adapt_icons.value is True
        assert panel.adapt_tile.toggle_inputs
        assert panel.adapt_icons.semantics_label == translate("en", "ai_adapt_icons")
        assert panel.adapt_icons.on_change is not None
        panel.adapt_icons.value = False
        changed = ft.Event(name="change", control=panel.adapt_icons, data=False)
        await panel.adapt_icons.on_change(changed)  # type: ignore[misc]
        assert not await settings.adapt_generated_icons()
        assert panel.adapt_icons.value is False

        assert panel.save.on_click is not None and panel.remove.on_click is not None
        for key in ("test-first-key", "test-replacement-key"):
            panel.key.value = key
            await panel.save.on_click(ft.Event(name="click", control=panel.save))  # type: ignore[misc]
            assert panel.key.value == ""
            assert panel.key_status_icon.icon == ft.Icons.CHECK_CIRCLE
            assert panel.key_status_banner.bgcolor == ft.Colors.PRIMARY_CONTAINER
            assert panel.key_status.value == translate("en", "ai_key_saved")

        panel.provider.value = Provider.ANTHROPIC
        panel.key.value = "test-anthropic-key"
        await panel.save.on_click(ft.Event(name="click", control=panel.save))  # type: ignore[misc]

        selections = {
            Capability.UNDERSTAND: "anthropic:claude-sonnet-5-5",
            Capability.GENERATE: "openai:gpt-image-2.5-flare",
        }
        for capability, model in selections.items():
            dropdown = panel.models[capability]
            assert model in {option.key for option in dropdown.options}
            assert next(iter(set(selections.values()) - {model})) not in {
                option.key for option in dropdown.options
            }
            dropdown.value = model
            assert dropdown.on_select is not None
            await dropdown.on_select(ft.Event(name="select", control=dropdown))  # type: ignore[misc]

        reopened = AISettings(DesktopPreferences(preferences.path), credentials)
        assert not await reopened.adapt_generated_icons()
        assert (await reopened.resolve(Capability.GENERATE))[1] == "test-replacement-key"
        assert await reopened.selection(Capability.UNDERSTAND) == selections[Capability.UNDERSTAND]
        panel.provider.value = Provider.OPENAI
        await panel.remove.on_click(ft.Event(name="click", control=panel.remove))  # type: ignore[misc]
        assert panel.model_status[Capability.GENERATE].visible
        assert panel.model_status[Capability.GENERATE].value == translate(
            "en", "ai_model_needs_key"
        )
        assert selections[Capability.GENERATE] in {
            option.key for option in panel.models[Capability.GENERATE].options
        }
        assert await reopened.selection(Capability.GENERATE) == selections[Capability.GENERATE]
        with pytest.raises(AIError, match="ai_key_missing"):
            await reopened.resolve(Capability.GENERATE)
        assert "test-" not in preferences.path.read_text()

    asyncio.run(exercise())


def test_notification_model_selector_is_native_feature_only(tmp_path):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    supported = False
    panel = AISettingsPanel(
        lambda key: translate("en", key),
        lambda: settings,
        notification_rules=lambda: supported,
    )
    panel.render()
    assert not panel.model_rows[Capability.NOTIFICATION_RULE].visible
    supported = True
    panel.presence = {Provider.OPENAI: True}
    panel.render()
    assert panel.model_rows[Capability.NOTIFICATION_RULE].visible
    assert "openai:gpt-5.4-mini" in {
        option.key for option in panel.models[Capability.NOTIFICATION_RULE].options
    }
    assert MODELS[Capability.NOTIFICATION_RULE] == MODELS[Capability.UNDERSTAND]


def test_ai_settings_panel_offers_only_models_for_saved_keys(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    panel = AISettingsPanel(
        lambda key: translate("en", key),
        lambda: settings,
        notification_rules=lambda: True,
    )
    monkeypatch.setattr(
        AIService,
        "discover_provider_models",
        AsyncMock(
            side_effect=lambda provider: {
                capability: tuple(
                    model for model in MODELS[capability] if model.provider == provider
                )
                for capability in Capability
            }
        ),
    )

    def offered(capability: Capability) -> set[str]:
        return {
            option.key
            for option in panel.models[capability].options
            if option.key is not None and option.key != "unset"
        }

    async def exercise() -> None:
        await panel._load(ft.Event(name="load", control=panel.control))
        for capability in Capability:
            assert offered(capability) == set()

        for provider, key in (
            (Provider.OPENAI, "test-openai-key"),
            (Provider.GEMINI, "test-gemini-key"),
        ):
            panel.provider.value = provider
            panel.key.value = key
            await panel._save_key(ft.Event(name="click", control=panel.save))
            saved = (
                {Provider.OPENAI, Provider.GEMINI} if provider is Provider.GEMINI else {provider}
            )
            for capability in Capability:
                assert offered(capability) == {
                    model.id for model in MODELS[capability] if model.provider in saved
                }

        panel.provider.value = Provider.OPENAI
        await panel._remove_key(ft.Event(name="click", control=panel.remove))
        for capability in Capability:
            assert offered(capability) == {
                model.id for model in MODELS[capability] if model.provider == Provider.GEMINI
            }

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("provider", "path", "payload", "text_model", "image_model"),
    [
        (
            Provider.OPENAI,
            "/v1/models",
            {"data": [{"id": "gpt-6.2-key-model"}, {"id": "gpt-image-3"}]},
            "gpt-6.2-key-model",
            "gpt-image-3",
        ),
        (
            Provider.GEMINI,
            "/v1beta/models",
            {
                "models": [
                    {
                        "name": "models/gemini-4-text",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-4-image",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                ]
            },
            "gemini-4-text",
            "gemini-4-image",
        ),
        (
            Provider.XAI,
            "/v1/models",
            {"data": [{"id": "grok-4.20-key-model"}, {"id": "grok-imagine-image-3"}]},
            "grok-4.20-key-model",
            "grok-imagine-image-3",
        ),
        (
            Provider.ANTHROPIC,
            "/v1/models",
            {
                "data": [
                    {
                        "id": "claude-key-model",
                        "capabilities": {"image_input": {"supported": True}},
                    }
                ]
            },
            "claude-key-model",
            None,
        ),
        (
            Provider.MISTRAL,
            "/v1/models",
            {
                "data": [
                    {
                        "id": "mistral-key-model",
                        "capabilities": {"completion_chat": True, "vision": True},
                    }
                ]
            },
            "mistral-key-model",
            None,
        ),
        (
            Provider.DEEPSEEK,
            "/models",
            {
                "data": [
                    {
                        "id": "deepseek-key-model",
                        "input_modalities": ["text", "image"],
                        "output_modalities": ["text"],
                    }
                ]
            },
            "deepseek-key-model",
            None,
        ),
    ],
)
def test_model_discovery_uses_each_api_key_catalog(
    tmp_path,
    provider: Provider,
    path: str,
    payload: dict,
    text_model: str,
    image_model: str | None,
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == path
        assert "test-key" in request.headers.get(
            "authorization",
            request.headers.get("x-api-key", request.headers.get("x-goog-api-key", "")),
        )
        return httpx.Response(200, json=payload)

    async def exercise() -> None:
        await settings.save_key(provider, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        discovered = await service.discover_provider_models(provider)
        settings.register_models(provider, discovered)
        model_id = f"{provider}:{text_model}"
        assert model_id in {model.id for model in settings.models(Capability.NOTIFICATION_RULE)}
        assert model_id in {model.id for model in settings.models(Capability.UNDERSTAND)}
        generation = {model.id for model in settings.models(Capability.GENERATE)}
        if image_model is not None:
            assert f"{provider}:{image_model}" in generation
        await settings.select(Capability.NOTIFICATION_RULE, model_id)
        assert (await settings.resolve(Capability.NOTIFICATION_RULE))[0].id == model_id

        reopened = AISettings(settings.preferences, settings.credentials)
        assert (await reopened.resolve(Capability.NOTIFICATION_RULE))[0].id == model_id

    asyncio.run(exercise())


def test_ai_settings_panel_refreshes_key_specific_models(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    panel = AISettingsPanel(
        lambda key: translate("en", key),
        lambda: settings,
        notification_rules=lambda: True,
    )
    model = Model(Provider.OPENAI, "gpt-6.2-key-model")
    discovered = {capability: (model,) for capability in Capability}
    discover = AsyncMock(return_value=discovered)
    monkeypatch.setattr(AIService, "discover_provider_models", discover)

    async def exercise() -> None:
        await settings.save_key(Provider.OPENAI, "test-key")
        await panel._load(ft.Event(name="load", control=panel.control))
        assert discover.await_count == 1
        assert model.id in {
            option.key for option in panel.models[Capability.NOTIFICATION_RULE].options
        }
        await panel._refresh_models(MagicMock())
        assert discover.await_count == 2
        assert panel.notice == "ai_models_refreshed"

    asyncio.run(exercise())


def test_ai_settings_setup_load_and_key_save_do_not_discover_models(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    panel = AISettingsPanel(
        lambda key: translate("en", key),
        lambda: settings,
        notification_rules=lambda: True,
        discover_automatically=False,
    )
    model = Model(Provider.OPENAI, "synthetic-catalog-model")
    discover = AsyncMock(return_value={capability: (model,) for capability in Capability})
    monkeypatch.setattr(AIService, "discover_provider_models", discover)

    async def exercise() -> None:
        await settings.save_key(Provider.OPENAI, "test-key")
        await panel._load(ft.Event(name="load", control=panel.control))
        assert panel.form.visible and panel.presence[Provider.OPENAI]
        assert panel.models[Capability.NOTIFICATION_RULE].options
        panel.key.value = "test-replacement-key"
        await panel._save_key(ft.Event(name="click", control=panel.save))
        assert panel.notice == "ai_key_saved"
        discover.assert_not_awaited()

        await panel._refresh_models(ft.Event(name="click", control=panel.refresh_models))
        discover.assert_awaited_once_with(Provider.OPENAI)
        assert model.id in {
            option.key for option in panel.models[Capability.NOTIFICATION_RULE].options
        }

    asyncio.run(exercise())


def test_ai_settings_keeps_fallback_models_when_discovery_fails(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    panel = AISettingsPanel(lambda key: translate("en", key), lambda: settings)
    monkeypatch.setattr(
        AIService,
        "discover_provider_models",
        AsyncMock(
            side_effect=AIError("provider_rate_limit", provider=Provider.OPENAI),
        ),
    )

    async def exercise() -> None:
        await settings.save_key(Provider.OPENAI, "test-key")
        await panel._load(ft.Event(name="load", control=panel.control))
        assert panel.notice == "ai_models_refresh_failed"
        assert "openai:gpt-5.4-mini" in {
            option.key for option in panel.models[Capability.NOTIFICATION_RULE].options
        }

    asyncio.run(exercise())


@pytest.mark.parametrize("value", ["invalid", "", True])
def test_invalid_adaptation_preference_is_not_silently_defaulted(tmp_path, value):
    from unittest.mock import AsyncMock

    preferences = AsyncMock()
    preferences.get.return_value = value
    settings = AISettings(preferences, FakeCredentials())
    with pytest.raises(AIError, match="ai_settings_error"):
        asyncio.run(settings.adapt_generated_icons())


def test_adaptation_setting_save_failure_restores_previous_value(tmp_path, caplog):
    from unittest.mock import AsyncMock

    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    panel = AISettingsPanel(lambda key: translate("en", key), lambda: settings)

    async def exercise():
        await panel._load(ft.Event(name="change", control=panel.control))
        assert panel.adapt_icons.value is True
        settings.preferences.set = AsyncMock(return_value=False)
        panel.adapt_icons.value = False
        await panel._adaptation_changed(ft.Event(name="change", control=panel.adapt_icons))
        assert panel.adapt_icons.value is True
        assert panel.status.value == translate("en", "ai_settings_error")
        assert "code=ai_settings_error" in caplog.text

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("provider", "path", "response"),
    [
        (
            Provider.OPENAI,
            "/v1/responses",
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "red"}]}]},
        ),
        (
            Provider.XAI,
            "/v1/responses",
            {"output": [{"type": "message", "content": [{"type": "output_text", "text": "red"}]}]},
        ),
        (Provider.ANTHROPIC, "/v1/messages", {"content": [{"type": "text", "text": "red"}]}),
        (
            Provider.GEMINI,
            "/v1beta/models/gemini-2.5-flash:generateContent",
            {"candidates": [{"content": {"parts": [{"text": "red"}]}}]},
        ),
        (Provider.MISTRAL, "/v1/chat/completions", {"choices": [{"message": {"content": "red"}}]}),
        (Provider.DEEPSEEK, "/chat/completions", {"choices": [{"message": {"content": "red"}}]}),
    ],
)
def test_understanding_adapters(tmp_path, photo, provider, path, response):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    model = next(model for model in MODELS[Capability.UNDERSTAND] if model.provider == provider)
    encoded = base64.b64encode(photo).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == path and request.url.query == b""
        body = json.loads(request.content)
        if provider == Provider.GEMINI:
            assert request.headers["x-goog-api-key"] == "test-key"
            assert body["contents"][0]["parts"][1]["inlineData"] == {
                "mimeType": "image/png",
                "data": encoded,
            }
        elif provider == Provider.ANTHROPIC:
            assert request.headers["x-api-key"] == "test-key"
            assert body["messages"][0]["content"][1]["source"]["data"] == encoded
        else:
            assert request.headers["authorization"] == "Bearer test-key"
            if provider in {Provider.OPENAI, Provider.XAI}:
                assert body["store"] is False
                assert (
                    body["input"][0]["content"][1]["image_url"]
                    == f"data:image/png;base64,{encoded}"
                )
            else:
                assert body["messages"][0]["content"][1]["image_url"]["url"] == (
                    f"data:image/png;base64,{encoded}"
                )
        return httpx.Response(200, json=response)

    async def exercise():
        await settings.select(Capability.UNDERSTAND, model.id)
        await settings.save_key(provider, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        assert await service.understand_image(photo, "image/png", "What color?") == "red"

    asyncio.run(exercise())


@pytest.mark.parametrize("provider", [Provider.OPENAI, Provider.GEMINI, Provider.XAI])
def test_generation_adapters_return_image_bytes(tmp_path, photo, provider):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    model = next(model for model in MODELS[Capability.GENERATE] if model.provider == provider)
    encoded = base64.b64encode(photo).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if provider == Provider.GEMINI:
            assert request.url.path.endswith(f"/{model.name}:generateContent")
            assert body["generationConfig"]["responseModalities"] == ["IMAGE"]
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {"inlineData": {"data": encoded, "mimeType": "image/png"}}
                                ]
                            }
                        }
                    ]
                },
            )
        assert request.url.host == ("api.x.ai" if provider == Provider.XAI else "api.openai.com")
        assert request.url.path == "/v1/images/generations"
        assert body["model"] == model.name
        if provider == Provider.XAI:
            assert body["response_format"] == "b64_json"
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    async def exercise():
        await settings.select(Capability.GENERATE, model.id)
        await settings.save_key(provider, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        image = await service.generate_image("Draw a red square")
        assert (image.data, image.media_type) == (photo, "image/png")

    asyncio.run(exercise())


@pytest.mark.parametrize("provider", [Provider.OPENAI, Provider.GEMINI, Provider.XAI])
def test_generation_adapters_send_reference_image_for_editing(tmp_path, photo, provider):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    model = next(model for model in MODELS[Capability.GENERATE] if model.provider == provider)
    encoded = base64.b64encode(photo).decode()

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if provider == Provider.GEMINI:
            assert request.url.path.endswith(f"/{model.name}:generateContent")
            assert body["contents"][0]["parts"] == [
                {"text": "Add a mark"},
                {"inlineData": {"mimeType": "image/png", "data": encoded}},
            ]
            return httpx.Response(
                200,
                json={"candidates": [{"content": {"parts": [{"inlineData": {"data": encoded}}]}}]},
            )
        assert request.url.path == "/v1/images/edits"
        assert body["model"] == model.name and body["prompt"] == "Add a mark"
        url = f"data:image/png;base64,{encoded}"
        if provider == Provider.OPENAI:
            assert body["images"] == [{"image_url": url}]
        else:
            assert body["image"] == {"url": url, "type": "image_url"}
            assert body["response_format"] == "b64_json"
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    async def exercise():
        await settings.select(Capability.GENERATE, model.id)
        await settings.save_key(provider, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        image = await service.generate_image("Add a mark", reference_image=photo)
        assert image.data == photo

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "reference",
    [b"", b"not an image", b"x" * (5 * 1024 * 1024 + 1)],
    ids=["empty", "invalid", "oversized"],
)
def test_generation_rejects_invalid_reference_before_network(tmp_path, reference):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())

    def handle(request: httpx.Request) -> httpx.Response:
        pytest.fail("invalid reference reached the provider")

    async def exercise():
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError, match="invalid_image"):
            await service.generate_image("Edit", reference_image=reference)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "invalid_credentials"),
        (403, "provider_access_denied"),
        (404, "ai_model_unavailable"),
        (429, "provider_rate_limit"),
        (200, "invalid_provider_response"),
        (0, "provider_timeout"),
    ],
)
def test_generation_failures_are_safe(tmp_path, status, code):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())

    def handle(request: httpx.Request) -> httpx.Response:
        if not status:
            raise httpx.ReadTimeout("private-provider-details", request=request)
        return httpx.Response(status, json={"error": "private-provider-details"})

    async def exercise():
        await settings.select(Capability.GENERATE, "openai:gpt-image-2.5-flare")
        await settings.save_key(Provider.OPENAI, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError, match=code) as exc:
            await service.generate_image("private prompt")
        assert "private" not in str(exc.value)
        assert "test-key" not in str(exc.value)

    asyncio.run(exercise())


def test_structured_response_validates_and_rejects_bad_inputs_before_network(tmp_path, photo):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    replies = iter(['{"color":"red"}', '{"color":1}'])

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert "Return only JSON" in body["messages"][0]["content"][0]["text"]
        return httpx.Response(200, json={"content": [{"type": "text", "text": next(replies)}]})

    def color(value: object) -> str:
        if not isinstance(value, dict) or not isinstance(value.get("color"), str):
            raise ValueError("private validation detail")
        return value["color"]

    async def exercise():
        with pytest.raises(AIError, match="ai_model_unavailable"):
            await settings.select(Capability.GENERATE, "anthropic:claude-sonnet-5-5")
        await settings.select(Capability.UNDERSTAND, "anthropic:claude-sonnet-5-5")
        await settings.save_key(Provider.ANTHROPIC, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        with pytest.raises(AIError, match="invalid_image"):
            await service.understand_image(photo, "image/jpeg", "What color?")
        schema = {"type": "object", "properties": {"color": {"type": "string"}}}
        assert (
            await service.understand_structured(
                photo, "image/png", "What color?", schema=schema, validate=color
            )
            == "red"
        )
        with pytest.raises(AIError, match="invalid_structured_output"):
            await service.understand_structured(
                photo, "image/png", "What color?", schema=schema, validate=color
            )

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('```json\n{"color": "red"}\n```', "red"),
        ('  ```\n{"color": "red"}\n```\n', "red"),
        ('Here it is:\n```json\n{"color": "red"}\n```', None),
        ('```json\n{"color": "red"}\n```\n```json\n{"color": "blue"}\n```', None),
    ],
)
def test_structured_image_reply_may_be_wrapped_in_one_code_fence(
    tmp_path, reply: str, expected: str | None
) -> None:
    settings = AISettings(DesktopPreferences(tmp_path / "ai.json"), FakeCredentials())
    output = BytesIO()
    Image.new("RGB", (8, 8), "red").save(output, format="PNG")

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": [{"type": "text", "text": reply}]})

    def color(value: object) -> str:
        if not isinstance(value, dict) or not isinstance(value.get("color"), str):
            raise ValueError
        return value["color"]

    async def exercise() -> None:
        await settings.select(Capability.UNDERSTAND, "anthropic:claude-sonnet-5-5")
        await settings.save_key(Provider.ANTHROPIC, "test-key")
        service = AIService(settings, transport=httpx.MockTransport(handle))
        request = service.understand_structured(
            output.getvalue(), "image/png", "Color?", schema={}, validate=color
        )
        if expected is None:
            with pytest.raises(AIError, match="invalid_structured_output"):
                await request
        else:
            assert await request == expected

    asyncio.run(exercise())


@pytest.mark.parametrize("capability", list(Capability))
def test_a_capability_is_configured_by_a_model_and_its_providers_key(
    tmp_path, capability: Capability
):
    credentials = FakeCredentials()
    credentials.get = AsyncMock(side_effect=AssertionError("the key must not be read"))
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), credentials)
    model = MODELS[capability][0]

    async def exercise():
        assert not await settings.configured(capability)
        await settings.select(capability, model.id)
        assert not await settings.configured(capability)
        await settings.save_key(model.provider, "test-key")
        assert await settings.configured(capability)
        await settings.remove_key(model.provider)
        assert not await settings.configured(capability)

    asyncio.run(exercise())


def test_ai_settings_panel_reports_every_finished_operation(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    settings = AISettings(DesktopPreferences(tmp_path / "settings.json"), FakeCredentials())
    changed = AsyncMock()
    panel = AISettingsPanel(lambda key: translate("en", key), lambda: settings, on_changed=changed)
    monkeypatch.setattr(AIService, "discover_provider_models", AsyncMock(return_value={}))

    async def exercise():
        await panel._load(ft.Event(name="load", control=panel.control))
        assert changed.await_count == 1
        panel.key.value = "test-key"
        await panel._save_key(ft.Event(name="click", control=panel.save))
        assert changed.await_count == 2
        await panel._remove_key(ft.Event(name="click", control=panel.remove))
        assert changed.await_count == 3

    asyncio.run(exercise())
