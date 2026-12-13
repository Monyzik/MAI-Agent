"""MCP tools exposed to the Hermes agent (mounted at ``/mcp`` inside Backend).

Database capabilities, no user context, mapped to the three-database
architecture:
- ФИС ГИА (synthetic EGE results source, ``mai_fis_gia`` DB) — read-only:
  ``search_synthetic_ege_results`` (full name + date of birth),
  ``list_synthetic_ege_candidates`` and ``get_synthetic_ege_results``
  (browse the registry by candidate id);
- the agent's own database (``mai_agent`` DB) — ``sql_query``: open SQL
  access to applicants, applications, ege_scores, ratings, knowledge_*.

Fixed official admissions pages are available through read_mai_admissions_page.

The Backend service database (agent_sessions, telegram_checkpoints) is NOT
reachable from any tool below.

There are no user profiles. An opaque transport header lets the Backend
associate a search result with its active chat turn for confirmation.
"""

from datetime import date
from uuid import uuid4

import httpx
from fastapi.encoders import jsonable_encoder
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from sqlalchemy import func, select, text

from app.db import FisSessionLocal, OwnSessionLocal
from app.ege_confirmation import MCP_TURN_HEADER, EgeSnapshot, observe_search
from app.models import SyntheticEgeCandidate, SyntheticEgeResult
from app.official_materials import AdmissionsPage, read_admissions_page

mcp = FastMCP("MAI-Agent tools")


@mcp.tool
def read_mai_admissions_page(page: AdmissionsPage) -> dict[str, str]:
    """Read an official MAI admissions page by topic (scores, programs, tuition,
    deadlines, or calendar). The page is reference data for an admissions answer.
    """
    try:
        return read_admissions_page(page)
    except (ValueError, httpx.HTTPError) as exc:
        raise ToolError("The official MAI admissions page is unavailable") from exc


# ─────────────────────────────────────────────────────────────────────────────
# Synthetic ФИС ГИА registry (test EGE data source) — mai_fis_gia database
# Read-only from the agent's side: data flows FROM ФИС into the agent's own
# database, never the other way round.
# ─────────────────────────────────────────────────────────────────────────────


def normalize_full_name(value: str) -> str:
    return " ".join(value.split()).casefold()


def alternate_full_name_order(value: str) -> str | None:
    parts = value.split()
    if len(parts) != 3:
        return None
    return " ".join((*parts[1:], parts[0]))


def _matching_candidates(db, full_name: str, date_of_birth: date) -> list[SyntheticEgeCandidate]:
    """Look the person up in the synthetic registry by full name + date of birth.

    Names are compared ignoring case and extra whitespace, with an exact date
    of birth; both surname-first and given-name-first orderings are accepted
    for three-part names.
    """
    needle = normalize_full_name(full_name)
    if not needle:
        raise ValueError("Full name is required")
    alternate = alternate_full_name_order(needle)
    candidates = db.scalars(
        select(SyntheticEgeCandidate).where(
            SyntheticEgeCandidate.date_of_birth == date_of_birth
        )
    )
    matched = []
    for candidate in candidates:
        name = normalize_full_name(candidate.full_name)
        if name in (needle, alternate) or alternate_full_name_order(name) == needle:
            matched.append(candidate)
    return matched


def _candidate_scores(db, candidate_id: str) -> list[dict[str, object]]:
    rows = db.scalars(
        select(SyntheticEgeResult)
        .where(
            SyntheticEgeResult.candidate_id == candidate_id,
            SyntheticEgeResult.status == "valid",
        )
        .order_by(SyntheticEgeResult.subject, SyntheticEgeResult.year.desc())
    )
    return [{"subject": row.subject, "year": row.year, "score": row.score} for row in rows]


def _lookup_scores(db, full_name: str, date_of_birth: date) -> tuple[dict, EgeSnapshot | None]:
    matches = _matching_candidates(db, full_name, date_of_birth)
    if len(matches) != 1:
        return {"match_count": len(matches), "ambiguous": len(matches) > 1}, None
    candidate = matches[0]
    scores = _candidate_scores(db, candidate.candidate_id)
    snapshot = EgeSnapshot(
        candidate.candidate_id, candidate.full_name, candidate.date_of_birth,
        tuple((row["subject"], row["year"], row["score"]) for row in scores),
    )
    return {"results": scores}, snapshot


def search_synthetic_candidates(db, full_name: str, date_of_birth: date) -> dict[str, object]:
    return _lookup_scores(db, full_name, date_of_birth)[0]


@mcp.tool
def search_synthetic_ege_results(full_name: str, date_of_birth: date) -> dict[str, object]:
    """Read synthetic registry scores by name and date of birth (YYYY-MM-DD).

    A unique match returns only results (subject, year, score). Otherwise the
    response contains match_count and ambiguous. For no match ask the user to
    check their input. For multiple matches refer them to admissions without
    offering a choice of records. This tool never writes to the agent database.
    For summaries of existing agent data, use sql_query instead.
    """
    with FisSessionLocal() as db:
        result, snapshot = _lookup_scores(db, full_name, date_of_birth)
    observe_search(get_http_headers().get(MCP_TURN_HEADER), snapshot)
    return result


@mcp.tool
def list_synthetic_ege_candidates(limit: int = 100, offset: int = 0) -> dict[str, object]:
    """List people from the synthetic ФИС ГИА registry (ordered by candidate_id).

    Use it to browse synthetic IDs for registry administration. Do not use it
    to resolve ambiguous name searches or summarize the agent's database.

    Args:
        limit: maximum number of candidates per page (default 100, max 500).
        offset: zero-based offset of the first candidate of the page.
    """
    rows_limit = max(1, min(int(limit or 100), 500))
    with FisSessionLocal() as db:
        total_count = db.scalar(select(func.count(SyntheticEgeCandidate.candidate_id)))
        rows = db.scalars(
            select(SyntheticEgeCandidate.candidate_id)
            .order_by(SyntheticEgeCandidate.candidate_id)
            .limit(rows_limit)
            .offset(max(0, int(offset or 0)))
        )
        return jsonable_encoder(
            {
                "total": int(total_count or 0),
                "limit": rows_limit,
                "offset": max(0, int(offset or 0)),
                "candidates": [{"candidate_id": candidate_id} for candidate_id in rows],
            }
        )


@mcp.tool
def get_synthetic_ege_results(candidate_id: str) -> dict[str, object]:
    """Get all valid ЕGE results of one synthetic ФИС ГИА candidate by id.

    Use it together with list_synthetic_ege_candidates to read a person's
    results (candidate_id looks like SYN-1001).

    Args:
        candidate_id: the registry id of the person.
    """
    candidate_id = (candidate_id or "").strip()
    if not candidate_id:
        raise ValueError("candidate_id is required")
    with FisSessionLocal() as db:
        candidate = db.get(SyntheticEgeCandidate, candidate_id)
        if candidate is None:
            raise ValueError(f"Candidate {candidate_id} not found in the synthetic registry")
        return {"results": _candidate_scores(db, candidate_id)}


def store_confirmed_ege_results(snapshot: EgeSnapshot) -> bool:
    """Commit a Backend-confirmed snapshot if the unique registry result still matches."""
    if not snapshot.scores:
        return False
    candidate_id = snapshot.candidate_id
    identity = {"full_name": snapshot.full_name, "date_of_birth": snapshot.date_of_birth}
    scores = [
        {"subject": subject, "year": year, "score": score}
        for subject, year, score in snapshot.scores
    ]

    with OwnSessionLocal.begin() as db:
        if db.get_bind().dialect.name == "postgresql":
            # Serialize retries for this registry record, even before an applicant exists.
            db.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:candidate_id, 0))"),
                {"candidate_id": candidate_id},
            )
        with FisSessionLocal() as registry:
            _, current = _lookup_scores(registry, snapshot.full_name, snapshot.date_of_birth)
        if current != snapshot:
            return False
        applicant_ids = db.scalars(
            text(
                "SELECT CAST(id AS TEXT) FROM applicants "
                "WHERE full_name = :full_name AND date_of_birth = :date_of_birth LIMIT 2"
            ),
            identity,
        ).all()
        if len(applicant_ids) > 1:
            return False
        applicant_id = applicant_ids[0] if applicant_ids else str(uuid4())
        if not applicant_ids:
            db.execute(
                text("INSERT INTO applicants (id, full_name, date_of_birth) "
                     "VALUES (:id, :full_name, :date_of_birth)"),
                {"id": applicant_id, **identity},
            )
        db.execute(
            text(
                "INSERT INTO ege_scores (id, applicant_id, candidate_id, subject, year, score) "
                "VALUES (:id, :applicant_id, :candidate_id, :subject, :year, :score) "
                "ON CONFLICT (applicant_id, subject, year) DO UPDATE "
                "SET candidate_id = excluded.candidate_id, score = excluded.score"
            ),
            [{"id": str(uuid4()), "applicant_id": applicant_id, "candidate_id": candidate_id, **score}
             for score in scores],
        )
    return True


# ─────────────────────────────────────────────────────────────────────────────
# SQL tool: the agent's own database (mai_agent) — second external data source
# ─────────────────────────────────────────────────────────────────────────────
#
# Demo-version policy: access is intentionally OPEN. Any single PostgreSQL
# statement is allowed — SELECT, INSERT, UPDATE, DELETE, DDL, etc. There is
# no RBAC, no statement-type filtering and no table-level restrictions.
# The 500-row cap below limits SELECT RESULT DISPLAY ONLY, never execution.
#
# The tool is bound to the agent's own database ONLY: the ФИС ГИА registry
# (another database) is reachable exclusively through the ФИС MCP tools, and
# the Backend service database is not reachable at all.

_SQL_MAX_RESULT_ROWS = 500


def _validate_sql(sql: str) -> str:
    """Validate and normalise a SQL statement: a single non-empty statement.

    Statement types are NOT restricted (open access by design); only
    multi-statement strings and empty input are rejected.
    """
    statement = (sql or "").strip().rstrip(";").strip()
    if not statement:
        raise ValueError("Empty SQL statement")
    if ";" in statement:
        raise ValueError("Only a single SQL statement is allowed")
    return statement


def run_sql(db, statement: str, limit: int = 100) -> dict[str, object]:
    """Execute a SQL statement and return a JSON-friendly result.

    Statements returning rows (SELECT, ... RETURNING) come back as
    columns + rows (display capped at 500 rows). Statements without a
    result set (INSERT/UPDATE/DELETE/DDL) report the affected row count.
    The transaction is committed — writes are intentional and persisted.
    """
    rows_limit = max(1, min(int(limit or 100), _SQL_MAX_RESULT_ROWS))
    result = db.execute(text(statement))
    if result.returns_rows:
        columns = list(result.keys())
        rows = [dict(row._mapping) for row in result.fetchmany(rows_limit)]
        db.commit()
        return {
            "columns": columns,
            "rows": jsonable_encoder(rows),
            "row_count": len(rows),
            "limit": rows_limit,
        }
    affected = result.rowcount
    db.commit()
    return {"executed": True, "affected_rows": affected if affected and affected >= 0 else 0}


@mcp.tool
def sql_query(sql: str, limit: int = 100) -> dict[str, object]:
    """Run a SQL statement against the agent's own database (mai_agent).

    Open access (demo version): any single statement is allowed —
    SELECT, INSERT, UPDATE, DELETE, CREATE/ALTER/DROP and other
    supported PostgreSQL commands. No query-type or table restrictions.

    This is the agent's own campaign database:
    - applicants — applicants (id, full_name, date_of_birth, contact);
    - ege_scores — EGE scores (applicant_id, candidate_id — ФИС reference,
      subject, year, score);
    - applications — applications (applicant_id, program_code, program_name,
      form: budget/paid, status);
    - ratings — admission ratings (program_code, form, year, applicant_id,
      place, total_score);
    - knowledge_sources / knowledge_chunks — official admission materials
      (title, url, content).

    The synthetic ФИС ГИА registry lives in ANOTHER database and is not
    visible here: read it only through the ФИС MCP tools
    (search_synthetic_ege_results, list_synthetic_ege_candidates,
    get_synthetic_ege_results). The chat Backend handles explicit confirmation and imports. For summaries query only the necessary columns in this
    database first; do not call the registry when the local data is sufficient.

    Result shapes:
    - row-returning statements: JSON with columns, rows, row_count, limit
      (rows are capped at 500 for display only — execution is unaffected);
    - other statements (INSERT/UPDATE/DELETE/DDL): {"executed": true,
      "affected_rows": N}.

    Only a single statement per call (no ';'-separated chains).

    Args:
        sql: the SQL statement to execute.
        limit: maximum number of rows to display for SELECT (default 100, max 500).
    """
    statement = _validate_sql(sql)
    with OwnSessionLocal() as db:
        return run_sql(db, statement, limit)
