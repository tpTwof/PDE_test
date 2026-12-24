import asyncio

from backend.chat.prompts.templates import INTENT, QUOTE
from backend.chat.schema import IntentResult, QuoteResult
from backend.infrastructure.llm import structured


async def main() -> None:
    for schema, prompt, data in [
        (IntentResult, INTENT, "library 图书借阅。借阅期限是多少？"),
        (QuoteResult, QUOTE, "借阅期限是多少？证据：图书借阅期限为十天。"),
    ]:
        try:
            print(await structured(schema, prompt, data))
        except Exception as exc:  # noqa: BLE001 - avoid printing provider secrets.
            print(type(exc).__name__, getattr(exc, "status_code", None))
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
