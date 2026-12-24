/* ==========================================================================
   文档维护、策略配置、上传、索引重建与任务轮询
   ========================================================================== */

import {
  ROLE_LABELS,
  DEPT_LABELS,
  STATE_LABELS,
  JOB_STATE_LABELS,
  state,
  els,
  el,
  clearNode,
  showToast,
  formatErrorText,
} from './shared.js';
import { apiFetch } from './http.js';

export async function loadAdminDocuments() {
  clearNode(els.docsTbody);
  const loadingTr = el('tr');
  const loadingTd = el('td', 'table-empty', '正在加载文档列表…');
  loadingTd.colSpan = 6;
  loadingTr.appendChild(loadingTd);
  els.docsTbody.appendChild(loadingTr);

  try {
    const { data } = await apiFetch('/admin/documents', { method: 'GET' });
    state.documents = Array.isArray(data) ? data : [];
    renderDocumentsTable();
  } catch (err) {
    if (err.status === 401) return;
    clearNode(els.docsTbody);
    const tr = el('tr');
    const td = el('td', 'table-empty', err.message || '加载文档失败');
    td.colSpan = 6;
    tr.appendChild(td);
    els.docsTbody.appendChild(tr);
  }
}

export function renderDocumentsTable() {
  const deptFilter = els.filterDept.value;
  const stateFilter = els.filterState.value;
  const kw = els.filterKeyword.value.trim().toLowerCase();

  const filtered = state.documents.filter((doc) => {
    if (deptFilter !== 'all' && doc.department !== deptFilter) return false;
    if (stateFilter !== 'all' && doc.state !== stateFilter) return false;
    if (kw) {
      const hay = `${doc.document_no} ${doc.title} ${doc.version}`.toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });

  els.docCountBadge.textContent = `${filtered.length} / ${state.documents.length} 份`;
  clearNode(els.docsTbody);

  if (filtered.length === 0) {
    const tr = el('tr');
    const td = el('td', 'table-empty', '当前筛选条件下暂无文档');
    td.colSpan = 6;
    tr.appendChild(td);
    els.docsTbody.appendChild(tr);
    return;
  }

  for (const doc of filtered) {
    const tr = el('tr');

    // 1. Doc no & title
    const tdTitle = el('td');
    tdTitle.appendChild(el('div', 'doc-no-cell', doc.document_no));
    tdTitle.appendChild(el('div', 'doc-title-cell', doc.title));
    tr.appendChild(tdTitle);

    // 2. Dept & version
    const tdDept = el('td');
    tdDept.appendChild(el('div', null, DEPT_LABELS[doc.department] || doc.department));
    tdDept.appendChild(el('div', 'source-loc mono', `${doc.version} · ${doc.document_id}`));
    tr.appendChild(tdDept);

    // 3. State
    const tdState = el('td');
    const stateCls =
      doc.state === 'active'
        ? 'badge badge-teal'
        : doc.state === 'pending'
        ? 'badge badge-amber'
        : 'badge badge-neutral';
    tdState.appendChild(el('span', stateCls, STATE_LABELS[doc.state] || doc.state));
    tr.appendChild(tdState);

    // 4. Roles
    const tdRoles = el('td');
    const rolesWrap = el('div', 'pill-list');
    const roles = doc.policy && Array.isArray(doc.policy.roles) ? doc.policy.roles : [];
    if (roles.length === 0) {
      rolesWrap.appendChild(el('span', 'badge badge-red', '禁止阅读'));
    } else {
      for (const r of roles) {
        rolesWrap.appendChild(el('span', 'badge badge-blue', ROLE_LABELS[r] || r));
      }
    }
    tdRoles.appendChild(rolesWrap);
    tr.appendChild(tdRoles);

    // 5. Outbound policy
    const tdOut = el('td');
    const outWrap = el('div', 'pill-list');
    const allowEmb = Boolean(doc.policy && doc.policy.allow_embedding);
    const allowGen = Boolean(doc.policy && doc.policy.allow_generation);
    outWrap.appendChild(
      el('span', allowEmb ? 'badge badge-teal' : 'badge badge-neutral', allowEmb ? '向量：允许' : '向量：关闭')
    );
    outWrap.appendChild(
      el('span', allowGen ? 'badge badge-teal' : 'badge badge-neutral', allowGen ? '生成：允许' : '生成：关闭')
    );
    tdOut.appendChild(outWrap);
    tr.appendChild(tdOut);

    // 6. Actions
    const tdAct = el('td', 'col-actions');
    const grp = el('div', 'action-group');

    const policyBtn = el('button', 'btn btn-outline btn-xs', '配置策略');
    policyBtn.type = 'button';
    policyBtn.disabled = doc.state === 'withdrawn';
    policyBtn.addEventListener('click', () => openPolicyModal(doc));

    const withdrawBtn = el('button', 'btn btn-danger-ghost btn-xs', '撤回');
    withdrawBtn.type = 'button';
    withdrawBtn.disabled = doc.state === 'withdrawn';
    withdrawBtn.addEventListener('click', () => handleWithdrawDocument(doc));

    grp.append(policyBtn, withdrawBtn);
    tdAct.appendChild(grp);
    tr.appendChild(tdAct);

    els.docsTbody.appendChild(tr);
  }
}

export function openPolicyModal(doc) {
  els.policyDocId.value = doc.document_id;
  els.policyModalSub.textContent = `${doc.document_no} · ${doc.title} (${doc.version})`;
  els.policyError.classList.add('hidden');

  const roles = (doc.policy && doc.policy.roles) || [];
  document.querySelectorAll('input[name="policy-role"]').forEach((cb) => {
    cb.checked = roles.includes(cb.value);
  });
  els.policyAllowEmbedding.checked = Boolean(doc.policy && doc.policy.allow_embedding);
  els.policyAllowGeneration.checked = Boolean(doc.policy && doc.policy.allow_generation);

  els.policyModal.classList.remove('hidden');
}

export async function handlePolicySubmit(e) {
  e.preventDefault();
  const docId = els.policyDocId.value;
  if (!docId) return;

  const roles = [];
  document.querySelectorAll('input[name="policy-role"]:checked').forEach((cb) => {
    roles.push(cb.value);
  });

  const body = {
    roles,
    allow_embedding: els.policyAllowEmbedding.checked,
    allow_generation: els.policyAllowGeneration.checked,
  };

  els.policyError.classList.add('hidden');
  els.policySubmit.disabled = true;

  try {
    const { data } = await apiFetch(`/admin/documents/${encodeURIComponent(docId)}/policy`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });

    const idx = state.documents.findIndex((d) => d.document_id === docId);
    if (idx !== -1) state.documents[idx] = data;
    renderDocumentsTable();
    els.policyModal.classList.add('hidden');
    showToast('策略已保存（放宽或开启外发需重建对应部门索引生效）', 'success');
  } catch (err) {
    if (err.status === 401) return;
    els.policyError.textContent = err.message || '保存策略失败';
    els.policyError.classList.remove('hidden');
  } finally {
    els.policySubmit.disabled = false;
  }
}

export async function handleWithdrawDocument(doc) {
  const ok = window.confirm(
    `确认立即撤回文档「${doc.title}」（${doc.document_no} / ${doc.version}）？\n撤回后将立即拦截新问题、生成与旧引用，且不会自动恢复更早版本。`
  );
  if (!ok) return;

  try {
    await apiFetch(`/admin/documents/${encodeURIComponent(doc.document_id)}`, {
      method: 'DELETE',
    });
    showToast(`已立即撤回 ${doc.document_no} (${doc.version})`, 'success');
    loadAdminDocuments();
  } catch (err) {
    if (err.status === 401) return;
    showToast(err.message || '撤回失败', 'error');
  }
}

export async function handleUploadSubmit(e) {
  e.preventDefault();
  els.uploadError.classList.add('hidden');

  const file = els.uploadFile.files && els.uploadFile.files[0];
  const department = els.uploadDept.value;
  const documentNo = els.uploadDocNo.value.trim();
  const version = els.uploadVersion.value.trim();

  if (!file || !documentNo || !version) {
    els.uploadError.textContent = '请完整填写部门、编号、版本号并选择 .docx 文件';
    els.uploadError.classList.remove('hidden');
    return;
  }

  if (!file.name.toLowerCase().endsWith('.docx')) {
    els.uploadError.textContent = '仅支持上传单个 .docx 格式的 Word 文件';
    els.uploadError.classList.remove('hidden');
    return;
  }

  const formData = new FormData();
  formData.append('file', file);
  formData.append('department', department);
  formData.append('document_no', documentNo);
  formData.append('version', version);

  els.uploadSubmit.disabled = true;
  try {
    const { data } = await apiFetch('/admin/documents', {
      method: 'POST',
      body: formData,
    });
    els.uploadForm.reset();
    showToast(`已受理上传任务 ${data.job_id}`, 'success');
    trackJob(data, `上传 ${documentNo} (${version})`);
  } catch (err) {
    if (err.status === 401) return;
    els.uploadError.textContent = err.message || '上传失败';
    els.uploadError.classList.remove('hidden');
  } finally {
    els.uploadSubmit.disabled = false;
  }
}

export async function handleRebuild(department) {
  const deptName = DEPT_LABELS[department] || department;
  const ok = window.confirm(`确认重建「${deptName}」的 BM25 与 Chroma 双路索引？`);
  if (!ok) return;

  try {
    const { data } = await apiFetch('/admin/rebuild', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ department }),
    });
    showToast(`已受理${deptName}重建任务 ${data.job_id}`, 'success');
    trackJob(data, `重建索引 · ${deptName}`);
  } catch (err) {
    if (err.status === 401) return;
    showToast(err.message || '提交重建失败', 'error');
  }
}

export async function handleManualJobLookup(e) {
  e.preventDefault();
  const jobId = els.jobLookupInput.value.trim();
  if (!jobId) return;

  try {
    const { data } = await apiFetch(`/admin/jobs/${encodeURIComponent(jobId)}`, {
      method: 'GET',
    });
    els.jobLookupInput.value = '';
    trackJob(data, '手动查询任务');
  } catch (err) {
    if (err.status === 401) return;
    showToast(err.message || '查询任务失败', 'error');
  }
}

export function trackJob(job, typeLabel) {
  const existing = state.jobs.get(job.job_id);
  if (existing && existing.timer) {
    window.clearTimeout(existing.timer);
  }
  const entry = {
    job,
    typeLabel: existing ? existing.typeLabel : typeLabel,
    timer: null,
  };
  state.jobs.set(job.job_id, entry);
  renderJobsList();

  if (job.state === 'queued' || job.state === 'running') {
    entry.timer = window.setTimeout(() => pollJob(job.job_id), 1500);
  }
}

async function pollJob(jobId) {
  const entry = state.jobs.get(jobId);
  if (!entry || !state.user) return;

  try {
    const { data } = await apiFetch(`/admin/jobs/${encodeURIComponent(jobId)}`, {
      method: 'GET',
    });
    entry.job = data;
    entry.timer = null;
    renderJobsList();

    if (data.state === 'queued' || data.state === 'running') {
      entry.timer = window.setTimeout(() => pollJob(jobId), 1500);
    } else if (data.state === 'succeeded') {
      showToast(`${entry.typeLabel}已完成`, 'success');
      if (state.activeTab === 'admin') {
        loadAdminDocuments();
      }
    } else if (data.state === 'failed') {
      showToast(`${entry.typeLabel}失败：${formatErrorText(data.error, '未知错误')}`, 'error');
    }
  } catch (err) {
    if (err.status === 401) return;
    entry.timer = null;
    showToast(`轮询任务 ${jobId} 失败：${err.message}`, 'warn');
  }
}

export function renderJobsList() {
  clearNode(els.jobsList);
  const entries = Array.from(state.jobs.values()).reverse();
  if (entries.length === 0) {
    els.jobsList.appendChild(el('p', 'muted-empty', '暂无进行中或近期任务'));
    return;
  }

  for (const entry of entries) {
    const { job, typeLabel } = entry;
    const item = el('div', 'job-item');

    const top = el('div', 'job-item-top');
    top.appendChild(el('span', 'job-id', `${typeLabel} · ${job.job_id}`));

    const stCls =
      job.state === 'succeeded'
        ? 'badge badge-teal'
        : job.state === 'failed'
        ? 'badge badge-red'
        : 'badge badge-amber';
    top.appendChild(el('span', stCls, JOB_STATE_LABELS[job.state] || job.state));
    item.appendChild(top);

    const details = [];
    if (job.document_id) details.push(`文档 ID：${job.document_id}`);
    if (job.batch_id) details.push(`新批次：${job.batch_id}`);
    if (job.error) details.push(`错误：${formatErrorText(job.error, '执行失败')}`);
    if (details.length > 0) {
      item.appendChild(el('div', 'job-meta mono', details.join(' | ')));
    }

    els.jobsList.appendChild(item);
  }
}
