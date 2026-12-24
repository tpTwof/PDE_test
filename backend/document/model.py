from copy import deepcopy
from typing import Literal

from pydantic import StrictBool

from backend.common.ids import uid
from backend.common.model import Input

DEPTS = {"hr": "人力资源部", "finance": "财务部"}
PUBLIC = {"RLZY-2026-0034", "RLZY-2026-0029", "CWB-2026-0033"}


def new_document(no, name, ver, dept, demo):
    policy = {
        "roles": (["employee", "hr", "finance"] if no in PUBLIC else [dept])
        if demo
        else [],
        "allow_embedding": demo,
        "allow_generation": demo,
    }
    return {
        "document_id": uid(),
        "document_no": no,
        "title": name,
        "version": ver,
        "department": dept,
        "state": "active" if demo else "pending",
        "policy": policy,
        "published": deepcopy(policy),
        "batch": "",
        "vector": False,
    }


class Policy(Input):
    roles: list[Literal["employee", "finance", "hr"]]
    allow_embedding: StrictBool
    allow_generation: StrictBool


class Rebuild(Input):
    department: Literal["hr", "finance"]
