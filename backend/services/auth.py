import asyncio
import os
import secrets
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from backend.config import accounts, secure
from backend.domain.documents import uid
from backend.domain.errors import require
from backend.infra import accounts as credentials

sessions = {}
workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="credentials")
attempts = {}


def throttle(client, action):
    now = time.monotonic()
    if len(attempts) > 512:
        for key in list(attempts):
            if attempts[key][-1] <= now - 60:
                del attempts[key]
    recent = attempts.setdefault((client, action), deque())
    while recent and recent[0] <= now - 60:
        recent.popleft()
    require(len(recent) < (10 if action == "register" else 30), 429)
    recent.append(now)


def current(sid):
    s = sessions.get(sid)
    require(s and s["expires"] > time.time(), 401)
    return s


def logout(sid):
    sessions.pop(sid, None)


async def register(username, password, invite_code, previous_sid, local):
    username = username.lower()
    require(not username.startswith("demo_") and password.strip(), 422)
    invite = os.getenv("KB_INVITE_CODE", "").strip()
    if invite:
        require(
            secrets.compare_digest(invite.encode(), invite_code.strip().encode()), 403
        )
    else:
        require(local and not secure, 403)
    created = await asyncio.get_running_loop().run_in_executor(
        workers, credentials.create, username, password
    )
    require(created, 409)
    return issue_session(username, previous_sid)


async def authenticate(username, provided, previous_sid, local):
    username = username.strip().lower()
    if not username.startswith("demo_"):
        require(3 <= len(username) <= 32 and 8 <= len(provided) <= 128, 401)
        valid = await asyncio.get_running_loop().run_in_executor(
            workers, credentials.verify, username, provided
        )
        require(valid, 401)
        return issue_session(username, previous_sid)
    name = username.removeprefix("demo_")
    password = os.getenv("KB_PASSWORD_" + name.upper(), "") if name in accounts else ""
    if not secure and not password and name in accounts and local:
        password = "Yuxing2026!"
    require(
        username == "demo_" + name
        and password
        and secrets.compare_digest(password.encode(), provided.encode()),
        401,
    )
    return issue_session(username, previous_sid, *accounts[name])


def issue_session(username, previous_sid, role="employee", permissions=()):
    permissions = list(permissions)
    user = {"user_id": username, "role": role, "permissions": permissions}
    sid = uid()
    for k in list(sessions):
        if k == previous_sid or sessions[k]["expires"] <= time.time():
            sessions.pop(k)
    sessions[sid] = {
        "user": user,
        "expires": time.time() + 28800,
        "convs": {},
        "sources": {},
        "turns": {},
    }
    return sid, user
