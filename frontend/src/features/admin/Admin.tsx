import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { FileUp, RefreshCw, Search, Settings2, Undo2 } from "lucide-react";
import { message } from "../../api/client";
import { listDocuments, getJob } from "../../api/admin";
import { departments, states, roles } from "../../constants";
import type { Doc, Dept } from "../../types";
import { TaskRow, type Task } from "./TaskRow";
import { DocumentEdit, choices, type Action } from "./DocumentEdit";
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
      const data = await listDocuments(ctrl.signal);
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
      const job = await getJob(query.trim());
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
        <DocumentEdit
          action={action}
          close={() => setAction(undefined)}
          refresh={refresh}
          track={track}
        />
      )}
    </main>
  );
}
