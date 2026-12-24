import { useEffect, useRef, useState } from "react";
import {
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  ChartNoAxesColumn,
  ChevronRight,
  Clock3,
  CornerDownLeft,
  Files,
  PanelLeft,
  ReceiptText,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { useChat } from "./useChat";
import History from "./History";
import { Mark, Modal } from "./ui";
import { Evidence, Mode, type Lookup } from "./Evidence";
import { departments, statuses, type Part } from "./types";

const samples = [
  [Clock3, "按两江工厂版考勤作业手册，申请由谁负责、多久完成？"],
  [ReceiptText, "我替公司垫了钱，第一步交给谁办，几天能办完？"],
  [Files, "两江版考勤手册和报销工作指引的申请时限各是多少？"],
  [Clock3, "考勤作业手册里的申请要多久？"],
  [ReceiptText, "费用报销台账首表的申请岗位是什么？"],
  [ShieldCheck, "我上个月那笔报销到账了吗？"],
] as const;

function Answer({
  part: p,
  open,
}: {
  part: Part;
  open: (lookup: Lookup) => void;
}) {
  return (
    <section className="answer">
      {p.status !== "answered" && <small>{statuses[p.status]}</small>}
      <div className="reply">{p.text}</div>
      {p.sources.map((s) => (
        <button
          className="source"
          key={s.source_id}
          onClick={() => open({ type: "source", id: s.source_id })}
        >
          <BookOpen />
          <span>
            <strong>{s.title}</strong>
            <small>
              {departments[s.department]} · {s.document_no} · {s.version}
              <br />
              {s.chapter} · {s.location}
            </small>
          </span>
          <span className="read">查看原文</span>
          <ChevronRight />
        </button>
      ))}
      <Mode item={p} />
    </section>
  );
}

export default function Chat({
  visible,
  trace,
}: {
  visible: boolean;
  trace: boolean;
}) {
  const chat = useChat();
  const { turns, send, busy, reset, history, active, change, load, notice } =
    chat;
  const [drawer, showDrawer] = useState(false);
  const [collapsed, collapse] = useState(false);
  async function select(id?: string) {
    follow.current = true;
    if (id) {
      if (!(await load(id))) {
        showDrawer(false);
        return;
      }
    } else reset();
    setDraft("");
    showDrawer(false);
    input.current?.focus();
  }
  const sidebar = <History {...{ history, active, change, busy, select }} />;
  const [draft, setDraft] = useState("");
  const [page, setPage] = useState(0);
  const [lookup, setLookup] = useState<Lookup>();
  const input = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const empty = !turns.length;
  const latest = turns.at(-1);
  const clarify = latest?.parts?.at(-1)?.status === "clarify";
  const attendance =
    latest?.parts?.length === 1 &&
    latest.parts.some((p) =>
      p.sources.some(
        (s) => s.title.includes("考勤") && s.title.includes("手册"),
      ),
    );
  useEffect(() => {
    const box = log.current;
    if (visible && box && follow.current) box.scrollTop = box.scrollHeight;
  }, [turns, visible]);
  useEffect(() => {
    const el = input.current!;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, 160) + "px";
  }, [draft, visible]);
  function submit(q: string) {
    if (busy || !q.trim()) return;
    follow.current = true;
    setDraft("");
    void send(q);
  }
  return (
    <div className="desk" hidden={!visible}>
      {!collapsed && <div className="rail">{sidebar}</div>}
      {drawer && visible && (
        <Modal title="会话列表" close={() => showDrawer(false)}>
          {sidebar}
        </Modal>
      )}
      <main className={"chat " + (empty ? "empty" : "")}>
        <div className="chat-actions">
          <button
            className="icon"
            aria-label="切换会话列表"
            title="切换会话列表"
            onClick={() =>
              window.matchMedia("(max-width: 800px)").matches
                ? showDrawer(true)
                : collapse(!collapsed)
            }
          >
            <PanelLeft />
          </button>
          <strong>
            {history.find((item) => item.id === active)?.title ?? "新对话"}
          </strong>
        </div>
        {notice && (
          <div role="alert">
            {notice}
            <button disabled={busy} onClick={() => void load()}>
              刷新列表
            </button>
          </div>
        )}
        {empty ? (
          <div className="column welcome">
            <svg
              className="vehicle"
              viewBox="0 0 300 90"
              fill="none"
              stroke="currentColor"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path
                strokeWidth="2.6"
                d="M10 60L17 43L63 36Q101 13 145 14Q182 13 226 41Q270 45 283 58L289 73H263M211 74H92M40 73L12 70L10 60H25M93 39L206 41L181 28M147 21L154 40M244 50L277 57M99 66L196 60"
              />
              <path d="M18 50H37L30 55H12M160 48H170M111 48H121M9 85H291" />
              {[66, 237].map((cx) => (
                <g key={cx}>
                  <circle cx={cx} cy="65" r="19" strokeWidth="3" />
                  <circle cx={cx} cy="65" r="10" />
                </g>
              ))}
            </svg>
            <h1>今天想了解哪项制度？</h1>
            <p>查询考勤、费用报销，或输入文件编号查找原文。</p>
          </div>
        ) : (
          <div
            className="log"
            ref={log}
            onScroll={(e) => {
              const box = e.currentTarget;
              follow.current =
                box.scrollHeight - box.scrollTop - box.clientHeight < 80;
            }}
          >
            <div className="column">
              {turns.map((t, i) => (
                <article key={i}>
                  <div className="question">{t.question}</div>
                  <div className="assistant">
                    <Mark />
                    知识助手{" "}
                    {t.latency !== undefined && (
                      <small>首字 {t.latency} ms</small>
                    )}
                  </div>
                  {t.error ? (
                    <div role="alert">{t.error}</div>
                  ) : t.parts ? (
                    t.parts.map((p) => (
                      <Answer part={p} key={p.part} open={setLookup} />
                    ))
                  ) : t.draft.length ? (
                    t.draft.map((s, j) => (
                      <div key={j} className="reply">
                        {s}
                      </div>
                    ))
                  ) : (
                    <span className="pending">正在检索授权资料…</span>
                  )}
                  {trace && t.parts && t.id && (
                    <button
                      className="trace"
                      onClick={() => setLookup({ type: "trace", id: t.id! })}
                    >
                      <ChartNoAxesColumn />
                      查看检索排名
                    </button>
                  )}
                </article>
              ))}
            </div>
          </div>
        )}
        <div className="column compose-area">
          {!busy && (clarify || attendance) && (
            <div className="follow">
              {["两江工厂版", "未标工厂的版本"].map((q) => (
                <button key={q} onClick={() => submit(q)}>
                  {q}
                </button>
              ))}
            </div>
          )}
          <form
            className="composer"
            onSubmit={(e) => {
              e.preventDefault();
              submit(draft);
            }}
          >
            <textarea
              ref={input}
              aria-label="输入问题"
              rows={1}
              placeholder={
                empty ? "提问考勤、费用报销等制度问题…" : "继续提问…"
              }
              maxLength={2000}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (
                  e.key === "Enter" &&
                  !e.shiftKey &&
                  !e.nativeEvent.isComposing &&
                  e.keyCode !== 229
                ) {
                  e.preventDefault();
                  submit(draft);
                }
              }}
            />
            <div>
              <small>{draft.length} / 2000</small>
              <span />
              <small className="hint">
                <CornerDownLeft /> 发送 · Shift + Enter 换行
              </small>
              <button
                aria-label="发送"
                className="primary"
                disabled={!draft.trim() || busy}
              >
                <ArrowUp />
              </button>
            </div>
          </form>
          {empty && (
            <section className="samples">
              <div>
                <strong>试试这样问</strong>
                <button onClick={() => setPage(1 - page)}>
                  <RefreshCw />
                  换一组
                </button>
              </div>
              {samples.slice(page * 3, page * 3 + 3).map(([Icon, q]) => (
                <button key={q} onClick={() => submit(q)}>
                  <Icon />
                  <span>{q}</span>
                  <ArrowUpRight />
                </button>
              ))}
            </section>
          )}
        </div>
        <footer>
          <ShieldCheck />
          回答仅基于你有权查看的资料，请以原文为准。
        </footer>
        {lookup && visible && (
          <Evidence lookup={lookup} close={() => setLookup(undefined)} />
        )}
      </main>
    </div>
  );
}
