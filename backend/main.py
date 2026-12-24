from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.api import admin, auth, chat
from backend.api.exceptions import failed
from backend.api.middleware import guard
from backend.config import BASE, ROOT
from backend.domain.errors import AppError
from backend.infra.database import documents as repository
from backend.services.rag import retrieval


@asynccontextmanager
async def startup(app):
    repository.init()
    retrieval.initialize()
    yield


app = FastAPI(lifespan=startup, openapi_url=None)
for router in (auth.api, chat.api, admin.api):
    app.include_router(router, prefix=BASE)


app.middleware("http")(guard)
for exception in (AppError, HTTPException, RequestValidationError):
    app.add_exception_handler(exception, failed)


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
    return FileResponse(ROOT / "docs/api/openapi.json")
