import type { ChatEvent } from "../types";
import { ApiError } from "./client.ts";
export async function* readEvents(
  stream: ReadableStream<Uint8Array>,
): AsyncGenerator<ChatEvent> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let started = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new ApiError(0, "回答中断，请重新提问");
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop()!;
      for (const frame of frames) {
        const lines = frame.split(/\r?\n/);
        const event = lines
          .find((line) => line.startsWith("event:"))
          ?.slice(6)
          .trim();
        if (!event) continue;
        if (
          !["start", "delta", "done", "error"].includes(event) ||
          (event === "start" && started) ||
          (!started && event !== "start" && event !== "error")
        )
          throw new ApiError(0, "回答格式异常，请重试");
        const data = JSON.parse(
          lines
            .filter((line) => line.startsWith("data:"))
            .map((line) => line.slice(5))
            .join("\n"),
        );
        started = true;
        if (event === "error") {
          if (data.code === "UNAUTHORIZED")
            window.dispatchEvent(new Event("session-expired"));
          throw new ApiError(
            0,
            data.message + "（请求编号 " + data.request_id + "）",
          );
        }
        yield { event, data } as ChatEvent;
        if (event === "done") return;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
