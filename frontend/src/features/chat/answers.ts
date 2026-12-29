import type { Types } from "../../api/client";

type Part = Types["AnswerPart"];
type Choice = { label: string; selection?: Types["ChatRequest"]["selection"] };

export function choicesFor(
  part: Part,
  active: string[] | undefined,
  latest: boolean,
): Choice[] {
  if (part.status !== "clarify") return [];
  const prompt = part.clarification;
  if (prompt) {
    if (!active?.includes(prompt.id)) return [];
    return prompt.options.map((option) => ({
      label: option.label,
      selection: { clarification_id: prompt.id, option_id: option.id },
    }));
  }
  // Only legacy servers lack both the binding and the active set.
  return latest && active === undefined
    ? (part.choices ?? []).map((label) => ({ label }))
    : [];
}

export function verified(parts: Part[]) {
  return parts.length > 0 && parts.every((p) => p.status === "answered");
}

const REASONS: Record<string, string> = {
  insufficient_support: "依据不足以确认结论，以下为匹配的原文。",
  external_query_disabled: "当前环境未开启外部生成。",
  document_external_restricted: "资料受外发策略限制，无法交给外部模型总结。",
  generation_timeout: "模型响应超时，请稍后重试。",
  provider_rate_limited: "模型服务繁忙，请稍后重试。",
  generation_unavailable: "暂时无法连接生成服务。",
  generation_invalid: "模型返回的格式异常。",
  citation_invalid: "模型引用无法核对。",
  verification_failed: "生成内容未通过原文核验。",
  verification_unavailable: "暂时无法核验生成内容。",
};

const DEGRADED_LABELS: Record<Part["degraded"][number], string> = {
  reranker_unavailable: "精排暂不可用，已使用融合排序",
  reranker_failed: "精排异常，已使用融合排序",
  reranker_timeout: "精排超时，已使用融合排序",
  verification_failed: "回答未通过核验，展示原文",
  verification_unavailable: "核验暂不可用，展示原文",
  embedding_disabled: "未启用向量检索（已回退关键词）",
  embedding_failed: "向量检索异常（已回退关键词）",
  index_unavailable: "向量索引未就绪（已回退关键词）",
  generation_disabled: "未启用模型生成（展示原文）",
  generation_failed: "模型生成异常（展示原文）",
};

export function noticesFor(part: Part) {
  // Clarification and no-evidence text already contains the server explanation.
  const reason = part.reason_code && REASONS[part.reason_code];
  const notices = reason && part.status === "evidence_only" ? [reason] : [];
  for (const code of part.degraded) {
    if (
      reason &&
      (code.startsWith("generation_") || code.startsWith("verification_"))
    )
      continue;
    if (DEGRADED_LABELS[code]) notices.push(DEGRADED_LABELS[code]);
  }
  return [...new Set(notices)];
}
