"""Probe Web responses and compare their diagnostic windows on an audit stack."""

import argparse
import datetime
import http.client
import json
import uuid
from urllib.parse import urlsplit

from collect_live_logging import (
    MARKERS,
    compose_log_sources,
    compose_services,
    config_secrets,
    log_out,
    run,
    session_markers,
    summarize,
)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Loopback URL of the audit frontend")
    parser.add_argument("--failure", choices=("model", "proxy"))
    parser.add_argument("--protected", action="store_true", help="Fail unless protected expectations pass")
    parser.add_argument("compose", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    compose = args.compose[1:] if args.compose[:1] == ["--"] else args.compose
    url = urlsplit(args.url)
    if not compose or url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port:
        parser.error("Provide the isolated loopback URL and a Compose command after --")

    def request(method, path, body=None):
        connection = http.client.HTTPConnection(url.hostname, url.port, timeout=160)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None,
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, response.read().decode(errors="replace")
        finally:
            connection.close()

    services = compose_services(compose)
    sources = compose_log_sources(services)
    markers = {**MARKERS, **config_secrets(services)}
    if args.failure == "proxy":
        session = str(uuid.uuid4())
    else:
        status, body = request("POST", "/chat/sessions", {"source": "web"})
        if status != 201:
            raise SystemExit(f"Could not create audit session, HTTP {status}")
        metadata = json.loads(body)
        session = str(uuid.UUID(metadata["id"]))
        if metadata.get("hermes_session_id"):
            markers["hermes_session"] = metadata["hermes_session_id"]
    markers["web_session"] = session
    path = "/chat/sessions/" + session + "/messages?q=" + markers["query"]
    prompt = {"content": "Ответь ровно OK. Синтетическая метка: " + MARKERS["web_field"]}
    cases = {
        None: [
            ("web_success", "POST", (200,), prompt),
            ("web_invalid", "POST", (422,), {"content": {"field": MARKERS["web_field"]}}),
            ("web_refused", "POST", (422,),
             {"content": MARKERS["web_field"], "image": {"data": "YQ==", "mime_type": "application/octet-stream"}}),
        ],
        "model": [("model_unavailable", "POST", (503,), prompt)],
        "proxy": [("upstream_unavailable", "GET", (502, 504), None)],
    }
    failures = []
    for case, method, expected, payload in cases[args.failure]:
        since = utc_now()
        status, body = request(method, path, payload)
        case_markers = markers.copy()
        identifiers = session_markers(compose) if args.failure != "proxy" else {}
        if identifiers is not None:
            for category, values in identifiers.items():
                original = markers.get(category)
                case_markers[category] = values | {original} if original else values
        reply = summarize("web_reply", body, True, case_markers)
        reply.update(case=case, status=status, expected_status=status in expected)
        if case == "web_success":
            reply["expected_content"] = status == 200 and json.loads(body).get("content", "").strip() == "OK"
        print(json.dumps(reply))
        logs = {}
        for service in sources:
            result = run(compose, "logs", "--no-log-prefix", "--since", since, service)
            row = summarize(service, log_out(result) if not result.returncode else "",
                            result.returncode == 0, case_markers)
            row.update(case=case)
            logs[service] = row
            print(json.dumps(row))

        expected_events = [("frontend", "proxy_request")]
        if args.failure != "proxy":
            expected_events.append(("backend", "web_request"))
        if case in ("web_success", "model_unavailable"):
            expected_events.append(("backend", "acp_prompt"))
        if (
            (args.failure != "proxy" and not (identifiers and identifiers.get("web_session")))
            or not reply["expected_status"]
            or not reply.get("expected_content", True)
            or any(not row["available"] or row["disclosures"] for row in (reply, *logs.values()))
            or any(event not in logs[service]["events"] for service, event in expected_events)
        ):
            failures.append(case)
    if args.protected and failures:
        raise SystemExit("Protected Web audit failed: " + ", ".join(failures))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"Web audit failed: {type(exc).__name__}") from None
