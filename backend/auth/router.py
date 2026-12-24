from fastapi import APIRouter, Request, Response

from backend.auth import service as auth
from backend.auth.dependencies import Session, is_local
from backend.auth.model import Login, Register
from backend.config import BASE, secure

api = APIRouter()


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
