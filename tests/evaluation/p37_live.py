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
    return bool(re.search(rf"(?<!\d){days}\s*个?\s*工作日", text))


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
            queries = resolve_plan(plan, *args)
            targets.extend(queries)
            return queries
        except PlanningError as exc:
            print("rejected synthetic plan", str(exc), flush=True)
            raise

    def matches_scope(expected, stage="申请"):
        return (
            len(targets) == len(expected)
            and all(
                q.base_query_id
                and q.constraints.table_no == 3
                and q.constraints.stage == stage
                and q.pinned_versions == {versions.get(q.constraints.factory): 1}
                for q in targets
            )
            and {versions.get(q.constraints.factory) for q in targets} == set(expected)
        )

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
        for case in ("click", "all", "exclude") if multi_turn else ("click", "type", "extra"):
            cid, part = ask("business", question="轮休作业手册表3的申请时限是多久？")
            ok.append(counts["RouterResult"] == 1 and counts["QueryPlanResult"] > 0)
            if "clarification" not in part:
                ok.append(False)
                continue
            c = part["clarification"]
            if case in ("all", "exclude"):
                _, answers = ask(
                    case,
                    multiple=True,
                    conversation_id=cid,
                    question="全部" if case == "all" else "除了青松工厂，其他的都查一下",
                )
                expected = {"synthetic-2": "4"}
                if case == "all":
                    expected["synthetic-1"] = "3"
                found = {}
                for result in answers:
                    cited = {x["version_id"] for x in result.get("citations", [])}
                    if result["status"] == "answered" and len(cited) == 1:
                        found[cited.pop()] = result["text"]
                ok.append(
                    len(answers) == len(expected)
                    and matches_scope(expected)
                    and found.keys() == expected.keys()
                    and all(_duration(found[key], value) for key, value in expected.items())
                )
                print(case, "versions", sorted(found), "pass", ok[-1], flush=True)
                continue
            opt = next(o for o in c["options"] if o["label"] == "青松工厂")
            data = {"question": opt["label"], "conversation_id": cid}
            if case == "click":
                data["selection"] = {"clarification_id": c["id"], "option_id": opt["id"]}
            if case == "extra":
                data["question"] += "，只查第2行"
            _, answer = ask(case, **data)
            ok.append(
                answer["status"] == "answered"
                and _duration(answer["text"], 3)
                and {x["version_id"] for x in answer["citations"]} == {"synthetic-1"}
                and not counts["RouterResult"]
                and bool(counts["QueryPlanResult"]) == (case == "extra")
            )
            if multi_turn:
                _, switched = ask("switch", question="那未标注工厂的呢？", conversation_id=cid)
                ok.append(
                    switched["status"] == "answered"
                    and matches_scope(["synthetic-2"])
                    and _duration(switched["text"], 4)
                    and {x["version_id"] for x in switched["citations"]} == {"synthetic-2"}
                )
                print("switch pass", ok[-1], flush=True)
                _, stage = ask("stage", question="那审批环节呢？", conversation_id=cid)
                ok.append(
                    stage["status"] == "answered"
                    and matches_scope(["synthetic-2"], "审批")
                    and _duration(stage["text"], 7)
                    and {x["version_id"] for x in stage["citations"]} == {"synthetic-2"}
                )
                print("stage pass", ok[-1], flush=True)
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
