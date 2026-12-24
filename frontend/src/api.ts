import type { ChatEvent } from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export function message(e: unknown) {
  return e instanceof ApiError ? e.message : "连接失败，请检查网络后重试";
}

async function request(
  path: string,
  method: string,
  body?: unknown,
  signal?: AbortSignal,
) {
  const form = body instanceof FormData;
  const res = await fetch("/api/v1" + path, {
    method,
    signal,
    credentials: "same-origin",
    headers: body && !form ? { "Content-Type": "application/json" } : undefined,
    body: form ? body : JSON.stringify(body),
  });
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/auth/"))
      window.dispatchEvent(new Event("session-expired"));
    const data = await res.json().catch(() => null);
    const description =
      res.status === 404
        ? "内容已失效或无权访问"
        : data?.message || "操作失败，请重试";
    throw new ApiError(
      res.status,
      description +
        (data?.request_id ? "（请求编号 " + data.request_id + "）" : ""),
    );
  }
  return res;
}

export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const res = await request(path, method, body, signal);
  return res.status === 204 ? (undefined as T) : await res.json();
}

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

export async function* ask(
  question: string,
  conversation_id: string | undefined,
  signal: AbortSignal,
) {
  const res = await request(
    "/chat/stream",
    "POST",
    { question, conversation_id },
    signal,
  );
  if (!res.body) throw new ApiError(0, "此浏览器无法读取流式响应");
  yield* readEvents(res.body);
}
