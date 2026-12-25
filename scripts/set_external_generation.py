"""Toggle per-version can_generate_externally in business.sqlite (dev/test data only)."""

import argparse
from datetime import UTC, datetime

from sqlalchemy import select

from backend.core.database import database, lock_for_update
from backend.knowledge_base.model import Version
from backend.knowledge_base.policy import resolve_effective_policy


def main() -> None:
    parser = argparse.ArgumentParser(
        description="批量开启或关闭业务库文档版本的生成外发许可（仅用于测试样例数据）。"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--enable", action="store_true", help="开启 can_generate_externally")
    group.add_argument("--disable", action="store_true", help="关闭 can_generate_externally")
    parser.add_argument(
        "--document-no",
        action="append",
        default=[],
        help="可选：仅针对指定文件编号（可重复传入）；省略则更新全部已发布版本",
    )
    args = parser.parse_args()
    flag = bool(args.enable)

    with database(write=True) as db:
        stmt = select(Version).where(
            Version.is_published.is_(True),
            Version.state == "published",
            Version.can_generate_externally != flag,
        )
        if args.document_no:
            stmt = stmt.where(Version.document_no.in_(args.document_no))
        changed = 0
        for doc in db.scalars(lock_for_update(stmt)):
            doc.can_generate_externally = flag
            doc.effective_policy = resolve_effective_policy(doc).model_dump()
            doc.revision += 1
            doc.updated_at = datetime.now(UTC).isoformat()
            changed += 1
        state = "ENABLED" if flag else "DISABLED"
        print(f"can_generate_externally -> {state} ({changed} versions updated)")


if __name__ == "__main__":
    main()
