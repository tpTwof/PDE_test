"""Offline evaluation runner for P2 (acceptance, 3-channel Hit@3 comparison, concurrency)."""

import json
import math
import os
import statistics
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from itertools import cycle, islice
from time import perf_counter
from typing import Literal

from fastapi.testclient import TestClient

if __name__ == "__main__":
    if "backend.core.config" in sys.modules:
        raise RuntimeError("Run in a fresh CLI process")
    _sandbox = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    os.environ.update(
        DATA_DIR=_sandbox.name,
        DATABASE_URL=" ",
        CHECKPOINTER_URL=" ",
        DEMO_MODE="true",
        SSO_ENABLED="false",
        ADMIN_PASSWORD="",
        ALLOW_PASSWORD_LOGIN="true",
        COOKIE_SECURE="false",
        ROUTER_LLM_ENABLED="false",
        ALLOW_EXTERNAL_QUERY="false",
        EMBEDDING_PROVIDER="local",
    )

from backend.auth.schema import RequestContext, RoleAssignment, UserResponse
from backend.chat.nodes.intent import extract_constraints
from backend.chat.schema import Subquery
from backend.core.schema import new_id
from backend.knowledge_base import service as knowledge

from .dataset import EvaluationCase, EvaluationResult, ExpectedAnswer, build_cases

API = "/api/v1"


def _parse_sse(raw: str) -> tuple[dict, list[dict], dict]:
    frames = raw.strip().split("\n\n")
    events = [(f.splitlines()[0][7:], json.loads(f.splitlines()[1][6:])) for f in frames]
    if [name for name, _ in events] != ["start", *(["part"] * (len(events) - 2)), "done"]:
        raise ValueError("Incomplete turn")
    start = events[0][1]
    done = events[-1][1]
    parts = [data for name, data in events[1:-1] if name == "part"]
    if done["turn_id"] != start["turn_id"] or done["part_count"] != len(parts) or not parts:
        raise ValueError("Inconsistent turn")
    return start, parts, done


def _user_context(user_id: str) -> RequestContext:
    groups = ["employees"]
    if user_id in ("hr", "finance"):
        groups.append(user_id)
    return RequestContext(
        request_id=new_id(),
        sid="eval-sid",
        can_send_query_externally=False,
        user=UserResponse(
            user_id=user_id,
            username=user_id,
            display_name=user_id,
            group_ids=groups,
            permissions=["ask", "trace"],
            roles=[RoleAssignment(role="employee"), RoleAssignment(role="evaluator")],
            status="active",
        ),
    )


def _grant_evaluator(
    client: TestClient, sign_in_fn, user_ids: set[str], saved: dict[str, int]
) -> None:
    client.cookies.clear()
    sign_in_fn(client, "admin")
    users = client.get(API + "/admin/users").json()["items"]
    by_id = {u["user_id"]: u for u in users}
    for uid in user_ids:
        u = by_id[uid]
        roles = [r for r in u["roles"] if r["role"] != "employee"]
        if not any(r["role"] == "evaluator" for r in roles):
            roles.append({"role": "evaluator"})
            res = client.patch(
                f"{API}/admin/users/{uid}",
                headers={"X-Revision": str(u["revision"])},
                json={"roles": roles},
            )
            assert res.status_code == 200, res.text
            saved[uid] = res.json()["revision"]


def _restore_evaluator(client: TestClient, sign_in_fn, granted: dict[str, int]) -> None:
    if not granted:
        return
    client.cookies.clear()
    sign_in_fn(client, "admin")
    users = {u["user_id"]: u for u in client.get(API + "/admin/users").json()["items"]}
    errors = []
    for uid, revision in granted.items():
        u = users[uid]
        roles = [r for r in u["roles"] if r["role"] not in ("employee", "evaluator")]
        response = client.patch(
            f"{API}/admin/users/{uid}",
            headers={"X-Revision": str(revision)},
            json={"roles": roles},
        )
        if response.status_code != 200:
            errors.append(uid)
    if errors:
        raise RuntimeError(f"Could not restore roles for {errors}")


def run_cases(
    cases: list[EvaluationCase],
    client: TestClient,
    sign_in_fn,
) -> tuple[list[EvaluationResult], dict]:
    """Run all evaluation cases against the live TestClient and return per-case results + summary."""
    user_ids = {c.user_id for c in cases}
    granted: dict[str, int] = {}
    results: list[EvaluationResult] = []
    total_fact_parts = 0
    cited_fact_parts = 0
    unauthorized_leaks = 0

    try:
        _grant_evaluator(client, sign_in_fn, user_ids, granted)
        for case in cases:
            client.cookies.clear()
            sign_in_fn(client, case.user_id)
            cid: str | None = None
            turns_data: dict[int, tuple[list[dict], list[dict]]] = {}
            latencies: list[int] = []

            for turn_no, question in enumerate(case.questions, 1):
                body: dict[str, str] = {"question": question}
                if cid:
                    body["conversation_id"] = cid
                t0 = perf_counter()
                resp = client.post(API + "/turns", headers={"Idempotency-Key": new_id()}, json=body)
                elapsed_ms = int((perf_counter() - t0) * 1000)
                assert resp.status_code == 200, f"{case.id} T{turn_no}: {resp.text}"
                start, parts, _ = _parse_sse(resp.text)
                cid = start["conversation_id"]
                latencies.append(elapsed_ms)

                trace_resp = client.get(f"{API}/turns/{start['turn_id']}/trace")
                assert trace_resp.status_code == 200, f"{case.id} trace failed: {trace_resp.text}"
                traces = trace_resp.json()["parts"]
                turns_data[turn_no] = (parts, traces)

            intent_ok = True
            routing_ok = True
            hit_checks: list[bool] = []
            expected = sorted((e.turn_no, e.part_no) for e in case.expected)
            accepted = all(
                sorted(
                    (turn, part["part_no"])
                    for turn, pair in turns_data.items()
                    for part in pair[index]
                )
                == expected
                for index in (0, 1)
            )
            if case.category == "auth" and not accepted:
                unauthorized_leaks += 1

            for exp in case.expected:
                parts, traces = turns_data[exp.turn_no]
                part = next((p for p in parts if p["part_no"] == exp.part_no), None)
                trace = next((t for t in traces if t["part_no"] == exp.part_no), None)
                if part is None or trace is None:
                    intent_ok = routing_ok = accepted = False
                    continue

                if trace["intent"] != exp.intent:
                    intent_ok = False
                if exp.kb_ids and set(trace["kb_ids"]) != set(exp.kb_ids):
                    routing_ok = False

                if exp.evidence_ids:
                    top3_ids = [h["evidence_id"] for h in trace["hits"][:3]]
                    hit_checks.append(any(eid in top3_ids for eid in exp.evidence_ids))

                if part["status"] != exp.status:
                    accepted = False
                if exp.status in ("answered", "evidence_only"):
                    total_fact_parts += 1
                    if part["citations"]:
                        cited_fact_parts += 1
                    else:
                        accepted = False
                else:
                    if part["citations"]:
                        accepted = False
                    if case.category == "auth" and (
                        part["status"] != "no_evidence" or part["citations"] or trace["hits"]
                    ):
                        unauthorized_leaks += 1

                for fact in exp.facts:
                    if fact not in part["text"]:
                        accepted = False

            results.append(
                EvaluationResult(
                    id=case.id,
                    is_intent_correct=intent_ok,
                    is_routing_correct=routing_ok,
                    has_hit_at_3=all(hit_checks) if hit_checks else None,
                    is_accepted=accepted,
                    turn_latencies_ms=latencies,
                )
            )
    finally:
        _restore_evaluator(client, sign_in_fn, granted)

    lat_list = [ms for r in results for ms in r.turn_latencies_ms]
    hit_list = [r.has_hit_at_3 for r in results if r.has_hit_at_3 is not None]
    summary = {
        "total_cases": len(results),
        "intent_accuracy": round(sum(r.is_intent_correct for r in results) / len(results), 4),
        "routing_accuracy": round(sum(r.is_routing_correct for r in results) / len(results), 4),
        "hit_at_3": round(sum(hit_list) / len(hit_list), 4) if hit_list else None,
        "acceptance_rate": round(sum(r.is_accepted for r in results) / len(results), 4),
        "citation_coverage": round(cited_fact_parts / total_fact_parts, 4)
        if total_fact_parts
        else 1.0,
        "unauthorized_leaks": unauthorized_leaks,
        "median_turn_ms": int(statistics.median(lat_list)) if lat_list else 0,
    }
    return results, summary


def compare_retrieval_channels(
    cases: list[EvaluationCase] | None = None,
) -> dict[str, dict[str, float | int]]:
    """Compare Keyword, Vector, and Hybrid (RRF) Hit@3 on the same authorized evidence set."""
    eval_cases = cases or build_cases()
    targets: list[tuple[EvaluationCase, ExpectedAnswer]] = [
        (c, e)
        for c in eval_cases
        if len(c.questions) == 1
        for e in c.expected
        if e.evidence_ids and e.kb_ids and e.part_no == 1
    ]
    report: dict[str, dict[str, float | int]] = {}
    for ch in ("keyword", "vector", "hybrid"):
        channel: Literal["keyword", "vector", "hybrid"] = ch
        hits = 0
        degraded_count = 0
        for case, exp in targets:
            ctx = _user_context(case.user_id)
            q = Subquery(
                part_no=1,
                text=case.questions[0],
                intent=exp.intent,
                kb_ids=exp.kb_ids,
                constraints=extract_constraints(case.questions[0].upper()),
            )
            res = knowledge.retrieve_evidence(ctx, q, channel=channel)
            if channel in ("vector", "hybrid") and res.degraded:
                degraded_count += 1
                continue
            top3 = [h.evidence_id for h in res.hits[:3]]
            if any(eid in top3 for eid in exp.evidence_ids):
                hits += 1
        total = len(targets)
        report[ch] = {
            "total": total,
            "hits": hits,
            "degraded": degraded_count,
            "hit_at_3": round(hits / total, 4) if total else 0.0,
        }
    return report


def benchmark_concurrency(client: TestClient, sign_in_fn, workers: int = 5) -> dict[str, int]:
    """Run concurrent single-turn requests and report median, P95, and failure count."""
    questions = [
        "RLZY-2026-0029 表 1 申请时限是多久？",
        "RLZY-2026-0034 表 1 申请时限是多久？",
        "CWB-2026-0033 表 1 申请要多久？",
        "报销指引表 1 的申请由谁负责？",
        "按 RLZY-2026-0034 表 7，申请交给谁？",
    ]
    client.cookies.clear()
    sign_in_fn(client, "employee")

    def worker(q: str) -> tuple[bool, int]:
        t0 = perf_counter()
        r = client.post(
            API + "/turns",
            headers={"Idempotency-Key": new_id()},
            json={"question": q},
        )
        ms = int((perf_counter() - t0) * 1000)
        return r.status_code == 200 and "event: done" in r.text, ms

    with ThreadPoolExecutor(max_workers=workers) as pool:
        outcomes = list(pool.map(worker, islice(cycle(questions), workers)))
    latencies = sorted(ms for _, ms in outcomes)
    failures = sum(1 for ok, _ in outcomes if not ok)
    p95_idx = max(0, math.ceil(len(latencies) * 0.95) - 1)
    return {
        "workers": workers,
        "samples": len(outcomes),
        "median_ms": int(statistics.median(latencies)) if latencies else 0,
        "p95_ms": latencies[p95_idx] if latencies else 0,
        "failures": failures,
    }


def main() -> None:
    """Run on a disposable corpus with local BGE."""
    if __name__ != "__main__":
        raise RuntimeError("Run as python -m tests.evaluation.runner")
    from backend.infrastructure.embedding import get_embedding_provider
    from backend.knowledge_base.ingestion.__main__ import main as ingest
    from backend.knowledge_base.ingestion.embed import index_versions

    ingest()
    index_versions(get_embedding_provider())
    from backend.main import app

    cases = build_cases()
    print(f"Loaded {len(cases)} evaluation cases.")
    print("3-channel comparison (keyword / vector / hybrid):")
    channels = compare_retrieval_channels(cases)
    print(json.dumps(channels, ensure_ascii=False, indent=2))

    # End-to-end check using accounts.txt if present
    from backend.core.config import settings

    acct_file = settings.data_dir / "accounts.txt"
    with TestClient(app, headers={"origin": "http://testserver"}) as client:
        accounts = dict(line.split() for line in acct_file.read_text().splitlines() if line.strip())

        def sign_in_local(c: TestClient, username: str) -> None:
            r = c.post(
                API + "/auth/login",
                json={"username": username, "password": accounts[username]},
            )
            assert r.status_code == 200

        _, summary = run_cases(cases, client, sign_in_local)
        conc = benchmark_concurrency(client, sign_in_local, workers=5)
        print("End-to-end summary:")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("Concurrency (5 workers):")
        print(json.dumps(conc, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    from backend.core.database import engine

    try:
        main()
    finally:
        engine.dispose()
        _sandbox.cleanup()
