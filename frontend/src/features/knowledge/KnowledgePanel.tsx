import { useEffect, useState, type FormEvent } from "react";
import * as api from "../../api/client";
import { Dialog } from "../../components/Dialog";

type T = api.Types;

const STATE_LABELS: Record<T["DocumentVersion"]["state"], string> = {
  processing: "解析中",
  draft: "草稿",
  published: "已发布",
  retired: "已撤回",
  failed: "失败",
};

export default function KnowledgePanel({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<"versions" | "feedback">("versions");
  const [kbs, setKbs] = useState<T["KnowledgeBase"][]>([]);
  const [kbId, setKbId] = useState("");
  const [versions, setVersions] = useState<T["DocumentVersion"][]>([]);
  const [feedbacks, setFeedbacks] = useState<T["FeedbackItemResponse"][]>([]);
  const [stateFilter, setStateFilter] = useState<string>("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const [evidenceFor, setEvidenceFor] = useState<{
    version: T["DocumentVersion"];
    items: T["Evidence"][];
  }>();
  const [policyEdit, setPolicyEdit] = useState<{
    version: T["DocumentVersion"];
    readers: string;
    canEmbed: boolean;
    canGenerate: boolean;
  }>();

  useEffect(() => {
    api
      .listKnowledgeBases()
      .then((res) => {
        setKbs(res.items);
        if (res.items.length) setKbId(res.items[0].kb_id);
      })
      .catch((e) => setError(e instanceof api.ApiError ? e.message : "加载知识库失败"));
  }, []);

  async function reload(targetKb = kbId, targetTab = tab, filter = stateFilter) {
    if (!targetKb) return;
    setError("");
    try {
      if (targetTab === "versions") {
        const res = await api.listDocumentVersions(targetKb, {
          state: (filter || undefined) as T["DocumentVersion"]["state"] | undefined,
        });
        setVersions(res.items);
      } else {
        const res = await api.listFeedback(targetKb);
        setFeedbacks(res.items);
      }
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "读取数据失败");
    }
  }

  useEffect(() => {
    void reload(kbId, tab, stateFilter);
  }, [kbId, tab, stateFilter]);

  async function pollJob(jobId: string): Promise<T["IndexJob"]> {
    for (let i = 0; i < 60; i++) {
      const job = await api.getIndexJob(jobId);
      if (job.state === "succeeded" || job.state === "failed") return job;
      await new Promise((r) => setTimeout(r, 300));
    }
    throw new Error("后台任务超时，请稍后刷新查看");
  }

  async function handleUpload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!kbId) return;
    const formEl = event.currentTarget;
    const form = new FormData(formEl);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const job = await api.uploadDocumentVersion(kbId, form, crypto.randomUUID());
      setNotice(`已提交导入任务（${job.job_id.slice(0, 8)}），正在解析…`);
      const done = await pollJob(job.job_id);
      if (done.state === "succeeded") {
        setNotice("文档已解析为草稿，请核对切片并配置发布策略。");
        formEl.reset();
      } else {
        setError(done.error?.message ?? "文档导入失败");
      }
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : "上传失败");
    } finally {
      setBusy(false);
    }
  }

  async function openEvidence(ver: T["DocumentVersion"]) {
    setError("");
    try {
      const res = await api.listVersionEvidence(ver.version_id);
      setEvidenceFor({ version: ver, items: res.items });
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "无法读取切片内容");
    }
  }

  async function savePolicy(event: FormEvent) {
    event.preventDefault();
    if (!policyEdit) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const readers = policyEdit.readers
        .split(/[,，\s]+/)
        .map((x) => x.trim())
        .filter(Boolean);
      await api.replaceDocumentPolicy(policyEdit.version.version_id, policyEdit.version.revision, {
        reader_group_ids: readers,
        can_embed_externally: policyEdit.canEmbed,
        can_generate_externally: policyEdit.canGenerate,
      });
      setPolicyEdit(undefined);
      setNotice("策略已更新（收权立即生效，放宽需发布后生效）。");
      await reload();
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "更新策略失败");
    } finally {
      setBusy(false);
    }
  }

  async function handlePublish(ver: T["DocumentVersion"]) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const job = await api.publishDocumentVersion(
        ver.version_id,
        ver.revision,
        crypto.randomUUID(),
      );
      setNotice("发布任务已入队，正在构建索引并原子切换…");
      const done = await pollJob(job.job_id);
      if (done.state === "succeeded") {
        setNotice(`版本 ${ver.document_no} ${ver.version} 已发布生效。`);
      } else {
        setError(done.error?.message ?? "发布失败，原生效版本已保留");
      }
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : "发布失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleRetire(ver: T["DocumentVersion"]) {
    if (!window.confirm(`确认撤回 ${ver.document_no} ${ver.version}？撤回后立即不可检索与回看。`)) {
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.retireDocumentVersion(ver.version_id, ver.revision);
      setNotice(`已撤回 ${ver.document_no} ${ver.version}。`);
      await reload();
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "撤回失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleResolve(
    item: T["FeedbackItemResponse"],
    state: "resolved" | "dismissed",
  ) {
    const note = window.prompt(
      state === "resolved" ? "请输入处理说明（如已更新版本）：" : "请输入驳回/忽略说明：",
      state === "resolved" ? "已核对并处理" : "经核对无需调整制度",
    );
    if (!note || !note.trim()) return;
    setBusy(true);
    setError("");
    try {
      await api.resolveFeedback(item.feedback_id, item.revision, {
        state,
        note: note.trim(),
      });
      await reload(kbId, "feedback");
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "更新反馈状态失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="知识治理与反馈处理" close={onClose}>
      <div style={{ display: "flex", gap: 8, marginBottom: 12, alignItems: "center" }}>
        <select value={kbId} onChange={(e) => setKbId(e.target.value)} aria-label="选择知识库">
          {kbs.map((kb) => (
            <option key={kb.kb_id} value={kb.kb_id}>
              {kb.name} ({kb.kb_id})
            </option>
          ))}
        </select>
        <button
          type="button"
          className={tab === "versions" ? "primary" : ""}
          onClick={() => setTab("versions")}
        >
          版本治理
        </button>
        <button
          type="button"
          className={tab === "feedback" ? "primary" : ""}
          onClick={() => setTab("feedback")}
        >
          答复反馈
        </button>
      </div>

      {error && (
        <div className="error" role="alert" style={{ marginBottom: 8 }}>
          {error}
        </div>
      )}
      {notice && (
        <div className="success" role="status" style={{ marginBottom: 8 }}>
          {notice}
        </div>
      )}

      {tab === "versions" ? (
        <div>
          <form
            onSubmit={handleUpload}
            style={{
              display: "grid",
              gap: 6,
              padding: 10,
              border: "1px solid var(--line, #e2e8f0)",
              borderRadius: 8,
              marginBottom: 12,
            }}
          >
            <strong>导入新版本（DOCX，≤10 MiB）</strong>
            <input type="file" name="file" accept=".docx" required />
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 6 }}>
              <input name="document_no" placeholder="文件编号（如 RLZY-2026-9901）" required />
              <input name="version" placeholder="版本（如 V1.0）" required />
            </div>
            <input name="title" placeholder="文档标题" required />
            <input name="applicability" placeholder="适用范围（如 全体员工）" required />
            <button className="primary" disabled={busy || !kbId}>
              上传并解析草稿
            </button>
          </form>

          <div style={{ marginBottom: 8, display: "flex", gap: 8, alignItems: "center" }}>
            <small>状态筛选：</small>
            <select
              value={stateFilter}
              onChange={(e) => setStateFilter(e.target.value)}
              aria-label="筛选状态"
            >
              <option value="">全部</option>
              <option value="draft">草稿</option>
              <option value="published">已发布</option>
              <option value="processing">解析中</option>
              <option value="retired">已撤回</option>
              <option value="failed">失败</option>
            </select>
          </div>

          <div style={{ maxHeight: 320, overflow: "auto", display: "grid", gap: 8 }}>
            {versions.map((v) => (
              <div
                key={v.version_id}
                style={{
                  border: "1px solid var(--line, #e2e8f0)",
                  borderRadius: 8,
                  padding: 10,
                  fontSize: 13,
                }}
              >
                <div>
                  <strong>
                    {v.document_no} · {v.version}
                  </strong>{" "}
                  [{STATE_LABELS[v.state]}] (r{v.revision})
                </div>
                <div>{v.title}</div>
                <small style={{ display: "block", opacity: 0.8 }}>
                  生效读组：{v.effective_policy.reader_group_ids.join(", ") || "无"} ｜ 拟发布读组：
                  {v.policy.reader_group_ids.join(", ") || "无"}
                </small>
                <div style={{ display: "flex", gap: 6, marginTop: 6, flexWrap: "wrap" }}>
                  {(v.state === "draft" || v.state === "published") && (
                    <>
                      <button type="button" onClick={() => void openEvidence(v)}>
                        核对切片
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          setPolicyEdit({
                            version: v,
                            readers: v.policy.reader_group_ids.join(", "),
                            canEmbed: v.policy.can_embed_externally,
                            canGenerate: v.policy.can_generate_externally,
                          })
                        }
                      >
                        配置策略
                      </button>
                      <button
                        type="button"
                        className="primary"
                        disabled={busy}
                        onClick={() => void handlePublish(v)}
                      >
                        发布
                      </button>
                    </>
                  )}
                  {v.state !== "retired" && (
                    <button
                      type="button"
                      className="danger"
                      disabled={busy}
                      onClick={() => void handleRetire(v)}
                    >
                      撤回
                    </button>
                  )}
                </div>
              </div>
            ))}
            {!versions.length && <small>当前筛选条件下暂无版本记录。</small>}
          </div>
        </div>
      ) : (
        <div style={{ maxHeight: 420, overflow: "auto", display: "grid", gap: 8 }}>
          {feedbacks.map((f) => (
            <div
              key={f.feedback_id}
              style={{
                border: "1px solid var(--line, #e2e8f0)",
                borderRadius: 8,
                padding: 10,
                fontSize: 13,
              }}
            >
              <div>
                <strong>{f.rating === "helpful" ? "有帮助" : "无帮助"}</strong> · 状态：{f.state}{" "}
                · 子答 #{f.part_no} (r{f.revision})
              </div>
              {f.summary && <p style={{ margin: "4px 0" }}>摘要：{f.summary}</p>}
              {f.comment && <p style={{ margin: "4px 0" }}>评语：{f.comment}</p>}
              {f.note && <small style={{ display: "block" }}>处理备注：{f.note}</small>}
              <small style={{ display: "block", opacity: 0.75 }}>
                关联版本：{f.version_ids.join(", ") || "无可读版本"}
              </small>
              {f.state === "open" && (
                <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => void handleResolve(f, "resolved")}
                  >
                    标记已处理
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleResolve(f, "dismissed")}
                  >
                    无需修改
                  </button>
                </div>
              )}
            </div>
          ))}
          {!feedbacks.length && <small>当前知识库暂无待处理反馈。</small>}
        </div>
      )}

      {evidenceFor && (
        <Dialog
          title={`切片核对 · ${evidenceFor.version.document_no} ${evidenceFor.version.version}`}
          close={() => setEvidenceFor(undefined)}
        >
          <div style={{ maxHeight: 360, overflow: "auto", display: "grid", gap: 8 }}>
            {evidenceFor.items.map((ev) => (
              <div
                key={ev.evidence_id}
                style={{
                  borderBottom: "1px solid var(--line, #e2e8f0)",
                  paddingBottom: 6,
                  fontSize: 13,
                }}
              >
                <strong>{ev.location.label}</strong>
                <div style={{ whiteSpace: "pre-wrap" }}>{ev.original}</div>
              </div>
            ))}
          </div>
        </Dialog>
      )}

      {policyEdit && (
        <Dialog
          title={`配置策略 · ${policyEdit.version.document_no} ${policyEdit.version.version}`}
          close={() => setPolicyEdit(undefined)}
        >
          <form onSubmit={savePolicy} style={{ display: "grid", gap: 10 }}>
            <label>
              阅读组（逗号分隔，如 employees, hr）
              <input
                value={policyEdit.readers}
                onChange={(e) => setPolicyEdit({ ...policyEdit, readers: e.target.value })}
                placeholder="留空表示无人可读"
              />
            </label>
            <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <input
                type="checkbox"
                checked={policyEdit.canEmbed}
                onChange={(e) => setPolicyEdit({ ...policyEdit, canEmbed: e.target.checked })}
              />
              允许外部向量化
            </label>
            <label style={{ display: "flex", gap: 6, alignItems: "center" }}>
              <input
                type="checkbox"
                checked={policyEdit.canGenerate}
                onChange={(e) => setPolicyEdit({ ...policyEdit, canGenerate: e.target.checked })}
              />
              允许外部生成回答
            </label>
            <button className="primary" disabled={busy}>
              保存策略
            </button>
          </form>
        </Dialog>
      )}
    </Dialog>
  );
}
