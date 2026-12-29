"""Reusable query scopes. Only the explicit projection may enter a planner prompt."""

from backend.auth.schema import RequestContext
from backend.core.schema import new_id
from backend.knowledge_base import service as knowledge
from backend.knowledge_base.schema import EvidenceRef

from .schema import RETRIEVAL_INTENTS, Subquery
from .state import ChatState

MAX_CONTEXTS = 12


def _reusable_options(base: dict, query: Subquery) -> list[dict]:
    """Version pins belong to one document scope, even when labels are shared."""
    options = base.get("options", [])
    field = base.get("field")
    if not options or field not in ("document_no", "factory"):
        return []
    previous = base["query"]["constraints"]
    if any(
        previous.get(key) != getattr(query.constraints, key)
        for key in ("document_no", "version", "factory")
        if key != field
    ):
        return []
    selected = getattr(query.constraints, field)
    if not selected or not query.pinned_versions:
        return []
    if not any(o["label"] == selected and o["versions"] == query.pinned_versions for o in options):
        return []
    return [{**o, "id": new_id()} for o in options]


def remember(state: ChatState, ctx: RequestContext) -> list[dict]:
    epoch = state.get("topic_epoch", 1)
    previous = [c for c in state.get("query_contexts", []) if c.get("epoch") == epoch]
    bases = {
        c["id"]: c
        for c in [*previous, *state.get("resolved_contexts", [])]
        if c.get("epoch") == epoch
    }
    parts = {p.part_no: p for p in state["parts"]}
    answered = []
    replaced = set()
    for q in state["queries"]:
        part = parts[q.part_no]
        if (
            q.intent not in RETRIEVAL_INTENTS
            or q.plan_invalid
            or part.status not in ("answered", "evidence_only")
            or not part.refs
        ):
            continue
        base = bases.get(q.base_query_id, {})
        if q.base_query_id and not base:
            continue
        replaced.add(q.base_query_id)
        options = _reusable_options(base, q)
        # A completed question is a new planner scope, never a live button target.
        answered.append(
            {
                "id": new_id(),
                "turn_id": state["turn_id"],
                "epoch": epoch,
                "status": "answered",
                "query": q.model_dump(),
                "answer_refs": [r.model_dump() for r in part.refs],
                "field": base.get("field") if options else None,
                "options": options,
                "complete": base.get("complete", not base.get("options")),
                "prompt": "",
                "external_allowed": (
                    ctx.can_send_query_externally
                    and not q.local_only
                    and base.get("external_allowed", True)
                ),
            }
        )
    retained = [c for c in previous if c["id"] not in replaced]
    return (retained + answered)[-MAX_CONTEXTS:]


def available(state: ChatState, ctx: RequestContext) -> list[dict]:
    """Validate read access and revisions for the entire original selection set."""
    if not state.get("scoped_memory"):
        return []
    groups = {}
    contexts = state.get("query_contexts", [])
    for c in contexts:
        if c.get("epoch") != state.get("topic_epoch", 1) or c.get("status") != "answered":
            continue
        q = c["query"]
        if not c.get("answer_refs"):
            continue
        refs = [
            EvidenceRef.model_validate(r) for r in [*q.get("source_refs", []), *c["answer_refs"]]
        ]
        versions = {(r.version_id, r.revision) for r in refs}
        if not q["pinned_versions"].items() <= versions:
            continue
        for option in c["options"]:
            sources = [EvidenceRef.model_validate(r) for r in option.get("refs", [])]
            if not sources or option["versions"] != {r.version_id: r.revision for r in sources}:
                break
            refs.extend(sources)
        else:
            groups[c["id"]] = refs
    allowed = knowledge.allowed_groups(ctx, groups, "read") if groups else set()
    return [c for c in contexts if c["id"] in allowed]


def for_planner(contexts: list[dict], ctx: RequestContext) -> list[dict]:
    if not ctx.can_send_query_externally:
        return []
    groups = {}
    eligible = []
    for c in contexts:
        q = c["query"]
        if (
            c.get("legacy")
            or q["local_only"]
            or not c.get("external_allowed", c.get("status") != "answered")
        ):
            continue
        if q.get("source_refs"):
            groups[c["id"]] = [EvidenceRef.model_validate(r) for r in q["source_refs"]]
        elif q.get("pinned_versions"):
            continue
        eligible.append(c)
        for option in c["options"]:
            if option.get("external_allowed") and option.get("refs"):
                groups[option["id"]] = [EvidenceRef.model_validate(r) for r in option["refs"]]
    allowed = knowledge.allowed_groups(ctx, groups, "generate") if groups else set()
    result = []
    for c in eligible:
        if c["id"] in groups and c["id"] not in allowed:
            continue
        options = [o for o in c["options"] if o["id"] in allowed]
        # A withheld selection could also be present in the rewrite or constraints.
        if any(
            o["id"] not in allowed and c["query"]["constraints"].get(c["field"]) == o["label"]
            for o in c["options"]
        ):
            continue
        # P3.7 stored only displayable options, with no proof they covered every hit.
        complete = c.get("complete", not c["options"]) and len(options) == len(c["options"])
        result.append({**c, "options": options, "complete": complete})
    return result


def project(contexts: list[dict]) -> list[dict]:
    projected = []
    for c in contexts:
        q = c["query"]
        constraints = {k: v for k, v in q["constraints"].items() if v is not None}
        item = {
            "base_query_id": c["id"],
            "status": c.get("status", "pending"),
            "text": q["text"],
            "constraints": constraints,
            "kb_ids": q["kb_ids"],
            "field": c["field"],
            "complete": c["complete"],
            "candidates": [
                {
                    "candidate_id": o["id"],
                    "label": o["label"],
                    "selected": constraints.get(c["field"]) == o["label"],
                }
                for o in c["options"]
            ],
        }
        if c["prompt"] and c["complete"]:
            item["prompt"] = c["prompt"]
        projected.append(item)
    return projected
