from __future__ import annotations

import io

import pytest
from PIL import Image

from nx2flow_posters.images import (
    BACKGROUND_MAX_WIDTH,
    FACE_WIDTH,
    FRONT_HEIGHT,
    FRONT_WIDTH,
    ICON_SIZE,
    WRAP_HEIGHT,
    WRAP_WIDTH,
    ImageProblem,
    as_jpeg,
    compose_wrap,
    ensure_compatible_image,
    front_from_wrap,
    is_jpeg,
    looks_like_image,
    make_background,
    make_front,
    make_icon,
    make_square_png,
)
from tests.builders import image_bytes


def _open(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


def test_make_icon_is_square_jpeg_256():
    src = image_bytes(600, 900, (220, 20, 20), fmt="PNG", alpha=128)
    out = make_icon(src)
    assert is_jpeg(out)
    image = _open(out)
    assert image.format == "JPEG"
    assert image.size == (ICON_SIZE, ICON_SIZE)


def test_make_front_and_background_sizes():
    front = _open(make_front(image_bytes(300, 300, (10, 200, 10))))
    assert front.format == "JPEG" and front.size == (FRONT_WIDTH, FRONT_HEIGHT)
    wide = _open(make_background(image_bytes(3000, 300, (0, 100, 200), fmt="PNG")))
    assert wide.size == (BACKGROUND_MAX_WIDTH, 192)
    small = _open(make_background(image_bytes(800, 450, (5, 5, 5), fmt="PNG", alpha=0)))
    assert small.size == (800, 450)  # never enlarged; transparent PNG flattened


def test_make_square_png_preserves_square_png():
    out = make_square_png(image_bytes(400, 200, (40, 50, 60), fmt="PNG", alpha=200))
    image = _open(out)
    assert image.format == "PNG" and image.size == (256, 256) and image.mode == "RGBA"


def test_compose_wrap_layout_and_pieces():
    front = image_bytes(600, 900, (220, 20, 20), fmt="PNG")
    hero = image_bytes(1600, 600, (20, 20, 220), fmt="PNG")
    logo = image_bytes(400, 150, (255, 255, 255), fmt="PNG", alpha=255)
    out = compose_wrap(front, hero=hero, logo=logo, title="Test Game")
    assert is_jpeg(out)
    image = _open(out).convert("RGB")
    assert image.size == (WRAP_WIDTH, WRAP_HEIGHT) == (1294, 1000)
    # Front face (right side) is red.
    r, g, b = image.getpixel((WRAP_WIDTH - 50, 300))
    assert r > 150 and b < 90
    # Back (left) is darkened red/blurred, not as bright as the front.
    r2, g2, b2 = image.getpixel((30, 60))
    assert r2 < r
    # Spine is tinted red.
    sr, sg, sb = image.getpixel((FACE_WIDTH + 2, 10))
    assert sr > sb
    # The hero band is blue somewhere around its middle.
    band_r, band_g, band_b = image.getpixel((30 + 200, 420 + 100))
    assert band_b > 130 and band_r < 110


def test_compose_wrap_without_extras_and_front_from_wrap():
    out = compose_wrap(image_bytes(600, 900, (10, 180, 10), fmt="PNG"), title="Only Title")
    image = _open(out).convert("RGB")
    assert image.size == (WRAP_WIDTH, WRAP_HEIGHT)
    # Front face is still green (bottom-right corner avoids the centre stripe).
    r, g, b = image.getpixel((WRAP_WIDTH - 5, WRAP_HEIGHT - 5))
    assert g > 120 and r < 80
    front = _open(front_from_wrap(out))
    assert front.format == "JPEG" and front.size == (FRONT_WIDTH, FRONT_HEIGHT)
    r, g, b = front.convert("RGB").getpixel((FRONT_WIDTH - 5, FRONT_HEIGHT - 5))
    assert g > 120 and r < 80
    # The spine must not leak into the extracted front: its left column is the cover's left edge (green), not dark red.
    lr, lg, lb = front.convert("RGB").getpixel((2, FRONT_HEIGHT - 5))
    assert lg > 100


def test_as_jpeg_and_helpers():
    png = image_bytes(2400, 1200, (1, 2, 3), fmt="PNG", alpha=0)
    jpg = as_jpeg(png, max_width=1000)
    image = _open(jpg)
    assert image.size == (1000, 500) and image.format == "JPEG"
    raw_jpeg = image_bytes(100, 100, (50, 60, 70), fmt="JPEG")
    assert ensure_compatible_image(raw_jpeg) is raw_jpeg
    converted = ensure_compatible_image(png, max_width=2048)
    assert is_jpeg(converted) and _open(converted).format == "JPEG"
    assert looks_like_image(raw_jpeg) and looks_like_image(png)
    assert not looks_like_image(b"<html>error</html>")
    with pytest.raises(ImageProblem):
        make_icon(b"not an image")
