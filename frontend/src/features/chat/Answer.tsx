import { PreviewRequests } from "./requests.ts";
import { useState } from "react";
import { ChevronDown, ChevronRight, FileText } from "lucide-react";
import { getCitation, type Types } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Mark } from "../../components/Mark";

const DEGRADED_LABELS: Record<Types["AnswerPart"]["degraded"][number], string> = {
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

export function Answer({
  part,
  ask,
  active,
}: {
  part: Types["AnswerPart"];
  ask: (choice: string) => void;
  active: boolean;
}) {
  const [preview, setPreview] = useState<Types["CitationPreview"]>(),
    [error, setError] = useState(false),
    [citationsOpen, setCitationsOpen] = useState(false);
  const [previews] = useState(() => new PreviewRequests());
  function closePreview() {
    previews.cancel();
    setPreview(undefined);
    setError(false);
  }
  function previewSource(id: string) {
    void previews.load(() => getCitation(id), setPreview, () => setError(true));
  }
  const isDirectReply = part.status === "direct_reply";
  return (
    <div className={isDirectReply ? "answer directReply" : "answer"}>
      <Mark size={30} />
      <div>
        {part.status === "evidence_only" && (
          <span className="partTag">相关原文</span>
        )}
        {!isDirectReply && part.degraded.length > 0 && (
          <div className="degraded" role="status">
            {part.degraded.map((d) => DEGRADED_LABELS[d] ?? d).join(" · ")}
          </div>
        )}
        <div className="text">{part.text}</div>
        {!isDirectReply && active && part.choices && (
          <div className="choices">
            {part.choices.map((c) => (
              <button key={c} onClick={() => ask(c)}>
                {c}
              </button>
            ))}
          </div>
        )}
        {!isDirectReply && part.citations.length > 0 && (
          <div className="citations">
            <button
              type="button"
              className={
                citationsOpen ? "citationsToggle open" : "citationsToggle"
              }
              aria-expanded={citationsOpen}
              onClick={() => setCitationsOpen((open) => !open)}
            >
              <FileText />
              <span>参考依据（{part.citations.length} 条）</span>
              <ChevronDown className="citationsChevron" />
            </button>
            {citationsOpen && (
              <div className="citationsList">
                {part.citations.map((c) => (
                  <button
                    type="button"
                    className="citation"
                    key={c.citation_id}
                    onClick={() => previewSource(c.citation_id)}
                  >
                    <FileText />
                    <span>
                      {c.title}
                      <small>
                        {c.document_no} · {c.version} · {c.location.label}
                      </small>
                    </span>
                    <ChevronRight />
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {preview && (
          <Dialog title="引用原文" close={closePreview} wide>
            <div className="citationPreview">
              <h3>{preview.citation.title}</h3>
              <small className="citationMeta">
                {preview.citation.document_no} · {preview.citation.version} ·{" "}
                {preview.citation.location.label}
              </small>
              <div className="citationBody">
                {preview.citation.location.table_no ? (
                  <dl>
                    {preview.original.split("\n").map((line, i) => {
                      const [key, ...value] = line.split("：");
                      return (
                        <div key={i}>
                          <dt>{key}</dt>
                          <dd>{value.join("：")}</dd>
                        </div>
                      );
                    })}
                  </dl>
                ) : (
                  <div className="text">{preview.original}</div>
                )}
              </div>
            </div>
          </Dialog>
        )}
        {error && (
          <Dialog title="暂时无法读取原文" close={closePreview}>
            请刷新会话，检查资料是否仍可查阅。
          </Dialog>
        )}
      </div>
    </div>
  );
}
