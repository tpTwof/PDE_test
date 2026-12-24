"""Offline API integration checks against a disposable store."""

import io
import os
import re
import tempfile
from pathlib import Path
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient

from backend import main
from backend.config.paths import knowledge_dir
from backend.domain.documents import cid
from backend.infra.database import documents as lib
from tests.evaluation.evaluate import ask, login


def verify(c):
    page = c.get("/")
    assert page.status_code == 200, page.text
    assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    assert any(path.endswith(".js") for path in assets)
    assert any(path.endswith(".css") for path in assets)
    for path in assets:
        assert c.get(path).status_code == 200, path
    assert c.get("/api/v1/auth/me").status_code == 401
    assert (
        c.post(
            "/api/v1/auth/login",
            json={"username": "x", "password": "x"},
            headers={"Origin": "https://example.org"},
        ).status_code
        == 403
    )
    login(c, "employee")
    assert (
        c.post(
            "/api/v1/chat/stream", json={"question": "报销", "role": "finance"}
        ).status_code
        == 422
    )
    assert c.get("/api/v1/admin/documents").status_code == 403
    start, parts, _ = ask(c, "我上个月那笔报销到账了吗？")
    assert parts[0]["status"] == "unsupported"
    assert c.get("/api/v1/turns/" + start["turn_id"] + "/trace").status_code == 403
    with TestClientNoLifespan() as finance:
        login(finance, "finance")
        start, parts, _ = ask(finance, "费用报销台账首表的申请岗位是什么？")
        assert "出纳" in parts[0]["text"]
        url = "/api/v1/sources/" + parts[0]["sources"][0]["source_id"]
        assert finance.get(url).status_code == 200 and c.get(url).status_code == 404
        history = "/api/v1/conversations"
        detail = history + "/" + start["conversation_id"]
        assert finance.get(detail).json()[0]["parts"] == parts
        assert c.get(detail).status_code == 404
        assert c.patch(detail, json={"title": "test"}).status_code == 404
        assert c.delete(detail).status_code == 404
        assert finance.patch(detail, json={"title": "  "}).status_code == 422
        assert finance.patch(detail, json={"title": "台账"}).status_code == 204
        assert finance.get(history).json()[0]["title"] == "台账"
        assert (
            c.post(
                "/api/v1/chat/stream",
                json={"question": "申请", "conversation_id": start["conversation_id"]},
            ).status_code
            == 404
        )
        login(c, "admin")
        base = "/api/v1/admin/documents"
        docs = c.get(base).json()
        assert len(docs) == 45
        old = next(d for d in docs if d["document_no"] == "CWB-2026-0035")
        link = base + "/" + old["document_id"]
        policy = {"roles": [], "allow_generation": False, "allow_embedding": False}
        assert c.put(link + "/policy", json=policy).json()["state"] == "active"
        assert finance.get(detail).status_code == 404
        assert finance.get(url).status_code == 404
        assert (
            finance.get("/api/v1/turns/" + start["turn_id"] + "/trace").status_code
            == 404
        )
        policy["roles"] = ["finance"]
        assert finance.delete(detail).status_code == 204
        assert finance.get(history).json() == []
        assert c.put(link + "/policy", json=policy).status_code == 200
        assert finance.get(url).status_code == 404

        def job(res, state="succeeded"):
            assert res.status_code == 202, res.text
            result = c.get("/api/v1/admin/jobs/" + res.json()["job_id"]).json()
            assert result["state"] == state, result
            return result

        data = {
            "department": "finance",
            "document_no": old["document_no"],
            "version": "V1.1",
        }
        p = next(knowledge_dir("finance", "财务部").glob("*报销*台账*docx"))
        doc = Document(p)
        next(p for p in doc.paragraphs if p.text.startswith("版本")).text = "版本：V1.1"
        doc.tables[0].cell(1, 2).text = "测试专员"
        raw = io.BytesIO()
        doc.save(raw)
        files = {"file": (p.name, raw.getvalue())}
        new = job(c.post(base, data=data, files=files))["document_id"]
        assert c.post(base, data=data, files=files).status_code == 409
        item = next(d for d in c.get(base).json() if d["document_id"] == new)
        assert item["state"] == "pending" and not any(item["policy"].values())
        newlink = base + "/" + new
        c.put(newlink + "/policy", json=policy).raise_for_status()
        rebuild = "/api/v1/admin/rebuild"
        job(c.post(rebuild, json={"department": "finance"}))
        start, parts, _ = ask(finance, "费用报销台账申请岗位？")
        assert "测试专员" in parts[0]["text"]
        source = "/api/v1/sources/" + parts[0]["sources"][0]["source_id"]
        for _ in range(2):
            assert c.delete(newlink).status_code == 204
        assert finance.get(source).status_code == 404
        with patch("backend.infra.vectorstore.chroma.build", side_effect=TimeoutError):
            job(c.post(rebuild, json={"department": "finance"}), "failed")
        assert ask(finance, "费用报销台账申请岗位？")[1][0]["status"] == "no_evidence"
    d = next(d for d in lib.docs.values() if d["document_no"] == "RLZY-2026-0034")
    d["vector"] = True
    with (
        patch.dict(
            os.environ, KB_CLOUD="1", DEEPSEEK_API_KEY="fake", DASHSCOPE_API_KEY="fake"
        ),
        patch("backend.infra.vectorstore.chroma.vector", side_effect=TimeoutError),
        patch("backend.infra.llm.deepseek.generate", side_effect=TimeoutError),
    ):
        p = ask(c, "两江考勤手册原始记录至少保存多久？")[1][0]
        assert p["status"] == "evidence_only" and p["reasons"] == [
            "embedding_timeout",
            "generation_timeout",
        ], p
    hit = cid(d, 3)
    with (
        patch("backend.config.settings.embedding_enabled", return_value=True),
        patch("backend.infra.vectorstore.chroma.vector", return_value=[hit]),
    ):
        start, parts, _ = ask(c, "两江考勤手册申请？")
        assert parts[0]["mode"] == "hybrid"
        h = c.get("/api/v1/turns/" + start["turn_id"] + "/trace").json()["parts"][0][
            "hits"
        ][0]
        assert h["cited"] and h["vector_rank"] == h["bm25_rank"] == h["fused_rank"] == 1
    assert c.post("/api/v1/auth/logout").status_code == 204
    assert c.get("/api/v1/auth/me").status_code == 401
    print("Integration checks passed")


from contextlib import contextmanager


@contextmanager
def TestClientNoLifespan():
    c = TestClient(main.app)
    try:
        yield c
    finally:
        c.close()


if __name__ == "__main__":
    os.environ["KB_CLOUD"] = "0"
    with tempfile.TemporaryDirectory() as tmp:
        lib.DATA = Path(tmp)
        with TestClient(main.app) as client:
            verify(client)
