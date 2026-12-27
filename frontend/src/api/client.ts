import createClient from "openapi-fetch";
import type { paths, components } from "./schema";
export type Types = components["schemas"];
const api = createClient<paths>({ baseUrl: "/api/v1" });
export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}
export function check(response: Response, error?: Types["ErrorResponse"]) {
  if (response.ok) return;
  if (response.status === 401) window.dispatchEvent(new Event("expired"));
  const wait = Number(response.headers.get("Retry-After"));
  if (response.status === 429 && Number.isSafeInteger(wait) && wait > 0) {
    throw new ApiError(
      429,
      (error?.message ?? "提问次数已达上限") + "，请在 " + wait + " 秒后重试",
    );
  }
  throw new ApiError(response.status, error?.message ?? "连接中断，请重试");
}
async function read<T>(
  result: Promise<{
    data?: T;
    error?: Types["ErrorResponse"];
    response: Response;
  }>,
): Promise<T> {
  const { data, error, response } = await result;
  check(response, error);
  return data!;
}
export const getAuthConfig = () => read(api.GET("/auth/config"));
export const login = (body: Types["LoginRequest"]) =>
  read(api.POST("/auth/login", { body }));
export const register = (body: Types["RegisterRequest"]) =>
  read(api.POST("/auth/register", { body }));
export const listDepartments = () => read(api.GET("/departments"));
export const getMe = () => read(api.GET("/auth/me"));
export const logout = () => read(api.POST("/auth/logout"));
export const createInvitation = (body: Types["CreateInvitationRequest"]) =>
  read(api.POST("/admin/invitations", { body }));
export const listRegistrationRequests = (
  status?: "pending" | "approved" | "rejected",
  cursor?: string,
) =>
  read(
    api.GET("/admin/registration-requests", {
      params: { query: { status, cursor, limit: 50 } },
    }),
  );
export const reviewRegistrationRequest = (
  request_id: string,
  revision: number,
  body: Types["ReviewRegistrationRequest"],
) =>
  read(
    api.PATCH("/admin/registration-requests/{request_id}", {
      params: { path: { request_id }, header: { "X-Revision": revision } },
      body,
    }),
  );
export const listUsers = (cursor?: string) =>
  read(
    api.GET("/admin/users", {
      params: { query: { cursor, limit: 50 } },
    }),
  );
export const updateUser = (
  user_id: string,
  revision: number,
  body: Types["UpdateUserRequest"],
) =>
  read(
    api.PATCH("/admin/users/{user_id}", {
      params: { path: { user_id }, header: { "X-Revision": revision } },
      body,
    }),
  );
export const getCitation = (citation_id: string) =>
  read(
    api.GET("/citations/{citation_id}", { params: { path: { citation_id } } }),
  );
export const getTurn = (turn_id: string) =>
  read(api.GET("/turns/{turn_id}", { params: { path: { turn_id } } }));
export const getTrace = (turn_id: string) =>
  read(api.GET("/turns/{turn_id}/trace", { params: { path: { turn_id } } }));
export const listConversations = (cursor?: string) =>
  read(api.GET("/conversations", { params: { query: { cursor } } }));
export const listTurns = (conversation_id: string, cursor?: string) =>
  read(
    api.GET("/conversations/{conversation_id}/turns", {
      params: { path: { conversation_id }, query: { cursor, limit: 100 } },
    }),
  );
export const deleteConversation = (conversation_id: string) =>
  read(
    api.DELETE("/conversations/{conversation_id}", {
      params: { path: { conversation_id } },
    }),
  );
export const renameConversation = (conversation_id: string, title: string) =>
  read(
    api.PATCH("/conversations/{conversation_id}", {
      params: { path: { conversation_id } },
      body: { title },
    }),
  );

export const submitFeedback = (
  turn_id: string,
  body: Types["SubmitFeedbackRequest"],
) =>
  read(
    api.PUT("/turns/{turn_id}/feedback", {
      params: { path: { turn_id } },
      body,
    }),
  );

export const listKnowledgeBases = (cursor?: string) =>
  read(
    api.GET("/admin/knowledge-bases", {
      params: { query: { cursor, limit: 50 } },
    }),
  );

export const listDocumentVersions = (
  kb_id: string,
  query?: {
    cursor?: string;
    document_no?: string;
    state?: Types["DocumentVersion"]["state"];
  },
) =>
  read(
    api.GET("/admin/knowledge-bases/{kb_id}/versions", {
      params: { path: { kb_id }, query: { ...query, limit: 50 } },
    }),
  );

export async function uploadDocumentVersion(
  kb_id: string,
  formData: FormData,
  idempotencyKey: string,
): Promise<Types["IndexJob"]> {
  const response = await fetch(
    `/api/v1/admin/knowledge-bases/${encodeURIComponent(kb_id)}/versions`,
    {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: formData,
    },
  );
  if (!response.ok) {
    let err: Types["ErrorResponse"] | undefined;
    try {
      err = (await response.json()) as Types["ErrorResponse"];
    } catch {
      err = undefined;
    }
    check(response, err);
  }
  return (await response.json()) as Types["IndexJob"];
}

export const getDocumentVersion = (version_id: string) =>
  read(
    api.GET("/admin/versions/{version_id}", {
      params: { path: { version_id } },
    }),
  );

export const listVersionEvidence = (version_id: string, cursor?: string) =>
  read(
    api.GET("/admin/versions/{version_id}/evidence", {
      params: { path: { version_id }, query: { cursor, limit: 50 } },
    }),
  );

export const replaceDocumentPolicy = (
  version_id: string,
  revision: number,
  body: Types["DocumentPolicy"],
) =>
  read(
    api.PUT("/admin/versions/{version_id}/policy", {
      params: { path: { version_id }, header: { "X-Revision": revision } },
      body,
    }),
  );

export const publishDocumentVersion = (
  version_id: string,
  revision: number,
  idempotencyKey: string,
) =>
  read(
    api.POST("/admin/versions/{version_id}/publications", {
      params: {
        path: { version_id },
        header: { "X-Revision": revision, "Idempotency-Key": idempotencyKey },
      },
    }),
  );

export const retireDocumentVersion = (version_id: string, revision: number) =>
  read(
    api.DELETE("/admin/versions/{version_id}", {
      params: { path: { version_id }, header: { "X-Revision": revision } },
    }),
  );

export const getIndexJob = (job_id: string) =>
  read(api.GET("/admin/jobs/{job_id}", { params: { path: { job_id } } }));

export const listFeedback = (kb_id: string, cursor?: string) =>
  read(
    api.GET("/admin/feedback", {
      params: { query: { kb_id, cursor, limit: 50 } },
    }),
  );

export const resolveFeedback = (
  feedback_id: string,
  revision: number,
  body: Types["ResolveFeedbackRequest"],
) =>
  read(
    api.PATCH("/admin/feedback/{feedback_id}", {
      params: { path: { feedback_id }, header: { "X-Revision": revision } },
      body,
    }),
  );
