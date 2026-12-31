"""Resolve a model plan exclusively against the server's authorized context snapshot."""

import itertools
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

from .plan_evidence import (
    _JOIN,
    PlanningError,
    _candidate_key,
    _mentions,
    _normal,
    validate_evidence,
)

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
    if change.op == "clear":
        if not context or not context["query"].get("constraints", {}).get(field):
            raise PlanningError(f"请确认要解除的{name}限制。")
        return [(None, None)]
    if not context and change.op == "exclude":
        raise PlanningError(
            f"请明确指定需要查询的{name}。",
            correction=(
                f"新问题没有完整候选。若用户明确指定保留的{name}，只用 include 和完整原名，"
                "改写中只保留查询目标。只有排除项时请用 unclear。"
            ),
        )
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


def _alternatives(labels: set[str]) -> str:
    return "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))


def _only_connectors(text: str) -> bool:
    """Ignore independently checked identifiers between coordinated targets."""
    for pattern in _PATTERNS.values():
        text = re.sub(pattern, "", text, flags=re.IGNORECASE)
    return not _JOIN.sub("", text).strip(",;。；")


def _check_factory_pairs(raw_text: str, queries: list[Subquery], field: str) -> None:
    """Check pairings against source order, independently of model output order."""
    names = {_normal(q.constraints.factory) for q in queries if q.constraints.factory}
    planned = {
        (_normal(q.constraints.factory), _normal(value))
        for q in queries
        if q.constraints.factory and (value := getattr(q.constraints, field))
    }
    if len(names) < 2 or not planned:
        return

    # Consume the full name before considering a short form, so the suffix
    # cannot be mistaken for an extra qualifier between adjacent factories.
    aliases = {name: name for name in names}
    for name in names:
        aliases.setdefault(_candidate_key("factory", name), name)
    values = (
        f"({_alternatives({value for _, value in planned})})"
        if field == "stage"
        else _PATTERNS[field]
    )
    raw = _normal(raw_text)
    matches = list(re.finditer(rf"({_alternatives(set(aliases))})|{values}", raw))
    factories = [aliases[m[1]] for m in matches if m[1]]
    if len(set(factories)) < 2:
        return

    tokens = []
    for m in matches:
        if m[1]:
            tokens.append((aliases[m[1]], None))
        elif field == "stage":
            tokens.append((None, m[2]))
        else:
            tokens.extend((None, n) for n in _identifiers(m[0], field))

    error = PlanningError(f"工厂与{_SCOPE[field]}的对应关系不一致，请逐项确认。")
    ordered_lists = bool(re.search(r"分别|依次|逐一", raw))
    qualifiers = [value for _, value in tokens if value is not None]
    if len(qualifiers) == 1:
        # Qualifiers outside a coordinated list apply to each member.
        # Strip structural identifiers independently verified in another pass.
        name_spans = [m for m in matches if m[1]]
        coordinated = all(
            _only_connectors(raw[a.end() : b.start()]) for a, b in itertools.pairwise(name_spans)
        )
        if coordinated and any((name, qualifiers[0]) not in planned for name in factories):
            raise error
        if field == "stage":
            stage = next(m for m in matches if not m[1])
            # A missing process cannot be recovered by copying a neighbour's
            # action unless the second clause explicitly refers back to it.
            if not coordinated:
                tail = raw[name_spans[-1].end() :]
                if len(planned) < len(set(factories)) or not re.search(
                    r"同一|相同|一样|一致|亦然|同上", tail
                ):
                    raise error
            elif ordered_lists:
                # A second coordinated action absent from the plan is unknown.
                before, after = raw[: stage.start()], raw[stage.end() :]
                if _JOIN.match(after) or any(
                    m.end() == len(before) for m in _JOIN.finditer(before)
                ):
                    raise error
        return
    if len(tokens) < 4:
        return

    # Parallel lists can put either dimension first. Numeric lists have
    # already been expanded, including a single shared row/table suffix.
    split = len(factories)
    if (
        split == len(qualifiers)
        and len(set(qualifiers)) == split
        and (all(n for n, _ in tokens[:split]) or all(n for n, _ in tokens[split:]))
    ):
        if not ordered_lists and re.search(r"都|均|每个|每家", raw):
            expected = {(name, value) for name in factories for value in qualifiers}
        else:
            expected = set(zip(factories, qualifiers, strict=True))
            error = PlanningError(
                str(error),
                correction=f"两个等长列表按原文顺序一一配对，每个子问只填一个工厂和一个{_SCOPE[field]}，禁止交叉展开。",
            )
    elif not len(tokens) % 2 and all(
        bool(left[0]) != bool(right[0]) for left, right in zip(tokens[::2], tokens[1::2])
    ):
        expected = {
            (a or b, x or y) for (a, x), (b, y) in zip(tokens[::2], tokens[1::2], strict=True)
        }
    else:
        if bool(tokens[0][0]) == bool(tokens[-1][0]):
            return
        ordered = tokens if tokens[0][0] else reversed(tokens)
        expected = set()
        owner = None
        for name, value in ordered:
            if name:
                owner = name
            else:
                expected.add((owner, value))
        if {n for n, _ in expected} != set(factories):
            return
    if expected != {pair for pair in planned if pair[0] in factories}:
        raise error


def _validate_pairs(raw_text: str, queries: list[Subquery]) -> None:
    for field in ("table_no", "row_no", "stage"):
        _check_factory_pairs(raw_text, queries, field)


def _scope_label(q: Subquery) -> str:
    return (
        "、".join(
            f"{_SCOPE[k]} {v}" for k, v in q.constraints.model_dump(exclude_none=True).items()
        )
        or q.text
    )


def complete_row_factories(raw: str, queries: list[Subquery], factories: set[str]) -> None:
    """Restore only explicit, bijective full-name/row pairs in one independent table."""
    if len(queries) < 2 or all(q.constraints.factory for q in queries):
        return
    tables = {q.constraints.table_no for q in queries}
    rows = {q.constraints.row_no for q in queries}
    if None in tables or len(tables) != 1 or None in rows or len(rows) != len(queries):
        return
    text = _normal(raw)
    labels = frozenset(f for f in factories if f.strip() and f in raw)
    named, excluded = _mentions(text, "factory", labels, exact=True)
    if excluded or len(named) != len(queries):
        return
    owners = {}
    for name in named:
        label = _normal(name)
        if text.count(label) != 1:
            return
        match = re.match(_PATTERNS["row_no"], text.partition(label)[2])
        if not match:
            return
        numbers = _identifiers(match[0], "row_no")
        if len(numbers) != 1:
            return
        owners[numbers[0]] = name
    if owners.keys() != rows:
        return
    for q in queries:
        owner = owners[q.constraints.row_no]
        if q.constraints.factory and q.constraints.factory != owner:
            raise PlanningError("工厂与行号的对应关系不一致，请逐项确认。")
        mentioned, excluded = _mentions(_normal(q.text), "factory", labels)
        if mentioned - {owner} or excluded:
            raise PlanningError("改写问题中的工厂与行号不一致，请确认。")
        q.constraints.factory = owner
        q.scope_label = _scope_label(q)
    _validate_pairs(raw, queries)


def resolve_plan(
    plan: QueryPlanResult, raw_text: str, contexts: list[dict], valid_kb_ids: set[str]
) -> list[Subquery]:
    queries = []
    removed = {field: set() for field in _PATTERNS}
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
            # Only identifiers actually removed from this scope can be absent from the plan.
            if item.intent in RETRIEVAL_INTENTS and field in removed and ctx:
                if change.op == "clear":
                    removed[field].add(_normal(getattr(base.constraints, field)))
                elif change.op == "exclude":
                    kept = {value for value, _ in targets}
                    removed[field].update(
                        _normal(o["delta"][field])
                        for o in ctx["options"]
                        if field in o["delta"] and o["delta"][field] not in kept
                    )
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
            if requested - planned - removed[field]:
                raise PlanningError(f"查询遗漏了{_SCOPE[field]}，请确认。")
        _validate_pairs(raw_text, business)
    # Exclusion rewrites deliberately omit the field, even for a single remaining target.
    if len(queries) > 1 or any(
        change and change.op == "exclude"
        for item in plan.subqueries
        for _, change in item.constraints
    ):
        for q in queries:
            q.scope_label = _scope_label(q)
    validate_evidence(plan, raw_text, contexts, queries)
    return queries
