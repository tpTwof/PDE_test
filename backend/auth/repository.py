import time
from hashlib import sha256
from secrets import token_urlsafe

from pwdlib import PasswordHash
from sqlalchemy import delete

from backend.core.config import settings
from backend.core.database import database

from .model import Account, Login
from .schema import UserResponse

passwords = PasswordHash.recommended()


def seed_accounts() -> None:
    with database(write=True) as db:
        generated = []
        for key, name in [("employee", "普通员工"), ("hr", "人事专员"), ("finance", "财务专员")]:
            if db.get(Account, key):
                continue
            password = token_urlsafe(12)
            generated.append(f"{key} {password}")
            db.add(
                Account(
                    user_id=key,
                    display_name=name,
                    group_ids=["employees"] + ([] if key == "employee" else [key]),
                    password_hash=passwords.hash(password),
                )
            )
        if generated:
            with (settings.p1_data / "accounts.txt").open("a", encoding="utf8") as file:
                file.write("\n".join(generated) + "\n")


def find_hash(username: str) -> str | None:
    with database() as db:
        account = db.get(Account, username)
        return account.password_hash if account else None


def digest(sid: str) -> str:
    return sha256(sid.encode()).hexdigest()


def store_login(username: str, sid: str) -> None:
    with database(write=True) as db:
        db.execute(delete(Login).where(Login.expires <= time.time()))
        db.add(Login(user_id=username, digest=digest(sid), expires=time.time() + 43200))


def remove_login(sid: str) -> None:
    with database(write=True) as db:
        db.execute(delete(Login).where(Login.digest == digest(sid)))


def find_user(sid: str) -> UserResponse | None:
    with database() as db:
        login = db.get(Login, digest(sid))
        if login and login.expires > time.time() and (a := db.get(Account, login.user_id)):
            return UserResponse(
                user_id=a.user_id,
                display_name=a.display_name,
                group_ids=a.group_ids,
                permissions=["ask"],
            )
        return None
