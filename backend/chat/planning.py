"""Resolve a model plan exclusively against the server's authorized context snapshot."""

import re

from backend.chat.schema import (
    NON_RETRIEVAL_INTENTS,
    RETRIEVAL_INTENTS,
    ConstraintChange,
    QueryConstraints,
    QueryPlanResult,
    Subquery,
)
from backend.knowledge_base.schema import EvidenceRef

MAX_TARGETS = 8
_SCOPE = {
    "document_no": "文件编号",
    "version": "版本",
    "chapter": "章节",
    "factory": "工厂",
    "stage": "环节",
    "table_no": "表号",
    "row_no": "行号",
}
_NUMBER_LIST = r"(\d+(?:\s*[、,，和及与]\s*\d+)*)"
_PATTERNS = {
    "document_no": r"(?<![a-z0-9])([A-Z]+-\d{4}-\d+)(?![a-z0-9])",
    "version": r"(?<![a-z0-9])(V\d+(?:\.\d+)*)(?![a-z0-9]|\.\d)",
    "chapter": r"第\s*(\d+)\s*章",
    "table_no": rf"表\s*{_NUMBER_LIST}",
    "row_no": rf"第\s*{_NUMBER_LIST}\s*[行条]",
}


class PlanningError(ValueError):
    """Safe for the planner's correction request and user-facing clarification."""

    def __init__(self, message: str, *, correction: str | None = None) -> None:
        super().__init__(message)
        self.correction = correction or message


def _identifiers(text: str, field: str) -> list[str | int]:
    values = re.findall(_PATTERNS[field], text, re.IGNORECASE)
    if field in ("table_no", "row_no"):
        return [
            int(n)
            for group in values
            for n in re.findall(r"\d+", group)
            if len(n) <= 9 and int(n) > 0
        ]
    if field == "chapter":
        return [f"第 {n} 章" for n in values]
    return [v.upper() for v in values]


def has_multiple_identifiers(text: str) -> bool:
    return any(len(set(_identifiers(text, field))) > 1 for field in _PATTERNS)


def extract_constraints(text: str) -> QueryConstraints:
    return QueryConstraints(
        **{field: values[0] for field in _PATTERNS if (values := _identifiers(text, field))}
    )


def _normal(value: str | int | None) -> str | int | None:
    return re.sub(r"\s+", "", value).casefold() if isinstance(value, str) else value


def _candidate_key(field: str, value: str | int) -> str | int:
    normalized = _normal(value)
    if field == "factory" and isinstance(normalized, str):
        # The entity name may omit the field's own type suffix in running text.
        name = normalized.removesuffix(_SCOPE[field])
        if len(name) >= 2:
            return name
    return normalized


def _value_mentioned_in_text(field: str, value: object, raw_text: str) -> bool:
    if field in ("table_no", "row_no"):
        return isinstance(value, int) and value in _identifiers(raw_text, field)
    if not isinstance(value, str) or not value.strip():
        return False
    if field in ("document_no", "version"):
        return bool(
            re.search(rf"(?<![a-z0-9]){re.escape(value)}(?![a-z0-9]|\.\d)", raw_text, re.IGNORECASE)
        )
    return _candidate_key(field, value) in _normal(raw_text)


def _targets(
    field: str, change: ConstraintChange, context: dict | None, raw_text: str
) -> list[tuple[str | int | None, dict | None]]:
    """Resolve one dimension. Candidate IDs are local to both a question and a field."""
    name = _SCOPE[field]
    options = [o for o in (context or {}).get("options", []) if set(o["delta"]) == {field}]
    by_id = {o["id"]: o for o in options}
    explicit = {o["id"] for o in options if _value_mentioned_in_text(field, o["label"], raw_text)}
    if explicit and (change.op == "clear" or (change.op == "all" and explicit != set(by_id))):
        raise PlanningError(f"请确认提到的{name}和查询范围是否一致。")
    if change.op == "clear":
        if not context or not context["query"].get("constraints", {}).get(field):
            raise PlanningError(f"请确认要解除的{name}限制。")
        return [(None, None)]
    if change.op in ("all", "exclude") and not (options and context.get("complete")):
        raise PlanningError(f"{name}候选范围不完整，请明确指定。")
    selected = []
    for key in dict.fromkeys(change.candidate_ids):
        if key not in by_id:
            raise PlanningError(f"请选择当前问题提供的{name}候选。")
        option = by_id[key]
        selected.append((option["delta"][field], option))
    for value in dict.fromkeys(change.values):
        if not _value_mentioned_in_text(field, value, raw_text):
            raise PlanningError(f"无法确认{name}的来源，请补充该条件。")
        if field == "document_no":
            value = value.upper()
        matches = [
            o
            for o in options
            if _candidate_key(field, o["delta"][field]) == _candidate_key(field, value)
        ]
        if len(matches) > 1:
            raise PlanningError(f"{name}简称对应多个候选，请明确指定。")
        option = matches[0] if matches else None
        if option:
            value = option["delta"][field]
        if (value, option) not in selected:
            selected.append((value, option))
    if explicit and change.op != "all":
        selected_ids = {o["id"] if o else None for _, o in selected}
        if not selected_ids <= explicit or (change.op == "exclude" and selected_ids != explicit):
            raise PlanningError(f"选择的{name}与当前提问不一致，请确认。")
    if change.op in ("all", "exclude"):
        if any(o is None for _, o in selected):
            raise PlanningError(f"要排除的{name}不在当前候选中。")
        omitted = {o["id"] for _, o in selected}
        selected = [(o["delta"][field], o) for o in options if o["id"] not in omitted]
    if not selected:
        raise PlanningError(f"当前范围内没有剩余{name}，请重新指定。")
    return selected


def _check_rewrite(text: str, rows: list[dict], context: dict | None) -> None:
    for field in _PATTERNS:
        mentioned = {_normal(v) for v in _identifiers(text, field)}
        permitted = {_normal(r.get(field)) for r in rows}
        if mentioned and mentioned != permitted:
            raise PlanningError(f"改写问题中的{_SCOPE[field]}与条件不一致，请确认。")
    for field in ("factory", "stage"):
        values = {r.get(field) for r in rows if r.get(field)}
        if len(values) > 1:
            hits = {_value_mentioned_in_text(field, v, text) for v in values}
            if len(hits) > 1:
                raise PlanningError(f"改写问题仅包含部分{_SCOPE[field]}，请确认。")
    if context:
        known = [o["delta"] for o in context["options"]]
        known.append(context["query"].get("constraints", {}))
        for data in known:
            for field in ("factory", "stage"):
                old = data.get(field)
                if (
                    old
                    and _value_mentioned_in_text(field, old, text)
                    and not any(
                        _value_mentioned_in_text(field, old, r.get(field) or "") for r in rows
                    )
                ):
                    raise PlanningError(f"改写问题保留了冲突的{_SCOPE[field]}，请确认。")


def resolve_plan(
    plan: QueryPlanResult, raw_text: str, contexts: list[dict], valid_kb_ids: set[str]
) -> list[Subquery]:
    queries = []
    lookup = {c["id"]: c for c in contexts}
    for item in plan.subqueries:
        ctx = lookup.get(item.base_query_id)
        if item.base_query_id is not None and not ctx:
            raise PlanningError("无法定位引用的问题，请明确查询对象。")
        base = Subquery.model_validate(ctx["query"]) if ctx else None
        if not set(item.kb_ids) <= valid_kb_ids or (base and not set(base.kb_ids) <= valid_kb_ids):
            raise PlanningError("请确认要查询的知识库。")
        changes = {k: v for k, v in item.constraints if v is not None}
        if item.intent in NON_RETRIEVAL_INTENTS and (ctx or changes or item.kb_ids):
            raise PlanningError("非业务请求不能携带查询条件或历史引用。")
        if base and item.kb_ids and base.kb_ids and set(item.kb_ids) != set(base.kb_ids):
            raise PlanningError("引用问题的知识库不一致，请明确查询范围。")
        rows = [(base.constraints.model_dump() if base else {}, None)]
        for field, change in changes.items():
            targets = _targets(field, change, ctx, raw_text)
            if len(targets) > 1 and len(rows) > 1:
                raise PlanningError("请分别说明每组条件的对应关系。")
            if len(queries) + len(rows) * len(targets) > MAX_TARGETS:
                raise PlanningError("查询对象超过8项，请缩小查询范围。")
            rows = [
                ({**row, field: value}, option or existing)
                for row, existing in rows
                for value, option in targets
            ]
        if len(queries) + len(rows) > MAX_TARGETS:
            raise PlanningError("查询对象超过8项，请缩小查询范围。")
        if item.intent in RETRIEVAL_INTENTS:
            if ctx and ctx.get("status") != "answered" and (ctx["options"] or ctx.get("field")):
                target_field = ctx.get("field") or next(iter(ctx["options"][0]["delta"]))
                if target_field not in changes and not getattr(base.constraints, target_field):
                    raise PlanningError(f"请确认要查询的{_SCOPE[target_field]}。")
            if ctx and len(plan.subqueries) == 1:
                for option in ctx["options"]:
                    for field, label in option["delta"].items():
                        if (
                            field not in changes
                            and _value_mentioned_in_text(field, label, raw_text)
                            and label != getattr(base.constraints, field)
                        ):
                            raise PlanningError(f"未确认要切换的{_SCOPE[field]}，请确认。")
            # Excluded names in free text would also be sent to retrieval and verification.
            for field, change in changes.items():
                if change.op == "exclude":
                    kept = {row[field] for row, _ in rows}
                    if any(
                        o["label"] not in kept
                        and _value_mentioned_in_text(field, o["label"], item.text)
                        for o in ctx["options"]
                    ):
                        raise PlanningError(
                            f"无法确认要排除的{_SCOPE[field]}，请直接指定要查询的对象。",
                            correction=f"请保留{_SCOPE[field]}的 exclude 操作，改写问题中省略该字段的具体值。",
                        )
            _check_rewrite(item.text, [r for r, _ in rows], ctx)
        for row, option in rows:
            pins = (
                base.pinned_versions
                if base and not changes.keys() & {"document_no", "version", "factory"}
                else {}
            )
            refs = list(base.source_refs) if base else []
            if option:
                pins = option["versions"]
                refs.extend(EvidenceRef.model_validate(r) for r in option["refs"])
            queries.append(
                Subquery(
                    base_query_id=item.base_query_id,
                    part_no=len(queries) + 1,
                    intent=item.intent,
                    text=item.text,
                    clarify_prompt=item.clarify_prompt,
                    kb_ids=list(
                        dict.fromkeys(base.kb_ids if base and base.kb_ids else item.kb_ids)
                    ),
                    constraints=QueryConstraints.model_validate(row),
                    pinned_versions=pins,
                    source_refs=refs,
                    local_only=bool(
                        (base and base.local_only)
                        or (option and not option.get("external_allowed", False))
                    ),
                    embedding_restricted=bool(
                        (base and base.embedding_restricted)
                        or (option and not option.get("embedding_allowed", False))
                    ),
                )
            )
    business = [q for q in queries if q.intent in RETRIEVAL_INTENTS]
    if business:
        for field in _PATTERNS:
            requested = {_normal(v) for v in _identifiers(raw_text, field)}
            planned = {_normal(getattr(q.constraints, field)) for q in business}
            if requested - planned and not any(
                (op := getattr(item.constraints, field)) and op.op in ("exclude", "clear")
                for item in plan.subqueries
                if item.intent in RETRIEVAL_INTENTS
            ):
                raise PlanningError(f"查询遗漏了{_SCOPE[field]}，请确认。")
    # Exclusion rewrites deliberately omit the field, even for a single remaining target.
    if len(queries) > 1 or any(
        change and change.op == "exclude"
        for item in plan.subqueries
        for _, change in item.constraints
    ):
        for q in queries:
            q.scope_label = (
                "、".join(
                    f"{_SCOPE[k]} {v}"
                    for k, v in q.constraints.model_dump(exclude_none=True).items()
                )
                or q.text
            )
    return queries
