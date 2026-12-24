from typing import Annotated

from fastapi import Depends, Request

from backend.auth import service as auth
from backend.common.errors import require


def session(req: Request):
    return auth.current(req.cookies.get("sid"))


Session = Annotated[dict, Depends(session)]


def admin(s: Session):
    require("maintain" in s["user"]["permissions"], 403)
    return s


def is_local(req):
    return bool(
        req.client
        and req.client.host in ("127.0.0.1", "::1", "testclient")
        and req.url.hostname in ("localhost", "127.0.0.1", "testserver")
    )
