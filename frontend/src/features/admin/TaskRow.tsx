import { useState, useEffect } from "react";
import { getJob } from "../../api/admin";
import { message } from "../../api/client";
import type { Job } from "../../types";
const labels = {
  queued: "排队中",
  running: "处理中",
  failed: "失败",
  succeeded: "已完成",
};
export type Task = Job & { label: string };
export function TaskRow({
  task,
  refresh,
}: {
  task: Task;
  refresh: () => void;
}) {
  const [job, setJob] = useState(task);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    if (job.state === "failed" || job.state === "succeeded") return;
    const ctrl = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const next = await getJob(job.job_id, ctrl.signal);
        setJob({ ...next, label: job.label });
        if (next.state === "succeeded") refresh();
      } catch (e) {
        if (!ctrl.signal.aborted) setError(message(e));
      }
    }, 1200);
    return () => {
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [job, retry, refresh]);
  return (
    <div className="task">
      <strong>
        {job.label} · {labels[job.state]}
      </strong>
      <code>{job.job_id}</code>
      {job.error && (
        <div role="alert">
          {job.error.message} · {job.error.request_id}
        </div>
      )}
      {job.batch_id && <small>批次 {job.batch_id}</small>}
      {job.document_id && <small>文档 ID {job.document_id}</small>}
      {error && (
        <div role="alert">
          {error}
          <button
            onClick={() => {
              setError("");
              setRetry((x) => x + 1);
            }}
          >
            重试
          </button>
        </div>
      )}
    </div>
  );
}
