import type { departments, states } from "../constants";
import type { Role } from "./auth";
export type Dept = keyof typeof departments;
export type Policy = {
  roles: Role[];
  allow_embedding: boolean;
  allow_generation: boolean;
};
export type DocumentInfo = {
  document_no: string;
  title: string;
  version: string;
  department: Dept;
};
export type Doc = DocumentInfo & {
  document_id: string;
  state: keyof typeof states;
  policy: Policy;
};
export type Job = {
  job_id: string;
  state: "queued" | "running" | "succeeded" | "failed";
  document_id?: string;
  batch_id?: string;
  error?: { message: string; request_id: string };
};
