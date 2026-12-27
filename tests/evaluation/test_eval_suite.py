from conftest import sign_in
from fastapi.testclient import TestClient

from tests.evaluation.dataset import build_cases
from tests.evaluation.runner import benchmark_concurrency, run_cases


def test_p2_evaluation_suite_50_plus_cases(
    server: TestClient, enable_mock_llm: None, monkeypatch
) -> None:
    from backend.chat.nodes import answer
    from tests.mock_llm import mock_structured

    async def stream(schema, instruction, payload, send):
        reply = await mock_structured(schema, instruction, payload)
        if reply.answerable:
            await send(reply.answer)
        return reply

    monkeypatch.setattr(answer, "stream_structured", stream)
    cases = build_cases()
    assert len(cases) >= 50

    results, summary = run_cases(cases, server, sign_in)
    failed = [r.id for r in results if not r.is_accepted]
    print("Mock regression", summary, failed)
    conc = benchmark_concurrency(server, sign_in, workers=5)
    print("Mock concurrency", conc)
    assert summary["failed_cases"] == 0
    assert summary["acceptance_rate"] >= 0.90, f"failed cases: {failed}, summary={summary}"
    assert summary["citation_coverage"] == 1.0, summary
    assert summary["unauthorized_leaks"] == 0, summary
    assert summary["median_turn_ms"] <= 2000, summary

    assert conc["samples"] == 50
    assert conc["duplicates"] == 0
    assert conc["failures"] == 0, conc
