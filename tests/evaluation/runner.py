"""Offline evaluation runner for P2 (acceptance, 4-channel Hit@3/6 comparison, concurrency)."""

import json
import os
import statistics
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import perf_counter
from typing import Literal

from fastapi.testclient import TestClient

from tests.evaluation.timelines import distribution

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
    names = [name for name, _ in events]
    if (
        not names
        or names[0] != "start"
        or names[-1] != "done"
        or any(name not in ("status", "delta", "part") for name in names[1:-1])
        or ("part" in names and any(n != "part" for n in names[names.index("part") : -1]))
    ):
        raise ValueError("Incomplete turn")
    start = events[0][1]
    done = events[-1][1]
    parts = [data for name, data in events[1:-1] if name == "part"]
    if (
        done["turn_id"] != start["turn_id"]
        or done["part_count"] != len(parts)
        or not parts
        or [p["part_no"] for p in parts] != list(range(1, len(parts) + 1))
    ):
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


def _headers():
    return {"Idempotency-Key": new_id(), "X-Chat-Stream-Version": "2"}


def run_cases(
    cases: list[EvaluationCase],
    client: TestClient,
    sign_in_fn,
) -> tuple[list[EvaluationResult], dict]:
    """Run all evaluation cases against the live TestClient and return per-case results + summary."""
    if not cases:
        raise ValueError("Missing cases")
    user_ids = {c.user_id for c in cases}
    granted: dict[str, int] = {}
    results: list[EvaluationResult] = []
    total_fact_parts = sum(
        exp.status in ("answered", "evidence_only") for case in cases for exp in case.expected
    )
    expected_refusals = sum(exp.status == "no_evidence" for case in cases for exp in case.expected)
    correct_refusals = 0
    cited_fact_parts = 0
    labeled_fact_parts = sum(
        bool(exp.evidence_ids) and exp.status in ("answered", "evidence_only")
        for case in cases
        for exp in case.expected
    )
    matching_citations = 0
    unauthorized_leaks = 0

    try:
        _grant_evaluator(client, sign_in_fn, user_ids, granted)
        for case in cases:
            cid: str | None = None
            turns_data: dict[int, tuple[list[dict], list[dict]]] = {}
            latencies: list[int] = []

            failure = None
            failed_turn = None
            for turn_no, question in enumerate(case.questions, 1):
                body: dict[str, str] = {"question": question}
                if cid:
                    body["conversation_id"] = cid
                try:
                    if turn_no == 1:
                        client.cookies.clear()
                        sign_in_fn(client, case.user_id)
                    t0 = perf_counter()
                    resp = client.post(API + "/turns", headers=_headers(), json=body)
                    elapsed_ms = round((perf_counter() - t0) * 1000)
                    resp.raise_for_status()
                    start, parts, _ = _parse_sse(resp.text)
                    cid = start["conversation_id"]
                    latencies.append(elapsed_ms)
                    turns_data[turn_no] = (parts, [])
                    trace_resp = client.get(f"{API}/turns/{start['turn_id']}/trace")
                    trace_resp.raise_for_status()
                    traces = trace_resp.json()["parts"]
                    turns_data[turn_no] = (parts, traces)
                except Exception as exc:  # noqa: BLE001 - record failed sample without raw exception content
                    failure = type(exc).__name__
                    failed_turn = turn_no
                    break

            intent_ok = True
            routing_ok = True
            hit_checks: list[bool] = []
            hit6_checks: list[bool] = []
            expected = sorted((e.turn_no, e.part_no) for e in case.expected)
            accepted = not failure and all(
                sorted(
                    (turn, part["part_no"])
                    for turn, pair in turns_data.items()
                    for part in pair[index]
                )
                == expected
                for index in (0, 1)
            )
            if case.category == "auth" and any(
                any(p["status"] != "no_evidence" or p["citations"] for p in parts)
                or any(t["hits"] for t in traces)
                for parts, traces in turns_data.values()
            ):
                unauthorized_leaks += 1
                accepted = False

            for exp in case.expected:
                parts, traces = turns_data.get(exp.turn_no, ([], []))
                part = next((p for p in parts if p["part_no"] == exp.part_no), None)
                trace = next((t for t in traces if t["part_no"] == exp.part_no), None)
                if part is None or trace is None:
                    if exp.evidence_ids:
                        hit_checks.append(False)
                        hit6_checks.append(False)
                    intent_ok = routing_ok = accepted = False
                    continue

                if trace["intent"] != exp.intent:
                    intent_ok = False
                if exp.kb_ids and set(trace["kb_ids"]) != set(exp.kb_ids):
                    routing_ok = False

                if exp.evidence_ids:
                    ranks = [
                        h["selected_rank"]
                        for h in trace["hits"]
                        if h.get("selected_rank") and h["evidence_id"] in exp.evidence_ids
                    ]
                    hit_checks.append(any(r <= 3 for r in ranks))
                    hit6_checks.append(any(r <= 6 for r in ranks))

                if part["status"] != exp.status:
                    accepted = False
                if exp.status in ("answered", "evidence_only"):
                    if part["citations"]:
                        cited_fact_parts += 1
                        if exp.evidence_ids:
                            if any(
                                h["is_cited"] and h["evidence_id"] in exp.evidence_ids
                                for h in trace["hits"]
                            ):
                                matching_citations += 1
                            else:
                                accepted = False
                    else:
                        accepted = False
                else:
                    if part["citations"]:
                        accepted = False
                    if exp.status == part["status"] == "no_evidence" and not part["citations"]:
                        correct_refusals += 1

                for fact in exp.facts:
                    if fact not in part["text"]:
                        accepted = False

            results.append(
                EvaluationResult(
                    id=case.id,
                    is_intent_correct=intent_ok,
                    is_routing_correct=routing_ok,
                    has_hit_at_3=all(hit_checks) if hit_checks else None,
                    has_hit_at_6=all(hit6_checks) if hit6_checks else None,
                    is_accepted=accepted,
                    failed_turn=failed_turn,
                    failure_type=failure,
                    turn_latencies_ms=latencies,
                )
            )
    finally:
        _restore_evaluator(client, sign_in_fn, granted)

    lat_list = [ms for r in results for ms in r.turn_latencies_ms]
    hit_list = [r.has_hit_at_3 for r in results if r.has_hit_at_3 is not None]
    hit6 = [r.has_hit_at_6 for r in results if r.has_hit_at_6 is not None]
    summary = {
        "hit_cases": len(hit6),
        "hit_at_6": round(sum(hit6) / len(hit6), 4) if hit6 else None,
        "total_cases": len(results),
        "intent_accuracy": round(sum(r.is_intent_correct for r in results) / len(results), 4),
        "routing_accuracy": round(sum(r.is_routing_correct for r in results) / len(results), 4),
        "hit_at_3": round(sum(hit_list) / len(hit_list), 4) if hit_list else None,
        "acceptance_rate": round(sum(r.is_accepted for r in results) / len(results), 4),
        "citation_coverage": round(cited_fact_parts / total_fact_parts, 4)
        if total_fact_parts
        else None,
        "expected_fact_parts": total_fact_parts,
        "labeled_fact_parts": labeled_fact_parts,
        "matching_citations": matching_citations,
        "target_citation_rate": round(matching_citations / labeled_fact_parts, 4)
        if labeled_fact_parts
        else None,
        "cited_fact_parts": cited_fact_parts,
        "expected_refusals": expected_refusals,
        "correct_refusals": correct_refusals,
        "expected_turns": sum(len(c.questions) for c in cases),
        "failed_cases": sum(r.failed_turn is not None for r in results),
        "turn_ms": distribution(lat_list),
        "unauthorized_leaks": unauthorized_leaks,
        "median_turn_ms": statistics.median(lat_list) if lat_list else None,
    }
    return results, summary


def compare_retrieval_channels(
    cases: list[EvaluationCase] | None = None,
) -> dict[str, dict]:
    """Compare keyword, vector, RRF and configured hybrid Hit@3/6 on the same authorized evidence set."""
    eval_cases = cases or build_cases()
    targets: list[tuple[EvaluationCase, ExpectedAnswer]] = [
        (c, e)
        for c in eval_cases
        if len(c.questions) == 1
        for e in c.expected
        if e.evidence_ids and e.kb_ids and e.part_no == 1
    ]
    report: dict[str, dict] = {}
    for ch in ("keyword", "vector", "rrf", "hybrid"):
        channel: Literal["keyword", "vector", "rrf", "hybrid"] = ch
        hits = hits6 = reranked = skipped = 0
        details = []
        raw_vectors = []
        exact = 0
        degraded_count = disabled = 0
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
            degraded_count += bool(res.degraded)
            reranked += res.metrics.rerank_status == "ok"
            skipped += res.metrics.rerank_status in ("disabled", "skipped")
            disabled += res.metrics.rerank_status == "disabled"
            exact += res.mode == "exact"
            if res.mode == "hybrid" and channel == "vector":
                ranks = [
                    h.vector_rank
                    for h in res.hits
                    if h.vector_rank and h.evidence_id in exp.evidence_ids
                ]
                raw_vectors.append(min(ranks, default=None))
            details.append(
                {
                    "id": case.id,
                    "mode": res.mode,
                    "status": res.metrics.rerank_status,
                    "targets": [
                        {
                            "vector": h.vector_rank,
                            "rrf": h.fused_rank,
                            "rerank": h.rerank_rank,
                            "selected": h.selected_rank,
                        }
                        for h in res.hits
                        if h.evidence_id in exp.evidence_ids
                    ],
                }
            )
            selected = [ref.evidence_id for ref in res.refs]
            hits += bool(set(selected[:3]).intersection(exp.evidence_ids))
            hits6 += bool(set(selected[:6]).intersection(exp.evidence_ids))
        total = len(targets)
        report[ch] = {
            "total": total,
            "hits": hits,
            "degraded": degraded_count,
            "reranked": reranked,
            "skipped": skipped,
            "eligible": total - skipped + disabled,
            "disabled": disabled,
            "rerank_degraded": total - skipped - reranked,
            "bypassed": skipped - disabled,
            "exact_bypass": exact,
            "raw_vector_n": len(raw_vectors),
            **{
                f"raw_vector_hit_at_{k}": round(
                    sum(r is not None and r <= k for r in raw_vectors) / len(raw_vectors), 4
                )
                if raw_vectors
                else None
                for k in (3, 6)
            },
            "details": details,
            "hit_at_6": round(hits6 / total, 4) if total else 0.0,
            "hit_at_3": round(hits / total, 4) if total else 0.0,
        }
    return report


def benchmark_concurrency(
    client: TestClient, sign_in_fn, workers: int = 5, batches: int = 10
) -> dict:
    """Distinct login cookies, new conversations per submit. TestClient buffers SSE."""
    if workers < 1 or batches < 1:
        raise ValueError("Positive workers and batches required")
    questions = [
        "RLZY-2026-0029 表 1 申请时限是多久？",
        "RLZY-2026-0034 表 1 申请时限是多久？",
        "CWB-2026-0033 表 1 申请要多久？",
        "报销指引表 1 的申请由谁负责？",
        "按 RLZY-2026-0034 表 7，申请交给谁？",
    ]
    sessions = []
    for _ in range(workers):
        client.cookies.clear()
        sign_in_fn(client, "employee")
        sessions.append(client.cookies["sid"])
    client.cookies.clear()
    if len(set(sessions)) != workers:
        raise RuntimeError("Independent sessions required")

    def worker(index: int, barrier: Barrier):
        headers = _headers() | {"Cookie": "sid=" + sessions[index]}
        barrier.wait(timeout=15)
        t0 = perf_counter()
        try:
            r = client.post(
                API + "/turns",
                headers=headers,
                json={"question": questions[index % len(questions)]},
            )
            elapsed = round((perf_counter() - t0) * 1000)
            r.raise_for_status()
            start, _, _ = _parse_sse(r.text)
            return elapsed, start["turn_id"], None
        except Exception as exc:  # noqa: BLE001 - count test-server and protocol failures
            return None, None, type(exc).__name__

    outcomes = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in range(batches):
            barrier = Barrier(workers)
            futures = [pool.submit(worker, i, barrier) for i in range(workers)]
            outcomes.extend(job.result() for job in futures)
    stats = distribution(ms for ms, _, _ in outcomes)
    return {
        "workers": workers,
        "batches": batches,
        "samples": len(outcomes),
        "median_ms": stats["p50"],
        "p95_ms": stats["p95"],
        "failures": len(outcomes) - stats["n"],
        "timeouts": sum(err is not None and "Timeout" in err for _, _, err in outcomes),
        "duplicates": stats["n"] - len({tid for _, tid, _ in outcomes if tid}),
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
    from backend.core.config import settings
    from backend.knowledge_base.retrieval.cache import token_cache
    from backend.knowledge_base.retrieval.rerank import reranker

    if settings.reranker_enabled:
        reranker.start()
        if not reranker.loaded.wait(60) or reranker.model is None:
            raise RuntimeError("Cannot benchmark an unavailable local reranker")

    print("4-channel comparison (keyword / vector / rrf / hybrid):")
    channels = compare_retrieval_channels(cases)
    print(json.dumps(channels, ensure_ascii=False, indent=2))

    # Compare identical authorized keyword corpora before and after cache fill.
    ctx = _user_context("employee")
    pairs = []
    for case in cases:
        exp = case.expected[0]
        if case.user_id != "employee" or not exp.kb_ids or not exp.evidence_ids:
            continue
        query = Subquery(text=case.questions[0], intent=exp.intent, kb_ids=exp.kb_ids)
        token_cache.invalidate()
        elapsed = []
        for _ in range(2):
            start = perf_counter()
            result = knowledge.retrieve_evidence(ctx, query, channel="keyword")
            elapsed.append(round((perf_counter() - start) * 1000, 2))
            if len(elapsed) == 1:
                baseline = result.refs
            else:
                assert result.refs == baseline
        if result.metrics.bm25_cache_hits:
            pairs.append(elapsed)
    if pairs:
        print(
            "keyword cold/warm median ms",
            len(pairs),
            [statistics.median(column) for column in zip(*pairs, strict=True)],
        )
    print("Offline end-to-end (external planning and generation disabled)")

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
