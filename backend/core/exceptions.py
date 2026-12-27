from .schema import ErrorResponse

ERRORS = {
    401: ("unauthenticated", "请重新登录"),
    403: ("forbidden", "无权执行此操作"),
    404: ("not_found", "内容不存在或不可见"),
    409: ("conflict", "操作冲突，请稍后刷新"),
    415: ("unsupported_media", "请使用 JSON"),
    422: ("invalid_request", "请检查输入内容"),
    429: ("rate_limited", "提问次数已达上限"),
    500: ("internal", "服务异常，请稍后重试"),
    503: ("unavailable", "服务暂时不可用"),
}


class Failure(Exception):
    def __init__(
        self, status: int, message: str | None = None, *, retry_after: int | None = None
    ) -> None:
        self.status = status
        self.message = message
        self.retry_after = retry_after

    def response(self, request_id: str) -> ErrorResponse:
        code, default_message = ERRORS[self.status]
        return ErrorResponse(
            request_id=request_id,
            code=code,
            message=self.message or default_message,
            is_retryable=self.status == 429 or self.status >= 500,
        )
