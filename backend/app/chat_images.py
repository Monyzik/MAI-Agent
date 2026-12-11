"""Validate and re-encode chat images before they reach Hermes."""

import base64
from io import BytesIO

from PIL import Image, ImageOps

IMAGE_FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "WEBP": "image/webp"}
MAX_DECODED_PIXELS = 40_000_000


class InvalidChatImage(ValueError):
    pass


class ChatImageTooLarge(InvalidChatImage):
    pass


def prepare_chat_image(
    raw: bytes, max_bytes: int, declared_mime: str | None = None
) -> dict[str, str]:
    if len(raw) > max_bytes:
        raise ChatImageTooLarge
    try:
        with Image.open(BytesIO(raw), formats=list(IMAGE_FORMATS)) as image:
            image_format = image.format
            if declared_mime is not None and declared_mime.lower() != IMAGE_FORMATS[image_format]:
                raise InvalidChatImage
            if image.width * image.height > MAX_DECODED_PIXELS:
                raise ChatImageTooLarge
            image.verify()
        with Image.open(BytesIO(raw), formats=[image_format]) as image:
            frame_count = getattr(image, "n_frames", 1)
            if image.width * image.height * frame_count > MAX_DECODED_PIXELS:
                raise ChatImageTooLarge
            frames = []
            durations = []
            loop = image.info.get("loop")
            default_image = bool(image.info.get("default_image"))
            transparency = None
            for index in range(frame_count):
                image.seek(index)
                frame = ImageOps.exif_transpose(image)
                if image_format == "JPEG":
                    frame = frame.convert("RGB")
                elif frame_count > 1 or (
                    "transparency" in frame.info and frame.mode not in {"I", "I;16"}
                ):
                    frame = frame.convert("RGBA")
                if image_format == "PNG" and frame.mode in {"I", "I;16"}:
                    transparency = frame.info.get("transparency")
                frame.info.clear()
                if hasattr(frame, "encoderinfo"):
                    frame.encoderinfo = {}
                frames.append(frame)
                if not (default_image and index == 0):
                    durations.append(int(image.info.get("duration") or 0))
            options = {}
            if transparency is not None:
                options["transparency"] = transparency
            if frame_count > 1:
                options.update(save_all=True, append_images=frames[1:], duration=durations)
                if loop is not None:
                    options["loop"] = loop
                if image_format == "GIF":
                    options["disposal"] = 2
                if default_image:
                    options["default_image"] = True
            if image_format == "WEBP":
                options["lossless"] = True
            output = BytesIO()
            frames[0].save(output, format=image_format, **options)
            if image_format == "WEBP" and output.tell() > max_bytes:
                output = BytesIO()
                options.update(lossless=False, quality=85)
                frames[0].save(output, format=image_format, **options)
    except InvalidChatImage:
        raise
    except (Image.DecompressionBombError, OSError, ValueError, SyntaxError, EOFError) as exc:
        raise InvalidChatImage from exc
    if output.tell() > max_bytes:
        raise ChatImageTooLarge
    return {
        "data": base64.b64encode(output.getvalue()).decode("ascii"),
        "mime_type": IMAGE_FORMATS[image_format],
    }
