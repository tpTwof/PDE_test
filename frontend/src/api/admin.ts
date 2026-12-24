import { api } from "./client";
import type { Doc, Dept, Job, Policy } from "../types";
const docsPath = "/admin/documents";
const documentPath = (id: string) => docsPath + "/" + encodeURIComponent(id);
export const listDocuments = (signal: AbortSignal) =>
  api<Doc[]>(docsPath, "GET", undefined, signal);
export const getJob = (id: string, signal?: AbortSignal) =>
  api<Job>("/admin/jobs/" + encodeURIComponent(id), "GET", undefined, signal);
export const upload = (data: FormData) => api<Job>(docsPath, "POST", data);
export const rebuild = (department: Dept) =>
  api<Job>("/admin/rebuild", "POST", { department });
export const withdraw = (id: string) => api<void>(documentPath(id), "DELETE");
export const setPolicy = (id: string, policy: Policy) =>
  api(documentPath(id) + "/policy", "PUT", policy);
