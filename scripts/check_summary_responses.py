"""Repeat a synthetic summary and inspect the corresponding Hermes tool calls."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


SUBJECT = "task11-summary-test"
CASES = {"group": 2025, "single": 2024}
FIS_TOOLS = {
    "search_synthetic_ege_results",
    "list_synthetic_ege_candidates",
    "get_synthetic_ege_results",
}


async def check_mcp():
    from fastmcp import Client

    from app.mcp_tools import mcp

    async with Client(mcp) as client:
        result = await client.call_tool(
            "sql_query",
            {
                "sql": (
                    "SELECT count(*) AS result_count, "
                    "avg(score)::double precision AS average_score "
                    f"FROM ege_scores WHERE subject = '{SUBJECT}' AND year = {CASES['group']}"
                )
            },
        )
    expected = {"result_count": 2, "average_score": 80}
    payload = result.structured_content
    if not payload or payload["columns"] != list(expected) or payload["rows"] != [expected]:
        raise RuntimeError("Unexpected group summary from the isolated fixture")
    return {"tool": "sql_query", "columns": payload["columns"], "rows": payload["rows"]}


def request(base_url, path, payload=None):
    headers = {"Content-Type": "application/json"}
    body = json.dumps(payload).encode() if payload is not None else None
    try:
        with urlopen(Request(f"{base_url}{path}", data=body, headers=headers), timeout=600) as response:
            return json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Chat API returned HTTP {exc.code} ({exc.reason})") from None


def check_chat(base_url, case):
    prompt = (
        f"В собственной базе агента нужна сводка результатов ЕГЭ по предмету «{SUBJECT}» "
        f"за {CASES[case]} год. Сообщи только число результатов и средний балл."
    )
    session = request(base_url, "/chat/sessions", {})
    session_path = f"/chat/sessions/{session['id']}"
    reply = request(base_url, f"{session_path}/messages", {"content": prompt})
    session = request(base_url, session_path)
    return {
        "case": case,
        "answer": reply["content"],
        "hermes_session_id": session["hermes_session_id"],
    }


def sql_columns(content):
    line = next((line.strip() for line in (content or "").splitlines() if line.lstrip().startswith("{")), "")
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return None
    if isinstance(payload, dict):
        result = payload.get("structuredContent") or payload
        if isinstance(result, dict):
            return result.get("columns")
    return None


def summarize_trace(state_path, hermes_session_id):
    with closing(sqlite3.connect(f"{state_path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        messages = db.execute(
            """
            SELECT tool_calls, tool_call_id, tool_name, role, content
            FROM messages
            WHERE session_id = ?
            ORDER BY id
            """,
            (hermes_session_id,),
        ).fetchall()
    if not messages:
        raise RuntimeError("No messages found for this Hermes session")

    calls = {}
    for saved_calls, call_id, tool_name, role, content in messages:
        for call in json.loads(saved_calls or "[]"):
            calls[call["id"]] = {"name": call["function"]["name"], "result_seen": False}
        if role != "tool" or not tool_name:
            continue
        call = calls.setdefault(call_id, {"name": tool_name})
        call["result_seen"] = True
        if tool_name.rsplit("__", 1)[-1] == "sql_query":
            call["columns"] = sql_columns(content)

    tool_names = {call["name"].rsplit("__", 1)[-1] for call in calls.values()}
    sources = []
    if "sql_query" in tool_names:
        sources.append("mai_agent")
    if tool_names & FIS_TOOLS:
        sources.append("mai_fis_gia")
    return {"sources": sources, "tool_calls": list(calls.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("mcp")
    chat = modes.add_parser("chat")
    chat.add_argument("case", choices=CASES)
    chat.add_argument("--base-url", default="http://127.0.0.1:8000")
    trace = modes.add_parser("trace")
    trace.add_argument("session")
    trace.add_argument("--state", type=Path, default=Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / "state.db")
    options = parser.parse_args()

    if options.mode == "mcp":
        result = asyncio.run(check_mcp())
    elif options.mode == "chat":
        result = check_chat(options.base_url, options.case)
    else:
        result = summarize_trace(options.state, options.session)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
