"""50 fixed local acceptance cases. Run against an unmodified demo database."""

import json
import os
import statistics
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend import main
from backend.agent import query
from backend.document import crud as repository
from backend.rag.model import cid

A = "RLZY-2026-0034"
B = "RLZY-2026-0029"
C = "CWB-2026-0033"
D = "CWB-2026-0035"
truth = {
    A: "薪酬专员3 培训主管2 员工关系专员3 员工关系专员4 绩效专员1 薪酬专员3",
    B: "绩效专员2 招聘主管3 员工关系专员2 薪酬专员5 HRBP2 薪酬专员4",
    C: "审计专员4 财务分析师4 出纳3 审计专员2 成本会计1 财务分析师5",
    D: "出纳4 税务专员3 成本会计5 财务分析师1 审计专员4 财务经理4",
}
phases = ["申请", "受理", "审核", "执行", "验证", "归档"]
cases = []


def add(group, q, *expect, role="test", follow=False, oral=False):
    cases.append((group, q, expect, role, follow, oral))


for group, one, two in [("人事", A, B), ("财务", C, D)]:
    for i, phase in enumerate(phases):
        add(group, f"按{one}首张表，{phase}环节的责任岗位和时限是？", (one, i))
    for i in [0, 1, 3, 5]:
        add(
            group,
            f"{two} 第1章表1的{phases[i]}由谁负责？",
            (two, i),
            role="finance" if two == D else "test",
        )
for q, no, i in [
    ("两江那边打卡的事，第一步找谁？", A, 0),
    ("未标工厂的出勤手册，第二步谁管？", B, 1),
    ("按两江版，补卡到第三步谁来处理？", A, 2),
    ("未标工厂的考勤，最后一步谁来办？", B, 5),
    ("两江工厂签到流程，第四步要几天？", A, 3),
    ("我替公司垫了钱，第一步交给谁办，几天能办完？", C, 0),
    ("报账起步找谁？", C, 0),
    ("发票报销到第二步得等几天？", C, 1),
    ("报销走到第三步是谁管？", C, 2),
    ("差旅费最后一步要等多久？", C, 5),
]:
    add("财务" if no == C else "人事", q, (no, i), oral=True)
for i in [0, 1, 2, 3, 5]:
    if i % 2:
        add(
            "跨库", f"报销指引与未标工厂的考勤手册，{phases[i]}谁负责？", (C, i), (B, i)
        )
    else:
        add(
            "跨库",
            f"两江版考勤手册和报销工作指引的{phases[i]}时限各是多少？",
            (A, i),
            (C, i),
        )
add("多轮", "考勤作业手册里的申请要多久？", "clarify")
add("多轮", "两江工厂版", (A, 0), follow=True)
add("多轮", "换成未标工厂的那份呢？", (B, 0), follow=True)
add("多轮", "考勤作业手册的执行时限？", "clarify")
add("多轮", "未标工厂版", (B, 3), follow=True)
for q in [
    "费用报销台账首表的申请岗位是什么？",
    "CWB-2026-0035 受理要多久？",
    "考勤台账申请谁负责？",
    "考勤工作指引审核谁负责？",
    "费用报销作业手册归档要多久？",
]:
    add("权限", q, "no_evidence")
for q in [
    "下周班车几点发车？",
    "图书馆开放到几点？",
    "公司宠物政策是什么？",
    "第99章考勤手册的申请人是谁？",
    "报销指引表999审核人是谁？",
]:
    add("无依据", q, "no_evidence")


def ask(c, q, conv=None):
    body = {"question": q}
    if conv:
        body["conversation_id"] = conv
    t = time.perf_counter()
    res = c.post("/api/v1/chat/stream", json=body)
    elapsed = round((time.perf_counter() - t) * 1000)
    events = [
        json.loads(line[6:])
        for line in res.text.splitlines()
        if line.startswith("data: ")
    ]
    start = events[0]
    parts = events[-1]["parts"]
    for p in parts:
        assert (
            "".join(e["text"] for e in events[1:-1] if e["part"] == p["part"])
            == p["text"]
        )
    return start, parts, elapsed


def login(c, role):
    res = c.post(
        "/api/v1/auth/login",
        json={
            "username": "demo_" + role,
            "password": os.getenv("KB_PASSWORD_" + role.upper(), "Yuxing2026!"),
        },
    )
    assert res.status_code == 200, res.text


def run(c):
    records = []
    last = None
    conv = None
    for group, q, expected, role, follow, oral in cases:
        if role != last:
            login(c, role)
            last = role
        start, parts, ms = ask(c, q, conv if follow else None)
        conv = start["conversation_id"]
        trace = c.get("/api/v1/turns/" + start["turn_id"] + "/trace").json()["parts"]
        ok = len(parts) == len(expected)
        gold = []
        for p, e, t in zip(parts, expected, trace):
            if isinstance(e, str):
                ok &= p["status"] == e and not p["sources"]
                if group == "权限":
                    ok &= not t["hits"] and p["text"] == query.EMPTY
                continue
            no, i = e
            doc = next(
                d
                for d in repository.docs.values()
                if d["document_no"] == no and d["state"] == "active"
            )
            idx = next(
                j
                for j, r in enumerate(repository.chunks[doc["document_id"]])
                if r["location"] == f"表1第{i + 1}条数据"
            )
            gold.append(cid(doc, idx))
            label = truth[no].split()[i]
            src = p["sources"][0] if p["sources"] else {}
            ok &= (
                p["status"] == "answered"
                and label[:-1] in p["text"]
                and label[-1] + " 个工作日" in p["text"]
                and src.get("document_no") == no
                and src.get("location") == f"表1第{i + 1}条数据"
            )
            if src:
                original = c.get("/api/v1/sources/" + src["source_id"]).json()[
                    "original"
                ]
                ok &= label[:-1] in original and label[-1] + "工作日" in original
        if not ok:
            print("FAIL", q, [p["text"] for p in parts])
        records.append(
            {
                "group": group,
                "role": role,
                "question": q,
                "expected": expected,
                "gold": gold,
                "oral": oral,
                "passed": ok,
                "ms": ms,
                "parts": parts,
                "trace": trace,
            }
        )
    assert len(records) == 50
    Path("tests/outputs").mkdir(parents=True, exist_ok=True)
    Path("tests/outputs/results.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf8"
    )
    for group in ["人事", "财务", "跨库", "多轮", "权限", "无依据"]:
        rows = [r for r in records if r["group"] == group]
        print(group, sum(r["passed"] for r in rows), len(rows))
    for sample in [records[:30], [r for r in records if r["oral"]]]:
        for key in ["bm25_rank", "vector_rank", "fused_rank"]:
            print(
                key,
                sum(
                    (key == "bm25_rank" or r["parts"][0]["mode"] == "hybrid")
                    and any(
                        h["chunk_id"] in r["gold"] and h.get(key, 99) <= 3
                        for h in r["trace"][0]["hits"]
                    )
                    for r in sample
                ),
                len(sample),
            )
    print("full response median ms", statistics.median(r["ms"] for r in records))
    assert all(r["passed"] for r in records)


if __name__ == "__main__":
    with TestClient(main.app) as client:
        run(client)
