import io
import time

from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.core.config import settings
from backend.core.database import database
from backend.knowledge_base.ingestion.parsers import DOCX
from backend.knowledge_base.model import (
    AdminIdempotency,
    Fragment,
    IndexJobRow,
    KnowledgeBaseRow,
    Version,
)


def _login_seeded(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (settings.data_dir / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200


def _make_docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for line in lines:
        if line.startswith("第") and "章" in line:
            doc.add_heading(line, level=1)
        else:
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _create_hr_kb_admin(server: TestClient, username: str) -> None:
    server.cookies.clear()
    _login_seeded(server, "admin")
    inv = server.post("/api/v1/admin/invitations", json={"department_id": "hr"}).json()
    server.cookies.clear()
    reg = server.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "display_name": f"知识管理员-{username}",
            "password": "Password123!",
            "invitation_code": inv["code"],
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["user"]["user_id"]

    server.cookies.clear()
    _login_seeded(server, "admin")
    users = server.get("/api/v1/admin/users?limit=100").json()["items"]
    target = next(u for u in users if u["user_id"] == user_id)
    r = server.patch(
        f"/api/v1/admin/users/{user_id}",
        headers={"X-Revision": str(target["revision"])},
        json={
            "roles": [
                {"role": "employee"},
                {"role": "knowledge_admin", "scope_id": "hr"},
            ]
        },
    )
    assert r.status_code == 200

    server.cookies.clear()
    assert (
        server.post(
            "/api/v1/auth/login", json={"username": username, "password": "Password123!"}
        ).status_code
        == 200
    )


def _wait_job(server: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = server.get(f"/api/v1/admin/jobs/{job_id}")
        assert r.status_code == 200
        job = r.json()
        if job["state"] in ("succeeded", "failed"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish in time")


def test_knowledge_ingest_draft_preview_and_guards(server: TestClient) -> None:
    _create_hr_kb_admin(server, "kb_hr_m3")

    # 1. List managed KBs -> only hr
    kbs = server.get("/api/v1/admin/knowledge-bases")
    assert kbs.status_code == 200
    assert [k["kb_id"] for k in kbs.json()["items"]] == ["hr"]

    # Forbidden to list finance versions
    assert server.get("/api/v1/admin/knowledge-bases/finance/versions").status_code == 403

    # 2. Reject non-DOCX with 415
    bad_upload = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m3-bad-type"},
        files={"file": ("note.txt", b"plain text", "text/plain")},
        data={
            "document_no": "RLZY-2026-9901",
            "version": "V1.0",
            "title": "测试制度",
            "applicability": "全体员工",
        },
    )
    assert bad_upload.status_code == 415

    # 3. Upload valid DOCX -> 202 IndexJob -> poll to succeeded -> draft with empty policy
    docx_bytes = _make_docx_bytes(
        [
            "第1章 总则",
            "本制度适用于全公司正式员工的弹性考勤管理，核心工作时间为上午十点至下午四点。",
            "第2章 申请流程",
            "员工需提前三个工作日在系统提交弹性考勤申请，由直属主管审批。",
        ]
    )
    r_up = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m3-upload-1"},
        files={"file": ("flex.docx", docx_bytes, DOCX)},
        data={
            "document_no": "RLZY-2026-9901",
            "version": "V1.0",
            "title": "弹性考勤管理办法",
            "applicability": "全公司正式员工",
        },
    )
    assert r_up.status_code == 202
    job = r_up.json()
    assert job["kind"] == "ingest"
    version_id = job["version_id"]

    # Idempotent replay returns same job_id; different payload with same key -> 409
    r_replay = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m3-upload-1"},
        files={"file": ("flex.docx", docx_bytes, DOCX)},
        data={
            "document_no": "RLZY-2026-9901",
            "version": "V1.0",
            "title": "弹性考勤管理办法",
            "applicability": "全公司正式员工",
        },
    )
    assert r_replay.status_code == 202
    assert r_replay.json()["job_id"] == job["job_id"]

    r_conflict = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m3-upload-1"},
        files={"file": ("flex.docx", docx_bytes, DOCX)},
        data={
            "document_no": "RLZY-2026-9901",
            "version": "V1.0",
            "title": "不同标题",
            "applicability": "全公司正式员工",
        },
    )
    assert r_conflict.status_code == 409

    # Poll until succeeded
    done = _wait_job(server, job["job_id"])
    assert done["state"] == "succeeded", done

    # Version is now draft, default no readers and external flags disabled
    ver_resp = server.get(f"/api/v1/admin/versions/{version_id}")
    assert ver_resp.status_code == 200
    ver = ver_resp.json()
    assert ver["state"] == "draft"
    assert ver["revision"] == 2
    assert ver["policy"]["reader_group_ids"] == []
    assert ver["effective_policy"]["reader_group_ids"] == []
    assert ver["policy"]["can_embed_externally"] is False
    assert ver["policy"]["can_generate_externally"] is False

    # Filter list by document_no and state
    listed = server.get(
        "/api/v1/admin/knowledge-bases/hr/versions?document_no=RLZY-2026-9901&state=draft"
    )
    assert listed.status_code == 200
    assert [v["version_id"] for v in listed.json()["items"]] == [version_id]

    # Duplicate version tag with new idempotency key -> 409
    r_dup = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m3-upload-dup"},
        files={"file": ("flex.docx", docx_bytes, DOCX)},
        data={
            "document_no": "RLZY-2026-9901",
            "version": "V1.0",
            "title": "弹性考勤管理办法",
            "applicability": "全公司正式员工",
        },
    )
    assert r_dup.status_code == 409

    # 4. Draft evidence preview succeeds for reviewer group, fails 403 when removed from reviewers
    ev = server.get(f"/api/v1/admin/versions/{version_id}/evidence")
    assert ev.status_code == 200
    assert len(ev.json()["items"]) >= 2

    with database(write=True) as db:
        kb = db.get(KnowledgeBaseRow, "hr")
        assert kb is not None
        orig_reviewers = list(kb.reviewer_group_ids)
        kb.reviewer_group_ids = ["special-review-only"]
    try:
        assert server.get(f"/api/v1/admin/versions/{version_id}/evidence").status_code == 403
    finally:
        with database(write=True) as db:
            kb = db.get(KnowledgeBaseRow, "hr")
            assert kb is not None
            kb.reviewer_group_ids = orig_reviewers
            vids = list(
                db.scalars(
                    select(Version.version_id).where(Version.document_no == "RLZY-2026-9901")
                )
            )
            if vids:
                db.execute(delete(Fragment).where(Fragment.version_id.in_(vids)))
                db.execute(delete(IndexJobRow).where(IndexJobRow.version_id.in_(vids)))
                db.execute(delete(Version).where(Version.version_id.in_(vids)))
            db.execute(
                delete(AdminIdempotency).where(AdminIdempotency.idempotency_key.like("m3-%"))
            )
