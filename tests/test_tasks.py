import asyncio
import io
import json
import math
import shutil
import subprocess
import sys
import tomllib
from base64 import b64encode
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock
from zipfile import ZipFile

import flet_desktop
import pytest
from flet_platform_assets import IconOptions, render_icons, write
from invoke.collection import Collection
from invoke.context import Context
from invoke.exceptions import Exit
from invoke.program import Program
from PIL import Image, ImageChops
from PIL.IcoImagePlugin import IcoImageFile

import tasks
from tools import android_emulator, engine_build

BUILD_WHEELS = engine_build.build_wheels


@pytest.fixture(autouse=True)
def skip_engine_wheels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep other build tests away from Rust; the engine tests call ``BUILD_WHEELS``."""
    monkeypatch.setattr(engine_build, "build_wheels", lambda target, extra, execute: None)


def test_client_fingerprint_ignores_generated_android_build_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("pyproject.toml", "uv.lock"):
        (tmp_path / name).write_text("test")
    for name in ("browser-history-bridge", "finance-saf", "notification-bridge", "popup-keyboard"):
        extension = tmp_path / "extensions" / name
        extension.mkdir(parents=True)
        (extension / "pyproject.toml").write_text("test")
    android = tmp_path / "extensions/notification-bridge/src/flutter/notification_bridge/android"
    android.mkdir(parents=True)
    source = android / "build.gradle.kts"
    source.write_text("source")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    original = tasks.web_client_fingerprint()
    generated = android / ".gradle" / "cache"
    generated.parent.mkdir()
    generated.write_text("generated")
    assert tasks.web_client_fingerprint() == original
    source.write_text("changed source")
    assert tasks.web_client_fingerprint() != original


@pytest.mark.parametrize(
    "release,next_release,expected",
    [("", False, "0.4.9"), ("0.5.0", False, "0.5.0"), ("", True, "0.4.10")],
)
def test_screenshots_task_passes_current_or_requested_release(
    monkeypatch: pytest.MonkeyPatch, release: str, next_release: bool, expected: str
) -> None:
    execute = MagicMock()
    published = MagicMock(return_value="0.4.10")
    monkeypatch.setattr(tasks, "execute", execute)
    monkeypatch.setattr(tasks.release_tools, "published_release_version", published)
    monkeypatch.setattr(tasks, "compile_translations", MagicMock())
    monkeypatch.setattr(
        tasks, "require_web_dev_client", lambda: tasks.ROOT / "build/web-dev-client"
    )
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.4.9", 57))
    arguments = [
        "inv",
        "screenshots",
        *(["--release", release] if release else []),
        *(["--next-release"] if next_release else []),
    ]
    Program(namespace=Collection(tasks.screenshots)).run(arguments, exit=False)
    execute.assert_called_once_with(
        sys.executable,
        "-m",
        "tools.screenshots",
        "--release",
        expected,
        "--client",
        str(tasks.ROOT / "build/web-dev-client"),
        env={"PYTHONPATH": str(tasks.ROOT / "src")},
    )
    if next_release:
        published.assert_called_once_with(tasks.ROOT, next_patch=True)
    else:
        published.assert_not_called()


def test_screenshots_rejects_conflicting_version_options_before_query_or_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = MagicMock()
    execute = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "published_release_version", published)
    monkeypatch.setattr(tasks, "execute", execute)
    with pytest.raises(Exit, match="either --release or --next-release"):
        tasks.screenshots(Context(), release="0.5.0", next_release=True)
    published.assert_not_called()
    execute.assert_not_called()


def test_version_command_prints_only_published_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    published = MagicMock(return_value="0.4.9")
    monkeypatch.setattr(tasks.release_tools, "published_release_version", published)
    Program(namespace=Collection(tasks.version)).run(["inv", "version"], exit=False)
    assert capsys.readouterr().out == "0.4.9\n"
    published.assert_called_once_with(tasks.ROOT)


@pytest.mark.parametrize("operation", ["version", "screenshots-next"])
def test_release_query_failure_is_an_error_and_does_not_capture(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], operation: str
) -> None:
    failure = RuntimeError("GitHub release query failed")
    published = MagicMock(side_effect=failure)
    execute = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "published_release_version", published)
    monkeypatch.setattr(tasks, "execute", execute)
    with pytest.raises(Exit, match="GitHub release query failed") as error:
        if operation == "version":
            tasks.version(Context())
        else:
            tasks.screenshots(Context(), next_release=True)
    assert error.value.code == 1
    assert error.value.__cause__ is failure
    assert capsys.readouterr().out == ""
    execute.assert_not_called()


def _icon_artwork_mask(image: Image.Image) -> Image.Image:
    background = Image.new("RGB", image.size, tasks.ANDROID_ICON_BACKGROUND)
    red, green, blue = ImageChops.difference(image.convert("RGB"), background).split()
    foreground = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(
        [0] * 9 + [255] * 247
    )
    opaque = image.convert("RGBA").getchannel("A").point([0] * 128 + [255] * 128)
    return ImageChops.multiply(foreground, opaque)


def _icon_pixel(image: Image.Image, point: tuple[int, int]) -> tuple[float, ...]:
    value = image.getpixel(point)
    assert isinstance(value, tuple)
    return value


def test_canonical_app_icon_contains_the_mint_ledger_artwork() -> None:
    with Image.open(tasks.ROOT / "assets/icon.png") as icon:
        assert icon.size == (1024, 1024)
        assert icon.mode == "RGBA"
        assert _icon_pixel(icon, (0, 0))[3] == 0
        assert _icon_pixel(icon, (512, 512))[3] == 255
        rim = _icon_pixel(icon, (512, 15))
        assert rim[1] > 70 and rim[1] > rim[0] * 3 and rim[2] < 120
        mint = _icon_pixel(icon, (512, 110))
        assert mint[1] > 230 and mint[2] > 220
        paper = _icon_pixel(icon, (300, 250))
        assert min(paper[:3]) > 240
        currency = _icon_pixel(icon, (512, 480))
        assert currency[0] < 20 and currency[1] < 100 and currency[2] < 70
        ledger_stroke = _icon_pixel(icon, (512, 640))
        assert ledger_stroke[1] > 120 and ledger_stroke[1] > ledger_stroke[0] * 3
        # Mint's green leans less towards blue than the teal it replaced.
        assert rim[1] - rim[2] >= 35
        peach = _icon_pixel(icon, (610, 700))
        assert peach[0] > 240 and 160 < peach[1] < 210 and 130 < peach[2] < peach[1]
        pencil = _icon_pixel(icon, (690, 700))
        assert pencil[0] < 100 and pencil[0] > pencil[1] > pencil[2]


def test_android_icon_background_matches_the_canonical_field() -> None:
    with (tasks.ROOT / "pyproject.toml").open("rb") as stream:
        configured = tomllib.load(stream)["tool"]["flet"]["android"]["adaptive_icon_background"]
    assert configured == tasks.ANDROID_ICON_BACKGROUND
    with Image.open(tasks.ROOT / "assets/icon.png") as icon:
        field = _icon_pixel(icon, (110, 512))
    background = Image.new("RGB", (1, 1), configured).getpixel((0, 0))
    assert isinstance(background, tuple)
    assert all(abs(a - b) <= 3 for a, b in zip(field[:3], background, strict=True))


@pytest.mark.parametrize(
    "arguments,version,resume,with_screenshots",
    [
        ([], "", False, False),
        (["--resume"], "", True, False),
        (["--version", "1.0.0"], "1.0.0", False, False),
        (["--version", "0.4.0", "--resume"], "0.4.0", True, False),
        (["--with-screenshots"], "", False, True),
        (["--version", "0.5.0", "--with-screenshots"], "0.5.0", False, True),
    ],
)
def test_release_cli_accepts_automatic_or_explicit_versions(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    version: str,
    resume: bool,
    with_screenshots: bool,
) -> None:
    start = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    Program(namespace=Collection(tasks.release)).run(["inv", "release", *arguments], exit=False)
    start.assert_called_once()
    assert start.call_args.args == (tasks.ROOT, version)
    assert start.call_args.kwargs["resume"] == resume
    assert callable(start.call_args.kwargs["capture_screenshots"]) == with_screenshots


@pytest.mark.parametrize(
    "arguments,stage,base,expected",
    [
        (["--prerelease", "rc"], "rc", "", "0.5.0-rc1"),
        (["--version", "0.5.0", "--prerelease", "rc"], "rc", "0.5.0", "0.5.0-rc1"),
        (["--version", "0.5.0", "--prerelease", "beta"], "beta", "0.5.0", "0.5.0-beta1"),
    ],
)
def test_release_cli_derives_a_prerelease_version(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    stage: str,
    base: str,
    expected: str,
) -> None:
    staged = MagicMock(return_value=expected)
    start = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "staged_release_version", staged)
    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    Program(namespace=Collection(tasks.release)).run(["inv", "release", *arguments], exit=False)
    staged.assert_called_once_with(tasks.ROOT, stage, base=base, resume=False)
    assert start.call_args.args == (tasks.ROOT, expected)


def test_release_cli_requires_a_known_prerelease_stage(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    Program(namespace=Collection(tasks.release)).run(
        ["inv", "release", "--prerelease", "gamma"], exit=False
    )
    assert "alpha, beta or rc" in capsys.readouterr().err
    start.assert_not_called()


@pytest.mark.parametrize(
    "arguments,message",
    [
        (["--auto-notes", "--no-notes"], "only one of"),
        (["--auto-notes", "--notes", "x.md"], "only one of"),
        (["--notes", "x.md", "--no-notes"], "only one of"),
        (["--yes"], "--yes only applies"),
        (["--yes", "--no-notes"], "--yes only applies"),
    ],
)
def test_release_cli_rejects_contradictory_notes_flags_before_anything_else(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    message: str,
) -> None:
    staged = MagicMock()
    start = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "staged_release_version", staged)
    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    Program(namespace=Collection(tasks.release)).run(
        ["inv", "release", "--prerelease", "alpha", *arguments], exit=False
    )
    assert message in capsys.readouterr().err
    staged.assert_not_called()
    start.assert_not_called()


@pytest.mark.parametrize(
    "arguments,mode,path,assume_yes",
    [
        ([], "default", None, False),
        (["--auto-notes"], "auto", None, False),
        (["--auto-notes", "--yes"], "auto", None, True),
        (["--no-notes"], "none", None, False),
        (["--notes", "notes.md"], "path", Path("notes.md").resolve(), False),
    ],
)
def test_release_cli_passes_the_notes_choice_to_the_release(
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    mode: str,
    path: Path | None,
    assume_yes: bool,
) -> None:
    start = MagicMock()
    prepare = MagicMock(return_value=None)
    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    monkeypatch.setattr(tasks.release_notes, "prepare_notes", prepare)
    monkeypatch.setattr(tasks.sys.stdin, "isatty", lambda: True)
    Program(namespace=Collection(tasks.release)).run(["inv", "release", *arguments], exit=False)
    provider = start.call_args.kwargs["notes"]
    assert provider("owner/repo", "0.5.0", [], True) is None
    prepare.assert_called_once_with(
        tasks.ROOT,
        "owner/repo",
        "0.5.0",
        [],
        mode=mode,
        path=path,
        assume_yes=assume_yes,
        interactive=True,
        check_head=False,
    )


def test_release_notes_task_gathers_context_and_optionally_drafts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gather = MagicMock(return_value=Path("context.md"))
    draft = MagicMock(return_value=Path("notes.md"))
    staged = MagicMock(return_value="0.5.0-alpha2")
    fetch = MagicMock()
    monkeypatch.setattr(tasks.release_tools, "run", fetch)
    monkeypatch.setattr(tasks.release_tools, "repository", lambda root: "owner/repo")
    monkeypatch.setattr(tasks.release_tools, "release_summaries", lambda root, repo: [])
    monkeypatch.setattr(tasks.release_tools, "staged_release_version", staged)
    monkeypatch.setattr(tasks.release_notes, "gather_context", gather)
    monkeypatch.setattr(tasks.release_notes, "draft_notes", draft)
    tasks.release_notes_task(Context(), version="0.5.0", prerelease="alpha", context_only=True)
    fetch.assert_called_with(tasks.ROOT, "git", "fetch", "origin", "main", "--tags")
    staged.assert_called_once_with(tasks.ROOT, "alpha", base="0.5.0")
    gather.assert_called_once_with(tasks.ROOT, "owner/repo", "0.5.0-alpha2", [])
    draft.assert_not_called()
    tasks.release_notes_task(Context(), version="0.5.0", prerelease="alpha")
    draft.assert_called_once_with(tasks.ROOT, "0.5.0-alpha2", Path("context.md"))
    assert "notes.md" in capsys.readouterr().out


def test_release_notes_task_reports_failures_as_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks.release_tools, "run", MagicMock())
    monkeypatch.setattr(tasks.release_tools, "repository", lambda root: "owner/repo")
    monkeypatch.setattr(tasks.release_tools, "release_summaries", lambda root, repo: [])
    monkeypatch.setattr(
        tasks.release_notes, "gather_context", MagicMock(side_effect=RuntimeError("No base"))
    )
    with pytest.raises(Exit, match="No base"):
        tasks.release_notes_task(Context(), version="0.5.0")


def test_release_screenshots_rebuilds_client_and_uses_resolved_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = MagicMock()
    steps: list[str] = []
    context = Context()

    def build(received: Context) -> None:
        assert received is context
        steps.append("build")

    def capture(received: Context, release: str = "", next_release: bool = False) -> None:
        assert received is context
        assert release == "0.5.3" and not next_release
        steps.append("capture")

    monkeypatch.setattr(tasks.release_tools, "start_release", start)
    monkeypatch.setattr(tasks, "build_web_client", build)
    monkeypatch.setattr(tasks, "screenshots", capture)
    tasks.release(context, with_screenshots=True)
    callback = start.call_args.kwargs["capture_screenshots"]
    assert callback("0.5.3") == (
        "docs/screenshots/home-desktop.png",
        "docs/screenshots/expense-mobile.png",
        "docs/screenshots/navigation-mobile.png",
        "docs/screenshots/home-mobile.png",
        "docs/screenshots/budgets-desktop.png",
        "docs/screenshots/reports-desktop.png",
        "docs/user-guide.md",
    )
    assert steps == ["build", "capture"]


@pytest.mark.parametrize("target", ["linux", "windows"])
def test_desktop_icon_is_large_transparent_and_keeps_android_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    source = tasks.ROOT / "assets/icon.png"
    shutil.copyfile(source, assets / "icon.png")
    original = source.read_bytes()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.2.2"\n[tool.flet]\nbuild_number = 19\n'
    )
    image = tasks.desktop_icon()
    assert image.mode == "RGBA" and image.size == (1024, 1024)
    alpha = image.getchannel("A")
    bounds = alpha.getbbox()
    assert bounds is not None
    assert max(bounds[2] - bounds[0], bounds[3] - bounds[1]) >= 940
    assert min(bounds[0], bounds[1], 1024 - bounds[2], 1024 - bounds[3]) >= 36
    assert alpha.getpixel((0, 0)) == alpha.getpixel((1023, 1023)) == 0
    assert alpha.getextrema() == (0, 255)
    assert alpha.getpixel((128, 128)) == 0
    assert alpha.getpixel((512, 64)) == 255
    assert alpha.getpixel((64, 512)) == 255
    assert alpha.getpixel((512, 960)) == 255
    assert alpha.getpixel((960, 512)) == 255
    with Image.open(source) as canonical:
        expected = canonical.convert("RGBA").resize((944, 944), Image.Resampling.LANCZOS)
    actual = image.crop((40, 40, 984, 984))
    opaque = expected.getchannel("A").point([0] * 255 + [255])
    difference = ImageChops.difference(actual.convert("RGB"), expected.convert("RGB"))
    assert ImageChops.multiply(difference, opaque.convert("RGB")).getbbox() is None
    tasks.stage_assets(linux=target == "linux", windows=target == "windows")
    staged = tmp_path / "src/assets"
    with tasks.Image.open(staged / f"icon_{target}.png") as icon:
        assert icon.tobytes() == image.tobytes()
        if target == "windows":
            generated = render_icons(icon, platform="windows", derived=False)
            paths = write(generated, tmp_path / "flutter", declared_only=False)
            with tasks.Image.open(paths[0]) as ico:
                assert isinstance(ico, IcoImageFile)
                assert ico.ico.sizes() == {(16, 16), (32, 32), (48, 48), (256, 256)}
                for size in (16, 32, 48, 256):
                    rendered_alpha = ico.ico.getimage((size, size)).getchannel("A")
                    assert rendered_alpha.getpixel((0, 0)) == 0
                    visible = rendered_alpha.point([0] * 128 + [255] * 128).getbbox()
                    assert visible is not None
                    assert max(visible[2] - visible[0], visible[3] - visible[1]) / size >= 0.85
        else:
            generated = render_icons(
                icon,
                IconOptions(application_id="com.pioneer.textmoney"),
                platform="linux",
                derived=False,
            )
            expected_paths = {
                f"linux/icons/hicolor/{size}x{size}/apps/com.pioneer.textmoney.png"
                for size in (16, 24, 32, 48, 64, 128, 256, 512)
            } | {"linux/app_icon.png"}
            assert {asset.relative_path for asset in generated.assets} == expected_paths
            for asset in generated.assets:
                rendered_alpha = asset.image.getchannel("A")
                size = rendered_alpha.width
                for point, minimum, maximum in (
                    ((0, 0), 0, 0),
                    ((size // 16, size // 16), 0, 8),
                    ((size // 2, size // 8), 250, 255),
                    ((size // 8, size // 2), 250, 255),
                ):
                    value = rendered_alpha.getpixel(point)
                    assert isinstance(value, int)
                    assert minimum <= value <= maximum
    assert (assets / "icon.png").read_bytes() == original
    assert (staged / "icon.png").read_bytes() == original
    tasks.stage_assets()
    assert not (staged / f"icon_{target}.png").exists()
    assert (staged / "icon.png").read_bytes() == original


@pytest.mark.parametrize("target", ["linux", "apk", "aab", "web", "windows", "macos"])
def test_build_stages_only_its_platform_icon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    stage = MagicMock()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "require_host", MagicMock())
    monkeypatch.setattr(tasks, "stage_assets", stage)
    monkeypatch.setattr(tasks, "execute", MagicMock(side_effect=Exit("stop after staging")))
    with pytest.raises(Exit, match="stop after staging"):
        tasks.build_target(target)
    stage.assert_called_once_with(
        linux=target == "linux", windows=target == "windows", android=target in {"apk", "aab"}
    )


def test_android_icon_staging_preserves_precomposed_round_framing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "assets").mkdir()
    source = tasks.ROOT / "assets/icon.png"
    shutil.copyfile(source, tmp_path / "assets/icon.png")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.4.7"\n[tool.flet]\nbuild_number = 55\n'
    )
    tasks.stage_assets(android=True)
    staged = tmp_path / "src/assets/icon_android.png"
    assert staged.read_bytes() != source.read_bytes()
    with tasks.Image.open(staged) as image:
        background = Image.new("RGBA", (1, 1), tasks.ANDROID_ICON_BACKGROUND)
        assert image.getpixel((512, 100)) == background.getpixel((0, 0))
        generated = render_icons(image, platform="android", derived=False)
        mask = _icon_artwork_mask(image)
        bounds = mask.getbbox()
        assert bounds is not None
        extent = max(bounds[2] - bounds[0], bounds[3] - bounds[1]) / 1024
        assert 0.58 <= extent <= 66 / 108
        # Android guarantees a central 66-dp circle within its 108-dp adaptive layer.
        safe_radius = 1024 * 33 / 108
        for index, value in enumerate(mask.tobytes()):
            if value:
                assert math.hypot(index % 1024 - 512, index // 1024 - 512) <= safe_radius
    assert (tmp_path / "assets/icon.png").read_bytes() == source.read_bytes()
    assert len(generated.assets) == 10
    for asset in generated.assets:
        alpha = asset.image.getchannel("A")
        assert alpha.getpixel((0, 0)) == 0
        assert alpha.getpixel((alpha.width // 2, alpha.height // 16)) == 255
        assert alpha.getpixel((alpha.width // 16, alpha.height // 2)) == 255
    tasks.stage_assets()
    assert not staged.exists()


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_app_icon_imports_artwork_with_clean_transparent_circular_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    source = tmp_path / "redesign.png"
    artwork = Image.new(mode, (1254, 1254), "black" if mode == "RGB" else (0, 0, 0, 0))
    draw = tasks.ImageDraw.Draw(artwork)
    draw.ellipse((0, 0, 1247, 1251), fill="#164675")
    draw.rounded_rectangle((256, 224, 912, 1024), radius=80, fill="#f9fafd")
    draw.rectangle((400, 400, 600, 600), fill="#051321")
    draw.rectangle((700, 500, 1040, 720), fill="#ffcd43")
    artwork.save(source)
    original = source.read_bytes()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    if mode == "RGB":
        Program(namespace=Collection(tasks.app_icon)).run(
            ["inv", "app-icon", "--source", str(source)], exit=False
        )
    else:
        tasks.app_icon(Context(), source=str(source))
    tasks.validate_icon()
    with tasks.Image.open(tmp_path / "assets/icon.png") as image:
        assert image.mode == "RGBA"
        alpha = image.getchannel("A")
        for point in ((0, 0), (1023, 0), (0, 1023), (1023, 1023), (128, 128)):
            assert alpha.getpixel(point) == 0
        for point in ((512, 8), (8, 512), (512, 1015), (1015, 512)):
            assert alpha.getpixel(point) == 255
        assert image.getpixel((400, 300)) == (249, 250, 253, 255)
        assert image.getpixel((350, 400)) == (5, 19, 33, 255)
        assert image.getpixel((750, 500)) == (255, 205, 67, 255)
        assert image.getpixel((512, 8)) == (22, 70, 117, 255)
        pixels = image.tobytes()
        partial = [
            pixels[index : index + 4]
            for index in range(0, len(pixels), 4)
            if 16 <= pixels[index + 3] < 255
        ]
        assert partial
        assert all(pixel[2] > 70 for pixel in partial)
    assert source.read_bytes() == original
    canonical = (tmp_path / "assets/icon.png").read_bytes()
    tasks.app_icon(Context())
    assert (tmp_path / "assets/icon.png").read_bytes() == canonical


@pytest.mark.parametrize("case", ["missing", "invalid", "nonsquare", "too-small", "empty"])
def test_app_icon_rejects_bad_sources_without_overwriting_canonical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    (tmp_path / "assets").mkdir()
    canonical = tmp_path / "assets/icon.png"
    Image.new("RGBA", (1024, 1024), "#164675").save(canonical)
    original = canonical.read_bytes()
    source = tmp_path / "source.png"
    if case == "invalid":
        source.write_bytes(b"not a PNG")
    elif case != "missing":
        size = (
            (1024, 1100)
            if case == "nonsquare"
            else (512, 512)
            if case == "too-small"
            else (1024, 1024)
        )
        Image.new("RGB", size, "black" if case == "empty" else "#164675").save(source)
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit):
        tasks.app_icon(Context(), source=str(source))
    assert canonical.read_bytes() == original


@pytest.mark.parametrize("custom", [False, True])
def test_linux_development_icon_does_not_modify_source_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    custom: bool,
) -> None:
    if sys.platform == "win32":
        pytest.skip("Linux development client requires POSIX executable permissions and symlinks.")
    root = tmp_path / "project"
    (root / "assets").mkdir(parents=True)
    tasks.Image.new("RGB", (1024, 1024), "green").save(root / "assets/icon.png")
    stock = tmp_path / "cache/flet"
    (stock / "data").mkdir(parents=True)
    (stock / "lib").mkdir()
    (stock / "data/flutter_assets").mkdir()
    (stock / "data/app_icon.png").write_bytes(b"generic icon")
    identity = b"com.pioneer.textmoney" if custom else tasks.STOCK_CLIENT_APP_ID
    executable = stock / ("textmoney" if custom else "flet")
    binary = b"prefix" + identity + b"\0suffix"
    executable.write_bytes(binary)
    monkeypatch.setattr(tasks, "ROOT", root)
    monkeypatch.setattr(flet_desktop, "ensure_client_cached", lambda: stock.parent)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user-data"))

    def prepare() -> Path:
        return tasks.prepare_linux_dev_client(stock if custom else None)

    client = prepare()
    assert (client / "flet").read_bytes() == (
        b"prefix" + tasks.LINUX_DEV_APP_ID.encode().ljust(len(identity), b"\0") + b"\0suffix"
    )
    assert (client / "flet").stat().st_mode & 0o111
    with tasks.Image.open(client / "data/app_icon.png") as icon:
        assert icon.tobytes() == tasks.desktop_icon().tobytes()
    assert (client / "lib").resolve() == stock / "lib"
    assert (client / "data/flutter_assets").resolve() == stock / "data/flutter_assets"
    assert executable.read_bytes() == binary
    assert (stock / "data/app_icon.png").read_bytes() == b"generic icon"
    entry = tmp_path / "user-data/applications" / f"{tasks.LINUX_DEV_APP_ID}.desktop"
    icon_line = next(line for line in entry.read_text().splitlines() if line.startswith("Icon="))
    registered_icon = Path(icon_line.removeprefix("Icon="))
    assert registered_icon.parent == client / "data"
    assert registered_icon.read_bytes() == (client / "data/app_icon.png").read_bytes()
    assert f"StartupWMClass={tasks.LINUX_DEV_APP_ID}" in entry.read_text()

    tasks.Image.new("RGB", (1024, 1024), "blue").save(root / "assets/icon.png")
    prepare()
    with tasks.Image.open(client / "data/app_icon.png") as icon:
        assert icon.tobytes() == tasks.desktop_icon().tobytes()
    updated_line = next(line for line in entry.read_text().splitlines() if line.startswith("Icon="))
    assert updated_line != icon_line
    updated_icon = Path(updated_line.removeprefix("Icon="))
    assert updated_icon.read_bytes() == (client / "data/app_icon.png").read_bytes()
    prepare()
    assert updated_line in entry.read_text().splitlines()
    executable.write_bytes(b"changed upstream binary")
    with pytest.raises(Exit, match="identity changed"):
        prepare()


def test_only_linux_renders_with_skia() -> None:
    flet = tomllib.loads((tasks.ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "flet"
    ]
    assert flet["linux"]["impeller"] is False
    # A global key would also move Android off Impeller.
    assert "impeller" not in flet
    assert all("impeller" not in flet.get(name, {}) for name in ("android", "windows", "macos"))


@pytest.mark.parametrize("host,web", [("Linux", False), ("Linux", True), ("Windows", False)])
def test_native_run_requires_extension_enabled_client(
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    web: bool,
) -> None:
    require = MagicMock()
    prepare = MagicMock(return_value=Path("/synthetic/client"))
    execute = MagicMock()
    monkeypatch.setattr(tasks, "stage_release", lambda: None)
    monkeypatch.setattr(tasks.platform, "system", lambda: host)
    monkeypatch.setattr(tasks, "require_desktop_client", require)
    monkeypatch.setattr(tasks, "prepare_linux_dev_client", prepare)
    monkeypatch.setattr(tasks, "require_web_dev_client", lambda: Path("/synthetic/web"))
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.run_app(web=web, debug=True)
    if not web:
        require.assert_called_once()
    else:
        require.assert_not_called()
    if host == "Linux" and not web:
        prepare.assert_called_once_with(tasks.ROOT / "build/linux")
        assert execute.call_args.kwargs["env"]["FLET_VIEW_PATH"] == str(Path("/synthetic/client"))
        assert execute.call_args.kwargs["env"]["FLET_APP_ID"] == tasks.LINUX_DEV_APP_ID
        assert execute.call_args.kwargs["env"]["FLET_NO_IMPELLER"] == "1"
        assert execute.call_args.kwargs["cwd"] == tasks.ROOT / "src"
    else:
        prepare.assert_not_called()
        assert "FLET_VIEW_PATH" not in execute.call_args.kwargs["env"]
        assert "FLET_NO_IMPELLER" not in execute.call_args.kwargs["env"]
        assert "cwd" not in execute.call_args.kwargs


@pytest.mark.parametrize("mobile", [False, True])
def test_run_sets_mobile_preview_only_when_requested(
    monkeypatch: pytest.MonkeyPatch, mobile: bool
) -> None:
    monkeypatch.setenv("APP_MOBILE_PREVIEW", "1")
    monkeypatch.setattr(tasks, "compile_translations", MagicMock())
    monkeypatch.setattr(tasks, "stage_release", MagicMock())
    monkeypatch.setattr(tasks.platform, "system", lambda: "Windows")
    monkeypatch.setattr(tasks, "require_desktop_client", MagicMock())
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)

    tasks.run(Context(), mobile=mobile)

    assert execute.call_args.kwargs["env"]["APP_MOBILE_PREVIEW"] == ("1" if mobile else "0")


def test_linux_run_selects_extension_client_and_rebuilds_stale_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "src").mkdir()
    packaged = tmp_path / "build/linux/textmoney"
    packaged.parent.mkdir(parents=True)
    packaged.write_bytes(b"packaged app")
    packaged.chmod(0o755)
    client = tmp_path / "build/linux-dev-client"
    client.mkdir()
    (client / "flet").write_bytes(b"development client")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "stage_release", lambda: None)
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tasks, "web_client_fingerprint", lambda: "current")
    monkeypatch.setattr(tasks, "prepare_linux_dev_client", lambda bundle: client)
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    marker = packaged.parent / ".textmoney-client"
    build = MagicMock(side_effect=lambda target: marker.write_text("current", encoding="ascii"))
    monkeypatch.setattr(tasks, "build_target", build)

    def launch(*args: str, env: dict[str, str], cwd: Path) -> None:
        monkeypatch.chdir(cwd)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        locate = getattr(flet_desktop, "__locate_and_unpack_flet_view")
        command, _, _ = locate("http://127.0.0.1:1", str(tmp_path / "assets"), False)
        assert command[0] == str(client / "flet")
        assert Path(args[2]).is_absolute()

    monkeypatch.setattr(tasks, "execute", launch)
    tasks.run_app()
    build.assert_called_once_with("linux")
    tasks.run_app()
    build.assert_called_once_with("linux")
    marker.write_text("old", encoding="ascii")
    tasks.run_app()
    assert build.call_count == 2


@pytest.mark.parametrize(
    ("host", "target", "executable"),
    [
        ("Linux", "linux", "textmoney"),
        ("Windows", "windows", "textmoney.exe"),
        ("Darwin", "macos", "TextMoney.app/Contents/MacOS/textmoney"),
    ],
)
@pytest.mark.parametrize("state", ["missing", "stale", "incomplete", "current"])
def test_desktop_client_builds_only_when_needed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: str,
    target: str,
    executable: str,
    state: str,
) -> None:
    directory = tmp_path / "build" / target
    binary = directory / executable
    marker = directory / ".textmoney-client"
    if state != "missing":
        directory.mkdir(parents=True)
        marker.write_text("old" if state == "stale" else "current", encoding="ascii")
        if state != "incomplete":
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(b"synthetic client")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks.platform, "system", lambda: host)
    monkeypatch.setattr(tasks, "web_client_fingerprint", lambda: "current")

    def produce(selected: str) -> None:
        assert selected == target
        assert not marker.exists()
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"synthetic client")
        marker.write_text("current", encoding="ascii")

    build = MagicMock(side_effect=produce)
    monkeypatch.setattr(tasks, "build_target", build)
    tasks.require_desktop_client()
    if state == "current":
        build.assert_not_called()
    else:
        build.assert_called_once_with(target)


def test_desktop_client_build_failure_never_launches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "build/linux"
    directory.mkdir(parents=True)
    (directory / "textmoney").write_bytes(b"old client")
    marker = directory / ".textmoney-client"
    marker.write_text("old", encoding="ascii")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tasks, "web_client_fingerprint", lambda: "current")
    monkeypatch.setattr(tasks, "compile_translations", MagicMock())
    monkeypatch.setattr(tasks, "stage_release", MagicMock())

    def fail_build(target: str) -> None:
        marker.write_text("current", encoding="ascii")
        raise Exit("build failed", code=1)

    monkeypatch.setattr(tasks, "build_target", fail_build)
    launch = MagicMock()
    monkeypatch.setattr(tasks, "execute", launch)
    with pytest.raises(Exit, match="build failed"):
        tasks.run_app()
    assert not marker.exists()
    launch.assert_not_called()


@pytest.mark.parametrize("changed", [False, True])
def test_desktop_client_rejects_unverified_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    directory = tmp_path / "build/linux"
    marker = directory / ".textmoney-client"
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    fingerprint = MagicMock(side_effect=["before", "after" if changed else "before"])
    monkeypatch.setattr(tasks, "web_client_fingerprint", fingerprint)

    def produce(target: str) -> None:
        directory.mkdir(parents=True)
        marker.write_text("after" if changed else "before", encoding="ascii")

    monkeypatch.setattr(tasks, "build_target", produce)
    with pytest.raises(Exit, match="inputs changed" if changed else "did not produce"):
        tasks.require_desktop_client()
    assert not marker.exists()


def test_release_staging_and_versioned_apk_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.1.1"\n[tool.flet]\nbuild_number = 13\n'
    )
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    tasks.stage_release()
    assert json.loads((tmp_path / "src/app/.release.json").read_text()) == {
        "version": "0.1.1",
        "build_number": 13,
    }
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)

    def build(*args: str, **kwargs: object) -> None:
        assert args == ("flet", "build", "apk", "--yes")
        directory = tmp_path / "build/apk"
        directory.mkdir(parents=True)
        (directory / "textmoney.apk").write_bytes(b"synthetic APK")

    monkeypatch.setattr(tasks, "execute", build)
    tasks.build_target("apk")
    assert (tmp_path / "build/apk/textmoney-0.1.1.apk").read_bytes() == b"synthetic APK"
    assert not (tmp_path / "build/apk/textmoney.apk").exists()


def test_failed_build_does_not_rename_or_replace_apks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output = tmp_path / "build/apk"
    output.mkdir(parents=True)
    (output / "textmoney.apk").write_bytes(b"old unversioned APK")
    (output / "textmoney-0.1.1.apk").write_bytes(b"old versioned APK")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "execute", MagicMock(side_effect=Exit("build failed", code=1)))
    with pytest.raises(Exit, match="build failed"):
        tasks.build_target("apk")
    assert (output / "textmoney.apk").read_bytes() == b"old unversioned APK"
    assert (output / "textmoney-0.1.1.apk").read_bytes() == b"old versioned APK"


def test_normal_apk_build_clears_production_signing_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def build(*args: str, **kwargs: object) -> None:
        output = tmp_path / "build/apk"
        output.mkdir(parents=True)
        (output / "textmoney.apk").write_bytes(b"debug apk")

    execute = MagicMock(side_effect=build)
    monkeypatch.setattr(tasks, "require_host", lambda target: None)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.3.0"\n[tool.flet]\nbuild_number = 22\n'
    )
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.build_target("apk")
    assert execute.call_args.kwargs["unset_env"] == tasks.ANDROID_SIGNING_ENV


@pytest.mark.parametrize("failure", [False, True], ids=["built", "build-failed"])
def test_standalone_dev_apk_uses_isolated_identity_and_preserves_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: bool
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    stage_assets = MagicMock()
    monkeypatch.setattr(tasks, "stage_assets", stage_assets)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.4.11"\n[tool.flet]\nbuild_number = 59\n',
        encoding="utf-8",
    )
    marker = tmp_path / "src/app/.debug-mode"
    marker.parent.mkdir(parents=True)
    marker.write_text("1", encoding="ascii")
    output = tmp_path / "build/apk"
    output.mkdir(parents=True)
    previous = output / "textmoney-dev-0.4.11.apk"
    previous.write_bytes(b"previous dev apk")

    def build(*args: str, **kwargs: object) -> None:
        assert args == (
            "flet",
            "build",
            "apk",
            "--yes",
            "--bundle-id",
            "com.pioneer.textmoney.dev",
            "--product",
            "TextMoney Dev",
        )
        assert kwargs["unset_env"] == tasks.ANDROID_SIGNING_ENV
        assert kwargs["env"] == tasks.debug_env(False)
        assert not marker.exists()
        if failure:
            raise Exit("build failed", code=1)
        (output / "textmoney.apk").write_bytes(b"standalone dev apk")

    monkeypatch.setattr(tasks, "execute", build)
    source = android_emulator.ApkRecord("a" * 40, True)
    monkeypatch.setattr(tasks, "apk_source", lambda: source)
    if failure:
        with pytest.raises(Exit, match="build failed"):
            tasks.build_android_dev(Context())
        assert previous.read_bytes() == b"previous dev apk"
        assert not android_emulator.record_path(previous).exists()
    else:
        tasks.build_android_dev(Context())
        assert previous.read_bytes() == b"standalone dev apk"
        assert android_emulator.read_apk_record(previous) == source
        assert not (output / "textmoney-0.4.11.apk").exists()
        assert not (output / "textmoney.apk").exists()
    stage_assets.assert_called_once_with(linux=False, windows=False, android=True)


def test_standalone_dev_apk_can_upload_after_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.4.11", 59))
    output = tmp_path / "build/apk"

    def build(*args: str, **kwargs: object) -> None:
        output.mkdir(parents=True)
        (output / "textmoney-0.4.11.apk").write_bytes(b"dev apk")

    monkeypatch.setattr(tasks, "build_target", build)
    monkeypatch.setattr(tasks, "apk_source", lambda: android_emulator.ApkRecord("a" * 40, False))
    upload = MagicMock()
    monkeypatch.setattr(tasks, "upload_telegram_file", upload)

    tasks.build_android_dev(Context(), upload_telegram=True)

    upload.assert_called_once_with(output / "textmoney-dev-0.4.11.apk")


def test_upload_telegram_sends_to_saved_messages_with_private_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[tuple[object, ...]] = []

    class FakeClient:
        def __init__(self, session: str, api_id: int, api_hash: str) -> None:
            self.loop = asyncio.new_event_loop()
            calls.append(("client", session, api_id, api_hash))

        def start(self) -> None:
            calls.append(("start",))

        async def send_file(
            self, recipient: str, path: str, progress_callback: Callable[[int, int], None]
        ) -> None:
            calls.append(("send_file", recipient, path))
            progress_callback(5 * 1024**2, 10 * 1024**2)
            progress_callback(10 * 1024**2, 10 * 1024**2)

        async def send_message(self, recipient: str, text: str) -> None:
            calls.append(("send_message", recipient, text))

        def disconnect(self) -> None:
            calls.append(("disconnect",))
            self.loop.close()

    telethon = ModuleType("telethon")
    telethon.TelegramClient = FakeClient  # type: ignore[attr-defined]
    errors = ModuleType("telethon.errors")
    errors.RPCError = RuntimeError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "telethon", telethon)
    monkeypatch.setitem(sys.modules, "telethon.errors", errors)
    monkeypatch.setenv("TELEGRAM_API_ID", "12345")
    monkeypatch.setenv("TELEGRAM_API_HASH", "test-api-hash")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        tasks,
        "datetime",
        MagicMock(
            now=MagicMock(
                return_value=MagicMock(
                    astimezone=MagicMock(
                        return_value=MagicMock(
                            isoformat=MagicMock(return_value="2026-12-03T01:30:00+02:00")
                        )
                    )
                )
            )
        ),
    )
    apk = tmp_path / "textmoney-dev.apk"
    apk.write_bytes(b"dev apk")

    tasks.upload_telegram_file(apk)

    session_dir = tmp_path / ".local/share/textmoney/telegram"
    assert calls == [
        ("client", str(session_dir / "session"), 12345, "test-api-hash"),
        ("start",),
        ("send_file", "me", str(apk)),
        ("disconnect",),
    ]
    if sys.platform != "win32":
        assert session_dir.stat().st_mode & 0o777 == 0o700
        assert (session_dir / "credentials.json").stat().st_mode & 0o777 == 0o600
    monkeypatch.delenv("TELEGRAM_API_ID")
    monkeypatch.delenv("TELEGRAM_API_HASH")
    tasks.upload_telegram_file(apk)
    assert calls[-4:] == [
        ("client", str(session_dir / "session"), 12345, "test-api-hash"),
        ("start",),
        ("send_file", "me", str(apk)),
        ("disconnect",),
    ]
    output = capsys.readouterr().out
    assert "Telegram upload: 5.0/10.0 MiB (50%)" in output
    assert "Telegram upload: 10.0/10.0 MiB (100%)" in output
    assert "Uploaded textmoney-dev.apk to Telegram Saved Messages at " in output
    assert "2026-12-03T01:30:00+02:00" in output


def test_upload_telegram_task_defaults_to_current_dev_apk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.4.11", 59))
    upload = MagicMock()
    monkeypatch.setattr(tasks, "upload_telegram_file", upload)

    tasks.upload_telegram(Context())

    upload.assert_called_once_with(tmp_path / "build/apk/textmoney-dev-0.4.11.apk")


def test_upload_telegram_requires_credentials_and_apk(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with pytest.raises(Exit, match="APK not found"):
        tasks.upload_telegram_file(tmp_path / "missing.apk")

    apk = tmp_path / "existing.apk"
    apk.write_bytes(b"dev apk")
    with pytest.raises(Exit, match="TELEGRAM_API_ID and TELEGRAM_API_HASH"):
        tasks.upload_telegram_file(apk)


def test_telegram_credentials_override_saved_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_API_HASH", "first")
    assert tasks.telegram_credentials(tmp_path) == (123, "first")
    monkeypatch.setenv("TELEGRAM_API_ID", "456")
    monkeypatch.setenv("TELEGRAM_API_HASH", "second")
    assert tasks.telegram_credentials(tmp_path) == (456, "second")
    monkeypatch.delenv("TELEGRAM_API_ID")
    monkeypatch.delenv("TELEGRAM_API_HASH")
    assert tasks.telegram_credentials(tmp_path) == (456, "second")


def test_telegram_credentials_reject_partial_override_and_invalid_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)
    with pytest.raises(Exit, match="Set both"):
        tasks.telegram_credentials(tmp_path)
    monkeypatch.delenv("TELEGRAM_API_ID")
    (tmp_path / "credentials.json").write_text('{"api_hash": "secret"', encoding="utf-8")
    with pytest.raises(Exit, match="Cannot read saved Telegram credentials") as failure:
        tasks.telegram_credentials(tmp_path)
    assert "secret" not in str(failure.value)


def test_telegram_credentials_report_save_failure_without_exposing_hash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_API_HASH", "secret")
    monkeypatch.setattr(tasks.os, "replace", MagicMock(side_effect=OSError("secret")))
    with pytest.raises(Exit, match="Cannot save Telegram credentials") as failure:
        tasks.telegram_credentials(tmp_path)
    assert "secret" not in str(failure.value)
    assert list(tmp_path.iterdir()) == []


def test_upload_telegram_reports_remote_failure_and_disconnects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    class FakeRPCError(Exception):
        pass

    class FakeClient:
        def __init__(self, session: str, api_id: int, api_hash: str) -> None:
            self.loop = asyncio.new_event_loop()

        def start(self) -> None:
            calls.append("start")

        async def send_file(
            self,
            recipient: str,
            path: str,
            progress_callback: Callable[[int, int], None],
        ) -> None:
            calls.append("send_file")
            raise FakeRPCError("private Telegram response")

        def disconnect(self) -> None:
            calls.append("disconnect")
            self.loop.close()

    telethon = ModuleType("telethon")
    telethon.TelegramClient = FakeClient  # type: ignore[attr-defined]
    errors = ModuleType("telethon.errors")
    errors.RPCError = FakeRPCError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "telethon", telethon)
    monkeypatch.setitem(sys.modules, "telethon.errors", errors)
    monkeypatch.setenv("TELEGRAM_API_ID", "12345")
    monkeypatch.setenv("TELEGRAM_API_HASH", "test-api-hash")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    apk = tmp_path / "textmoney-dev.apk"
    apk.write_bytes(b"dev apk")

    with pytest.raises(Exit, match="Telegram rejected the APK upload") as failure:
        tasks.upload_telegram_file(apk)

    assert "private Telegram response" not in str(failure.value)
    assert calls == ["start", "send_file", "disconnect"]


def test_release_build_passes_explicit_signing_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def build(*args: str, **kwargs: object) -> None:
        output = tmp_path / "build/apk"
        output.mkdir(parents=True)
        (output / "textmoney.apk").write_bytes(b"release apk")

    signing_env = {
        "FLET_ANDROID_SIGNING_KEY_STORE": str(tmp_path / "release.jks"),
        "FLET_ANDROID_SIGNING_KEY_ALIAS": "android-release",
        "FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD": "synthetic-store-password",
        "FLET_ANDROID_SIGNING_KEY_PASSWORD": "synthetic-key-password",
    }
    execute = MagicMock(side_effect=build)
    monkeypatch.setattr(tasks, "require_host", lambda target: None)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.3.0"\n[tool.flet]\nbuild_number = 22\n'
    )
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.build_target("apk", signing=True, env=signing_env)
    assert execute.call_args.kwargs["env"] == tasks.debug_env(False) | signing_env
    assert execute.call_args.kwargs["unset_env"] == ()


def test_android_abi_build_retries_transient_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    attempts: list[str] = []
    delays: list[float] = []

    def build(
        target: str,
        *extra: str,
        signing: bool,
        env: dict[str, str],
        retry_transient_network_errors: bool,
    ) -> None:
        assert retry_transient_network_errors
        attempts.append(extra[1])
        if len(attempts) == 1:
            raise tasks.RetryableCommandFailure("flet failed after a transient error")

    monkeypatch.setattr(tasks, "build_target", build)
    monkeypatch.setattr(tasks.time, "sleep", delays.append)
    tasks.build_android_abi("x86_64", {})
    assert attempts == ["x86_64", "x86_64"]
    assert delays == [tasks.ANDROID_BUILD_RETRY_SECONDS]
    assert "attempt 1 of" in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["none", "build", "verify"])
def test_production_task_builds_and_preserves_each_standalone_architecture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.3.13", 36))
    validate = MagicMock()
    monkeypatch.setattr(tasks, "validate_android_release_version", validate)
    signing_env = {"synthetic": "signing"}
    monkeypatch.setattr(tasks, "validate_android_signing_environment", lambda: signing_env)
    calls: list[str] = []
    intermediate = tmp_path / "build/apk/textmoney-0.3.13.apk"

    def build(
        target: str,
        *extra: str,
        signing: bool,
        env: dict[str, str],
        retry_transient_network_errors: bool,
    ) -> None:
        assert target == "apk" and signing and env == signing_env
        assert retry_transient_network_errors
        assert extra[0] == "--arch" and len(extra) == 2
        abi = extra[1]
        calls.append(abi)
        if abi == "armeabi-v7a" and failure == "build":
            raise Exit("synthetic build failure")
        # Flet clears build/apk on each build; release output must live elsewhere.
        if intermediate.parent.exists():
            shutil.rmtree(intermediate.parent)
        intermediate.parent.mkdir(parents=True)
        intermediate.write_bytes(abi.encode())

    verified: list[str] = []

    def verify(apk: Path, abi: str) -> None:
        assert apk == tmp_path / f"dist/android/textmoney-0.3.13-{abi}.apk"
        assert apk.read_bytes() == abi.encode()
        verified.append(abi)
        if abi == "armeabi-v7a" and failure == "verify":
            raise Exit("synthetic verification failure")

    monkeypatch.setattr(tasks, "build_target", build)
    monkeypatch.setattr(tasks, "verify_android_release_apk", verify)
    if failure != "none":
        with pytest.raises(Exit, match="synthetic"):
            tasks.build_android_release(Context(), tag="v0.3.13")
        assert calls == ["arm64-v8a", "armeabi-v7a"]
        assert "x86_64" not in verified
    else:
        tasks.build_android_release(Context(), tag="v0.3.13")
        assert calls == verified == ["arm64-v8a", "armeabi-v7a", "x86_64"]
        for abi in calls:
            assert (
                tmp_path / f"dist/android/textmoney-0.3.13-{abi}.apk"
            ).read_bytes() == abi.encode()
    assert not intermediate.exists()
    validate.assert_called_once_with("v0.3.13")


def test_an_alpha_builds_only_the_arm64_apk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.5.0-alpha2", 36))
    monkeypatch.setattr(tasks, "validate_android_release_version", MagicMock())
    monkeypatch.setattr(tasks, "validate_android_signing_environment", lambda: {})
    built: list[str] = []

    def build(abi: str, env: dict[str, str]) -> None:
        built.append(abi)
        (tmp_path / "build/apk").mkdir(parents=True)
        (tmp_path / "build/apk/textmoney-0.5.0-alpha2.apk").write_bytes(abi.encode())

    verify = MagicMock()
    monkeypatch.setattr(tasks, "build_android_abi", build)
    monkeypatch.setattr(tasks, "verify_android_release_apk", verify)

    tasks.build_android_release(Context(), tag="v0.5.0-alpha2")

    assert built == ["arm64-v8a"]
    apk = tmp_path / "dist/android/textmoney-0.5.0-alpha2-arm64-v8a.apk"
    verify.assert_called_once_with(apk, "arm64-v8a")


def test_signing_environment_requires_all_values_and_existing_keystore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in tasks.ANDROID_SIGNING_ENV:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(Exit, match="missing environment variable"):
        tasks.validate_android_signing_environment()

    key_path = tmp_path / "release.jks"
    key_path.touch()
    values = {
        "FLET_ANDROID_SIGNING_KEY_STORE": str(key_path),
        "FLET_ANDROID_SIGNING_KEY_ALIAS": "android-release",
        "FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD": "synthetic-store-password",
        "FLET_ANDROID_SIGNING_KEY_PASSWORD": "synthetic-key-password",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    result = tasks.validate_android_signing_environment()
    assert result["FLET_ANDROID_SIGNING_KEY_STORE"] == str(key_path)
    assert result["FLET_ANDROID_SIGNING_KEY_ALIAS"] == "android-release"

    monkeypatch.setenv("FLET_ANDROID_SIGNING_KEY_ALIAS", "wrong-alias")
    with pytest.raises(Exit, match="signing alias"):
        tasks.validate_android_signing_environment()

    monkeypatch.setenv("FLET_ANDROID_SIGNING_KEY_ALIAS", "android-release")
    monkeypatch.setenv("FLET_ANDROID_SIGNING_KEY_STORE", str(tmp_path / "missing.jks"))
    with pytest.raises(Exit, match="keystore does not exist"):
        tasks.validate_android_signing_environment()


def test_release_version_requires_matching_tag_and_increasing_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.3.1"\n[tool.flet]\nbuild_number = 23\n'
    )
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit, match="must match the project version"):
        tasks.validate_android_release_version("v0.3.0")

    monkeypatch.setattr(tasks, "previous_release_build_number", lambda tag, **_: 23)
    with pytest.raises(Exit, match="must be greater than the prior release"):
        tasks.validate_android_release_version("v0.3.1")

    monkeypatch.setattr(tasks, "previous_release_build_number", lambda tag, **_: 22)
    tasks.validate_android_release_version("v0.3.1")


def test_candidate_validation_emits_source_without_requiring_a_tag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 40
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "validate_android_release_version", MagicMock())
    command = MagicMock(return_value=sha)
    monkeypatch.setattr(tasks.release_tools, "run", command)
    tasks.validate_release(Context(), "v0.3.1", sha)
    assert output.read_text() == (
        f"tag=v0.3.1\nversion=0.3.1\nsha={sha}\nplatforms=android,linux,windows\n"
    )
    assert [call.args[1:] for call in command.call_args_list] == [
        ("git", "rev-parse", "HEAD"),
        ("git", "merge-base", "--is-ancestor", sha, "origin/main"),
    ]


def test_prerelease_candidate_validation_emits_the_full_suffixed_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 40
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    validate = MagicMock()
    monkeypatch.setattr(tasks, "validate_android_release_version", validate)
    monkeypatch.setattr(tasks.release_tools, "run", MagicMock(return_value=sha))
    tasks.validate_release(Context(), "v0.5.0-rc2", sha)
    validate.assert_called_once_with("v0.5.0-rc2", platforms=tasks.release_tools.PLATFORMS)
    assert output.read_text() == (
        f"tag=v0.5.0-rc2\nversion=0.5.0-rc2\nsha={sha}\nplatforms=android,linux,windows\n"
    )


def test_candidate_not_on_main_cannot_validate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "a" * 40
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "validate_android_release_version", MagicMock())
    monkeypatch.setattr(
        tasks.release_tools,
        "run",
        MagicMock(side_effect=[sha, RuntimeError("candidate is not on main")]),
    )
    with pytest.raises(Exit, match="not on main"):
        tasks.validate_release(Context(), "v0.3.1", sha)
    assert not output.exists()


def test_candidate_cannot_supersede_a_newer_published_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: '[{"tagName":"v0.3.2","isDraft":false,"isPrerelease":false}]',
    )
    with pytest.raises(Exit, match="exceed every published"):
        tasks.previous_release_build_number("v0.3.1")


def test_prerelease_candidate_uses_prior_prerelease_build_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    releases = json.dumps(
        [
            {"tagName": "v0.4.22", "isDraft": False, "isPrerelease": False},
            {"tagName": "v0.5.0-rc1", "isDraft": False, "isPrerelease": True},
        ]
    )
    content = b64encode(
        b'[tool.flet]\nbuild_number = 72\nbundle_id = "com.pioneer.textmoney"\n'
    ).decode()

    def capture(*args: str) -> str:
        if args[:2] == ("gh", "release"):
            return releases
        assert "ref=v0.5.0-rc1" in args[2]
        return content

    monkeypatch.setattr(tasks, "capture_command", capture)
    assert tasks.previous_release_build_number("v0.5.0-rc2") == 72


def test_prerelease_candidate_must_still_exceed_an_older_published_prerelease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: json.dumps(
            [
                {"tagName": "v0.5.0-rc2", "isDraft": False, "isPrerelease": True},
            ]
        ),
    )
    with pytest.raises(Exit, match="exceed every published release"):
        tasks.previous_release_build_number("v0.5.0-rc1")


@pytest.mark.parametrize("line_wrapped", [False, True])
def test_previous_release_build_number_reads_published_release_metadata(
    monkeypatch: pytest.MonkeyPatch,
    line_wrapped: bool,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    content = b64encode(
        b'[tool.flet]\nbuild_number = 22\nbundle_id = "com.pioneer.textmoney"\n'
    ).decode("ascii")
    if line_wrapped:
        content = (
            "\n".join(content[index : index + 60] for index in range(0, len(content), 60)) + "\n"
        )
    responses = iter(
        [
            '[{"tagName":"v0.3.0","isDraft":false,"isPrerelease":false}]',
            content,
        ]
    )
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: next(responses),
    )
    assert tasks.previous_release_build_number("v0.3.1") == 22


def test_previous_release_build_number_rejects_invalid_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    responses = iter(
        [
            '[{"tagName":"v0.3.0","isDraft":false,"isPrerelease":false}]',
            "invalid!base64",
        ]
    )
    monkeypatch.setattr(tasks, "capture_command", lambda *args: next(responses))
    with pytest.raises(Exit, match="Could not read the Android version code"):
        tasks.previous_release_build_number("v0.3.1")


@pytest.mark.parametrize(
    "prior_tag,previous_id",
    [
        ("v0.3.15", "com.pioneer.textmoney"),
        ("v0.3.13", "com.pioneer.textmoney"),
        ("v0.3.15", "com.example.other"),
        ("v0.3.13", "com.example.other"),
    ],
)
def test_android_release_requires_the_same_application_id(
    monkeypatch: pytest.MonkeyPatch,
    prior_tag: str,
    previous_id: str,
) -> None:
    previous = f'[tool.flet]\nbundle_id = "{previous_id}"\nbuild_number = 38\n'
    responses = iter(
        [
            json.dumps([{"tagName": prior_tag, "isDraft": False, "isPrerelease": False}]),
            b64encode(previous.encode()).decode(),
        ]
    )
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    monkeypatch.setattr(tasks, "capture_command", lambda *args: next(responses))
    if previous_id == "com.pioneer.textmoney":
        assert tasks.previous_release_build_number("v0.3.16") == 38
    else:
        with pytest.raises(Exit, match="application ID changed"):
            tasks.previous_release_build_number("v0.3.16")


def test_linux_development_id_fits_existing_binary_slot() -> None:
    assert len(tasks.LINUX_DEV_APP_ID) == len(tasks.STOCK_CLIENT_APP_ID)
    assert "textmoney" in tasks.LINUX_DEV_APP_ID


def test_apk_smoke_mirrors_every_package_extracted_at_runtime() -> None:
    from tools.check_beancount_apk import PACKAGES

    project = tomllib.loads((tasks.ROOT / "pyproject.toml").read_text())
    assert set(project["tool"]["flet"]["android"]["extract_packages"]) == PACKAGES


def test_apk_check_runs_the_host_python_of_the_bundled_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.check_beancount_apk import host_python

    assert f"build_python_{engine_build.PYTHON_VERSION}" in host_python().parts
    # Run as a module, so the tool can import the pinned version.
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.check_beancount_apk(Context())
    execute.assert_called_once_with(sys.executable, "-m", "tools.check_beancount_apk")


def test_packaged_desktop_window_starts_hidden_until_python_reveals_it() -> None:
    project = tomllib.loads((tasks.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["tool"]["flet"]["app"]["hide_window_on_start"] is True
    for platform in ("windows", "linux", "macos"):
        override = project["tool"]["flet"].get(platform, {}).get("app", {})
        assert override.get("hide_window_on_start", True) is True


def test_flet_runtime_tooling_and_native_extension_pins_stay_aligned() -> None:
    project = tomllib.loads((tasks.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    runtime = next(item for item in project["project"]["dependencies"] if item.startswith("flet=="))
    version = runtime.removeprefix("flet==")
    assert f"flet-secure-storage=={version}" in project["project"]["dependencies"]
    assert f"flet[all,test]=={version}" in project["dependency-groups"]["dev"]
    assert f"flet-mcp=={version}" in project["dependency-groups"]["dev"]
    for name in ("browser-history-bridge", "finance-saf", "notification-bridge", "popup-keyboard"):
        extension = tasks.ROOT / "extensions" / name
        python = tomllib.loads((extension / "pyproject.toml").read_text(encoding="utf-8"))
        assert runtime in python["project"]["dependencies"], name
        dart = extension / "src" / "flutter" / name.replace("-", "_") / "pubspec.yaml"
        assert f"  flet: {version}" in dart.read_text(encoding="utf-8").splitlines(), dart
    locked = tomllib.loads((tasks.ROOT / "uv.lock").read_text(encoding="utf-8"))
    packages = {
        "flet",
        "flet-cli",
        "flet-desktop",
        "flet-mcp",
        "flet-platform-assets",
        "flet-secure-storage",
        "flet-web",
    }
    assert {
        item["name"]: item["version"] for item in locked["package"] if item["name"] in packages
    } == dict.fromkeys(packages, version)


def test_agent_flet_mcp_configs_stay_aligned() -> None:
    env = {
        "FLET_MCP_ENABLE_API": "1",
        "FLET_MCP_ENABLE_ICONS": "1",
        "FLET_MCP_ENABLE_CLI": "1",
        "FLET_MCP_ENABLE_EXAMPLES": "1",
        "FLET_MCP_ENABLE_DOCS": "1",
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "FASTMCP_SHOW_SERVER_BANNER": "false",
        "FASTMCP_LOG_LEVEL": "WARNING",
    }
    args = ["run", "--locked", "--no-sync", "flet", "mcp"]

    claude = json.loads((tasks.ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][
        "flet"
    ]
    assert claude == {"type": "stdio", "command": "uv", "args": args, "env": env}

    opencode = json.loads((tasks.ROOT / "opencode.json").read_text(encoding="utf-8"))
    assert opencode["mcp"]["servers"]["flet"] == {
        "type": "local",
        "command": ["uv", *args],
        "environment": env,
    }

    codex = tomllib.loads((tasks.ROOT / ".codex/config.toml").read_text(encoding="utf-8"))
    assert codex["mcp_servers"]["flet"] == {
        "command": "uv",
        "args": args,
        "startup_timeout_sec": 30,
        "env": env,
    }


def test_previous_release_build_number_refuses_an_already_published_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            '[{"tagName":"v0.3.1","isDraft":false,"isPrerelease":false},'
            '{"tagName":"v0.3.0","isDraft":false,"isPrerelease":false}]'
        ),
    )
    with pytest.raises(Exit, match="already published"):
        tasks.previous_release_build_number("v0.3.1")


@pytest.fixture
def release_apk_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.3.0", 22))


def write_native_apk(path: Path, abis: tuple[str, ...]) -> None:
    with ZipFile(path, "w") as archive:
        for abi in abis:
            for name in (
                "libapp.so",
                "libflutter.so",
                "libpython3.14.so",
                "libtextmoney_engine-_native.so",
            ):
                archive.writestr(f"lib/{abi}/{name}", b"synthetic native library")


@pytest.mark.usefixtures("release_apk_identity")
@pytest.mark.parametrize("abi", ["arm64-v8a", "armeabi-v7a", "x86_64"])
def test_release_apk_verification_checks_signer_identity_and_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    abi: str,
) -> None:
    apk = tmp_path / f"textmoney-0.3.0-{abi}.apk"
    write_native_apk(apk, (abi,))
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: "
            "0cc03e9537ef041c51eb8ececa1ae9e246c7e5a2c814ff1dd9a7f19ab6c07fa6"
            if args[1] == "verify"
            else "package: name='com.pioneer.textmoney' versionCode='22' versionName='0.3.0'\n"
        ),
    )
    tasks.verify_android_release_apk(apk, abi)


@pytest.mark.parametrize("abi", ["arm64-v8a", "armeabi-v7a", "x86_64"])
def test_prerelease_apk_verification_accepts_the_suffixed_version_name(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    abi: str,
) -> None:
    apk = tmp_path / f"textmoney-0.5.0-rc1-{abi}.apk"
    write_native_apk(apk, (abi,))
    monkeypatch.setattr(tasks, "release_identity", lambda: ("0.5.0-rc1", 71))
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: "
            "0cc03e9537ef041c51eb8ececa1ae9e246c7e5a2c814ff1dd9a7f19ab6c07fa6"
            if args[1] == "verify"
            else (
                "package: name='com.pioneer.textmoney' versionCode='71' versionName='0.5.0-rc1'\n"
            )
        ),
    )
    tasks.verify_android_release_apk(apk, abi)


@pytest.mark.usefixtures("release_apk_identity")
def test_release_apk_verification_rejects_wrong_signer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apk = tmp_path / "textmoney-0.3.0-arm64-v8a.apk"
    apk.write_bytes(b"synthetic signed apk")
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: " + "0" * 64
            if args[1] == "verify"
            else "package: name='com.pioneer.textmoney' versionCode='22' versionName='0.3.0'\n"
        ),
    )
    with pytest.raises(Exit, match="does not match"):
        tasks.verify_android_release_apk(apk, "arm64-v8a")


@pytest.mark.usefixtures("release_apk_identity")
@pytest.mark.parametrize(
    "bad_badging",
    [
        "package: name='com.other.app' versionCode='22' versionName='0.3.0'\n",
        "package: name='com.pioneer.textmoney' versionCode='21' versionName='0.3.0'\n",
        "package: name='com.pioneer.textmoney' versionCode='22' versionName='0.2.9'\n",
    ],
)
def test_release_apk_verification_rejects_wrong_package_or_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_badging: str,
) -> None:
    apk = tmp_path / "textmoney-0.3.0-arm64-v8a.apk"
    apk.write_bytes(b"synthetic signed apk")
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: "
            "0cc03e9537ef041c51eb8ececa1ae9e246c7e5a2c814ff1dd9a7f19ab6c07fa6"
            if args[1] == "verify"
            else bad_badging
        ),
    )
    with pytest.raises(Exit, match="application ID|version metadata"):
        tasks.verify_android_release_apk(apk, "arm64-v8a")


@pytest.mark.usefixtures("release_apk_identity")
@pytest.mark.parametrize(
    "failure",
    ["wrong-abi", "universal", "no-native-libs", "runtime", "corrupt", "filename", "unknown"],
)
def test_release_apk_verification_rejects_wrong_architecture_or_incomplete_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    apk = tmp_path / "textmoney-0.3.0-arm64-v8a.apk"
    native_abis = {
        "wrong-abi": ("x86_64",),
        "universal": ("arm64-v8a", "armeabi-v7a", "x86_64"),
        "no-native-libs": (),
    }.get(failure, ("arm64-v8a",))
    write_native_apk(apk, native_abis)
    if failure == "runtime":
        with ZipFile(apk, "w") as archive:
            archive.writestr("lib/arm64-v8a/libapp.so", b"missing runtime and engine")
    elif failure == "corrupt":
        apk.write_bytes(b"not an APK")
    elif failure == "filename":
        apk = apk.rename(tmp_path / "textmoney-0.3.0.apk")
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: "
            "0cc03e9537ef041c51eb8ececa1ae9e246c7e5a2c814ff1dd9a7f19ab6c07fa6"
            if args[1] == "verify"
            else "package: name='com.pioneer.textmoney' versionCode='22' versionName='0.3.0'\n"
        ),
    )
    with pytest.raises(Exit, match="architectur|missing|inspect|named"):
        tasks.verify_android_release_apk(apk, "mips" if failure == "unknown" else "arm64-v8a")


@pytest.mark.parametrize(
    "host,target", [("Linux", "linux"), ("Windows", "windows"), ("Darwin", "macos")]
)
def test_local_build_dispatch(monkeypatch: pytest.MonkeyPatch, host: str, target: str) -> None:
    build = MagicMock()
    monkeypatch.setattr(tasks.platform, "system", lambda: host)
    monkeypatch.setattr(tasks, "build_target", build)
    tasks.build_local(Context())
    build.assert_called_once_with(target)


def test_host_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    for target in ("windows", "macos", "ipa", "ios-simulator", "ios"):
        with pytest.raises(Exit, match="requires"):
            tasks.require_host(target)


def test_debug_command(monkeypatch: pytest.MonkeyPatch) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    monkeypatch.setattr(tasks, "require_web_dev_client", lambda: Path("/synthetic/web"))
    tasks.debug_web(Context(), port=8765)
    args = execute.call_args.args
    assert "--web" in args and "-v" in args and "--recursive" in args
    assert "8765" in args
    assert execute.call_args.kwargs["env"]["APP_DEBUG"] == "1"
    assert execute.call_args.kwargs["env"]["FLET_WEB_PATH"] == str(Path("/synthetic/web"))
    assert args[args.index("--ignore-dirs") + 1] == ".flet,__pycache__"
    assert execute.call_args.kwargs["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def test_check_order_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def record(*args: str, **kwargs: object) -> None:
        calls.append(" ".join(args))

    monkeypatch.setattr(tasks, "execute", record)
    monkeypatch.setattr(tasks.os, "process_cpu_count", lambda: 12)
    tasks.check(Context())
    assert calls == [
        f"{sys.executable} tools/locales.py validate",
        f"{sys.executable} tools/locales.py compile",
        "ruff format --check .",
        "ruff check .",
        "pyright --pythonplatform Linux",
        "pyright --pythonplatform Windows",
        "pyright --pythonplatform Darwin",
        f"{sys.executable} tools/locales.py compile",
        "pytest -n 8 --dist worksteal",
    ]


def test_typecheck_all_runs_each_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.typecheck(Context(), platform="All")
    assert [call.args for call in execute.call_args_list] == [
        ("pyright", "--pythonplatform", name) for name in ("Linux", "Windows", "Darwin")
    ]


@pytest.mark.parametrize("cpus,workers", [(None, "1"), (4, "4"), (8, "8"), (64, "8")])
def test_default_test_workers_follow_cpus_up_to_the_cap(
    monkeypatch: pytest.MonkeyPatch, cpus: int | None, workers: str
) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    monkeypatch.setattr(tasks.os, "process_cpu_count", lambda: cpus)
    tasks.test(Context())
    assert execute.call_args.args == ("pytest", "-n", workers, "--dist", "worksteal")


@pytest.mark.parametrize(
    "arguments,workers",
    [
        (["test", "--workers", "0"], "0"),
        (["test", "--workers=12"], "12"),
        (["check", "--workers=3"], "3"),
        (["check", "--workers", "auto"], "auto"),
    ],
)
def test_workers_can_be_overridden_from_the_command_line(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], workers: str
) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    Program(namespace=Collection(tasks.test, tasks.check)).run(["inv", *arguments], exit=False)
    assert execute.call_args.args == ("pytest", "-n", workers, "--dist", "worksteal")


@pytest.mark.parametrize(
    "name",
    [
        "verify_flet",
        "probe_beancount",
        "beancount_diagnostics",
        "check_beancount_apk",
        "probe_beancount_android",
        "check_compat",
        "engine_check",
        "translations_validate",
        "translations_compile",
        "translations_template",
        "translations_init",
    ],
)
def test_python_tasks_use_the_invoke_interpreter(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    operation = getattr(tasks, name)
    if name == "translations_init":
        operation(Context(), language="de")
    else:
        operation(Context())
    assert execute.call_args.args[0] == sys.executable


def test_translation_validation_does_not_depend_on_python_path_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    tasks.translations_validate(Context())


@pytest.mark.parametrize("prefix", ["../bad", "a//b", "a/./b", "a b", "a?b"])
def test_invalid_prefix(prefix: str) -> None:
    with pytest.raises(Exit):
        tasks.normalize_prefix(prefix)


def test_mobile_debug_marker_cleanup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "src/app").mkdir(parents=True)
    marker = tmp_path / "src/app/.debug-mode"
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    stage = MagicMock()
    monkeypatch.setattr(tasks, "stage_assets", stage)

    def fail(*args: str, **kwargs: object) -> None:
        assert marker.is_file()
        assert args == (
            "flet",
            "debug",
            "android",
            "--yes",
            "-v",
            "--no-compile-app",
            "--device-id",
            "test-device",
        )
        raise Exit("simulated device failure", code=1)

    monkeypatch.setattr(tasks, "execute", fail)
    with pytest.raises(Exit, match="simulated device failure"):
        tasks.debug_mobile("android", "test-device", False)
    stage.assert_called_once_with(android=True)
    assert not marker.exists()


def test_release_removes_debug_marker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "src/app").mkdir(parents=True)
    marker = tmp_path / "src/app/.debug-mode"
    marker.touch()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "execute", MagicMock())
    tasks.build_target("web")
    assert not marker.exists()


def test_builds_are_non_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.build_web(Context(), base_url="/apps/demo/")
    assert execute.call_args.args == ("flet", "build", "web", "--yes", "--base-url", "/apps/demo/")
    assert execute.call_args.kwargs["env"]["APP_DEBUG"] == "0"


def test_adb_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tasks.shutil, "which", lambda name: "/opt/adb")
    assert tasks.find_adb() == "/opt/adb"
    monkeypatch.setattr(tasks.shutil, "which", lambda name: None)
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tasks.AndroidSDK, "android_home_dir", staticmethod(lambda: tmp_path))
    assert tasks.find_adb() is None
    (tmp_path / "platform-tools").mkdir()
    (tmp_path / "platform-tools/adb").touch()
    assert tasks.find_adb() == str(tmp_path / "platform-tools/adb")
    monkeypatch.setattr(tasks.AndroidSDK, "android_home_dir", staticmethod(lambda: None))
    assert tasks.find_adb() is None


def test_logs_android_uses_sdk_adb(monkeypatch: pytest.MonkeyPatch) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "find_adb", lambda: "/sdk/platform-tools/adb")
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.logs_android(Context(), device="emulator-5554")
    assert execute.call_args.args == (
        "/sdk/platform-tools/adb",
        "-s",
        "emulator-5554",
        "logcat",
        "-s",
        "flet.python",
    )
    monkeypatch.setattr(tasks, "find_adb", lambda: None)
    with pytest.raises(Exit, match="adb is missing"):
        tasks.logs_android(Context())


def test_device_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "src/app").mkdir(parents=True)
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.debug_mobile("android", "", True)
    assert execute.call_args.args[-3:] == ("--device-id", "discover", "--show-devices")
    assert not (tmp_path / "src/app/.debug-mode").exists()


def test_check_stops_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []

    def fail_on_format(*args: str, **kwargs: object) -> None:
        calls.append(args)
        if args[:2] == ("ruff", "format"):
            raise Exit("format failed", code=1)

    monkeypatch.setattr(tasks, "execute", fail_on_format)
    with pytest.raises(Exit, match="format failed"):
        tasks.check(Context())
    assert calls == [
        (sys.executable, "tools/locales.py", "validate"),
        (sys.executable, "tools/locales.py", "compile"),
        ("ruff", "format", "--check", "."),
    ]


def test_command_failure_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tasks.subprocess, "run", MagicMock(side_effect=subprocess.CalledProcessError(7, "flet"))
    )
    with pytest.raises(Exit) as failure:
        tasks.execute("flet", "build", "web")
    assert failure.value.code == 7


def test_long_command_reports_heartbeat_while_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    tasks.execute(
        sys.executable,
        "-c",
        "import time; time.sleep(0.2)",
        progress_label="Synthetic build",
        progress_interval=0.02,
    )
    captured = capsys.readouterr()
    assert "Synthetic build still running" in captured.err
    assert "Synthetic build finished in" in captured.out


def test_long_command_heartbeat_preserves_failure_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit) as failure:
        tasks.execute(
            sys.executable,
            "-c",
            "raise SystemExit(9)",
            progress_label="Synthetic build",
            progress_interval=0.02,
        )
    assert failure.value.code == 9


@pytest.mark.parametrize(
    "message, retryable",
    [("Received status code 429 from server", True), ("compiler error", False)],
)
def test_long_command_only_marks_known_transient_failures_retryable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    message: str,
    retryable: bool,
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit) as failure:
        tasks.execute(
            sys.executable,
            "-c",
            f"print({message!r}, flush=True); raise SystemExit(9)",
            progress_label="Synthetic build",
            progress_interval=0.02,
            retryable_failure_markers=tasks.ANDROID_TRANSIENT_BUILD_MARKERS,
        )
    assert isinstance(failure.value, tasks.RetryableCommandFailure) is retryable
    assert failure.value.code == 9


def test_build_target_reports_stage_and_build_progress(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "require_host", lambda target: None)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    execute = MagicMock()
    monkeypatch.setattr(tasks, "execute", execute)
    tasks.build_target("web")
    assert execute.call_args.kwargs["progress_label"] == "Flet web build"
    output = capsys.readouterr().out
    assert "Staging assets for web" in output
    assert "starting Flet web build" in output


def test_asset_staging_and_clean_preserve_sources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    icon = assets / "icon.png"
    tasks.Image.new("RGBA", (1024, 1024)).save(icon)
    original = icon.read_bytes()
    environment = tmp_path / ".venv"
    environment.mkdir()
    (environment / "keep").touch()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.1.1"\n[tool.flet]\nbuild_number = 13\n'
    )
    cache = tmp_path / "src/app/__pycache__"
    cache.mkdir(parents=True)
    (cache / "removed_module.cpython-313.pyc").write_bytes(b"obsolete development bytecode")
    source = tmp_path / "src/app/keep.py"
    source.write_text("VALUE = 1\n")
    tasks.stage_assets()
    assert (tmp_path / "src/assets/icon.png").read_bytes() == original
    assert not cache.exists()
    assert source.read_text() == "VALUE = 1\n"
    tasks.clean(Context())
    assert not (tmp_path / "src/assets").exists()
    assert icon.read_bytes() == original
    assert (environment / "keep").is_file()
    assert not (tmp_path / "src/app/.release.json").exists()


def test_invalid_icon_stops_staging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    tasks.Image.new("RGB", (64, 64)).save(tmp_path / "assets/icon.png")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit, match="1024 x 1024"):
        tasks.stage_assets()
    assert not (tmp_path / "src/assets").exists()


def test_release_without_android_does_not_require_a_new_android_version_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.3.1"\n[tool.flet]\nbuild_number = 23\n'
    )
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "previous_release_build_number", lambda tag, **_: 23)
    # Android is not rebuilt, so an unchanged version code must not block the release.
    tasks.validate_android_release_version("v0.3.1", platforms=("linux", "windows"))
    with pytest.raises(Exit, match="must be greater than the prior release"):
        tasks.validate_android_release_version("v0.3.1", platforms=tasks.release_tools.PLATFORMS)


def test_release_without_android_skips_the_application_id_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY", "pioneer/textmoney")
    content = b64encode(
        b'[tool.flet]\nbuild_number = 22\nbundle_id = "com.example.changed"\n'
    ).decode("ascii")
    responses = iter(
        [
            '[{"tagName":"v0.3.0","isDraft":false,"isPrerelease":false}]',
            content,
        ]
    )
    monkeypatch.setattr(tasks, "capture_command", lambda *args: next(responses))
    # A changed application ID only matters when the APKs are rebuilt.
    assert tasks.previous_release_build_number("v0.3.1", platforms=("linux",)) == 22


@pytest.fixture
def engine_wheels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the engine build at a disposable folder: it deletes old wheels."""
    wheels = tmp_path / "build/engine/wheels"
    monkeypatch.setattr(engine_build, "OUT", tmp_path / "build/engine")
    monkeypatch.setattr(engine_build, "WHEELS", wheels)
    wheels.mkdir(parents=True)
    (wheels / "textmoney_engine-old.whl").write_bytes(b"old")
    return wheels


@pytest.mark.parametrize("target", ["linux", "windows"])
def test_desktop_builds_make_one_host_wheel(engine_wheels: Path, target: str) -> None:
    execute = MagicMock()
    assert BUILD_WHEELS(target, (), execute) == engine_wheels
    execute.assert_called_once_with(
        "uv",
        "build",
        "--wheel",
        str(engine_build.ENGINE),
        "--python",
        "3.13",
        "-o",
        str(engine_wheels),
    )
    assert list(engine_wheels.iterdir()) == []


@pytest.mark.parametrize(
    "extra,abis",
    [
        ((), ["arm64-v8a", "armeabi-v7a", "x86_64"]),
        (("--arch", "armeabi-v7a"), ["armeabi-v7a"]),
        (("--arch", "arm64-v8a", "x86_64", "--product", "Dev"), ["arm64-v8a", "x86_64"]),
    ],
)
@pytest.mark.parametrize("target", ["apk", "aab"])
def test_android_builds_make_wheels_for_the_requested_abis(
    engine_wheels: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    extra: tuple[str, ...],
    abis: list[str],
) -> None:
    build = MagicMock()
    monkeypatch.setattr(engine_build, "build_android_wheels", build)
    execute = MagicMock()
    assert BUILD_WHEELS(target, extra, execute) == engine_wheels
    build.assert_called_once_with(abis, execute)


@pytest.mark.parametrize("target", ["web", "macos", "ipa", "ios-simulator"])
def test_other_builds_make_no_engine_wheels(engine_wheels: Path, target: str) -> None:
    execute = MagicMock()
    assert BUILD_WHEELS(target, (), execute) is None
    execute.assert_not_called()


def test_an_unknown_android_abi_is_refused() -> None:
    with pytest.raises(Exit, match="--arch must name one of"):
        engine_build.android_abis(("--arch", "mips"))


@pytest.mark.parametrize("wheels", [Path("synthetic/wheels"), None], ids=["engine", "none"])
def test_flet_build_is_pointed_at_the_engine_wheels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wheels: Path | None
) -> None:
    execute = MagicMock()
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "require_host", lambda target: None)
    monkeypatch.setattr(tasks, "stage_assets", lambda **kwargs: None)
    monkeypatch.setattr(tasks, "execute", execute)
    monkeypatch.setattr(engine_build, "build_wheels", lambda target, extra, run: wheels)
    monkeypatch.delenv("PIP_FIND_LINKS", raising=False)
    tasks.build_target("web")
    env = execute.call_args.kwargs["env"]
    assert env.get("PIP_FIND_LINKS") == (str(wheels) if wheels else None)


def android_wheel_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    sdk = tmp_path / "sdk"
    (sdk / "ndk" / engine_build.NDK_VERSION).mkdir(parents=True)
    monkeypatch.setattr(engine_build.AndroidSDK, "android_home_dir", lambda: sdk)
    monkeypatch.setattr(engine_build, "check_flet_python", lambda: None)
    monkeypatch.setattr(engine_build, "rust_environment", dict)
    monkeypatch.setattr(engine_build.shutil, "which", lambda name, path=None: name)
    return sdk


def test_android_wheels_are_built_against_flets_python_and_checked(
    tmp_path: Path, engine_wheels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    android_wheel_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_build, "require_rust_targets", lambda targets, env: None)
    python = tmp_path / "python"
    python.mkdir()
    monkeypatch.setattr(engine_build, "android_python", lambda abi: python)
    verified = MagicMock()
    monkeypatch.setattr(engine_build, "verify_android_wheel", verified)

    def maturin(*args: str, **kwargs: object) -> None:
        assert args[:5] == ("uvx", "--from", "maturin==1.16.0", "maturin", "build")
        assert "--locked" in args and "armv7-linux-androideabi" in args
        assert kwargs["cwd"] == engine_build.ENGINE
        env = kwargs["env"]
        assert isinstance(env, dict)
        assert env["ANDROID_API_LEVEL"] == "24"
        assert "armv7a-linux-androideabi24-clang" in env["CC_armv7_linux_androideabi"]
        assert "lib_name=python3.14\n" in Path(env["PYO3_CONFIG_FILE"]).read_text()
        (engine_wheels / "textmoney_engine-0-cp313-abi3-android_24_armeabi_v7a.whl").touch()

    BUILD_WHEELS("apk", ("--arch", "armeabi-v7a"), maturin)
    assert verified.call_args.args[1] == "armeabi-v7a"


def test_a_missing_ndk_stops_the_build(
    tmp_path: Path, engine_wheels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk = android_wheel_tools(tmp_path, monkeypatch)
    (sdk / "ndk" / engine_build.NDK_VERSION).rmdir()
    execute = MagicMock()
    with pytest.raises(Exit, match=r'sdkmanager "ndk;28\.2\.13676358"'):
        BUILD_WHEELS("apk", (), execute)
    execute.assert_not_called()


def test_a_missing_rust_target_stops_the_build(
    tmp_path: Path, engine_wheels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    android_wheel_tools(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_build, "capture", lambda *args, **kwargs: "aarch64-linux-android\n")
    execute = MagicMock()
    with pytest.raises(Exit, match="target add --toolchain 1.100.0 armv7-linux-androideabi"):
        BUILD_WHEELS("apk", ("--arch", "armeabi-v7a"), execute)
    execute.assert_not_called()


def test_a_wrong_python_download_is_not_extracted(
    engine_wheels: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        engine_build.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(b"tampered")
    )
    with pytest.raises(Exit, match="Checksum mismatch"):
        engine_build.android_python("x86_64")
    assert list((engine_build.OUT / "python/x86_64").iterdir()) == []


def test_pinned_python_build_is_the_one_flet_pins() -> None:
    from flet_cli.utils import python_versions

    assert engine_build.PYTHON_BUILD_DATE == python_versions.PYTHON_BUILD_RELEASE_DATE


def test_another_bundled_python_names_the_constants_to_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = MagicMock(standalone="3.15.0")
    monkeypatch.setattr(
        engine_build.python_versions, "resolve_python_version", lambda *args: release
    )
    with pytest.raises(Exit, match="ANDROID_PYTHON_SHA256"):
        engine_build.check_flet_python()


@pytest.mark.parametrize(
    "needed,alignment,message",
    [
        ("libpython3.14.so", "0x4000", None),
        ("libc.so", "0x4000", "NEEDED libpython3.14.so"),
        ("libpython3.14.so", "0x1000", "16 KiB"),
    ],
)
def test_android_wheel_must_link_flets_python_and_suit_16_kib_pages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    needed: str,
    alignment: str,
    message: str | None,
) -> None:
    wheel = tmp_path / "synthetic.whl"
    with ZipFile(wheel, "w") as archive:
        archive.writestr("textmoney_engine/_native.abi3.so", b"synthetic library")
    monkeypatch.setattr(
        engine_build,
        "capture",
        lambda tool, flag, library: (
            f" (NEEDED) Shared library: [{needed}]\n"
            if flag == "-d"
            else f"  LOAD 0x000000 0x0 0x0 0x10 0x10 R E {alignment}\n"
        ),
    )
    if message is None:
        engine_build.verify_android_wheel(wheel, "arm64-v8a", Path("llvm-readelf"))
    else:
        with pytest.raises(Exit, match=message):
            engine_build.verify_android_wheel(wheel, "arm64-v8a", Path("llvm-readelf"))


@pytest.mark.usefixtures("release_apk_identity")
def test_release_apk_without_the_engine_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    apk = tmp_path / "textmoney-0.3.0-arm64-v8a.apk"
    with ZipFile(apk, "w") as archive:
        for name in ("libapp.so", "libflutter.so", "libpython3.14.so"):
            archive.writestr(f"lib/arm64-v8a/{name}", b"synthetic native library")
    monkeypatch.setattr(tasks, "android_build_tool", lambda name: name)
    monkeypatch.setattr(
        tasks,
        "capture_command",
        lambda *args: (
            "Signer #1 certificate SHA-256 digest: "
            "0cc03e9537ef041c51eb8ececa1ae9e246c7e5a2c814ff1dd9a7f19ab6c07fa6"
            if args[1] == "verify"
            else "package: name='com.pioneer.textmoney' versionCode='22' versionName='0.3.0'\n"
        ),
    )
    with pytest.raises(Exit, match="accounting engine"):
        tasks.verify_android_release_apk(apk, "arm64-v8a")


def ui_host_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    host = tmp_path / "build/ui-test-host"
    return host, host / "build/linux/x64/profile/bundle/textmoney_ui_host", host / ".marker"


def prepare_ui_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fingerprint: str = "current"
) -> list[tuple[str, ...]]:
    """Fake the Flutter SDK and record the commands that would build the UI test host."""
    host, binary, marker = ui_host_paths(tmp_path)
    (tmp_path / "ui_tests/flutter_host/lib").mkdir(parents=True)
    (tmp_path / "ui_tests/flutter_host/lib/main.dart").write_text("// host", encoding="utf-8")
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "UI_TEST_HOST", host)
    monkeypatch.setattr(tasks, "UI_TEST_HOST_BINARY", binary)
    monkeypatch.setattr(tasks, "UI_TEST_HOST_MARKER", marker)
    monkeypatch.setattr(tasks, "flutter_executable", lambda: tmp_path / "flutter/bin/flutter")
    monkeypatch.setattr(
        tasks, "ui_test_host_inputs", lambda: ("name: host\n", "// extensions\n", fingerprint)
    )
    commands: list[tuple[str, ...]] = []

    def execute(*args: str, **options: object) -> None:
        commands.append(args)
        assert not marker.exists(), "the old marker must go before any build step"
        if args[1] == "create":
            (host / "linux").mkdir(parents=True)
            (host / "lib").mkdir()
            (host / "lib/main.dart").write_text("// default", encoding="utf-8")
        if args[1] == "build":
            binary.parent.mkdir(parents=True, exist_ok=True)
            binary.write_bytes(b"synthetic host")

    monkeypatch.setattr(tasks, "execute", execute)
    return commands


def test_ui_test_host_is_built_once_and_then_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = prepare_ui_host(tmp_path, monkeypatch)
    host, binary, marker = ui_host_paths(tmp_path)
    assert tasks.prepare_ui_test_host() == binary
    assert [command[1] for command in commands] == ["create", "pub", "build"]
    assert commands[2][2:] == ("linux", "--profile", "-t", "integration_test/app_test.dart")
    assert (host / "pubspec.yaml").read_text(encoding="utf-8") == "name: host\n"
    assert (host / "lib/extensions.dart").read_text(encoding="utf-8") == "// extensions\n"
    # The checked-in driver replaces the project template's own files.
    assert (host / "lib/main.dart").read_text(encoding="utf-8") == "// host"
    assert marker.read_text(encoding="ascii") == "current"

    commands.clear()
    assert tasks.prepare_ui_test_host() == binary
    assert commands == []


def test_ui_test_host_is_rebuilt_when_its_inputs_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = prepare_ui_host(tmp_path, monkeypatch, fingerprint="new")
    host, binary, marker = ui_host_paths(tmp_path)
    (host / "linux").mkdir(parents=True)
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"old host")
    marker.write_text("old", encoding="ascii")
    # The marker is removed first, so the checks in the fake execute pass.
    assert tasks.prepare_ui_test_host() == binary
    assert [command[1] for command in commands] == ["pub", "build"]
    assert marker.read_text(encoding="ascii") == "new"


def test_failed_ui_test_host_build_is_never_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = prepare_ui_host(tmp_path, monkeypatch)
    _host, _binary, marker = ui_host_paths(tmp_path)
    execute = tasks.execute

    def failing(*args: str, **options: Any) -> None:
        execute(*args, **options)
        if args[1] == "build":
            raise Exit("flutter failed with exit code 1", code=1)

    monkeypatch.setattr(tasks, "execute", failing)
    with pytest.raises(Exit, match="flutter failed"):
        tasks.prepare_ui_test_host()
    assert not marker.exists()
    assert [command[1] for command in commands] == ["create", "pub", "build"]


def test_ui_test_host_refuses_an_unrecognized_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = prepare_ui_host(tmp_path, monkeypatch)
    host, _binary, _marker = ui_host_paths(tmp_path)
    host.mkdir(parents=True)
    (host / "precious.txt").write_text("not ours", encoding="utf-8")
    with pytest.raises(Exit, match="unrecognized"):
        tasks.prepare_ui_test_host()
    assert commands == []
    assert (host / "precious.txt").is_file()


def test_ui_test_host_inputs_follow_the_installed_extensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packages = tmp_path / "build/flutter-packages"
    for name in ("finance_saf", "popup_keyboard"):
        (packages / name / "lib").mkdir(parents=True)
        (packages / name / "pubspec.yaml").write_text(f"name: {name}\n", encoding="utf-8")
        (packages / name / "lib" / f"{name}.dart").write_text("// code", encoding="utf-8")
    (tmp_path / "ui_tests/flutter_host").mkdir(parents=True)
    (tmp_path / "ui_tests/flutter_host/main.dart").write_text("// host", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.flet.flutter.pubspec.dependency_overrides]\njni = "1.1.2"\n', encoding="utf-8"
    )
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    monkeypatch.setattr(tasks, "web_client_fingerprint", lambda: "client")
    pubspec, extensions, first = tasks.ui_test_host_inputs()

    from flet.version import flet_version

    assert f"  flet: {flet_version}\n" in pubspec
    assert f"    path: {(packages / 'finance_saf').resolve().as_posix()}\n" in pubspec
    assert f"      ref: v{flet_version}\n" in pubspec
    assert "  jni: 1.1.2\n" in pubspec
    assert "import 'package:popup_keyboard/popup_keyboard.dart' as popup_keyboard;" in extensions
    assert "finance_saf.Extension()," in extensions
    (packages / "popup_keyboard/lib/popup_keyboard.dart").write_text("// new", encoding="utf-8")
    assert tasks.ui_test_host_inputs()[2] != first


def test_ui_test_host_needs_the_built_extensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "ROOT", tmp_path)
    with pytest.raises(Exit, match="build/flutter-packages is missing"):
        tasks.ui_test_host_inputs()


def prepare_ui_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcomes: list[tuple[int, int]]
) -> list[dict[str, object]]:
    """Fake pytest runs: each outcome is (passed, failed); every failed run exits with 1."""
    monkeypatch.setattr(tasks.platform, "system", lambda: "Linux")
    monkeypatch.setattr(tasks.shutil, "which", lambda name: "/usr/bin/xvfb-run")
    monkeypatch.setattr(tasks, "compile_translations", lambda: None)
    monkeypatch.setattr(tasks, "require_desktop_client", lambda: None)
    binary = tmp_path / "textmoney_ui_host"
    monkeypatch.setattr(tasks, "prepare_ui_test_host", lambda: binary)
    calls: list[dict[str, object]] = []
    remaining = list(outcomes)

    def execute(*args: str, **options: object) -> None:
        passed, failed = remaining.pop(0)
        report = Path(next(arg for arg in args if arg.startswith("--junitxml=")).split("=", 1)[1])
        cases = [f'<testcase classname="ui_tests.t" name="ok{n}"/>' for n in range(passed)]
        cases += [
            f'<testcase classname="ui_tests.t" name="bad{n}"><failure/></testcase>'
            for n in range(failed)
        ]
        report.write_text(f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>")
        calls.append({"args": args, **options})
        if failed:
            raise Exit("pytest failed with exit code 1", code=1)

    monkeypatch.setattr(tasks, "execute", execute)
    return calls


def test_ui_tests_run_pytest_under_a_hidden_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = prepare_ui_run(tmp_path, monkeypatch, [(3, 0)])
    tasks.test_ui(Context(), keyword="budgets")
    (call,) = calls
    args = call["args"]
    assert isinstance(args, tuple)
    assert args[:3] == ("xvfb-run", "-a", "-s")
    assert args[4:7] == (sys.executable, "-m", "pytest")
    assert "ui_tests" in args and "no:xdist" in args
    assert args[-2:] == ("-k", "budgets")
    assert "--timeout=300" in args
    env = call["env"]
    assert isinstance(env, dict)
    assert env["FLET_TEST_DEVICE_MODE"] == "0"
    assert env["FLET_TEST_APP_BINARY"] == str(tmp_path / "textmoney_ui_host")
    assert env["FLET_TEST_FLUTTER_APP_DIR"] == str(tasks.UI_TEST_HOST)
    assert env["LIBGL_ALWAYS_SOFTWARE"] == "true"
    assert env["GDK_BACKEND"] == "x11"
    assert call["unset_env"] == ("WAYLAND_DISPLAY",)


def test_ui_tests_report_every_run_and_fail_when_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = prepare_ui_run(tmp_path, monkeypatch, [(5, 0), (4, 1), (5, 0)])
    with pytest.raises(Exit) as failure:
        tasks.test_ui(Context(), runs=3)
    assert failure.value.code == 1
    assert len(calls) == 3
    output = capsys.readouterr().out
    assert "run 1/3" in output and "5 passed, 0 failed" in output
    assert "run 2/3" in output and "4 passed, 1 failed (ui_tests.t::bad0)" in output
    assert "3 runs in" in output and "1 with failures" in output


def test_ui_tests_with_several_clean_runs_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prepare_ui_run(tmp_path, monkeypatch, [(2, 0), (2, 0)])
    tasks.test_ui(Context(), runs=2)
    assert "0 with failures" in capsys.readouterr().out


@pytest.mark.parametrize("runs", [0, -1])
def test_ui_tests_need_at_least_one_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runs: int
) -> None:
    prepare_ui_run(tmp_path, monkeypatch, [])
    with pytest.raises(Exit, match="at least 1"):
        tasks.test_ui(Context(), runs=runs)


def test_ui_tests_are_linux_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = prepare_ui_run(tmp_path, monkeypatch, [])
    monkeypatch.setattr(tasks.platform, "system", lambda: "Windows")
    with pytest.raises(Exit, match="Linux only") as failure:
        tasks.test_ui(Context())
    assert failure.value.code == 1
    assert calls == []


def test_ui_tests_name_the_missing_virtual_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare_ui_run(tmp_path, monkeypatch, [])
    monkeypatch.setattr(tasks.shutil, "which", lambda name: None)
    with pytest.raises(Exit, match="xvfb"):
        tasks.test_ui(Context())


def test_unreadable_ui_test_report_counts_nothing(tmp_path: Path) -> None:
    assert tasks.ui_test_summary(tmp_path / "missing.xml") == (0, 0, [])
    broken = tmp_path / "broken.xml"
    broken.write_text("<testsuites", encoding="utf-8")
    assert tasks.ui_test_summary(broken) == (0, 0, [])


def test_ui_tests_stay_out_of_the_ordinary_checks() -> None:
    import inspect

    project = tomllib.loads((tasks.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    assert "test_ui" not in inspect.getsource(tasks.check)
    assert "test_ui" not in inspect.getsource(tasks.test)
