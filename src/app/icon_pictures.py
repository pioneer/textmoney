"""Local icon candidates from a user's own picture: whole, trimmed and emblem cut-out.

Pictures have their own, wider input limits. Results are ordinary stored raster
icons; their colors are kept, without theme adaptation.
"""

import io
import math
import warnings
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError

from app.icons import RASTER_SIZE, IconError

MAX_SOURCE = 10 * 1024 * 1024
MIN_SOURCE_SIDE = 48
MAX_SOURCE_SIDE = 8192
MAX_SOURCE_PIXELS = 40_000_000
MAX_SOURCE_RATIO = 10
UPLOAD_SIDE = 1536

_BOX_KEYS = ("left", "top", "right", "bottom")
_BOX_SCALE = 1000
_MIN_BOX_SIDE = 8
# Backgrounds are processed on a reduced copy, several times larger than an icon.
_WORK_SIDE = 384
_MIN_ICON_SIDE = 48  # Stored raster icons must be at least this large.
_MARGIN = 1 / 16
_TOLERANCE = 32
_UNIFORM_SHARE = 0.75
_VISIBLE_ALPHA = 16
_VISIBLE = [0] * _VISIBLE_ALPHA + [255] * (256 - _VISIBLE_ALPHA)

EMBLEM_BOX_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        key: {"type": "number", "minimum": 0, "maximum": _BOX_SCALE} for key in _BOX_KEYS
    },
    "required": list(_BOX_KEYS),
    "additionalProperties": False,
}
_EMBLEM_PROMPT = (
    "Locate the emblem in this picture: the graphic mark or symbol, excluding any caption, "
    "name, slogan or other text placed beside, above or below it. Letters that are part of the "
    "mark itself belong to the emblem. If the picture contains only lettering, choose its most "
    "distinctive compact part. Return the tightest bounding box around the emblem as left, top, "
    "right and bottom, measured from the top-left corner and scaled from 0 to 1000 relative to "
    "the picture width (left, right) and height (top, bottom). If there is no emblem, return 0 "
    "for all four values."
)

Box = tuple[float, float, float, float]
Region = tuple[int, int, int, int]
Color = tuple[int, int, int]


@dataclass(frozen=True, repr=False)
class Picture:
    """A validated source picture and the candidates computed on this device."""

    source: bytes
    whole: bytes
    trimmed: bytes | None
    upload: bytes  # A reduced PNG copy that fits the AI request limits.


def emblem_prompt(hint: str) -> str:
    hint = hint.strip()
    if not hint:
        return _EMBLEM_PROMPT
    return f"{_EMBLEM_PROMPT}\nOptional hint from the user about the wanted part:\n{hint}"


def parse_emblem_box(value: object) -> Box:
    """Validate an untrusted bounding box, in thousandths of the picture size."""
    if not isinstance(value, dict):
        raise ValueError("Expected a bounding box object")
    left, top, right, bottom = (value.get(key) for key in _BOX_KEYS)
    if not (
        isinstance(left, int | float)
        and isinstance(top, int | float)
        and isinstance(right, int | float)
        and isinstance(bottom, int | float)
    ) or any(isinstance(item, bool) for item in (left, top, right, bottom)):
        raise ValueError("Bounding box values must be numbers")
    # Comparisons also reject NaN and infinities.
    if not (0 <= left < right <= _BOX_SCALE and 0 <= top < bottom <= _BOX_SCALE):
        raise ValueError("Bounding box is empty or outside the picture")
    return left, top, right, bottom


def prepare_picture(data: bytes, *, upload_limit: int) -> Picture:
    image = _decode(data)
    if _bounds(image) is None:
        raise IconError("icon_picture_blank")
    full = (0, 0, *image.size)
    _, background = _edges(_reduced(image, full))
    content = _isolate(image, full, background)
    return Picture(
        data,
        _whole_icon(image),
        _square_icon(content) if content is not None else None,
        _upload_copy(image, upload_limit),
    )


def cut_emblem(data: bytes, box: Box) -> bytes:
    """Crop the original-resolution picture to a validated box and make an icon of it."""
    image = _decode(data)
    left, top, right, bottom = box
    region = (
        math.floor(left * image.width / _BOX_SCALE),
        math.floor(top * image.height / _BOX_SCALE),
        math.ceil(right * image.width / _BOX_SCALE),
        math.ceil(bottom * image.height / _BOX_SCALE),
    )
    if min(region[2] - region[0], region[3] - region[1]) < _MIN_BOX_SIDE:
        raise IconError("icon_picture_box")
    # Prefer the picture's own background: a tight box around a filled emblem would
    # otherwise present the emblem's color as the background to remove.
    transparent, background = _edges(_reduced(image, (0, 0, *image.size)))
    if not transparent and background is None:
        _, background = _edges(_reduced(image, region))
    content = _isolate(image, region, background)
    if content is None:
        raise IconError("icon_picture_box")
    return _square_icon(content)


def _decode(data: bytes) -> Image.Image:
    if not data or len(data) > MAX_SOURCE:
        raise IconError("icon_picture_size")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as original:
                width, height = original.size
                # Dimensions come from the header, before any pixels are decoded.
                if (
                    min(width, height) < MIN_SOURCE_SIDE
                    or max(width, height) > MAX_SOURCE_SIDE
                    or width * height > MAX_SOURCE_PIXELS
                    or max(width, height) > MAX_SOURCE_RATIO * min(width, height)
                ):
                    raise IconError("icon_picture_dimensions")
                # Multi-picture JPEG camera files are stills; use their primary frame.
                if original.format != "MPO" and getattr(original, "n_frames", 1) != 1:
                    raise IconError("icon_picture_format")
                return ImageOps.exif_transpose(original).convert("RGBA")
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise IconError("icon_picture_dimensions") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise IconError("icon_picture_format") from exc


def _fitted(size: tuple[int, int], side: int) -> tuple[int, int]:
    scale = min(1.0, side / max(size))
    return max(1, round(size[0] * scale)), max(1, round(size[1] * scale))


def _reduced(image: Image.Image, region: Region, side: int = _WORK_SIDE) -> Image.Image:
    crop = image if region == (0, 0, *image.size) else image.crop(region)
    return crop.resize(_fitted(crop.size, side), Image.Resampling.LANCZOS, reducing_gap=3.0)


def _bounds(image: Image.Image) -> Region | None:
    return image.getchannel("A").point(_VISIBLE).getbbox()


def _edges(image: Image.Image) -> tuple[bool, Color | None]:
    """Report whether the edges are already transparent, or else their uniform color."""
    width, height = image.size
    pixels: list[bytes] = []
    for strip in (
        (0, 0, width, 1),
        (0, height - 1, width, height),
        (0, 0, 1, height),
        (width - 1, 0, width, height),
    ):
        data = image.crop(strip).tobytes()
        pixels.extend(data[index : index + 4] for index in range(0, len(data), 4))
    if sum(pixel[3] < _VISIBLE_ALPHA for pixel in pixels) * 2 >= len(pixels):
        return True, None
    opaque = [pixel for pixel in pixels if pixel[3] >= 240]
    if not opaque:
        return False, None
    red, green, blue = (
        sorted(pixel[band] for pixel in opaque)[len(opaque) // 2] for band in (0, 1, 2)
    )
    color = (red, green, blue)
    matching = sum(
        all(abs(pixel[band] - color[band]) <= _TOLERANCE for band in (0, 1, 2)) for pixel in opaque
    )
    return False, color if matching >= _UNIFORM_SHARE * len(pixels) else None


def _clear_background(image: Image.Image, color: Color) -> None:
    """Make the background transparent, flood filling from the edges only."""
    difference = ImageChops.difference(image.convert("RGB"), Image.new("RGB", image.size, color))
    red, green, blue = difference.split()
    distance = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    alpha = image.getchannel("A")
    passable = ImageChops.lighter(
        distance.point([128] * (_TOLERANCE + 1) + [0] * (255 - _TOLERANCE)),
        alpha.point([128] * _VISIBLE_ALPHA + [0] * (256 - _VISIBLE_ALPHA)),
    )
    # A passable frame lets one seed reach every region that touches any edge.
    framed = Image.new("L", (image.width + 2, image.height + 2), 128)
    framed.paste(passable, (1, 1))
    ImageDraw.floodfill(framed, (0, 0), 255)
    filled = framed.crop((1, 1, image.width + 1, image.height + 1))
    image.putalpha(ImageChops.darker(alpha, filled.point([255] * 255 + [0])))


def _isolate(image: Image.Image, region: Region, background: Color | None) -> Image.Image | None:
    """Return the visible content of a region, without its edge background and margins."""

    def process(area: Region) -> tuple[Image.Image, Region | None]:
        work = _reduced(image, area)
        if background is not None:
            _clear_background(work, background)
        return work, _bounds(work)

    work, bounds = process(region)
    if bounds is None:
        return None
    scale_x = (region[2] - region[0]) / work.width
    scale_y = (region[3] - region[1]) / work.height
    tight = (
        max(region[0], region[0] + math.floor((bounds[0] - 2) * scale_x)),
        max(region[1], region[1] + math.floor((bounds[1] - 2) * scale_y)),
        min(region[2], region[0] + math.ceil((bounds[2] + 2) * scale_x)),
        min(region[3], region[1] + math.ceil((bounds[3] + 2) * scale_y)),
    )
    if max(scale_x, scale_y) > 1 and tight != region:
        # The reduced copy only located the content; redo it from original pixels,
        # so that a small mark in a large picture keeps its detail.
        work, bounds = process(tight)
        if bounds is None:
            return None
    return work.crop(bounds)


def _png(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _centered(image: Image.Image, side: int) -> Image.Image:
    square = Image.new("RGBA", (side, side))
    square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    return square


def _whole_icon(image: Image.Image) -> bytes:
    side = min(RASTER_SIZE, max(image.size))
    return _png(_centered(_reduced(image, (0, 0, *image.size), side), side))


def _square_icon(content: Image.Image) -> bytes:
    square = _centered(content, round(max(content.size) / (1 - 2 * _MARGIN)))
    side = min(RASTER_SIZE, max(_MIN_ICON_SIDE, square.width))
    return _png(square.resize((side, side), Image.Resampling.LANCZOS))


def _upload_copy(image: Image.Image, limit: int) -> bytes:
    side = UPLOAD_SIDE
    while side >= MIN_SOURCE_SIDE:
        data = _png(_reduced(image, (0, 0, *image.size), side))
        if len(data) <= limit:
            return data
        side = side * 3 // 4
    raise IconError("icon_picture_size")
