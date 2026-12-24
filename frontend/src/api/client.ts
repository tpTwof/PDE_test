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

export async function request(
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
