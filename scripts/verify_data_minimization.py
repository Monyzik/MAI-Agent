"""Run synthetic Backend checks at component and local integration boundaries."""

import argparse
import ast
import asyncio
import base64
import binascii
import io
import json
import logging
import os
import struct
import subprocess
import sys
import tempfile
import zlib
from contextlib import chdir
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
MARK = b"SYNTHETIC_METADATA"
CAPTION = "Synthetic caption"
URL = "https://priem.mai.ru/base/score/"


def committed_nodes(ref, path):
    source = subprocess.check_output(
        ["git", "show", f"{ref}:backend/app/{path}"], cwd=ROOT
    )
    return ast.parse(source.decode("utf-8"))


def load(nodes, names, scope):
    selected = []
    for node in nodes:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in names
        ):
            node.decorator_list = []
            selected.append(node)
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in names
            for target in node.targets
        ):
            selected.append(node)
    exec(  # noqa: S102
        compile(
            ast.Module(body=selected, type_ignores=[]), "<committed source>", "exec"
        ),
        scope,
    )
    return scope


def fixtures():
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    png = b"\x89PNG\r\n\x1a\n" + b"".join(
        [
            chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)),
            chunk(b"tEXt", b"Comment\0" + MARK),
            chunk(b"IDAT", zlib.compress(b"\0\0")),
            chunk(b"IEND", b""),
        ]
    )

    def segment(marker, data):
        return bytes([255, marker]) + struct.pack(">H", len(data) + 2) + data

    # A one-pixel grayscale JPEG with EXIF ImageDescription (TIFF tag 270).
    description = MARK + b"\0"
    tiff = b"II" + struct.pack("<HIHHHIII", 42, 8, 1, 270, 2, len(description), 26, 0)
    tables = b"\x01" + bytes(15) + b"\0"
    jpeg = (
        b"\xff\xd8"
        + b"".join(
            [
                segment(225, b"Exif\0\0" + tiff + description),
                segment(219, b"\0" + bytes([1]) * 64),
                segment(192, bytes.fromhex("080001000101011100")),
                segment(196, b"\0" + tables + b"\x10" + tables),
                segment(218, bytes.fromhex("010100003f00")),
            ]
        )
        + b"\x3f\xff\xd9"
    )
    return {
        "png": png,
        "jpeg": jpeg,
        "gif": base64.b64decode(
            "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
        ),
        "webp": base64.b64decode("UklGRhoAAABXRUJQVlA4TA4AAAAvAAAAAAcQEf0PRET/Aw=="),
        "bad": b"not an image",
    }


class HTTPError(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code


async def probe_transport(ref):
    receiver = AsyncMock(return_value=(URL, "synthetic-session"))
    db = MagicMock()
    session = SimpleNamespace(id="synthetic-web", hermes_session_id="synthetic-session")
    scope = dict(
        globals(),
        binascii=binascii,
        datetime=datetime,
        UTC=UTC,
        Any=Any,
        UUID=str,
        Session=object,
        MessageCreate=object,
        Depends=lambda _: None,
        get_db=None,
        HTTPException=HTTPError,
        _session_or_404=lambda *_: session,
        get_settings=lambda: SimpleNamespace(max_image_size_bytes=10000),
        hermes_manager=SimpleNamespace(prompt=receiver),
        logger=logging.getLogger(__name__),
    )
    acp = committed_nodes(ref, "hermes_client.py")
    load(acp.body, {"IMAGE_INLINE_INSTRUCTION", "with_image_instruction"}, scope)
    web = load(
        committed_nodes(ref, "routers/chat.py").body,
        {"send_message", "_IMAGE_MIME_TYPES"},
        scope,
    )["send_message"]
    telegram = committed_nodes(ref, "telegram_service.py")
    telegram_class = next(
        node for node in telegram.body if isinstance(node, ast.ClassDef)
    )
    load(telegram.body, {"IMAGE_MIME_BY_SUFFIX"}, scope)

    downloaded = []
    calls = []

    class FakeHTTP:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url):
            downloaded.append(raw)
            return SimpleNamespace(content=raw, raise_for_status=lambda: None)

        async def post(self, url, json):
            method = url.rsplit("/", 1)[-1]
            calls.append((method, json))
            result = (
                {"file_path": f"fixture.{extension}"} if method == "getFile" else {}
            )
            return SimpleNamespace(
                json=lambda: {"ok": True, "result": result},
                raise_for_status=lambda: None,
            )

    scope.update(
        httpx=SimpleNamespace(AsyncClient=FakeHTTP), _telegram_ssl_context=lambda: None
    )
    methods = {
        "_download_file",
        "_handle_photo",
        "_answer_user_message",
        "_post",
        "_send",
    }
    load(telegram_class.body, methods, scope)
    service = type("TelegramHarness", (), {name: scope[name] for name in methods})()
    service._ensure_session = AsyncMock(
        return_value=("synthetic-tg", "synthetic-session")
    )

    for kind, raw in fixtures().items():
        extension = "png" if kind == "bad" else kind
        mime = f"image/{extension}"
        payload = SimpleNamespace(
            content=CAPTION,
            image=SimpleNamespace(
                data=base64.b64encode(raw).decode("ascii"), mime_type=mime
            ),
        )
        result = await web(session.id, payload, db)
        assert result == {"role": "assistant", "content": URL}
        assert CAPTION in receiver.call_args.args[2]
        web_bytes = base64.b64decode(
            receiver.call_args.kwargs["content_blocks"]["data"]
        )
        assert receiver.call_args.kwargs["content_blocks"]["mime_type"] == mime

        await service._handle_photo(
            "synthetic", "123", [{"file_id": "synthetic"}], CAPTION
        )
        assert CAPTION in receiver.call_args.args[2]
        tg_block = receiver.call_args.kwargs["content_blocks"]
        assert tg_block["mime_type"] == mime
        tg_bytes = base64.b64decode(tg_block["data"])
        assert raw == web_bytes == downloaded[-1] == tg_bytes
        assert calls[-2] == ("getFile", {"file_id": "synthetic"})
        assert calls[-1] == ("sendMessage", {"chat_id": "123", "text": URL})
        print(
            kind,
            "identical_bytes=True",
            "metadata_marker=",
            MARK in tg_bytes,
            "web_fields=content,role",
            "telegram_fields=chat_id,text",
            "caption=True",
        )

    payload.image.data = "!"
    before = receiver.await_count
    try:
        await web(session.id, payload, db)
    except HTTPError as error:
        assert error.status_code == 422
    else:
        raise AssertionError("Expected invalid Base64 error")
    assert receiver.await_count == before
    print("invalid_base64: status=422, forwarded=False")


def probe_registry(ref):
    birthday = date(2000, 1, 1)
    candidate = SimpleNamespace(
        candidate_id="SYN-TEST-1", full_name="Synthetic One", date_of_birth=birthday
    )
    duplicate = SimpleNamespace(**vars(candidate) | {"candidate_id": "SYN-TEST-2"})
    result = SimpleNamespace(subject="synthetic", year=2026, score=90)
    db = MagicMock()
    db.__enter__.return_value = db
    db.scalar.return_value = 2
    db.get.return_value = candidate
    model = MagicMock()
    scope = {
        "date": date,
        "FisSessionLocal": lambda: db,
        "select": MagicMock(),
        "func": MagicMock(),
        "SyntheticEgeCandidate": model,
        "SyntheticEgeResult": model,
        "jsonable_encoder": lambda data: json.loads(
            json.dumps(data, default=date.isoformat)
        ),
    }
    names = {
        "normalize_full_name",
        "alternate_full_name_order",
        "search_synthetic_candidates",
        "search_synthetic_ege_results",
        "list_synthetic_ege_candidates",
        "get_synthetic_ege_results",
    }
    load(committed_nodes(ref, "mcp_tools.py").body, names, scope)
    search = scope["search_synthetic_ege_results"]
    identity = {"candidate_id", "full_name", "date_of_birth"}
    scores = {"subject", "year", "score"}
    for count, rows in enumerate([[], [candidate], [candidate, duplicate]]):
        db.scalars.side_effect = [rows] + [[result]] * count
        payload = search(candidate.full_name, birthday)
        assert set(payload) == {"match_count", "ambiguous", "matches"}
        assert payload["match_count"] == len(payload["matches"]) == count
        assert payload["ambiguous"] == (count > 1)
        for match in payload["matches"]:
            assert set(match) == identity | {"results"}
            assert set(match["results"][0]) == scores
        print(
            "search",
            count,
            sorted(payload),
            "identity_fields=",
            bool(payload["matches"]),
        )
    db.scalars.side_effect = [[candidate]]
    payload = scope["list_synthetic_ege_candidates"](limit=1, offset=0)
    assert set(payload) == {"total", "limit", "offset", "candidates"}
    assert set(payload["candidates"][0]) == identity
    print("list", sorted(payload), sorted(payload["candidates"][0]))
    db.scalars.side_effect = [[result]]
    payload = scope["get_synthetic_ege_results"](candidate.candidate_id)
    assert set(payload) == identity | {"results"}
    assert set(payload["results"][0]) == scores
    print("by_id", sorted(payload), sorted(payload["results"][0]))


def run_backend_tests():
    # The existing conftest writes its SQLite file relative to the current directory.
    with tempfile.TemporaryDirectory(dir=Path(sys.prefix)) as directory:
        return subprocess.call(
            [
                sys.executable,
                "-B",
                "-m",
                "pytest",
                str(ROOT / "tests"),
                "-q",
                "-p",
                "no:cacheprovider",
                "--basetemp",
                str(Path(directory) / "pytest"),
            ],
            cwd=directory,
        )


def check_image_decoding():
    from PIL import Image, UnidentifiedImageError

    for kind, raw in fixtures().items():
        try:
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
                assert image.size == (1, 1)
                assert image.format == kind.upper()
                if kind == "png":
                    assert MARK.decode() in image.info["Comment"]
                if kind == "jpeg":
                    assert MARK.decode() in image.getexif()[270]
        except UnidentifiedImageError:
            assert kind == "bad"
        else:
            assert kind != "bad"
        print(f"fixture {kind}: decoded={kind != 'bad'}")


async def probe_local_mcp():
    from fastmcp import Client

    sys.path.insert(0, str(ROOT / "backend"))
    with (
        tempfile.TemporaryDirectory(dir=Path(sys.prefix)) as directory,
        chdir(directory),
        patch.dict(os.environ, DATABASE_URL="sqlite:///registry.db", APP_ENV="test"),
    ):
        from app.db import Base, FisSessionLocal, fis_engine
        from app.mcp_tools import mcp
        from app.models import SyntheticEgeCandidate, SyntheticEgeResult

        Base.metadata.create_all(fis_engine)
        try:
            with FisSessionLocal() as db:
                for index, name in enumerate(
                    ["Synthetic One", "Synthetic Two", "Synthetic Two"], 1
                ):
                    candidate_id = f"SYN-TEST-{index}"
                    db.add(
                        SyntheticEgeCandidate(
                            candidate_id=candidate_id,
                            full_name=name,
                            date_of_birth=date(2000, 1, 1),
                        )
                    )
                    db.add(
                        SyntheticEgeResult(
                            candidate_id=candidate_id,
                            subject="Mathematics",
                            year=2026,
                            score=90,
                        )
                    )
                db.commit()
            scores = {"subject", "year", "score"}
            async with Client(mcp) as client:
                for count, name in enumerate(
                    ["Synthetic Missing", "Synthetic One", "Synthetic Two"]
                ):
                    result = await client.call_tool(
                        "search_synthetic_ege_results",
                        {
                            "full_name": name,
                            "date_of_birth": "2000-01-01",
                        },
                    )
                    data = result.data
                    if count == 1:
                        assert set(data) == {"results"}
                        assert data["results"] and set(data["results"][0]) == scores
                    else:
                        assert data == {"match_count": count, "ambiguous": count > 1}
                    print(f"MCP search: count={count}, fields={sorted(data)}")
                result = await client.call_tool(
                    "list_synthetic_ege_candidates", {"limit": 1, "offset": 1}
                )
                assert result.data["total"] == 3
                assert result.data["limit"] == result.data["offset"] == 1
                assert len(result.data["candidates"]) == 1
                assert set(result.data["candidates"][0]) == {"candidate_id"}
                assert result.data["candidates"][0]["candidate_id"] == "SYN-TEST-2"
                result = await client.call_tool(
                    "get_synthetic_ege_results", {"candidate_id": "SYN-TEST-1"}
                )
                assert set(result.data) == {"results"}
                assert set(result.data["results"][0]) == scores
                print("MCP list and read by ID: passed")
        finally:
            fis_engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("refs", nargs="*")
    parser.add_argument(
        "--decode-images",
        action="store_true",
        help="Validate fixture pixels with Pillow",
    )
    parser.add_argument(
        "--backend-tests", action="store_true", help="Run repository pytest in a venv"
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="Probe FastMCP with a synthetic SQLite registry",
    )
    args = parser.parse_args()
    if (args.backend_tests or args.mcp) and sys.prefix == sys.base_prefix:
        parser.error(
            "--backend-tests and --mcp require the project's isolated virtual environment"
        )
    if not (args.refs or args.decode_images or args.backend_tests or args.mcp):
        parser.error("provide a commit SHA or a check to run")
    if args.decode_images:
        check_image_decoding()
    for ref in args.refs:
        print(f"component checks: {ref}", flush=True)
        probe_registry(ref)
        asyncio.run(probe_transport(ref))
    if args.mcp:
        print("local MCP integration with SQLite", flush=True)
        asyncio.run(probe_local_mcp())
    if args.backend_tests:
        print("repository backend tests with mocked boundaries", flush=True)
        sys.exit(run_backend_tests())
