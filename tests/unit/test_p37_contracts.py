"""Protocol, destination and checkpoint boundaries for P3.7."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from backend.chat import service
from backend.chat.schema import ChatRequest, QueryPlanResult, RagAnswerResult, RouterResult
from backend.core.config import model_role, settings, valid_destination
from backend.core.exceptions import Failure
from backend.infrastructure import llm


@pytest.mark.parametrize(
    "url,external,ok",
    [
        ("https://api.example.com", True, True),
        ("https://api.example.com", False, False),
        ("http://127.0.0.1:8080/v1", False, True),
        ("https://127.0.0.1:8080/v1", True, False),
        ("https://user@10.0.0.2/v1", False, False),
        ("http://169.254.169.254", False, False),
        ("https://[::1]:8080/v1", False, True),
    ],
)
def test_role_destination(url, external, ok):
    assert valid_destination(url, external) is ok


def test_independent_credentials(monkeypatch):
    monkeypatch.setattr(settings, "deepseek_api_key", SecretStr("main"))
    generation = model_role("generation")
    monkeypatch.setattr(settings, "planner_llm_base_url", "https://different.example.com")
    assert not model_role("planner").api_key.get_secret_value()
    monkeypatch.setattr(settings, "planner_llm_is_external", False)
    monkeypatch.setattr(settings, "planner_llm_model", "private")
    assert not model_role("planner").enabled
    monkeypatch.setattr(settings, "planner_llm_base_url", "http://10.0.0.2/v1")
    assert model_role("planner").enabled
    assert model_role("planner").api_key != generation.api_key
    assert model_role("generation") == generation


@pytest.mark.parametrize(
    "fault", ["name", "multiple", "duplicate", "truncated", "valid", "disabled"]
)
def test_tool_boundary(monkeypatch, fault):
    monkeypatch.setattr(settings, "allow_external_query", fault != "disabled")
    monkeypatch.setattr(settings, "router_llm_enabled", True)
    monkeypatch.setattr(settings, "router_llm_is_external", True)
    monkeypatch.setattr(settings, "router_llm_api_key", SecretStr("mock"))
    raw = '{"intent":"business","confidence":1}'
    if fault == "duplicate":
        raw = raw[:-1] + ',"confidence":0}'
    fn = SimpleNamespace(name="Other" if fault == "name" else "RouterResult", arguments=raw)
    call = SimpleNamespace(type="function", function=fn)
    choice = SimpleNamespace(
        finish_reason="length" if fault == "truncated" else "tool_calls",
        message=SimpleNamespace(tool_calls=[call] * (2 if fault == "multiple" else 1)),
    )
    create = AsyncMock(return_value=SimpleNamespace(choices=[choice]))
    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda **kw: SimpleNamespace(async_client=SimpleNamespace(create=create)),
    )
    coro = llm.structured_router(RouterResult, "system", "test@example.org")
    if fault == "valid":
        assert asyncio.run(coro).intent == "business"
        assert "test@example.org" not in str(create.call_args)
    else:
        with pytest.raises(RuntimeError if fault == "disabled" else ValueError):
            asyncio.run(coro)
    assert create.await_count == int(fault != "disabled")


def test_only_lossless_repairs():
    raw = '{"subqueries":[{"base_query_id":null,"text":"question","intent":"lookup"}]}'
    assert (
        llm.parse_model_json(QueryPlanResult, "```json\n" + raw + "\n```")
        .subqueries[0]
        .base_query_id
        is None
    )
    for broken in (
        "prefix" + raw,
        raw + "trailing",
        raw + raw,
        raw.replace('"intent"', '"intent":"explain","intent"'),
        " " * 32769 + raw,
    ):
        with pytest.raises(ValueError):
            llm.parse_model_json(QueryPlanResult, broken)
    for indices in ("[true]", "[0]", '["1"]'):
        with pytest.raises(ValueError):
            llm.parse_model_json(
                RagAnswerResult, '{"answerable":true,"answer":"a","cited_indices":' + indices + "}"
            )


def test_unknown_memory_never_reinstates_scoped_state(monkeypatch):
    ctx = SimpleNamespace(can_send_query_externally=True)
    item = SimpleNamespace(conversation_id="conversation", checkpoint_id="cp")
    refs = [{"evidence_id": "e", "version_id": "v", "revision": 1}]
    monkeypatch.setattr(service.conv_repo, "load_memory", lambda *_: ("cached", 2, refs))
    assert service._restore_memory(ctx, item, {}) is None

    def revoked(ctx, refs, purpose):
        assert purpose == "generate"
        raise Failure(404)

    monkeypatch.setattr(service.knowledge, "verify_access", revoked)
    assert service._restore_memory(ctx, item, {"scoped_memory": True}) is None


def test_selection_rejects_client_filters():
    with pytest.raises(ValueError):
        ChatRequest(
            question="x", selection={"clarification_id": "a", "option_id": "b", "factory": "x"}
        )


def test_embedding_does_not_inherit_generation(monkeypatch):
    from backend.chat.schema import Subquery
    from backend.knowledge_base import service as kb
    from backend.knowledge_base.schema import EvidenceRef

    provider = SimpleNamespace(
        is_external=True, embed_query=lambda _: pytest.fail("unexpected export")
    )
    monkeypatch.setattr(kb, "get_embedding_provider", lambda: provider)
    monkeypatch.setattr(kb.repository, "all_embeddable", lambda *_: True)
    monkeypatch.setattr(kb.repository, "allowed_groups", lambda *_: set())
    ctx = SimpleNamespace(can_send_query_externally=True)
    ref = EvidenceRef(evidence_id="old", version_id="v", revision=2)
    query = Subquery(text="derived", kb_ids=["kb"], intent="lookup", source_refs=[ref])
    for historical_block in (False, True):
        query.embedding_restricted = historical_block
        assert kb._vector_hits(ctx, query, ["v"], set()) == (False, [], ["embedding_disabled"])


def test_source_revoked_before_verification(monkeypatch):
    from backend.chat import evidence_scope
    from backend.knowledge_base.schema import EvidenceRef

    old = EvidenceRef(evidence_id="derived", version_id="old", revision=2)
    current = EvidenceRef(evidence_id="current", version_id="current", revision=3)
    scope = evidence_scope.Scope([], [(current, None, None)], True, sources=(old,))
    monkeypatch.setattr(evidence_scope, "recheck_turn", lambda ctx: None)

    def check(ctx, refs, purpose):
        if purpose == "generate" and old in refs:
            raise Failure(404)

    monkeypatch.setattr(evidence_scope.knowledge, "verify_access", check)
    with pytest.raises(Failure):
        evidence_scope.recheck_scope(None, scope)


def test_transport_failure_does_not_search_across_all_bases(monkeypatch):
    from backend.chat.nodes import intent
    from backend.knowledge_base.schema import KnowledgeBaseEntry

    planner = AsyncMock(side_effect=TimeoutError("private"))
    monkeypatch.setattr(intent, "structured", planner)
    catalog = [KnowledgeBaseEntry(kb_id=k, name=k, scope=k, examples=[]) for k in ("物流", "行政")]
    queries, _ = asyncio.run(intent._plan_queries_with_llm("还有呢", None, catalog, "", [], []))
    assert planner.await_count == 1 and not queries[0].kb_ids
    assert "超时" in queries[0].clarify_prompt and "private" not in queries[0].clarify_prompt
