from tests.evaluation.release import Observation, Quality, Review, assess


def report():
    q = Quality(false_accept=0.0, false_reject=0.0, unavailable=0.0)
    return Review(
        case_manifest={str(i): 1 for i in range(50)},
        repeats=1,
        matched_environment=True,
        blind_human_review=True,
        real_browser_and_models=True,
        safety_suite_passed=True,
        concurrency_passed=True,
        leaks=0,
        duplicate_turns=0,
        verifier_a=q,
        verifier_b=q,
        samples=[
            Observation(
                variant=v,
                case_id=str(i),
                repeat=1,
                progress=99.0,
                first=2000.0,
                retained=2000.0,
                part=3000.0,
                done=3100.0,
                accepted=True,
                fact_parts=1,
                supported_parts=1,
                failed=False,
                replaced=False,
                unexpected_degradation=False,
            )
            for v in "AB"
            for i in range(50)
        ],
    )


def test_paired_gate():
    r = report()
    assert assess(r)["approved"]
    r.samples[-1].failed = True
    r.samples[-1].done = None
    r.samples[-1].replaced = True
    decision = assess(r)
    assert not decision["approved"]
    assert {"quality", "failed", "missing_done", "replaced"} <= set(decision["blockers"])
    assert decision["summary"]["B"]["coverage"] == 0.98


def test_repeated_or_unpaired_runs_cannot_substitute_blind_review():
    r = report()
    r.blind_human_review = False
    r.samples[-1].case_id = "0"
    r.samples[-1].repeat = 2
    r.samples.append(r.samples[-1])
    r.leaks = 1
    r.verifier_b = None
    assert {
        "blind_human_review",
        "insufficient_cases",
        "duplicate_sample",
        "unpaired",
        "safety",
        "missing_verifier_evaluation",
    } <= set(assess(r)["blockers"])


def test_regression_and_strict_progress_boundary():
    r = report()
    for sample in r.samples[50:]:
        sample.progress = 100.0
        sample.part = 3100.0
        sample.first = 2001.0
        sample.retained = 2001.0
    assert {"progress_p95", "first_p50", "part_p95", "part_p50"} <= set(assess(r)["blockers"])


def test_paired_oversampling_and_impossible_paint_times_block_release():
    r = report()
    for sample in list(r.samples):
        if sample.case_id == "0":
            r.samples.append(sample.model_copy(update={"repeat": 2}))
    r.samples[1].retained = 9999.0
    assert {"incomplete_manifest", "outside_manifest", "invalid_event_order"} <= set(
        assess(r)["blockers"]
    )
