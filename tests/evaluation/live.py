"""Isolated opt-in test. Never grant permissions in the application database."""

import argparse
import json
import logging
import os
import re
import sys
import tempfile
from time import perf_counter

QUESTION = "CWB-2026-0999 虚构活动报销原始记录和凭证必须保存几年？"


STEPS = [
    ("登记", "项目专员", 1),
    ("核价", "采购专员", 3),
    ("复核", "财务主管", 2),
    ("批准", "项目经理", 4),
    ("付款", "出纳", 5),
    ("归档", "档案员", 6),
]


def six_rows_match(part):
    """Conservative automated check for the synthetic table, not a human quality rating."""
    citations = part["citations"]
    if len(citations) != len(STEPS) or {
        (c["document_no"], c["location"].get("table_no"), c["location"].get("row_no"))
        for c in citations
    } != {("CWB-2026-0999", 1, i) for i in range(1, len(STEPS) + 1)}:
        return False
    text = re.sub(r"[\s*_]", "", part["text"])
    steps = "|".join(s for s, _, _ in STEPS)
    roles = "|".join(r for _, r, _ in STEPS)
    observed = {}
    for match in re.finditer(rf"({steps})((?:(?!{steps}).)*)", text):
        step, segment = match.groups()
        if step in observed:
            return False
        observed[step] = (
            re.findall(roles, segment),
            re.findall(r"(\d+|[一二两三四五六])个?工作日", segment),
        )
    for step, role, days in STEPS:
        people, times = observed.get(step, ([], []))
        allowed = {str(days), "零一二三四五六"[days]}
        if days == 2:
            allowed.add("两")
        if people != [role] or len(times) != 1 or times[0] not in allowed:
            return False
    return True


def tcp(client, key, question):
    from tests.evaluation.runner import _parse_sse

    start = perf_counter()
    times = {}
    lines = []
    drafts = {}
    first = {}
    origin = None
    surviving = {}
    chunks = 0
    event = ""
    with client.stream(
        "POST",
        "/api/v1/turns",
        headers={"Idempotency-Key": key, "X-Chat-Stream-Version": "2"},
        json={"question": question},
    ) as response:
        response.raise_for_status()
        for line in response.iter_lines():
            lines.append(line)
            if line.startswith("event: "):
                event = line[7:]
            if not line.startswith("data: "):
                continue
            data = json.loads(line[6:])
            ms = round((perf_counter() - start) * 1000, 2)
            n = data.get("part_no")
            if event == "delta":
                drafts[n] = drafts.get(n, "") + data["delta"]
                if not data["delta"].strip():
                    continue
                chunks += 1
                first.setdefault(n, ms)
                surviving.setdefault(n, (n, data["attempt"], data["seq"]))
                origin = origin or surviving[n]
            if event == "status" and data["reset"]:
                first.pop(n, None)
                drafts.pop(n, None)
                surviving.pop(n, None)
            if event == "part":
                if drafts.get(n, "").strip() != data["text"].strip():
                    first.pop(n, None)
                    surviving.pop(n, None)
                if data["text"].strip():
                    first.setdefault(n, ms)
            times.setdefault(event, ms)
    meta, parts, _ = _parse_sse("\n".join(lines))
    retained = min(first.values(), default=None)
    return dict(
        times,
        request_id=meta["request_id"],
        turn_id=meta["turn_id"],
        chunks=chunks,
        retained=retained,
        origin=origin,
        replaced=origin is not None and origin not in surviving.values(),
        statuses=[p["status"] for p in parts],
        degraded=[d for p in parts for d in p["degraded"]],
    ), parts


def browser(url, pwd, question):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        app = pw.chromium.launch(channel="msedge", headless=True)
        page = app.new_page()
        page.request.post(
            url + "/api/v1/auth/login",
            headers={"origin": url},
            data={"username": "employee", "password": pwd},
            fail_on_status_code=True,
        )
        page.goto(url + "/?timing=1")
        page.evaluate(
            "() => {window.addEventListener('turn-timing',e=>window.result=e.detail,{once:true})}"
        )
        page.get_by_label("输入问题", exact=True).fill(question)
        page.get_by_label("发送", exact=True).click()
        log = page.locator(".progressLog button").last
        log.click()
        expanded = log.get_attribute("aria-expanded") == "true"
        page.wait_for_function("() => !!window.result", timeout=120000)
        result = page.evaluate("window.result")
        result["expanded"] = expanded
        result["collapsed"] = (
            page.locator(".progressLog button").last.get_attribute("aria-expanded") == "false"
        )
        app.close()
        return result


def run(args) -> None:
    if __name__ != "__main__" or "backend.core.config" in sys.modules:
        raise RuntimeError("Run in a fresh CLI process")
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(DATA_DIR=folder, DATABASE_URL=" ", CHECKPOINTER_URL=" ")
        os.environ["ALLOW_EXTERNAL_QUERY"] = "true"
        os.environ.update(
            DEMO_MODE="true",
            SSO_ENABLED="false",
            ADMIN_PASSWORD="",
            ALLOW_PASSWORD_LOGIN="true",
            COOKIE_SECURE="false",
        )
        if not args.configured:
            os.environ.update(ROUTER_LLM_ENABLED="false", EMBEDDING_PROVIDER="disabled")
        logger = logging.getLogger("backend.core.timing")
        logger.setLevel(logging.INFO)
        logger.addHandler(logging.StreamHandler(sys.stdout))
        logger.propagate = False

        import httpx

        from backend.auth.model import Account
        from backend.auth.repository import passwords
        from backend.core.config import settings
        from backend.core.database import database, engine
        from backend.core.schema import new_id
        from backend.knowledge_base.model import Version
        from backend.knowledge_base.repository import import_version
        from backend.knowledge_base.schema import (
            DocumentFragment,
            DocumentVersion,
            EvidenceLocation,
        )
        from tests.evaluation.network import serve

        try:
            with (
                serve() as url,
                httpx.Client(
                    base_url=url, headers={"origin": url}, trust_env=False, timeout=90
                ) as client,
            ):
                pwd = new_id()
                doc = DocumentVersion(
                    kb_id="finance",
                    document_id=new_id(),
                    version_id=new_id(),
                    document_no="CWB-2026-0999",
                    title="虚构活动报销工作指引",
                    version="V1",
                    factory="",
                    topic="虚构活动报销",
                    kind="工作指引",
                )
                fragment = DocumentFragment(
                    original="虚构活动报销相关原始记录和凭证必须保存七年。",
                    location=EvidenceLocation(label="第一条", paragraph=1),
                )
                fragments = [fragment]
                if args.six:
                    fragments = [
                        DocumentFragment(
                            original=f"虚构活动报销第{i}环节为{step}，责任岗位为{role}，办理时限为{days}个工作日。",
                            location=EvidenceLocation(label=f"表1第{i}行", table_no=1, row_no=i),
                        )
                        for i, (step, role, days) in enumerate(STEPS, 1)
                    ]
                import_version(doc, new_id(), ["employees"], fragments)
                with database(write=True) as db:
                    db.get(Version, doc.version_id).can_generate_externally = True
                    db.get(Account, "employee").password_hash = passwords.hash(pwd)
                client.post(
                    "/api/v1/auth/login", json={"username": "employee", "password": pwd}
                ).raise_for_status()
                if args.configured and settings.embedding_provider == "local":
                    from backend.knowledge_base.ingestion.embed import (
                        get_embedding_provider,
                        index_versions,
                    )

                    index_versions(get_embedding_provider())
                question = (
                    QUESTION if not args.semantic else "虚构活动报销的原始记录和凭证必须保存几年？"
                )
                if args.six:
                    question = "请根据 CWB-2026-0999 表1，逐项说明虚构活动报销的六个环节、责任岗位及办理时限。"
                if args.fixed_plan:
                    from backend.chat.nodes import intent
                    from backend.chat.schema import QueryPlanResult

                    async def fixed_plan(schema, instruction, payload):
                        assert schema is QueryPlanResult
                        return schema(
                            subqueries=[
                                {
                                    "text": question,
                                    "intent": "lookup",
                                    "kb_ids": ["finance"],
                                    "base_query_id": None,
                                    "constraints": {
                                        k: {"op": "include", "values": [v]}
                                        for k, v in intent.extract_constraints(question)
                                        .model_dump(exclude_none=True)
                                        .items()
                                    },
                                }
                            ],
                        )

                    # This opt-in CLI runs in a fresh process with a disposable DB.
                    intent.structured = fixed_plan
                failed = 0
                for index in range(args.repeat):
                    sample = {
                        "index": index + 1,
                        "fixed_plan": args.fixed_plan,
                        "six": args.six,
                        "ok": False,
                    }
                    try:
                        metrics, parts = tcp(client, new_id(), question)
                        sample.update(metrics)
                        part = parts[0]
                        sample["citations"] = len(part["citations"])
                        if args.six:
                            sample["row_match"] = len(parts) == 1 and six_rows_match(part)
                        assert sample["chunks"] > 1 and sample["delta"] < sample["part"]
                        if args.six:
                            assert sample["row_match"]
                        else:
                            assert part["citations"] and any(
                                t in part["text"] for t in ("七年", "7年", "7 年")
                            )
                        assert part["status"] == "answered" or (
                            settings.verifier_provider == "local"
                            and "verification_unavailable" in part["degraded"]
                        )
                        sample["ok"] = True
                    except (
                        AssertionError,
                        httpx.HTTPError,
                        ValueError,
                        KeyError,
                        IndexError,
                    ) as exc:
                        sample["error"] = type(exc).__name__
                        failed += 1
                    print("tcp_timing", json.dumps(sample), flush=True)
                if args.browser:
                    result = browser(url, pwd, question)
                    print("browser_timing", json.dumps(result))
                    assert (
                        result["outcome"] == "done" and result["expanded"] and result["collapsed"]
                    )
                if failed:
                    raise AssertionError(f"{failed} unsuccessful samples")
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="经授权后向 DeepSeek 发送虚构测试问题与虚构原文。")
    parser.add_argument("--allow-external", action="store_true", required=True)
    parser.add_argument(
        "--configured", action="store_true", help="沿用当前路由及检索配置，仅为本地向量建索引"
    )
    parser.add_argument("--semantic", action="store_true", help="不带文件号的语义查询")
    parser.add_argument(
        "--browser", action="store_true", help="需构建前端并安装 Playwright 和 Edge"
    )
    parser.add_argument("--repeat", type=int, choices=range(1, 101), default=1)
    parser.add_argument("--six", action="store_true", help="虚构六环节表格")
    parser.add_argument(
        "--fixed-plan", action="store_true", help="回放确定的规划，单独测生成和核验"
    )
    args = parser.parse_args()
    if args.six and args.semantic:
        parser.error("--six requires a table lookup")
    if args.fixed_plan and args.configured:
        parser.error("--fixed-plan is isolated from --configured")
    run(args)
