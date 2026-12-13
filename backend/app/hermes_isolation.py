"""Keep ACP on stdio and connect isolated Hermes to two fixed HTTP routes."""

import asyncio
import os
import sys
from contextlib import suppress
from pathlib import Path

ACP_SOCKET = "/run/mai-acp/agent.sock"
GATEWAY_SOCKET = "/run/mai-egress/gateway.sock"


async def copy_stream(source: asyncio.StreamReader, destination: asyncio.StreamWriter) -> None:
    while data := await source.read(65536):
        destination.write(data)
        await destination.drain()


async def bridge(reader, writer, peer_reader, peer_writer) -> None:
    tasks = (
        asyncio.create_task(copy_stream(reader, peer_writer)),
        asyncio.create_task(copy_stream(peer_reader, writer)),
    )
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def serve_acp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            str(Path(__file__).with_name("safe_acp.py")),
            cwd="/workspace",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await bridge(reader, writer, process.stdout, process.stdin)
    finally:
        writer.close()
        if process is not None and process.returncode is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()


async def forward_connection(reader, writer, open_peer) -> None:
    try:
        peer_reader, peer_writer = await open_peer()
        try:
            await bridge(reader, writer, peer_reader, peer_writer)
        finally:
            peer_writer.close()
    except OSError:
        pass
    finally:
        writer.close()


async def forward_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await forward_connection(reader, writer, lambda: asyncio.open_unix_connection(GATEWAY_SOCKET))


async def forward_backend_mcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    await forward_connection(reader, writer, lambda: asyncio.open_connection("127.0.0.1", 8000))


async def main() -> None:
    path = Path(ACP_SOCKET)
    path.unlink(missing_ok=True)
    loopback = await asyncio.start_server(forward_http, "127.0.0.1", 8080)
    async with loopback:
        server = await asyncio.start_unix_server(serve_acp, path)
        os.chmod(path, 0o660)
        async with server:
            await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
