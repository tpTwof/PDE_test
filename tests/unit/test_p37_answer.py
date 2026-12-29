"""P3.7 mixed permissions and a shared per-subquestion correction budget."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from backend.chat.nodes import answer
from backend.chat.schema import AnswerPartTrace, RagAnswerResult, Subquery
from backend.core.config import settings
from backend.core.exceptions import Failure
from backend.knowledge_base.schema import EvidenceRef, RetrievalResult


@pytest.fixture
def run_case(monkeypatch):
    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr("backend.chat.evidence_scope.recheck_turn", lambda ctx: None)
    ctx = SimpleNamespace(can_send_query_externally=True)
    generated, verified = [], []

    def run(outputs, reviews, restricted=None, intent="lookup", unrelated=False, local_only=False):
        rows = {"first": "配送时限三天", "second": "配送时限从收货日起算"}
        if restricted:
            rows["secret"] = restricted
        refs = [EvidenceRef(evidence_id=k, version_id=k, revision=1) for k in rows]

        def read(ctx, ref):
            k = ref.evidence_id
            topic = "工资" if k == "secret" and unrelated else "配送"
            return (
                SimpleNamespace(title=topic, topic=topic, document_no=k, version="1", kb_id="kb"),
                SimpleNamespace(original=rows[k], location=SimpleNamespace(label="第一段")),
            )

        def check(ctx, refs, purpose):
            if purpose == "generate" and any(r.version_id == "secret" for r in refs):
                raise Failure(404)

        async def generate(schema, instruction, payload):
            generated.append(payload)
            item = outputs.pop(0)
            if isinstance(item, Exception):
                raise item
            return RagAnswerResult(
                answerable=item is not None, answer="说明", cited_indices=item or []
            )

        async def verify(question, draft, evidence, **kwargs):
            verified.append(evidence)
            return reviews.pop(0)

        monkeypatch.setattr(answer.knowledge, "read_evidence", read)
        monkeypatch.setattr(answer.knowledge, "verify_access", check)
        monkeypatch.setattr(answer, "structured", generate)
        monkeypatch.setattr(answer, "verify", verify)
        query = Subquery(text="配送时限", intent=intent, kb_ids=["kb"], local_only=local_only)
        trace = AnswerPartTrace(intent=intent, kb_ids=["kb"], hits=[], elapsed_ms=0)
        return asyncio.run(
            answer._synthesize(ctx, query, refs, RetrievalResult(mode="keyword", refs=refs), trace)
        )

    return run, generated, verified


@pytest.mark.parametrize(
    ("unrelated", "intent", "expected"),
    [
        (True, "lookup", "answered"),
        (False, "lookup", "evidence_only"),
        (True, "compare", "evidence_only"),
    ],
)
def test_mixed(run_case, unrelated, intent, expected):
    run, generated, verified = run_case
    marker = "工资标准" if unrelated else "配送时限特殊情况除外"
    part = run([[1]], ["supported"], marker, intent, unrelated)
    assert part.status == expected
    assert marker not in str(generated + verified)
    if expected == "evidence_only":
        assert not generated and part.reason_code == "document_external_restricted"
        if not unrelated:
            assert marker in part.text and any(ref.version_id == "secret" for ref in part.refs)


@pytest.mark.parametrize(
    ("outputs", "reviews", "reason", "counts"),
    [
        ([None], [], "insufficient_support", (1, 0)),
        ([[], [99]], [], "citation_invalid", (2, 0)),
        ([ValueError("private"), [2]], ["insufficient"], "verification_failed", (2, 1)),
        ([[1], [2]], ["contradicted", "supported"], None, (2, 2)),
        ([[1]], ["invalid", "supported"], None, (1, 2)),
        ([[1]], ["invalid", "insufficient"], "verification_failed", (1, 2)),
        ([TimeoutError()], [], "generation_timeout", (1, 0)),
        ([RuntimeError("private")], [], "generation_unavailable", (1, 0)),
        ([[1]], ["rate_limited"], "provider_rate_limited", (1, 1)),
        ([[1]], ["invalid", "invalid"], "verification_unavailable", (1, 2)),
        ([httpx.ConnectError("private")], [], "generation_unavailable", (1, 0)),
        (
            [
                httpx.HTTPStatusError(
                    "private",
                    request=httpx.Request("POST", "https://example.org"),
                    response=httpx.Response(429),
                )
            ],
            [],
            "provider_rate_limited",
            (1, 0),
        ),
    ],
)
def test_correction(run_case, outputs, reviews, reason, counts):
    run, generated, verified = run_case
    part = run(outputs, reviews)
    assert (len(generated), len(verified)) == counts
    assert "private" not in str(generated + verified)
    assert part.reason_code == reason
    if reason == "insufficient_support":
        assert part.status == "no_evidence" and not part.refs
    elif reason:
        assert part.status == "evidence_only" and part.refs and "说明" not in part.text
    else:
        assert part.status == "answered"


@pytest.mark.parametrize(
    ("subject", "domain", "other"), [("物流", "供应链", "薪资"), ("备案", "法务", "设备")]
)
def test_retrieval_overlapping_generic_term(monkeypatch, subject, domain, other):
    """Run real keyword retrieval across documents sharing the same measure."""
    from backend.chat.evidence_scope import authorize_scope
    from backend.knowledge_base import repository, service
    from backend.knowledge_base.schema import DocumentVersion, Evidence, EvidenceLocation

    query = Subquery(text=f"{subject}时限", intent="lookup", kb_ids=["kb"])
    context = SimpleNamespace(can_send_query_externally=True)
    docs = {
        key: DocumentVersion(
            kb_id="kb",
            version_id=key,
            document_id=key,
            document_no=key,
            title=subject if key != "C" else other,
            version="1",
            factory="",
            kind="规范",
            topic=domain if key != "C" else other,
        )
        for key in ("A", "B", "C")
    }
    rows = {
        key: Evidence(
            evidence_id=key,
            version_id=key,
            location=EvidenceLocation(label="1"),
            original=f"{doc.title}时限为七天",
        )
        for key, doc in docs.items()
    }

    def check(ctx, refs, purpose):
        if purpose == "generate" and any(r.version_id == "C" for r in refs):
            raise Failure(404)

    monkeypatch.setattr("backend.chat.evidence_scope.recheck_turn", lambda ctx: None)
    monkeypatch.setattr(repository, "visible_documents", lambda ctx: list(docs.values()))
    monkeypatch.setattr(repository, "find_fragments", lambda ids, *args: [rows[k] for k in ids])
    monkeypatch.setattr(
        service, "read_evidence", lambda ctx, r: (docs[r.version_id], rows[r.evidence_id])
    )
    monkeypatch.setattr(service, "verify_access", check)
    result = service.retrieve_evidence(context, query, channel="keyword")
    assert {ref.version_id for ref in result.refs} == {"A", "B", "C"}
    scope = authorize_scope(context, query, result.refs, result)
    assert {ref.version_id for ref in scope.refs} == {"A", "B"}
    rows["C"].original += f"，但{subject}时限视情况延长。"
    scope = authorize_scope(context, query, result.refs, result)
    assert scope.blocked and not scope.refs


def test_restricted_query_and_local_model_chain(monkeypatch, run_case):
    run, generated, verified = run_case
    monkeypatch.setattr(settings, "generation_llm_is_external", False)
    monkeypatch.setattr(settings, "generation_llm_model", "local")
    monkeypatch.setattr(settings, "generation_llm_base_url", "http://127.0.0.1:8000/v1")
    monkeypatch.setattr(settings, "verifier_is_external", True)
    part = run([], [], "配送时限特殊情况除外")
    assert not generated and not verified and part.status == "evidence_only"
    monkeypatch.setattr(settings, "verifier_is_external", False)
    monkeypatch.setattr(settings, "verifier_model", "local")
    part = run([[3]], ["supported"], "配送时限特殊情况除外")
    assert part.status == "answered" and len(generated) == len(verified) == 1


@pytest.mark.parametrize("revoke", [True, False])
def test_late_summary_rechecks_source_before_call(monkeypatch, revoke):
    from langchain_core.messages import HumanMessage

    context = SimpleNamespace(can_send_query_externally=True)
    ref = EvidenceRef(version_id="v", evidence_id="e", revision=1)
    msg = HumanMessage(content="下一问", additional_kwargs={"external_allowed": True})
    req = answer._SummaryRequest(
        "cid", "checkpoint", context, [msg], "先前归档", 2, [ref.model_dump()]
    )
    monkeypatch.setattr(answer, "recheck", lambda ctx: None)
    monkeypatch.setattr(
        answer, "authorize", lambda ctx, cid: SimpleNamespace(checkpoint_id="checkpoint")
    )

    def check(ctx, refs, purpose):
        assert purpose == "generate" and refs == [ref]
        if revoke:
            raise Failure(404)

    monkeypatch.setattr(answer.knowledge, "verify_access", check)
    if revoke:
        with pytest.raises(Failure):
            answer._summary_input(req)
    else:
        text, sources = answer._summary_input(req)
        assert "先前归档" in text and sources == [ref.model_dump()]


def test_non_exportable_selection_blocks_generation(run_case):
    run, generated, verified = run_case
    part = run([], [], local_only=True)
    assert not generated and not verified
    assert part.status == "evidence_only" and part.reason_code == "document_external_restricted"
