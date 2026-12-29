import { check, type Types } from "./client.ts";
type Events = {
  start: Types["TurnStartedEvent"];
  status: Types["TurnStatusEvent"];
  delta: Types["TurnDeltaEvent"];
  part: Types["AnswerPart"];
  done: Types["TurnCompletedEvent"];
  error: Types["ErrorResponse"];
};
export type StreamEvent = {
  [K in keyof Events]: { event: K; data: Events[K] };
}[keyof Events];

// One planned question can expand into multiple independently streamed targets.
const MAX_TARGETS = 8;
function validPartNumber(n: number): boolean {
  return Number.isInteger(n) && n >= 1 && n <= MAX_TARGETS;
}

export async function* createTurn(
  request: Types["ChatRequest"],
  idempotency_key: string,
  signal: AbortSignal,
  timing?: {
    identify(id: string | null): void;
    frame(frame: StreamEvent): void;
  },
): AsyncIterable<StreamEvent> {
  const response = await fetch("/api/v1/turns", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      "X-Chat-Stream-Version": "2",
      "Idempotency-Key": idempotency_key,
    },
    body: JSON.stringify(request),
    signal,
  });
  timing?.identify(response.headers.get("X-Request-ID"));
  if (!response.ok) check(response, await response.json());
  const reader = response
    .body!.pipeThrough(new TextDecoderStream())
    .getReader();
  const streams = new Map<
    number,
    { attempt: number; seq: number; closed: boolean; rechecking: boolean }
  >();
  let expected = 0;
  let pending = "",
    turn = "",
    count = 0;
  try {
    while (true) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      if (done) throw Error("回答传输中断");
      pending += value;
      const frames = pending.split(/\r?\n\r?\n/);
      pending = frames.pop()!;
      for (const frame of frames) {
        signal.throwIfAborted();
        const event = frame.match(/^event:\s*(\w+)/m)?.[1];
        if (!event) continue;
        const data = JSON.parse(
          frame
            .split(/\r?\n/)
            .filter((x) => x.startsWith("data:"))
            .map((x) => x.slice(5))
            .join("\n"),
        );
        if (
          event === "start" &&
          !turn &&
          data.request_id === response.headers.get("X-Request-ID")
        )
          turn = data.turn_id;
        else if (turn && !count && (event === "status" || event === "delta")) {
          const { part_no: n, attempt } = data;
          if (event === "status") {
            if (typeof data.label !== "string") throw Error("进度格式异常");
            if (data.part_count !== undefined) {
              if (
                !validPartNumber(data.part_count) ||
                (expected && expected !== data.part_count) ||
                [...streams.keys()].some((n) => n > data.part_count)
              )
                throw Error("分段格式异常");
              expected = data.part_count;
            }
          }
          if (event === "delta" || n !== undefined) {
            if (
              !validPartNumber(n) ||
              (expected && n > expected) ||
              ![1, 2].includes(attempt)
            )
              throw Error("分段格式异常");
            const state = streams.get(n) ?? {
              attempt: 1,
              seq: 0,
              closed: false,
              rechecking: false,
            };
            if (attempt < state.attempt) continue;
            if (attempt > state.attempt) {
              if (event !== "status" || !data.reset || data.state !== "retry")
                throw Error("重试格式异常");
              state.attempt = attempt;
              state.seq = 0;
            } else if (event === "status" && data.state === "retry") {
              if (
                data.stage !== "verifying" ||
                data.reset ||
                state.rechecking ||
                state.closed
              )
                continue;
              state.rechecking = true;
            }
            if (event === "delta") {
              if (!Number.isSafeInteger(data.seq) || data.seq < 1)
                throw Error("增量格式异常");
              if (state.closed || state.rechecking || data.seq <= state.seq)
                continue;
              if (
                data.seq !== state.seq + 1 ||
                typeof data.delta !== "string" ||
                !data.delta
              )
                throw Error("增量格式异常");
              state.seq++;
            } else if (data.reset && data.state !== "retry")
              state.closed = true;
            streams.set(n, state);
          }
        } else if (
          event === "part" &&
          turn &&
          count < (expected || MAX_TARGETS) &&
          data.part_no === count + 1
        )
          count++;
        else if (
          event === "done" &&
          turn &&
          turn === data.turn_id &&
          count > 0 &&
          (!expected || expected === count) &&
          [...streams.keys()].every((n) => n <= count) &&
          count === data.part_count
        ) {
          timing?.frame({ event, data });
          yield { event, data };
          return;
        } else if (event === "error") {
          timing?.frame({ event, data });
          yield { event, data };
          return;
        } else throw Error("响应格式异常");
        const parsed = { event, data } as StreamEvent;
        timing?.frame(parsed);
        yield parsed;
      }
    }
  } finally {
    await reader.cancel();
  }
}
