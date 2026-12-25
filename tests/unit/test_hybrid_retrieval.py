from collections.abc import Sequence

import pytest

from backend.auth.schema import RequestContext, RoleAssignment, UserResponse
from backend.chat.schema import QueryConstraints, Subquery
from backend.infrastructure import embedding, vector_store
from backend.knowledge_base import repository as kb_repo
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.ingestion.embed import build_index_text, is_indexable_fragment
from backend.knowledge_base.retrieval.search import (
    KeywordRetriever,
    fuse_rankings,
    narrow_documents,
)
from backend.knowledge_base.schema import DocumentVersion, Evidence, EvidenceLocation, RetrievalHit


class FakeEmbeddingProvider:
    model_name = "fake-bge-test"
    is_external = False

    def __init__(self, *, fail_query: bool = False, external: bool = False) -> None:
        self.fail_query = fail_query
        self.is_external = external

    def _encode(self, text: str) -> list[float]:
        # Deterministic 4-dim semantic vector keyed by business concepts
        return [
            1.0
            if ("保存" in text or "凭证" in text or "留存" in text or "放几年" in text)
            else 0.0,
            1.0 if ("考勤" in text or "请假" in text or "打卡" in text) else 0.0,
            1.0 if ("报销" in text or "发票" in text or "差旅" in text) else 0.0,
            0.1,
        ]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        if self.fail_query:
            raise RuntimeError("simulated embedding failure")
        return self._encode(text)


def _employee_ctx(*, external: bool = False) -> RequestContext:
    return RequestContext(
        request_id="req-test",
        sid="sid-test",
        can_send_query_externally=external,
        user=UserResponse(
            user_id="employee",
            username="employee",
            display_name="普通员工",
            group_ids=["employees"],
            permissions=["ask"],
            roles=[RoleAssignment(role="employee")],
            status="active",
        ),
    )


def test_fuse_rankings_rrf_formula_and_tiebreak() -> None:
    kw = [
        RetrievalHit(evidence_id="e-b", version_id="v1", keyword_rank=1),
        RetrievalHit(evidence_id="e-a", version_id="v1", keyword_rank=2),
        RetrievalHit(evidence_id="e-c", version_id="v1", keyword_rank=3),
    ]
    vec = [
        RetrievalHit(evidence_id="e-a", version_id="v1", vector_rank=1),
        RetrievalHit(evidence_id="e-b", version_id="v1", vector_rank=2),
        RetrievalHit(evidence_id="e-d", version_id="v1", vector_rank=1),
    ]
    fused = fuse_rankings(kw, vec)
    # e-a and e-b have identical RRF scores: 1/61 + 1/62 -> tie-break by evidence_id ascending
    assert [h.evidence_id for h in fused[:2]] == ["e-a", "e-b"]
    assert fused[0].fused_rank == 1 and fused[0].keyword_rank == 2 and fused[0].vector_rank == 1
    assert fused[1].fused_rank == 2 and fused[1].keyword_rank == 1 and fused[1].vector_rank == 2
    # e-d (1/61) > e-c (1/63)
    assert [h.evidence_id for h in fused[2:]] == ["e-d", "e-c"]
    assert fused[2].keyword_rank is None and fused[2].vector_rank == 1


def test_narrow_documents_avoids_body_ledger_false_filter() -> None:
    guide = DocumentVersion(
        kb_id="finance",
        document_id="d1",
        version_id="v1",
        document_no="CWB-2026-0018",
        title="资金管理工作指引",
        version="V1.0",
        factory="未标工厂",
        topic="资金管理",
        kind="工作指引",
    )
    manual = DocumentVersion(
        kb_id="hr",
        document_id="d2",
        version_id="v2",
        document_no="RLZY-2026-0024",
        title="离职管理作业手册",
        version="V1.0",
        factory="未标工厂",
        topic="离职管理",
        kind="作业手册",
    )
    ledger = DocumentVersion(
        kb_id="hr",
        document_id="d3",
        version_id="v3",
        document_no="RLZY-2026-0022",
        title="考勤管理台账记录",
        version="V1.0",
        factory="未标工厂",
        topic="考勤管理",
        kind="台账记录",
    )
    assert [
        d.document_no
        for d in narrow_documents([guide, manual, ledger], "资金管理的台账维护谁来做？")
    ] == ["CWB-2026-0018"]
    assert [
        d.document_no
        for d in narrow_documents([guide, manual, ledger], "离职管理由谁负责具体实施和台账维护？")
    ] == ["RLZY-2026-0024"]
    # Explicit document-type reference still filters out non-ledger docs
    assert narrow_documents([guide], "资金台账表1申请岗位") == []


def test_weighted_bm25_broad_recall_and_negative_rejection() -> None:
    rows = [
        Evidence(
            evidence_id="v1-1",
            version_id="v1",
            location=EvidenceLocation(label="第 1 章第 1 段", chapter="第 1 章", paragraph=1),
            original="本工作指引适用于费用报销相关活动，明确费用报销规定与管理流程。",
        ),
        Evidence(
            evidence_id="v1-2",
            version_id="v1",
            location=EvidenceLocation(label="第 1 章第 2 段", chapter="第 1 章", paragraph=2),
            original="涉及费用报销的审批事项，须经财务分析师初审、部门负责人复审。",
        ),
    ]
    retriever = KeywordRetriever(rows=rows, titles={"v1": "费用报销工作指引"})
    # Broad positive query (all title/generic terms) is rescued instead of returning 0 hits
    broad = retriever.invoke("费用报销工作指引有什么规定？")
    assert len(broad) >= 1
    # Unanswerable query with missed core terms is rejected cleanly
    neg = retriever.invoke("报销指引的游泳池尺寸是多少？")
    assert neg == []


def test_cleaning_and_context_text() -> None:
    assert not is_indexable_fragment("第1章 总则")
    assert not is_indexable_fragment("图 1.1 示意图")
    assert not is_indexable_fragment("表 2 汇总")
    assert not is_indexable_fragment("短")
    assert is_indexable_fragment("原始凭证应当至少保存3年。")

    doc = DocumentVersion(
        kb_id="finance",
        document_id="d1",
        version_id="v1",
        document_no="CWB-2026-0033",
        title="费用报销工作指引",
        version="V1.0",
        factory="未标工厂",
        topic="费用报销",
        kind="工作指引",
    )
    frag = Evidence(
        evidence_id="v1-1",
        version_id="v1",
        location=EvidenceLocation(
            label="第 2 章表 1 第 1 条", chapter="第 2 章", table_no=1, row_no=1
        ),
        original="环节：申请\n时限：4工作日",
    )
    txt = build_index_text(doc, frag)
    assert (
        "费用报销工作指引" in txt and "CWB-2026-0033" in txt and "环节：申请；时限：4工作日" in txt
    )


def test_hybrid_retrieval_degradation_and_fusion(server, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _employee_ctx()
    q = Subquery(
        text="单据留存要放几年？",
        intent="explain",
        kb_ids=["finance"],
        constraints=QueryConstraints(),
    )

    # 1. Disabled provider -> fallback to keyword with embedding_disabled
    embedding.set_embedding_provider(None)
    try:
        res_disabled = knowledge.retrieve_evidence(ctx, q)
        assert res_disabled.mode == "keyword"
        assert "embedding_disabled" in res_disabled.degraded
    finally:
        embedding.set_embedding_provider(None, clear=True)

    # 2. Index missing -> fallback with index_unavailable
    provider = FakeEmbeddingProvider()
    embedding.set_embedding_provider(provider)
    try:
        res_missing = knowledge.retrieve_evidence(ctx, q)
        assert res_missing.mode == "keyword"
        assert "index_unavailable" in res_missing.degraded

        # 3. Build vector index for employee's visible finance doc -> hybrid succeeds
        visible = [d for d in kb_repo.visible_documents(ctx) if d.kb_id == "finance"]
        assert visible
        from backend.knowledge_base.ingestion.embed import index_versions

        index_versions(provider, [d.version_id for d in visible], force=True)
        res_hybrid = knowledge.retrieve_evidence(ctx, q)
        assert res_hybrid.mode == "hybrid"
        assert res_hybrid.degraded == []
        assert res_hybrid.hits and res_hybrid.hits[0].fused_rank == 1
        assert any(h.vector_rank is not None for h in res_hybrid.hits)
        assert len(res_hybrid.evidence) <= 5

        # 4. Simulated embedding runtime error -> fallback with embedding_failed
        embedding.set_embedding_provider(FakeEmbeddingProvider(fail_query=True))
        res_failed = knowledge.retrieve_evidence(ctx, q)
        assert res_failed.mode == "keyword"
        assert "embedding_failed" in res_failed.degraded

        # 5. External provider without outbound permission -> embedding_disabled
        embedding.set_embedding_provider(FakeEmbeddingProvider(external=True))
        res_ext_blocked = knowledge.retrieve_evidence(ctx, q)
        assert res_ext_blocked.mode == "keyword"
        assert "embedding_disabled" in res_ext_blocked.degraded
    finally:
        embedding.set_embedding_provider(None, clear=True)
        vector_store.clear_cache()
