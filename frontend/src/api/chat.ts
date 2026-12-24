import { ApiError, request, api } from "./client";
import { readEvents } from "./stream";
import type { Preview, Trace, Part } from "../types";

export type Summary = { id: string; title: string; count: number };
type SavedTurn = { question: string; id: string; parts: Part[] };
export const conversations = (signal: AbortSignal) =>
  api<Summary[]>("/conversations", "GET", undefined, signal);
export const conversation = (id: string, signal: AbortSignal) =>
  api<SavedTurn[]>(
    "/conversations/" + encodeURIComponent(id),
    "GET",
    undefined,
    signal,
  );
export const changeConversation = (id: string, title?: string) =>
  api(
    "/conversations/" + encodeURIComponent(id),
    title === undefined ? "DELETE" : "PATCH",
    title === undefined ? undefined : { title },
  );
export function evidence(
  type: "trace" | "source",
  key: string,
  signal: AbortSignal,
) {
  const id = encodeURIComponent(key);
  return api<Preview | Trace>(
    type === "trace" ? "/turns/" + id + "/trace" : "/sources/" + id,
    "GET",
    undefined,
    signal,
  );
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
