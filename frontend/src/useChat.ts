import { useEffect, useRef, useState } from "react";
import { api, ask, ApiError, message } from "./api";
import type { Part } from "./types";

export type Turn = {
  question: string;
  id?: string;
  latency?: number;
  draft: string[];
  parts?: Part[];
  error?: string;
};

export type Summary = { id: string; title: string; count: number };
type SavedTurn = Required<Pick<Turn, "question" | "id" | "parts">>;

export function useChat() {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(true);
  const [history, setHistory] = useState<Summary[]>([]);
  const [active, setActive] = useState<string>();
  const [notice, setNotice] = useState("");
  const pending = useRef<AbortController>(undefined);

  useEffect(() => {
    void load();
    return () => {
      pending.current?.abort();
      pending.current = undefined;
    };
  }, []);

  async function load(id?: string) {
    const ctrl = new AbortController();
    pending.current = ctrl;
    setBusy(true);
    setNotice("");
    try {
      if (!id) {
        const list = await api<Summary[]>(
          "/conversations",
          "GET",
          undefined,
          ctrl.signal,
        );
        setHistory(list);
        id = list[0]?.id;
      }
      if (id) {
        const saved = await api<SavedTurn[]>(
          "/conversations/" + id,
          "GET",
          undefined,
          ctrl.signal,
        );
        setTurns(saved.map((t) => ({ ...t, draft: [] })));
        setActive(id);
      } else reset();
      return true;
    } catch (e) {
      if (!ctrl.signal.aborted) setNotice(message(e));
      return false;
    } finally {
      if (pending.current === ctrl) {
        pending.current = undefined;
        setBusy(false);
      }
    }
  }

  function reset() {
    setNotice("");
    setActive(undefined);
    setTurns([]);
  }

  async function change(id: string, title?: string) {
    await api(
      "/conversations/" + id,
      title === undefined ? "DELETE" : "PATCH",
      title === undefined ? undefined : { title },
    );
    if (title === undefined) {
      setHistory((items) => items.filter((item) => item.id !== id));
      if (active === id) reset();
    } else {
      setHistory((items) =>
        items.map((item) => (item.id === id ? { ...item, title } : item)),
      );
    }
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
    let next = active;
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
          const id = next!;
          setActive(id);
          setHistory((items) => {
            const old = items.find((item) => item.id === id);
            return [
              {
                id,
                title: old?.title ?? Array.from(question).slice(0, 48).join(""),
                count: (old?.count ?? 0) + 1,
              },
              ...items.filter((item) => item.id !== id),
            ];
          });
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
  return { turns, busy, reset, send, history, active, load, change, notice };
}
