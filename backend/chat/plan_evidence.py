"""Check user-visible selection evidence after expanding a plan into scalar targets."""

import re
import unicodedata
from collections import defaultdict

from .schema import RETRIEVAL_INTENTS, QueryPlanResult, Subquery


class PlanningError(ValueError):
    """Only safe, application-owned messages may enter a correction or clarification."""

    def __init__(self, message: str, *, correction: str | None = None) -> None:
        super().__init__(message)
        self.correction = correction or message


def _normal(value: str | int | None) -> str | int | None:
    if isinstance(value, str):
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())
    return value


def _candidate_key(field: str, value: str | int) -> str | int:
    normalized = _normal(value)
    if field == "factory" and isinstance(normalized, str):
        name = normalized.removesuffix("工厂")
        if len(name) >= 2:
            return name
    return normalized


# Scope negation to an adjacent noun phrase, including coordinated names.
# These guards only reject contradictions. They never choose a target.
_ACTION = r"(?:查[询看]?|看|选择?)"
# Imperative 别 needs a clause boundary or a preceding modifier. It may also
# be the last character of an unrelated word immediately before the verb.
_NEGATION = r"(?:不|勿|(?:^|\W|请|先|暂时|都|均|也|就)别)(?:再|用|要|需要)?"
_OMIT = r"(?:排除|剔除|去掉)"
_JOIN = re.compile(r"(?:、|和|与|及|以及|或)+")
_BEFORE = re.compile(rf"(?:{_OMIT}|除(?:了|去)?|{_NEGATION}(?:{_ACTION}|包括|含|算|要)?)$")
# A negated action with its own object does not exclude the preceding target.
_END = r"了?[吧啊呀]?(?=\W|$)"
_AFTER = re.compile(
    rf"^(?:都|均)?(?:先|暂时|就)?(?:[除以之]外|算了|不在{_ACTION}?范围"
    rf"|(?:{_OMIT}|{_NEGATION}{_ACTION}|不(?:要|算|含|包括)){_END})"
)


def _mentions(
    text: str, field: str, labels: frozenset[str], *, exact: bool = False
) -> tuple[set[str], set[str]]:
    """Return positive and negative candidate mentions without overlapping short names."""
    names = {_normal(label): label for label in labels}
    if not exact:
        for label in labels:
            names.setdefault(_candidate_key(field, label), label)
    if not names:
        return set(), set()
    pattern = "|".join(re.escape(k) for k in sorted(names, key=len, reverse=True) if k)
    if field == "document_no":
        pattern = rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])"
    groups = []
    for match in re.finditer(pattern, text):
        if not groups or not _JOIN.fullmatch(text[groups[-1][-1].end() : match.start()]):
            groups.append([])
        groups[-1].append(match)
    positive, negative = set(), set()
    for group in groups:
        left, right = text[: group[0].start()], text[group[-1].end() :]
        excluded = _BEFORE.search(left) or _AFTER.match(right)
        (negative if excluded else positive).update(names[m[0]] for m in group)
    return positive, negative


def validate_named_factories(raw: str, queries: list[Subquery], factories: set[str]) -> None:
    """Check explicit full names locally without exposing the reader's catalog to the planner."""
    text = _normal(raw)
    labels = frozenset(f for f in factories if f.strip() and _normal(f) in text)
    if not labels:
        return
    named, excluded = _mentions(text, "factory", labels, exact=True)
    planned = {q.constraints.factory for q in queries}
    # Without a confirmed candidate set an exclusion cannot imply a complement.
    if excluded and (not named or planned != named or planned & excluded):
        raise PlanningError(
            "请明确指定需要查询的工厂。",
            correction="没有候选范围时，仅用 include 查询明确保留的工厂全名。若只有排除项，请澄清。",
        )
    if len(named) > 1 and named - planned:
        raise PlanningError(
            "查询遗漏了明确指定的工厂，请确认各项对应的工厂。",
            correction=(
                f"原问题明确指定了{len(named)}个不同工厂。逐字复制每个工厂的完整原名到对应的"
                " factory.values，即使名称看起来表示缺失，也禁止省略、改写或替换为 null。"
            ),
        )


def _validate_stage(raw: str, query: Subquery, previous: dict) -> None:
    """An inherited stage cannot silently disappear from a rewritten follow-up."""
    stage = previous["constraints"].get("stage")
    if not stage or stage != query.constraints.stage:
        return
    rewritten = _normal(query.text)
    original = _normal(previous["text"])
    inherited = _normal(stage)
    # Cross-check new wording shared by the current request and rewrite. No
    # vocabulary of business stages is assumed. Structural edits are handled separately.
    if inherited in rewritten:
        return
    for field, value in query.constraints.model_dump(exclude_none=True).items():
        if field != "stage":
            raw = raw.replace(str(_candidate_key(field, value)), " ")
    if any(
        fragment in rewritten and fragment not in original
        for fragment in re.findall(r"(?=([^\W\d_]{2}))", raw)
    ):
        raise PlanningError(
            "无法确认是否沿用原业务环节，请明确要查的环节。",
            correction="改写必须保留沿用的流程环节。若已切换环节，须更新 stage 并同步改写。",
        )


def validate_evidence(
    plan: QueryPlanResult, raw_text: str, contexts: list[dict], queries: list[Subquery]
) -> None:
    """Check coverage across related subquestions, independently of non-business items."""
    raw = _normal(raw_text)
    related = defaultdict(list)
    for q in queries:
        if q.intent in RETRIEVAL_INTENTS and q.base_query_id:
            related[q.base_query_id].append(q)
    # A single explicit stage replacement must survive even when the rewrite
    # copies the previous question. Do not apply one clause to unrelated bases.
    if len(queries) == 1 and related:
        replacements = re.findall(r"(?:改查|改成|换成|切换到)([一-龥]{2,12}?)(?:环节|阶段)", raw)
        if (
            len(replacements) == 1
            and replacements[0] not in {"这个", "那个"}
            and replacements[0] != _normal(queries[0].constraints.stage)
        ):
            raise PlanningError("改查的业务环节与查询条件不一致，请确认。")
    scopes = defaultdict(list)
    for ctx in contexts:
        base = ctx["id"]
        group = related.get(base)
        if not group:
            continue
        for q in group:
            _validate_stage(raw, q, ctx["query"])
        for field in ("factory", "document_no"):
            labels = frozenset(o["delta"][field] for o in ctx["options"] if field in o["delta"])
            if not labels:
                continue
            if not ctx.get("complete") and any(
                item.base_query_id == base
                and item.intent in RETRIEVAL_INTENTS
                and (change := getattr(item.constraints, field))
                and change.candidate_ids
                for item in plan.subqueries
            ):
                named, _ = _mentions(raw, field, labels)
                if not {getattr(q.constraints, field) for q in group} <= named:
                    raise PlanningError("候选范围不完整，请明确指定要查的对象。")
            scopes[field, labels].extend(group)

    # IDs and permissions have already been resolved per base. Check the
    # union of explicit mentions once for bases sharing the same choices.
    for (field, labels), group in scopes.items():
        positive, negative = _mentions(raw, field, labels)
        if not (positive or negative):
            continue
        actual = {getattr(q.constraints, field) for q in group}
        expected = positive or labels - negative
        if (
            actual != expected
            or negative & actual
            or any(_mentions(_normal(q.text), field, labels)[0] & negative for q in group)
        ):
            raise PlanningError(
                "查询范围与提到的选项不一致，请确认要查哪些对象。",
                correction="逐项核对明确选中和排除的候选。只查指定项用 include，查其余项用 exclude。",
            )
