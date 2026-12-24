import logging
import os
import re

from backend.domain.documents import uid
from backend.domain.query import ALIASES, EMPTY, NUMBER, STAGES, TYPES, match
from backend.infra import cloud, repository
from backend.services.retrieval import rank, tokens


def answer(q, topic, role, n, check):
    reasons = []
    part = {
        "part": n,
        "status": "no_evidence",
        "text": EMPTY,
        "sources": [],
        "mode": "none",
        "reasons": reasons,
    }
    trace = {
        "part": n,
        "departments": [],
        "batches": [],
        "hits": [],
        "mode": "none",
        "reasons": reasons,
    }
    refs = {}

    def finish(status, text):
        part.update(status=status, text=text)
        return part, trace, refs

    if match("到账了|到账没|那笔|我的.*(进度|余额|几天|结果)|查.*我.*(记录|状态)", q):
        return finish(
            "unsupported", "无法查询个人到账状态或业务记录，请联系经办部门核实。"
        )
    if match(
        "天气|食堂|股票|停车|餐补|到账|多少钱|报销额度|报销比例|法定假|旅游|彩票|罚款|工资多少",
        q,
    ):
        return part, trace, refs
    no = match(NUMBER, q)
    kind = match(TYPES, q)
    stage = match(STAGES, q) or next((s for s, p in ALIASES.items() if match(p, q)), "")
    chapter = match(r"第\d+章", q, "第1章")
    table = match(r"表\d+", q, "表" + str(6 * (int(chapter[1:-1]) - 1) + 1))
    factory = (
        False
        if match("未标|无工厂|未注明|不带|没标|普通版", q)
        else True
        if "两江" in q
        else None
    )
    selected = [
        d
        for d in repository.visible(role)
        if (not no or no == d["document_no"])
        and (not topic or topic in d["title"])
        and (not kind or kind in d["title"])
        and (factory is None or factory == ("两江" in d["title"]))
    ]
    if not kind and not no and topic:
        preferred = "手册" if topic == "考勤" else "指引"
        selected = [d for d in selected if preferred in d["title"]]
    if not topic and not no:
        named = [d for d in selected if d["title"].split("（")[0] in q]
        if named:
            selected = named
        elif (
            not match(
                "人力资源|财务|管理|规定|记录|资料|凭证|期限|工作日|流程|职责|档案", q
            )
            and not cloud.enabled()
        ):
            return part, trace, refs
    if not selected:
        return part, trace, refs
    words = tokens(q)
    if stage:
        words += ["节点" + stage] * 4 + [chapter] * 4 + [table + stage] * 6
    entries, hits, why = rank(q, selected, words)
    reasons.extend(why)
    part["mode"] = "keyword" if why else "hybrid"
    trace.update(
        mode=part["mode"],
        hits=hits,
        departments=sorted({d["department"] for d in selected}),
        batches=sorted({d["batch"] for d in selected}),
    )
    best = []
    for h in hits[:3]:
        d, r = entries[h["chunk_id"]]
        if not r["chapter"].startswith(chapter + " "):
            continue
        if stage:
            if (
                not r["location"].startswith(table + "第")
                or not r["original"].startswith("节点 | 环节")
                or f" | {stage} | " not in r["original"]
            ):
                continue
        else:
            relevant = [
                w
                for w in words
                if len(w) > 1
                and w not in d["title"] + d["document_no"] + "什么如何多少请问规定"
            ]
            if not any(w in r["original"] for w in relevant):
                continue
        best.append((d, r, h))
    if not best:
        return part, trace, refs
    if (
        len({d["document_id"] for d in selected}) > 1
        and len({d["title"].split("（")[0] for d in selected}) == 1
    ):
        return finish("clarify", "你要查两江工厂版，还是未标工厂的版本？")
    d, r, h = best[0]
    check()
    text = r["original"]
    status = "evidence_only"
    if stage:
        _, step, who, inp, out, limit = text.split("\n")[1].split(" | ")
        if re.fullmatch(r"\d+工作日", limit) and who:
            text = f"{step}环节由{who}负责，时限为 {limit[:-3]} 个工作日。"
            if match("输入|输出|材料|资料", q):
                text += f"输入为{inp}，输出为{out}。"
            status = "answered"
    elif (
        d["published"]["allow_generation"]
        and os.getenv("KB_CLOUD") == "1"
        and os.getenv("DEEPSEEK_API_KEY")
    ):
        try:
            excerpt = cloud.generate(q, text)
            if excerpt:
                text, status = excerpt, "answered"
        except Exception as e:  # noqa: BLE001 - isolate provider/job failures without logging sensitive payloads
            logging.getLogger(__name__).warning(
                "generation failed (%s)", type(e).__name__
            )
            reasons.append("generation_timeout")
    else:
        reasons.append("generation_disabled")
    h["cited"] = True
    src = {k: d[k] for k in ("title", "department", "document_no", "version")}
    src.update(
        source_id=uid(),
        chunk_id=h["chunk_id"],
        chapter=r["chapter"],
        location=r["location"],
    )
    refs[src["source_id"]] = {"source": src, "original": r["original"]}
    part["sources"].append(src)
    return finish(status, text)
