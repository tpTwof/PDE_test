import json

"""Failures, missing clauses, and irrelevant citations must not inflate quality."""

from types import SimpleNamespace

import httpx
import pytest

from tests.evaluation import runner
from tests.evaluation.dataset import EvaluationCase, ExpectedAnswer
from tests.mock_llm import _plan_query


@pytest.mark.parametrize(
    ("question", "n"),
    [
        ("库存有多少？采购联系人是谁?", 2),
        ("库存有多少？", 1),
        ("库存有多少? 另外采购联系人是谁？", 2),
    ],
)
def test_mock_splits_adjacent_questions(question, n):
    plan = _plan_query(
        json.dumps({"question": question, "messages": [], "kb_catalog": [], "contexts": []})
    )
    assert len(plan.subqueries) == n
    assert all(q.text.strip("？? ") for q in plan.subqueries)


@pytest.mark.parametrize("failure", ["network", "missing", "wrong_citation"])
def test_failed_factual_part_stays_in_denominators(monkeypatch, failure):
    expected = ExpectedAnswer(intent="lookup", status="answered", evidence_ids=["wanted"])
    case = EvaluationCase(id="X", user_id="reader", questions=["q"], expected=[expected])
    for name in ("_grant_evaluator", "_restore_evaluator"):
        monkeypatch.setattr(runner, name, lambda *args: None)

    def post(path, headers, json):
        assert headers["X-Chat-Stream-Version"] == "2"
        if failure == "network":
            raise httpx.ReadTimeout("private")
        return SimpleNamespace(raise_for_status=lambda: None, text="")

    parts = [{"part_no": 1, "status": "answered", "citations": [{}], "text": "fact"}]
    traces = [
        {
            "part_no": 1,
            "intent": "lookup",
            "kb_ids": [],
            "hits": [
                {"evidence_id": "wanted", "selected_rank": 1, "is_cited": False},
                {"evidence_id": "wrong", "selected_rank": 2, "is_cited": True},
            ],
        }
    ]
    if failure == "missing":
        parts.clear()
        traces.clear()
    response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"parts": traces})
    client = SimpleNamespace(cookies={}, post=post, get=lambda path: response)
    monkeypatch.setattr(
        runner, "_parse_sse", lambda text: ({"turn_id": "t", "conversation_id": "c"}, parts, {})
    )
    results, summary = runner.run_cases([case], client, lambda *args: None)
    assert summary["acceptance_rate"] == summary["target_citation_rate"] == 0
    assert summary["hit_at_6"] == summary["citation_coverage"] == int(failure == "wrong_citation")
    assert summary["failed_cases"] == int(failure == "network")
    if failure == "network":
        assert summary["median_turn_ms"] is None
        assert results[0].failure_type == "ReadTimeout"
        assert "private" not in repr(results)
