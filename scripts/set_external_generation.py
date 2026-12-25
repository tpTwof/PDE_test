"""Toggle per-version can_generate_externally in business.sqlite (dev/test data only)."""

import argparse

from sqlalchemy import update

from backend.core.database import database
from backend.knowledge_base.model import Version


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
        stmt = update(Version).where(Version.is_published.is_(True))
        if args.document_no:
            stmt = stmt.where(Version.document_no.in_(args.document_no))
        res = db.execute(stmt.values(can_generate_externally=flag))
        state = "ENABLED" if flag else "DISABLED"
        print(f"can_generate_externally -> {state} ({res.rowcount} versions updated)")


if __name__ == "__main__":
    main()
