import { BookOpen, ChevronRight } from "lucide-react";
import { Mode, type Lookup } from "./Evidence";
import { departments, statuses } from "../../constants";
import type { Part } from "../../types";
export function Answer({
  part: p,
  open,
}: {
  part: Part;
  open: (lookup: Lookup) => void;
}) {
  return (
    <section className="answer">
      {p.status !== "answered" && <small>{statuses[p.status]}</small>}
      <div className="reply">{p.text}</div>
      {p.sources.map((s) => (
        <button
          className="source"
          key={s.source_id}
          onClick={() => open({ type: "source", id: s.source_id })}
        >
          <BookOpen />
          <span>
            <strong>{s.title}</strong>
            <small>
              {departments[s.department]} · {s.document_no} · {s.version}
              <br />
              {s.chapter} · {s.location}
            </small>
          </span>
          <span className="read">查看原文</span>
          <ChevronRight />
        </button>
      ))}
      <Mode item={p} />
    </section>
  );
}
