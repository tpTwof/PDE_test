from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from backend.api.schemas import Login, Register
from backend.config import BASE, secure
from backend.domain.errors import require
from backend.services import auth

api = APIRouter()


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


def signed_in(res, sid, user):
    res.set_cookie("sid", sid, path=BASE, httponly=True, secure=secure, samesite="lax")
    return user


@api.post("/auth/register", status_code=201)
async def register(data: Register, req: Request, res: Response):
    auth.throttle(req.client.host if req.client else "unknown", "register")
    sid, user = await auth.register(
        data.username,
        data.password,
        data.invite_code,
        req.cookies.get("sid"),
        is_local(req),
    )
    return signed_in(res, sid, user)


@api.post("/auth/login")
async def login(data: Login, req: Request, res: Response):
    auth.throttle(req.client.host if req.client else "unknown", "login")
    sid, user = await auth.authenticate(
        data.username, data.password, req.cookies.get("sid"), is_local(req)
    )
    return signed_in(res, sid, user)


@api.get("/auth/me")
async def me(s: Session):
    return s["user"]


@api.post("/auth/logout", status_code=204)
async def logout(req: Request, res: Response):
    auth.logout(req.cookies.get("sid"))
    res.delete_cookie("sid", path=BASE)
