import json
import random
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from app.icon_pictures import (
    MAX_SOURCE,
    UPLOAD_SIDE,
    cut_emblem,
    emblem_prompt,
    parse_emblem_box,
    prepare_picture,
)
from app.icons import MAX_INPUT, IconAsset, IconError, normalize_image
from app.infrastructure.ai import MAX_IMAGE_BYTES

WHITE = (255, 255, 255, 255)
RED = (220, 20, 30, 255)
BLUE = (20, 40, 200, 255)


def encode(image: Image.Image, format: str = "PNG", **options: object) -> bytes:
    output = BytesIO()
    image.save(output, format=format, **options)
    return output.getvalue()


def decode(data: bytes) -> Image.Image:
    with Image.open(BytesIO(data)) as image:
        return image.convert("RGBA")


def logo(width: int = 1000, height: int = 400) -> Image.Image:
    """A synthetic mark on the left and a separate caption bar on the right."""
    image = Image.new("RGBA", (width, height), WHITE)
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 100, 299, 299), fill=RED)
    draw.rectangle((400, 180, 899, 219), fill=BLUE)
    return image


MARK_BOX = (80, 200, 320, 800)  # Loosely around the mark in thousandths.


def colors(data: bytes) -> set[tuple[int, int, int]]:
    """Dominant opaque colors of an icon, ignoring resampled edges."""
    image = decode(data)
    pixels = image.tobytes()
    found = set()
    for index in range(0, len(pixels), 4):
        red, green, blue, alpha = pixels[index : index + 4]
        if alpha == 255:
            for color in (WHITE, RED, BLUE):
                if max(abs(red - color[0]), abs(green - color[1]), abs(blue - color[2])) < 10:
                    found.add(color[:3])
    return found


def pixel(image: Image.Image, x: int, y: int) -> tuple[int, ...]:
    value = image.getpixel((x, y))
    assert isinstance(value, tuple)
    return value


def extent(image: Image.Image) -> tuple[int, int]:
    """Size of the solid content, ignoring faint resampling ringing around it."""
    box = image.getchannel("A").point([0] * 128 + [255] * 128).getbbox()
    assert box is not None
    return box[2] - box[0], box[3] - box[1]


def stored(data: bytes) -> IconAsset:
    asset = IconAsset("Synthetic", data, False, "User-provided", "Unverified", "Synthetic")
    return IconAsset.parse(asset.serialize())


def test_wide_logo_gets_whole_and_trimmed_candidates() -> None:
    data = encode(logo())
    with pytest.raises(IconError, match="icon_dimensions"):
        normalize_image(data)
    picture = prepare_picture(data, upload_limit=MAX_IMAGE_BYTES)
    whole = decode(picture.whole)
    assert whole.size == (96, 96)
    assert pixel(whole, 48, 48 - 15) == WHITE  # The background is retained.
    assert pixel(whole, 0, 0)[3] == 0  # Only the square padding is transparent.
    assert picture.trimmed is not None
    trimmed = decode(picture.trimmed)
    assert trimmed.size == (96, 96)
    assert colors(picture.trimmed) == {RED[:3], BLUE[:3]}
    assert 82 <= extent(trimmed)[0] <= 86  # The content fills the square but for a small margin.
    for value in (picture.whole, picture.trimmed):
        asset = stored(value)
        assert asset.data and not asset.monochrome and asset.adaptive_layers is None
    assert picture.source == data


def test_background_is_removed_from_the_edges_only() -> None:
    image = Image.new("RGBA", (200, 200), WHITE)
    draw = ImageDraw.Draw(image)
    draw.rectangle((40, 40, 159, 159), fill=RED)
    draw.rectangle((80, 80, 119, 119), fill=WHITE)
    picture = prepare_picture(encode(image), upload_limit=MAX_IMAGE_BYTES)
    assert picture.trimmed is not None
    trimmed = decode(picture.trimmed)
    assert pixel(trimmed, trimmed.width // 2, trimmed.height // 2) == WHITE
    assert pixel(trimmed, 0, 0)[3] == 0


def test_noisy_edges_are_not_treated_as_a_background() -> None:
    image = Image.frombytes("RGB", (100, 100), random.Random(1).randbytes(30_000))
    picture = prepare_picture(encode(image), upload_limit=MAX_IMAGE_BYTES)
    assert picture.trimmed is not None
    assert decode(picture.trimmed).getchannel("A").getbbox() is not None
    assert pixel(decode(picture.trimmed), 48, 48)[3] == 255


def test_source_over_the_import_limit_is_accepted_and_reduced_for_upload() -> None:
    image = Image.frombytes("RGB", (1800, 1200), random.Random(2).randbytes(1800 * 1200 * 3))
    data = encode(image)
    assert MAX_INPUT < len(data) <= MAX_SOURCE
    with pytest.raises(IconError, match="icon_size"):
        normalize_image(data)
    picture = prepare_picture(data, upload_limit=MAX_IMAGE_BYTES)
    assert len(picture.upload) <= MAX_IMAGE_BYTES
    assert max(decode(picture.upload).size) <= UPLOAD_SIDE
    assert len(picture.whole) <= MAX_INPUT
    stored(picture.whole)
    smaller = prepare_picture(data, upload_limit=1024 * 1024)
    assert len(smaller.upload) <= 1024 * 1024


@pytest.mark.parametrize(
    ("size", "message"),
    [
        ((47, 100), "icon_picture_dimensions"),
        ((8193, 1000), "icon_picture_dimensions"),
        ((8000, 5001), "icon_picture_dimensions"),
        ((1001, 100), "icon_picture_dimensions"),
    ],
)
def test_excessive_dimensions_are_rejected(size: tuple[int, int], message: str) -> None:
    with pytest.raises(IconError, match=message):
        prepare_picture(encode(Image.new("1", size)), upload_limit=MAX_IMAGE_BYTES)


@pytest.mark.parametrize("limit", [7_500, 2_000])
def test_decompression_bombs_are_rejected(monkeypatch: pytest.MonkeyPatch, limit: int) -> None:
    data = encode(Image.new("RGB", (100, 100), "red"))
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)
    with pytest.raises(IconError, match="icon_picture_dimensions"):
        prepare_picture(data, upload_limit=MAX_IMAGE_BYTES)


def test_unusable_files_are_rejected() -> None:
    animated = encode(
        Image.new("RGB", (64, 64), "red"),
        save_all=True,
        append_images=[Image.new("RGB", (64, 64), "blue")],
    )
    for data, message in (
        (b"", "icon_picture_size"),
        (b"x" * (MAX_SOURCE + 1), "icon_picture_size"),
        (b"not a picture", "icon_picture_format"),
        (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"/>', "icon_picture_format"),
        (encode(Image.new("RGB", (64, 64)), "GIF"), "icon_picture_format"),
        (animated, "icon_picture_format"),
        (encode(logo())[:200], "icon_picture_format"),
        (encode(Image.new("RGBA", (64, 64))), "icon_picture_blank"),
    ):
        with pytest.raises(IconError, match=message):
            prepare_picture(data, upload_limit=MAX_IMAGE_BYTES)


def test_solid_picture_keeps_only_the_whole_candidate() -> None:
    picture = prepare_picture(
        encode(Image.new("RGB", (64, 64), "white")), upload_limit=MAX_IMAGE_BYTES
    )
    assert picture.trimmed is None
    assert decode(picture.whole).size == (64, 64)


@pytest.mark.parametrize("format", ["JPEG", "WEBP", "MPO"])
def test_other_formats_and_camera_orientation(format: str) -> None:
    image = Image.new("RGB", (200, 100), "white")
    ImageDraw.Draw(image).rectangle((20, 20, 79, 79), fill=RED[:3])
    exif = Image.Exif()
    exif[274] = 6  # Rotate to portrait on display.
    options: dict[str, object] = {"exif": exif}
    if format == "MPO":
        options |= {"save_all": True, "append_images": [image.copy()]}
    picture = prepare_picture(encode(image, format, **options), upload_limit=MAX_IMAGE_BYTES)
    assert decode(picture.upload).size == (100, 200)


def test_emblem_is_cut_without_its_caption() -> None:
    result = cut_emblem(encode(logo()), MARK_BOX)
    image = decode(result)
    assert image.size == (96, 96)
    assert colors(result) == {RED[:3]}
    assert pixel(image, 0, 0)[3] == 0
    assert all(82 <= side <= 86 for side in extent(image))
    assert stored(result).adaptive_layers is None


def test_tight_box_around_a_filled_emblem_keeps_it() -> None:
    result = cut_emblem(encode(logo()), (100, 250, 300, 750))
    assert colors(result) == {RED[:3]}
    assert pixel(decode(result), 48, 48)[3] == 255


def test_emblem_background_is_found_in_the_box_when_the_picture_has_none() -> None:
    image = Image.frombytes("RGB", (400, 400), random.Random(3).randbytes(480_000))
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 100, 299, 299), fill="white")
    draw.rectangle((160, 160, 239, 239), fill=RED[:3])
    result = cut_emblem(encode(image), (250, 250, 750, 750))
    assert colors(result) == {RED[:3]}
    assert pixel(decode(result), 0, 0)[3] == 0


def test_small_emblem_is_cut_from_original_pixels_and_remains_storable() -> None:
    image = Image.new("RGB", (4000, 4000), "white")
    draw = ImageDraw.Draw(image)
    # Vertical stripes disappear if the crop is taken from a reduced copy.
    for x in range(2000, 2120, 20):
        draw.rectangle((x, 2000, x + 9, 2119), fill=RED[:3])
    result = cut_emblem(encode(image), (495, 495, 535, 535))
    row = [pixel(decode(result), x, 48)[3] for x in range(96)]
    assert sum(left < 128 <= right for left, right in zip(row, row[1:], strict=False)) == 6

    tiny = Image.new("RGB", (100, 100), "white")
    ImageDraw.Draw(tiny).rectangle((40, 40, 49, 49), fill=RED[:3])
    small = cut_emblem(encode(tiny), (350, 350, 550, 550))
    assert decode(small).size == (48, 48)
    stored(small)


@pytest.mark.parametrize(
    "box",
    [
        (700, 0, 1000, 100),  # Only background.
        (100, 250, 101, 750),  # Narrower than a usable crop.
    ],
)
def test_unusable_regions_are_rejected(box: tuple[float, float, float, float]) -> None:
    with pytest.raises(IconError, match="icon_picture_box"):
        cut_emblem(encode(logo()), box)


def test_valid_box_is_parsed() -> None:
    assert parse_emblem_box({"left": 0, "top": 2.5, "right": 1000, "bottom": 900}) == (
        0,
        2.5,
        1000,
        900,
    )


@pytest.mark.parametrize(
    "reply",
    [
        "null",
        "[1, 2, 3, 4]",
        "{}",
        '{"left": 0, "top": 0, "right": 0, "bottom": 0}',
        '{"left": 500, "top": 100, "right": 400, "bottom": 200}',
        '{"left": -1, "top": 0, "right": 10, "bottom": 10}',
        '{"left": 0, "top": 0, "right": 1001, "bottom": 10}',
        '{"left": 0, "top": 0, "right": NaN, "bottom": 10}',
        '{"left": 0, "top": 0, "right": Infinity, "bottom": 10}',
        '{"left": "0", "top": 0, "right": 10, "bottom": 10}',
        '{"left": false, "top": 0, "right": true, "bottom": 10}',
        '{"left": 0, "top": 0, "right": 10}',
    ],
)
def test_invalid_boxes_are_rejected(reply: str) -> None:
    with pytest.raises(ValueError):
        parse_emblem_box(json.loads(reply))


def test_emblem_prompt_adds_only_a_nonempty_hint() -> None:
    base = emblem_prompt("  ")
    assert "hint" not in base and "caption" in base
    assert emblem_prompt(" the round part ").endswith("\nthe round part")
