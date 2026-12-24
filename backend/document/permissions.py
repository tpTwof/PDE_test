from copy import deepcopy


def readable(d, role):
    return d["state"] == "active" and role in d["published"]["roles"]


def restrict_policy(d, policy):
    updated = deepcopy(d)
    updated["policy"] = policy
    pub = updated["published"]
    pub["roles"] = [role for role in pub["roles"] if role in policy["roles"]]
    for key in ("allow_embedding", "allow_generation"):
        pub[key] &= policy[key]
    return updated
