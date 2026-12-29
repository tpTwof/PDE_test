"""Run against a disposable database on a local PostgreSQL test server only."""

import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from sqlalchemy import inspect, select, text


def race(*actions):
    gate = Barrier(len(actions), timeout=10)

    def run(action):
        gate.wait()
        return action()

    with ThreadPoolExecutor(len(actions)) as pool:
        return list(pool.map(run, actions))


def publication():
    from backend.core.database import database
    from backend.knowledge_base import repository as kb

    role = SimpleNamespace(role="knowledge_admin", scope_id="hr")
    actor = SimpleNamespace(user_id="hr", permissions=["maintain"], roles=[role])
    ctx = SimpleNamespace(user=actor, request_id=uuid4().hex)
    jobs = []
    for version in ("a", "b"):
        job, _ = kb.create_ingest_version_and_job(
            ctx,
            "hr",
            document_no="doc",
            version=version,
            title="title",
            applicability="",
            checksum=version,
            file_path="",
            idempotency_key=uuid4().hex,
        )
        kb.mark_job_running(job.job_id)
        kb.complete_ingest_job(job.job_id, [])
        with database() as db:
            rev = db.get(kb.Version, job.version_id).revision
        publish, _ = kb.create_publish_job(ctx, job.version_id, rev, uuid4().hex)
        kb.mark_job_running(publish.job_id)
        jobs.append(publish.job_id)
    states = race(*(lambda key=key: kb.activate_version(key)[0].state for key in jobs))
    assert sorted(states) == ["failed", "succeeded"]
    with database() as db:
        assert (
            len(
                db.scalars(
                    select(kb.Version).where(
                        kb.Version.state == "published", kb.Version.document_no == "doc"
                    )
                ).all()
            )
            == 1
        )


def exercise(peer):
    from backend.chat.schema import ChatRequest
    from backend.conversation import repository as repo
    from backend.conversation.service import active_turn, active_turn_ids
    from backend.core import database as storage
    from backend.core import leases
    from backend.core.exceptions import Failure
    from backend.knowledge_base import repository as kb

    def reserve(key="same", user="employee"):
        try:
            return repo.reserve_turn(user, ChatRequest(question="hello"), key)
        except Failure as exc:
            return exc.status

    if peer:
        assert reserve() == 409
        assert reserve("other") == 429
        with storage.database() as db:
            job = db.scalar(select(kb.IndexJobRow).where(kb.IndexJobRow.state == "running"))
            assert job and job.owner_instance_id != leases.OWNER_ID
        return

    turns = race(reserve, reserve)
    turns.remove(409)
    (turn,) = turns
    with storage.database(write=True) as db:
        job = kb.IndexJobRow
        from backend.knowledge_base.policy import managed_kb_ids

        actor = SimpleNamespace(
            user_id="hr",
            permissions=["maintain"],
            roles=[SimpleNamespace(role="knowledge_admin", scope_id="hr")],
        )
        ctx = SimpleNamespace(user=actor, request_id=uuid4().hex)
        assert managed_kb_ids(ctx) == {"hr"}
        pending, _ = kb.create_ingest_version_and_job(
            ctx,
            "hr",
            document_no="pending",
            version="v1",
            title="title",
            applicability="",
            checksum="s",
            file_path="",
            idempotency_key="pending",
        )
        db.flush()
        kb.mark_job_running(pending.job_id)
    with active_turn(turn):
        locked = reserve("locked", "locked")
        unlocked = reserve("unlocked", "unlocked")
        with storage.database(write=True) as db:
            for item in (locked, unlocked):
                db.get(repo.Record, item.turn_id).lease_expires_at = 0
        with storage.engine.begin() as conn:
            conn.execute(
                select(repo.Record).where(repo.Record.turn_id == locked.turn_id).with_for_update()
            )
            subprocess.run(
                [sys.executable, "-m", "tests.evaluation.postgres", "--peer"],
                check=True,
                timeout=60,
            )
            with storage.database() as db:
                assert db.get(repo.Record, locked.turn_id) is not None
                assert db.get(repo.Thread, unlocked.conversation_id) is None
        assert locked.conversation_id in [r.conversation_id for r in repo.recover()]
        other = reserve("other", "other")
        with storage.database(write=True) as db:
            old = leases.now_seconds(db) + 20
            for item in (turn, other):
                db.get(repo.Record, item.turn_id).lease_expires_at = old
        with active_turn(other), storage.engine.begin() as conn:
            conn.execute(
                select(repo.Record).where(repo.Record.turn_id == other.turn_id).with_for_update()
            )
            leases.renew()
        with storage.database() as db:
            assert db.get(repo.Record, turn.turn_id).lease_expires_at > old
            assert db.get(repo.Record, other.turn_id).lease_expires_at == old
    assert not active_turn_ids()
    with storage.database(write=True) as db:
        db.get(job, pending.job_id).lease_expires_at = 0
        db.get(repo.Record, other.turn_id).lease_expires_at = 0
    leases.renew()
    assert kb.recover_interrupted_jobs() == 1
    assert other.conversation_id in [r.conversation_id for r in repo.recover()]
    repo.save_turn(turn, SimpleNamespace(turn_id=turn.turn_id, parts=[]), "cp", [])
    cid = turn.conversation_id
    assert repo.save_memory_if_idle(cid, "cp", "legacy", 1)
    assert repo.load_memory(cid, "cp") is None
    assert repo.save_memory_if_idle(cid, "cp", "scoped", 2, [])
    assert repo.load_memory(cid, "cp") == ("scoped", 2, [])
    race(
        lambda: repo.save_memory_if_idle(cid, "cp", "summary", 1),
        lambda: repo.mark_deleted("employee", cid),
    )
    repo.purge(cid)
    assert not repo.save_memory_if_idle(cid, "cp", "deleted", 1)
    assert repo.load_memory(cid, "cp") is None
    publication()
    with pytest.raises(Failure) as mid_write, storage.database(write=True) as db:
        db.execute(text("UPDATE accounts SET display_name='lost' WHERE user_id='employee'"))
        with storage.engine.begin() as conn:
            assert conn.scalar(
                text("SELECT pg_terminate_backend(:pid,3000)"), {"pid": storage._guard_pid}
            )
    assert mid_write.value.status == 503
    with storage.database() as db:
        assert (
            db.scalar(text("SELECT display_name FROM accounts WHERE user_id='employee'")) != "lost"
        )
    with pytest.raises(Failure) as failure, storage.database(write=True):
        pass
    assert failure.value.status == 503


async def stream_and_recover(app):
    from backend.chat.access import reservation
    from backend.chat.schema import ChatRequest
    from backend.conversation import repository as repo
    from backend.core.database import database
    from backend.core.exceptions import Failure
    from backend.knowledge_base.repository import import_version
    from backend.knowledge_base.schema import DocumentFragment, DocumentVersion, EvidenceLocation

    doc = DocumentVersion(
        kb_id="finance",
        document_id=uuid4().hex,
        version_id=uuid4().hex,
        document_no="TEST-2026-0999",
        title="Test",
        version="V1",
        factory="",
        topic="test",
        kind="test",
    )
    import_version(
        doc,
        uuid4().hex,
        ["employees"],
        [
            DocumentFragment(
                original="Test document", location=EvidenceLocation(label="Test", paragraph=1)
            )
        ],
    )
    creds = dict(
        line.split()
        for line in (Path(os.environ["DATA_DIR"]) / "accounts.txt").read_text().splitlines()
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"origin": "http://testserver"},
    ) as client:
        (
            await client.post(
                "/api/v1/auth/login", json={"username": "finance", "password": creds["finance"]}
            )
        ).raise_for_status()
        result = await client.post(
            "/api/v1/turns",
            headers={"Idempotency-Key": uuid4().hex, "X-Chat-Stream-Version": "2"},
            json={"question": "hello"},
        )
        assert "event: done" in result.text, result.text
        info = json.loads(result.text.splitlines()[1][6:])
        assert (await client.get("/api/v1/turns/" + info["turn_id"])).status_code == 200
        from backend.core.config import settings

        settings.chat_rate_limit_qpm = 0
        try:
            item = repo.reserve_turn(
                "finance",
                ChatRequest(question="hello", conversation_id=info["conversation_id"]),
                uuid4().hex,
            )
        finally:
            settings.chat_rate_limit_qpm = 1
        with database(write=True) as db:
            db.get(repo.Record, item.turn_id).lease_expires_at = 0
        await app.state.conversations.recover()
        token = reservation.set(item)
        try:
            with pytest.raises(Failure) as failure:
                await app.state.conversations.graph.checkpointer.aput_writes({}, [], "expired")
            assert failure.value.status == 409
        finally:
            reservation.reset(token)
        await app.state.conversations.cancel_turn(item)
        assert (await client.get("/api/v1/turns/" + info["turn_id"])).status_code == 200


async def run(peer):
    from backend.core import database as storage
    from backend.main import app, lifespan

    assert storage.engine.url.database == os.environ["P36_SCRATCH"]
    try:
        if not peer:
            with storage.engine.begin() as conn:
                conn.execute(
                    text(
                        "CREATE TABLE accounts (user_id VARCHAR PRIMARY KEY, display_name VARCHAR, password_hash VARCHAR, group_ids JSON)"
                    )
                )
                conn.execute(
                    text("""INSERT INTO accounts VALUES ('legacy','legacy','unused','["hr"]')""")
                )
            storage.ensure_schema()
            with storage.engine.begin() as conn:
                conn.execute(text("ALTER TABLE memory_summaries DROP COLUMN source_refs"))
                for table in ("turns", "index_jobs"):
                    conn.execute(
                        text(
                            f"ALTER TABLE {table} DROP COLUMN owner_instance_id, DROP COLUMN lease_expires_at"
                        )
                    )
            storage.ensure_schema()
            assert "source_refs" in {
                c["name"] for c in inspect(storage.engine).get_columns("memory_summaries")
            }
            for table in ("turns", "index_jobs"):
                assert {"owner_instance_id", "lease_expires_at"} <= {
                    c["name"] for c in inspect(storage.engine).get_columns(table)
                }
        async with lifespan(app):
            with storage.database() as db:
                assert (
                    db.scalar(text("SELECT department_id FROM accounts WHERE username='legacy'"))
                    == "hr"
                )
            if not peer:
                await stream_and_recover(app)
            await asyncio.to_thread(exercise, peer)
    finally:
        storage.engine.dispose()


def main():
    if not __debug__:
        raise RuntimeError("Enable assertions for this regression suite")
    if sys.argv[1:] == ["--peer"]:
        if not os.environ["P36_SCRATCH"].startswith("p36_"):
            raise ValueError("Missing scratch database")
        asyncio.run(run(True), loop_factory=asyncio.SelectorEventLoop)
        return
    url = urlsplit(os.environ["P36_PG_ADMIN_URL"])
    if url.hostname != "127.0.0.1" or url.path != "/postgres" or url.query:
        raise ValueError("Use a local PostgreSQL /postgres maintenance URL without parameters")
    name = "p36_" + uuid4().hex
    scratch = url._replace(path="/" + name).geturl()
    with psycopg.connect(url.geturl(), autocommit=True) as admin, TemporaryDirectory() as tmp:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            os.environ.update(
                P36_SCRATCH=name,
                DATABASE_URL=scratch,
                CHECKPOINTER_URL=scratch,
                DATA_DIR=tmp,
                DEMO_MODE="true",
                SSO_ENABLED="false",
                ALLOW_PASSWORD_LOGIN="true",
                COOKIE_SECURE="false",
                ADMIN_PASSWORD="",
                EMBEDDING_PROVIDER="disabled",
                ALLOW_EXTERNAL_QUERY="false",
                VERIFIER_PROVIDER="local",
                ROUTER_LLM_ENABLED="false",
                CHAT_RATE_LIMIT_QPM="1",
                CHAT_DAILY_QUOTA="0",
                LEASE_SECONDS="90",
            )
            asyncio.run(run(False), loop_factory=asyncio.SelectorEventLoop)
            print(
                "PASS PostgreSQL",
                admin.info.server_version,
                "upgrade, peer, quotas, leases, recovery, memory/delete, publication, guard",
            )
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


if __name__ == "__main__":
    main()
