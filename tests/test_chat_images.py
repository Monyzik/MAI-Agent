import base64
from io import BytesIO

import pytest
from app.chat_images import ChatImageTooLarge, prepare_chat_image
from PIL import Image, PngImagePlugin


def test_grayscale_png_preserves_16_bit_pixels_and_transparency():
    source = Image.frombytes("I;16", (3, 1), b"\x00\x00\x00\x01\x00\x80")
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_text("Comment", "synthetic metadata")
    raw = BytesIO()
    source.save(raw, "PNG", transparency=256, pnginfo=pnginfo)

    result = prepare_chat_image(raw.getvalue(), 4096, "image/png")
    with Image.open(BytesIO(base64.b64decode(result["data"]))) as cleaned:
        assert cleaned.mode == "I;16"
        assert [cleaned.getpixel((x, 0)) for x in range(3)] == [0, 256, 32768]
        assert cleaned.info == {"transparency": 256}


@pytest.mark.parametrize("image_format", ["GIF", "WEBP", "PNG"])
def test_animation_keeps_frames_and_timing(image_format):
    raw = BytesIO()
    first = Image.new("RGB", (3, 2), "red")
    second = Image.new("RGB", first.size, "blue")
    first.save(
        raw,
        image_format,
        save_all=True,
        append_images=[second],
        duration=[100, 200],
        loop=2,
    )
    result = prepare_chat_image(raw.getvalue(), max_bytes=10000)
    with (
        Image.open(raw) as source,
        Image.open(BytesIO(base64.b64decode(result["data"]))) as clean,
    ):
        assert clean.n_frames == 2
        assert clean.info["loop"] == 2
        for index, duration in enumerate([100, 200]):
            clean.seek(index)
            clean.load()
            source.seek(index)
            assert clean.info["duration"] == duration
            assert clean.convert("RGB").tobytes() == source.convert("RGB").tobytes()


def test_image_rejects_excess_input_size(image_with_metadata):
    raw = image_with_metadata("PNG")
    with pytest.raises(ChatImageTooLarge):
        prepare_chat_image(raw, max_bytes=len(raw) - 1)


@pytest.mark.parametrize("image_format", ["PNG", "GIF", "WEBP"])
def test_transparent_pixels_survive_cleaning(image_format):
    image = Image.new("RGBA", (3, 2), (0, 0, 0, 0))
    image.putpixel((1, 0), (255, 0, 0, 255))
    raw = BytesIO()
    image.save(raw, image_format)
    result = prepare_chat_image(raw.getvalue(), max_bytes=10000)
    with Image.open(BytesIO(base64.b64decode(result["data"]))) as cleaned:
        alpha = cleaned.convert("RGBA").getchannel("A")
        assert alpha.getpixel((0, 0)) == 0
        assert alpha.getpixel((1, 0)) == 255
