import { check, type Types } from "./client.ts";
type Events = {
  start: Types["TurnStartedEvent"];
  part: Types["AnswerPart"];
  done: Types["TurnCompletedEvent"];
  error: Types["ErrorResponse"];
};
export type StreamEvent = {
  [K in keyof Events]: { event: K; data: Events[K] };
}[keyof Events];

export async function* createTurn(
  request: Types["ChatRequest"],
  idempotency_key: string,
  signal: AbortSignal,
): AsyncIterable<StreamEvent> {
  const response = await fetch("/api/v1/turns", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      "Idempotency-Key": idempotency_key,
    },
    body: JSON.stringify(request),
    signal,
  });
  if (!response.ok) check(response, await response.json());
  const reader = response
    .body!.pipeThrough(new TextDecoderStream())
    .getReader();
  let pending = "",
    turn = "",
    count = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw Error("回答传输中断");
      pending += value;
      const frames = pending.split(/\r?\n\r?\n/);
      pending = frames.pop()!;
      for (const frame of frames) {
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
        else if (event === "part" && turn && data.part_no === count + 1)
          count++;
        else if (
          event === "done" &&
          turn &&
          turn === data.turn_id &&
          count > 0 &&
          count === data.part_count
        ) {
          yield { event, data };
          return;
        } else if (event === "error") {
          yield { event, data };
          return;
        } else throw Error("响应格式异常");
        yield { event, data } as StreamEvent;
      }
    }
  } finally {
    await reader.cancel();
  }
}
