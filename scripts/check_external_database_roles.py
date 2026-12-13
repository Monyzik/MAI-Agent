"""Verify runtime role isolation on the external Compose synthetic stand."""

import asyncio
import os
from contextlib import ExitStack
from uuid import uuid4

from fastmcp import Client
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


RUNTIME_ENV = {
    "mai_backend_runtime": "DATABASE_URL",
    "mai_agent_runtime": "OWN_DATABASE_URL",
    "mai_fis_reader": "FIS_DATABASE_URL",
}
PERMISSION_DENIED = "42501"


class CheckFailed(Exception):
    """A failed check whose message is safe to print."""


def require(condition, message):
    if not condition:
        raise CheckFailed(message)


def runtime_urls():
    urls = {}
    for role, name in RUNTIME_ENV.items():
        value = os.getenv(name)
        require(value, f"Missing setting: {name}")
        url = make_url(value)
        require(url.drivername == "postgresql+psycopg" and url.database, f"Invalid {name}")
        require(url.username == role, f"{name} must use {role}")
        urls[role] = url
    require(len({url.database for url in urls.values()}) == 3, "Expected three distinct databases")
    return urls


def make_engine(stack, url):
    engine = create_engine(url, connect_args={"connect_timeout": 5}, hide_parameters=True)
    stack.callback(engine.dispose)
    return engine


def verify_connections(role, url, engine, database_names):
    other_databases = [database for database in database_names if database != url.database]
    with engine.connect() as connection:
        identity = connection.exec_driver_sql(
            "SELECT current_database(), session_user, current_user, "
            "NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb "
            "FROM pg_catalog.pg_roles WHERE rolname = current_user"
        ).one()
        require(tuple(identity) == (url.database, role, role, True),
                f"{role}: unexpected database, role, or privileged role attributes")
        for database in other_databases:
            connect = connection.execute(
                text("SELECT has_database_privilege(:database, 'CONNECT')"),
                {"database": database},
            ).scalar_one()
            require(not connect, f"{role}: unexpected CONNECT grant on {database}")

    for database in other_databases:
        with ExitStack() as stack:
            other_engine = make_engine(stack, url.set(database=database))
            try:
                with other_engine.connect():
                    raise CheckFailed(f"{role}: login to {database} unexpectedly succeeded")
            except DBAPIError as error:
                sqlstate = getattr(error.orig, "sqlstate", None)
                # libpq can omit the SQLSTATE when PostgreSQL rejects a startup packet.
                denied = f'permission denied for database "{database}"'
                require(sqlstate == PERMISSION_DENIED
                        or (sqlstate is None and denied in str(error.orig)),
                        f"{role}: login to {database} did not fail with permission denied")
    print(f"{role}: home login accepted, both other database logins denied")


def require_denied(connection, statement, label):
    try:
        with connection.begin_nested():
            connection.exec_driver_sql(statement)
    except DBAPIError as error:
        require(getattr(error.orig, "sqlstate", None) == PERMISSION_DENIED,
                f"{label}: expected SQLSTATE {PERMISSION_DENIED}")
    else:
        raise CheckFailed(f"{label}: statement unexpectedly succeeded")


def verify_service_database(engine):
    with engine.connect() as connection:
        connection.exec_driver_sql("SELECT id FROM public.agent_sessions LIMIT 0")
        connection.exec_driver_sql("SELECT bot_id FROM public.telegram_checkpoints LIMIT 0")
        connection.exec_driver_sql("SELECT version_num FROM public.alembic_version")
        connection.exec_driver_sql(
            "UPDATE public.agent_sessions SET hermes_session_id = NULL WHERE false"
        )
        connection.exec_driver_sql(
            "UPDATE public.telegram_checkpoints SET next_offset = 0 WHERE false"
        )
        require_denied(
            connection,
            f"CREATE TABLE public._mai_role_smoke_{uuid4().hex} (id integer)",
            "Backend runtime CREATE TABLE",
        )
        require_denied(
            connection,
            f"ALTER TABLE public.agent_sessions ADD COLUMN _mai_role_smoke_{uuid4().hex} integer",
            "Backend runtime ALTER TABLE",
        )
        require_denied(connection, "SELECT pg_catalog.lo_create(0)", "Backend runtime large object")
    print("mai_backend_runtime: service tables accessible, schema DDL denied")


def verify_own_database(engine):
    table = f"public._mai_role_smoke_{uuid4().hex}"
    # Closing the connection rolls back the probe, including the table creation.
    with engine.connect() as connection:
        connection.exec_driver_sql("UPDATE public.applications SET status = 'new' WHERE false")
        connection.exec_driver_sql(f"CREATE TABLE {table} (id integer)")
        connection.exec_driver_sql(f"INSERT INTO {table} VALUES (1)")
        require(connection.exec_driver_sql(f"SELECT id FROM {table}").scalar_one() == 1,
                "Own database DDL/DML probe did not round-trip")
    print("mai_agent_runtime: DDL and DML allowed in the agent database")


def verify_fis_database(engine):
    with engine.connect() as connection:
        for table in ("synthetic_ege_candidates", "synthetic_ege_results"):
            connection.exec_driver_sql(f"SELECT candidate_id FROM public.{table} LIMIT 0")
            can_write = connection.execute(
                text(
                    "SELECT has_table_privilege(:table, 'INSERT, UPDATE, DELETE, TRUNCATE') "
                    "OR has_any_column_privilege(:table, 'INSERT, UPDATE')"
                ),
                {"table": f"public.{table}"},
            ).scalar_one()
            require(not can_write, f"FIS runtime: unexpected write privilege on {table}")
        require_denied(
            connection,
            "UPDATE public.synthetic_ege_results SET score = 0 WHERE false",
            "FIS runtime write",
        )
        require_denied(
            connection,
            f"CREATE TABLE public._mai_role_smoke_{uuid4().hex} (id integer)",
            "FIS runtime CREATE TABLE",
        )
        require_denied(connection, "SELECT pg_catalog.lo_create(0)", "FIS runtime large object")
    print("mai_fis_reader: both registry tables readable, writes denied")


async def verify_mcp(own_database):
    async with Client("http://127.0.0.1:8000/mcp", timeout=15) as client:
        sql = await client.call_tool(
            "sql_query",
            {
                "sql": "SELECT current_database() AS database_name, current_user AS role_name",
                "limit": 1,
            },
        )
        require(
            sql.data == {
                "columns": ["database_name", "role_name"],
                "rows": [{"database_name": own_database, "role_name": "mai_agent_runtime"}],
                "row_count": 1,
                "limit": 1,
            },
            "MCP sql_query: unexpected role, database, or SELECT contract",
        )
        fis = await client.call_tool("get_synthetic_ege_results", {"candidate_id": "SYN-1001"})
        require(
            fis.data == {"results": [
                {"subject": "Математика профильная", "year": 2026, "score": 92},
                {"subject": "Русский язык", "year": 2026, "score": 88},
                {"subject": "Физика", "year": 2026, "score": 100},
            ]},
            "MCP FIS tool did not return only the synthetic scores",
        )
    print("MCP: sql_query contract and FIS read verified")


def main():
    urls = runtime_urls()
    databases = [url.database for url in urls.values()]
    with ExitStack() as stack:
        engines = {role: make_engine(stack, url) for role, url in urls.items()}
        for role, url in urls.items():
            verify_connections(role, url, engines[role], databases)
        verify_service_database(engines["mai_backend_runtime"])
        verify_own_database(engines["mai_agent_runtime"])
        verify_fis_database(engines["mai_fis_reader"])
    asyncio.run(verify_mcp(urls["mai_agent_runtime"].database))


if __name__ == "__main__":
    try:
        main()
    except CheckFailed as error:
        raise SystemExit(f"FAIL: {error}") from None
    except Exception as error:
        # Driver/tool errors can contain connection details or application data.
        raise SystemExit(f"FAIL: unexpected {type(error).__name__}") from None
