"""Icon catalogue, import, own pictures and optional AI icon picker."""

import asyncio
import logging
import traceback
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass
from io import BytesIO

import flet as ft
from PIL import Image
from popup_keyboard import SearchSuggestionsKeyboard

from app.domain.storage import ConflictError
from app.icon_pictures import (
    EMBLEM_BOX_SCHEMA,
    MAX_SOURCE,
    Picture,
    cut_emblem,
    emblem_prompt,
    parse_emblem_box,
    prepare_picture,
)
from app.icons import (
    DISPLAY_SIZE,
    MAX_INPUT,
    IconAsset,
    IconError,
    normalize_generated_image,
    normalize_image,
)
from app.infrastructure.ai import (
    MAX_IMAGE_BYTES,
    AIError,
    AIService,
    AISettings,
    Capability,
)
from app.infrastructure.icon_sources import search_icons
from app.localization import translate
from app.storage import StorageError
from app.ui.dialogs import EditorDialog, deletion_title, show_dialog
from app.ui.icon_samples import (
    NO_SAMPLE,
    OPENING,
    OWN_PICTURE,
    IconReference,
    IconSampleDialog,
    SampleCatalogue,
    assigned_identifier,
    assigned_key,
)

logger = logging.getLogger(__name__)

_ICON_PROMPT = (
    "Create a single icon suitable for an account or category in a finance app. "
    "Aim for an icon that is recognizable at 16 pixels. "
    "Unless the user explicitly requests a different style, use a simple uncluttered composition "
    "in the monochrome style of Material Icons and Material Symbols, without text, "
    "with a transparent background. Make the artwork fill about 80 percent of the square "
    "canvas, with a small even margin like a Material icon. "
    "Prefer thick, bold strokes over fine lines so they remain visible at 16 pixels. "
    "When in doubt, prefer fewer, larger elements over smaller details. "
    "Enlarge the main recognizable shapes and simplify or omit secondary details that would "
    "be hard to distinguish at 16 pixels, while keeping meaningful gaps between elements. "
    "The user's explicit style instructions take precedence over these default style choices.\n"
    "User's icon description:\n"
)
_REFERENCE_PROMPT = (
    "Use the supplied image as the reference icon. Apply the user's requested changes to it, "
    "preserving its recognizable features unless the user asks otherwise. "
    "The user's requested changes take precedence over the default style instructions.\n"
)
_ADAPTIVE_PROMPT = (
    "The app adapts neutral black, white and gray shapes to its light or dark theme, "
    "while keeping colored accents fixed. Use simple solid shapes on a genuinely transparent "
    "background, without a background plate, shadows, gradients or neutral shading needed "
    "to distinguish details. Keep requested colored accents vivid and distinct from neutral "
    "structural shapes.\n"
)
_CAPTURE_TIMEOUT = 10
# Taller than any phone viewport, so Flutter scrolls the description to the top
# instead of only clearing the keyboard, which would leave the button behind it.
_PROMPT_REVEAL = 2000

_AI_ERRORS = {
    "ai_unconfigured": "icon_ai_model_hint",
    "ai_model_unavailable": "icon_ai_model_hint",
    "ai_key_missing": "icon_ai_key_hint",
    "invalid_prompt": "icon_ai_prompt_required",
    "invalid_image": "icon_ai_reference_error",
    "invalid_credentials": "icon_ai_credentials_error",
    "provider_access_denied": "icon_ai_credentials_error",
    "provider_rate_limit": "icon_ai_rate_error",
    "provider_refusal": "icon_ai_refusal",
    "provider_timeout": "icon_ai_network_error",
    "provider_network_error": "icon_ai_network_error",
    "invalid_provider_response": "icon_ai_response_error",
    "provider_request_failed": "icon_ai_request_error",
}
_CUT_ERRORS = _AI_ERRORS | {
    "ai_unconfigured": "icon_ai_understand_unavailable",
    "ai_model_unavailable": "icon_ai_understand_unavailable",
    "ai_key_missing": "icon_ai_understand_unavailable",
    "invalid_image": "icon_picture_format",
    "invalid_structured_output": "icon_picture_box",
    "invalid_provider_response": "icon_picture_response_error",
}
_PICTURE_TILES = {
    "whole": "icon_picture_whole",
    "trimmed": "icon_picture_trimmed",
    "emblem": "icon_picture_emblem",
}


def _log_private_failure(message: str, exc: Exception) -> None:
    frames = traceback.extract_tb(exc.__traceback__)
    locations = "\n".join(f"  {frame.filename}:{frame.lineno} in {frame.name}" for frame in frames)
    logger.error("%s (%s)\n%s", message, type(exc).__name__, locations)


async def _run_icon_action(
    action: Callable[[], Awaitable[None]],
    status: ft.Text,
    language: str,
    *,
    private: bool = False,
    errors: dict[str, str] = _AI_ERRORS,
) -> None:
    try:
        await action()
    except (IconError, ConflictError) as exc:
        logger.warning("Icon operation failed (%s)", str(exc))
        status.value = translate(language, str(exc))
    except (StorageError, TimeoutError) as exc:
        logger.warning("Icon storage operation failed (%s)", type(exc).__name__)
        status.value = translate(language, "icon_storage")
    except AIError as exc:
        logger.warning("AI icon operation failed (code=%s, provider=%s)", exc.code, exc.provider)
        status.value = translate(language, errors.get(exc.code, exc.code))
    except Exception as exc:
        if private:
            _log_private_failure("Unexpected AI icon operation failure", exc)
        else:
            logger.exception("Unexpected icon operation failure")
        status.value = translate(language, "icon_failed")


def icon_image(
    asset: IconAsset, *, size: float = DISPLAY_SIZE, sources: tuple[str, ...] | None = None
) -> ft.Image | ft.Stack:
    """Draw an icon from its bytes, or from cached files with the same content.

    `sources` holds one path, or the fixed and neutral layer paths of an adaptive icon.
    """
    if asset.adaptive_layers is not None:
        fixed, neutral = sources if sources is not None else asset.adaptive_layers
        return ft.Stack(
            [
                ft.Image(
                    src=fixed,
                    width=size,
                    height=size,
                    fit=ft.BoxFit.CONTAIN,
                    semantics_label=asset.label,
                ),
                ft.Image(
                    src=neutral,
                    width=size,
                    height=size,
                    fit=ft.BoxFit.CONTAIN,
                    color=ft.Colors.ON_SURFACE,
                    exclude_from_semantics=True,
                ),
            ],
            width=size,
            height=size,
            tooltip=f"{asset.label} · {asset.license}",
        )
    return ft.Image(
        src=sources[0] if sources is not None else asset.data,
        width=size,
        height=size,
        fit=ft.BoxFit.CONTAIN,
        color=ft.Colors.ON_SURFACE if asset.monochrome else None,
        semantics_label=asset.label,
        tooltip=f"{asset.label} · {asset.license}",
    )


def _validate_reference(data: bytes, *, monochrome: bool = False) -> bytes:
    try:
        data, vector = normalize_image(data)
        if vector:
            raise IconError("icon_ai_reference_error")
        with Image.open(BytesIO(data)) as image:
            alpha = image.convert("RGBA").getchannel("A")
            if alpha.getbbox() is None:
                raise IconError("icon_ai_reference_error")
            if monochrome:
                mask = Image.new("RGBA", image.size, (0, 0, 0, 0))
                mask.putalpha(alpha)
                output = BytesIO()
                mask.save(output, format="PNG")
                data = output.getvalue()
    except IconError as exc:
        raise IconError("icon_ai_reference_error") from exc
    return data


@dataclass(frozen=True)
class IconTarget:
    name: str
    code: str
    category: bool
    draft: bool = False


class IconField(ft.Column):
    def __init__(
        self, language: str, choose: Callable[[], None], remove: Callable[[], None]
    ) -> None:
        self.preview = ft.Container(width=40, height=40, alignment=ft.Alignment.CENTER)
        self.choose_button = ft.IconButton(
            icon=ft.Icons.IMAGE_OUTLINED,
            tooltip=translate(language, "icon_choose"),
            on_click=lambda _: choose(),
        )
        self.remove_button = ft.IconButton(
            icon=ft.Icons.DELETE_OUTLINE,
            tooltip=translate(language, "icon_remove"),
            visible=False,
            on_click=lambda _: remove(),
        )
        super().__init__(
            controls=[
                ft.Text(translate(language, "icon_choose"), size=12),
                ft.Row(
                    [
                        self.preview,
                        ft.Row([self.choose_button, self.remove_button], spacing=0, tight=True),
                    ],
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    spacing=0,
                ),
            ],
            spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )

    def set_icon(self, asset: IconAsset | None) -> None:
        self.preview.content = icon_image(asset) if asset else None
        self.remove_button.visible = asset is not None


class IconDraft(IconField):
    def __init__(
        self,
        page: ft.Page,
        language: str,
        existing_icons: Iterable[IconAsset] = (),
        *,
        ai_settings: Callable[[], AISettings] | None = None,
        target: Callable[[], IconTarget] | None = None,
        reference_icons: Iterable[IconReference] = (),
        reveal_duration: Callable[[], int] = lambda: 350,
    ) -> None:
        self.owner = page
        self.language = language
        self.existing_icons = tuple(existing_icons)
        self.ai_settings = ai_settings
        self.target = target
        self.reference_icons = tuple(reference_icons)
        self.reveal_duration = reveal_duration
        self.selected: IconAsset | None = None
        super().__init__(
            language,
            lambda: self._choose(),
            lambda: self._choose(remove=True),
        )

    def _choose(self, *, remove: bool = False) -> None:
        async def select(asset: IconAsset | None) -> None:
            self.selected = asset
            self.set_icon(asset)

        show_dialog(
            self.owner,
            IconRemovalDialog(self.owner, self.language, select)
            if remove
            else IconPicker(
                self.owner,
                self.language,
                self.selected,
                select,
                existing_icons=self.existing_icons,
                ai_settings=self.ai_settings,
                target=self.target() if self.target is not None else None,
                reference_icons=self.reference_icons,
                reveal_duration=self.reveal_duration,
            ),
        )


class IconRemovalDialog(ft.AlertDialog):
    def __init__(
        self, page: ft.Page, language: str, save: Callable[[IconAsset | None], Awaitable[None]]
    ) -> None:
        self.owner = page
        self.language = language
        self.persist = save
        self.busy = False
        self.status = ft.Text(size=12, selectable=True)
        self.cancel = ft.TextButton(translate(language, "crud_cancel"), on_click=self._cancel)
        self.submit = ft.TextButton(translate(language, "crud_delete"), on_click=self._save)
        super().__init__(
            modal=True,
            scrollable=True,
            title=deletion_title(translate(language, "icon_remove")),
            content=ft.Column(
                [ft.Text(translate(language, "icon_remove_confirm")), self.status],
                tight=True,
                spacing=12,
                width=360,
            ),
            actions=[self.cancel, self.submit],
        )

    async def _save(self, event: ft.Event[ft.TextButton]) -> None:
        if self.busy:
            return

        async def remove() -> None:
            await self.persist(None)
            self.owner.pop_dialog()

        self.busy = True
        try:
            # Reset busy even if the disabling update fails, or every action stays ignored.
            self.status.value = ""
            self.cancel.disabled = self.submit.disabled = True
            self.owner.update()
            await _run_icon_action(remove, self.status, self.language)
        finally:
            self.busy = False
            self.cancel.disabled = self.submit.disabled = False
            self.owner.update()

    def _cancel(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.busy:
            self.owner.pop_dialog()


class IconPicker(EditorDialog):
    def __init__(
        self,
        page: ft.Page,
        language: str,
        current: IconAsset | None,
        save: Callable[[IconAsset | None], Awaitable[None]],
        *,
        existing_icons: Iterable[IconAsset] = (),
        conflict: bool = False,
        ai_settings: Callable[[], AISettings] | None = None,
        target: IconTarget | None = None,
        reference_icons: Iterable[IconReference] = (),
        reveal_duration: Callable[[], int] = lambda: 350,
    ) -> None:
        self.owner = page
        self.language = language
        self.persist = save
        self.reveal_duration = reveal_duration
        self.opening = current
        self.selected = current
        self.reference: IconAsset | None = None
        self.generated: IconAsset | None = None
        self.picture: Picture | None = None
        self.picture_assets: dict[str, IconAsset] = {}
        self.reference_key = NO_SAMPLE
        self.target = target
        # An edited item with an icon is offered as the opening icon, not twice.
        self.catalogue = SampleCatalogue(
            language,
            reference_icons,
            excluded=target.code if current is not None and target is not None else "",
        )
        self.sample_dialog: IconSampleDialog | None = None
        self.generate_ready = False
        self.understand_ready = False
        self.existing_icons = tuple(existing_icons)
        self.busy = False
        self.ai_settings = ai_settings
        self.ai_load_task: Future[None] | None = None
        self.generation_task: asyncio.Task[object] | None = None
        self.results = ft.Column(spacing=4)
        self.results_limit = ft.Text(self.tr("icon_results_limit"), size=12)
        self.search = ft.SearchBar(
            bar_hint_text=self.tr("icon_search"),
            view_hint_text=self.tr("icon_search"),
            bar_leading=ft.Icon(ft.Icons.SEARCH),
            controls=[],
            view_size_constraints=ft.BoxConstraints(max_height=320),
            autofocus=True,
            on_tap=self._open_search,
            on_change=self._local,
        )
        self.import_button = ft.TextButton(
            self.tr("icon_import"), icon=ft.Icons.UPLOAD_FILE, on_click=self._import
        )
        self.ai_hint = ft.Text("", size=12, visible=False)
        self.ai_prompt = ft.TextField(
            label=self.tr("icon_ai_prompt"),
            max_length=2000,
            max_lines=1,
            shift_enter=True,
            on_submit=self._generate,
            # Keeps the floating label clear of the reference field above.
            margin=ft.Margin.only(top=12),
        )
        self.ai_generate = ft.FilledButton(
            self.tr("icon_ai_generate"),
            icon=ft.Icons.AUTO_AWESOME,
            on_click=self._generate,
            disabled=True,
        )
        self.ai_cut = ft.OutlinedButton(
            self.tr("icon_picture_cut"),
            icon=ft.Icons.CROP,
            on_click=self._cut_emblem,
            disabled=True,
            visible=False,
        )
        self.generate_hint = ft.Text(
            self.tr("icon_ai_generate_unavailable"), size=12, visible=False
        )
        self.cut_hint = ft.Text(size=12, visible=False)
        self.picture_tiles = ft.Row(
            wrap=True,
            spacing=8,
            run_spacing=8,
            margin=ft.Margin.symmetric(vertical=8),
            visible=False,
        )
        self.ai_cancel = ft.TextButton(
            self.tr("icon_ai_cancel"), on_click=self._cancel_generation, visible=False
        )
        self.ai_progress = ft.ProgressRing(
            visible=False, width=20, height=20, semantics_label=self.tr("icon_ai_generating")
        )
        self.ai_status = ft.Text(size=12)
        self.ai_feedback = ft.Semantics(
            content=self.ai_status, live_region=True, exclude_semantics=True
        )
        self.references: dict[str, IconAsset | None] = {NO_SAMPLE: None, OWN_PICTURE: None}
        if current is not None:
            self.references[OPENING] = current
        for code, asset in self.catalogue.samples.items():
            self.references[assigned_key(code)] = asset
        self.reference_preview: ft.Screenshot | None = None
        # Vector samples are captured from this preview. These sides reproduce what the
        # former dropdown rendered, so the image sent to the provider stays the same.
        desktop = page.platform in {
            ft.PagePlatform.LINUX,
            ft.PagePlatform.WINDOWS,
            ft.PagePlatform.MACOS,
        }
        self.sample_side = 40 if desktop else 48
        self.sample_preview = ft.Container(
            width=self.sample_side, height=self.sample_side, alignment=ft.Alignment.CENTER
        )
        self.sample_name = ft.Text(max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)
        self.sample_path = ft.Text(
            size=12,
            color=ft.Colors.ON_SURFACE_VARIANT,
            max_lines=2,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
        self.ai_reference = ft.ListTile(
            leading=self.sample_preview,
            title=ft.Column([self.sample_name, self.sample_path], spacing=0, tight=True),
            trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT),
            min_height=56,
            content_padding=ft.Padding.symmetric(horizontal=12),
            on_click=self._open_samples,
        )
        self.ai_reference_row = ft.Column(
            [
                ft.Text(self.tr("icon_ai_reference"), size=12),
                # The card gives the field its outline and clips the native ripple.
                ft.Card(
                    content=self.ai_reference,
                    margin=0,
                    elevation=0,
                    bgcolor=ft.Colors.TRANSPARENT,
                    shape=ft.RoundedRectangleBorder(
                        radius=4, side=ft.BorderSide(1, ft.Colors.OUTLINE)
                    ),
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                ),
            ],
            spacing=4,
            tight=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        self._use_reference(NO_SAMPLE)
        self.ai_section = ft.ExpansionTile(
            title=self.tr("icon_ai_title"),
            controls=[
                ft.Container(
                    ft.Text(self.tr("icon_ai_notice"), size=12),
                    padding=ft.Padding.only(bottom=8),
                ),
                self.ai_reference_row,
                self.picture_tiles,
                self.ai_prompt,
                ft.Row(
                    [self.ai_generate, self.ai_cut, self.ai_progress, self.ai_cancel], wrap=True
                ),
                self.generate_hint,
                self.cut_hint,
                self.ai_feedback,
            ],
            expanded_cross_axis_alignment=ft.CrossAxisAlignment.STRETCH,
            maintain_state=True,
            visible=False,
        )
        self.remove = ft.TextButton(
            self.tr("icon_remove"), icon=ft.Icons.DELETE_OUTLINE, on_click=self._remove
        )
        self.preview = ft.Row(spacing=8)
        self.selection_license = ft.Text(size=12)
        self.selection_rights = ft.Text(self.tr("icon_ai_rights_notice"), size=12, visible=False)
        self.credit = ft.Text(size=12, selectable=True)
        self.license_text = ft.Text(size=12, selectable=True)
        self.status = ft.Text(size=12)
        self.feedback = ft.Semantics(content=self.status, live_region=True, exclude_semantics=True)
        self.progress = ft.ProgressRing(visible=False, width=20, height=20)
        self.cancel = ft.TextButton(self.tr("crud_cancel"), on_click=self._cancel)
        self.submit = ft.TextButton(self.tr("icon_save"), on_click=self._save)
        self.selection_panel = ft.Container(
            content=ft.Column(
                [
                    ft.Text(self.tr("icon_selected"), weight=ft.FontWeight.W_600),
                    self.preview,
                    self.selection_license,
                    self.selection_rights,
                    self.remove,
                    ft.ExpansionTile(
                        title=self.tr("icon_attribution"),
                        controls=[self.credit, self.license_text],
                        maintain_state=True,
                    ),
                ],
                tight=True,
                spacing=8,
            ),
            bgcolor=ft.Colors.SURFACE_CONTAINER,
            border_radius=12,
            padding=12,
            key=ft.ScrollKey("icon-selection"),
        )
        target_controls: list[ft.Control] = []
        if target is not None:
            name_label = self.tr("category_name" if target.category else "account_name")
            code_label = self.tr("category_path" if target.category else "account_code")
            details: list[ft.Control] = []
            if target.draft:
                details.append(ft.Text(self.tr("icon_target_draft"), size=12))
            details.extend(
                [
                    ft.Text(
                        f"{name_label}: ",
                        spans=[
                            ft.TextSpan(
                                target.name.strip() or self.tr("icon_target_empty"),
                                style=ft.TextStyle(weight=ft.FontWeight.BOLD),
                            )
                        ],
                    ),
                    ft.Text(
                        f"{code_label}: ",
                        spans=[
                            ft.TextSpan(
                                target.code.strip() or self.tr("icon_target_empty"),
                                style=ft.TextStyle(weight=ft.FontWeight.BOLD),
                            )
                        ],
                        size=12,
                    ),
                ]
            )
            target_controls.append(ft.Column(details, tight=True, spacing=2))
        self.body = ft.Column(
            [
                *target_controls,
                self.search,
                ft.Text(self.tr("icon_privacy"), size=12),
                self.import_button,
                self.ai_hint,
                self.ai_section,
                ft.Text(self.tr("icon_conflicts"), visible=conflict, color=ft.Colors.ERROR),
                self.progress,
                self.feedback,
                self.selection_panel,
            ],
            width=420,
            max_height=560,
            scroll=ft.ScrollMode.AUTO,
            tight=True,
            spacing=8,
        )
        # The picker continues its parent's task, so it is full screen on phones
        # even when it is stacked on an editor.
        super().__init__(
            self.tr("icon_choose"),
            self.body,
            [self.cancel, self.submit],
            compact=lambda: (page.width or 600) <= 599,
            full_screen=True,
            width=420,
        )
        self._selection()
        self._show(search_icons("", self.existing_icons))

    def _apply_layout(self, width: float | None = None) -> None:
        super()._apply_layout(width)
        # The top padding leaves room for the floating label above the cursor.
        self.ai_prompt.scroll_padding = (
            ft.Padding.only(left=20, top=28, right=20, bottom=_PROMPT_REVEAL)
            if self._compact()
            else 20
        )
        self._emphasize()

    def _emphasize(self) -> None:
        """On a phone, give an unsaved choice's save action the strongest button."""
        unsaved = self._compact() and not self.busy and self.selected != self.opening
        self.submit.style = (
            ft.ButtonStyle(bgcolor=ft.Colors.PRIMARY, color=ft.Colors.ON_PRIMARY)
            if unsaved
            else None
        )
        self.ai_generate.style = (
            ft.ButtonStyle(
                bgcolor=ft.Colors.SECONDARY_CONTAINER, color=ft.Colors.ON_SECONDARY_CONTAINER
            )
            # An explicit colour would also paint over the disabled state.
            if unsaved and self.generate_ready
            else None
        )

    def did_mount(self) -> None:
        if self.ai_settings is not None:
            self.ai_load_task = self.owner.run_task(self._load_ai)

    def will_unmount(self) -> None:
        if self.ai_load_task is not None:
            self.ai_load_task.cancel()
        if self.generation_task is not None:
            self.generation_task.cancel()

    async def _load_ai(self) -> None:
        if self.ai_settings is None:
            return
        try:
            settings = self.ai_settings()
            generate_ready, generate_hint = await self._capability(settings, Capability.GENERATE)
            understand_ready, _ = await self._capability(settings, Capability.UNDERSTAND)
            self.generate_ready = generate_ready
            self.understand_ready = understand_ready
            self.ai_section.visible = generate_ready or understand_ready
            self.generate_hint.visible = not generate_ready
            hint = "" if self.ai_section.visible else generate_hint
            self.ai_hint.value = self.tr(hint) if hint else ""
            self.ai_hint.visible = bool(hint)
            self._set_ai_enabled()
            self._picture_controls()
        except AIError as exc:
            logger.warning("Could not load AI icon settings (code=%s)", exc.code)
            self.ai_hint.value = self.tr(exc.code)
            self.ai_hint.visible = True
        except Exception as exc:
            _log_private_failure("Could not load AI icon settings", exc)
            self.ai_hint.value = self.tr("ai_settings_error")
            self.ai_hint.visible = True
        self.owner.update()

    async def _capability(self, settings: AISettings, capability: Capability) -> tuple[bool, str]:
        """Report whether a capability is usable and, if not, what is missing."""
        model = await settings.selected_model(capability)
        if model is not None:
            if await settings.has_key(model.provider):
                return True, ""
            return False, "icon_ai_key_hint"
        providers = {item.provider for item in settings.models(capability)}
        has_key = any([await settings.has_key(provider) for provider in providers])
        return False, "icon_ai_model_hint" if has_key else "icon_ai_key_hint"

    def _set_ai_enabled(self) -> None:
        self.ai_generate.disabled = self.busy or not self.generate_ready
        self.ai_cut.disabled = self.busy or not self.understand_ready
        self._emphasize()

    def _picture_controls(self) -> None:
        active = self.reference_key == OWN_PICTURE and self.picture is not None
        self.picture_tiles.visible = active
        self.ai_cut.visible = active
        self.cut_hint.visible = active
        self.cut_hint.value = self.tr(
            "icon_picture_cut_hint" if self.understand_ready else "icon_ai_understand_unavailable"
        )

    def tr(self, key: str) -> str:
        return translate(self.language, key)

    def _feedback(self) -> None:
        self.ai_feedback.label = self.ai_status.value
        self.feedback.label = self.status.value

    def _selection(self) -> None:
        asset = self.selected
        self.preview.controls = (
            [icon_image(asset, size=48), ft.Text(asset.label, expand=True)]
            if asset
            else [ft.Text(self.tr("icon_none"))]
        )
        self.credit.value = (
            f"{asset.source}\n{asset.attribution}\n{asset.license}\n{asset.license_url}"
            if asset
            else ""
        )
        self.license_text.value = asset.license_text if asset else ""
        self.selection_license.value = asset.license if asset else ""
        self.selection_rights.visible = asset is not None and asset is self.generated
        self.remove.disabled = asset is None
        self._emphasize()
        for button in self.picture_tiles.controls:
            assert isinstance(button, ft.OutlinedButton)
            chosen = asset is not None and self.picture_assets.get(button.data) is asset
            button.style = ft.ButtonStyle(
                shape=ft.RoundedRectangleBorder(radius=12),
                side=ft.BorderSide(2, ft.Colors.PRIMARY if chosen else ft.Colors.OUTLINE_VARIANT),
                bgcolor=ft.Colors.SECONDARY_CONTAINER if chosen else ft.Colors.TRANSPARENT,
                padding=8,
            )

    def _show(self, assets: list[IconAsset]) -> None:
        controls: list[ft.Control] = [
            ft.TextButton(
                content=ft.Row(
                    [icon_image(asset), ft.Text(asset.label, expand=True)],
                    spacing=8,
                ),
                tooltip=f"{asset.license} · {asset.attribution}",
                data=asset,
                on_click=self._choose,
            )
            for asset in assets
        ] or [
            ft.Container(
                ft.Text(self.tr("icon_no_results")),
                padding=ft.Padding.only(left=12, right=12, bottom=12),
            )
        ]
        # The open search route refreshes when the SearchBar's suggestions change.
        self.results = ft.Column(controls, spacing=4)
        self.search.controls = [
            ft.Container(
                self.results_limit,
                padding=ft.Padding.only(left=12, top=8, right=12, bottom=4),
            ),
            SearchSuggestionsKeyboard(self.results),
        ]

    async def _open_search(self, event: ft.Event[ft.SearchBar]) -> None:
        if not self.busy:
            await self.search.open_view()

    def _open_samples(self, event: ft.Event[ft.ListTile]) -> None:
        if self.busy or (self.sample_dialog is not None and self.sample_dialog.open):
            return
        self.sample_dialog = IconSampleDialog(
            self.owner,
            self.catalogue,
            selected=self.reference_key,
            opening=self.opening,
            edited=self.target.code.strip() if self.target is not None else "",
            category=self.target is None or self.target.category,
            image=icon_image,
            choose=self._choose_sample,
        )
        show_dialog(self.owner, self.sample_dialog)

    async def _choose_sample(self, key: str) -> None:
        if self.busy:
            return
        if key == OWN_PICTURE:
            await self._pick_picture()
            return
        if key not in self.references:
            raise IconError("icon_ai_reference_error")
        self._use_reference(key)
        self.owner.update()

    def _use_reference(self, key: str) -> None:
        self.reference_key = key
        self.reference = self.references[key]
        self.reference_preview = (
            ft.Screenshot(icon_image(self.reference, size=self.sample_side))
            if self.reference
            else None
        )
        self.sample_preview.content = self.reference_preview or ft.Icon(ft.Icons.BLOCK)
        fixed = {
            NO_SAMPLE: "icon_ai_reference_none",
            OWN_PICTURE: "icon_ai_reference_picture",
            OPENING: "icon_ai_reference_opening",
        }
        if key in fixed:
            self.sample_name.value, self.sample_path.value = self.tr(fixed[key]), ""
        else:
            identifier = assigned_identifier(key)
            self.sample_name.value = self.catalogue.name(identifier)
            self.sample_path.value = self.catalogue.path(identifier)
        self.sample_path.visible = bool(self.sample_path.value)
        self._picture_controls()

    async def _pick_picture(self) -> None:
        previous = self.reference_key
        chosen = False

        async def pick() -> None:
            nonlocal chosen
            files = await ft.FilePicker().pick_files(
                allow_multiple=False,
                with_data=True,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["png", "jpg", "jpeg", "webp"],
            )
            if not files:
                return
            file = files[0]
            if file.size > MAX_SOURCE:
                raise IconError("icon_picture_size")
            if file.bytes is None:
                raise IconError("icon_import_failed")
            picture = await asyncio.to_thread(
                prepare_picture, file.bytes, upload_limit=MAX_IMAGE_BYTES
            )
            assets = {"whole": self._picture_asset(picture.whole)}
            if picture.trimmed is not None:
                assets["trimmed"] = self._picture_asset(picture.trimmed)
            self.picture = picture
            self.picture_assets = assets
            self.references[OWN_PICTURE] = assets["whole"]
            self.picture_tiles.controls = [self._tile(key) for key in assets]
            chosen = True

        self.ai_progress.semantics_label = self.tr("icon_picture_working")
        try:
            await self._run(pick, private=True)
        finally:
            # Cancelling the file picker, or an unusable file, restores the previous choice.
            self._use_reference(OWN_PICTURE if chosen else previous)
            self.owner.update()

    def _picture_asset(self, data: bytes) -> IconAsset:
        return IconAsset(
            self.tr("icon_imported"),
            data,
            False,
            self.tr("icon_imported"),
            self.tr("icon_user_license"),
            self.tr("icon_import_notice"),
        )

    def _tile(self, key: str) -> ft.OutlinedButton:
        label = self.tr(_PICTURE_TILES[key])
        return ft.OutlinedButton(
            content=ft.Column(
                [
                    ft.Image(
                        src=self.picture_assets[key].data,
                        width=64,
                        height=64,
                        fit=ft.BoxFit.CONTAIN,
                        exclude_from_semantics=True,
                    ),
                    ft.Text(label, size=12, text_align=ft.TextAlign.CENTER),
                ],
                tight=True,
                spacing=4,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            width=96,
            height=120,  # Equal tiles with room for a two-line label.
            data=key,
            on_click=self._choose_tile,
        )

    def _choose_tile(self, event: ft.Event[ft.OutlinedButton]) -> None:
        self._select(self.picture_assets[event.control.data])

    async def _choose(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.busy:
            await self.search.close_view()
            self._select(event.control.data)

    def _select(self, asset: IconAsset) -> None:
        if self.busy:
            return
        self.selected = asset
        self.ai_status.value = ""
        self._feedback()
        self._selection()
        self.owner.update()

    def _remove(self, event: ft.Event[ft.TextButton]) -> None:
        if self.busy:
            return
        self.selected = None
        self.ai_status.value = ""
        self._feedback()
        self._selection()
        self.owner.update()

    async def _local(self, event: ft.Event[ft.SearchBar]) -> None:
        if not self.busy:
            self.status.value = ""
            self._feedback()
            self._show(search_icons(self.search.value or "", self.existing_icons))
            self.owner.update()
            await self.search.open_view()

    async def _run(
        self,
        action: Callable[[], Awaitable[None]],
        *,
        private: bool = False,
        errors: dict[str, str] = _AI_ERRORS,
    ) -> None:
        if self.busy:
            return
        self.busy = True
        status = self.ai_status if private else self.status
        progress = self.ai_progress if private else self.progress
        try:
            # Reset busy even if the disabling update fails, or every action stays ignored.
            self.status.value = ""
            self.ai_status.value = ""
            self._feedback()
            progress.visible = True
            for control in (
                self.search,
                self.import_button,
                self.cancel,
                self.submit,
                self.results,
                self.remove,
                self.ai_prompt,
                self.ai_reference,
                self.picture_tiles,
            ):
                control.disabled = True
            self._set_ai_enabled()
            self.owner.update()
            await _run_icon_action(action, status, self.language, private=private, errors=errors)
        finally:
            self.busy = False
            progress.visible = False
            for control in (
                self.search,
                self.import_button,
                self.cancel,
                self.submit,
                self.results,
                self.ai_prompt,
                self.ai_reference,
                self.picture_tiles,
            ):
                control.disabled = False
            self._set_ai_enabled()
            self._selection()
            self._feedback()
            self.owner.update()

    async def _import(self, event: ft.Event[ft.TextButton]) -> None:
        async def pick() -> None:
            files = await ft.FilePicker().pick_files(
                allow_multiple=False,
                with_data=True,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["png", "jpg", "jpeg", "webp", "svg"],
            )
            if not files:
                return
            file = files[0]
            if file.size > MAX_INPUT:
                raise IconError("icon_size")
            if file.bytes is None:
                raise IconError("icon_import_failed")
            data, _ = await asyncio.to_thread(normalize_image, file.bytes)
            asset = IconAsset(
                self.tr("icon_imported"),
                data,
                False,
                self.tr("icon_imported"),
                self.tr("icon_user_license"),
                self.tr("icon_import_notice"),
            )
            self.selected = asset
            self._selection()
            self.status.value = self.tr("icon_import_notice")

        await self._run(pick)

    def _can_start(self, button: ft.FilledButton | ft.OutlinedButton) -> bool:
        return not (
            self.busy
            or not self.open
            or not self.owner._dialogs.controls
            or self.owner._dialogs.controls[-1] is not self
            or self.disabled
            or self.ai_section.disabled
            or not self.ai_section.visible
            or self.ai_prompt.disabled
            or button.disabled
            or not button.visible
        )

    async def _generate(self, event: ft.Event) -> None:
        settings_factory = self.ai_settings
        if settings_factory is None or not self._can_start(self.ai_generate):
            return
        description = (self.ai_prompt.value or "").strip()
        if not description:
            self.ai_status.value = self.tr("icon_ai_prompt_required")
            self._feedback()
            self.owner.update()
            return

        generated = False

        async def generate() -> None:
            nonlocal generated
            settings = settings_factory()
            adapt = await settings.adapt_generated_icons()
            prompt = (_ADAPTIVE_PROMPT if adapt else "") + _ICON_PROMPT + description
            reference = self.reference
            picture = self.picture if self.reference_key == OWN_PICTURE else None
            attribution = self.tr("icon_ai_rights_notice")
            if reference is not None:
                attribution += (
                    f"\n{self.tr('icon_ai_reference_source')}: {reference.label}\n"
                    f"{reference.source}\n{reference.attribution}\n"
                    f"{reference.license}\n{reference.license_url}"
                )
                if len(attribution) > 32768:
                    raise IconError("icon_ai_reference_error")
                if picture is not None:
                    reference_data = picture.upload
                else:
                    reference_data = await self._reference_data(reference)
                image = await AIService(settings).generate_image(
                    _REFERENCE_PROMPT + prompt,
                    reference_image=reference_data,
                )
            else:
                image = await AIService(settings).generate_image(prompt)
            data, _ = await asyncio.to_thread(
                normalize_generated_image, image.data, require_transparency=adapt
            )
            asset = await asyncio.to_thread(
                IconAsset,
                self.tr("icon_ai_generated"),
                data,
                False,
                self.tr("icon_ai_generated"),
                self.tr("icon_ai_rights"),
                attribution,
                reference.license_url if reference else "",
                reference.license_text if reference else "",
                adaptive_neutrals=adapt,
            )
            self.generated = asset
            self.selected = asset
            self._selection()
            self.ai_generate.content = self.tr("icon_ai_generate_again")
            self.ai_status.value = self.tr("icon_ai_ready")
            generated = True

        self.ai_progress.semantics_label = self.tr("icon_ai_generating")
        await self._run_ai(generate, "icon_ai_cancel", "icon_ai_cancelled")
        if (
            generated
            and self.open
            and self.owner._dialogs.controls
            and self.owner._dialogs.controls[-1] is self
        ):
            await self.body.scroll_to(
                scroll_key=self.selection_panel.key, duration=self.reveal_duration()
            )

    async def _reference_data(self, reference: IconAsset) -> bytes:
        """Render an existing icon as a validated PNG reference."""
        if self.reference_preview is None:
            raise IconError("icon_ai_reference_error")
        data = reference.data
        vector = data.lstrip().startswith((b"<svg", b"<?xml"))
        if vector:
            try:
                data = await asyncio.wait_for(
                    self.reference_preview.capture(pixel_ratio=3.0),
                    timeout=_CAPTURE_TIMEOUT,
                )
            except TimeoutError as exc:
                raise IconError("icon_ai_reference_error") from exc
        return await asyncio.to_thread(
            _validate_reference, data, monochrome=vector and reference.monochrome
        )

    async def _cut_emblem(self, event: ft.Event[ft.OutlinedButton]) -> None:
        settings_factory = self.ai_settings
        picture = self.picture
        if settings_factory is None or picture is None or not self._can_start(self.ai_cut):
            return
        hint = self.ai_prompt.value or ""

        async def cut() -> None:
            box = await AIService(settings_factory()).understand_structured(
                picture.upload,
                "image/png",
                emblem_prompt(hint),
                schema=EMBLEM_BOX_SCHEMA,
                validate=parse_emblem_box,
            )
            data = await asyncio.to_thread(cut_emblem, picture.source, box)
            asset = self._picture_asset(data)
            added = "emblem" not in self.picture_assets
            self.picture_assets["emblem"] = asset
            if added:
                self.picture_tiles.controls.append(self._tile("emblem"))
            else:
                tile = self.picture_tiles.controls[-1]
                assert isinstance(tile, ft.OutlinedButton)
                assert isinstance(tile.content, ft.Column)
                image = tile.content.controls[0]
                assert isinstance(image, ft.Image)
                image.src = data
            self.selected = asset
            self.ai_status.value = self.tr("icon_picture_cut_ready")

        self.ai_progress.semantics_label = self.tr("icon_picture_working")
        await self._run_ai(
            cut, "icon_picture_cut_cancel", "icon_picture_cut_cancelled", errors=_CUT_ERRORS
        )

    async def _run_ai(
        self,
        action: Callable[[], Awaitable[None]],
        cancel_label: str,
        cancelled: str,
        *,
        errors: dict[str, str] = _AI_ERRORS,
    ) -> None:
        self.generation_task = asyncio.current_task()
        self.ai_cancel.content = self.tr(cancel_label)
        self.ai_cancel.visible = True
        try:
            await self._run(action, private=True, errors=errors)
        except asyncio.CancelledError:
            self.ai_status.value = self.tr(cancelled)
            self._feedback()
            self.owner.update()
        finally:
            self.generation_task = None
            self.ai_cancel.visible = False
            self.owner.update()

    def _cancel_generation(self, event: ft.Event[ft.TextButton]) -> None:
        if self.generation_task is not None:
            self.generation_task.cancel()

    async def _save(self, event: ft.Event[ft.TextButton]) -> None:
        async def save() -> None:
            await self.persist(self.selected)
            self.owner.pop_dialog()

        await self._run(save)

    def _cancel(self, event: ft.Event[ft.TextButton]) -> None:
        if not self.busy:
            self.owner.pop_dialog()
