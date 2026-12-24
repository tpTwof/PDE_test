from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.agent import chat
from backend.auth import router as auth
from backend.common.errors import AppError
from backend.common.exceptions import failed
from backend.common.middleware import guard
from backend.config import BASE, ROOT
from backend.conversation import router as conversation
from backend.document import crud as repository
from backend.document import router as document
from backend.rag import keywords


@asynccontextmanager
async def startup(app):
    repository.init()
    keywords.initialize()
    yield


app = FastAPI(lifespan=startup, openapi_url=None)
for router in (auth.api, conversation.api, chat.api, document.api):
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
