import io
import json
import time

from docx import Document
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.core.config import settings
from backend.core.database import database
from backend.knowledge_base import repository as kb_repo
from backend.knowledge_base.ingestion.jobs import run_index_job
from backend.knowledge_base.ingestion.parsers import DOCX
from backend.knowledge_base.model import AdminIdempotency, Fragment, IndexJobRow, Version


def _login_seeded(client: TestClient, username: str) -> None:
    accounts = dict(
        line.split() for line in (settings.data_dir / "accounts.txt").read_text().splitlines()
    )
    r = client.post(
        "/api/v1/auth/login", json={"username": username, "password": accounts[username]}
    )
    assert r.status_code == 200


def _make_docx(lines: list[str]) -> bytes:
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
    assert (
        server.patch(
            f"/api/v1/admin/users/{user_id}",
            headers={"X-Revision": str(target["revision"])},
            json={
                "roles": [
                    {"role": "employee"},
                    {"role": "knowledge_admin", "scope_id": "hr"},
                ]
            },
        ).status_code
        == 200
    )


def _login_user(server: TestClient, username: str) -> None:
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
    raise AssertionError(f"Job {job_id} timed out")


def _ask_sse(server: TestClient, question: str, key: str) -> list[dict]:
    r = server.post(
        "/api/v1/turns",
        headers={"Idempotency-Key": key},
        json={"question": question},
    )
    assert r.status_code == 200
    parts: list[dict] = []
    event = ""
    for line in r.text.splitlines():
        if line.startswith("event: "):
            event = line[7:].strip()
        elif line.startswith("data: ") and event == "part":
            parts.append(json.loads(line[6:]))
    return parts


def test_policy_tighten_widen_atomic_publish_conflict_and_retire(server: TestClient) -> None:
    admin_name = "kb_hr_m4"
    _create_hr_kb_admin(server, admin_name)
    _login_user(server, admin_name)

    doc_no = "RLZY-2026-9950"
    v1_docx = _make_docx(
        [
            "第1章 弹性工时",
            "星辰园区弹性工时每日核心在岗时段为上午十点至下午三点，每月最多申请五次。",
        ]
    )
    up1 = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m4-up-v1"},
        files={"file": ("v1.docx", v1_docx, DOCX)},
        data={
            "document_no": doc_no,
            "version": "V1.0",
            "title": "星辰园区弹性工时规定",
            "applicability": "全体正式员工",
        },
    )
    assert up1.status_code == 202
    v1_id = up1.json()["version_id"]
    assert _wait_job(server, up1.json()["job_id"])["state"] == "succeeded"

    # 1. Set draft policy and publish V1.0
    v1 = server.get(f"/api/v1/admin/versions/{v1_id}").json()
    pol1 = server.put(
        f"/api/v1/admin/versions/{v1_id}/policy",
        headers={"X-Revision": str(v1["revision"])},
        json={
            "reader_group_ids": ["employees", "hr"],
            "can_embed_externally": False,
            "can_generate_externally": False,
        },
    )
    assert pol1.status_code == 200
    v1 = pol1.json()
    assert v1["policy"]["reader_group_ids"] == ["employees", "hr"]
    assert v1["effective_policy"]["reader_group_ids"] == []

    pub1 = server.post(
        f"/api/v1/admin/versions/{v1_id}/publications",
        headers={"X-Revision": str(v1["revision"]), "Idempotency-Key": "m4-pub-v1"},
    )
    assert pub1.status_code == 202
    assert _wait_job(server, pub1.json()["job_id"])["state"] == "succeeded"

    v1 = server.get(f"/api/v1/admin/versions/{v1_id}").json()
    assert v1["state"] == "published"
    assert v1["effective_policy"]["reader_group_ids"] == ["employees", "hr"]

    # 2. Employee can query V1.0 and open citation
    server.cookies.clear()
    _login_seeded(server, "employee")
    parts = _ask_sse(server, f"按 {doc_no}，星辰园区弹性工时核心在岗时段是什么？", "m4-ask-v1")
    assert parts and parts[0]["citations"]
    cit_v1 = parts[0]["citations"][0]["citation_id"]
    assert server.get(f"/api/v1/citations/{cit_v1}").status_code == 200

    # 3. Tighten policy on published V1.0 -> immediate effect without republish
    _login_user(server, admin_name)
    tight = server.put(
        f"/api/v1/admin/versions/{v1_id}/policy",
        headers={"X-Revision": str(v1["revision"])},
        json={
            "reader_group_ids": ["hr"],
            "can_embed_externally": False,
            "can_generate_externally": False,
        },
    )
    assert tight.status_code == 200
    v1 = tight.json()
    assert v1["effective_policy"]["reader_group_ids"] == ["hr"]

    server.cookies.clear()
    _login_seeded(server, "employee")
    assert server.get(f"/api/v1/citations/{cit_v1}").status_code == 404

    # 4. Widen policy on published V1.0 -> pending until publish
    _login_user(server, admin_name)
    widen = server.put(
        f"/api/v1/admin/versions/{v1_id}/policy",
        headers={"X-Revision": str(v1["revision"])},
        json={
            "reader_group_ids": ["employees", "hr"],
            "can_embed_externally": False,
            "can_generate_externally": False,
        },
    )
    assert widen.status_code == 200
    v1 = widen.json()
    assert v1["policy"]["reader_group_ids"] == ["employees", "hr"]
    assert v1["effective_policy"]["reader_group_ids"] == ["hr"]

    # 5. Upload V2.0 -> publish -> atomically retires V1.0; retired V1.0 cannot be republished
    v2_docx = _make_docx(
        [
            "第1章 弹性工时",
            "星辰园区弹性工时新版规定每日核心在岗时段为上午十点至下午四点，每月最多申请八次。",
        ]
    )
    up2 = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m4-up-v2"},
        files={"file": ("v2.docx", v2_docx, DOCX)},
        data={
            "document_no": doc_no,
            "version": "V2.0",
            "title": "星辰园区弹性工时规定",
            "applicability": "全体正式员工",
        },
    )
    assert up2.status_code == 202
    v2_id = up2.json()["version_id"]
    assert _wait_job(server, up2.json()["job_id"])["state"] == "succeeded"

    v2 = server.get(f"/api/v1/admin/versions/{v2_id}").json()
    v2 = server.put(
        f"/api/v1/admin/versions/{v2_id}/policy",
        headers={"X-Revision": str(v2["revision"])},
        json={
            "reader_group_ids": ["employees", "hr"],
            "can_embed_externally": False,
            "can_generate_externally": False,
        },
    ).json()
    pub2 = server.post(
        f"/api/v1/admin/versions/{v2_id}/publications",
        headers={"X-Revision": str(v2["revision"]), "Idempotency-Key": "m4-pub-v2"},
    )
    assert pub2.status_code == 202
    assert _wait_job(server, pub2.json()["job_id"])["state"] == "succeeded"

    v1_after = server.get(f"/api/v1/admin/versions/{v1_id}").json()
    v2_after = server.get(f"/api/v1/admin/versions/{v2_id}").json()
    assert v1_after["state"] == "retired"
    assert v2_after["state"] == "published"

    # Retired version cannot be published again
    assert (
        server.post(
            f"/api/v1/admin/versions/{v1_id}/publications",
            headers={"X-Revision": str(v1_after["revision"]), "Idempotency-Key": "m4-pub-retired"},
        ).status_code
        == 409
    )

    # 6. Concurrent publish conflict keeps draft and preserves currently published V2.0
    v3_docx = _make_docx(
        [
            "第1章 弹性工时",
            "星辰园区弹性工时草案三版测试内容，验证并发冲突时不覆盖旧生效版。",
        ]
    )
    up3 = server.post(
        "/api/v1/admin/knowledge-bases/hr/versions",
        headers={"Idempotency-Key": "m4-up-v3"},
        files={"file": ("v3.docx", v3_docx, DOCX)},
        data={
            "document_no": doc_no,
            "version": "V3.0",
            "title": "星辰园区弹性工时规定",
            "applicability": "全体正式员工",
        },
    )
    assert up3.status_code == 202
    v3_id = up3.json()["version_id"]
    assert _wait_job(server, up3.json()["job_id"])["state"] == "succeeded"

    v3 = server.get(f"/api/v1/admin/versions/{v3_id}").json()
    # Queue a publish job without background execution, then mutate V2.0 before running it
    me_admin = server.get("/api/v1/auth/me").json()
    from backend.auth.schema import RequestContext, UserResponse

    admin_ctx = RequestContext(
        request_id="req-conflict-test",
        user=UserResponse.model_validate(me_admin),
        sid="test",
        can_send_query_externally=False,
    )
    queued_job, is_new = kb_repo.create_publish_job(
        admin_ctx, v3_id, v3["revision"], "m4-conflict-pub-v3"
    )
    assert is_new

    # Mutate V2.0 policy (bumps V2.0 revision) before V3.0 job executes
    v2_bumped = server.put(
        f"/api/v1/admin/versions/{v2_id}/policy",
        headers={"X-Revision": str(v2_after["revision"])},
        json={
            "reader_group_ids": ["employees", "hr"],
            "can_embed_externally": False,
            "can_generate_externally": False,
        },
    )
    assert v2_bumped.status_code == 200
    v2_after = v2_bumped.json()

    conflict_result = run_index_job(queued_job.job_id)
    assert conflict_result.state == "failed"
    assert conflict_result.error is not None and conflict_result.error.code == "conflict"
    assert server.get(f"/api/v1/admin/versions/{v3_id}").json()["state"] == "draft"
    assert server.get(f"/api/v1/admin/versions/{v2_id}").json()["state"] == "published"

    # 7. Retire V2.0 immediately blocks citation preview and retrieval
    server.cookies.clear()
    _login_seeded(server, "employee")
    parts2 = _ask_sse(server, f"按 {doc_no}，星辰园区弹性工时新版规定核心在岗时段？", "m4-ask-v2")
    assert parts2 and parts2[0]["citations"]
    cit_v2 = parts2[0]["citations"][0]["citation_id"]
    assert server.get(f"/api/v1/citations/{cit_v2}").status_code == 200

    _login_user(server, admin_name)
    del_resp = server.delete(
        f"/api/v1/admin/versions/{v2_id}",
        headers={"X-Revision": str(v2_after["revision"])},
    )
    assert del_resp.status_code == 204
    assert server.get(f"/api/v1/admin/versions/{v2_id}").json()["state"] == "retired"

    server.cookies.clear()
    _login_seeded(server, "employee")
    assert server.get(f"/api/v1/citations/{cit_v2}").status_code == 404

    with database(write=True) as db:
        vids = list(db.scalars(select(Version.version_id).where(Version.document_no == doc_no)))
        if vids:
            db.execute(delete(Fragment).where(Fragment.version_id.in_(vids)))
            db.execute(delete(IndexJobRow).where(IndexJobRow.version_id.in_(vids)))
            db.execute(delete(Version).where(Version.version_id.in_(vids)))
        db.execute(delete(AdminIdempotency).where(AdminIdempotency.idempotency_key.like("m4-%")))
