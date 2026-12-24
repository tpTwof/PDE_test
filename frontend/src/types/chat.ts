import type { modes, reasons, statuses } from "../constants";
import type { Dept, DocumentInfo } from "./document";
export type Source = DocumentInfo & {
  source_id: string;
  chunk_id: string;
  chapter: string;
  location: string;
};
export type Preview = { source: Source; original: string };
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
