import json
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe

from pwdlib import PasswordHash
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.orm import Session

from backend.core.config import settings
from backend.core.database import database, lock_for_update
from backend.core.exceptions import Failure
from backend.core.schema import new_id

from .model import (
    Account,
    Department,
    ExternalIdentity,
    Invitation,
    Login,
    RegistrationRequest,
    SsoState,
    UserRole,
)
from .schema import (
    AccountStatus,
    AdminUserItem,
    AdminUserPageResponse,
    CreateInvitationRequest,
    DepartmentItem,
    DepartmentListResponse,
    InvitationCreatedResponse,
    PermissionName,
    RegistrationRequestItem,
    RegistrationRequestPageResponse,
    RegistrationStatus,
    ReviewRegistrationRequest,
    RoleAssignment,
    UpdateUserRequest,
    UserResponse,
)
from .sso import SsoIdentity

passwords = PasswordHash.recommended()

DEFAULT_DEPARTMENTS: list[tuple[str, str, bool]] = [
    ("hr", "人力资源部", True),
    ("finance", "财务部", True),
    ("it", "IT部", False),
    ("supply_chain", "供应链部", False),
    ("manufacturing", "制造部", False),
    ("after_sales", "售后服务部", False),
    ("ehs", "安全环保部", False),
    ("legal", "法务部", False),
    ("rd", "研发部", False),
    ("admin_office", "综合办公部", False),
    ("marketing", "营销部", False),
    ("quality", "质量部", False),
]


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def normalize_username(username: str) -> str:
    return username.strip().lower()


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def ensure_schema_migration() -> None:
    with database(write=True) as db:
        cols = {col["name"] for col in inspect(db.connection()).get_columns("accounts")}
        if not cols:
            return
        added_username = False
        if "username" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN username VARCHAR"))
            added_username = True
        if "department_id" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN department_id VARCHAR"))
        if "status" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN status VARCHAR DEFAULT 'active'"))
        if "is_demo" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN is_demo BOOLEAN DEFAULT FALSE"))
        if "revision" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN revision INTEGER DEFAULT 1"))
        if "created_at" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN created_at VARCHAR"))
        if "updated_at" not in cols:
            db.execute(text("ALTER TABLE accounts ADD COLUMN updated_at VARCHAR"))

        ts = now_iso()
        if added_username:
            legacy_rows = db.execute(
                text(
                    "SELECT user_id, group_ids FROM accounts"
                    if "group_ids" in cols
                    else "SELECT user_id, '[]' FROM accounts"
                )
            ).fetchall()
            for uid, raw_groups in legacy_rows:
                groups = (
                    json.loads(raw_groups) if isinstance(raw_groups, str) else (raw_groups or [])
                )
                is_demo = uid in {"employee", "hr", "finance"}
                dept = "hr" if "hr" in groups else ("finance" if "finance" in groups else None)
                db.execute(
                    text(
                        "UPDATE accounts SET username=:u, department_id=:d, status='active', "
                        "is_demo=:demo, revision=1, created_at=:ts, updated_at=:ts "
                        "WHERE user_id=:uid"
                    ),
                    {"u": uid.lower(), "d": dept, "demo": is_demo, "ts": ts, "uid": uid},
                )
                for grp in groups:
                    if grp in {"hr", "finance"}:
                        db.add(
                            UserRole(
                                role_id=new_id(),
                                user_id=uid,
                                role="department_specialist",
                                scope_id=grp,
                            )
                        )
            db.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS ix_accounts_username ON accounts(username)")
            )
        if "group_ids" in cols:
            # Legacy NOT NULL column prevents inserts after role migration.
            db.flush()
            db.execute(text("ALTER TABLE accounts DROP COLUMN group_ids"))


def seed_accounts() -> None:
    ensure_schema_migration()
    with database(write=True) as db:
        for idx, (dept_id, name, is_open) in enumerate(DEFAULT_DEPARTMENTS):
            existing = db.get(Department, dept_id)
            if not existing:
                db.add(
                    Department(
                        department_id=dept_id,
                        name=name,
                        is_open_for_registration=is_open,
                        display_order=idx,
                    )
                )

        generated: list[str] = []
        ts = now_iso()

        has_sys_admin = db.scalar(select(UserRole).where(UserRole.role == "system_admin"))
        if not has_sys_admin and not db.get(Account, "admin"):
            admin_pw = settings.admin_password.get_secret_value() or token_urlsafe(12)
            if not settings.admin_password.get_secret_value():
                generated.append(f"admin {admin_pw}")
            db.add(
                Account(
                    user_id="admin",
                    username="admin",
                    display_name="系统管理员",
                    password_hash=passwords.hash(admin_pw),
                    department_id=None,
                    status="active",
                    is_demo=False,
                    revision=1,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            db.add(UserRole(role_id=new_id(), user_id="admin", role="system_admin", scope_id=None))

        if settings.demo_mode:
            demo_specs: list[tuple[str, str, str | None]] = [
                ("employee", "普通员工", None),
                ("hr", "人事专员", "hr"),
                ("finance", "财务专员", "finance"),
            ]
            for key, name, dept_id in demo_specs:
                if db.get(Account, key):
                    continue
                password = token_urlsafe(12)
                generated.append(f"{key} {password}")
                db.add(
                    Account(
                        user_id=key,
                        username=key,
                        display_name=name,
                        password_hash=passwords.hash(password),
                        department_id=dept_id,
                        status="active",
                        is_demo=True,
                        revision=1,
                        created_at=ts,
                        updated_at=ts,
                    )
                )
                if dept_id:
                    db.add(
                        UserRole(
                            role_id=new_id(),
                            user_id=key,
                            role="department_specialist",
                            scope_id=dept_id,
                        )
                    )

        if generated:
            with (settings.data_dir / "accounts.txt").open("a", encoding="utf8") as file:
                file.write("\n".join(generated) + "\n")


def _department_map(db: Session) -> dict[str, Department]:
    return {d.department_id: d for d in db.scalars(select(Department))}


def _user_roles(db: Session, user_id: str) -> list[UserRole]:
    return list(
        db.scalars(
            select(UserRole)
            .where(UserRole.user_id == user_id)
            .order_by(UserRole.role, UserRole.scope_id)
        )
    )


def _build_roles(rows: list[UserRole]) -> list[RoleAssignment]:
    result = [RoleAssignment(role="employee")]
    for r in rows:
        result.append(RoleAssignment(role=r.role, scope_id=r.scope_id))
    return result


def _resolve_user(
    db: Session, account: Account, depts: dict[str, Department] | None = None
) -> UserResponse:
    dept_map = depts if depts is not None else _department_map(db)
    role_rows = _user_roles(db, account.user_id)
    groups = {"employees"}
    perms: set[PermissionName] = {"ask"}
    for r in role_rows:
        if r.role == "department_specialist" and r.scope_id and r.scope_id == account.department_id:
            groups.add(r.scope_id)
        elif r.role == "knowledge_admin" and r.scope_id:
            perms.add("maintain")
        elif r.role == "system_admin":
            perms.add("manage_users")
        elif r.role == "evaluator":
            perms.add("trace")
    dept = dept_map.get(account.department_id) if account.department_id else None
    return UserResponse(
        user_id=account.user_id,
        username=account.username,
        display_name=account.display_name,
        department_id=account.department_id,
        department_name=dept.name if dept else None,
        group_ids=sorted(groups),
        permissions=sorted(perms),
        roles=_build_roles(role_rows),
        status=account.status,
    )


def _to_admin_user(db: Session, account: Account, dept_map: dict[str, Department]) -> AdminUserItem:
    role_rows = _user_roles(db, account.user_id)
    dept = dept_map.get(account.department_id) if account.department_id else None
    return AdminUserItem(
        user_id=account.user_id,
        username=account.username,
        display_name=account.display_name,
        department_id=account.department_id,
        department_name=dept.name if dept else None,
        roles=_build_roles(role_rows),
        status=account.status,
        is_demo=account.is_demo,
        revision=account.revision,
        created_at=account.created_at,
        updated_at=account.updated_at,
    )


def _to_request_item(
    req: RegistrationRequest, dept_map: dict[str, Department]
) -> RegistrationRequestItem:
    dept = dept_map.get(req.requested_department_id)
    return RegistrationRequestItem(
        request_id=req.request_id,
        username=req.username,
        display_name=req.display_name,
        requested_department_id=req.requested_department_id,
        requested_department_name=dept.name if dept else req.requested_department_id,
        approved_department_id=req.approved_department_id,
        status=req.status,
        revision=req.revision,
        review_note=req.review_note,
        created_at=req.created_at,
        reviewed_at=req.reviewed_at,
    )


def _activate_account(
    db: Session,
    *,
    username: str,
    display_name: str,
    password_hash: str,
    department_id: str,
) -> Account:
    ts = now_iso()
    account = Account(
        user_id=new_id(),
        username=username,
        display_name=display_name,
        password_hash=password_hash,
        department_id=department_id,
        status="active",
        is_demo=False,
        revision=1,
        created_at=ts,
        updated_at=ts,
    )
    db.add(account)
    return account


def _username_in_use(db: Session, norm_username: str) -> bool:
    if db.scalar(select(Account).where(Account.username == norm_username)):
        return True
    pending = db.scalar(
        select(RegistrationRequest).where(
            RegistrationRequest.username == norm_username,
            RegistrationRequest.status == "pending",
        )
    )
    return pending is not None


def _paginate[T](
    items: list[T], keys: list[str], limit: int, cursor: str | None
) -> tuple[list[T], str | None]:
    if cursor and cursor not in keys:
        raise Failure(422)
    start = keys.index(cursor) + 1 if cursor else 0
    end = start + limit
    return items[start:end], keys[end - 1] if end < len(items) else None


def list_open_departments() -> DepartmentListResponse:
    with database() as db:
        rows = list(
            db.scalars(
                select(Department)
                .where(Department.is_open_for_registration.is_(True))
                .order_by(Department.display_order, Department.department_id)
            )
        )
        return DepartmentListResponse(
            items=[DepartmentItem(department_id=d.department_id, name=d.name) for d in rows]
        )


def list_all_departments() -> DepartmentListResponse:
    with database() as db:
        rows = list(
            db.scalars(
                select(Department).order_by(Department.display_order, Department.department_id)
            )
        )
        return DepartmentListResponse(
            items=[DepartmentItem(department_id=d.department_id, name=d.name) for d in rows]
        )


def authenticate_credentials(username: str, password: str) -> str:
    norm = normalize_username(username)
    with database() as db:
        account = db.scalar(select(Account).where(Account.username == norm))
        if account:
            if account.is_demo and not settings.demo_mode:
                raise Failure(401)
            if not account.password_hash or not passwords.verify(password, account.password_hash):
                raise Failure(401)
            if account.status != "active":
                raise Failure(403, "账号已被停用，请联系系统管理员")
            return account.user_id

        req = db.scalar(
            select(RegistrationRequest)
            .where(RegistrationRequest.username == norm)
            .order_by(RegistrationRequest.created_at.desc())
        )
        if req and passwords.verify(password, req.password_hash):
            if req.status == "pending":
                raise Failure(403, "注册申请正在审核中，请等待管理员批准")
            if req.status == "rejected":
                detail = (
                    f"注册申请已被驳回：{req.review_note}"
                    if req.review_note
                    else "注册申请已被驳回，请联系系统管理员"
                )
                raise Failure(403, detail)
        raise Failure(401)


def store_login(user_id: str, sid: str) -> None:
    with database(write=True) as db:
        db.execute(delete(Login).where(Login.expires <= time.time()))
        db.add(Login(user_id=user_id, digest=digest(sid), expires=time.time() + 43200))


def remove_login(sid: str) -> None:
    with database(write=True) as db:
        db.execute(delete(Login).where(Login.digest == digest(sid)))


def find_user(sid: str) -> UserResponse | None:
    if not sid:
        return None
    with database() as db:
        login = db.get(Login, digest(sid))
        if not login or login.expires <= time.time():
            return None
        account = db.get(Account, login.user_id)
        if not account or account.status != "active":
            return None
        if account.is_demo and not settings.demo_mode:
            return None
        return _resolve_user(db, account)


def register_with_invitation(
    username: str, display_name: str, password: str, invitation_code: str
) -> tuple[str, UserResponse]:
    norm = normalize_username(username)
    code_hash = digest(invitation_code)
    pw_hash = passwords.hash(password)
    sid = token_urlsafe(32)
    with database(write=True) as db:
        inv = db.scalar(select(Invitation).where(Invitation.code_hash == code_hash))
        if not inv:
            raise Failure(409, "邀请码无效")
        if inv.used_at is not None:
            raise Failure(409, "邀请码已被使用")
        if inv.expires_at <= now_iso():
            raise Failure(409, "邀请码已过期")
        if _username_in_use(db, norm):
            raise Failure(409, "用户名已存在或正在审核中")
        dept = db.get(Department, inv.department_id)
        if not dept or not dept.is_open_for_registration:
            raise Failure(409, "该部门暂未开放注册")

        account = _activate_account(
            db,
            username=norm,
            display_name=display_name,
            password_hash=pw_hash,
            department_id=inv.department_id,
        )
        inv.used_at = now_iso()
        inv.used_by_user_id = account.user_id
        db.execute(delete(Login).where(Login.expires <= time.time()))
        db.add(Login(user_id=account.user_id, digest=digest(sid), expires=time.time() + 43200))
        db.flush()
        return sid, _resolve_user(db, account)


def create_registration_request(
    username: str, display_name: str, password: str, department_id: str
) -> RegistrationRequest:
    norm = normalize_username(username)
    pw_hash = passwords.hash(password)
    with database(write=True) as db:
        dept = db.get(Department, department_id)
        if not dept or not dept.is_open_for_registration:
            raise Failure(422, "请选择已开放申请的部门")
        if _username_in_use(db, norm):
            raise Failure(409, "用户名已存在或正在审核中")
        req = RegistrationRequest(
            request_id=new_id(),
            username=norm,
            display_name=display_name,
            password_hash=pw_hash,
            requested_department_id=department_id,
            status="pending",
            revision=1,
            created_at=now_iso(),
        )
        db.add(req)
        return req


def create_invitation(actor_id: str, body: CreateInvitationRequest) -> InvitationCreatedResponse:
    code = token_urlsafe(18)
    ts = now_iso()
    expires = (datetime.now(UTC) + timedelta(hours=body.expires_in_hours)).isoformat()
    with database(write=True) as db:
        dept = db.get(Department, body.department_id)
        if not dept or not dept.is_open_for_registration:
            raise Failure(422, "仅支持为已开放成员管理的部门创建邀请")
        inv = Invitation(
            invitation_id=new_id(),
            code_hash=digest(code),
            department_id=dept.department_id,
            created_by=actor_id,
            expires_at=expires,
            created_at=ts,
        )
        db.add(inv)
        return InvitationCreatedResponse(
            invitation_id=inv.invitation_id,
            code=code,
            department_id=dept.department_id,
            department_name=dept.name,
            expires_at=expires,
            created_at=ts,
        )


def list_registration_requests(
    limit: int, cursor: str | None, status: RegistrationStatus | None
) -> RegistrationRequestPageResponse:
    with database() as db:
        dept_map = _department_map(db)
        stmt = select(RegistrationRequest).order_by(
            RegistrationRequest.created_at.desc(), RegistrationRequest.request_id.desc()
        )
        if status:
            stmt = stmt.where(RegistrationRequest.status == status)
        rows = list(db.scalars(stmt))
        items = [_to_request_item(r, dept_map) for r in rows]
        page, next_cursor = _paginate(items, [i.request_id for i in items], limit, cursor)
        return RegistrationRequestPageResponse(items=page, next_cursor=next_cursor)


def review_registration_request(
    actor_id: str, request_id: str, revision: int, body: ReviewRegistrationRequest
) -> RegistrationRequestItem:
    with database(write=True) as db:
        req = db.get(RegistrationRequest, request_id)
        if not req:
            raise Failure(404)
        if req.status != "pending" or req.revision != revision:
            raise Failure(409, "申请状态已变更，请刷新后重试")
        dept_map = _department_map(db)
        ts = now_iso()
        if body.decision == "approved":
            target_dept_id = body.department_id or req.requested_department_id
            dept = dept_map.get(target_dept_id)
            if not dept or not dept.is_open_for_registration:
                raise Failure(422, "请选择已开放成员管理的部门")
            if db.scalar(select(Account).where(Account.username == req.username)):
                raise Failure(409, "用户名已被其他账号占用")
            _activate_account(
                db,
                username=req.username,
                display_name=req.display_name,
                password_hash=req.password_hash,
                department_id=target_dept_id,
            )
            req.status = "approved"
            req.approved_department_id = target_dept_id
        else:
            req.status = "rejected"
        req.reviewed_by = actor_id
        req.reviewed_at = ts
        req.review_note = body.note
        req.revision += 1
        return _to_request_item(req, dept_map)


def list_users(limit: int, cursor: str | None) -> AdminUserPageResponse:
    with database() as db:
        dept_map = _department_map(db)
        rows = list(
            db.scalars(select(Account).order_by(Account.updated_at.desc(), Account.user_id.desc()))
        )
        items = [_to_admin_user(db, a, dept_map) for a in rows]
        page, next_cursor = _paginate(items, [i.user_id for i in items], limit, cursor)
        return AdminUserPageResponse(items=page, next_cursor=next_cursor)


def _count_active_system_admins(db: Session) -> int:
    rows = db.scalars(
        select(Account.user_id)
        .join(UserRole, UserRole.user_id == Account.user_id)
        .where(Account.status == "active", UserRole.role == "system_admin")
    )
    return len(set(rows))


def update_user(user_id: str, revision: int, body: UpdateUserRequest) -> AdminUserItem:
    with database(write=True) as db:
        account = db.get(Account, user_id)
        if not account:
            raise Failure(404)
        if account.revision != revision:
            raise Failure(409, "成员信息已更新，请刷新后重试")

        dept_map = _department_map(db)
        old_dept = account.department_id
        if body.clear_department:
            new_dept: str | None = None
        elif body.department_id is not None:
            dept = dept_map.get(body.department_id)
            if not dept or not dept.is_open_for_registration:
                raise Failure(422, "仅支持分配到已开放成员管理的部门")
            new_dept = body.department_id
        else:
            new_dept = old_dept

        new_status: AccountStatus = body.status if body.status is not None else account.status
        current_roles = _user_roles(db, user_id)
        was_active_admin = account.status == "active" and any(
            r.role == "system_admin" for r in current_roles
        )

        if body.roles is not None:
            desired_pairs: list[tuple[str, str | None]] = []
            seen: set[tuple[str, str | None]] = set()
            for item in body.roles:
                if item.role == "employee":
                    continue
                if item.role == "department_specialist":
                    if not item.scope_id or item.scope_id != new_dept:
                        raise Failure(422, "部门专员角色必须与当前任职部门一致")
                    dept = dept_map.get(item.scope_id)
                    if not dept or not dept.is_open_for_registration:
                        raise Failure(422, "该部门暂未开放专员授权")
                elif item.role == "knowledge_admin":
                    if not item.scope_id:
                        raise Failure(422, "知识管理员必须指定分管知识库")
                    dept = dept_map.get(item.scope_id)
                    if not dept or not dept.is_open_for_registration:
                        raise Failure(422, "所选知识库不存在或未开放")
                elif item.role == "system_admin" and item.scope_id is not None:
                    raise Failure(422, "系统管理员不应指定部门范围")
                elif item.role == "evaluator" and item.scope_id is not None:
                    raise Failure(422, "评测人员不应指定部门范围")
                pair = (item.role, item.scope_id)
                if pair not in seen:
                    seen.add(pair)
                    desired_pairs.append(pair)
        else:
            desired_pairs = []
            for r in current_roles:
                if r.role == "department_specialist" and new_dept != old_dept:
                    continue
                desired_pairs.append((r.role, r.scope_id))

        will_be_active_admin = new_status == "active" and any(
            role == "system_admin" for role, _ in desired_pairs
        )
        if was_active_admin and not will_be_active_admin and _count_active_system_admins(db) <= 1:
            raise Failure(409, "不能停用或撤销最后一个有效系统管理员")

        account.department_id = new_dept
        account.status = new_status
        account.revision += 1
        account.updated_at = now_iso()

        db.execute(delete(UserRole).where(UserRole.user_id == user_id))
        for role, scope_id in desired_pairs:
            db.add(UserRole(role_id=new_id(), user_id=user_id, role=role, scope_id=scope_id))

        if new_status == "disabled":
            db.execute(delete(Login).where(Login.user_id == user_id))

        db.flush()
        return _to_admin_user(db, account, dept_map)


def get_user_by_id(user_id: str) -> UserResponse | None:
    with database() as db:
        account = db.get(Account, user_id)
        if not account or account.status != "active":
            return None
        return _resolve_user(db, account)


def create_sso_state(state: str, code_verifier: str, ttl_seconds: int = 600) -> None:
    with database(write=True) as db:
        db.add(
            SsoState(
                state_hash=digest(state),
                code_verifier=code_verifier,
                expires_at=time.time() + ttl_seconds,
                used_at=None,
            )
        )


def consume_sso_state(state: str) -> str:
    now = time.time()
    with database(write=True) as db:
        row = db.scalar(
            lock_for_update(select(SsoState).where(SsoState.state_hash == digest(state)))
        )
        if not row or row.used_at is not None or row.expires_at <= now:
            raise Failure(401, "企业登录状态无效或已过期，请重新发起登录")
        row.used_at = now_iso()
        return row.code_verifier


def _unique_sso_username(db: Session, preferred: str) -> str:
    cleaned = preferred.strip().lower()[:56] or "sso_user"
    candidate = cleaned
    suffix = 1
    while db.scalar(select(Account).where(Account.username == candidate)):
        candidate = f"{cleaned[:50]}_{suffix}"
        suffix += 1
    return candidate


def _grant_sso_roles(db: Session, user_id: str, roles: list[str]) -> None:
    for role in roles:
        if role not in {"system_admin", "evaluator"}:
            continue
        exists = db.scalar(
            select(UserRole).where(
                UserRole.user_id == user_id,
                UserRole.role == role,
                UserRole.scope_id.is_(None),
            )
        )
        if not exists:
            db.add(UserRole(role_id=new_id(), user_id=user_id, role=role, scope_id=None))


def sync_sso_identity(identity: SsoIdentity) -> str:
    ts = now_iso()
    disabled_existing = False
    user_id = ""
    with database(write=True) as db:
        dept_map = _department_map(db)
        resolved_dept = identity.department_id if identity.department_id in dept_map else None
        ext = db.get(ExternalIdentity, (identity.issuer, identity.subject))
        if ext is not None:
            account = db.get(Account, ext.user_id)
            if not account:
                raise Failure(401)
            if not identity.is_active:
                account.status = "disabled"
                account.revision += 1
                account.updated_at = ts
                db.execute(delete(Login).where(Login.user_id == account.user_id))
                db.flush()
                disabled_existing = True
            else:
                old_dept = account.department_id
                account.display_name = identity.display_name[:128]
                if resolved_dept != old_dept:
                    account.department_id = resolved_dept
                    db.execute(
                        delete(UserRole).where(
                            UserRole.user_id == account.user_id,
                            UserRole.role == "department_specialist",
                        )
                    )
                account.status = "active"
                account.revision += 1
                account.updated_at = ts
                ext.updated_at = ts
                _grant_sso_roles(db, account.user_id, identity.roles)
                db.flush()
                user_id = account.user_id
        else:
            if not identity.is_active:
                raise Failure(403, "企业账号已停用")
            user_id = new_id()
            username = _unique_sso_username(db, identity.username)
            db.add(
                Account(
                    user_id=user_id,
                    username=username,
                    display_name=identity.display_name[:128],
                    password_hash="",
                    department_id=resolved_dept,
                    status="active",
                    is_demo=False,
                    revision=1,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            db.add(
                ExternalIdentity(
                    issuer=identity.issuer,
                    subject=identity.subject,
                    user_id=user_id,
                    created_at=ts,
                    updated_at=ts,
                )
            )
            _grant_sso_roles(db, user_id, identity.roles)
            db.flush()
    if disabled_existing:
        raise Failure(403, "企业账号已停用")
    return user_id
