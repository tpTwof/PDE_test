import { useState } from "react";
import {
  MessageSquare,
  SquarePen,
  Search,
  Pencil,
  Trash2,
  History as Clock,
} from "lucide-react";
import { Modal } from "../../components/Modal";
import { message } from "../../api/client";
import type { useChat } from "./useChat";
import type { Summary } from "../../api/chat";

type Props = Pick<
  ReturnType<typeof useChat>,
  "history" | "active" | "change" | "busy"
> & { select: (id?: string) => void };

export default function History({
  history,
  active,
  change,
  busy,
  select,
}: Props) {
  const [query, filter] = useState("");
  const [action, setAction] = useState<{ item: Summary; remove: boolean }>();
  const [title, setTitle] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const matches = history.filter((item) =>
    item.title.toLowerCase().includes(query.trim().toLowerCase()),
  );
  function edit(item: Summary, remove: boolean) {
    setTitle(item.title);
    setAction({ item, remove });
    setError("");
  }
  return (
    <div className="history">
      <button
        className="primary"
        disabled={busy}
        onClick={() => {
          filter("");
          select();
        }}
      >
        <SquarePen />
        新对话
      </button>
      <label className="input">
        <Search />
        <input
          type="search"
          aria-label="搜索对话"
          placeholder="搜索对话"
          value={query}
          onChange={(e) => filter(e.target.value)}
        />
      </label>
      <h3>
        最近对话 <span>{matches.length}</span>
      </h3>
      <div className="threads">
        {!matches.length && (
          <div className="blank">
            <Clock />
            {history.length ? "没有匹配的对话" : "提问后，对话会显示在这里"}
          </div>
        )}
        {matches.map((item) => (
          <div key={item.id} className={item.id === active ? "current" : ""}>
            <button
              disabled={busy}
              title={item.title}
              aria-current={item.id === active}
              onClick={() => select(item.id)}
            >
              <MessageSquare />
              <span>{item.title}</span>
            </button>
            <button
              disabled={busy}
              aria-label="重命名"
              title="重命名"
              onClick={() => edit(item, false)}
            >
              <Pencil />
            </button>
            <button
              disabled={busy}
              aria-label="删除对话"
              title="删除对话"
              onClick={() => edit(item, true)}
            >
              <Trash2 />
            </button>
          </div>
        ))}
      </div>
      <small>对话仅在本次登录期间保留</small>
      {action && (
        <Modal
          title={action.remove ? "删除对话" : "重命名对话"}
          close={() => {
            if (!saving) setAction(undefined);
          }}
        >
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              setSaving(true);
              try {
                await change(
                  action.item.id,
                  action.remove ? undefined : title.trim(),
                );
                setAction(undefined);
                filter("");
              } catch (e) {
                setError(message(e));
              } finally {
                setSaving(false);
              }
            }}
          >
            {action.remove ? (
              <p>
                确定删除「{action.item.title}」及其中的 {action.item.count}{" "}
                轮问答吗？删除后无法恢复。
              </p>
            ) : (
              <input
                aria-label="对话名称"
                maxLength={80}
                required
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            )}
            {error && <div role="alert">{error}</div>}
            <div className="buttons">
              <button
                type="button"
                disabled={saving}
                onClick={() => setAction(undefined)}
              >
                取消
              </button>
              <button
                className={action.remove ? "danger" : "primary"}
                disabled={saving || (!action.remove && !title.trim())}
              >
                {action.remove ? "确认删除" : "保存"}
              </button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}
