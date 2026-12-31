"""Opt-in live model checks using only synthetic rows in a disposable SQLite instance."""

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient


def _duration(text, days):
    """Conservative check for one unambiguous deadline in the synthetic answer."""
    cleaned = re.sub(r"[\s*_]", "", text)
    number = r"[\d零一二两三四五六七八九十百]+"
    separator = r"(?:[.．至到~～—–/-]|或者?|、|和|及|点)"
    if re.search(rf"{number}个?(?:工作日)?{separator}{number}个?工作日", cleaned):
        return False
    if re.search(rf"{number}个?工作日{separator}{number}", cleaned):
        return False
    if re.search(r"(?:不(?:是|为|等于|应为)|并非|非|没有|无法确认)[^，。；！？]*工作日", cleaned):
        return False
    values = re.findall(rf"({number})个?工作日", cleaned)
    return bool(values) and set(values) <= {str(days), "零一二三四五六七八九"[days]}


def _matches_answers(parts, targets, versions, expected, stage="申请"):
    """Match each synthetic retrieval, rendered scope, duration and citation by part number."""
    if len(parts) != len(expected) or len(targets) != len(expected):
        return False
    by_no = {q.part_no: q for q in targets}
    if set(by_no) != set(range(1, len(parts) + 1)):
        return False
    row = {"申请": 2, "审批": 3}[stage]
    seen = set()
    for part in parts:
        q = by_no.get(part.get("part_no"))
        if not q or not q.base_query_id or part.get("status") != "answered":
            return False
        c = q.constraints
        version = versions.get(c.factory)
        if (
            version not in expected
            or version in seen
            or c.table_no != 3
            or c.stage != stage
            or c.row_no not in (None, row)
            or q.pinned_versions != {version: 1}
        ):
            return False
        text = part["text"]
        if len(parts) > 1 and (not q.scope_label or c.factory not in q.scope_label):
            return False
        if q.scope_label and not text.startswith(f"【{q.scope_label}】"):
            return False
        if any(label in text for label in versions if label != c.factory):
            return False
        if ("审批" if stage == "申请" else "申请") in text:
            return False
        if not _duration(text, expected[version]):
            return False
        citations = part.get("citations", [])
        if len(citations) != 1:
            return False
        citation = citations[0]
        location = citation.get("location", {})
        if (citation.get("version_id"), location.get("table_no"), location.get("row_no")) != (
            version,
            3,
            row,
        ):
            return False
        seen.add(version)
    return seen == set(expected)


def run(root, *, multi_turn=False):
    os.environ.update(
        DATA_DIR=root,
        DATABASE_URL=" ",
        CHECKPOINTER_URL=" ",
        DEMO_MODE="true",
        SSO_ENABLED="false",
        ALLOW_PASSWORD_LOGIN="true",
        ADMIN_PASSWORD="",
        TURN_TIMING_ENABLED="true",
        EMBEDDING_PROVIDER="disabled",
        RERANKER_ENABLED="false",
        VERIFIER_PROVIDER="deepseek",
    )
    from backend.chat.nodes import intent
    from backend.chat.planning import PlanningError, resolve_plan
    from backend.core import timing
    from backend.core.config import model_role, settings
    from backend.core.database import database, engine
    from backend.infrastructure import llm, verifier
    from backend.knowledge_base import service as knowledge
    from backend.knowledge_base.model import Fragment, Version
    from backend.main import app

    roles = [model_role(k) for k in ("router", "planner", "generation", "verifier")]
    if not (
        settings.allow_external_query
        and settings.query_plan_mode == "contract"
        and all(
            r.enabled and r.base_url == "https://api.deepseek.com" and r.is_external for r in roles
        )
    ):
        raise RuntimeError("Requires the development DeepSeek contract profile")
    print("contract", [r.model for r in roles], flush=True)
    counts = Counter()
    original = llm._get_client

    class Probe:
        def __init__(self, client):
            self.async_client = self
            self.client = client

        async def create(self, **kw):
            name = kw["tools"][0]["function"]["name"] if "tools" in kw else "Review"
            counts[name] += 1
            try:
                return await self.client.create(**kw)
            except Exception as exc:
                print(
                    name,
                    type(exc).__name__,
                    type(exc.__cause__).__name__,
                    getattr(exc, "status_code", None),
                    flush=True,
                )
                raise

    def wrap(**kw):
        return Probe(original(**kw).async_client)

    samples = []
    validations = Counter()
    targets = []

    def check_plan(plan, *args):
        try:
            return resolve_plan(plan, *args)
        except PlanningError as exc:
            print("rejected synthetic plan", str(exc), flush=True)
            raise

    retrieve = knowledge.retrieve_evidence

    def capture_target(ctx, query, **kwargs):
        targets.append(query)
        return retrieve(ctx, query, **kwargs)

    def metrics(kind, record):
        if kind == "turn_timing":
            first = next(
                (
                    s["end_ms"]
                    for s in record["spans"]
                    if s["name"] in ("delta_write", "part_write")
                ),
                None,
            )
            samples.append((first, record["elapsed_ms"]))
            for span in record["spans"]:
                if span["name"] == "structured_validation":
                    validations[span["schema"], span["repaired"]] += 1

    def ask(case, *, multiple=False, **body):
        counts.clear()
        targets.clear()
        started = perf_counter()
        frames = {}
        parts = []
        with client.stream(
            "POST",
            "/api/v1/turns",
            json=body,
            headers={"Idempotency-Key": uuid4().hex, "X-Chat-Stream-Version": "2"},
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    frames[event] = json.loads(line[6:])
                    if event == "part":
                        parts.append(frames[event])
        part = frames.get("part", {})
        if multi_turn:
            for q in targets:
                print(
                    "scope",
                    bool(q.base_query_id),
                    q.constraints.model_dump(exclude_none=True),
                    q.pinned_versions,
                    flush=True,
                )
            print(
                "synthetic answers",
                [(p["text"], [x["version_id"] for x in p.get("citations", [])]) for p in parts],
                flush=True,
            )
        print(
            case,
            dict(counts),
            part.get("status"),
            part.get("reason_code"),
            "ms",
            round((perf_counter() - started) * 1000),
            flush=True,
        )
        assert "done" in frames
        if not multiple:
            assert len(parts) == 1, (case, len(parts))
        return frames["start"]["conversation_id"], parts if multiple else part

    with (
        patch.object(timing, "_log", metrics),
        patch.object(intent, "resolve_plan", check_plan),
        patch.object(knowledge, "retrieve_evidence", capture_target),
        TestClient(app, headers={"origin": "http://testserver"}) as client,
        patch.object(llm, "_get_client", wrap),
        patch.object(verifier, "_get_client", wrap),
    ):
        accounts = dict(
            line.split() for line in (Path(root) / "accounts.txt").read_text().splitlines()
        )
        client.post(
            "/api/v1/auth/login", json={"username": "employee", "password": accounts["employee"]}
        ).raise_for_status()
        with database(write=True) as db:
            second = "未标工厂" if multi_turn else "蓝湖工厂"
            versions = {"青松工厂": "synthetic-1", second: "synthetic-2"}
            for i, factory in enumerate(("青松工厂", second), 1):
                key = f"synthetic-{i}"
                db.add(
                    Version(
                        version_id=key,
                        document_id=key,
                        kb_id="hr",
                        document_no=f"TEST-2026-000{i}",
                        title=f"{factory}轮休作业手册",
                        topic="轮休",
                        kind="作业手册",
                        factory=factory,
                        version="V1",
                        revision=1,
                        checksum=key,
                        readers=["employees"],
                        can_generate_externally=True,
                    )
                )
                db.add(
                    Fragment(
                        version_id=key,
                        evidence_id=key,
                        location={"label": "表 3 第 2 行", "table_no": 3, "row_no": 2},
                        table_no=3,
                        row_no=2,
                        original=f"事项：轮休\n环节：申请\n时限：{i + 2}个工作日",
                    )
                )
                if multi_turn:
                    db.add(
                        Fragment(
                            version_id=key,
                            evidence_id=key + "-review",
                            location={"label": "表 3 第 3 行", "table_no": 3, "row_no": 3},
                            table_no=3,
                            row_no=3,
                            original=f"事项：轮休\n环节：审批\n时限：{i + 5}个工作日",
                        )
                    )
        _, social = ask("social", question="你能提供哪些帮助？")
        ok = [social["status"] == "direct_reply" and counts == {"RouterResult": 1}]
        selections = {
            "all": "全部",
            "exclude": "除了青松工厂，其他的都查一下",
            "postfix": "青松工厂不用查",
            "postfix_long": "青松工厂不需要查",
        }
        for case in ("click", *selections) if multi_turn else ("click", "type", "extra"):
            cid, part = ask("business", question="轮休作业手册表3的申请时限是多久？")
            ok.append(counts["RouterResult"] == 1 and counts["QueryPlanResult"] > 0)
            if "clarification" not in part:
                ok.append(False)
                continue
            c = part["clarification"]
            if case in selections:
                _, answers = ask(
                    case,
                    multiple=True,
                    conversation_id=cid,
                    question=selections[case],
                )
                expected = {"synthetic-2": 4}
                if case == "all":
                    expected["synthetic-1"] = 3
                ok.append(_matches_answers(answers, targets, versions, expected))
                print(case, "pass", ok[-1], flush=True)
                continue
            opt = next(o for o in c["options"] if o["label"] == "青松工厂")
            data = {"question": opt["label"], "conversation_id": cid}
            if case == "click":
                data["selection"] = {"clarification_id": c["id"], "option_id": opt["id"]}
            if case == "extra":
                data["question"] += "，只查第2行"
            _, answer = ask(case, **data)
            ok.append(
                _matches_answers([answer], targets, versions, {"synthetic-1": 3})
                and (case != "extra" or targets[0].constraints.row_no == 2)
                and not counts["RouterResult"]
                and bool(counts["QueryPlanResult"]) == (case == "extra")
            )
            if multi_turn:
                _, switched = ask("switch", question="那未标注工厂的呢？", conversation_id=cid)
                ok.append(_matches_answers([switched], targets, versions, {"synthetic-2": 4}))
                print("switch pass", ok[-1], flush=True)
                _, stage = ask("stage", question="那审批环节呢？", conversation_id=cid)
                ok.append(_matches_answers([stage], targets, versions, {"synthetic-2": 7}, "审批"))
                print("stage pass", ok[-1], flush=True)
        if multi_turn:
            _, part = ask(
                "initial_exclusion", question="排除青松工厂，只查未标工厂轮休作业手册表3的申请时限"
            )
            refs = part.get("citations", [])
            ok.append(
                len(targets) == 1
                and targets[0].constraints.factory == second
                and targets[0].constraints.stage == "申请"
                and targets[0].constraints.table_no == 3
                and part.get("status") == "answered"
                and _duration(part["text"], 4)
                and "青松工厂" not in part["text"]
                and len(refs) == 1
                and refs[0]["version_id"] == versions[second]
                and refs[0]["location"]["table_no"] == 3
                and refs[0]["location"]["row_no"] == 2
            )
            print("initial_exclusion pass", ok[-1], flush=True)
            for factory, days in (("未标工厂", 7), ("青松工厂", 6)):
                _, parts = ask(
                    "paired",
                    multiple=True,
                    question=f"轮休作业手册表3，青松工厂的申请和{factory}的审批分别需要几个工作日？",
                )
                expected = {("青松工厂", "申请"): (2, 3), (factory, "审批"): (3, days)}
                by_no = {q.part_no: q.constraints for q in targets}
                for part in parts:
                    c = by_no.get(part.get("part_no"))
                    if not c or c.table_no != 3 or (c.factory, c.stage) not in expected:
                        continue
                    row, duration = expected[c.factory, c.stage]
                    citations = part.get("citations", [])
                    if len(citations) != 1 or part.get("status") != "answered":
                        continue
                    ref = citations[0]
                    loc = ref.get("location", {})
                    text = part["text"]
                    if (
                        ref["version_id"] == versions[c.factory]
                        and (loc.get("table_no"), loc.get("row_no")) == (3, row)
                        and _duration(text, duration)
                        and ("审批" if row == 2 else "申请") not in text
                        and not any(name in text for name in versions if name != c.factory)
                    ):
                        del expected[c.factory, c.stage]
                ok.append(len(parts) == len(targets) == 2 and not expected)
                print("paired", factory, "pass", ok[-1], flush=True)
    print("schemas and repairs", dict(validations))
    print("first/total ms", samples)
    engine.dispose()
    print("passed", sum(ok), "/", len(ok))
    if not all(ok):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-external", action="store_true", required=True)
    parser.add_argument("--multi-turn", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        run(tmp, multi_turn=args.multi_turn)
