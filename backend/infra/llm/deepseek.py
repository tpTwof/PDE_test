from backend.config import settings
from backend.config.business import GENERATION
from backend.domain.redaction import redact
from backend.infra.llm.prompts import EXTRACT_MESSAGES


def generate(q, row):
    from langchain_core.prompts import ChatPromptTemplate
    from langchain_deepseek import ChatDeepSeek

    prompt = ChatPromptTemplate.from_messages(EXTRACT_MESSAGES)
    llm = ChatDeepSeek(
        model=settings.DEEPSEEK_MODEL,
        api_base=settings.DEEPSEEK_BASE_URL,
        timeout=settings.DEEPSEEK_TIMEOUT,
        **GENERATION,
    )
    answer = "".join(
        t.content for t in (prompt | llm).stream({"q": redact(q), "text": redact(row)})
    ).strip()
    return answer if answer and answer in row else None
