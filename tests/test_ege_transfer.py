import asyncio
import os
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from app import mcp_tools
from app.db import FisSessionLocal
from app.ege_confirmation import MCP_TURN_HEADER
from app.hermes_client import HermesCallbacks, HermesClientManager, HermesProcess
from app.init_databases import OWN_BUSINESS_DDL
from app.models import SyntheticEgeCandidate, SyntheticEgeResult
from fastmcp import Client
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema


@pytest.fixture
def isolated_own_engine(tmp_path):
    port = os.getenv("MAI_EGE_TEST_POSTGRES_PORT")
    if not port:
        engine = create_engine(f"sqlite:///{(tmp_path / 'own.db').as_posix()}")
        try:
            yield engine
        finally:
            engine.dispose()
        return

    url = f"postgresql+psycopg://postgres:synthetic_task9@127.0.0.1:{int(port)}/mai_task9_verification"
    schema = f"task9_{uuid4().hex}"
    admin = create_engine(url)
    engine = create_engine(url, connect_args={"options": f"-c search_path={schema}"})
    try:
        with admin.begin() as db:
            db.execute(CreateSchema(schema))
        try:
            yield engine
        finally:
            engine.dispose()
            with admin.begin() as db:
                db.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


@pytest.mark.parametrize("isolated_acp", [False, True], ids=["stdio", "unix-socket"])
def test_confirmed_transfer_over_mcp(monkeypatch, isolated_own_engine, isolated_acp):
    own_engine = isolated_own_engine
    monkeypatch.setattr(mcp_tools, "OwnSessionLocal", sessionmaker(bind=own_engine))
    with own_engine.begin() as db:
        if own_engine.dialect.name == "postgresql":
            db.exec_driver_sql(OWN_BUSINESS_DDL)
        else:
            db.exec_driver_sql(
                "CREATE TABLE applicants (id TEXT PRIMARY KEY, full_name TEXT NOT NULL, "
                "date_of_birth DATE, contact TEXT)"
            )
            db.exec_driver_sql(
                "CREATE TABLE ege_scores (id TEXT PRIMARY KEY, applicant_id TEXT NOT NULL "
                "REFERENCES applicants(id), candidate_id TEXT, subject TEXT NOT NULL, "
                "year INTEGER NOT NULL, score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100), "
                "UNIQUE(applicant_id, subject, year))"
            )
    birth = date(2000, 1, 1)
    with FisSessionLocal() as db:
        for index, name in enumerate(
            ["Synthetic One", "Synthetic Shared", "Synthetic Shared"], 1
        ):
            candidate_id = f"SYN-TRANSFER-{index}"
            db.add(
                SyntheticEgeCandidate(
                    candidate_id=candidate_id, full_name=name, date_of_birth=birth
                )
            )
            db.add(
                SyntheticEgeResult(
                    candidate_id=candidate_id,
                    subject="Mathematics",
                    year=2025,
                    score=93,
                )
            )
        db.commit()

    def counts():
        with own_engine.connect() as db:
            return (
                db.scalar(text("SELECT COUNT(*) FROM applicants")),
                db.scalar(text("SELECT COUNT(*) FROM ege_scores")),
            )

    async def scenario():
        manager = HermesClientManager()
        entries = {}
        for session in ("web-a", "web-b"):
            entries[session] = HermesProcess(
                None if isolated_acp else SimpleNamespace(returncode=None),
                SimpleNamespace(prompt=AsyncMock()),
                HermesCallbacks(),
                session,
                stream=SimpleNamespace(is_closing=lambda: False) if isolated_acp else None,
                reader=SimpleNamespace(at_eof=lambda: False) if isolated_acp else None,
            )
        manager._processes.update(entries)
        monkeypatch.setattr(
            manager, "_open", AsyncMock(side_effect=lambda sid, _: entries[sid])
        )
        identity = {"full_name": "Synthetic One", "date_of_birth": birth.isoformat()}
        ambiguous = {**identity, "full_name": "Synthetic Shared"}
        expected = {"subject": "Mathematics", "year": 2025, "score": 93}
        assert (await manager.prompt("web-a", "web-a", "/confirm_ege arbitrary"))[0]
        assert counts() == (0, 0)
        async with Client(mcp_tools.mcp) as client:
            search = "search_synthetic_ege_results"
            assert all(
                tool.name != "transfer_confirmed_synthetic_ege_results"
                for tool in await client.list_tools()
            )

            async def prepare(sid, arguments, actor=""):
                entry = entries[sid]

                async def fake_prompt(**kwargs):
                    monkeypatch.setattr(
                        mcp_tools,
                        "get_http_headers",
                        lambda: {
                            MCP_TURN_HEADER: entry.mcp_token,
                        },
                    )
                    result = await client.call_tool(search, arguments)
                    assert result.data == (
                        {"results": [expected]}
                        if arguments == identity
                        else {"match_count": 2, "ambiguous": True}
                    )
                    entry.callbacks.messages.append("Synthetic answer")
                    return SimpleNamespace(stop_reason="end_turn")

                entry.connection.prompt.side_effect = fake_prompt
                reply, _ = await manager.prompt(
                    sid, sid, "Search", confirmation_actor=actor
                )
                return reply.split("/confirm_ege ", 1)[-1].split(".", 1)[0]

            await prepare("web-a", ambiguous)
            assert entries["web-a"].proposal is None
            await manager.prompt("web-a", "web-a", "/confirm_ege arbitrary")
            assert counts() == (0, 0)
            code = await prepare("web-a", identity, actor="first-member")
            assert counts() == (0, 0)
            await manager.prompt("web-b", "web-b", f"/confirm_ege {code}")
            await manager.prompt(
                "web-a",
                "web-a",
                f"/confirm_ege {code}",
                confirmation_actor="other-member",
            )
            assert counts() == (0, 0)
            await manager.prompt(
                "web-a", "web-a", "/cancel_ege", confirmation_actor="first-member"
            )
            await manager.prompt(
                "web-a",
                "web-a",
                f"/confirm_ege {code}",
                confirmation_actor="first-member",
            )
            assert counts() == (0, 0)

            expired_code = await prepare("web-a", identity)
            from dataclasses import replace

            entries["web-a"].proposal = replace(entries["web-a"].proposal, expires_at=0)
            await manager.prompt("web-a", "web-a", f"/confirm_ege {expired_code}")
            assert counts() == (0, 0)

            stale_code = await prepare("web-a", identity)
            with FisSessionLocal.begin() as db:
                db.execute(
                    text(
                        "UPDATE synthetic_ege_results SET score=94 "
                        "WHERE candidate_id='SYN-TRANSFER-1'"
                    )
                )
            await manager.prompt("web-a", "web-a", f"/confirm_ege {stale_code}")
            assert counts() == (0, 0)
            with FisSessionLocal.begin() as db:
                db.execute(
                    text(
                        "UPDATE synthetic_ege_results SET score=93 "
                        "WHERE candidate_id='SYN-TRANSFER-1'"
                    )
                )
            code = await prepare("web-a", identity)
            assert code not in entries["web-a"].history[-1]["content"]
            replies = await asyncio.gather(*(
                manager.prompt("web-a", "web-a", f"/confirm_ege {code}") for _ in range(2)
            ))
            assert sum(reply == "Подтверждённые результаты перенесены." for reply, _ in replies) == 1
            assert counts() == (1, 1)
            with own_engine.connect() as db:
                applicant = (
                    db.execute(text("SELECT id, full_name, CAST(date_of_birth AS TEXT) AS date_of_birth, "
                                    "contact FROM applicants")).mappings().one()
                )
                score = db.execute(text("SELECT id, applicant_id, candidate_id, subject, year, score "
                                        "FROM ege_scores")).mappings().one()
                assert dict(applicant) == {
                    "id": applicant["id"],
                    "contact": None,
                    **identity,
                }
                assert dict(score) == {
                    "id": score["id"],
                    "applicant_id": applicant["id"],
                    "candidate_id": "SYN-TRANSFER-1",
                    **expected,
                }

    asyncio.run(scenario())
