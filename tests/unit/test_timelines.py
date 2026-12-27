from tests.evaluation.timelines import distribution, union


def test_overlaps_and_missing():
    assert (
        union([{"start_ms": a, "end_ms": b} for a, b in [(4, 9), (0, 6), (1, 3), (13, 15)]]) == 11
    )
    assert distribution([None, 1, 3]) == {"n": 2, "p50": 2, "p95": 3}
    assert distribution([])["p95"] is None


def test_six_rows_require_paired_facts_and_correct_citations():
    from tests.evaluation.live import STEPS, six_rows_match

    text = "；".join(f"{step}：{role}，{days}个工作日" for step, role, days in STEPS)
    refs = [
        {"document_no": "CWB-2026-0999", "location": {"table_no": 1, "row_no": i}}
        for i in range(1, 7)
    ]
    part = {"text": text, "citations": refs}
    assert six_rows_match(part)
    assert not six_rows_match({**part, "text": text.replace("1个", "11个")})
    assert not six_rows_match({**part, "text": text.replace("3个", "三个自然日而非3个自然日")})
    swapped = text.replace("出纳", "X").replace("档案员", "出纳").replace("X", "档案员")
    assert not six_rows_match({**part, "text": swapped})
    assert not six_rows_match({**part, "citations": refs[:-1] + refs[:1]})


def test_one_failed_sample_and_one_completed_without_increment():
    from tests.evaluation.timelines import aggregate

    result = aggregate(
        [
            'tcp_timing {"ok":false,"error":"TimeoutError"}',
            'tcp_timing {"ok":true,"part":15,"retained":15}',
        ]
    )
    assert result["counts"]["tcp_timing_failed"] == 1
    assert result["counts"]["tcp_timing_no_delta"] == 2
    assert result["groups"]["tcp_timing"]["total"] == 2
    assert result["groups"]["tcp_timing"]["part"]["n"] == 1
