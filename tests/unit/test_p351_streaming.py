import asyncio
from types import SimpleNamespace

import pytest

from backend.chat.nodes import answer
from backend.chat.schema import RagAnswerResult
from backend.core.config import settings
from backend.infrastructure import llm
from backend.infrastructure.verifier import Review
from backend.knowledge_base.schema import EvidenceRef
from tests.evaluation import verification


def test_mapping_preserves_distinct_locations_and_fails_closed(monkeypatch):
    refs = [EvidenceRef(version_id="v", evidence_id=k, revision=1) for k in ("a", "a", "b")]
    evidence = [SimpleNamespace(evidence_id=r.evidence_id, original="相同正文") for r in refs]
    result = SimpleNamespace(refs=refs, evidence=evidence)
    monkeypatch.setattr(settings, "deduplicate_evidence", False)
    assert answer._select_context_refs(result) == refs
    monkeypatch.setattr(settings, "deduplicate_evidence", True)
    assert answer._select_context_refs(result) == [refs[0], refs[2]]
    items = [(r, None, e) for r, e in zip(refs, evidence, strict=True)]
    reply = RagAnswerResult(answerable=True, answer="内容", cited_indices=[3, 1, 2])
    assert [r for r, _, _ in answer._cited_items(reply, items)] == [refs[2], refs[0]]
    reply.cited_indices.append(4)
    assert not answer._cited_items(reply, items)


def test_verification_opt_in_and_duplicate_keys(monkeypatch):
    monkeypatch.setattr(settings, "verifier_provider", "deepseek")
    monkeypatch.setattr(settings, "allow_external_query", True)
    with pytest.raises(ValueError, match="allow-external"):
        asyncio.run(verification.evaluate([]))
    with pytest.raises(ValueError, match="Duplicate"):
        llm.parse_model_json(Review, '{"complete":false,"complete":true,"findings":[]}')


@pytest.mark.parametrize(
    "scenario", ["refusal", "late_flag", "multiple", "truncated", "duplicate", "cancel"]
)
def test_stream_guard(monkeypatch, scenario):
    monkeypatch.setattr(settings, "allow_external_query", True)
    monkeypatch.setattr(settings, "deepseek_api_key", llm.SecretStr("mock"))
    class Stream:
        closed = False

        async def __aiter__(self):
            flag = "false" if scenario == "refusal" else "true"
            duplicate = ',"answerable":false' if scenario == "duplicate" else ""
            for i, chunk in enumerate(
                [
                    '{"answer":"未确认',
                    '内容","answerable":' + flag,
                    duplicate + ',"cited_indices":[1]}',
                ]
            ):
                fn = SimpleNamespace(name="RagAnswerResult" if i == 0 else None, arguments=chunk)
                call = SimpleNamespace(index=0, id="a", function=fn)
                delta = SimpleNamespace(
                    tool_calls=[call, call] if scenario == "multiple" else [call]
                )
                reason = "tool_calls" if i == 2 and scenario != "truncated" else None
                yield SimpleNamespace(
                    choices=[SimpleNamespace(index=0, delta=delta, finish_reason=reason)]
                )
                if i == 0:
                    assert not output

        async def close(self):
            self.closed = True

    stream = Stream()

    async def create(**kwargs):
        return stream

    monkeypatch.setattr(
        llm,
        "_get_client",
        lambda **kwargs: SimpleNamespace(async_client=SimpleNamespace(create=create)),
    )
    output = []

    async def send(value):
        if scenario == "cancel":
            raise asyncio.CancelledError
        output.append(value)

    coro = llm.stream_structured(RagAnswerResult, "system", "question", send)
    if scenario in ("refusal", "late_flag"):
        reply = asyncio.run(coro)
        assert "".join(output) == (reply.answer if reply.answerable else "")
    else:
        with pytest.raises(asyncio.CancelledError if scenario == "cancel" else ValueError):
            asyncio.run(coro)
    assert stream.closed
