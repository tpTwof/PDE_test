import { useEffect, useState } from "react";
import { api, message } from "./api";
import { Modal } from "./ui";
import {
  departments,
  modes,
  reasons,
  type Preview,
  type Trace,
  type Part,
} from "./types";

export type Lookup = { type: "source" | "trace"; id: string };

export function Mode({ item }: { item: Pick<Part, "reasons" | "mode"> }) {
  const labels = [
    item.mode !== "none" ? modes[item.mode] : "",
    ...item.reasons.map((r) => reasons[r]),
  ].filter(Boolean);
  return labels.length ? (
    <small className="mode">{labels.join(" · ")}</small>
  ) : null;
}

function Original({ source: s, original }: Preview) {
  const rows = original
    .split("\n")
    .map((line) => line.split("|").map((v) => v.trim()));
  const isTable =
    rows.length > 1 &&
    rows[0].length > 1 &&
    rows.every((row) => row.length === rows[0].length);
  return (
    <>
      <h3>{s.title}</h3>
      <p>
        {departments[s.department]} · {s.document_no} · {s.version}
      </p>
      <p>
        {s.chapter} · {s.location}
      </p>
      {isTable ? (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                {rows[0].map((cell, i) => (
                  <th key={i}>{cell}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.slice(1).map((r, i) => (
                <tr key={i}>
                  {r.map((v, j) => (
                    <td key={j}>{v}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <blockquote>{original}</blockquote>
      )}
    </>
  );
}
function Ranking({ parts }: Trace) {
  return (
    <>
      {parts.map((p) => (
        <section className="ranking" key={p.part}>
          <h3>
            {p.part}.{" "}
            {p.departments.map((d) => departments[d]).join("、") || "未检索"}
          </h3>
          <Mode item={p} />
          {p.hits.length ? (
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    {["片段 ID", "关键词", "语义", "融合", "RRF", "引用"].map(
                      (label) => (
                        <th key={label}>{label}</th>
                      ),
                    )}
                  </tr>
                </thead>
                <tbody>
                  {p.hits.map((h) => (
                    <tr key={h.chunk_id} className={h.cited ? "cited" : ""}>
                      <td>
                        <details>
                          <summary>…{h.chunk_id.slice(-9)}</summary>
                          <code>{h.chunk_id}</code>
                        </details>
                      </td>
                      <td>{h.bm25_rank ?? "—"}</td>
                      <td>{h.vector_rank ?? "—"}</td>
                      <td>{h.fused_rank ?? "—"}</td>
                      <td>{h.rrf.toFixed(6)}</td>
                      <td>{h.cited ? "是" : "否"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p>没有可展示的候选片段。</p>
          )}
          {p.batches.length > 0 && (
            <small>索引批次 {p.batches.join("、")}</small>
          )}
        </section>
      ))}
    </>
  );
}
export function Evidence({
  lookup,
  close,
}: {
  lookup: Lookup;
  close: () => void;
}) {
  const [result, setResult] = useState<Preview | Trace>();
  const [error, setError] = useState("");
  useEffect(() => {
    const ctrl = new AbortController();
    const id = encodeURIComponent(lookup.id);
    api<Preview | Trace>(
      lookup.type === "trace" ? "/turns/" + id + "/trace" : "/sources/" + id,
      "GET",
      undefined,
      ctrl.signal,
    )
      .then(setResult)
      .catch((e) => {
        if (!ctrl.signal.aborted) setError(message(e));
      });
    return () => ctrl.abort();
  }, [lookup]);
  return (
    <Modal
      title={lookup.type === "source" ? "查看原文" : "检索排名"}
      close={close}
      wide
    >
      {error ? (
        <div role="alert">{error}</div>
      ) : !result ? (
        "正在读取…"
      ) : "source" in result ? (
        <Original {...result} />
      ) : (
        <Ranking {...result} />
      )}
    </Modal>
  );
}
