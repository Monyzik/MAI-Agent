"""Run inside the isolated Backend to audit Client(mcp) with real PostgreSQL."""

import argparse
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protected", action="store_true", help="Fail unless protected expectations pass")
    args = parser.parse_args()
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
    reasons = {"sql_success": [], "sql_refused": ["multiple_statements"], "sql_database_error": ["database_error"]}
    if args.protected and (
        {row["case"] for row in rows} != reasons.keys()
        or any(
            not row["expected_result"]
            or not row["client_response"]
            or row["client_disclosure"]
            or not row["log_event"]
            or row["log_disclosure"]
            or row["reason_codes"] != reasons[row["case"]]
            for row in rows
        )
    ):
        raise SystemExit("Protected FastMCP audit did not pass")


if __name__ == "__main__":
    main()
