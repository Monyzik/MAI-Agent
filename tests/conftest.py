import os
import sys
from io import BytesIO
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite:///./test.db"
os.environ["APP_ENV"] = "test"

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))

import pytest
from app.db import Base, engine
from app.main import app
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

IMAGE_MARKER = b"SYNTHETIC_PRIVATE_IMAGE_METADATA"


@pytest.fixture
def image_with_metadata():
    def make(image_format):
        image = Image.new("RGB", (3, 2), "red")
        image.putpixel((0, 0), (0, 0, 255))
        metadata = {}
        if image_format == "PNG":
            metadata["pnginfo"] = PngImagePlugin.PngInfo()
            metadata["pnginfo"].add_text("Comment", IMAGE_MARKER.decode())
            metadata["pnginfo"].add_itxt("XML:com.adobe.xmp", IMAGE_MARKER.decode())
        elif image_format == "GIF":
            metadata["comment"] = IMAGE_MARKER
        else:
            exif = image.getexif()
            exif[270] = IMAGE_MARKER.decode()
            exif[274] = 6
            metadata["exif"] = exif
            metadata["xmp"] = b"<xmp>" + IMAGE_MARKER + b"</xmp>"
        output = BytesIO()
        image.save(output, image_format, **metadata)
        raw = output.getvalue()
        assert IMAGE_MARKER in raw
        if image_format == "JPEG":
            # Photoshop APP13 with an IPTC caption dataset.
            dataset = b"\x1c\x02\x78" + len(IMAGE_MARKER).to_bytes(2, "big") + IMAGE_MARKER
            resource = b"Photoshop 3.0\0" + b"8BIM\x04\x04\0\0"
            resource += len(dataset).to_bytes(4, "big") + dataset + bytes(len(dataset) % 2)
            raw = raw[:2] + b"\xff\xed" + (len(resource) + 2).to_bytes(2, "big") + resource + raw[2:]
        return raw

    return make


@pytest.fixture(autouse=True)
def reset_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
