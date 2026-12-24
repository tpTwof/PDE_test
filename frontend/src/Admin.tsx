import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { FileUp, RefreshCw, Search, Settings2, Undo2 } from "lucide-react";
import { api, message } from "./api";
import {
  departments,
  states,
  roles,
  type Role,
  type Job,
  type Doc,
  type Dept,
} from "./types";
import { Modal } from "./ui";

const labels = {
  queued: "排队中",
  running: "处理中",
  failed: "失败",
  succeeded: "已完成",
};
type Task = Job & { label: string };
type Action =
  | { type: "policy" | "withdraw"; doc: Doc }
  | { type: "upload" }
  | { type: "rebuild"; department: Dept };
const titles = {
  policy: "访问策略",
  withdraw: "撤回文档",
  upload: "上传文档",
  rebuild: "重建索引",
};
const choices = Object.entries(departments).map(([v, label]) => (
  <option key={v} value={v}>
    {label}
  </option>
));
const docsPath = "/admin/documents";

function Edit({
  action,
  close,
  refresh,
  track,
}: {
  action: Action;
  close: () => void;
  refresh: () => void;
  track: (task: Task) => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const d = "doc" in action ? action.doc : null;
  const policy = d?.policy;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (saving) return;
    const data = new FormData(e.currentTarget);
    setSaving(true);
    setError("");
    try {
      if (action.type === "upload") {
        const file = data.get("file") as File;
        if (file.size > 10000000) {
          setError("文件不能超过 10 MB");
          return;
        }
        const job = await api<Job>(docsPath, "POST", data);
        track({ ...job, label: "导入 " + data.get("document_no") });
      } else if (action.type === "rebuild") {
        const department = action.department;
        const job = await api<Job>("/admin/rebuild", "POST", { department });
        track({ ...job, label: "重建" + departments[department] + "索引" });
      } else {
        const path =
          docsPath + "/" + encodeURIComponent(action.doc.document_id);
        if (action.type === "withdraw") await api(path, "DELETE");
        else
          await api(path + "/policy", "PUT", {
            roles: data.getAll("roles"),
            allow_embedding: data.has("embedding"),
            allow_generation: data.has("generation"),
          });
        refresh();
      }
      close();
    } catch (e) {
      setError(message(e));
    } finally {
      setSaving(false);
    }
  }
  return (
    <Modal
      title={titles[action.type]}
      close={() => {
        if (!saving) close();
      }}
    >
      <form onSubmit={submit}>
        {d && (
          <strong>
            {d.title} · {d.document_no} · {d.version}
          </strong>
        )}
        {action.type === "withdraw" && (
          <p>
            撤回后所有人将立即失去访问权限，旧引用也会失效。此操作不能撤销。
          </p>
        )}
        {action.type === "rebuild" && (
          <p>
            将重建{departments[action.department]}
            的索引并发布已配置权限的版本。发布后，已替换版本的引用将失效。
          </p>
        )}
        {action.type === "policy" && policy && (
          <>
            <fieldset>
              <legend>可读角色</legend>
              {Object.entries(roles).map(([key, label]) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    name="roles"
                    value={key}
                    defaultChecked={policy.roles.includes(key as Role)}
                  />
                  {label}
                </label>
              ))}
            </fieldset>
            <fieldset>
              <legend>外发许可</legend>
              <label>
                <input
                  type="checkbox"
                  name="embedding"
                  defaultChecked={policy.allow_embedding}
                />
                允许发送到百炼生成向量
              </label>
              <label>
                <input
                  type="checkbox"
                  name="generation"
                  defaultChecked={policy.allow_generation}
                />
                允许发送到 DeepSeek 生成回答
              </label>
            </fieldset>
            <small>
              不勾选角色将禁止全部阅读。收紧策略立即生效，放宽权限需重建索引。
            </small>
          </>
        )}
        {action.type === "upload" && (
          <>
            <label>
              部门<select name="department">{choices}</select>
            </label>
            <label>
              文件编号
              <input
                required
                name="document_no"
                placeholder="如 RLZY-2026-0034"
              />
            </label>
            <label>
              版本
              <input required name="version" placeholder="如 V1.1" />
            </label>
            <label>
              Word 文件（最大 10 MB）
              <input type="file" name="file" accept=".docx" required />
            </label>
            <small>
              文件编号和版本需与封面一致。上传后请设置阅读权限并重建索引。
            </small>
          </>
        )}
        {error && <div role="alert">{error}</div>}
        <div className="buttons">
          <button type="button" disabled={saving} onClick={close}>
            取消
          </button>
          <button
            className={action.type === "withdraw" ? "danger" : "primary"}
            disabled={saving}
          >
            {saving
              ? "提交中…"
              : action.type === "policy"
                ? "保存策略"
                : "确认" + titles[action.type]}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function TaskRow({ task, refresh }: { task: Task; refresh: () => void }) {
  const [job, setJob] = useState(task);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (job.state === "failed" || job.state === "succeeded") return;
    const ctrl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const next = await api<Job>(
          "/admin/jobs/" + encodeURIComponent(job.job_id),
          "GET",
          undefined,
          ctrl.signal,
        );
        setJob({ ...next, label: job.label });
        if (next.state === "succeeded") refresh();
      } catch (e) {
        if (!ctrl.signal.aborted) setError(message(e));
      }
    }, 1200);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [job, retry, refresh]);
  return (
    <div className="task">
      <strong>
        {job.label} · {labels[job.state]}
      </strong>
      <code>{job.job_id}</code>
      {job.error && (
        <div role="alert">
          {job.error.message} · {job.error.request_id}
        </div>
      )}
      {job.batch_id && <small>批次 {job.batch_id}</small>}
      {job.document_id && <small>文档 ID {job.document_id}</small>}
      {error && (
        <div role="alert">
          {error}
          <button
            onClick={() => {
              setError("");
              setRetry((x) => x + 1);
            }}
          >
            重试
          </button>
        </div>
      )}
    </div>
  );
}
export default function Admin({ visible }: { visible: boolean }) {
  const [docs, setDocs] = useState<Doc[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [action, setAction] = useState<Action>();
  const [keyword, setKeyword] = useState("");
  const [dept, setDept] = useState("");
  const [state, setState] = useState("");
  const [tasks, setTasks] = useState<Task[]>([]);
  const [query, setQuery] = useState("");
  const [lookupError, setLookupError] = useState("");
  const active = useRef<AbortController>(undefined);
  const refresh = useCallback(async () => {
    active.current?.abort();
    const ctrl = new AbortController();
    active.current = ctrl;
    setLoading(true);
    setError("");
    try {
      const data = await api<Doc[]>(docsPath, "GET", undefined, ctrl.signal);
      if (!ctrl.signal.aborted) setDocs(data);
    } catch (e) {
      if (!ctrl.signal.aborted) {
        setError(message(e));
        setDocs([]);
      }
    } finally {
      if (!ctrl.signal.aborted) setLoading(false);
    }
  }, []);
  useEffect(() => {
    if (visible) void refresh();
    return () => active.current?.abort();
  }, [visible, refresh]);
  function track(task: Task) {
    setTasks((items) => [
      task,
      ...items.filter((i) => i.job_id !== task.job_id),
    ]);
    if (task.state === "succeeded") void refresh();
  }
  async function lookup(e: FormEvent) {
    e.preventDefault();
    if (!query.trim()) return;
    setLookupError("");
    try {
      const job = await api<Job>(
        "/admin/jobs/" + encodeURIComponent(query.trim()),
      );
      track({ ...job, label: "任务查询" });
      setQuery("");
    } catch (e) {
      setLookupError(message(e));
    }
  }
  const filtered = docs.filter(
    (d) =>
      (!dept || d.department === dept) &&
      (!state || d.state === state) &&
      [d.title, d.document_no, d.version]
        .join(" ")
        .toLowerCase()
        .includes(keyword.trim().toLowerCase()),
  );
  return (
    <main className="admin" hidden={!visible}>
      <div className="admin-head">
        <h1>文档维护</h1>
        <button
          className="primary"
          onClick={() => setAction({ type: "upload" })}
        >
          <FileUp />
          上传文档
        </button>
      </div>
      <div className="admin-grid">
        <section className="library">
          <div className="filters">
            <span className="input">
              <Search />
              <input
                aria-label="搜索文档"
                placeholder="搜索标题、文件编号或版本"
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
            </span>
            <select
              aria-label="筛选部门"
              value={dept}
              onChange={(e) => setDept(e.target.value)}
            >
              <option value="">全部部门</option>
              {choices}
            </select>
            <select
              aria-label="筛选状态"
              value={state}
              onChange={(e) => setState(e.target.value)}
            >
              <option value="">全部状态</option>
              {Object.entries(states).map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
            <button
              aria-label="刷新文档"
              className="icon"
              disabled={loading}
              onClick={refresh}
            >
              <RefreshCw />
            </button>
          </div>
          {error && <div role="alert">{error}</div>}
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>文档 · {filtered.length} 份</th>
                  <th>状态</th>
                  <th>已保存的可读角色</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((d) => (
                  <tr key={d.document_id}>
                    <td>
                      <strong>{d.title}</strong>
                      <small>
                        {departments[d.department]} · {d.document_no} ·{" "}
                        {d.version}
                      </small>
                    </td>
                    <td>
                      <span className={"tag " + d.state}>
                        {states[d.state]}
                      </span>
                    </td>
                    <td>
                      {d.policy.roles.map((r) => roles[r]).join("、") ||
                        "无人可读"}
                      <small>
                        外发 ·{" "}
                        {[
                          d.policy.allow_embedding && "百炼",
                          d.policy.allow_generation && "DeepSeek",
                        ]
                          .filter(Boolean)
                          .join("、") || "已关闭"}
                      </small>
                    </td>
                    <td>
                      {d.state !== "withdrawn" && (
                        <div className="row-controls">
                          <button
                            onClick={() =>
                              setAction({ type: "policy", doc: d })
                            }
                          >
                            <Settings2 />
                            策略
                          </button>
                          <button
                            onClick={() =>
                              setAction({ type: "withdraw", doc: d })
                            }
                          >
                            <Undo2 />
                            撤回
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!filtered.length && !error && (
            <p>{loading ? "正在加载…" : "没有符合条件的文档"}</p>
          )}
        </section>
        <aside>
          <h3>索引发布</h3>
          <p>重建后发布新版本及新增授权。</p>
          {Object.entries(departments).map(([d, label]) => (
            <button
              key={d}
              onClick={() =>
                setAction({ type: "rebuild", department: d as Dept })
              }
            >
              <RefreshCw />
              重建{label}索引
            </button>
          ))}
          <h3>任务进度</h3>
          <form onSubmit={lookup}>
            <input
              aria-label="任务编号"
              value={query}
              placeholder="输入任务 ID"
              onChange={(e) => setQuery(e.target.value)}
            />
            <button className="icon" aria-label="查询任务">
              <Search />
            </button>
          </form>
          {lookupError && <div role="alert">{lookupError}</div>}
          {tasks.map((task) => (
            <TaskRow key={task.job_id} task={task} refresh={refresh} />
          ))}
        </aside>
      </div>
      {action && visible && (
        <Edit
          action={action}
          close={() => setAction(undefined)}
          refresh={refresh}
          track={track}
        />
      )}
    </main>
  );
}
