"""Isolated opt-in test. Never grant permissions in the application database."""

import argparse
import os
import sys
import tempfile


def run() -> None:
    if __name__ != "__main__" or "backend.core.config" in sys.modules:
        raise RuntimeError("Run in a fresh CLI process")
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(
            DATA_DIR=folder, DATABASE_URL=" ", CHECKPOINTER_URL=" ", ROUTER_LLM_ENABLED="false"
        )
        os.environ["ALLOW_EXTERNAL_QUERY"] = "true"
        os.environ.update(
            DEMO_MODE="true",
            SSO_ENABLED="false",
            ADMIN_PASSWORD="",
            ALLOW_PASSWORD_LOGIN="true",
            COOKIE_SECURE="false",
            EMBEDDING_PROVIDER="disabled",
        )
        import json

        from fastapi.testclient import TestClient
        from sqlalchemy import update

        from backend.auth.model import Account
        from backend.auth.repository import passwords
        from backend.chat.nodes import answer, intent
        from backend.core.database import database, engine
        from backend.core.schema import new_id
        from backend.infrastructure.llm import structured
        from backend.knowledge_base.ingestion.__main__ import main as ingest
        from backend.knowledge_base.model import Version
        from backend.main import app

        calls = []

        async def verify_call(schema: type, instruction: str, payload: str) -> object:
            if schema.__name__ == "RagAnswerResult":
                assert "相关原始记录与凭证须至少保存" in payload
            result = await structured(schema, instruction, payload)
            calls.append(schema.__name__)
            return result

        intent.structured = answer.structured = verify_call
        try:
            ingest()
            with TestClient(app, headers={"origin": "http://testserver"}) as client:
                pwd = new_id()
                with database(write=True) as db:
                    db.execute(
                        update(Version)
                        .where(Version.document_no == "CWB-2026-0033")
                        .values(can_generate_externally=True)
                    )
                    db.get(Account, "employee").password_hash = passwords.hash(pwd)
                assert (
                    client.post(
                        "/api/v1/auth/login", json={"username": "employee", "password": pwd}
                    ).status_code
                    == 200
                )
                response = client.post(
                    "/api/v1/turns",
                    headers={"Idempotency-Key": new_id()},
                    json={"question": "费用报销相关原始记录与凭证须至少保存几年？"},
                )
                part = json.loads(response.text.splitlines()[4][6:])
                print(calls, part.get("status"), part.get("degraded"))
                assert (
                    calls == ["QueryPlanResult", "RagAnswerResult"]
                    and any(tok in part["text"] for tok in ("3年", "3 年", "三年"))
                    and part["citations"]
                )
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="经授权后向 DeepSeek 发送脱敏测试问题与对应原文。")
    parser.add_argument("--allow-external", action="store_true", required=True)
    parser.parse_args()
    run()
