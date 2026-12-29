import { clearSubmittedDraft, restoreDraft } from "./requests.ts";
import { turnTiming } from "./timing.ts";
import { useLayoutEffect, useEffect, useRef, useState } from "react";
import * as api from "../../api/client";
import { createTurn } from "../../api/stream";
import type { ProgressLog } from "./Progress";
type T = api.Types;
type Retry = { request: T["ChatRequest"]; key: string };

export function useChat() {
  const [history, setHistory] = useState<T["Conversation"][]>([]),
    [cursor, setCursor] = useState<string>();
  const [cid, setCid] = useState<string>(),
    [turns, setTurns] = useState<T["Turn"][]>([]);
  const [activeIds, setActiveIds] = useState<string[]>();
  const [error, setError] = useState(""),
    [retry, setRetry] = useState<Retry>();
  const [drafts, setDrafts] = useState<Record<number, string>>({});
  const [progress, setProgress] = useState<ProgressLog>();
  const [logs, setLogs] = useState<Record<string, ProgressLog>>({});
  const [pending, setPending] = useState(""),
    [loading, setLoading] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const [input, setInput] = useState("");
  const timing = useRef<ReturnType<typeof turnTiming> | undefined>(undefined);
  const finishTiming = useRef<(() => void) | undefined>(undefined);
  useLayoutEffect(() => {
    if (!pending && finishTiming.current) {
      requestAnimationFrame(finishTiming.current);
      finishTiming.current = undefined;
    }
    const clock = timing.current;
    if (!pending || !clock) return;
    const count = progress?.steps.find((s) => s.part_count)?.part_count ?? 1;
    const id = requestAnimationFrame(() => {
      if (!document.hidden) clock.paint(drafts, count);
    });
    return () => cancelAnimationFrame(id);
  }, [pending, drafts, progress]);
  function fail(e: unknown) {
    setError(e instanceof api.ApiError ? e.message : "连接中断，请稍后重试");
  }
  async function refresh(next?: string) {
    try {
      const page = await api.listConversations(next);
      setHistory((old) => (next ? [...old, ...page.items] : page.items));
      setCursor(page.next_cursor);
    } catch (e) {
      fail(e);
    }
  }
  useEffect(() => {
    void refresh();
    return () => controller.current?.abort();
  }, []);
  async function readHistory(id: string) {
    const all: T["Turn"][] = [];
    let page;
    do {
      page = await api.listTurns(id, page?.next_cursor);
      all.push(...page.items);
    } while (page.next_cursor);
    setTurns(all);
    setActiveIds(page.active_clarification_ids);
  }
  async function open(id?: string) {
    if (loading || pending) return;
    setCid(id);
    setTurns([]);
    setActiveIds(undefined);
    setLogs({});
    setInput("");
    setError("");
    setRetry(undefined);
    if (!id) return;
    setLoading(true);
    try {
      await readHistory(id);
    } catch (e) {
      setCid(undefined);
      fail(e);
      void refresh();
    } finally {
      setLoading(false);
    }
  }
  async function ask(
    question: string,
    selection?: T["ChatRequest"]["selection"],
    previous?: Retry,
  ) {
    question = question.trim();
    if (!question || pending || loading || controller.current) return;
    const { request, key } = previous ?? {
      request: { question, conversation_id: cid, selection },
      key: crypto.randomUUID(),
    };
    const abort = new AbortController();
    controller.current = abort;
    let log: ProgressLog = { started: performance.now(), steps: [] };
    const clock = (timing.current =
      new URLSearchParams(location.search).get("timing") === "1"
        ? turnTiming(log.started)
        : undefined);
    let completed: T["Turn"] | undefined;
    setProgress(log);
    setPending(question);
    setInput((draft) => clearSubmittedDraft(draft, question));
    setError("");
    setRetry(undefined);
    let start: T["TurnStartedEvent"] | undefined;
    const parts: T["AnswerPart"][] = [];
    function add(turn: T["Turn"]) {
      completed = turn;
      if (log.steps.length) {
        const finished = { ...log, elapsed: performance.now() - log.started };
        setLogs((old) => ({ ...old, [turn.turn_id]: finished }));
      }
      setCid(turn.conversation_id);
      setTurns((old) =>
        old.some((item) => item.turn_id === turn.turn_id)
          ? old
          : [...old, turn],
      );
    }
    let receivedDone = false;
    try {
      for await (const frame of createTurn(request, key, abort.signal, clock)) {
        switch (frame.event) {
          case "start":
            start = frame.data;
            break;
          case "status": {
            const step = frame.data;
            log = { ...log, steps: [...log.steps, step] };
            setProgress(log);
            if (step.reset && step.part_no)
              setDrafts((old) => ({ ...old, [step.part_no!]: "" }));
            break;
          }
          case "delta": {
            const { part_no, delta } = frame.data;
            setDrafts((old) => ({
              ...old,
              [part_no]: (old[part_no] ?? "") + delta,
            }));
            break;
          }
          case "part":
            parts.push(frame.data);
            setDrafts((old) => ({
              ...old,
              [frame.data.part_no]: frame.data.text,
            }));
            break;
          case "done":
            receivedDone = true;
            setActiveIds(frame.data.active_clarification_ids);
            add({
              question,
              conversation_id: start!.conversation_id,
              turn_id: frame.data.turn_id,
              created_at: new Date().toISOString(),
              parts,
            });
            break;
          case "error":
            throw new api.ApiError(
              frame.data.is_retryable ? 503 : 400,
              frame.data.message,
            );
        }
      }
    } catch (e) {
      setDrafts({});
      if (start) {
        setProgress({
          ...log,
          steps: [
            ...log.steps,
            {
              label: "正在确认提交结果",
              stage: "committing",
              state: "running",
              attempt: 1,
              reset: false,
            },
          ],
        });
        for (const delay of [0, 150, 350, 750, 1500]) {
          if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
          try {
            const recovered = await api.getTurn(start.turn_id);
            add(recovered);
            // A recovered turn alone cannot attest to other pending subquestions.
            setActiveIds([]);
            try {
              const page = await api.listTurns(recovered.conversation_id);
              setActiveIds(page.active_clarification_ids);
            } catch (refreshError) {
              if (
                refreshError instanceof api.ApiError &&
                [401, 403, 404].includes(refreshError.status)
              ) {
                setTurns([]);
                setCid(undefined);
              }
              fail(refreshError);
            }
            return;
          } catch (recovery) {
            if (recovery instanceof api.ApiError) {
              if (recovery.status === 404) break;
              if (recovery.status === 401 || recovery.status === 403) {
                fail(recovery);
                return;
              }
              if (recovery.status === 409 && delay < 1500) continue;
            }
            setError("提交结果待确认，请刷新会话或使用原请求重试");
            setRetry({ request, key });
            return;
          }
        }
      }
      if (
        request.selection &&
        cid &&
        e instanceof api.ApiError &&
        [403, 404, 409].includes(e.status)
      ) {
        setActiveIds([]);
        fail(e);
        try {
          await readHistory(cid);
          if (e.status === 409)
            setError("选择已失效或会话有更新，请重新选择或补充完整问题。");
        } catch (refreshError) {
          setTurns([]);
          setCid(undefined);
          fail(refreshError);
        }
      } else if (abort.signal.aborted) {
        if (!request.selection)
          setInput((draft) => restoreDraft(draft, question));
        setError("已停止回答");
      } else {
        fail(e);
        if (!(e instanceof api.ApiError) || e.status >= 500)
          setRetry({ request, key });
        else if (!request.selection)
          setInput((draft) => restoreDraft(draft, question));
      }
    } finally {
      if (clock) {
        timing.current = undefined;
        const outcome = completed
          ? receivedDone
            ? "done"
            : "recovered"
          : abort.signal.aborted
            ? "cancelled"
            : "failed";
        finishTiming.current = () => {
          const detail = clock.finish(
            outcome,
            document.hidden ? [] : (completed?.parts ?? []),
          );
          window.dispatchEvent(new CustomEvent("turn-timing", { detail }));
        };
      }
      controller.current = null;
      setPending("");
      setProgress(undefined);
      setDrafts({});
      void refresh();
    }
  }
  return {
    progress,
    logs,
    drafts,
    history,
    cursor,
    refresh,
    cid,
    turns,
    activeIds,
    open,
    ask,
    error,
    fail,
    retry,
    retryLast: () =>
      retry && ask(retry.request.question, retry.request.selection, retry),
    input,
    setInput,
    pending,
    loading,
    stop: () => controller.current?.abort(),
  };
}
