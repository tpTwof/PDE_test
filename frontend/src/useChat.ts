import { useEffect, useRef, useState } from "react";
import { ask, ApiError, message } from "./api";
import type { Part } from "./types";

export type Turn = {
  question: string;
  id?: string;
  latency?: number;
  draft: string[];
  parts?: Part[];
  error?: string;
};

export function useChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const conversation = useRef<string>(undefined);
  const pending = useRef<AbortController>(undefined);
  useEffect(
    () => () => {
      pending.current?.abort();
      pending.current = undefined;
    },
    [],
  );
  function reset() {
    pending.current?.abort();
    pending.current = undefined;
    conversation.current = undefined;
    setBusy(false);
    setTurns([]);
  }
  async function send(text: string) {
    const question = text.trim();
    if (!question || question.length > 2000 || pending.current) return;
    const start = performance.now();
    const ctrl = new AbortController();
    pending.current = ctrl;
    setBusy(true);
    setTurns((items) => [...items, { question, draft: [] }]);
    function update(change: Partial<Turn>) {
      if (pending.current !== ctrl) return;
      setTurns((items) => [
        ...items.slice(0, -1),
        { ...items[items.length - 1], ...change },
      ]);
    }
    const draft: string[] = [];
    let next = conversation.current;
    let latency: number | undefined;
    try {
      for await (const { event, data } of ask(question, next, ctrl.signal)) {
        if (ctrl.signal.aborted) return;
        if (event === "start") {
          next = data.conversation_id;
          update({ id: data.turn_id });
        } else if (event === "delta") {
          if (data.text.trim())
            latency ??= Math.round(performance.now() - start);
          draft[data.part - 1] = (draft[data.part - 1] || "") + data.text;
          update({ draft: [...draft], latency });
        } else if (event === "done") {
          conversation.current = next;
          update({
            parts: data.parts,
            draft: [],
            latency: latency ?? Math.round(performance.now() - start),
          });
        }
      }
    } catch (e) {
      if (!ctrl.signal.aborted)
        update({
          error:
            e instanceof ApiError && e.status === 404
              ? "对话已失效，请新建对话。"
              : message(e),
          draft: [],
        });
    } finally {
      if (pending.current === ctrl) {
        pending.current = undefined;
        setBusy(false);
      }
    }
  }
  return { turns, busy, reset, send };
}
