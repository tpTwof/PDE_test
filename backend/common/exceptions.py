from fastapi.responses import JSONResponse

from backend.common.errors import error


async def failed(req, exc):
    code = getattr(exc, "status_code", 422)
    return JSONResponse(error(code), code)
