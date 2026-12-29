import { useEffect, useState } from "react";
import { Check, ChevronDown, Info } from "lucide-react";
import { verified } from "./answers";
import type { Types } from "../../api/client";

export type ProgressLog = {
  started: number;
  elapsed?: number;
  steps: Types["TurnStatusEvent"][];
};

export function Progress({
  log,
  parts,
}: {
  log: ProgressLog;
  parts?: Types["AnswerPart"][];
}) {
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    if (parts) return;
    const timer = setInterval(() => setNow(performance.now()), 200);
    return () => clearInterval(timer);
  }, [parts]);
  const last = log.steps.at(-1);
  const seconds = (
    Math.max(0, log.elapsed ?? now - log.started) / 1000
  ).toFixed(1);
  const summary = parts
    ? verified(parts)
      ? "已完成思考与核验"
      : parts.some((p) => p.status === "evidence_only")
        ? "已完成 · 含原文摘录"
        : "处理完成"
    : (last?.label ?? "正在接收问题");
  return (
    <div className="progressLog">
      <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        {parts ? (
          verified(parts) ? (
            <Check size={15} />
          ) : (
            <Info size={15} />
          )
        ) : (
          <span className="pulseDot" aria-hidden="true" />
        )}
        <span>{summary}</span>
        <time>{seconds}s</time>
        <ChevronDown size={14} />
      </button>
      {open && (
        <ol>
          {log.steps.map((step, i) => (
            <li key={i} data-state={step.state}>
              {step.part_no && log.steps.some((s) => (s.part_count ?? 0) > 1)
                ? "子问 " + step.part_no + " · "
                : ""}
              {step.state === "running" && (parts || i < log.steps.length - 1)
                ? step.label.replace(/^正在/, "")
                : step.label}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
