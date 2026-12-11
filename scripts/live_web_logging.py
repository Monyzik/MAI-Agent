"""Probe Web responses and compare their diagnostic windows on an audit stack."""

import argparse
import datetime
import http.client
import json
import uuid
from urllib.parse import urlsplit

from collect_live_logging import MARKERS, config_secrets, log_out, run, summarize


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Loopback URL of the audit frontend")
    parser.add_argument("--failure", choices=("model", "proxy"))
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

    markers = {**MARKERS, **config_secrets(compose)}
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
    markers["query"] = "MAI_LIVE_QUERY_FIELD"
    path = "/chat/sessions/" + session + "/messages?q=" + markers["query"]
    prompt = {"content": "Ответь ровно OK. Синтетическая метка: " + MARKERS["web_field"]}
    cases = {
        None: [
            ("web_success", "POST", 200, prompt),
            ("web_invalid", "POST", 422, {"content": {"field": MARKERS["web_field"]}}),
            ("web_refused", "POST", 422,
             {"content": MARKERS["web_field"], "image": {"data": "YQ==", "mime_type": "application/octet-stream"}}),
        ],
        "model": [("model_unavailable", "POST", 503, prompt)],
        "proxy": [("upstream_unavailable", "GET", 502, None)],
    }
    for case, method, expected, payload in cases[args.failure]:
        since = utc_now()
        status, body = request(method, path, payload)
        record = summarize("web_reply", body, True, markers)
        record.update(case=case, status=status, expected_status=status == expected)
        if case == "web_success" and status == 200:
            record["expected_content"] = json.loads(body).get("content", "").strip() == "OK"
        print(json.dumps(record))
        for service in ("backend", "frontend", "postgres"):
            result = run(compose, "logs", "--no-log-prefix", "--since", since, service)
            record = summarize(service, log_out(result) if not result.returncode else "",
                               result.returncode == 0, markers)
            record.update(case=case)
            print(json.dumps(record))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f"Web audit failed: {type(exc).__name__}") from None
