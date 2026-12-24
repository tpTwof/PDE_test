from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from backend.core.config import settings
from backend.core.exceptions import Failure

from . import service
from .schema import LoginRequest, RequestContext, UserResponse

router = APIRouter(prefix="/auth")


def current(request: Request) -> RequestContext:
    sid = request.cookies.get("sid", "")
    return RequestContext(
        request_id=request.state.request_id,
        user=service.authenticate_session(sid),
        sid=sid,
        can_send_query_externally=settings.p1_allow_query,
    )


def require_ask(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "ask" not in context.user.permissions:
        raise Failure(403)
    return context


@router.post("/login", operation_id="login")
def login(body: LoginRequest, response: Response) -> UserResponse:
    sid, user = service.login(body)
    response.set_cookie(
        "sid", sid, httponly=True, secure=settings.p1_secure, samesite="lax", max_age=43200
    )
    return user


@router.get("/me", operation_id="getMe")
def get_me(context: Annotated[RequestContext, Depends(current)]) -> UserResponse:
    return context.user


@router.post("/logout", status_code=204, operation_id="logout")
def logout(response: Response, context: Annotated[RequestContext, Depends(current)]) -> None:
    service.logout(context)
    response.delete_cookie("sid")
