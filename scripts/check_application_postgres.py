"""Verify the application read contract through MCP on a Compose PostgreSQL."""

import asyncio
import json

from fastmcp import Client
from sqlalchemy import text

from app.db import own_engine
from app.mcp_tools import mcp
from check_application_responses import CASES, RESPONSE_COLUMNS, UUID_PREFIX


async def main():
    if own_engine.dialect.name != "postgresql":
        raise RuntimeError("This check requires PostgreSQL")

    with own_engine.connect() as connection:
        database, version = connection.execute(
            text("SELECT current_database(), current_setting('server_version')")
        ).one()
    if database != "mai_agent":
        raise RuntimeError(f"Expected database mai_agent, got {database}")
    print(f"PostgreSQL {version}, database={database}")

    columns = list(RESPONSE_COLUMNS)
    async with Client(mcp) as client:
        for suffix, expected_row in CASES.items():
            application_id = UUID_PREFIX + suffix
            arguments = {
                "sql": (
                    f"SELECT {', '.join(columns)} FROM applications "
                    f"WHERE id = '{application_id}'"
                ),
                "limit": 1,
            }
            response = await client.call_tool("sql_query", arguments)
            rows = [] if expected_row is None else [expected_row]
            expected = {"columns": columns, "rows": rows, "row_count": len(rows), "limit": 1}
            print(json.dumps({
                "application_id": application_id,
                "arguments": arguments,
                "result": response.data,
            }))
            if response.data != expected:
                raise AssertionError(
                    f"Application {application_id}: expected {expected}, got {response.data}"
                )


if __name__ == "__main__":
    asyncio.run(main())
