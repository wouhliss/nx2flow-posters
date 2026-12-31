"""Image conversion for nx2-flow (Pillow).

Shapes mirror nx2-flow and its companion app:

* case wrap: 1294x1000 (front 615, spine 64, back 615), JPEG;
* flat front: 615x1000, JPEG;
* a GameCube or Wii case is wider: wrap 1506x1000 (715 + 76 + 715), front 715x1000;
* icon / home tile: 256x256 square JPEG (the menu ignores any other shape);
* background: at most 1920 px wide, JPEG;
* folder picture: 256x256 square PNG.
"""

from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

WRAP_HEIGHT = 1000
FACE_WIDTH = 615
SPINE_WIDTH = 64
WRAP_WIDTH = FACE_WIDTH * 2 + SPINE_WIDTH
FRONT_WIDTH = 615
FRONT_HEIGHT = 1000
ICON_SIZE = 256
BACKGROUND_MAX_WIDTH = 1920
FOLDER_PICTURE_SIZE = 256

_RESAMPLE = Image.Resampling.LANCZOS


@dataclass(frozen=True)
class CaseShape:
    """A console's case, in pixels at 1000 high."""

    face: int
    spine: int
    height: int = WRAP_HEIGHT

    @property
    def width(self) -> int:
        return self.face * 2 + self.spine


SWITCH_CASE = CaseShape(FACE_WIDTH, SPINE_WIDTH)
# 135 x 190 mm; its spine has the share of the width that GameTDB's wraps and the menu's drawing give it.
DISC_CASE = CaseShape(715, 76)


class ImageProblem(Exception):
    """Input bytes are missing or are not a picture Pillow can read."""


def _open(source: bytes | bytearray | memoryview | str) -> Image.Image:
    try:
        if isinstance(source, (bytes, bytearray, memoryview)):
            image = Image.open(io.BytesIO(bytes(source)))
        else:
            image = Image.open(source)
        image.load()
        # Honour camera/phone EXIF rotation when present.
        try:
            image = ImageOps.exif_transpose(image)
        except Exception:
            pass
        if getattr(image, "is_animated", False):
            try:
                image.seek(0)
            except Exception:
                pass
        return image
    except Exception as exc:  # Pillow raises several unrelated types.
        raise ImageProblem(f"not a picture this tool can read: {exc}") from exc


def picture_size(path: Path) -> tuple[int, int]:
    """Width and height of a picture file, as it is shown; its pixels aren't read."""
    try:
        with Image.open(path) as image:
            width, height = image.size
            turned = image.getexif().get(0x0112, 1) in (5, 6, 7, 8)
    except Exception as exc:  # Pillow raises several unrelated types.
        raise ImageProblem(f"not a picture this tool can read: {exc}") from exc
    return (height, width) if turned else (width, height)


def _to_rgba(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA"):
        return image.convert("RGBA")
    if image.mode == "P" and "transparency" in image.info:
        return image.convert("RGBA")
    return image.convert("RGB")


def flatten(image: Image.Image, ground: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    """Composite onto an opaque RGB ground (JPEG keeps no transparency)."""
    if image.mode == "RGB":
        return image.copy()
    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, ground)
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def cover_crop(image: Image.Image, width: int, height: int) -> Image.Image:
    """Scale to cover width x height and centre-crop the excess."""
    src_w, src_h = image.size
    if src_w <= 0 or src_h <= 0:
        raise ImageProblem("picture has no pixels")
    scale = max(width / src_w, height / src_h)
    scaled_w = max(width, int(src_w * scale + 0.999999))
    scaled_h = max(height, int(src_h * scale + 0.999999))
    scaled = image.resize((scaled_w, scaled_h), _RESAMPLE)
    left = (scaled_w - width) // 2
    top = (scaled_h - height) // 2
    return scaled.crop((left, top, left + width, top + height))


def fit_inside(image: Image.Image, width: int, height: int) -> Image.Image:
    src_w, src_h = image.size
    if src_w <= 0 or src_h <= 0:
        raise ImageProblem("picture has no pixels")
    scale = min(width / src_w, height / src_h)
    new_w = max(1, int(src_w * scale + 0.5))
    new_h = max(1, int(src_h * scale + 0.5))
    return image.resize((new_w, new_h), _RESAMPLE)


def _encode_jpeg(image: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def _encode_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _alpha_composite(dst: Image.Image, src: Image.Image, xy: tuple[int, int]) -> None:
    """Paste an RGBA image onto an RGB dst, keeping alpha."""
    if src.mode == "RGBA":
        dst.paste(src, xy, src.getchannel("A"))
    elif src.mode == "LA":
        rgba = src.convert("RGBA")
        dst.paste(rgba, xy, rgba.getchannel("A"))
    else:
        dst.paste(src.convert("RGB"), xy)


def _average_colour(image: Image.Image) -> tuple[int, int, int]:
    one = image.resize((1, 1), _RESAMPLE).convert("RGB")
    r, g, b = one.getpixel((0, 0))
    return int(r), int(g), int(b)


def _shade(colour: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(round(channel * factor)))) for channel in colour)  # type: ignore[return-value]


def _font(size: int) -> Any:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _ascii(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)  # "Pokémon" keeps its e
    return "".join(ch for ch in text if 0x20 <= ord(ch) <= 0x7E).strip()


def _draw_centered_text(image: Image.Image, text: str, centre_x: int, top: int, max_width: int, size: int = 32) -> None:
    """Draw white title text on an RGBA image, shrinking to fit max_width."""
    clean = _ascii(text)
    if not clean:
        return
    draw = ImageDraw.Draw(image)
    font_size = size
    while font_size >= 12:
        font = _font(font_size)
        box = draw.textbbox((0, 0), clean, font=font)
        if box[2] - box[0] <= max_width:
            break
        font_size -= 2
    font = _font(font_size)
    box = draw.textbbox((0, 0), clean, font=font)
    x = centre_x - (box[2] - box[0]) // 2 - box[0]
    y = top - box[1]
    draw.text((x, y), clean, font=font, fill=(255, 255, 255, 255))


def _rotated_title_strip(text: str, max_width: int, max_height: int) -> Image.Image | None:
    clean = _ascii(text)
    if not clean:
        return None
    font = _font(24)
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    box = probe.textbbox((0, 0), clean, font=font)
    text_w, text_h = box[2] - box[0], box[3] - box[1]
    strip = Image.new("RGBA", (text_w + 8, text_h + 8), (0, 0, 0, 0))
    ImageDraw.Draw(strip).text((4 - box[0], 4 - box[1]), clean, font=font, fill=(255, 255, 255, 255))
    rotated = strip.rotate(90, expand=True)
    return fit_inside(rotated, max_width, max_height)


def compose_wrap(
    front: bytes | str,
    hero: bytes | str | None = None,
    logo: bytes | str | None = None,
    title: str = "",
    case: CaseShape = SWITCH_CASE,
) -> bytes:
    """Build a full case wrap (back + spine + front) from a portrait cover.

    This follows the companion app's composeWrap: the back is the cover blurred
    and darkened, with a band of the hero picture and the logo; the spine takes
    the cover's tinted average colour and the rotated logo (or the title); the
    front is the cover as it is.
    """
    face, spine = case.face, case.spine
    front_src = _open(front)
    hero_src = _open(hero) if hero else None
    logo_src = _open(logo) if logo else None

    front_face = flatten(cover_crop(_to_rgba(front_src), face, case.height), (0, 0, 0))
    tint = _average_colour(front_face)
    wrap = Image.new("RGB", (case.width, case.height), (0, 0, 0))

    # Back.
    small = front_face.resize((max(1, face // 4), max(1, case.height // 4)), _RESAMPLE)
    blurred = small.filter(ImageFilter.GaussianBlur(radius=6))
    back = blurred.resize((face, case.height), _RESAMPLE)
    back = ImageEnhance.Brightness(back).enhance(0.45)
    wrap.paste(back, (0, 0))

    if hero_src is not None:
        band_w = face - 60
        band_h = int(round(band_w * 0.56))
        band = flatten(cover_crop(_to_rgba(hero_src), band_w, band_h), (0, 0, 0))
        wrap.paste(band, (30, 420))
        ImageDraw.Draw(wrap).rectangle((29, 419, 30 + band_w, 420 + band_h), outline=(240, 240, 240), width=2)

    if logo_src is not None:
        logo_rgba = _to_rgba(logo_src)
        fitted = fit_inside(logo_rgba, face - 120, 260)
        _alpha_composite(wrap, fitted, ((face - fitted.width) // 2, 70 + (260 - fitted.height) // 2))
    elif title:
        text_layer = Image.new("RGBA", (face, 260), (0, 0, 0, 0))
        _draw_centered_text(text_layer, title, face // 2, 120, face - 60)
        _alpha_composite(wrap, text_layer, (0, 70))

    # Spine.
    ImageDraw.Draw(wrap).rectangle(
        (face, 0, face + spine - 1, case.height - 1),
        fill=_shade(tint, 0.55),
    )
    along: Image.Image | None = None
    if logo_src is not None:
        rotated = _to_rgba(logo_src).rotate(90, expand=True)
        along = fit_inside(rotated, spine - 14, case.height - 260)
    elif title:
        along = _rotated_title_strip(title, spine - 18, case.height - 260)
    if along is not None:
        _alpha_composite(
            wrap,
            along,
            (
                face + (spine - along.width) // 2,
                150 + (case.height - 260 - along.height) // 2,
            ),
        )

    # Front face.
    wrap.paste(front_face, (face + spine, 0))
    return _encode_jpeg(wrap, 90)


def make_front(source: bytes | str, case: CaseShape = SWITCH_CASE) -> bytes:
    """Flat cover JPEG, 615x1000 for a Switch case."""
    image = _open(source)
    face = flatten(cover_crop(_to_rgba(image), case.face, case.height), (0, 0, 0))
    return _encode_jpeg(face, 90)


def make_poster(picture: bytes | str, case: CaseShape = SWITCH_CASE) -> bytes:
    """A cover made of a picture of another shape, all of it kept, over a blurred copy of itself."""
    image = flatten(_to_rgba(_open(picture)), (0, 0, 0))
    small = cover_crop(image, case.face // 4, case.height // 4).filter(ImageFilter.GaussianBlur(radius=8))
    poster = ImageEnhance.Brightness(small.resize((case.face, case.height), _RESAMPLE)).enhance(0.6)
    whole = fit_inside(image, case.face, case.height)
    poster.paste(whole, ((case.face - whole.width) // 2, (case.height - whole.height) // 2))
    return _encode_jpeg(poster, 92)


def make_wrap(source: bytes | str, case: CaseShape = SWITCH_CASE) -> bytes:
    """A scanned case wrap as the JPEG the menu turns, 1294x1000 for a Switch case; its spine stays in the middle."""
    image = _open(source)
    return _encode_jpeg(flatten(cover_crop(_to_rgba(image), case.width, case.height), (0, 0, 0)), 92)


def front_from_wrap(source: bytes | str, case: CaseShape = SWITCH_CASE) -> bytes:
    """Cut the front face out of a GameTDB-style wrap: a 615x1000 JPEG, or for other cases as large as it is there."""
    image = _open(source)
    rgba = _to_rgba(image)
    if case != SWITCH_CASE:
        start = round(rgba.width * (1 - case.face / case.width))
        return _encode_jpeg(flatten(rgba.crop((start, 0, rgba.width, rgba.height)), (0, 0, 0)), 90)
    if rgba.width > FACE_WIDTH + SPINE_WIDTH:
        start = rgba.width - FACE_WIDTH
        front = rgba.crop((start, 0, start + FACE_WIDTH, min(rgba.height, FRONT_HEIGHT)))
        if front.size != (FRONT_WIDTH, FRONT_HEIGHT):
            front = cover_crop(front, FRONT_WIDTH, FRONT_HEIGHT)
    else:
        front = cover_crop(rgba, FRONT_WIDTH, FRONT_HEIGHT)
    return _encode_jpeg(flatten(front, (0, 0, 0)), 90)


def make_icon(source: bytes | str) -> bytes:
    """Square 256x256 JPEG icon, as the menu requires in cache/<id>.jpg."""
    image = _open(source)
    face = flatten(cover_crop(_to_rgba(image), ICON_SIZE, ICON_SIZE), (32, 32, 32))
    return _encode_jpeg(face, 92)


def make_background(source: bytes | str) -> bytes:
    """Background JPEG, at most 1920 px wide (as the menu reduces them anyway)."""
    image = _open(source)
    flat = flatten(_to_rgba(image), (0, 0, 0))
    if flat.width > BACKGROUND_MAX_WIDTH:
        new_h = max(1, int(round(flat.height * (BACKGROUND_MAX_WIDTH / flat.width))))
        flat = flat.resize((BACKGROUND_MAX_WIDTH, new_h), _RESAMPLE)
    return _encode_jpeg(flat, 88)


def make_square_png(source: bytes | str) -> bytes:
    """256x256 PNG for /nx2-flow/folders/<view folder>.png."""
    image = _open(source)
    rgba = _to_rgba(image)
    face = cover_crop(rgba, FOLDER_PICTURE_SIZE, FOLDER_PICTURE_SIZE)
    return _encode_png(face)


def as_jpeg(source: bytes | str, max_width: int = 2048, quality: int = 90) -> bytes:
    """Any readable picture as an opaque JPEG, scaled down to max_width."""
    image = _open(source)
    flat = flatten(_to_rgba(image), (0, 0, 0))
    if flat.width > max_width:
        new_h = max(1, int(round(flat.height * (max_width / flat.width))))
        flat = flat.resize((max_width, new_h), _RESAMPLE)
    return _encode_jpeg(flat, quality)


def is_jpeg(data: bytes) -> bool:
    return len(data) > 3 and data[:3] == b"\xff\xd8\xff"


def looks_like_image(data: bytes) -> bool:
    """Recognise the image types GameTDB, SteamGridDB and the menu use."""
    if len(data) < 12:
        return False
    if data[:3] == b"\xff\xd8\xff":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def ensure_compatible_image(data: bytes, *, jpeg_quality: int = 90, max_width: int = 2048) -> bytes:
    """Keep a JPEG as-is; convert PNG/GIF/WebP to JPEG the menu can read."""
    if is_jpeg(data):
        return data
    return as_jpeg(data, max_width=max_width, quality=jpeg_quality)
