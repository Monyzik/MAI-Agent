import json, subprocess, time, urllib.request

BASE = "http://localhost:8000"

def req(method, path, data=None):
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(BASE + path, data=body, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")

out = {}
st, a = req("POST", "/chat/sessions", {})
out["create_web_A"] = (st, a.get("id"))
sid_a = a["id"]

st, b = req("POST", "/chat/sessions", {"source": "telegram", "external_id": "999000111"})
out["create_telegram_spoof"] = (st, b.get("id"), b.get("source"))

st, dumped = req("GET", f"/chat/sessions/{sid_a}")
out["get_A_without_auth"] = st

st, _ = req("DELETE", f"/chat/sessions/{sid_a}")
out["delete_A"] = st
st, _ = req("GET", f"/chat/sessions/{sid_a}/messages")
out["messages_after_delete"] = st

print(json.dumps(out, ensure_ascii=False, indent=2))
open("/tmp/protocol.json","w").write(json.dumps(out, ensure_ascii=False, indent=2))
