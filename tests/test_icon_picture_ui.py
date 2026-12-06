"""The icon picker's own-picture reference, with local candidates and mocked AI replies."""

import asyncio
import json
import random
from io import BytesIO
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import flet as ft
import httpx
import pytest
from flet.messaging.session import Session
from form_controls import click, click_async
from icon_sample_controls import choose_sample, open_samples, sample_rows
from PIL import Image
from test_ai import FakeCredentials
from test_dialog_keyboard import finance_session
from test_icon_pictures import MARK_BOX, RED, colors, encode, logo
from test_icons import asset

import app.ui.icons as icon_ui
from app.icon_pictures import MAX_SOURCE, UPLOAD_SIDE
from app.icons import MAX_INPUT, IconAsset
from app.infrastructure.ai import (
    MAX_IMAGE_BYTES,
    AIService,
    AISettings,
    Capability,
    GeneratedImage,
    Provider,
)
from app.infrastructure.preferences import DesktopPreferences
from app.ui.dialogs import show_dialog
from app.ui.icons import IconPicker

UNDERSTAND = "anthropic:claude-sonnet-5-5"
GENERATE = "openai:gpt-image-2.5-flare"


def large_picture() -> bytes:
    """A synthetic logo above a noisy strip, larger than the Import button accepts."""
    image = Image.new("RGB", (1800, 1500), "white")
    image.paste(logo().convert("RGB"), (0, 0))
    noise = random.Random(4).randbytes(1800 * 1000 * 3)
    image.paste(Image.frombytes("RGB", (1800, 1000), noise), (0, 500))
    return encode(image)


def chosen_file(data: bytes, size: int | None = None) -> list[ft.FilePickerFile]:
    return [ft.FilePickerFile(id=1, name="synthetic.png", size=size or len(data), bytes=data)]


def offer(monkeypatch: pytest.MonkeyPatch, files: list[ft.FilePickerFile]) -> AsyncMock:
    picker = AsyncMock(return_value=files)
    monkeypatch.setattr(ft.FilePicker, "pick_files", picker)
    return picker


def box(left: float, top: float, right: float, bottom: float) -> str:
    return json.dumps({"left": left, "top": top, "right": right, "bottom": bottom})


class Provided:
    """Answer image-understanding requests locally and record them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *replies: str, status: int = 200) -> None:
        self.requests: list[dict] = []
        pending = iter(replies)

        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(json.loads(request.content))
            if status != 200:
                return httpx.Response(status)
            return httpx.Response(200, json={"content": [{"type": "text", "text": next(pending)}]})

        monkeypatch.setattr(
            icon_ui,
            "AIService",
            lambda settings: AIService(settings, transport=httpx.MockTransport(handle)),
        )


async def opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *capabilities: Capability,
    current: IconAsset | None = None,
    persist: AsyncMock | None = None,
    width: int | None = None,
) -> tuple[Session, IconPicker]:
    session, _view, _journal = await finance_session(tmp_path, monkeypatch)
    session.page.width = width
    settings = AISettings(DesktopPreferences(tmp_path / "ai.json"), FakeCredentials())
    for capability in capabilities:
        provider, model = (
            (Provider.ANTHROPIC, UNDERSTAND)
            if capability == Capability.UNDERSTAND
            else (Provider.OPENAI, GENERATE)
        )
        await settings.save_key(provider, "test-key")
        await settings.select(capability, model)
    picker = IconPicker(
        session.page, "en", current, persist or AsyncMock(), ai_settings=lambda: settings
    )
    monkeypatch.setattr(picker.body, "scroll_to", AsyncMock())
    show_dialog(session.page, picker)
    assert picker.ai_load_task is not None
    await asyncio.wrap_future(picker.ai_load_task)
    return session, picker


def tiles(picker: IconPicker) -> dict[str, ft.OutlinedButton]:
    result = {}
    for button in picker.picture_tiles.controls:
        assert isinstance(button, ft.OutlinedButton)
        result[button.data] = button
    return result


def tile_border(button: ft.OutlinedButton) -> object:
    assert button.style is not None
    side = button.style.side
    assert isinstance(side, ft.BorderSide)
    return side.color


@pytest.mark.parametrize("width", [390, 1200])
def test_own_picture_offers_local_tiles_that_are_saved_only_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        provided = Provided(monkeypatch)
        persist = AsyncMock()
        original = asset("Original")
        session, picker = await opened(
            tmp_path,
            monkeypatch,
            Capability.UNDERSTAND,
            Capability.GENERATE,
            current=original,
            persist=persist,
            width=width,
        )
        assert picker.inset_padding == (0 if width == 390 else None)
        data = large_picture()
        assert MAX_INPUT < len(data) <= MAX_SOURCE
        dialog = offer(monkeypatch, chosen_file(data))
        assert not picker.picture_tiles.visible and not picker.ai_cut.visible
        await choose_sample(session, picker, "picture")
        assert dialog.await_args is not None
        assert dialog.await_args.kwargs["allowed_extensions"] == ["png", "jpg", "jpeg", "webp"]
        assert dialog.await_args.kwargs["with_data"] is True
        assert picker.reference_key == "picture" and picker.reference_preview is not None
        assert picker.picture_tiles.visible and picker.picture_tiles.wrap
        assert list(tiles(picker)) == ["whole", "trimmed"]
        assert picker.ai_cut.visible and not picker.ai_cut.disabled
        assert picker.selected == original and not picker.ai_status.value
        assert not picker.picture_tiles.disabled and not picker.busy

        button = tiles(picker)["trimmed"]
        click(button)
        assert picker.selected is not None
        assert picker.selected is picker.picture_assets["trimmed"]
        assert tiles(picker)["trimmed"] is button  # Restyled in place, keeping its ripple.
        assert tile_border(button) == ft.Colors.PRIMARY
        assert tile_border(tiles(picker)["whole"]) == ft.Colors.OUTLINE_VARIANT
        assert picker.selected.license == picker.tr("icon_user_license")
        assert picker.selected.adaptive_layers is None and not picker.selected.monochrome
        assert not picker.selection_rights.visible
        assert (picker.submit.style is not None) == (width == 390)
        click(tiles(picker)["whole"])
        selected = picker.selected
        assert selected is not None and selected is picker.picture_assets["whole"]
        assert IconAsset.parse(selected.serialize()) == selected
        persist.assert_not_awaited()
        assert not provided.requests
        await click_async(picker.submit)
        persist.assert_awaited_once_with(selected)

    asyncio.run(scenario())


@pytest.mark.parametrize("previous", ["none", "opening", "picture"])
def test_cancelled_file_picker_restores_the_previous_choice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, previous: str
) -> None:
    async def scenario() -> None:
        session, picker = await opened(
            tmp_path, monkeypatch, Capability.UNDERSTAND, current=asset("Original")
        )
        if previous == "picture":
            offer(monkeypatch, chosen_file(encode(logo())))
        await choose_sample(session, picker, previous)
        reference, kept = picker.reference, dict(picker.picture_assets)
        offer(monkeypatch, [])
        await choose_sample(session, picker, "picture")
        assert picker.reference_key == previous and picker.reference == reference
        assert picker.picture_assets == kept
        assert picker.picture_tiles.visible == (previous == "picture")
        assert (picker.reference_preview is None) == (previous == "none")
        assert not picker.ai_status.value and not picker.busy
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("files", "message"),
    [
        (chosen_file(b"small", MAX_SOURCE + 1), "icon_picture_size"),
        (chosen_file(b"not a picture"), "icon_picture_format"),
        (chosen_file(encode(Image.new("1", (9000, 100)))), "icon_picture_dimensions"),
        ([ft.FilePickerFile(id=1, name="synthetic.png", size=10)], "icon_import_failed"),
    ],
)
def test_unusable_picture_keeps_the_previous_choice_and_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: list[ft.FilePickerFile],
    message: str,
) -> None:
    async def scenario() -> None:
        original = asset("Original")
        session, picker = await opened(
            tmp_path, monkeypatch, Capability.UNDERSTAND, current=original
        )
        await choose_sample(session, picker, "opening")
        offer(monkeypatch, files)
        await choose_sample(session, picker, "picture")
        assert picker.ai_status.value == picker.tr(message)
        assert picker.reference_key == "opening" and picker.selected == original
        assert picker.picture is None and not picker.picture_tiles.visible
        assert not picker.busy and not picker.ai_reference.disabled
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize("width", [390, 1200])
def test_emblem_cut_out_adds_selects_and_retries_a_tile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, width: int
) -> None:
    async def scenario() -> None:
        provided = Provided(monkeypatch, f"```json\n{box(*MARK_BOX)}\n```", box(380, 400, 920, 600))
        persist = AsyncMock()
        session, picker = await opened(
            tmp_path, monkeypatch, Capability.UNDERSTAND, persist=persist, width=width
        )
        offer(monkeypatch, chosen_file(encode(logo())))
        await choose_sample(session, picker, "picture")
        assert not provided.requests
        await click_async(picker.ai_cut)  # The description is optional.
        assert len(provided.requests) == 1
        content = provided.requests[0]["messages"][0]["content"]
        assert "caption" in content[0]["text"] and "hint from the user" not in content[0]["text"]
        assert content[1]["source"]["media_type"] == "image/png"
        assert list(tiles(picker)) == ["whole", "trimmed", "emblem"]
        first = picker.selected
        assert first is not None and first is picker.picture_assets["emblem"]
        assert first.adaptive_layers is None and colors(first.data) == {RED[:3]}
        emblem = tiles(picker)["emblem"]
        assert tile_border(emblem) == ft.Colors.PRIMARY
        assert (picker.submit.style is not None) == (width == 390)
        # Generation has no model here, so its disabled button keeps the theme colours.
        assert picker.ai_generate.disabled and picker.ai_generate.style is None
        assert picker.ai_status.value == picker.tr("icon_picture_cut_ready")
        assert picker.ai_feedback.label == picker.ai_status.value

        picker.ai_prompt.value = "The bar"
        await click_async(picker.ai_cut)
        assert len(provided.requests) == 2
        assert provided.requests[1]["messages"][0]["content"][0]["text"].count("The bar") == 1
        assert list(tiles(picker)) == ["whole", "trimmed", "emblem"]
        assert tiles(picker)["emblem"] is emblem
        assert picker.selected is not None and picker.selected != first
        assert isinstance(emblem.content, ft.Column)
        image = emblem.content.controls[0]
        assert isinstance(image, ft.Image) and image.src == picker.selected.data
        persist.assert_not_awaited()
        assert not picker.ai_cancel.visible and not picker.ai_cut.disabled
        assert picker.ai_generate.disabled
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reply",
    [
        box(0, 0, 0, 0),
        box(500, 100, 400, 200),
        box(0, 0, 1200, 500),
        box(700, 0, 1000, 100),
        '{"left": 1}',
        "No emblem here.",
    ],
    ids=["empty", "inverted", "outside", "background-only", "incomplete", "prose"],
)
def test_bad_box_reports_an_error_and_keeps_the_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    async def scenario() -> None:
        provided = Provided(monkeypatch, reply)
        original = asset("Original")
        session, picker = await opened(
            tmp_path, monkeypatch, Capability.UNDERSTAND, current=original
        )
        offer(monkeypatch, chosen_file(encode(logo())))
        await choose_sample(session, picker, "picture")
        await click_async(picker.ai_cut)
        assert len(provided.requests) == 1
        assert picker.ai_status.value == picker.tr("icon_picture_box")
        assert picker.selected == original
        assert list(tiles(picker)) == ["whole", "trimmed"]
        assert not picker.busy and not picker.ai_cut.disabled and not picker.ai_cancel.visible
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "icon_ai_credentials_error"), (429, "icon_ai_rate_error")],
)
def test_cut_out_provider_failures_are_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, message: str
) -> None:
    async def scenario() -> None:
        Provided(monkeypatch, status=status)
        session, picker = await opened(tmp_path, monkeypatch, Capability.UNDERSTAND)
        offer(monkeypatch, chosen_file(encode(logo())))
        await choose_sample(session, picker, "picture")
        await click_async(picker.ai_cut)
        assert picker.ai_status.value == picker.tr(message)
        assert picker.selected is None and not picker.busy
        session.page.pop_dialog()

    asyncio.run(scenario())


def test_cut_out_can_be_cancelled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        async def understand(*args: object, **kwargs: object) -> object:
            started.set()
            await asyncio.Event().wait()
            return None

        service = MagicMock()
        service.understand_structured = AsyncMock(side_effect=understand)
        monkeypatch.setattr(icon_ui, "AIService", lambda _: service)
        session, picker = await opened(
            tmp_path, monkeypatch, Capability.UNDERSTAND, Capability.GENERATE
        )
        offer(monkeypatch, chosen_file(encode(logo())))
        await choose_sample(session, picker, "picture")
        task = asyncio.create_task(click_async(picker.ai_cut))
        async with asyncio.timeout(10):
            await started.wait()
        assert picker.ai_cut.disabled and picker.ai_generate.disabled
        assert picker.picture_tiles.disabled and picker.submit.disabled
        assert picker.ai_cancel.content == picker.tr("icon_picture_cut_cancel")
        click(tiles(picker)["whole"])
        assert picker.selected is None
        click(picker.ai_cancel)
        await task
        assert picker.ai_status.value == picker.tr("icon_picture_cut_cancelled")
        assert picker.selected is None and not picker.busy
        assert not picker.ai_cut.disabled and not picker.ai_generate.disabled
        session.page.pop_dialog()

    asyncio.run(scenario())


def test_generate_redraws_using_the_own_picture_as_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        output = BytesIO()
        generated = Image.new("RGBA", (96, 96))
        generated.paste((230, 10, 20, 255), (20, 20, 76, 76))
        generated.save(output, format="PNG")
        service = MagicMock()
        service.generate_image = AsyncMock(
            return_value=GeneratedImage(output.getvalue(), "image/png")
        )
        monkeypatch.setattr(icon_ui, "AIService", lambda _: service)
        session, picker = await opened(tmp_path, monkeypatch, Capability.GENERATE)
        offer(monkeypatch, chosen_file(large_picture()))
        await choose_sample(session, picker, "picture")
        service.generate_image.assert_not_awaited()
        picker.ai_prompt.value = "Redraw it"
        await click_async(picker.ai_generate)
        assert service.generate_image.await_args is not None
        sent = service.generate_image.await_args.kwargs["reference_image"]
        assert picker.picture is not None and sent == picker.picture.upload
        assert len(sent) <= MAX_IMAGE_BYTES
        with Image.open(BytesIO(sent)) as image:
            assert max(image.size) == UPLOAD_SIDE
        result = picker.selected
        assert result is not None and result.license == picker.tr("icon_ai_rights")
        assert picker.tr("icon_user_license") in result.attribution
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "capabilities",
    [(), (Capability.UNDERSTAND,), (Capability.GENERATE,)],
    ids=["neither", "understand-only", "generate-only"],
)
def test_ai_buttons_follow_their_own_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capabilities: tuple[Capability, ...]
) -> None:
    async def scenario() -> None:
        provided = Provided(monkeypatch)
        session, picker = await opened(tmp_path, monkeypatch, *capabilities)
        assert picker.ai_section.visible == bool(capabilities)
        assert picker.ai_hint.visible == (not capabilities)
        if capabilities:
            offer(monkeypatch, chosen_file(encode(logo())))
            await choose_sample(session, picker, "picture")
            generate = Capability.GENERATE in capabilities
            understand = Capability.UNDERSTAND in capabilities
            assert picker.ai_generate.disabled != generate
            assert picker.generate_hint.visible != generate
            assert picker.ai_cut.disabled != understand
            assert picker.cut_hint.value == picker.tr(
                "icon_picture_cut_hint" if understand else "icon_ai_understand_unavailable"
            )
            picker.ai_prompt.value = "A cat"
            await click_async(picker.ai_cut if generate else picker.ai_generate)
            assert not provided.requests
            click(tiles(picker)["whole"])
            assert picker.selected is not None
            assert picker.ai_generate.disabled != generate
            assert picker.ai_cut.disabled != understand
            await choose_sample(session, picker, "none")
            assert not picker.picture_tiles.visible and not picker.ai_cut.visible
            assert not picker.cut_hint.visible
        session.page.pop_dialog()

    asyncio.run(scenario())


@pytest.mark.parametrize("language", ["en", "uk", "ru"])
def test_own_picture_texts_exist_in_every_language(language: str) -> None:
    page = MagicMock(spec=ft.Page, width=None, platform=ft.PagePlatform.ANDROID)
    page._dialogs = MagicMock(controls=[])
    picker = IconPicker(page, language, None, AsyncMock())
    row = sample_rows(open_samples(picker))["picture"]
    assert isinstance(row, ft.ListTile) and picker.ai_cut.content and picker.generate_hint.value
    for key in (*icon_ui._PICTURE_TILES.values(), *icon_ui._CUT_ERRORS.values()):
        assert picker.tr(key)
