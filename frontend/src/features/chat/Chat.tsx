import { useState, useRef, useEffect } from "react";
import {
  Copy,
  Activity,
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  ChevronDown,
  Clock3,
  Ellipsis,
  FlaskConical,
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
import { Progress } from "./Progress";
import { Answer } from "./Answer";
import { choicesFor } from "./answers";
import { useChat } from "./useChat";
type T = api.Types;

const QUICK_TEST_GROUPS: { group: string; items: string[] }[] = [
  {
    group: "人事考勤",
    items: [
      "考勤管理作业手册表 1 的申请流程和时限是什么？",
      "两江工厂考勤管理作业手册的适用范围是什么？",
    ],
  },
  {
    group: "财务报销",
    items: [
      "费用报销工作指引表 1 中各环节的责任岗位和时限分别是怎样的？",
      "费用报销工作指引有哪些核心执行要求？",
    ],
  },
  {
    group: "多轮追问与对比",
    items: [
      "其中审核环节的责任岗位和办理时限呢？",
      "两江工厂和未标工厂的考勤手册有什么区别？",
    ],
  },
  {
    group: "拒答与边界对照",
    items: [
      "员工请病假需要提供哪些三甲医院证明材料？",
      "帮我查一下我上个月提交的差旅报销单审批到哪了？",
    ],
  },
];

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
  const [ratedTurns, setRatedTurns] = useState<
    Record<string, "helpful" | "unhelpful">
  >({});
  const [copied, setCopied] = useState("");
  const [saving, setSaving] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const quickRef = useRef<HTMLDivElement>(null);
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
      await api.submitFeedback(
        turnId,
        trimmed ? { rating, comment: trimmed } : { rating },
      );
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
    scrollRef = useRef<HTMLDivElement>(null),
    end = useRef<HTMLDivElement>(null);
  const [showScrollBottom, setShowScrollBottom] = useState(false);
  const busy = !!pending || loading;
  const title = history.find((x) => x.conversation_id === cid)?.title;
  function open(id?: string) {
    if (window.innerWidth <= 760) setSidebar(false);
    setShowScrollBottom(false);
    void chat.open(id);
  }
  function handleScroll() {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    setShowScrollBottom(distance > 220);
  }
  function scrollToBottom(smooth = true) {
    end.current?.scrollIntoView({
      block: "end",
      behavior: smooth ? "smooth" : "auto",
    });
  }
  useEffect(() => {
    scrollToBottom(turns.length > 0 && !!pending);
    if (!busy && window.innerWidth > 760) area.current?.focus();
  }, [turns, pending, loading]);
  useEffect(() => {
    if (pending && !showScrollBottom) scrollToBottom(false);
  }, [chat.drafts]);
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
  useEffect(() => {
    if (!quickOpen) return;
    function onPointerDown(e: MouseEvent) {
      if (quickRef.current && !quickRef.current.contains(e.target as Node)) {
        setQuickOpen(false);
      }
    }
    function onKeyDown(e: KeyboardEvent) {
      if (e.key === "Escape") setQuickOpen(false);
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [quickOpen]);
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
  function pickQuickPrompt(question: string) {
    setInput(question);
    setQuickOpen(false);
    requestAnimationFrame(() => {
      const el = area.current;
      if (!el) return;
      el.focus();
      el.setSelectionRange(question.length, question.length);
    });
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
          <div className="workspaceHeaderLeft">
            {!sidebar && (
              <button onClick={() => setSidebar(true)} aria-label="展开侧栏">
                <PanelLeft />
              </button>
            )}
            <div className="quickDock" ref={quickRef}>
              <button
                type="button"
                className={`quickToggle${quickOpen ? " open" : ""}`}
                aria-expanded={quickOpen}
                onClick={() => setQuickOpen((prev) => !prev)}
              >
                <FlaskConical size={14} />
                <span>测试问题</span>
                <ChevronDown size={14} className="quickChevron" />
              </button>
              {quickOpen && (
                <div
                  className="quickTests"
                  role="region"
                  aria-label="快捷测试问题"
                >
                  <div className="quickTestsHead">
                    <span>快捷测试问题（点击填入输入框）</span>
                    <button
                      type="button"
                      className="quickClose"
                      aria-label="收起快捷测试问题"
                      onClick={() => setQuickOpen(false)}
                    >
                      <X size={14} />
                    </button>
                  </div>
                  <div className="quickTestsBody">
                    {QUICK_TEST_GROUPS.map((g) => (
                      <div key={g.group} className="quickGroup">
                        <small>{g.group}</small>
                        <div className="quickItems">
                          {g.items.map((q) => (
                            <button
                              key={q}
                              type="button"
                              className="quickItem"
                              onClick={() => pickQuickPrompt(q)}
                            >
                              {q}
                            </button>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <span className="workspaceTitle">{title || "企业知识问答"}</span>
          </div>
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
            <div className="scrollWrap">
              <div className="scroll" ref={scrollRef} onScroll={handleScroll}>
                <div className="column" aria-live="polite">
                  {loading && (
                    <div className="loadingHint">
                      <span className="pulseDot" aria-hidden="true" />
                      正在读取对话…
                    </div>
                  )}
                  {turns.map((t, i) => (
                    <article key={t.turn_id}>
                      <div className="question">{t.question}</div>
                      {chat.logs[t.turn_id] && (
                        <Progress log={chat.logs[t.turn_id]} parts={t.parts} />
                      )}
                      <div className="answerStack">
                        {t.parts.map((p) => (
                          <Answer
                            part={p}
                            key={p.part_no}
                            ask={ask}
                            choices={
                              busy
                                ? []
                                : choicesFor(p, chat.activeIds, i === turns.length - 1)
                            }
                          />
                        ))}
                      </div>
                      <div className="traceBar">
                        <button
                          className="traceBtn"
                          type="button"
                          onClick={async () => {
                            try {
                              await navigator.clipboard.writeText(
                                t.parts.map((p) => p.text).join("\n\n"),
                              );
                              setCopied(t.turn_id);
                              setTimeout(
                                () =>
                                  setCopied((old) =>
                                    old === t.turn_id ? "" : old,
                                  ),
                                1800,
                              );
                            } catch {
                              chat.fail(
                                new api.ApiError(
                                  400,
                                  "复制失败，请手动选择正文",
                                ),
                              );
                            }
                          }}
                        >
                          <Copy size={13} />
                          {copied === t.turn_id ? "已复制" : "复制"}
                        </button>
                        <button
                          type="button"
                          className={`traceBtn${ratedTurns[t.turn_id] === "helpful" ? " active" : ""}`}
                          aria-label="有帮助"
                          aria-pressed={ratedTurns[t.turn_id] === "helpful"}
                          onClick={() =>
                            setFeedbackDraft({
                              turnId: t.turn_id,
                              rating: "helpful",
                            })
                          }
                        >
                          <ThumbsUp size={13} />
                          <span>
                            {ratedTurns[t.turn_id] === "helpful"
                              ? "已评有帮助"
                              : "有帮助"}
                          </span>
                        </button>
                        <button
                          type="button"
                          className={`traceBtn${ratedTurns[t.turn_id] === "unhelpful" ? " activeDown" : ""}`}
                          aria-label="无帮助"
                          aria-pressed={ratedTurns[t.turn_id] === "unhelpful"}
                          onClick={() =>
                            setFeedbackDraft({
                              turnId: t.turn_id,
                              rating: "unhelpful",
                            })
                          }
                        >
                          <ThumbsDown size={13} />
                          <span>
                            {ratedTurns[t.turn_id] === "unhelpful"
                              ? "已评无帮助"
                              : "无帮助"}
                          </span>
                        </button>
                        {canTrace && (
                          <button
                            type="button"
                            className="traceBtn"
                            onClick={() => void openTrace(t.turn_id)}
                          >
                            <Activity size={13} />
                            <span>查看检索诊断</span>
                          </button>
                        )}
                      </div>
                    </article>
                  ))}
                  {pending && (
                    <article>
                      <div className="question">{pending}</div>
                      {chat.progress && <Progress log={chat.progress} />}
                      <div className="answerStack">
                        {Array.from(
                          {
                            length:
                              chat.progress?.steps.find((s) => s.part_count)
                                ?.part_count ?? 1,
                          },
                          (_, i) => i + 1,
                        ).map((number) => (
                          <div key={number} className="answer">
                            <Mark size={30} />
                            <div className="text">
                              {chat.drafts[number] ||
                                (chat.progress?.steps.some(
                                  (s) => (s.part_count ?? 0) > 1,
                                )
                                  ? "子问 " + number + " · 处理中"
                                  : "")}
                            </div>
                          </div>
                        ))}
                      </div>
                    </article>
                  )}
                  <div ref={end} />
                </div>
              </div>
              {showScrollBottom && (
                <button
                  type="button"
                  className="scrollBottomBtn"
                  aria-label="回到底部"
                  onClick={() => scrollToBottom(true)}
                >
                  <ArrowDown size={15} />
                  <span>回到底部</span>
                </button>
              )}
            </div>
            <div className="column">{composer}</div>
          </>
        )}
        {chat.error && (
          <div className="notice" role="alert">
            {chat.error}
            {chat.retry && (
              <button
                onClick={chat.retryLast}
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
      {kbOpen && canMaintain && (
        <KnowledgePanel onClose={() => setKbOpen(false)} />
      )}
      {feedbackDraft && (
        <Dialog
          title={
            feedbackDraft.rating === "helpful" ? "评价：有帮助" : "评价：无帮助"
          }
          close={() => setFeedbackDraft(undefined)}
        >
          <form
            onSubmit={(e) => {
              e.preventDefault();
              const comment = String(
                new FormData(e.currentTarget).get("comment") ?? "",
              );
              void sendFeedback(
                feedbackDraft.turnId,
                feedbackDraft.rating,
                comment,
              );
            }}
          >
            <label htmlFor="fb-comment">补充说明（可选，最多 500 字）</label>
            <textarea
              id="fb-comment"
              name="comment"
              className="dialogTextarea"
              rows={4}
              maxLength={500}
              placeholder="例如：引用条款疑似过期、回答不够清晰…"
            />
            <div className="actions">
              <button type="button" onClick={() => setFeedbackDraft(undefined)}>
                取消
              </button>
              <button className="primary" disabled={saving}>
                {saving ? "正在提交…" : "提交评价"}
              </button>
            </div>
          </form>
        </Dialog>
      )}
      {trace && (
        <Dialog title="检索诊断" close={() => setTrace(undefined)} wide>
          <div className="traceDialogBody">
            {trace.parts.map((part) => (
              <section key={part.part_no} className="traceSection">
                <div className="traceMeta">
                  <strong>子问 #{part.part_no}</strong>
                  <span className="badge neutral">意图：{part.intent}</span>
                  <span className="badge neutral">
                    知识库：{part.kb_ids.join(", ") || "无"}
                  </span>
                  <span className="badge neutral">
                    检索耗时：{part.elapsed_ms} ms
                  </span>
                  {part.rerank_status === "ok" && (
                    <span className="badge neutral">
                      精排 {part.rerank_candidate_count} 条 ·{" "}
                      {part.rerank_elapsed_ms} ms
                    </span>
                  )}
                  {!!part.verification_elapsed_ms && (
                    <span className="badge neutral">
                      核验 {part.verification_elapsed_ms} ms · 重试{" "}
                      {part.retry_count} 次
                    </span>
                  )}
                </div>
                {part.hits.length ? (
                  <div className="traceTableWrap">
                    <table className="traceTable">
                      <thead>
                        <tr>
                          <th>证据 ID</th>
                          <th className="num">关键词</th>
                          <th className="num">向量</th>
                          <th className="num">融合</th>
                          <th className="num">精排</th>
                          <th className="num">入选</th>
                          <th className="center">引用</th>
                        </tr>
                      </thead>
                      <tbody>
                        {part.hits.map((h) => (
                          <tr key={h.evidence_id}>
                            <td className="mono">{h.evidence_id}</td>
                            <td className="num">{h.keyword_rank ?? "-"}</td>
                            <td className="num">{h.vector_rank ?? "-"}</td>
                            <td className="num">{h.fused_rank ?? "-"}</td>
                            <td className="num">{h.rerank_rank ?? "-"}</td>
                            <td className="num">{h.selected_rank ?? "-"}</td>
                            <td className="center">
                              {h.is_cited ? (
                                <span className="badge success">已引用</span>
                              ) : (
                                <span className="muted">-</span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="muted">无检索命中记录</p>
                )}
              </section>
            ))}
          </div>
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
