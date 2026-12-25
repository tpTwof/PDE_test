from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import RedirectResponse

from backend.core.config import settings
from backend.core.exceptions import Failure

from . import service
from .schema import (
    AdminUserItem,
    AdminUserPageResponse,
    CreateInvitationRequest,
    DepartmentListResponse,
    InvitationCreatedResponse,
    LoginRequest,
    RegisterRequest,
    RegisterResponse,
    RegistrationRequestItem,
    RegistrationRequestPageResponse,
    RegistrationStatus,
    RequestContext,
    ReviewRegistrationRequest,
    UpdateUserRequest,
    UserResponse,
)

router = APIRouter()


def current(request: Request) -> RequestContext:
    sid = request.cookies.get("sid", "")
    return RequestContext(
        request_id=request.state.request_id,
        user=service.authenticate_session(sid),
        sid=sid,
        can_send_query_externally=settings.allow_external_query,
    )


def require_ask(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "ask" not in context.user.permissions:
        raise Failure(403)
    return context


def require_manage_users(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "manage_users" not in context.user.permissions:
        raise Failure(403)
    return context


def require_trace(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "trace" not in context.user.permissions:
        raise Failure(403)
    return context


def require_maintain(context: Annotated[RequestContext, Depends(current)]) -> RequestContext:
    if "maintain" not in context.user.permissions:
        raise Failure(403)
    return context


def _set_sid_cookie(response: Response, sid: str) -> None:
    response.set_cookie(
        "sid", sid, httponly=True, secure=settings.cookie_secure, samesite="lax", max_age=43200
    )


@router.get("/auth/sso", status_code=302, operation_id="startSso")
def start_sso() -> RedirectResponse:
    return RedirectResponse(url=service.start_sso_login(), status_code=302)


@router.get("/auth/sso/callback", status_code=302, operation_id="ssoCallback")
def sso_callback(
    code: Annotated[str, Query(min_length=1, max_length=1024)],
    state: Annotated[str, Query(min_length=1, max_length=1024)],
) -> RedirectResponse:
    sid, _ = service.exchange_sso_code(code, state)
    response = RedirectResponse(url="/", status_code=302)
    _set_sid_cookie(response, sid)
    return response


@router.post(
    "/auth/login",
    operation_id="login",
    response_model=UserResponse,
    response_model_exclude_none=True,
)
def login(body: LoginRequest, response: Response) -> UserResponse:
    sid, user = service.login(body)
    _set_sid_cookie(response, sid)
    return user


@router.post(
    "/auth/register",
    status_code=201,
    operation_id="register",
    response_model=RegisterResponse,
    response_model_exclude_none=True,
)
def register(body: RegisterRequest, response: Response) -> RegisterResponse:
    sid, result = service.register(body)
    if sid:
        _set_sid_cookie(response, sid)
    return result


@router.get(
    "/auth/me",
    operation_id="getMe",
    response_model=UserResponse,
    response_model_exclude_none=True,
)
def get_me(context: Annotated[RequestContext, Depends(current)]) -> UserResponse:
    return context.user


@router.post("/auth/logout", status_code=204, operation_id="logout")
def logout(response: Response, context: Annotated[RequestContext, Depends(current)]) -> None:
    service.logout(context)
    response.delete_cookie("sid")


@router.get(
    "/departments",
    operation_id="listDepartments",
    response_model=DepartmentListResponse,
    response_model_exclude_none=True,
)
def list_departments() -> DepartmentListResponse:
    return service.list_open_departments()


@router.post(
    "/admin/invitations",
    status_code=201,
    operation_id="createInvitation",
    response_model=InvitationCreatedResponse,
    response_model_exclude_none=True,
)
def create_invitation(
    body: CreateInvitationRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
) -> InvitationCreatedResponse:
    return service.create_invitation(context, body)


@router.get(
    "/admin/registration-requests",
    operation_id="listRegistrationRequests",
    response_model=RegistrationRequestPageResponse,
    response_model_exclude_none=True,
)
def list_registration_requests(
    context: Annotated[RequestContext, Depends(require_manage_users)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
    status: RegistrationStatus | None = None,
) -> RegistrationRequestPageResponse:
    return service.list_registration_requests(context, limit, cursor, status)


@router.patch(
    "/admin/registration-requests/{request_id}",
    operation_id="reviewRegistrationRequest",
    response_model=RegistrationRequestItem,
    response_model_exclude_none=True,
)
def review_registration_request(
    request_id: str,
    body: ReviewRegistrationRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> RegistrationRequestItem:
    return service.review_registration_request(context, request_id, revision, body)


@router.get(
    "/admin/users",
    operation_id="listUsers",
    response_model=AdminUserPageResponse,
    response_model_exclude_none=True,
)
def list_users(
    context: Annotated[RequestContext, Depends(require_manage_users)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(min_length=1, max_length=1024)] = None,
) -> AdminUserPageResponse:
    return service.list_users(context, limit, cursor)


@router.patch(
    "/admin/users/{user_id}",
    operation_id="updateUser",
    response_model=AdminUserItem,
    response_model_exclude_none=True,
)
def update_user(
    user_id: str,
    body: UpdateUserRequest,
    context: Annotated[RequestContext, Depends(require_manage_users)],
    revision: Annotated[int, Header(alias="X-Revision", ge=1)],
) -> AdminUserItem:
    return service.update_user(context, user_id, revision, body)
