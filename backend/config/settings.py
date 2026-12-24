import os

BASE = "/api/v1"
secure = os.getenv("KB_HTTPS") == "1"
accounts = {
    "employee": ("employee", []),
    "hr": ("hr", ["trace"]),
    "finance": ("finance", ["trace"]),
    "admin": ("employee", ["trace", "maintain"]),
    "test": ("employee", ["trace"]),
}


def invite_code():
    return os.getenv("KB_INVITE_CODE", "").strip()


def demo_password(name):
    return os.getenv("KB_PASSWORD_" + name.upper(), "") if name in accounts else ""


def embedding_enabled():
    return os.getenv("KB_CLOUD") == "1" and bool(os.getenv("DASHSCOPE_API_KEY"))


def generation_enabled():
    return os.getenv("KB_CLOUD") == "1" and bool(os.getenv("DEEPSEEK_API_KEY"))


def embedding_key():
    return os.environ["DASHSCOPE_API_KEY"]


EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-v4")
DIMENSION = int(os.getenv("EMBEDDING_DIMENSION", "1024"))
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_TIMEOUT = float(os.getenv("DEEPSEEK_TIMEOUT", "8"))
DEEPSEEK_BASE_URL = (
    os.getenv("DEEPSEEK_BASE_URL")
    or os.getenv("DEEPSEEK_API_BASE")
    or "https://api.deepseek.com"
)
