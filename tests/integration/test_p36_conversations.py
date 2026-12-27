"""Exercise bounded history queries without requiring production data."""

from types import SimpleNamespace

import pytest
from sqlalchemy import event

from backend.conversation import repository as repo
from backend.conversation import service
from backend.conversation.model import Record, Thread
from backend.core import database as storage
from backend.core.exceptions import Failure
from backend.knowledge_base.model import Fragment, Version


@pytest.fixture
def history(monkeypatch, tmp_path):
    engine = storage.build_engine(f"sqlite:///{tmp_path / 'history.sqlite'}")
    monkeypatch.setattr(storage, "engine", engine)
    storage.ensure_schema(engine)
    try:
        with storage.database(write=True) as db:
            db.add(
                Version(
                    version_id="v",
                    document_id="d",
                    kb_id="k",
                    document_no="n",
                    title="title",
                    topic="topic",
                    kind="kind",
                    factory="f",
                    version="v1",
                    revision=2,
                    checksum="c",
                    readers=["readers"],
                )
            )
            db.add(
                Fragment(evidence_id="e", version_id="v", location={"label": "l"}, original="text")
            )
            for i in range(140):
                cid = f"c{i:03}"
                db.add(
                    Thread(
                        conversation_id=cid,
                        user_id="u",
                        title=cid,
                        thread_id=cid,
                        updated_at="2026-01-01T00:00:00Z",
                        checkpoint_id="checkpoint",
                    )
                )
                for j in range(80 if i == 0 else 1):
                    tid = f"{cid}-{j:02}"
                    db.add(
                        Record(
                            turn_id=tid,
                            conversation_id=cid,
                            user_id="u",
                            request_hash="h",
                            idempotency_key=tid,
                            created_at="2026-01-01T00:00:00Z",
                            checkpoint_id=tid,
                            refs=[
                                {
                                    "evidence_id": "e",
                                    "version_id": "v",
                                    "revision": 1 if i % 2 else 2,
                                }
                            ],
                        )
                    )
        yield engine, SimpleNamespace(user=SimpleNamespace(user_id="u", group_ids=["readers"]))
    finally:
        engine.dispose()


def test_deep_page_filters_revoked_revisions_in_batches(history):
    engine, context = history
    queries = []

    @event.listens_for(engine, "before_cursor_execute")
    def count(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT"):
            queries.append(statement)

    page = service.list_conversations(context, 10, "c040")
    assert [item.conversation_id for item in page.items] == [f"c{i:03}" for i in range(38, 18, -2)]
    assert page.next_cursor == "c020"
    assert len(queries) == 6  # one cursor and one candidate batch, each with a single refs+ACL pair
    assert sum("JOIN versions" in s for s in queries) == 2
    tail = service.list_conversations(context, 10, page.next_cursor)
    assert tail.items[-1].conversation_id == "c000" and tail.next_cursor is None
    with pytest.raises(Failure) as denied:
        service.list_conversations(context, 10, "c041")
    assert denied.value.status == 422


def test_record_keyset_boundaries(history):
    _, context = history
    rows = repo.page_records("c000", "c000-60", 5)
    assert [r.turn_id for r in rows] == [f"c000-{j}" for j in range(61, 66)]
    assert repo.page_records("c000", "c000-79", 5) == []
    for cursor in ("missing", "c002-00"):
        with pytest.raises(Failure) as invalid:
            repo.page_records("c000", cursor, 5)
        assert invalid.value.status == 422
    with storage.database(write=True) as db:
        db.get(Record, "c000-00").refs = [{"evidence_id": "e", "version_id": "v", "revision": 1}]
    with pytest.raises(Failure) as revoked:
        service.authorize(context, "c000")
    assert revoked.value.status == 404
