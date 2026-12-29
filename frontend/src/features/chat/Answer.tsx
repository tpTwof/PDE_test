import { PreviewRequests } from "./requests.ts";
import { useState } from "react";
import { ChevronDown, ChevronRight, FileText } from "lucide-react";
import { getCitation, type Types } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Mark } from "../../components/Mark";

import { choicesFor, noticesFor } from "./answers";

export function Answer({
  part,
  ask,
  choices,
}: {
  part: Types["AnswerPart"];
  ask: (choice: string, selection?: Types["ChatRequest"]["selection"]) => void;
  choices: ReturnType<typeof choicesFor>;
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
    void previews.load(
      () => getCitation(id),
      setPreview,
      () => setError(true),
    );
  }
  const isDirectReply = part.status === "direct_reply";
  const notices = noticesFor(part);
  return (
    <div className={isDirectReply ? "answer directReply" : "answer"}>
      <Mark size={30} />
      <div>
        {part.status === "evidence_only" && (
          <span className="partTag">相关原文</span>
        )}
        {!isDirectReply && notices.length > 0 && (
          <div className="degraded" role="status">
            {notices.join(" · ")}
          </div>
        )}
        <div className="text">{part.text}</div>
        {choices.length > 0 && (
          <div className="choices">
            {choices.map(({ label, selection }, i) => (
              <button
                type="button"
                key={selection?.option_id ?? i}
                onClick={() => ask(label, selection)}
              >
                {label}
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
