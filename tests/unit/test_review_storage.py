from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import inspect, text

from backend.chat.schema import ChatRequest
from backend.conversation import repository as repo
from backend.core.database import build_engine, ensure_schema, exclusive_instance
from backend.core.exceptions import Failure
from backend.core.schema import new_id
from scripts.migrate_sqlite_to_pg import migrate


def test_exclusive_recovery_and_old_source(tmp_path):
    source = f"sqlite:///{tmp_path / 'old.sqlite'}"
    target = f"sqlite:///{tmp_path / 'new.sqlite'}"
    engine = build_engine(source)
    with exclusive_instance(engine), pytest.raises(RuntimeError), exclusive_instance(engine):
        pytest.fail("second instance entered recovery")
    with exclusive_instance(engine):
        ensure_schema(engine)
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE memory_summaries"))
            conn.execute(text("DROP INDEX uq_document_published"))
            for name in ("applicability", "policy", "effective_policy", "state", "updated_at"):
                conn.execute(text(f"ALTER TABLE versions DROP COLUMN {name}"))
            conn.execute(text("ALTER TABLE turns DROP COLUMN question"))
            conn.execute(
                text(
                    "INSERT INTO turns (turn_id,conversation_id,user_id,request_hash,"
                    "idempotency_key,created_at,refs) VALUES ('t','c','u','h','k','d','[]')"
                )
            )
        assert migrate(source, target)["turns"] == 1
        assert "question" not in {c["name"] for c in inspect(engine).get_columns("turns")}
        ensure_schema(engine)
        with engine.connect() as conn:
            assert conn.scalar(text("select question from turns")) == ""
    engine.dispose()


def test_concurrent_first_reservation(server):
    barrier = Barrier(2)
    key = new_id()

    def reserve():
        barrier.wait(timeout=5)
        try:
            return repo.reserve_turn("employee", ChatRequest(question="test"), key)
        except Failure as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve(), range(2)))
    assert results.count(409) == 1
    item = next(result for result in results if result != 409)
    assert repo.cancel_turn(item)


def test_generation_toggle_invalidates_old_revision(monkeypatch, tmp_path):
    import sys

    from backend.core import database as storage
    from backend.knowledge_base.model import Version
    from scripts import set_external_generation

    engine = build_engine(f"sqlite:///{tmp_path / 'isolated.sqlite'}")
    monkeypatch.setattr(storage, "engine", engine)
    ensure_schema(engine)
    try:
        with storage.database(write=True) as db:
            db.add(
                Version(
                    version_id="v",
                    document_id="d",
                    kb_id="k",
                    document_no="doc",
                    title="t",
                    topic="topic",
                    kind="kind",
                    factory="f",
                    version="v1",
                    revision=2,
                    checksum="sum",
                    readers=["employees"],
                    can_generate_externally=True,
                )
            )
        monkeypatch.setattr(sys, "argv", ["set_external_generation", "--disable"])
        set_external_generation.main()
        set_external_generation.main()
        with storage.database() as db:
            doc = db.get(Version, "v")
            assert doc.revision == 3
            assert not doc.can_generate_externally
            assert not doc.effective_policy["can_generate_externally"]
    finally:
        engine.dispose()
