import secrets
from copy import deepcopy

DEPTS = {"hr": "人力资源部", "finance": "财务部"}
PUBLIC = {"RLZY-2026-0034", "RLZY-2026-0029", "CWB-2026-0033"}


def uid():
    return secrets.token_hex(16)


def readable(d, role):
    return d["state"] == "active" and role in d["published"]["roles"]


def cid(d, i):
    return f"{d['document_id']}_{d['batch']}_{i}"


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


def restrict_policy(d, policy):
    updated = deepcopy(d)
    updated["policy"] = policy
    pub = updated["published"]
    pub["roles"] = [role for role in pub["roles"] if role in policy["roles"]]
    for key in ("allow_embedding", "allow_generation"):
        pub[key] &= policy[key]
    return updated
