from backend.domain.documents import uid


class AppError(Exception):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__(status_code)


errors = {
    400: ("BAD_REQUEST", "参数有误"),
    401: ("UNAUTHORIZED", "账号或密码错误，或登录已过期"),
    403: ("FORBIDDEN", "无操作权限"),
    404: ("NOT_FOUND", "资源不存在或不可访问"),
    409: ("CONFLICT", "操作冲突，请检查版本或稍后重试"),
    413: ("FILE_TOO_LARGE", "文件过大"),
    415: ("UNSUPPORTED_MEDIA", "仅支持 DOCX"),
    422: ("VALIDATION_ERROR", "请检查输入字段"),
    429: ("RATE_LIMITED", "请求过于频繁，请稍后再试"),
    503: ("UNAVAILABLE", "服务暂不可用"),
}


def error(code):
    key, msg = errors[code]
    return {"code": key, "message": msg, "request_id": uid()}


def require(ok, code=404):
    if not ok:
        raise AppError(code)
