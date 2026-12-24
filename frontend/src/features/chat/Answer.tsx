import { useState } from "react";
import { ChevronRight, FileText } from "lucide-react";
import { getCitation, type Types } from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Mark } from "../../components/Mark";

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
    [error, setError] = useState(false);
  async function previewSource(id: string) {
    try {
      setPreview(await getCitation(id));
    } catch {
      setError(true);
    }
  }
  return (
    <div className="answer">
      <Mark size={30} />
      <div>
        {part.status === "evidence_only" && <small>相关原文</small>}
        <div className="text">{part.text}</div>
        {active && part.choices && (
          <div className="choices">
            {part.choices.map((c) => (
              <button key={c} onClick={() => ask(c)}>
                {c}
              </button>
            ))}
          </div>
        )}
        {part.citations.map((c) => (
          <button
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
        {preview && (
          <Dialog title="引用原文" close={() => setPreview(undefined)}>
            <h3>{preview.citation.title}</h3>
            <small>
              {preview.citation.document_no} · {preview.citation.version}
            </small>
            <p>{preview.citation.location.label}</p>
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
          </Dialog>
        )}
        {error && (
          <Dialog title="暂时无法读取原文" close={() => setError(false)}>
            请刷新会话，检查资料是否仍可查阅。
          </Dialog>
        )}
      </div>
    </div>
  );
}
