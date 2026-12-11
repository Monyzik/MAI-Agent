"""Run inside the isolated Backend to audit Client(mcp) with real PostgreSQL."""

import asyncio
import contextlib
import io
import json
import logging

MARKER = "MAI_LIVE_SQL_FIELD"


async def probe(capture, rows):
    from app.mcp_tools import mcp
    from fastmcp import Client

    async with Client(mcp) as client:
        for case, statement, error in (
            ("sql_success", f"SELECT 42 AS n /* {MARKER} */", False),
            ("sql_refused", f"SELECT 1; SELECT '{MARKER}'", True),
            ("sql_database_error", f"SELECT * FROM missing_{MARKER}", True),
        ):
            offset = capture.tell()
            result = await client.call_tool(
                "sql_query", {"sql": statement}, raise_on_error=False
            )
            logs = capture.getvalue()[offset:]
            rows.append({
                "case": case,
                "expected_result": result.is_error == error,
                "client_response": bool(result.content),
                "client_disclosure": MARKER in str(result.content),
                "log_event": "event=mcp_tool_call" in logs,
                "log_disclosure": MARKER in logs,
                "reason_codes": [code for code in ("database_error", "multiple_statements")
                                 if "reason_code=" + code in logs],
            })


def main():
    capture = io.StringIO()
    rows = []
    logging.basicConfig(stream=capture, level=logging.INFO, force=True)
    with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
        try:
            asyncio.run(probe(capture, rows))
        except Exception:
            failed = True
        else:
            failed = False
    if failed:
        raise SystemExit("Live FastMCP audit failed")
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
