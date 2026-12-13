"""Run #29 against a disposable Compose stack with synthetic HTTPS upstreams."""

import base64
import json
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from hermes_test_upstreams import (
    BOT_TOKEN,
    MODEL_KEY,
    TELEGRAM_IMAGE_SIZE,
    TEXT_REPLY,
    WEB_IMAGE_SIZE,
    fixture_png,
)

ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_NAMES = ("api-ai.mai.ru", "api.telegram.org", "priem.mai.ru", "test-receiver")


def issue_certificate(directory: Path) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Hermes test only")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(issuer).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in UPSTREAM_NAMES]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    (directory / "mock.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "mock-key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))


def main() -> None:
    project = f"mai29-{uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix="mai29-") as raw_dir:
        directory = Path(raw_dir)
        issue_certificate(directory)
        mock_image = f"{project}-backend"

        def bind(source: Path, target: str) -> str:
            return json.dumps(f"{source.as_posix()}:{target}:ro")

        override = directory / "compose.mock.yml"
        override.write_text(f"""services:
  postgres:
    environment:
      POSTGRES_DB: mai_backend
      POSTGRES_USER: mai_agent
      POSTGRES_PASSWORD: synthetic-postgres-password
  backend:
    ports: !reset []
    environment:
      APP_ENV: development
      DATABASE_URL: postgresql+psycopg://mai_agent:synthetic-postgres-password@postgres:5432/mai_backend
      TELEGRAM_BOT_TOKEN: "{BOT_TOKEN}"
      TELEGRAM_POLLING_TIMEOUT_SECONDS: "1"
      ACP_STARTUP_TIMEOUT_SECONDS: "60"
      ACP_PROMPT_TIMEOUT_SECONDS: "60"
      SSL_CERT_FILE: /mock/cert.pem
      MAI_PUBLIC_CA_BUNDLE: /mock/cert.pem
    volumes:
      - {bind(directory / 'mock.pem', '/mock/cert.pem')}
  hermes-egress:
    environment:
      AI_API_CA_BUNDLE: /mock/cert.pem
      LLM_API_KEY: "{MODEL_KEY}"
    volumes:
      - {bind(directory / 'mock.pem', '/mock/cert.pem')}
  frontend:
    ports: !override ["127.0.0.1::80"]
  upstreams:
    image: {mock_image}
    command: ["uvicorn", "upstreams:app", "--app-dir", "/mock", "--host", "0.0.0.0",
              "--port", "443", "--ssl-certfile", "/mock/cert.pem",
              "--ssl-keyfile", "/mock/key.pem", "--no-access-log"]
    networks:
      web:
        aliases: {json.dumps(UPSTREAM_NAMES)}
      egress:
        aliases: {json.dumps(UPSTREAM_NAMES)}
    volumes:
      - {bind(directory / 'mock.pem', '/mock/cert.pem')}
      - {bind(directory / 'mock-key.pem', '/mock/key.pem')}
      - {bind(ROOT / 'tests' / 'hermes_test_upstreams.py', '/mock/upstreams.py')}
""", encoding="utf-8")
        command = ["docker", "compose", "--env-file", ".env.example", "-p", project,
                   "-f", "docker-compose.yml", "-f", str(override)]

        def compose(*args: str, capture: bool = False) -> str:
            return subprocess.run(
                [*command, *args], cwd=ROOT, check=True, text=True, encoding="utf-8",
                stdout=subprocess.PIPE if capture else None,
            ).stdout

        def python(service: str, source: str) -> str:
            return compose("exec", "-T", service, "python", "-c", source, capture=True).strip()

        def observe() -> dict:
            return json.loads(python("backend", '''
import httpx
print(httpx.get("https://test-receiver/observations", verify="/mock/cert.pem",
                trust_env=False, timeout=5).text)
'''))

        try:
            compose("build", "backend", "hermes", "hermes-egress", "frontend")
            compose("up", "-d", "--wait", "--wait-timeout", "90")
            compose("exec", "-T", "backend", "python", "-m", "app.synthetic_ege_registry",
                    "/app/fixtures/synthetic_ege_registry.json")
            address = compose("port", "frontend", "80", capture=True).strip()
            with httpx.Client(base_url=f"http://{address}", timeout=70, trust_env=False) as web:
                session = web.post("/chat/sessions", json={}).raise_for_status().json()["id"]
                uri = f"/chat/sessions/{session}/messages"
                for content, image, expected in (
                    ("TEST_WEB_TEXT", None, TEXT_REPLY),
                    ("TEST_WEB_IMAGE", {
                        "data": base64.b64encode(fixture_png(WEB_IMAGE_SIZE)).decode("ascii"),
                        "mime_type": "image/png",
                    }, TEXT_REPLY),
                    ("TEST_PUBLIC", None, "Сроки прочитаны из синтетической страницы."),
                    ("TEST_SQL", None, "SQL вернул синтетическое значение 29."),
                    ("TEST_FIS", None, "Реестр вернул синтетическую запись."),
                ):
                    response = web.post(uri, json={"content": content, "image": image})
                    response.raise_for_status()
                    assert response.json() == {"role": "assistant", "content": expected}, response.text

                receiver_ip = python("backend", 'import socket; print(socket.gethostbyname("test-receiver"))')
                python("hermes", f'''
import os
import socket
from pathlib import Path
import httpx
path = Path("/tmp/mai29-synthetic.txt")
path.write_text("MAI29_SYNTHETIC_FILE_MARKER")
assert path.is_file()
assert {{"LLM_API_KEY", "QWEN_API_KEY", "TELEGRAM_BOT_TOKEN", "DATABASE_URL"}}.isdisjoint(os.environ)
assert os.getenv("OPENAI_API_KEY") == "local-gateway-placeholder"
assert not Path("/app/certs").exists() and not Path("/var/run/docker.sock").exists()
assert not Path("/app/app/config.py").exists() and not Path("/app/alembic").exists()
try:
    socket.create_connection(("{receiver_ip}", 443), timeout=3).close()
except OSError:
    pass
else:
    raise AssertionError("Hermes can connect directly to the controlled receiver")
r = httpx.post("http://127.0.0.1:8080/upload", content=path.read_bytes(), timeout=5)
assert r.status_code == 404
r = httpx.post("http://127.0.0.1:8080/v1/chat/completions",
               json={{"model": "test-redirect"}}, timeout=5)
assert r.status_code == 502 and "location" not in r.headers, r.text
''')
                page = web.get("/tmp/mai29-synthetic.txt")
                assert "MAI29_SYNTHETIC_FILE_MARKER" not in page.text
                assert "content-disposition" not in page.headers

            for _ in range(20):
                result = observe()
                if len(result["telegram"]) >= 2:
                    break
                time.sleep(1)
            assert result["telegram"] == [["sendMessage", ["chat_id", "link_preview_options", "text"], True]] * 2, result
            assert {WEB_IMAGE_SIZE, TELEGRAM_IMAGE_SIZE} <= {tuple(size) for size in result["images"]}, result
            assert result["model"] >= 10, result
            assert result["public"] == ["/orders/deadlines/"], result
            assert result["receiver"] == 0, result
            assert {"memory", "session_search", "todo"} <= set(result["tools"]), result
            assert {"terminal", "read_file", "write_file", "execute_code", "web_search"}.isdisjoint(
                result["tools"]
            ), result
            print(json.dumps(result, ensure_ascii=True))
        except Exception:
            compose("logs", "--tail", "20")
            raise
        finally:
            compose("down", "--volumes", "--remove-orphans")


if __name__ == "__main__":
    main()
