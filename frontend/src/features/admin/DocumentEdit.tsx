import { useState, type FormEvent } from "react";
import { departments, roles } from "../../constants";
import type { Doc, Dept, Role } from "../../types";
import { message } from "../../api/client";
import { upload, rebuild, withdraw, setPolicy } from "../../api/admin";
import { Modal } from "../../components/Modal";
import type { Task } from "./TaskRow";
export type Action =
  | { type: "policy" | "withdraw"; doc: Doc }
  | { type: "upload" }
  | { type: "rebuild"; department: Dept };
const titles = {
  policy: "访问策略",
  withdraw: "撤回文档",
  upload: "上传文档",
  rebuild: "重建索引",
};
export const choices = Object.entries(departments).map(([v, label]) => (
  <option key={v} value={v}>
    {label}
  </option>
));
export function DocumentEdit({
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
        const job = await upload(data);
        track({ ...job, label: "导入 " + data.get("document_no") });
      } else if (action.type === "rebuild") {
        const department = action.department;
        const job = await rebuild(department);
        track({ ...job, label: "重建" + departments[department] + "索引" });
      } else {
        const id = action.doc.document_id;
        if (action.type === "withdraw") await withdraw(id);
        else
          await setPolicy(id, {
            roles: data.getAll("roles") as Role[],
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
