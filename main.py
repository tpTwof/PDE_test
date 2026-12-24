from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api import admin, auth, chat
from backend.config import BASE, ROOT
from backend.domain.errors import AppError, error
from backend.infra import repository
from backend.services import retrieval


@asynccontextmanager
async def startup(app):
    repository.init()
    retrieval.initialize()
    yield


app = FastAPI(lifespan=startup, openapi_url=None)
for router in (auth.api, chat.api, admin.api):
    app.include_router(router, prefix=BASE)


@app.middleware("http")
async def guard(req, call_next):
    if req.method not in ("GET", "HEAD"):
        origin = req.headers.get("origin")
        if (origin and origin != str(req.base_url).rstrip("/")) or req.headers.get(
            "sec-fetch-site"
        ) == "cross-site":
            return JSONResponse(error(403), 403)
        if int(req.headers.get("content-length", "0")) > 11000000:
            return JSONResponse(error(413), 413)
    res = await call_next(req)
    res.headers["Cache-Control"] = "no-store"
    res.headers["X-Content-Type-Options"] = "nosniff"
    res.headers["X-Frame-Options"] = "DENY"
    return res


@app.exception_handler(AppError)
@app.exception_handler(HTTPException)
@app.exception_handler(RequestValidationError)
async def failed(req, exc):
    code = getattr(exc, "status_code", 422)
    return JSONResponse(error(code), code)


FRONTEND = ROOT / "frontend" / "dist"
app.mount("/static", StaticFiles(directory=FRONTEND / "static", check_dir=False))


@app.get("/")
async def home():
    page = FRONTEND / "index.html"
    if not page.is_file():
        return JSONResponse(
            {"message": "请进入 frontend 目录运行 npm ci 和 npm run build"}, 503
        )
    return FileResponse(page)


@app.get("/openapi.json")
async def spec():
    return FileResponse(ROOT / "docs/openapi.json")
