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
