import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Check,
  Copy,
  KeyRound,
  Search,
  ShieldCheck,
  UserCheck,
  Users,
} from "lucide-react";
import * as api from "../../api/client";
import { Dialog } from "../../components/Dialog";

type T = api.Types;

const ROLE_LABELS: Record<T["RoleAssignment"]["role"], string> = {
  employee: "普通员工",
  department_specialist: "部门专员",
  knowledge_admin: "知识管理员",
  system_admin: "系统管理员",
  evaluator: "评测人员",
};

export function formatRoles(
  roles: T["RoleAssignment"][],
  deptMap?: Record<string, string>,
): string {
  const extra = roles.filter((r) => r.role !== "employee");
  if (!extra.length) return "普通员工";
  return extra
    .map((r) => {
      const label = ROLE_LABELS[r.role];
      if (!r.scope_id) return label;
      const scope = deptMap?.[r.scope_id] ?? r.scope_id;
      return `${label}(${scope})`;
    })
    .join(" · ");
}

export default function AdminPanel({
  currentUserId,
  onClose,
  onSelfUpdated,
}: {
  currentUserId: string;
  onClose: () => void;
  onSelfUpdated: () => void;
}) {
  const [tab, setTab] = useState<"users" | "requests" | "invitations">("users");
  const [departments, setDepartments] = useState<T["Department"][]>([]);
  const [users, setUsers] = useState<T["AdminUserItem"][]>([]);
  const [requests, setRequests] = useState<T["RegistrationRequestItem"][]>([]);
  const [reqFilter, setReqFilter] = useState<"pending" | "approved" | "rejected">("pending");
  const [editing, setEditing] = useState<T["AdminUserItem"] | null>(null);
  const [editDept, setEditDept] = useState("");
  const [editSpecialist, setEditSpecialist] = useState(false);
  const [editKnowledgeKb, setEditKnowledgeKb] = useState("");
  const [editSysAdmin, setEditSysAdmin] = useState(false);
  const [editEvaluator, setEditEvaluator] = useState(false);
  const [editStatus, setEditStatus] = useState<"active" | "disabled">("active");
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const [reviewDepts, setReviewDepts] = useState<Record<string, string>>({});
  const [inviteDept, setInviteDept] = useState("");
  const [inviteHours, setInviteHours] = useState(72);
  const [createdInvite, setCreatedInvite] = useState<T["InvitationCreatedResponse"] | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [userQuery, setUserQuery] = useState("");

  const deptMap = Object.fromEntries(
    departments.map((d) => [d.department_id, d.name]),
  );
  const filteredUsers = userQuery.trim()
    ? users.filter((u) => {
        const q = userQuery.trim().toLowerCase();
        return (
          u.display_name.toLowerCase().includes(q) ||
          u.username.toLowerCase().includes(q) ||
          (u.department_name ?? "").toLowerCase().includes(q)
        );
      })
    : users;

  const loadAll = useCallback(async () => {
    setError("");
    try {
      const [deptsRes, usersRes, reqsRes] = await Promise.all([
        api.listDepartments(),
        api.listUsers(),
        api.listRegistrationRequests(reqFilter),
      ]);
      setDepartments(deptsRes.items);
      setUsers(usersRes.items);
      setRequests(reqsRes.items);
      if (deptsRes.items.length && !inviteDept) {
        setInviteDept(deptsRes.items[0].department_id);
      }
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "加载管理数据失败");
    }
  }, [reqFilter, inviteDept]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  function startEdit(u: T["AdminUserItem"]) {
    setEditing(u);
    setEditDept(u.department_id ?? "");
    setEditSpecialist(
      u.roles.some(
        (r) =>
          r.role === "department_specialist" && r.scope_id === u.department_id,
      ),
    );
    const ka = u.roles.find((r) => r.role === "knowledge_admin");
    setEditKnowledgeKb(ka?.scope_id ?? "");
    setEditSysAdmin(u.roles.some((r) => r.role === "system_admin"));
    setEditEvaluator(u.roles.some((r) => r.role === "evaluator"));
    setEditStatus(u.status);
    setError("");
  }

  async function saveUser(e: FormEvent) {
    e.preventDefault();
    if (!editing || busy) return;
    setBusy(true);
    setError("");
    try {
      const roles: T["RoleAssignment"][] = [];
      if (editSpecialist && editDept) {
        roles.push({ role: "department_specialist", scope_id: editDept });
      }
      if (editKnowledgeKb) {
        roles.push({ role: "knowledge_admin", scope_id: editKnowledgeKb });
      }
      if (editSysAdmin) {
        roles.push({ role: "system_admin" });
      }
      if (editEvaluator) {
        roles.push({ role: "evaluator" });
      }
      const body: T["UpdateUserRequest"] = {
        roles,
        status: editStatus,
      };
      if (editDept) {
        body.department_id = editDept;
      } else {
        body.clear_department = true;
      }
      await api.updateUser(editing.user_id, editing.revision, body);
      const isSelf = editing.user_id === currentUserId;
      const savedName = editing.display_name;
      setEditing(null);
      setNotice(`已更新成员「${savedName}」的部门与权限配置。`);
      await loadAll();
      if (isSelf) onSelfUpdated();
    } catch (err) {
      setError(err instanceof api.ApiError ? err.message : "保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleReview(
    req: T["RegistrationRequestItem"],
    decision: "approved" | "rejected",
  ) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const note = reviewNotes[req.request_id]?.trim();
      const dept = reviewDepts[req.request_id] || req.requested_department_id;
      const body: T["ReviewRegistrationRequest"] = { decision };
      if (decision === "approved" && dept) body.department_id = dept;
      if (note) body.note = note;
      await api.reviewRegistrationRequest(req.request_id, req.revision, body);
      setNotice(
        decision === "approved"
          ? `已批准「${req.display_name}」的注册申请。`
          : `已驳回「${req.display_name}」的注册申请。`,
      );
      await loadAll();
    } catch (err) {
      setError(err instanceof api.ApiError ? err.message : "审核操作失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateInvite(e: FormEvent) {
    e.preventDefault();
    if (!inviteDept || busy) return;
    setBusy(true);
    setError("");
    setCopied(false);
    try {
      const res = await api.createInvitation({
        department_id: inviteDept,
        expires_in_hours: inviteHours,
      });
      setCreatedInvite(res);
    } catch (err) {
      setError(err instanceof api.ApiError ? err.message : "创建邀请码失败");
    } finally {
      setBusy(false);
    }
  }

  async function copyCode() {
    if (!createdInvite) return;
    await navigator.clipboard.writeText(createdInvite.code);
    setCopied(true);
  }

  return (
    <Dialog title="成员与权限管理" close={onClose} wide>
      <div className="panelShell">
        <div className="morphTabs" role="tablist" aria-label="成员管理分类">
          <button
            type="button"
            role="tab"
            aria-selected={tab === "users"}
            className={tab === "users" ? "active" : ""}
            onClick={() => {
              setTab("users");
              setNotice("");
              setError("");
            }}
          >
            <Users size={15} />
            <span>成员 ({users.length})</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "requests"}
            className={tab === "requests" ? "active" : ""}
            onClick={() => {
              setTab("requests");
              setNotice("");
              setError("");
            }}
          >
            <UserCheck size={15} />
            <span>注册审核</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={tab === "invitations"}
            className={tab === "invitations" ? "active" : ""}
            onClick={() => {
              setTab("invitations");
              setNotice("");
              setError("");
            }}
          >
            <KeyRound size={15} />
            <span>邀请码</span>
          </button>
        </div>

        {error && (
          <div className="error alertError panelAlert" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="success panelAlert" role="status">
            {notice}
          </div>
        )}

        <div className="panelContent">
          {tab === "users" && (
            <div className="adminList">
              {editing ? (
                <form className="adminForm" onSubmit={saveUser}>
                <h4>
                  编辑成员：{editing.display_name} ({editing.username})
                </h4>
                <label htmlFor="edit-dept">任职部门</label>
                <div className="entry">
                  <select
                    id="edit-dept"
                    value={editDept}
                    onChange={(e) => {
                      const next = e.target.value;
                      setEditDept(next);
                      if (next !== editing.department_id) {
                        setEditSpecialist(false);
                      }
                    }}
                  >
                    <option value="">未分配部门</option>
                    {departments.map((d) => (
                      <option key={d.department_id} value={d.department_id}>
                        {d.name}
                      </option>
                    ))}
                  </select>
                </div>

                <label className="checkRow">
                  <input
                    type="checkbox"
                    checked={editSpecialist}
                    disabled={!editDept}
                    onChange={(e) => setEditSpecialist(e.target.checked)}
                  />
                  授予当前部门专员（读取本部门专属资料）
                </label>

                <label htmlFor="edit-ka">知识管理员分管库（仅维护权限，不扩大阅读范围）</label>
                <div className="entry">
                  <select
                    id="edit-ka"
                    value={editKnowledgeKb}
                    onChange={(e) => setEditKnowledgeKb(e.target.value)}
                  >
                    <option value="">无</option>
                    {departments.map((d) => (
                      <option key={d.department_id} value={d.department_id}>
                        {d.name}
                      </option>
                    ))}
                  </select>
                </div>

                <label className="checkRow">
                  <input
                    type="checkbox"
                    checked={editSysAdmin}
                    onChange={(e) => setEditSysAdmin(e.target.checked)}
                  />
                  系统管理员（成员、邀请与审核管理）
                </label>

                <label className="checkRow">
                  <input
                    type="checkbox"
                    checked={editEvaluator}
                    onChange={(e) => setEditEvaluator(e.target.checked)}
                  />
                  评测人员（查看本人检索诊断，不扩大阅读范围）
                </label>

                <label htmlFor="edit-status">账号状态</label>
                <div className="entry">
                  <select
                    id="edit-status"
                    value={editStatus}
                    onChange={(e) =>
                      setEditStatus(e.target.value as "active" | "disabled")
                    }
                  >
                    <option value="active">正常</option>
                    <option value="disabled">停用</option>
                  </select>
                </div>

                <div className="actions">
                  <button type="button" onClick={() => setEditing(null)}>
                    返回列表
                  </button>
                  <button className="primary" disabled={busy}>
                    <ShieldCheck size={16} />
                    {busy ? "正在保存…" : "保存授权"}
                  </button>
                </div>
              </form>
            ) : (
              <>
                <div className="searchBox">
                  <Search size={15} />
                  <input
                    value={userQuery}
                    onChange={(e) => setUserQuery(e.target.value)}
                    placeholder="按姓名、账号或部门筛选成员…"
                    aria-label="筛选成员"
                  />
                </div>
                {filteredUsers.map((u) => (
                  <div key={u.user_id} className="adminRow">
                    <div className="adminRowInfo">
                      <div className="itemCardTitle">
                        <strong>{u.display_name}</strong>
                        <small>@{u.username}</small>
                        {u.is_demo && (
                          <span className="badge neutral">演示</span>
                        )}
                        {u.status === "disabled" && (
                          <span className="badge danger">已停用</span>
                        )}
                      </div>
                      <small>
                        {u.department_name || "未分配部门"} ·{" "}
                        {formatRoles(u.roles, deptMap)}
                      </small>
                    </div>
                    <button
                      type="button"
                      className="btnSm"
                      onClick={() => startEdit(u)}
                    >
                      调整
                    </button>
                  </div>
                ))}
                {!filteredUsers.length && (
                  <p className="panelEmpty">未找到匹配的成员记录。</p>
                )}
              </>
            )}
          </div>
        )}

        {tab === "requests" && (
          <div className="adminList">
            <div className="segment">
              {(["pending", "approved", "rejected"] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  className={reqFilter === s ? "active" : ""}
                  onClick={() => setReqFilter(s)}
                >
                  {s === "pending"
                    ? "待审核"
                    : s === "approved"
                      ? "已通过"
                      : "已驳回"}
                </button>
              ))}
            </div>
            {!requests.length && <p className="muted">暂无该状态的注册申请</p>}
            {requests.map((r) => (
              <div key={r.request_id} className="adminCard">
                <div>
                  <strong>
                    {r.display_name} <small>@{r.username}</small>
                  </strong>
                  <small>意向部门：{r.requested_department_name}</small>
                  {r.review_note && <small>备注：{r.review_note}</small>}
                </div>
                {r.status === "pending" && (
                  <div className="reviewControls">
                    <select
                      aria-label="确认部门"
                      value={
                        reviewDepts[r.request_id] || r.requested_department_id
                      }
                      onChange={(e) =>
                        setReviewDepts((prev) => ({
                          ...prev,
                          [r.request_id]: e.target.value,
                        }))
                      }
                    >
                      {departments.map((d) => (
                        <option key={d.department_id} value={d.department_id}>
                          {d.name}
                        </option>
                      ))}
                    </select>
                    <input
                      placeholder="审核备注（驳回原因等，可选）"
                      value={reviewNotes[r.request_id] ?? ""}
                      onChange={(e) =>
                        setReviewNotes((prev) => ({
                          ...prev,
                          [r.request_id]: e.target.value,
                        }))
                      }
                    />
                    <div className="actions">
                      <button
                        type="button"
                        className="danger"
                        disabled={busy}
                        onClick={() => handleReview(r, "rejected")}
                      >
                        驳回
                      </button>
                      <button
                        type="button"
                        className="primary"
                        disabled={busy}
                        onClick={() => handleReview(r, "approved")}
                      >
                        批准开通
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {tab === "invitations" && (
          <form className="adminForm" onSubmit={handleCreateInvite}>
            <label htmlFor="inv-dept">绑定部门</label>
            <div className="entry">
              <select
                id="inv-dept"
                value={inviteDept}
                onChange={(e) => setInviteDept(e.target.value)}
                required
              >
                {departments.map((d) => (
                  <option key={d.department_id} value={d.department_id}>
                    {d.name}
                  </option>
                ))}
              </select>
            </div>
            <label htmlFor="inv-hours">有效期（小时）</label>
            <div className="entry">
              <input
                id="inv-hours"
                type="number"
                min={1}
                max={720}
                value={inviteHours}
                onChange={(e) => setInviteHours(Number(e.target.value))}
                required
              />
            </div>
            <button className="primary" disabled={busy || !inviteDept}>
              <KeyRound size={16} />
              生成一次性邀请码
            </button>
            {createdInvite && (
              <div className="inviteBox">
                <small>
                  部门：{createdInvite.department_name}（明文仅展示一次，请及时保存）
                </small>
                <div className="inviteCode">
                  <code>{createdInvite.code}</code>
                  <button type="button" onClick={copyCode} aria-label="复制邀请码">
                    {copied ? <Check size={16} /> : <Copy size={16} />}
                  </button>
                </div>
              </div>
            )}
          </form>
        )}
        </div>
      </div>
    </Dialog>
  );
}
