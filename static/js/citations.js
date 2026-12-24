/* ==========================================================================
   授权原文预览与本轮检索排名追踪
   ========================================================================== */

import {
  DEPT_LABELS,
  MODE_LABELS,
  els,
  el,
  clearNode,
  showToast,
  buildDegradationBanner,
  modeBadgeClass,
} from './shared.js';
import { apiFetch } from './http.js';

// ==================== Source Preview Drawer ====================
export function parsePipeTable(text) {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0);
  if (lines.length < 2) return null;

  const pipeLines = lines.filter((l) => l.includes('|'));
  if (pipeLines.length < 2) return null;

  const rows = lines.map((line) =>
    line
      .replace(/^\|/, '')
      .replace(/\|$/, '')
      .split('|')
      .map((cell) => cell.trim())
  );

  const colCount = rows[0].length;
  if (colCount < 2) return null;

  // Filter out markdown separator row like --- | ---
  const bodyRows = rows.slice(1).filter((r) => !r.every((c) => /^:?-{2,}:?$/.test(c)));
  if (bodyRows.length === 0) return null;

  return { headers: rows[0], rows: bodyRows };
}

export function closeSourcePreview() {
  els.previewDrawer.classList.add('hidden');
  clearNode(els.previewBody);
}

export async function openSourcePreview(sourceId) {
  els.previewDrawer.classList.remove('hidden');
  els.previewSubtitle.textContent = '正在校验权限并读取原文…';
  clearNode(els.previewBody);
  els.previewBody.appendChild(el('div', 'muted-empty', '加载中…'));

  try {
    const { data } = await apiFetch(`/sources/${encodeURIComponent(sourceId)}`, {
      method: 'GET',
    });
    renderSourcePreview(data);
  } catch (err) {
    if (err.status === 401) return;
    if (err.status === 404) {
      closeSourcePreview();
      showToast('该引用已失效、被撤回或当前账号无权查看', 'warn');
      return;
    }
    els.previewSubtitle.textContent = '读取失败';
    clearNode(els.previewBody);
    els.previewBody.appendChild(el('div', 'error-banner', err.message || '无法加载原文'));
  }
}

export function renderSourcePreview(preview) {
  clearNode(els.previewBody);
  const src = preview.source;
  els.previewSubtitle.textContent = `${src.document_no} · 实时鉴权通过`;

  const meta = el('div', 'preview-meta');
  const items = [
    { k: '文档标题', v: src.title, full: true },
    { k: '文档编号', v: src.document_no },
    { k: '所属部门', v: DEPT_LABELS[src.department] || src.department },
    { k: '版本', v: src.version },
    { k: '章节定位', v: `${src.chapter} · ${src.location}` },
  ];

  for (const it of items) {
    const box = el('div', it.full ? 'meta-item full' : 'meta-item');
    box.appendChild(el('span', 'meta-k', it.k));
    box.appendChild(el('span', 'meta-v', it.v));
    meta.appendChild(box);
  }
  els.previewBody.appendChild(meta);

  const origBox = el('div', 'original-box');
  origBox.appendChild(el('div', 'original-box-head', '授权原文内容'));

  const parsedTable = parsePipeTable(preview.original || '');
  if (parsedTable) {
    const wrap = el('div', 'original-table-wrap');
    const table = el('table', 'original-table');
    const thead = el('thead');
    const trHead = el('tr');
    for (const h of parsedTable.headers) {
      trHead.appendChild(el('th', null, h));
    }
    thead.appendChild(trHead);

    const tbody = el('tbody');
    for (const rowCells of parsedTable.rows) {
      const tr = el('tr');
      for (let i = 0; i < parsedTable.headers.length; i += 1) {
        tr.appendChild(el('td', null, rowCells[i] ?? ''));
      }
      tbody.appendChild(tr);
    }

    table.append(thead, tbody);
    wrap.appendChild(table);
    origBox.appendChild(wrap);
  } else {
    origBox.appendChild(el('div', 'original-prose', preview.original || ''));
  }

  els.previewBody.appendChild(origBox);
}

// ==================== Turn Trace Modal ====================
export async function openTurnTrace(turnId) {
  els.traceModal.classList.remove('hidden');
  els.traceModalSub.textContent = `轮次 ${turnId} · 正在读取两路检索排名…`;
  clearNode(els.traceModalBody);
  els.traceModalBody.appendChild(el('div', 'muted-empty', '加载中…'));

  try {
    const { data } = await apiFetch(`/turns/${encodeURIComponent(turnId)}/trace`, {
      method: 'GET',
    });
    renderTraceModal(data);
  } catch (err) {
    if (err.status === 401) return;
    clearNode(els.traceModalBody);
    let msg = err.message || '无法加载检索记录';
    if (err.status === 403) msg = '当前账号没有 trace 检索追踪权限。';
    if (err.status === 404) msg = '该轮检索记录不存在，或部分候选已失去访问权限。';
    if (err.status === 409) msg = '本轮问答仍在进行中，请完成后再查看排名。';
    els.traceModalSub.textContent = `轮次 ${turnId}`;
    els.traceModalBody.appendChild(el('div', 'error-banner', msg));
  }
}

export function renderTraceModal(trace) {
  clearNode(els.traceModalBody);
  els.traceModalSub.textContent = `轮次 ${trace.turn_id} · 两路各取前 10，RRF 融合取前 3`;

  if (!Array.isArray(trace.parts) || trace.parts.length === 0) {
    els.traceModalBody.appendChild(el('div', 'muted-empty', '本轮无检索记录'));
    return;
  }

  for (const part of trace.parts) {
    const card = el('div', 'trace-part');
    const head = el('div', 'trace-part-head');
    const metaRow = el('div', 'trace-meta-row');

    metaRow.appendChild(el('span', 'part-index', `子问题 ${part.part}`));
    metaRow.appendChild(el('span', modeBadgeClass(part.mode), MODE_LABELS[part.mode] || part.mode));

    const depts = (part.departments || []).map((d) => DEPT_LABELS[d] || d).join('、') || '无';
    metaRow.appendChild(el('span', 'badge badge-neutral', `库：${depts}`));

    const batches = (part.batches || []).join(', ') || '无';
    metaRow.appendChild(el('span', 'badge badge-neutral mono', `批次：${batches}`));

    head.appendChild(metaRow);
    card.appendChild(head);

    const degrade = buildDegradationBanner(part.mode, part.reasons, null);
    if (degrade) {
      degrade.style.margin = '10px 14px 0';
      card.appendChild(degrade);
    }

    const tblWrap = el('div', 'original-table-wrap');
    const table = el('table', 'data-table');
    const thead = el('thead');
    const hr = el('tr');
    for (const h of ['片段 ID', 'BM25 名次', '向量名次', '融合名次', 'RRF 得分', '是否引用']) {
      hr.appendChild(el('th', null, h));
    }
    thead.appendChild(hr);

    const tbody = el('tbody');
    if (!Array.isArray(part.hits) || part.hits.length === 0) {
      const tr = el('tr');
      const td = el('td', 'table-empty', '无命中片段');
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
    } else {
      for (const hit of part.hits) {
        const tr = el('tr');
        tr.appendChild(el('td', 'mono', hit.chunk_id));
        tr.appendChild(el('td', 'mono', hit.bm25_rank !== undefined ? `#${hit.bm25_rank}` : '—'));
        tr.appendChild(el('td', 'mono', hit.vector_rank !== undefined ? `#${hit.vector_rank}` : '—'));
        tr.appendChild(el('td', 'mono', hit.fused_rank !== undefined ? `Top ${hit.fused_rank}` : '—'));
        tr.appendChild(el('td', 'mono', typeof hit.rrf === 'number' ? hit.rrf.toFixed(6) : '—'));

        const citedTd = el('td');
        citedTd.appendChild(
          el('span', hit.cited ? 'badge badge-teal' : 'badge badge-neutral', hit.cited ? '已引用' : '未引用')
        );
        tr.appendChild(citedTd);
        tbody.appendChild(tr);
      }
    }

    table.append(thead, tbody);
    tblWrap.appendChild(table);
    card.appendChild(tblWrap);
    els.traceModalBody.appendChild(card);
  }
}
