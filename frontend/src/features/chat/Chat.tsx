import { useState, useRef, useEffect } from "react";
import {
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  Clock3,
  Ellipsis,
  FolderKanban,
  LogOut,
  MessageSquare,
  PanelLeft,
  Shield,
  Square,
  SquarePen,
  ThumbsDown,
  ThumbsUp,
  Wallet,
  Pencil,
  Trash2,
  X,
} from "lucide-react";
import * as api from "../../api/client";
import { Mark, Brand } from "../../components/Mark";
import { Dialog } from "../../components/Dialog";
import AdminPanel, { formatRoles } from "../auth/AdminPanel";
import KnowledgePanel from "../knowledge/KnowledgePanel";
import { Answer } from "./Answer";
import { useChat } from "./useChat";
type T = api.Types;

export default function Chat({
  user,
  onLogout,
  onRefreshUser,
}: {
  user: T["UserResponse"];
  onLogout: () => void;
  onRefreshUser: () => void;
}) {
  const chat = useChat();
  const { pending, loading, cid, history, turns, ask, input, setInput } = chat;
  const [sidebar, setSidebar] = useState(() => window.innerWidth > 760);
  const [edit, setEdit] = useState<T["Conversation"]>(),
    [remove, setRemove] = useState(false);
  const [adminOpen, setAdminOpen] = useState(false);
  const [kbOpen, setKbOpen] = useState(false);
  const [trace, setTrace] = useState<T["RetrievalTraceResponse"]>();
  const [traceError, setTraceError] = useState("");
  const [feedbackDraft, setFeedbackDraft] = useState<{
    turnId: string;
    rating: T["SubmitFeedbackRequest"]["rating"];
  }>();
  const [ratedTurns, setRatedTurns] = useState<Record<string, "helpful" | "unhelpful">>({});
  const [saving, setSaving] = useState(false);
  const canManageUsers = user.permissions.includes("manage_users");
  const canMaintain = user.permissions.includes("maintain");
  const canTrace = user.permissions.includes("trace");

  async function sendFeedback(
    turnId: string,
    rating: T["SubmitFeedbackRequest"]["rating"],
    comment?: string,
  ) {
    setSaving(true);
    try {
      const trimmed = comment?.trim();
      await api.submitFeedback(turnId, trimmed ? { rating, comment: trimmed } : { rating });
      setRatedTurns((prev) => ({ ...prev, [turnId]: rating }));
      setFeedbackDraft(undefined);
    } catch (e) {
      chat.fail(e);
    } finally {
      setSaving(false);
    }
  }
  async function openTrace(turnId: string) {
    setTraceError("");
    try {
      setTrace(await api.getTrace(turnId));
    } catch (e) {
      setTraceError(e instanceof api.ApiError ? e.message : "无法读取检索诊断");
    }
  }
  const roleSummary = [
    user.department_name,
    formatRoles(
      user.roles,
      user.department_id && user.department_name
        ? { [user.department_id]: user.department_name }
        : undefined,
    ),
  ]
    .filter(Boolean)
    .join(" · ");
  const area = useRef<HTMLTextAreaElement>(null),
    end = useRef<HTMLDivElement>(null);
  const busy = !!pending || loading;
  const title = history.find((x) => x.conversation_id === cid)?.title;
  function open(id?: string) {
    if (window.innerWidth <= 760) setSidebar(false);
    void chat.open(id);
  }
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
    if (!busy && window.innerWidth > 760) area.current?.focus();
  }, [turns, pending, loading, chat.verified]);
  useEffect(() => {
    const el = area.current!;
    el.style.height = "auto";
    el.style.height = el.scrollHeight + "px";
  }, [input]);
  useEffect(() => {
    const media = matchMedia("(max-width:760px)");
    const resize = () => setSidebar(!media.matches);
    media.addEventListener("change", resize);
    return () => media.removeEventListener("change", resize);
  }, []);
  async function modify(name: string) {
    if (!edit || saving) return;
    setSaving(true);
    try {
      if (remove) {
        await api.deleteConversation(edit.conversation_id);
        if (cid === edit.conversation_id) open();
      } else await api.renameConversation(edit.conversation_id, name.trim());
      await chat.refresh();
    } catch (e) {
      chat.fail(e);
    } finally {
      setEdit(undefined);
      setSaving(false);
    }
  }
  const composer = (
    <div className="composer">
      <textarea
        rows={1}
        ref={area}
        maxLength={2000}
        value={input}
        placeholder={
          turns.length ? "继续追问…" : "输入问题，或提供文件编号、表号…"
        }
        aria-label="输入问题"
        onChange={(e) => setInput(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void ask(input);
          }
        }}
      />
      <div>
        <small>
          <BookOpen />
          企业知识库
        </small>
        {pending ? (
          <button className="send" onClick={chat.stop} aria-label="停止回答">
            <Square size={15} fill="currentColor" />
          </button>
        ) : (
          <button
            className="send"
            disabled={loading || !input.trim()}
            onClick={() => ask(input)}
            aria-label="发送"
          >
            <ArrowUp />
          </button>
        )}
      </div>
    </div>
  );
  const empty = !turns.length && !busy;
  return (
    <main className="app">
      {sidebar && (
        <>
          <button
            className="mask"
            aria-label="收起历史"
            onClick={() => setSidebar(false)}
          />
          <aside>
            <header>
              <Brand />
              <button onClick={() => setSidebar(false)} aria-label="收起侧栏">
                <PanelLeft />
              </button>
            </header>
            <button className="new" disabled={busy} onClick={() => open()}>
              <SquarePen />
              新对话
            </button>
            <small>最近对话</small>
            <nav>
              {history.map((c) => (
                <div
                  key={c.conversation_id}
                  className={cid === c.conversation_id ? "current" : ""}
                >
                  <button
                    disabled={busy}
                    onClick={() => open(c.conversation_id)}
                  >
                    <MessageSquare size={16} />
                    <span>{c.title}</span>
                  </button>
                  <button
                    aria-label="管理对话"
                    disabled={busy}
                    onClick={() => {
                      setEdit(c);
                      setRemove(false);
                    }}
                  >
                    <Ellipsis size={17} />
                  </button>
                </div>
              ))}
              {!history.length && <p>发送问题后，对话会保存在这里。</p>}
              {chat.cursor && (
                <button onClick={() => chat.refresh(chat.cursor)}>
                  加载更多
                </button>
              )}
            </nav>
            <footer>
              <b>{user.display_name.slice(0, 1)}</b>
              <div className="userMeta">
                <span>{user.display_name}</span>
                <small title={roleSummary}>{roleSummary}</small>
              </div>
              <div className="footerActions">
                {canMaintain && (
                  <button
                    aria-label="知识治理与反馈"
                    title="知识治理与反馈"
                    disabled={busy}
                    onClick={() => setKbOpen(true)}
                  >
                    <FolderKanban size={17} />
                  </button>
                )}
                {canManageUsers && (
                  <button
                    aria-label="成员管理"
                    title="成员管理"
                    disabled={busy}
                    onClick={() => setAdminOpen(true)}
                  >
                    <Shield size={17} />
                  </button>
                )}
                <button
                  aria-label="退出登录"
                  title="退出登录"
                  disabled={busy}
                  onClick={() => api.logout().then(onLogout).catch(chat.fail)}
                >
                  <LogOut size={17} />
                </button>
              </div>
            </footer>
          </aside>
        </>
      )}
      <section className="workspace">
        <header>
          {!sidebar && (
            <button onClick={() => setSidebar(true)} aria-label="展开侧栏">
              <PanelLeft />
            </button>
          )}
          <span>{title || "企业知识问答"}</span>
          <button
            aria-label="新对话"
            title="新对话"
            disabled={busy}
            onClick={() => open()}
          >
            <SquarePen />
          </button>
        </header>
        {empty ? (
          <div className="welcome column">
            <div className="greeting">
              <Mark size={48} />
              <h1>今天想了解什么？</h1>
            </div>
            {composer}
            <div className="suggest">
              <button onClick={() => ask("考勤手册表 1 的申请时限是多久？")}>
                <Clock3 />
                考勤手册表 1 的申请时限是多久？
                <ArrowUpRight />
              </button>
              <button onClick={() => ask("报销指引表 1 的申请由谁负责？")}>
                <Wallet />
                报销指引表 1 的申请由谁负责？
                <ArrowUpRight />
              </button>
            </div>
          </div>
        ) : (
          <>
            <div className="scroll">
              <div className="column" aria-live="polite">
                {loading && <small>正在读取对话…</small>}
                {turns.map((t, i) => (
                  <article key={t.turn_id}>
                    <div className="question">{t.question}</div>
                    {t.parts.map((p) => (
                      <Answer
                        part={p}
                        key={p.part_no}
                        ask={ask}
                        active={i === turns.length - 1 && !busy}
                      />
                    ))}
                    <div className="traceBar" style={{ display: "flex", gap: 8, alignItems: "center" }}>
                      <button
                        type="button"
                        className="traceBtn"
                        aria-label="有帮助"
                        onClick={() => setFeedbackDraft({ turnId: t.turn_id, rating: "helpful" })}
                      >
                        <ThumbsUp size={13} style={{ verticalAlign: "middle", marginRight: 4 }} />
                        {ratedTurns[t.turn_id] === "helpful" ? "已评有帮助" : "有帮助"}
                      </button>
                      <button
                        type="button"
                        className="traceBtn"
                        aria-label="无帮助"
                        onClick={() => setFeedbackDraft({ turnId: t.turn_id, rating: "unhelpful" })}
                      >
                        <ThumbsDown size={13} style={{ verticalAlign: "middle", marginRight: 4 }} />
                        {ratedTurns[t.turn_id] === "unhelpful" ? "已评无帮助" : "无帮助"}
                      </button>
                      {canTrace && (
                        <button
                          type="button"
                          className="traceBtn"
                          onClick={() => void openTrace(t.turn_id)}
                        >
                          查看检索诊断
                        </button>
                      )}
                    </div>
                  </article>
                ))}
                {pending && (
                  <article>
                    <div className="question">{pending}</div>
                    {chat.verified.length ? (
                      chat.verified.map((p) => (
                        <Answer
                          part={p}
                          key={p.part_no}
                          active={false}
                          ask={ask}
                        />
                      ))
                    ) : (
                      <div className="answer waiting">
                        <Mark size={30} />
                        正在核对资料…
                      </div>
                    )}
                  </article>
                )}
                <div ref={end} />
              </div>
            </div>
            <div className="column">{composer}</div>
          </>
        )}
        {chat.error && (
          <div className="notice" role="alert">
            {chat.error}
            {chat.retry && (
              <button
                onClick={() => ask(chat.retry!.request.question, chat.retry)}
              >
                重试
              </button>
            )}
          </div>
        )}
        <small className="hint">回答仅供参考，请以引用原文为准</small>
      </section>
      {edit && (
        <Dialog
          title={remove ? "删除对话？" : "管理对话"}
          close={() => setEdit(undefined)}
        >
          {remove ? (
            <>
              <p>删除后无法恢复这段对话和引用。</p>
              <div className="actions">
                <button onClick={() => setRemove(false)}>
                  <X />
                  取消
                </button>
                <button
                  className="danger"
                  disabled={saving}
                  onClick={() => modify("")}
                >
                  确认删除
                </button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void modify(String(new FormData(e.currentTarget).get("name")));
              }}
            >
              <label htmlFor="rename">对话名称</label>
              <input
                id="rename"
                name="name"
                required
                maxLength={80}
                pattern=".*\S.*"
                defaultValue={edit.title}
              />
              <div className="actions">
                <button
                  type="button"
                  className="danger"
                  onClick={() => setRemove(true)}
                >
                  <Trash2 />
                  删除
                </button>
                <button className="primary" disabled={saving}>
                  <Pencil />
                  保存
                </button>
              </div>
            </form>
          )}
        </Dialog>
      )}
      {adminOpen && canManageUsers && (
        <AdminPanel
          currentUserId={user.user_id}
          onClose={() => setAdminOpen(false)}
          onSelfUpdated={onRefreshUser}
        />
      )}
      {kbOpen && canMaintain && <KnowledgePanel onClose={() => setKbOpen(false)} />}
      {feedbackDraft && (
        <Dialog
          title={feedbackDraft.rating === "helpful" ? "评价：有帮助" : "评价：无帮助"}
          close={() => setFeedbackDraft(undefined)}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const comment = String(new FormData(e.currentTarget).get("comment") ?? "");
              void sendFeedback(feedbackDraft.turnId, feedbackDraft.rating, comment);
            }}
          >
            <label htmlFor="fb-comment">补充说明（可选，最多 500 字）</label>
            <textarea
              id="fb-comment"
              name="comment"
              rows={3}
              maxLength={500}
              placeholder="例如：引用条款疑似过期、回答不够清晰…"
              style={{ width: "100%", marginTop: 6 }}
            />
            <div className="actions" style={{ marginTop: 10 }}>
              <button type="button" onClick={() => setFeedbackDraft(undefined)}>
                取消
              </button>
              <button className="primary" disabled={saving}>
                提交评价
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {trace && (
        <Dialog title="检索诊断" close={() => setTrace(undefined)}>
          {trace.parts.map((part) => (
            <div key={part.part_no} style={{ marginBottom: 16 }}>
              <p>
                <strong>子问 #{part.part_no}</strong> · 意图：{part.intent} · 库：
                {part.kb_ids.join(", ") || "无"} · 耗时：{part.elapsed_ms} ms
              </p>
              {part.hits.length ? (
                <table style={{ width: "100%", fontSize: 12, borderCollapse: "collapse" }}>
                  <thead>
                    <tr>
                      <th align="left">证据 ID</th>
                      <th align="right">关键词</th>
                      <th align="right">向量</th>
                      <th align="right">融合</th>
                      <th align="center">引用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {part.hits.map((h) => (
                      <tr key={h.evidence_id}>
                        <td>{h.evidence_id}</td>
                        <td align="right">{h.keyword_rank ?? "-"}</td>
                        <td align="right">{h.vector_rank ?? "-"}</td>
                        <td align="right">{h.fused_rank ?? "-"}</td>
                        <td align="center">{h.is_cited ? "✓" : ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <small>无检索命中记录</small>
              )}
            </div>
          ))}
        </Dialog>
      )}
      {traceError && (
        <Dialog title="无法读取检索诊断" close={() => setTraceError("")}>
          <p>{traceError}</p>
        </Dialog>
      )}
    </main>
  );
}
