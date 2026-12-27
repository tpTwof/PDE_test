import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.auth import router as auth
from backend.auth.service import initialize_accounts
from backend.chat import router as chat
from backend.chat import schema
from backend.chat.graph import build_graph
from backend.chat.nodes.answer import drain_memory_tasks
from backend.conversation import router as conversation
from backend.conversation import schema as turns
from backend.conversation.service import Conversations
from backend.core import leases, timing
from backend.core.config import ROOT
from backend.core.database import engine, ensure_schema, exclusive_instance
from backend.core.exceptions import Failure
from backend.core.schema import Schema, new_id
from backend.infrastructure.checkpointer import is_postgres_checkpointer, open_checkpointer
from backend.knowledge_base import router as knowledge_base
from backend.knowledge_base import schema as evidence
from backend.knowledge_base.ingestion.jobs import (
    drain_index_jobs,
    start_index_jobs,
    stop_index_jobs,
)
from backend.knowledge_base.retrieval.cache import token_cache
from backend.knowledge_base.retrieval.rerank import reranker
from backend.knowledge_base.service import initialize_knowledge_bases, recover_jobs


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    guard = exclusive_instance(engine, shared=is_postgres_checkpointer())
    await asyncio.to_thread(guard.__enter__)
    try:
        async with serving(app):
            yield
    finally:
        await asyncio.to_thread(guard.__exit__, None, None, None)


def _initialize():
    from sqlalchemy import text

    from backend.core.database import database

    ensure_schema(engine)
    if engine.dialect.name == "postgresql":
        with database(write=True) as db:
            db.execute(text("SELECT pg_advisory_xact_lock(73543)"))
            initialize_accounts()
            initialize_knowledge_bases()
    else:
        initialize_accounts()
        initialize_knowledge_bases()
    recover_jobs()


@asynccontextmanager
async def serving(app: FastAPI) -> AsyncIterator[None]:
    await asyncio.to_thread(_initialize)
    types = [
        t
        for module in (schema, turns, evidence)
        for t in vars(module).values()
        if isinstance(t, type) and issubclass(t, Schema)
    ]
    async with open_checkpointer(types) as saver:
        app.state.conversations = Conversations(build_graph(saver))
        await app.state.conversations.recover()

        async def renew():
            await asyncio.to_thread(leases.renew)

        async def recover_turns():
            async with asyncio.timeout(10):
                await app.state.conversations.recover()

        async def recover_indexes():
            async with asyncio.timeout(10):
                await asyncio.to_thread(recover_jobs)

        stop = asyncio.Event()
        tasks = []
        if engine.dialect.name == "postgresql":
            tasks = [
                asyncio.create_task(leases.maintain(stop, action))
                for action in (renew, recover_turns, recover_indexes)
            ]
        token_cache.invalidate()
        start_index_jobs()
        try:
            reranker.start()
            yield
        finally:
            stop_index_jobs()
            try:
                await asyncio.to_thread(drain_index_jobs)
                await drain_memory_tasks()
                await asyncio.to_thread(reranker.close)
            finally:
                stop.set()
                await asyncio.gather(*tasks)
                token_cache.invalidate()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def error(request: Request, exc: Failure) -> JSONResponse:
    return JSONResponse(
        exc.response(request.state.request_id).model_dump(),
        status_code=exc.status,
        headers={
            "X-Request-ID": request.state.request_id,
            **({"Retry-After": str(exc.retry_after)} if exc.retry_after else {}),
        },
    )


app.add_exception_handler(Failure, error)
app.add_exception_handler(RequestValidationError, lambda req, exc: error(req, Failure(422)))
app.add_exception_handler(Exception, lambda req, exc: error(req, Failure(500)))
app.add_exception_handler(404, lambda req, exc: error(req, Failure(404)))


def validate_request(request: Request) -> None:
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin") or request.headers.get("referer", "").rstrip("/")
        if origin != str(request.base_url).rstrip("/") and not (
            not request.headers.get("origin") and origin.startswith(str(request.base_url))
        ):
            raise Failure(403)
        ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
        is_version_upload = (
            request.method == "POST"
            and request.url.path.startswith("/api/v1/admin/knowledge-bases/")
            and request.url.path.endswith("/versions")
        )
        is_mock_idp_submit = (
            request.method == "POST" and request.url.path == "/api/v1/auth/sso/mock/authorize"
        )
        if request.headers.get("content-length", "0") != "0":
            if is_version_upload:
                if ctype != "multipart/form-data":
                    raise Failure(415)
            elif is_mock_idp_submit:
                if ctype != "application/x-www-form-urlencoded":
                    raise Failure(415)
            elif ctype != "application/json":
                raise Failure(415)
    if request.method == "GET":
        if request.url.path.endswith(
            (
                "/conversations",
                "/turns",
                "/admin/users",
                "/admin/knowledge-bases",
                "/evidence",
            )
        ):
            allowed = {"cursor", "limit"}
        elif request.url.path.endswith("/admin/registration-requests"):
            allowed = {"cursor", "limit", "status"}
        elif request.url.path.startswith(
            "/api/v1/admin/knowledge-bases/"
        ) and request.url.path.endswith("/versions"):
            allowed = {"cursor", "limit", "document_no", "state"}
        elif request.url.path.endswith("/auth/sso/callback"):
            allowed = {"code", "state", "error", "error_description"}
        elif request.url.path.endswith("/auth/sso/mock/authorize"):
            allowed = {
                "response_type",
                "client_id",
                "redirect_uri",
                "state",
                "code_challenge",
                "code_challenge_method",
                "scope",
            }
        elif request.url.path.endswith("/admin/feedback"):
            allowed = {"cursor", "limit", "kb_id"}
        else:
            allowed = set()
    else:
        allowed = set()
    if set(request.query_params) - allowed:
        raise Failure(422)


class RequestMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        req = Request(scope)
        req.state.request_id = new_id()

        async def respond(message: Message) -> None:
            if message["type"] == "http.response.start":
                if message["status"] >= 400:
                    timing.update(status="rejected", http_status=message["status"])
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = req.state.request_id
                if req.url.path.startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        if req.method == "POST" and req.url.path == "/api/v1/turns":
            with timing.timeline(req.state.request_id):
                await self.dispatch(req, scope, receive, respond)
        else:
            await self.dispatch(req, scope, receive, respond)

    async def dispatch(self, req, scope, receive, respond):
        try:
            if req.url.path.startswith("/api/"):
                validate_request(req)
        except Failure as exc:
            await error(req, exc)(scope, receive, respond)
            return
        await self.app(scope, receive, respond)


app.add_middleware(RequestMiddleware)
for module in (auth, chat, conversation, knowledge_base):
    app.include_router(module.router, prefix="/api/v1")
if (ROOT / "frontend/dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "frontend/dist", html=True))
