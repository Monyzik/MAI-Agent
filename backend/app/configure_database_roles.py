"""Provision the PostgreSQL roles for the external Compose profile."""

import argparse
import os
import re
import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError


BACKEND_ROLE = "mai_backend_runtime"
OWN_ROLE = "mai_agent_runtime"
FIS_ROLE = "mai_fis_reader"
RUNTIME_ROLES = (BACKEND_ROLE, OWN_ROLE, FIS_ROLE)


def _read_url(variable: str) -> URL:
    try:
        url = make_url(os.environ.get(variable, ""))
    except (ArgumentError, ValueError):
        raise ValueError(f"{variable} must be a PostgreSQL connection URL") from None
    if url.drivername != "postgresql+psycopg" or not all((
        url.host, url.database, url.username, url.password,
    )) or url.query:
        raise ValueError(f"{variable} must include PostgreSQL host, database, role and password")
    normalized = re.sub(r"[^a-z0-9]", "", url.password.lower())
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{20,}", url.password)
        or len(set(url.password)) < 8
        or normalized.startswith(("changeme", "replacewith", "example", "yourpassword", "password"))
    ):
        raise ValueError(f"{variable} requires a distinct random URL-safe password (20+ characters)")
    return url


def _read_config() -> tuple[URL, URL, URL, URL]:
    admin = _read_url("DATABASE_URL")
    backend = _read_url("BACKEND_DATABASE_URL")
    own = _read_url("OWN_DATABASE_URL")
    fis = _read_url("FIS_DATABASE_URL")
    if (backend.username, own.username, fis.username) != RUNTIME_ROLES:
        raise ValueError("The external profile requires its three dedicated runtime roles")
    if admin.username in RUNTIME_ROLES:
        raise ValueError("Database initialization needs a separate administrative role")
    if (backend.database, own.database, fis.database) != (admin.database, "mai_agent", "mai_fis_gia"):
        raise ValueError("Runtime roles must target the service, own and synthetic FIS databases")
    if backend.database in {"postgres", "template0", "template1", own.database, fis.database}:
        raise ValueError("A separate Backend service database is required")
    urls = (admin, backend, own, fis)
    if len({(url.host, url.port or 5432) for url in urls}) != 1:
        raise ValueError("The external profile requires all three databases on the same server")
    if len({url.password for url in urls}) != len(urls):
        raise ValueError("Database initialization and runtime roles require different passwords")
    return urls


def _connect(admin: URL, database: str) -> psycopg.Connection:
    return psycopg.connect(
        host=admin.host,
        port=admin.port or 5432,
        dbname=database,
        user=admin.username,
        password=admin.password,
        connect_timeout=10,
    )


def _setup_roles(admin: URL, runtime_urls: tuple[URL, ...]) -> None:
    with _connect(admin, admin.database) as conn:
        if conn.execute(
            """SELECT 1 FROM pg_auth_members AS membership
               JOIN pg_roles AS role ON role.oid IN (membership.member, membership.roleid)
               WHERE role.rolname = ANY(%s)""",
            (list(RUNTIME_ROLES),),
        ).fetchone():
            raise ValueError("Dedicated runtime roles must not participate in membership grants")
        for target in runtime_urls:
            role = sql.Identifier(target.username)
            if not conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (target.username,)
            ).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {}").format(role))
            conn.execute(sql.SQL(
                "ALTER ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                "NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(role, sql.Literal(target.password)))

        roles = sql.SQL(", ").join(map(sql.Identifier, RUNTIME_ROLES))
        for target in runtime_urls:
            if conn.execute(
                """SELECT 1 FROM pg_database AS database JOIN pg_roles AS role
                   ON role.oid = database.datdba
                   WHERE database.datname = %s AND role.rolname = ANY(%s)""",
                (target.database, list(RUNTIME_ROLES)),
            ).fetchone():
                raise ValueError("Runtime roles must not own the configured databases")
            database = sql.Identifier(target.database)
            conn.execute(sql.SQL(
                "REVOKE ALL ON DATABASE {} FROM PUBLIC, {}"
            ).format(database, roles))
            privileges = "CONNECT, CREATE, TEMPORARY" if target.username == OWN_ROLE else "CONNECT"
            conn.execute(sql.SQL("GRANT {} ON DATABASE {} TO {}").format(
                sql.SQL(privileges), database, sql.Identifier(target.username),
            ))


def _setup_backend(conn: psycopg.Connection) -> None:
    role = sql.Identifier(BACKEND_ROLE)
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL(
        "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, {}"
    ).format(role))
    conn.execute(sql.SQL(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON public.agent_sessions, public.telegram_checkpoints TO {}"
    ).format(role))
    conn.execute(sql.SQL("GRANT SELECT ON public.alembic_version TO {}").format(role))


def _setup_own(conn: psycopg.Connection) -> None:
    role = sql.Identifier(OWN_ROLE)
    conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(role))
    relations = conn.execute(
        """SELECT relation.relname, relation.relkind FROM pg_class AS relation
           JOIN pg_namespace AS namespace ON namespace.oid = relation.relnamespace
           WHERE namespace.nspname = 'public'
             AND relation.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
             AND relation.relowner <> (SELECT oid FROM pg_roles WHERE rolname = %s)
             AND NOT EXISTS (
                 SELECT 1 FROM pg_depend
                 WHERE classid = 'pg_class'::regclass AND objid = relation.oid
                   AND (deptype = 'e' OR (relation.relkind = 'S' AND deptype IN ('a', 'i')))
             )
           ORDER BY relation.oid""",
        (OWN_ROLE,),
    )
    kinds = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW",
             "f": "FOREIGN TABLE", "S": "SEQUENCE"}
    for name, kind in relations:
        conn.execute(sql.SQL("ALTER {} {} OWNER TO {}").format(
            sql.SQL(kinds[kind]), sql.Identifier("public", name), role,
        ))


def _setup_fis(conn: psycopg.Connection) -> None:
    role = sql.Identifier(FIS_ROLE)
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL(
        "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, {}"
    ).format(role))
    conn.execute(sql.SQL(
        "GRANT SELECT ON public.synthetic_ege_candidates, public.synthetic_ege_results TO {}"
    ).format(role))


def _setup_schemas(admin: URL, runtime_urls: tuple[URL, ...]) -> None:
    for target, setup in zip(runtime_urls, (_setup_backend, _setup_own, _setup_fis), strict=True):
        with _connect(admin, target.database) as conn:
            conn.execute(sql.SQL("REVOKE ALL ON SCHEMA public FROM PUBLIC, {}").format(
                sql.Identifier(target.username)
            ))
            if target.username != OWN_ROLE:
                # Large-object creators are executable by PUBLIC by default, even with no schema CREATE.
                conn.execute(sql.SQL(
                    "REVOKE EXECUTE ON FUNCTION pg_catalog.lo_creat(integer), "
                    "pg_catalog.lo_create(oid), pg_catalog.lo_from_bytea(oid, bytea) FROM PUBLIC, {}"
                ).format(sql.Identifier(target.username)))
            setup(conn)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate configuration without connecting")
    args = parser.parse_args()
    try:
        admin, *runtime_urls = _read_config()
        if not args.check:
            _setup_roles(admin, tuple(runtime_urls))
            _setup_schemas(admin, tuple(runtime_urls))
    except ValueError as exc:
        print(f"Database role configuration failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    except psycopg.Error as exc:
        # A statement or its diagnostics may contain a password.
        print(f"PostgreSQL role provisioning failed (SQLSTATE {exc.sqlstate or 'unavailable'})", file=sys.stderr)
        raise SystemExit(1) from None
    print("Database role configuration validated" if args.check else "Database roles ready")


if __name__ == "__main__":
    main()
