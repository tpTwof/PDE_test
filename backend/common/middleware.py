from fastapi.responses import JSONResponse

from backend.common.errors import error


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
