import { useEffect, useState, type FormEvent } from "react";
import {
  ChevronDown,
  ChevronUp,
  FileText,
  FolderOpen,
  MessageSquareText,
  Upload,
} from "lucide-react";
import * as api from "../../api/client";
import { Dialog } from "../../components/Dialog";
import { Select } from "../../components/Select";

type T = api.Types;

const STATE_META: Record<
  T["DocumentVersion"]["state"],
  { label: string; tone: "neutral" | "info" | "success" | "warn" | "danger" }
> = {
  processing: { label: "解析中", tone: "info" },
  draft: { label: "草稿", tone: "warn" },
  published: { label: "已发布", tone: "success" },
  retired: { label: "已撤回", tone: "neutral" },
  failed: { label: "失败", tone: "danger" },
};

const FEEDBACK_STATE_META: Record<
  string,
  { label: string; tone: "warn" | "success" | "neutral" }
> = {
  open: { label: "待处理", tone: "warn" },
  resolved: { label: "已处理", tone: "success" },
  dismissed: { label: "无需修改", tone: "neutral" },
};

export default function KnowledgePanel({ onClose }: { onClose: () => void }) {
  const [tab, setTab] = useState<"versions" | "feedback">("versions");
  const [kbs, setKbs] = useState<T["KnowledgeBase"][]>([]);
  const [kbId, setKbId] = useState("");
  const [versions, setVersions] = useState<T["DocumentVersion"][]>([]);
  const [feedbacks, setFeedbacks] = useState<T["FeedbackItemResponse"][]>([]);
  const [stateFilter, setStateFilter] = useState<string>("");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [selectedFileName, setSelectedFileName] = useState("");
  const [loading, setLoading] = useState(false);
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
  const [retireTarget, setRetireTarget] = useState<T["DocumentVersion"]>();
  const [resolveTarget, setResolveTarget] = useState<{
    item: T["FeedbackItemResponse"];
    state: "resolved" | "dismissed";
    note: string;
  }>();

  useEffect(() => {
    api
      .listKnowledgeBases()
      .then((res) => {
        setKbs(res.items);
        if (res.items.length) setKbId(res.items[0].kb_id);
      })
      .catch((e) =>
        setError(e instanceof api.ApiError ? e.message : "加载知识库失败"),
      );
  }, []);

  async function reload(targetKb = kbId, targetTab = tab, filter = stateFilter) {
    if (!targetKb) return;
    setLoading(true);
    setError("");
    try {
      if (targetTab === "versions") {
        const res = await api.listDocumentVersions(targetKb, {
          state: (filter || undefined) as
            | T["DocumentVersion"]["state"]
            | undefined,
        });
        setVersions(res.items);
      } else {
        const res = await api.listFeedback(targetKb);
        setFeedbacks(res.items);
      }
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "读取数据失败");
    } finally {
      setLoading(false);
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
      const job = await api.uploadDocumentVersion(
        kbId,
        form,
        crypto.randomUUID(),
      );
      setNotice(`已提交导入任务（${job.job_id.slice(0, 8)}），正在解析…`);
      const done = await pollJob(job.job_id);
      if (done.state === "succeeded") {
        setNotice("文档已解析为草稿，请核对切片并配置发布策略。");
        formEl.reset();
        setSelectedFileName("");
        setUploadOpen(false);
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
      await api.replaceDocumentPolicy(
        policyEdit.version.version_id,
        policyEdit.version.revision,
        {
          reader_group_ids: readers,
          can_embed_externally: policyEdit.canEmbed,
          can_generate_externally: policyEdit.canGenerate,
        },
      );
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

  async function confirmRetire() {
    if (!retireTarget || busy) return;
    const target = retireTarget;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.retireDocumentVersion(target.version_id, target.revision);
      setRetireTarget(undefined);
      setNotice(`已撤回 ${target.document_no} ${target.version}。`);
      await reload();
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "撤回失败");
    } finally {
      setBusy(false);
    }
  }

  async function submitResolve(event: FormEvent) {
    event.preventDefault();
    if (!resolveTarget || busy) return;
    const trimmed = resolveTarget.note.trim();
    if (!trimmed) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api.resolveFeedback(
        resolveTarget.item.feedback_id,
        resolveTarget.item.revision,
        {
          state: resolveTarget.state,
          note: trimmed,
        },
      );
      setResolveTarget(undefined);
      setNotice(
        resolveTarget.state === "resolved"
          ? "反馈已标记为处理完成。"
          : "反馈已标记为无需修改。",
      );
      await reload(kbId, "feedback");
    } catch (e) {
      setError(e instanceof api.ApiError ? e.message : "更新反馈状态失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title="知识治理与反馈处理" close={onClose} wide>
      <div className="panelShell">
        <div className="panelHeaderBar">
          <Select
            className="kbSelect"
            value={kbId}
            onChange={(val) => {
              setKbId(val);
              setNotice("");
              setError("");
            }}
            ariaLabel="选择知识库"
            placeholder="请选择知识库"
            icon={<FolderOpen size={16} />}
            options={kbs.map((kb) => ({
              value: kb.kb_id,
              label: `${kb.name} (${kb.kb_id})`,
            }))}
          />
          <div className="morphTabs" role="tablist" aria-label="治理功能切换">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "versions"}
              className={tab === "versions" ? "active" : ""}
              onClick={() => {
                setTab("versions");
                setError("");
              }}
            >
              <FileText size={15} />
              <span>版本治理</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "feedback"}
              className={tab === "feedback" ? "active" : ""}
              onClick={() => {
                setTab("feedback");
                setError("");
              }}
            >
              <MessageSquareText size={15} />
              <span>答复反馈</span>
            </button>
          </div>
        </div>

        {error && (
          <div className="error alertError panelAlert" role="alert">
            {error}
          </div>
        )}
        {notice && (
          <div className="success panelAlert" role="status">
            {notice}
          </div>
        )}

        <div className="panelContent">
          {tab === "versions" ? (
            <div className="panelSection">
              <div className="kbToolbar">
                <div className="filterGroup">
                  <small>状态筛选</small>
                  <Select
                    size="sm"
                    value={stateFilter}
                    onChange={setStateFilter}
                    ariaLabel="筛选状态"
                    options={[
                      { value: "", label: "全部状态" },
                      { value: "draft", label: "草稿" },
                      { value: "published", label: "已发布" },
                      { value: "processing", label: "解析中" },
                      { value: "retired", label: "已撤回" },
                      { value: "failed", label: "失败" },
                    ]}
                  />
                </div>
                <button
                  type="button"
                  className={`btnSm${uploadOpen ? " activeBtn" : " primaryBtn"}`}
                  onClick={() => setUploadOpen((prev) => !prev)}
                >
                  <Upload size={14} />
                  <span>导入新版本</span>
                  {uploadOpen ? (
                    <ChevronUp size={14} />
                  ) : (
                    <ChevronDown size={14} />
                  )}
                </button>
              </div>

              {uploadOpen && (
                <form className="uploadCard" onSubmit={handleUpload}>
                  <div className="uploadCardHead">
                    <strong>导入新版本（DOCX，≤10 MiB）</strong>
                    <small>上传后解析为草稿，审核切片并发布后生效</small>
                  </div>
                  <label className="filePicker">
                    <Upload size={15} />
                    <span>
                      {selectedFileName || "点击选择 DOCX 文档文件（≤10 MiB）"}
                    </span>
                    <input
                      className="srOnly"
                      type="file"
                      name="file"
                      accept=".docx"
                      required
                      onChange={(e) =>
                        setSelectedFileName(e.target.files?.[0]?.name ?? "")
                      }
                    />
                  </label>
                  <div className="fieldGrid">
                    <input
                      className="compactInput"
                      name="document_no"
                      placeholder="文件编号（如 RLZY-2026-9901）"
                      required
                    />
                    <input
                      className="compactInput"
                      name="version"
                      placeholder="版本（如 V1.0）"
                      required
                    />
                  </div>
                  <input
                    className="compactInput"
                    name="title"
                    placeholder="文档标题"
                    required
                  />
                  <input
                    className="compactInput"
                    name="applicability"
                    placeholder="适用范围（如 全体员工）"
                    required
                  />
                  <div className="cardActions">
                    <button
                      type="button"
                      className="btnSm"
                      onClick={() => setUploadOpen(false)}
                    >
                      收起
                    </button>
                    <button
                      className="btnSm primaryBtn"
                      disabled={busy || !kbId}
                    >
                      {busy ? "正在上传解析…" : "上传并解析草稿"}
                    </button>
                  </div>
                </form>
              )}

              <div className="panelList">
                {loading && !versions.length && (
                  <p className="panelEmpty">正在加载版本列表…</p>
                )}
                {versions.map((v) => {
                  const meta = STATE_META[v.state];
                  return (
                    <div key={v.version_id} className="itemCard">
                      <div className="itemCardTop">
                        <div className="itemCardTitle">
                          <strong>
                            {v.document_no} · {v.version}
                          </strong>
                          <span className={`badge ${meta.tone}`}>
                            {meta.label}
                          </span>
                          <span className="badge neutral">r{v.revision}</span>
                        </div>
                      </div>
                      <div className="itemCardSub">{v.title}</div>
                      <small className="itemCardMeta">
                        生效读组：
                        {v.effective_policy.reader_group_ids.join(", ") || "无"}{" "}
                        ｜ 拟发布读组：
                        {v.policy.reader_group_ids.join(", ") || "无"}
                      </small>
                      <div className="cardActions">
                        {(v.state === "draft" || v.state === "published") && (
                          <>
                            <button
                              type="button"
                              className="btnSm"
                              onClick={() => void openEvidence(v)}
                            >
                              核对切片
                            </button>
                            <button
                              type="button"
                              className="btnSm"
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
                              className="btnSm primaryBtn"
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
                            className="btnSm dangerBtn"
                            disabled={busy}
                            onClick={() => setRetireTarget(v)}
                          >
                            撤回
                          </button>
                        )}
                      </div>
                    </div>
                  );
                })}
                {!loading && !versions.length && (
                  <p className="panelEmpty">当前筛选条件下暂无版本记录。</p>
                )}
              </div>
            </div>
          ) : (
            <div className="panelSection">
              <div className="panelList">
                {loading && !feedbacks.length && (
                  <p className="panelEmpty">正在加载答复反馈…</p>
                )}
                {feedbacks.map((f) => {
                  const st = FEEDBACK_STATE_META[f.state] ?? {
                    label: f.state,
                    tone: "neutral" as const,
                  };
                  return (
                    <div key={f.feedback_id} className="itemCard">
                      <div className="itemCardTop">
                        <div className="itemCardTitle">
                          <span
                            className={`badge ${f.rating === "helpful" ? "success" : "danger"}`}
                          >
                            {f.rating === "helpful" ? "有帮助" : "无帮助"}
                          </span>
                          <span className={`badge ${st.tone}`}>{st.label}</span>
                          <span className="badge neutral">
                            子答 #{f.part_no} · r{f.revision}
                          </span>
                        </div>
                      </div>
                      {f.summary && (
                        <p className="itemCardBody">
                          <strong>摘要：</strong>
                          {f.summary}
                        </p>
                      )}
                      {f.comment && (
                        <p className="itemCardBody">
                          <strong>评语：</strong>
                          {f.comment}
                        </p>
                      )}
                      {f.note && (
                        <small className="itemCardNote">
                          处理备注：{f.note}
                        </small>
                      )}
                      <small className="itemCardMeta">
                        关联版本：{f.version_ids.join(", ") || "无可读版本"}
                      </small>
                      {f.state === "open" && (
                        <div className="cardActions">
                          <button
                            type="button"
                            className="btnSm primaryBtn"
                            disabled={busy}
                            onClick={() =>
                              setResolveTarget({
                                item: f,
                                state: "resolved",
                                note: "已核对并处理",
                              })
                            }
                          >
                            标记已处理
                          </button>
                          <button
                            type="button"
                            className="btnSm"
                            disabled={busy}
                            onClick={() =>
                              setResolveTarget({
                                item: f,
                                state: "dismissed",
                                note: "经核对无需调整制度",
                              })
                            }
                          >
                            无需修改
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })}
                {!loading && !feedbacks.length && (
                  <p className="panelEmpty">当前知识库暂无答复反馈记录。</p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {evidenceFor && (
        <Dialog
          title={`切片核对 · ${evidenceFor.version.document_no} ${evidenceFor.version.version}`}
          close={() => setEvidenceFor(undefined)}
          wide
        >
          <div className="evidenceList">
            {evidenceFor.items.map((ev) => (
              <div key={ev.evidence_id} className="evidenceItem">
                <strong>{ev.location.label}</strong>
                <div className="text">{ev.original}</div>
              </div>
            ))}
            {!evidenceFor.items.length && (
              <p className="panelEmpty">该版本暂无可核对的切片记录。</p>
            )}
          </div>
        </Dialog>
      )}

      {policyEdit && (
        <Dialog
          title={`配置策略 · ${policyEdit.version.document_no} ${policyEdit.version.version}`}
          close={() => setPolicyEdit(undefined)}
        >
          <form className="adminForm" onSubmit={savePolicy}>
            <label htmlFor="policy-readers">
              阅读组（逗号分隔，如 employees, hr）
            </label>
            <div className="entry">
              <input
                id="policy-readers"
                value={policyEdit.readers}
                onChange={(e) =>
                  setPolicyEdit({ ...policyEdit, readers: e.target.value })
                }
                placeholder="留空表示无人可读"
              />
            </div>
            <label className="checkRow">
              <input
                type="checkbox"
                checked={policyEdit.canEmbed}
                onChange={(e) =>
                  setPolicyEdit({ ...policyEdit, canEmbed: e.target.checked })
                }
              />
              允许外部向量化
            </label>
            <label className="checkRow">
              <input
                type="checkbox"
                checked={policyEdit.canGenerate}
                onChange={(e) =>
                  setPolicyEdit({
                    ...policyEdit,
                    canGenerate: e.target.checked,
                  })
                }
              />
              允许外部生成回答
            </label>
            <div className="actions">
              <button type="button" onClick={() => setPolicyEdit(undefined)}>
                取消
              </button>
              <button className="primary" disabled={busy}>
                {busy ? "正在保存…" : "保存策略"}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {retireTarget && (
        <Dialog title="确认撤回版本" close={() => setRetireTarget(undefined)}>
          <p>
            确认撤回{" "}
            <strong>
              {retireTarget.document_no} {retireTarget.version}
            </strong>
            ？撤回后立即不可检索与回看原文。
          </p>
          <div className="actions">
            <button type="button" onClick={() => setRetireTarget(undefined)}>
              取消
            </button>
            <button
              type="button"
              className="btnSm dangerBtn"
              disabled={busy}
              onClick={() => void confirmRetire()}
            >
              {busy ? "正在撤回…" : "确认撤回"}
            </button>
          </div>
        </Dialog>
      )}

      {resolveTarget && (
        <Dialog
          title={
            resolveTarget.state === "resolved"
              ? "标记反馈为已处理"
              : "标记反馈为无需修改"
          }
          close={() => setResolveTarget(undefined)}
        >
          <form onSubmit={submitResolve}>
            <label htmlFor="resolve-note">处理说明</label>
            <textarea
              id="resolve-note"
              className="dialogTextarea"
              rows={3}
              required
              maxLength={500}
              value={resolveTarget.note}
              onChange={(e) =>
                setResolveTarget({ ...resolveTarget, note: e.target.value })
              }
              placeholder="请填写处理说明或核对结论…"
            />
            <div className="actions">
              <button type="button" onClick={() => setResolveTarget(undefined)}>
                取消
              </button>
              <button
                className="primary"
                disabled={busy || !resolveTarget.note.trim()}
              >
                {busy ? "正在提交…" : "确认提交"}
              </button>
            </div>
          </form>
        </Dialog>
      )}
    </Dialog>
  );
}
