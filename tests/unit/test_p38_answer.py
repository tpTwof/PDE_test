"""Per-target fallback and independent clarification consumption."""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import HumanMessage

from backend.chat.nodes import answer
from backend.chat.schema import AnswerPartTrace, QueryConstraints, RagAnswerResult, Subquery
from backend.infrastructure import verifier
from backend.knowledge_base.schema import (
    Evidence,
    EvidenceLocation,
    EvidenceRef,
    RetrievalHit,
    RetrievalResult,
)


@pytest.mark.parametrize(
    "reference,conditions", [("表3", {"table_no": 3}), ("第1行", {"row_no": 1})]
)
@pytest.mark.parametrize("request_text,matched", [("餐补金额", False), ("有哪些环节", True)])
def test_table_rank_and_citation_do_not_establish_relevance(
    monkeypatch, reference, conditions, request_text, matched
):
    from backend.chat.evidence_scope import Scope, reliable_excerpts

    monkeypatch.setattr("backend.chat.evidence_scope.recheck_turn", lambda ctx: None)
    checks = []
    monkeypatch.setattr(
        answer.knowledge, "verify_access", lambda ctx, refs, mode: checks.append((refs, mode))
    )
    q = Subquery(
        text=f"配送{reference}{request_text}", intent="lookup", kb_ids=["k"], constraints=conditions
    )
    ref = EvidenceRef(evidence_id="e", version_id="v", revision=1)
    doc = SimpleNamespace(title="配送手册", topic="配送")
    ev = Evidence(
        evidence_id="e",
        version_id="v",
        original="环节：配送\n时限：3天",
        location=EvidenceLocation(label="表3第1行", table_no=3, row_no=1),
    )
    hit = RetrievalHit(evidence_id="e", version_id="v", keyword_rank=1, selected_rank=1)
    result = RetrievalResult(mode="exact", refs=[ref], evidence=[ev], hits=[hit])
    items = [(ref, doc, ev)]
    excerpts = reliable_excerpts(None, q, Scope(items, items, False), result, items)
    assert excerpts == ([(ref, ev)] if matched else [])
    assert checks == ([([ref], "read")] if matched else [])


@pytest.mark.parametrize("failure", ["insufficient_support", "verification_unavailable"])
@pytest.mark.parametrize("stage", ["收货", "发货"])
def test_excerpts_require_matching_target(monkeypatch, stage, failure):
    ctx = SimpleNamespace(can_send_query_externally=True)
    monkeypatch.setattr("backend.chat.evidence_scope.recheck_turn", lambda ctx: None)
    monkeypatch.setattr(answer.knowledge, "verify_access", lambda *args: None)
    q = Subquery(
        text="表3收货时限",
        scope_label="北区表3",
        intent="lookup",
        kb_ids=["warehouse"],
        constraints=QueryConstraints(table_no=3, stage="收货", factory="北区"),
    )
    ref = EvidenceRef(evidence_id="row", version_id="v", revision=1)
    doc = SimpleNamespace(title="配送", document_no="A", version="1", factory="北区")
    ev = Evidence(
        evidence_id="row",
        version_id="v",
        original=f"环节：{stage}\n时限：一天",
        location=EvidenceLocation(label="表3第1行", table_no=3, row_no=1),
    )
    monkeypatch.setattr(answer.knowledge, "read_evidence", lambda *args: (doc, ev))

    async def generate(schema, instruction, payload):
        assert "北区表3" in payload
        return RagAnswerResult(
            answerable=failure != "insufficient_support", answer="未核对结论", cited_indices=[1]
        )

    async def review(question, *args, **kwargs):
        assert "北区表3" in question
        assert failure == "verification_unavailable"
        return "unavailable"

    monkeypatch.setattr(answer, "structured", generate)
    monkeypatch.setattr(answer, "verify", review)
    trace = AnswerPartTrace(intent=q.intent, kb_ids=q.kb_ids, hits=[], elapsed_ms=0)
    result = RetrievalResult(mode="exact", refs=[ref], evidence=[ev])
    part = asyncio.run(answer._synthesize(ctx, q, [ref], result, trace))
    assert part.reason_code == failure and "未核对结论" not in part.text
    if stage == "收货":
        assert part.status == "evidence_only" and part.refs == [ref] and part.text == ev.original
    else:
        assert part.status == "no_evidence" and not part.refs and "发货" not in part.text


def test_multiple_resolved_contexts_and_scoped_failures():
    runtime = SimpleNamespace(context=SimpleNamespace(can_send_query_externally=False))
    queries = [
        Subquery(
            text="收货",
            intent="lookup",
            kb_ids=["warehouse"],
            part_no=n,
            base_query_id=f"c{n}",
            scope_label=f"区域{n}",
        )
        for n in range(1, 9)
    ]
    pending = [{"id": q.base_query_id, "query": q.model_dump()} for q in queries]
    state = {
        "queries": queries,
        "clarification_contexts": pending,
        "resolved_contexts": pending[:-1],
        "turn_id": "t",
        "messages": [HumanMessage(content="全部")],
        "retrievals": {},
    }
    state.update(answer.evaluate_evidence(state, runtime))
    assert state["clarification_contexts"] == pending[-1:]
    state["parts"][0].reason_code = "generation_timeout"
    state["parts"].reverse()
    result = asyncio.run(answer.finish(state, runtime))
    for q, part in zip(queries, result["parts"], strict=True):
        assert part.text.startswith(f"【{q.scope_label}】\n")
        assert part.text in result["messages"][-1].text
        assert part.status == "no_evidence" and not part.refs
    assert result["parts"][0].reason_code == "generation_timeout"
    assert not result["query_contexts"]


def test_pending_context_retains_local_boundary():
    runtime = SimpleNamespace(context=SimpleNamespace(can_send_query_externally=False))
    state = {
        "queries": [Subquery(text="发货", intent="unclear", kb_ids=[])],
        "turn_id": "t",
        "messages": [HumanMessage(content="发货")],
        "retrievals": {},
    }
    pending = answer.evaluate_evidence(state, runtime)["clarification_contexts"]
    assert pending[0]["query"]["local_only"]


@pytest.mark.parametrize("third", ["西区", "", "  ", "字" * 201])
def test_option_coverage_for_all_versions(monkeypatch, third):
    labels = {"a": "北区", "b": "南区", "c": third}
    refs = [EvidenceRef(version_id=k, evidence_id=k, revision=1) for k in labels]

    def read(ctx, ref):
        doc = SimpleNamespace(
            document_id=ref.version_id,
            version_id=ref.version_id,
            topic="配送",
            kind="规范",
            factory=labels[ref.version_id],
        )
        return doc, None

    monkeypatch.setattr(answer.knowledge, "read_evidence", read)
    monkeypatch.setattr(
        answer.knowledge, "allowed_groups", lambda ctx, groups, purpose: set(groups)
    )
    runtime = SimpleNamespace(context=SimpleNamespace(can_send_query_externally=True))
    state = {
        "turn_id": "t",
        "messages": [HumanMessage(content="配送表3")],
        "queries": [Subquery(text="配送表3", intent="lookup", kb_ids=["warehouse"])],
        "retrievals": {1: RetrievalResult(mode="exact", refs=refs)},
    }
    pending = answer.evaluate_evidence(state, runtime)["clarification_contexts"]
    assert pending[0]["complete"] == (third == "西区")
    assert len(pending[0]["options"]) == (3 if third == "西区" else 2)


def test_sibling_comment_retried_even_when_verifier_accepts(monkeypatch):
    ctx = SimpleNamespace(can_send_query_externally=True)
    monkeypatch.setattr("backend.chat.evidence_scope.recheck_turn", lambda ctx: None)
    monkeypatch.setattr(answer.knowledge, "verify_access", lambda *args: None)
    queries = [
        Subquery(
            part_no=i,
            text="配送时限",
            intent="lookup",
            kb_ids=["k"],
            scope_label=stage,
            constraints={"stage": stage},
        )
        for i, stage in enumerate(["收货", "发货"], 1)
    ]
    ref = EvidenceRef(evidence_id="row", version_id="v", revision=1)
    doc = SimpleNamespace(title="配送", document_no="A", version="1", factory="北区")
    ev = Evidence(
        evidence_id="row",
        version_id="v",
        original="环节：收货，时限：一天",
        location=EvidenceLocation(label="第一条"),
    )
    monkeypatch.setattr(answer.knowledge, "read_evidence", lambda *args: (doc, ev))
    drafts = iter(["收货一天。没有发货资料。", "收货一天。"])

    async def generate(*args):
        return RagAnswerResult(answerable=True, answer=next(drafts), cited_indices=[1])

    async def review(*args, **kwargs):
        return "supported"

    monkeypatch.setattr(answer, "structured", generate)
    monkeypatch.setattr(answer, "verify", review)
    state = {
        "queries": queries,
        "parts": [SimpleNamespace(part_no=2)],
        "decisions": [SimpleNamespace(part_no=1, refs=[ref])],
        "traces": [
            AnswerPartTrace(part_no=1, intent="lookup", kb_ids=["k"], hits=[], elapsed_ms=0)
        ],
        "retrievals": {1: RetrievalResult(mode="exact", refs=[ref], evidence=[ev])},
    }
    result = asyncio.run(answer.generate_answer(state, SimpleNamespace(context=ctx)))
    assert result["parts"][0].text == "收货一天。"
    assert result["traces"][0].retry_count == 1


def test_sibling_name_within_own_scope_or_evidence_is_allowed():
    def query(factory, stage):
        return Subquery(
            text="办理时限",
            intent="lookup",
            kb_ids=["k"],
            constraints={"factory": factory, "stage": stage},
        )

    q = query("申请中心工厂", "审批")
    peers = [q, query("西区工厂", "申请")]
    row = SimpleNamespace(original="审批时限为一天")
    cited = [(None, SimpleNamespace(title="申请管理规范"), row)]
    text = "申请中心工厂《申请管理规范》规定审批一天。"
    assert not answer._mentions_other_target(q, peers, text, cited)
    assert answer._mentions_other_target(q, peers, text + "申请没有资料。", cited)
    row.original = "审批时限从申请之日起一天"
    assert not answer._mentions_other_target(q, peers, "审批从申请之日起一天", cited)
    nested = query("西区工厂", "审批复核")
    assert answer._mentions_other_target(q, [q, nested], "审批复核无资料", cited)


@pytest.mark.parametrize(
    "text,original,blocked",
    [
        ("审批通过后发送给申请人。", "审批通过后发送给提出请求的员工。", False),
        ("审批一天。通知申请人。", "审批一天，通知提出请求的员工。", False),
        ("审批一天。申请没有资料。", "审批时限从申请之日起一天", True),
        ("审批一天。北区工厂没有资料。", "审批一天", True),
        ("审批一天。北区没有资料。", "审批一天", True),
        ("审批一天。自申请之日起算。", "审批时限从申请之日起一天", False),
        ("审批一天。自申请之日起算。", "环节：审批，时限：一天，开始日期：申请日", False),
        ("审批一天。申请没有资料。", "环节：审批，时限：一天，开始日期：申请日", True),
        ("审批一天。没有申请资料。", "环节：审批，时限：一天，开始日期：申请日", True),
        ("审批一天。申请无资料。", "环节：审批，时限：一天，依据：申请资料", True),
    ],
)
def test_scope_guard_distinguishes_separate_claims(text, original, blocked):
    q = Subquery(text="时限", intent="lookup", kb_ids=["k"], constraints={"stage": "审批"})
    peer = Subquery(
        text="时限",
        intent="lookup",
        kb_ids=["k"],
        constraints={"stage": "申请", "factory": "北区工厂"},
    )
    cited = [(None, SimpleNamespace(title="流程"), SimpleNamespace(original=original))]
    assert answer._mentions_other_target(q, [q, peer], text, cited) is blocked
    cited[0][1].factory = "北区工厂"
    assert not answer._mentions_other_target(q, [q, peer], "北区办理时限为一天。", cited)


@pytest.mark.parametrize(
    "extra,expected",
    [({"in_scope": True}, "supported"), ({"in_scope": False}, "insufficient"), ({}, "invalid")],
)
@pytest.mark.parametrize("compact", [True, False])
def test_scoped_verification_requires_scope_verdict(monkeypatch, extra, expected, compact):
    async def post(self, url, **kwargs):
        assert "in_scope" in kwargs["json"]["messages"][0]["content"]
        review = {
            "complete": True,
            "findings": [{"claim": "一天", "verdict": "supported", "evidence": [1]}],
            **extra,
        }
        choice = {"finish_reason": "stop", "message": {"content": json.dumps(review)}}
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [choice]})

    monkeypatch.setattr(verifier.settings, "verifier_model", "local")
    monkeypatch.setattr(verifier.settings, "compact_verifier_prompt", compact)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(verifier.verify("审批", "一天", ["一天"], scoped=True)) == expected
