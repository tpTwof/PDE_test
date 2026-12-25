import { clearSubmittedDraft, restoreDraft } from "./requests.ts";
import { useEffect, useRef, useState } from "react";
import * as api from "../../api/client";
import { createTurn } from "../../api/stream";
type T = api.Types;
type Retry = { request: T["ChatRequest"]; key: string };

export function useChat() {
  const [history, setHistory] = useState<T["Conversation"][]>([]),
    [cursor, setCursor] = useState<string>();
  const [cid, setCid] = useState<string>(),
    [turns, setTurns] = useState<T["Turn"][]>([]);
  const [error, setError] = useState(""),
    [retry, setRetry] = useState<Retry>();
  const [verified, setVerified] = useState<T["AnswerPart"][]>([]);
  const [pending, setPending] = useState(""),
    [loading, setLoading] = useState(false);
  const controller = useRef<AbortController | null>(null);
  const [input, setInput] = useState("");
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
  async function open(id?: string) {
    if (loading || pending) return;
    setCid(id);
    setTurns([]);
    setInput("");
    setError("");
    setRetry(undefined);
    if (!id) return;
    setLoading(true);
    try {
      const all: T["Turn"][] = [];
      let page;
      do {
        page = await api.listTurns(id, page?.next_cursor);
        all.push(...page.items);
      } while (page.next_cursor);
      setTurns(all);
    } catch (e) {
      setCid(undefined);
      fail(e);
      void refresh();
    } finally {
      setLoading(false);
    }
  }
  async function ask(question: string, previous?: Retry) {
    question = question.trim();
    if (!question || pending || loading || controller.current) return;
    const { request, key } = previous ?? {
      request: { question, conversation_id: cid },
      key: crypto.randomUUID(),
    };
    const abort = new AbortController();
    controller.current = abort;
    setPending(question);
    setInput((draft) => clearSubmittedDraft(draft, question));
    setError("");
    setRetry(undefined);
    let start: T["TurnStartedEvent"] | undefined;
    const parts: T["AnswerPart"][] = [];
    function add(turn: T["Turn"]) {
      setCid(turn.conversation_id);
      setTurns((old) =>
        old.some((item) => item.turn_id === turn.turn_id)
          ? old
          : [...old, turn],
      );
    }
    try {
      for await (const frame of createTurn(request, key, abort.signal)) {
        switch (frame.event) {
          case "start":
            start = frame.data;
            break;
          case "part":
            parts.push(frame.data);
            setVerified([...parts]);
            break;
          case "done":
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
      if (start) {
        try {
          add(await api.getTurn(start.turn_id));
          return;
        } catch {
          /* 未提交的轮次没有可恢复结果。 */
        }
      }
      if (abort.signal.aborted) {
        setInput((draft) => restoreDraft(draft, question));
        setError("已停止回答");
      } else {
        fail(e);
        if (!(e instanceof api.ApiError) || e.status >= 500)
          setRetry({ request, key });
        else setInput((draft) => restoreDraft(draft, question));
      }
    } finally {
      controller.current = null;
      setPending("");
      setVerified([]);
      void refresh();
    }
  }
  return {
    verified,
    history,
    cursor,
    refresh,
    cid,
    turns,
    open,
    ask,
    error,
    fail,
    retry,
    input,
    setInput,
    pending,
    loading,
    stop: () => controller.current?.abort(),
  };
}
