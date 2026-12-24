export const roles = {
  employee: "普通员工",
  hr: "人事专员",
  finance: "财务专员",
};
export type Role = keyof typeof roles;
export const departments = { hr: "人力资源部", finance: "财务部" };
export type Dept = keyof typeof departments;
export const states = {
  active: "已发布",
  pending: "待发布",
  withdrawn: "已撤回",
};
export type User = {
  user_id: string;
  role: Role;
  permissions: ("trace" | "maintain")[];
};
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
export type Source = DocumentInfo & {
  source_id: string;
  chunk_id: string;
  chapter: string;
  location: string;
};
export type Preview = { source: Source; original: string };
export const statuses = {
  answered: "已核实",
  clarify: "请选择版本",
  no_evidence: "未找到依据",
  unsupported: "超出查询范围",
  evidence_only: "原文摘录",
};
export const modes = {
  none: "未检索",
  keyword: "仅关键词检索",
  hybrid: "混合检索",
};
export const reasons = {
  embedding_disabled: "语义检索未开启",
  index_unavailable: "向量索引暂不可用",
  embedding_timeout: "语义检索超时",
  generation_disabled: "生成服务未开启",
  generation_timeout: "生成服务超时",
};
type Result = {
  part: number;
  mode: keyof typeof modes;
  reasons: (keyof typeof reasons)[];
};
export type Part = Result & {
  status: keyof typeof statuses;
  text: string;
  sources: Source[];
};
type Hit = {
  chunk_id: string;
  bm25_rank?: number;
  vector_rank?: number;
  fused_rank?: number;
  rrf: number;
  cited: boolean;
};
export type Trace = {
  turn_id: string;
  parts: (Result & { hits: Hit[]; departments: Dept[]; batches: string[] })[];
};
export type ChatEvent =
  | {
      event: "start";
      data: { conversation_id: string; turn_id: string; request_id: string };
    }
  | { event: "delta"; data: { part: number; text: string } }
  | { event: "done"; data: { parts: Part[] } }
  | {
      event: "error";
      data: { message: string; request_id: string; code: string };
    };
