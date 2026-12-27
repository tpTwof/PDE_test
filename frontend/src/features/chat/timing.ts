import type { StreamEvent } from "../../api/stream.ts";
import type { Types } from "../../api/client.ts";

// Opt-in, local browser diagnostics. Only offsets and identifiers leave this closure.
export function turnTiming(started: number) {
  const ms = () => performance.now() - started;
  const frames: Record<string, number> = {};
  const drafts = new Map<
    number,
    { attempt: number; seq: number; text: string; painted?: number }
  >();
  const formal = new Map<number, string>();
  const shown = new Map<number, number>();
  let request_id: string | undefined, turn_id: string | undefined;
  let progress: number | undefined, first: number | undefined;
  let origin: { part_no: number; attempt: number; seq: number } | undefined;
  let replaced = false;
  function reset(n: number) {
    if (origin?.part_no === n && drafts.get(n)?.attempt === origin.attempt)
      replaced = true;
    drafts.delete(n);
  }
  return {
    identify(id: string | null) {
      request_id = id ?? undefined;
    },
    frame(frame: StreamEvent) {
      if (
        frame.event === "delta" &&
        !frame.data.delta.trim() &&
        !drafts.has(frame.data.part_no)
      )
        return;
      frames[frame.event] ??= ms();
      if (frame.event === "start") {
        request_id = frame.data.request_id;
        turn_id = frame.data.turn_id;
      } else if (
        frame.event === "status" &&
        frame.data.reset &&
        frame.data.part_no
      ) {
        reset(frame.data.part_no);
      } else if (frame.event === "delta") {
        const { part_no, attempt, delta } = frame.data;
        const d = drafts.get(part_no) ?? {
          attempt,
          seq: frame.data.seq,
          text: "",
        };
        d.text += delta;
        drafts.set(part_no, d);
      } else if (frame.event === "part")
        formal.set(frame.data.part_no, frame.data.text);
    },
    // Called at the first animation frame after React has committed the view.
    paint(values: Record<number, string>, count: number) {
      progress ??= ms();
      for (let n = 1; n <= count; n++) {
        const text = values[n];
        if (!text?.trim()) continue;
        const d = drafts.get(n);
        if (formal.has(n) && formal.get(n) !== text) continue;
        if (formal.has(n) && !shown.has(n)) shown.set(n, ms());
        if (
          !formal.has(n) &&
          (!d || !d.text.trimStart().startsWith(text.trimStart()))
        )
          continue;
        if (d && !formal.has(n)) d.painted ??= ms();
        if (first === undefined && d && !formal.has(n))
          origin = { part_no: n, attempt: d.attempt, seq: d.seq };
        first ??= ms();
      }
    },
    finish(outcome: string, parts: Types["AnswerPart"][]) {
      if (outcome !== "done") {
        // Recovery clears the entire visible draft before GET restores a committed turn.
        replaced = first !== undefined;
        drafts.clear();
        shown.clear();
      }
      let retained: number | undefined;
      const final = parts.length ? ms() : undefined;
      for (const p of parts) {
        if (!p.text.trim()) continue;
        const d = drafts.get(p.part_no);
        if (d && d.text.trim() !== p.text.trim()) reset(p.part_no);
        const t =
          drafts.get(p.part_no)?.painted ?? shown.get(p.part_no) ?? final!;
        retained = Math.min(retained ?? t, t);
      }
      return {
        request_id,
        turn_id,
        outcome,
        frames,
        progress,
        first: first ?? retained,
        retained,
        final,
        origin,
        replaced,
      };
    },
  };
}
