"""Repeat a synthetic summary and inspect the corresponding Hermes tool calls."""

import argparse
import asyncio
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


SUBJECT = "task11-summary-test"
CASES = {"group": 2025, "single": 2024}
GROUP_SUMMARY = {"result_count": 2, "average_score": 80}
TOOL_SOURCES = {
    "sql_query": "mai_agent",
    "search_synthetic_ege_results": "mai_fis_gia",
    "list_synthetic_ege_candidates": "mai_fis_gia",
    "get_synthetic_ege_results": "mai_fis_gia",
    "read_mai_admissions_page": "priem.mai.ru",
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
    payload = result.structured_content
    if not payload or payload["columns"] != list(GROUP_SUMMARY) or payload["rows"] != [GROUP_SUMMARY]:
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


def sql_result(content):
    text = content or ""
    start = re.search(r"^[ \t]*\{", text, re.MULTILINE)
    if start is None:
        return {}
    try:
        payload, _ = json.JSONDecoder().raw_decode(text, start.end() - 1)
    except json.JSONDecodeError:
        return {}
    if isinstance(payload, dict) and not payload.get("isError"):
        result = payload.get("structuredContent", payload)
        if isinstance(result, dict):
            return result
    return {}


def matches_group_summary(result):
    columns = result.get("columns")
    rows = result.get("rows")
    if not isinstance(columns, list) or not all(isinstance(column, str) for column in columns):
        return False
    if len(columns) != 2 or not isinstance(rows, list) or len(rows) != 1:
        return False
    row, = rows
    if not isinstance(row, dict) or set(row) != set(columns):
        return False
    values = [row[column] for column in columns]
    # The prompt asks for the count first. Hermes can choose the column aliases.
    return values == list(GROUP_SUMMARY.values())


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
        if tool_name.removeprefix("mcp__mai_agent__") == "sql_query":
            result = sql_result(content)
            call["columns"] = result.get("columns")
            call["group_summary_matches"] = matches_group_summary(result)

    sources = set()
    unclassified_tools = set()
    for call in calls.values():
        name = call["name"]
        source = TOOL_SOURCES.get(name.removeprefix("mcp__mai_agent__"))
        call["source"] = source
        if source is None:
            unclassified_tools.add(name)
        elif call["result_seen"]:
            sources.add(source)
    return {
        "sources": sorted(sources),
        "unclassified_tools": sorted(unclassified_tools),
        "tool_calls": list(calls.values()),
    }


def require_group_summary(trace):
    calls = trace["tool_calls"]
    if len(calls) != 1 or trace["sources"] != ["mai_agent"] or not calls[0].get("group_summary_matches"):
        raise SystemExit("Expected one completed SQL call returning the synthetic group summary")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("mcp")
    chat = modes.add_parser("chat")
    chat.add_argument("case", choices=CASES)
    chat.add_argument("--base-url", default="http://127.0.0.1:8000")
    trace = modes.add_parser("trace")
    trace.add_argument("session")
    trace.add_argument("--require-group-summary", action="store_true")
    trace.add_argument("--state", type=Path, default=Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes") / "state.db")
    options = parser.parse_args()

    if options.mode == "mcp":
        result = asyncio.run(check_mcp())
    elif options.mode == "chat":
        result = check_chat(options.base_url, options.case)
    else:
        result = summarize_trace(options.state, options.session)
    print(json.dumps(result, ensure_ascii=False))
    if options.mode == "trace" and options.require_group_summary:
        require_group_summary(result)


if __name__ == "__main__":
    main()
