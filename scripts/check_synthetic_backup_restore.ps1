$ErrorActionPreference = 'Stop'
$repository = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$project = "mai-task32-restore-$([guid]::NewGuid().ToString('N').Substring(0, 12))"
$compose = @('--project-name', $project, '--env-file', '.env.example', '-f', 'docker-compose.yml')

$postgresCheck = @'
set -eu
umask 077
work=$(mktemp -d)
trap 'rm -f "$work/agent.dump"; rmdir "$work"' EXIT

pg_dump -U "$POSTGRES_USER" -d mai_agent -Fc -f "$work/agent.dump"
test "$(stat -c '%a' "$work/agent.dump")" = 600
createdb -U "$POSTGRES_USER" mai_agent_restore
pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d mai_agent_restore "$work/agent.dump"
result=$(psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d mai_agent_restore <<'SQL'
SELECT (SELECT count(*) FROM applicants) = 2 AND count(*) = 2
  AND array_agg(applications.status ORDER BY applications.id) = ARRAY['new', 'accepted']::text[]
  AND count(applicants.id) = 2
FROM applications JOIN applicants ON applicants.id = applications.applicant_id;
SQL
)
test "$result" = t
printf '%s\n' 'PostgreSQL: archive mode 0600; restored 2 synthetic applicants and 2 applications'
'@

$hermesCheck = @'
import os
import sqlite3
import stat
import tarfile
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from hermes_state import SessionDB

os.umask(0o077)
with TemporaryDirectory() as work:
    directory = Path(work)
    home = directory / "source"
    memory = Path("memories/MEMORY.md")
    (home / memory).parent.mkdir(parents=True)
    (home / memory).write_text("Synthetic backup memory\n", encoding="utf-8")
    session = SessionDB(home / "state.db")
    session.create_session("synthetic-restore", "api")
    session.append_message("synthetic-restore", "user", "Synthetic backup message")
    session.close()
    with closing(sqlite3.connect(home / "state.db")) as state:
        assert state.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0

    archive_path = directory / "hermes.tar"
    with tarfile.open(archive_path, "w") as archive:
        archive.add(home, arcname=".")
    assert stat.S_IMODE(archive_path.stat().st_mode) == 0o600

    restored_home = directory / "restored"
    restored_home.mkdir()
    with tarfile.open(archive_path) as archive:
        archive.extractall(restored_home, filter="data")
    assert (restored_home / memory).read_text(encoding="utf-8") == "Synthetic backup memory\n"
    restored = SessionDB(restored_home / "state.db", read_only=True)
    try:
        messages = restored.get_messages("synthetic-restore")
        assert [message["content"] for message in messages] == ["Synthetic backup message"]
    finally:
        restored.close()
    print("Hermes: archive mode 0600; restored one synthetic session message and one memory file")
'@

Push-Location -LiteralPath $repository
$built = $false
try {
    docker compose @compose up -d --wait postgres
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL test service did not start' }

    docker compose @compose build backend
    if ($LASTEXITCODE -ne 0) { throw 'Backend build failed' }
    $built = $true

    docker compose @compose run --rm --no-deps -T -e LLM_API_KEY= -e OPENAI_API_KEY= -e TELEGRAM_BOT_TOKEN= backend python -m app.init_databases
    if ($LASTEXITCODE -ne 0) { throw 'Test database initialization failed' }

    Get-Content -Raw -LiteralPath 'scripts/fixtures/synthetic_applications.sql' |
        docker compose @compose exec -T postgres sh -ec 'exec psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d mai_agent'
    if ($LASTEXITCODE -ne 0) { throw 'Synthetic fixture load failed' }

    $postgresCheck | docker compose @compose exec -T postgres sh -s
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL backup verification failed' }

    $hermesCheck | docker run --rm -i --network none --entrypoint python "$project-backend" -
    if ($LASTEXITCODE -ne 0) { throw 'Hermes backup verification failed' }
} finally {
    try {
        docker compose @compose down --volumes
        if ($LASTEXITCODE -ne 0) { throw "Test project cleanup failed for $project" }
        if ($built) {
            docker image rm "$project-backend"
            if ($LASTEXITCODE -ne 0) { throw "Test image cleanup failed for $project" }
        }
    } finally {
        Pop-Location
    }
}
