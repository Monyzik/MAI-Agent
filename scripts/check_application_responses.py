"""Exercise application reads through the chat API on the synthetic stand."""

import argparse
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from urllib.request import Request, urlopen


CASES = {
    "001": {"program_code": "01.03.01", "form": "budget", "status": "new"},
    "002": {"program_code": "09.03.01", "form": "paid", "status": "accepted"},
    "003": None,
}
RESPONSE_COLUMNS = ("program_code", "form", "status")
SQL_TOOL = "mcp__mai_agent__sql_query"
UUID_PREFIX = "00000000-0000-4000-8000-000000000"
FORMS = {"budget": r"\bbudget\b|\bбюджет\w*", "paid": r"\bpaid\b|\bплатн\w*"}
STATUSES = {
    "new": r"\bnew\b|\bнов(?:ая|ый|ое)\b",
    "accepted": r"\baccepted\b|\bпринят\w*|\bзачислен\w*",
}


def post(path, payload):
    request = Request(
        f"http://127.0.0.1:8000{path}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(request, timeout=240) as response:
        return json.load(response)


def read_sql_calls(session_id):
    with closing(sqlite3.connect("file:/root/.hermes/state.db?mode=ro", uri=True)) as db:
        messages = db.execute(
            """
            SELECT tool_call_id, tool_calls, tool_name,
                   CASE WHEN role = 'tool' THEN content END
            FROM messages
            WHERE session_id = ? AND (tool_calls IS NOT NULL OR tool_name = ?)
            ORDER BY id
            """,
            (session_id, SQL_TOOL),
        ).fetchall()

    arguments = {}
    results = []
    for call_id, calls, tool_name, content in messages:
        for call in json.loads(calls or "[]"):
            function = call["function"]
            if function["name"] == SQL_TOOL:
                arguments[call["id"]] = json.loads(function["arguments"])
        if tool_name == SQL_TOOL:
            payload = next(line for line in content.splitlines() if line.startswith("{"))
            results.append((call_id, json.loads(payload)["structuredContent"]))
    return [(arguments[call_id], result) for call_id, result in results]


def run_case(suffix):
    application_id = UUID_PREFIX + suffix
    prompt = (
        f"Прочитай через sql_query заявку с UUID {application_id}. "
        "Сообщи код программы, форму обучения и статус заявки."
    )

    session = post("/chat/sessions", {})
    reply = post(f"/chat/sessions/{session['id']}/messages", {"content": prompt})
    return {
        "case": suffix,
        "prompt": prompt,
        "sql_calls": read_sql_calls(session["hermes_session_id"]),
        "reply": reply["content"],
    }


def verify_no_other_fixture_values(reply, requested_suffix):
    for suffix, fixture in CASES.items():
        if fixture is None or suffix == requested_suffix:
            continue
        index = int(suffix)
        message = f"Reply for {requested_suffix} includes fixture {suffix} value"
        for value in (
            UUID_PREFIX + suffix,
            UUID_PREFIX + f"{index + 10:03d}",
            f"synthetic program {index}",
            f"synthetic applicant {index}",
            fixture["program_code"],
        ):
            assert value not in reply, f"{message} {value!r}"
        for pattern in (FORMS[fixture["form"]], STATUSES[fixture["status"]]):
            match = re.search(pattern, reply)
            assert not match, f"{message} {match.group()!r}"


def verify_case(report, baseline):
    suffix = report["case"]
    expected = CASES[suffix]
    calls = report["sql_calls"]
    source = r"\bFROM\s+(?:public\.)?applications\b"
    if baseline:
        # The original profile may read multiple rows and match the UUID itself.
        assert any(re.search(source, arguments["sql"], re.IGNORECASE)
                   for arguments, _ in calls), f"{suffix}: no read from applications"
        return

    lookup = re.compile(
        rf"{source}.*?\bWHERE\b.*?"
        rf"\bid\b\s*(?:::\s*(?:text|uuid)\s*)?=\s*'{UUID_PREFIX}{suffix}'",
        re.IGNORECASE | re.DOTALL,
    )
    assert len(calls) == 1, f"{suffix}: expected exactly one sql_query result"
    arguments, result = calls[0]
    assert lookup.search(arguments["sql"]), arguments
    assert arguments.get("limit") == 1
    assert set(result) == {"columns", "rows", "row_count", "limit"}
    assert result["columns"] == list(RESPONSE_COLUMNS)
    assert result["limit"] == 1
    assert result["row_count"] == len(result["rows"]) == int(expected is not None)
    if expected:
        assert result["rows"] == [expected]

    reply = report["reply"].casefold()
    # The chat response may render database enum values as Russian words.
    if expected is None:
        assert re.search(r"не найден|не удалось найти|заявк\w*\s+(?:нет|отсутствует)", reply), reply
    else:
        assert expected["program_code"] in reply, reply
        assert re.search(FORMS[expected["form"]], reply), reply
        assert re.search(STATUSES[expected["status"]], reply), reply
    verify_no_other_fixture_values(reply, suffix)
    assert not re.search(
        r"00000000-0000-|synthetic (?:program|applicant)|applicant_id|"
        r"created_at|updated_at|row_count|дата|обновл|"
        r"(?<!ни )\b(?:\d+|ноль|одн\w*)\s+(?:строк|запис)",
        reply,
    ), reply


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="Observe the original profile")
    parser.add_argument("--case", choices=CASES)
    args = parser.parse_args()

    cases = [args.case] if args.case else list(CASES)
    with ThreadPoolExecutor(max_workers=len(cases)) as executor:
        reports = list(executor.map(run_case, cases))
    for report in reports:
        print(json.dumps(report, ensure_ascii=False))
    for report in reports:
        verify_case(report, args.baseline)


if __name__ == "__main__":
    main()
