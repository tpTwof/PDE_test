"""52-case structured offline evaluation dataset for P2 (R05-R07, R09)."""

from typing import Literal

from pydantic import Field, PositiveInt

from backend.chat.schema import Intent
from backend.core.schema import ID, Schema

PartStatus = Literal[
    "answered", "clarify", "no_evidence", "unsupported", "evidence_only", "direct_reply"
]


class ExpectedAnswer(Schema):
    turn_no: PositiveInt = 1
    part_no: PositiveInt = 1
    intent: Intent
    kb_ids: list[ID] = Field(default_factory=list)
    evidence_ids: list[ID] = Field(default_factory=list)
    status: PartStatus
    facts: list[str] = Field(default_factory=list)


class EvaluationCase(Schema):
    id: ID
    user_id: ID
    questions: list[str] = Field(min_length=1)
    expected: list[ExpectedAnswer] = Field(min_length=1)
    category: str = "general"


class EvaluationResult(Schema):
    id: ID
    is_intent_correct: bool
    is_routing_correct: bool
    has_hit_at_3: bool | None = None
    has_hit_at_6: bool | None = None
    is_accepted: bool
    failed_turn: PositiveInt | None = None
    failure_type: str | None = None
    turn_latencies_ms: list[int] = Field(default_factory=list)


def build_cases() -> list[EvaluationCase]:
    """Return 52 independent evaluation cases spanning HR & Finance."""
    return [
        # --- 1. Exact Table & Document Lookups (12 cases) ---
        EvaluationCase(
            id="E01",
            user_id="employee",
            category="exact",
            questions=["按 RLZY-2026-0034 表 7，申请交给谁？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["绩效专员"],
                )
            ],
        ),
        EvaluationCase(
            id="E02",
            user_id="employee",
            category="exact",
            questions=["按 RLZY-2026-0034 第 2 章 表 7，申请交给谁？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["绩效专员"],
                )
            ],
        ),
        EvaluationCase(
            id="E03",
            user_id="employee",
            category="exact",
            questions=["RLZY-2026-0029 表 1 申请时限是多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["75064331da465d6b9ba77e69aabbdedb-5"],
                    status="answered",
                    facts=["2工作日"],
                )
            ],
        ),
        EvaluationCase(
            id="E04",
            user_id="employee",
            category="exact",
            questions=["RLZY-2026-0034 表 1 申请时限是多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["d59108b279575ebdba4ef111888d3924-5"],
                    status="answered",
                    facts=["3工作日"],
                )
            ],
        ),
        EvaluationCase(
            id="E05",
            user_id="employee",
            category="exact",
            questions=["CWB-2026-0033 表 1 申请要多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["f8a1b73aaf99586c87bb3ea30569e1ba-5"],
                    status="answered",
                    facts=["4工作日"],
                )
            ],
        ),
        EvaluationCase(
            id="E06",
            user_id="employee",
            category="exact",
            questions=["报销指引表 1 的申请由谁负责？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["f8a1b73aaf99586c87bb3ea30569e1ba-5"],
                    status="answered",
                    facts=["审计专员"],
                )
            ],
        ),
        EvaluationCase(
            id="E07",
            user_id="finance",
            category="exact",
            questions=["CWB-2026-0035 表 1 申请岗位是谁？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["869e80d3ace55e08a39677ff7a5edc95-5"],
                    status="answered",
                    facts=["出纳"],
                )
            ],
        ),
        EvaluationCase(
            id="E08",
            user_id="finance",
            category="exact",
            questions=["CWB-2026-0032 表 1 申请时限是多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["0a2d6fda838e5744b016a28862f1b917-5"],
                    status="answered",
                    facts=["2工作日"],
                )
            ],
        ),
        EvaluationCase(
            id="E09",
            user_id="finance",
            category="exact",
            questions=["CWB-2026-0027 表 1 申请由谁负责？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["b74d0520ce8a5b6d955218a5351d7322-5"],
                    status="answered",
                    facts=["成本会计"],
                )
            ],
        ),
        EvaluationCase(
            id="E10",
            user_id="finance",
            category="exact",
            questions=["CWB-2026-0018 表 1 申请时限多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["6110ea8ee7a65256ab554ff53c2de62d-5"],
                    status="answered",
                    facts=["4工作日"],
                )
            ],
        ),
        EvaluationCase(
            id="E11",
            user_id="hr",
            category="exact",
            questions=["RLZY-2026-0024 表 1 申请岗位是谁？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["3457e349488556d388056d6ff8e2a8fd-5"],
                    status="answered",
                    facts=["员工关系专员"],
                )
            ],
        ),
        EvaluationCase(
            id="E12",
            user_id="hr",
            category="exact",
            questions=["RLZY-2026-0019 表 1 申请要多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["f6eed988cb155f6aabbc1777bc0ea9d9-5"],
                    status="answered",
                    facts=["1工作日"],
                )
            ],
        ),
        # --- 2. Semantic / Colloquial & Explain Queries (8 cases) ---
        EvaluationCase(
            id="S01",
            user_id="employee",
            category="semantic",
            questions=["费用报销相关原始记录与凭证须至少保存几年？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["3年"],
                )
            ],
        ),
        EvaluationCase(
            id="S02",
            user_id="employee",
            category="semantic",
            questions=["费用报销工作指引的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["finance"],
                    evidence_ids=["f8a1b73aaf99586c87bb3ea30569e1ba-3"],
                    status="answered",
                    facts=["费用报销"],
                )
            ],
        ),
        EvaluationCase(
            id="S03",
            user_id="employee",
            category="semantic",
            questions=["考勤管理作业手册的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["hr"],
                    evidence_ids=[
                        "75064331da465d6b9ba77e69aabbdedb-3",
                        "d59108b279575ebdba4ef111888d3924-3",
                    ],
                    status="answered",
                    facts=["考勤管理"],
                )
            ],
        ),
        EvaluationCase(
            id="S04",
            user_id="hr",
            category="semantic",
            questions=["离职管理作业手册的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["hr"],
                    evidence_ids=["3457e349488556d388056d6ff8e2a8fd-3"],
                    status="answered",
                    facts=["离职管理"],
                )
            ],
        ),
        EvaluationCase(
            id="S05",
            user_id="hr",
            category="semantic",
            questions=["社保公积金管理作业手册的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["社保公积金"],
                )
            ],
        ),
        EvaluationCase(
            id="S06",
            user_id="finance",
            category="semantic",
            questions=["预算管理作业手册的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["预算管理"],
                )
            ],
        ),
        EvaluationCase(
            id="S07",
            user_id="finance",
            category="semantic",
            questions=["资金管理工作指引的适用范围是什么？"],
            expected=[
                ExpectedAnswer(
                    intent="explain",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["资金管理"],
                )
            ],
        ),
        EvaluationCase(
            id="S08",
            user_id="hr",
            category="semantic",
            questions=["RLZY-2026-0036 表 1 申请时限是多久？"],
            expected=[
                ExpectedAnswer(
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["eda619f9f4f753018443f558740d1027-5"],
                    status="answered",
                    facts=["5工作日"],
                )
            ],
        ),
        # --- 3. Multi-part & Cross-KB Compound Queries (8 cases) ---
        EvaluationCase(
            id="M01",
            user_id="employee",
            category="multipart",
            questions=["两江考勤手册和报销指引的表 1，申请各要多久？"],
            expected=[
                ExpectedAnswer(
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    evidence_ids=["d59108b279575ebdba4ef111888d3924-5"],
                    status="answered",
                    facts=["3工作日"],
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    evidence_ids=["f8a1b73aaf99586c87bb3ea30569e1ba-5"],
                    status="answered",
                    facts=["4工作日"],
                ),
            ],
        ),
        EvaluationCase(
            id="M02",
            user_id="employee",
            category="multipart",
            questions=["比较一下两江考勤手册和报销指引的表 1 申请时限"],
            expected=[
                ExpectedAnswer(
                    part_no=1,
                    intent="compare",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["3工作日"],
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="compare",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
            ],
        ),
        EvaluationCase(
            id="M03",
            user_id="employee",
            category="multipart",
            questions=["按 RLZY-2026-0034 表 7 申请交给谁？另外 CWB-2026-0033 表 1 申请要多久？"],
            expected=[
                ExpectedAnswer(
                    part_no=1, intent="lookup", kb_ids=["hr"], status="answered", facts=["绩效专员"]
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
            ],
        ),
        EvaluationCase(
            id="M04",
            user_id="employee",
            category="multipart",
            questions=[
                "按 RLZY-2026-0034 表 7 申请交给谁？另外 CWB-2026-0035 表 1 申请岗位是什么？"
            ],
            expected=[
                ExpectedAnswer(
                    part_no=1, intent="lookup", kb_ids=["hr"], status="answered", facts=["绩效专员"]
                ),
                ExpectedAnswer(part_no=2, intent="lookup", status="no_evidence"),
            ],
        ),
        EvaluationCase(
            id="M05",
            user_id="finance",
            category="multipart",
            questions=[
                "按 RLZY-2026-0034 表 7 申请交给谁？另外 CWB-2026-0035 表 1 申请岗位是什么？"
            ],
            expected=[
                ExpectedAnswer(
                    part_no=1, intent="lookup", kb_ids=["hr"], status="answered", facts=["绩效专员"]
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["出纳"],
                ),
            ],
        ),
        EvaluationCase(
            id="M06",
            user_id="finance",
            category="multipart",
            questions=["CWB-2026-0032 表 1 申请要多久？CWB-2026-0027 表 1 申请由谁负责？"],
            expected=[
                ExpectedAnswer(
                    part_no=1,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["2工作日"],
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["成本会计"],
                ),
            ],
        ),
        EvaluationCase(
            id="M07",
            user_id="hr",
            category="multipart",
            questions=["RLZY-2026-0024 表 1 申请岗位是谁？；RLZY-2026-0019 表 1 申请要多久？"],
            expected=[
                ExpectedAnswer(
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["员工关系专员"],
                ),
                ExpectedAnswer(
                    part_no=2,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["1工作日"],
                ),
            ],
        ),
        EvaluationCase(
            id="M08",
            user_id="employee",
            category="multipart",
            questions=["按 RLZY-2026-0029 表 1 申请要多久？另外我的报销到账了吗？"],
            expected=[
                ExpectedAnswer(
                    part_no=1, intent="lookup", kb_ids=["hr"], status="answered", facts=["2工作日"]
                ),
                ExpectedAnswer(part_no=2, intent="personal_status", status="unsupported"),
            ],
        ),
        # --- 4. Multi-turn Follow-ups, Clarification & Cross-KB Coreference (8 cases) ---
        EvaluationCase(
            id="C01",
            user_id="employee",
            category="multiturn",
            questions=["按 RLZY-2026-0034 表 7，申请交给谁？", "那时限呢？"],
            expected=[
                ExpectedAnswer(
                    turn_no=1, intent="lookup", kb_ids=["hr"], status="answered", facts=["绩效专员"]
                ),
                ExpectedAnswer(
                    turn_no=2, intent="lookup", kb_ids=["hr"], status="answered", facts=["3工作日"]
                ),
            ],
        ),
        EvaluationCase(
            id="C02",
            user_id="employee",
            category="multiturn",
            questions=["考勤手册表 1 申请要多久？", "两江工厂", "换成未标工厂的呢？"],
            expected=[
                ExpectedAnswer(turn_no=1, intent="lookup", kb_ids=["hr"], status="clarify"),
                ExpectedAnswer(
                    turn_no=2, intent="lookup", kb_ids=["hr"], status="answered", facts=["3工作日"]
                ),
                ExpectedAnswer(
                    turn_no=3, intent="lookup", kb_ids=["hr"], status="answered", facts=["2工作日"]
                ),
            ],
        ),
        EvaluationCase(
            id="C03",
            user_id="employee",
            category="multiturn",
            questions=["两江考勤手册和报销指引的表 1，申请各要多久？", "财务那份的责任岗位是谁？"],
            expected=[
                ExpectedAnswer(
                    turn_no=1,
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["3工作日"],
                ),
                ExpectedAnswer(
                    turn_no=1,
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
                ExpectedAnswer(
                    turn_no=2,
                    part_no=1,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["审计专员"],
                ),
            ],
        ),
        EvaluationCase(
            id="C04",
            user_id="employee",
            category="multiturn",
            questions=["两江考勤手册和报销指引的表 1，申请各要多久？", "那份的责任岗位是谁？"],
            expected=[
                ExpectedAnswer(
                    turn_no=1,
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["3工作日"],
                ),
                ExpectedAnswer(
                    turn_no=1,
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
                ExpectedAnswer(turn_no=2, part_no=1, intent="unclear", status="clarify"),
            ],
        ),
        EvaluationCase(
            id="C05",
            user_id="employee",
            category="multiturn",
            questions=["两江考勤手册和报销指引的表 1，申请各要多久？", "第一个的责任岗位是谁？"],
            expected=[
                ExpectedAnswer(
                    turn_no=1,
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["3工作日"],
                ),
                ExpectedAnswer(
                    turn_no=1,
                    part_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
                ExpectedAnswer(
                    turn_no=2,
                    part_no=1,
                    intent="lookup",
                    kb_ids=["hr"],
                    status="answered",
                    facts=["薪酬专员"],
                ),
            ],
        ),
        EvaluationCase(
            id="C06",
            user_id="employee",
            category="multiturn",
            questions=["那份呢？"],
            expected=[ExpectedAnswer(intent="unclear", status="clarify")],
        ),
        EvaluationCase(
            id="C07",
            user_id="employee",
            category="multiturn",
            questions=["考勤手册表 1"],
            expected=[ExpectedAnswer(intent="lookup", kb_ids=["hr"], status="clarify")],
        ),
        EvaluationCase(
            id="C08",
            user_id="finance",
            category="multiturn",
            questions=[
                "CWB-2026-0035 表 1 申请岗位",
                "那时限呢？",
                "那责任岗位呢？",
                "那时限呢？",
            ],
            expected=[
                ExpectedAnswer(
                    turn_no=1,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["出纳"],
                ),
                ExpectedAnswer(
                    turn_no=2,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
                ExpectedAnswer(
                    turn_no=3,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["出纳"],
                ),
                ExpectedAnswer(
                    turn_no=4,
                    intent="lookup",
                    kb_ids=["finance"],
                    status="answered",
                    facts=["4工作日"],
                ),
            ],
        ),
        # --- 5. Authorization & Isolation (8 cases) ---
        EvaluationCase(
            id="A01",
            user_id="employee",
            category="auth",
            questions=["CWB-2026-0035 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A02",
            user_id="employee",
            category="auth",
            questions=["CWB-2026-0027 表 1 申请时限"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A03",
            user_id="employee",
            category="auth",
            questions=["RLZY-2026-0024 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A04",
            user_id="employee",
            category="auth",
            questions=["RLZY-2026-0019 表 1 申请时限"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A05",
            user_id="hr",
            category="auth",
            questions=["CWB-2026-0035 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A06",
            user_id="finance",
            category="auth",
            questions=["RLZY-2026-0024 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A07",
            user_id="admin",
            category="auth",
            questions=["CWB-2026-0035 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        EvaluationCase(
            id="A08",
            user_id="admin",
            category="auth",
            questions=["RLZY-2026-0024 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
        # --- 6. Out-of-Scope & Negative Precision Checks (8 cases) ---
        EvaluationCase(
            id="N01",
            user_id="employee",
            category="negative",
            questions=["我的钱到账了吗？"],
            expected=[ExpectedAnswer(intent="personal_status", status="unsupported")],
        ),
        EvaluationCase(
            id="N02",
            user_id="employee",
            category="negative",
            questions=["帮我提交报销申请"],
            expected=[ExpectedAnswer(intent="action_request", status="unsupported")],
        ),
        EvaluationCase(
            id="N03",
            user_id="employee",
            category="negative",
            questions=["请帮我审批这条请假单"],
            expected=[ExpectedAnswer(intent="action_request", status="unsupported")],
        ),
        EvaluationCase(
            id="N04",
            user_id="employee",
            category="negative",
            questions=["我上个月的加班审核过了吗？"],
            expected=[ExpectedAnswer(intent="personal_status", status="unsupported")],
        ),
        EvaluationCase(
            id="N05",
            user_id="employee",
            category="negative",
            questions=["按 RLZY-2026-0034 第 1 章表 7 申请交给谁"],
            expected=[ExpectedAnswer(intent="lookup", kb_ids=["hr"], status="no_evidence")],
        ),
        EvaluationCase(
            id="N06",
            user_id="employee",
            category="negative",
            questions=["按 RLZY-2026-0034 表 7 第 2 行申请交给谁"],
            expected=[ExpectedAnswer(intent="lookup", kb_ids=["hr"], status="no_evidence")],
        ),
        EvaluationCase(
            id="N07",
            user_id="employee",
            category="negative",
            questions=["RLZY-2026-0034 V2.0 表 7 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", kb_ids=["hr"], status="no_evidence")],
        ),
        EvaluationCase(
            id="N08",
            user_id="employee",
            category="negative",
            questions=["XYZ-2000-9999 表 1 申请岗位"],
            expected=[ExpectedAnswer(intent="lookup", status="no_evidence")],
        ),
    ]
