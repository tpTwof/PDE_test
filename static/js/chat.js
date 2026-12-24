/* ==========================================================================
   知识问答与流式渲染
   ========================================================================== */

import {
  DEPT_LABELS,
  MODE_LABELS,
  STATUS_LABELS,
  state,
  els,
  el,
  clearNode,
  showToast,
  formatErrorText,
  hasPermission,
  buildDegradationBanner,
  statusBadgeClass,
  modeBadgeClass,
} from './shared.js';
import { streamChatRequest } from './http.js';
import { openSourcePreview, openTurnTrace } from './citations.js';

export function updateConversationIndicator() {
  if (state.conversationId) {
    els.convIndicator.textContent = `连续对话中 · ${state.conversationId}`;
    els.convIndicator.classList.add('active-conv');
  } else {
    els.convIndicator.textContent = '新对话';
    els.convIndicator.classList.remove('active-conv');
  }
}

export function updateCharCount() {
  const len = els.questionInput.value.trim().length;
  els.charCount.textContent = `${len} / 2000`;
}

export function autoResizeTextarea() {
  els.questionInput.style.height = 'auto';
  els.questionInput.style.height = `${Math.min(els.questionInput.scrollHeight, 140)}px`;
}

export function setSendingState(isSending) {
  state.streaming = isSending;
  els.sendBtn.disabled = isSending;
  els.newChatBtn.disabled = isSending;
}

export function scrollChatToBottom() {
  els.chatScroll.scrollTop = els.chatScroll.scrollHeight;
}

export function startNewConversation() {
  if (state.streaming) return;
  state.conversationId = null;
  clearNode(els.messagesList);
  els.chatWelcome.classList.remove('hidden');
  els.followupBar.classList.add('hidden');
  els.previewDrawer.classList.add('hidden');
  clearNode(els.previewBody);
  updateConversationIndicator();
  els.questionInput.focus();
}

function appendUserMessage(text) {
  els.chatWelcome.classList.add('hidden');
  const row = el('div', 'msg-row user');
  row.appendChild(el('div', 'msg-bubble-user', text));
  els.messagesList.appendChild(row);
  scrollChatToBottom();
}

function createAssistantTurnCard() {
  const row = el('div', 'msg-row assistant');
  const card = el('div', 'msg-card-assistant');

  const head = el('div', 'assistant-head');
  const idGroup = el('div', 'assistant-id');
  const dot = el('span', 'assistant-dot streaming');
  const title = el('span', null, '渝兴知识助手');
  idGroup.append(dot, title);

  const metrics = el('div', 'assistant-metrics');
  head.append(idGroup, metrics);

  const body = el('div', 'parts-stack');
  const loading = el('div', 'streaming-placeholder', '正在检索授权资料…');
  body.appendChild(loading);

  const footer = el('div', 'assistant-footer hidden');

  card.append(head, body, footer);
  row.appendChild(card);
  els.messagesList.appendChild(row);
  scrollChatToBottom();

  return { row, card, dot, metrics, body, loading, footer };
}

function createMetricPill(text, extraClass) {
  return el('span', extraClass ? `metric-pill ${extraClass}` : 'metric-pill', text);
}

function renderSourceCard(src) {
  const card = el('div', 'source-card');

  const top = el('div', 'source-card-top');
  top.appendChild(el('span', 'source-docno', src.document_no));
  top.appendChild(el('span', 'badge badge-neutral', DEPT_LABELS[src.department] || src.department));

  const title = el('div', 'source-title', src.title);
  const loc = el('div', 'source-loc', `${src.version} · ${src.chapter} · ${src.location}`);

  const foot = el('div', 'source-card-foot');
  foot.appendChild(el('span', 'source-loc mono', `片段 ${src.chunk_id}`));

  const btn = el('button', 'btn btn-outline btn-xs', '查看原文');
  btn.type = 'button';
  btn.addEventListener('click', () => openSourcePreview(src.source_id));
  foot.appendChild(btn);

  card.append(top, title, loc, foot);
  return card;
}

function renderDoneParts(turnUI, parts, turnId, ttftMs) {
  turnUI.dot.classList.remove('streaming');
  clearNode(turnUI.body);
  clearNode(turnUI.metrics);

  if (ttftMs !== null) {
    const ttftText = ttftMs < 1000 ? `首字 ${Math.round(ttftMs)} ms` : `首字 ${(ttftMs / 1000).toFixed(2)} s`;
    turnUI.metrics.appendChild(createMetricPill(ttftText));
  }

  const sorted = [...parts].sort((a, b) => a.part - b.part);
  const multiPart = sorted.length > 1;

  // Summarize mode in header if single part
  if (sorted.length === 1 && sorted[0].mode) {
    turnUI.metrics.appendChild(
      el('span', modeBadgeClass(sorted[0].mode), MODE_LABELS[sorted[0].mode] || sorted[0].mode)
    );
  }

  for (const item of sorted) {
    const block = el('div', 'part-block');

    const pHead = el('div', 'part-header');
    if (multiPart) {
      pHead.appendChild(el('span', 'part-index', `子问题 ${item.part}`));
    }
    pHead.appendChild(
      el('span', statusBadgeClass(item.status), STATUS_LABELS[item.status] || item.status)
    );
    if (multiPart && item.mode) {
      pHead.appendChild(
        el('span', modeBadgeClass(item.mode), MODE_LABELS[item.mode] || item.mode)
      );
    }
    block.appendChild(pHead);

    const degrade = buildDegradationBanner(item.mode, item.reasons, item.status);
    if (degrade) {
      block.appendChild(degrade);
    }

    block.appendChild(el('div', 'part-text', item.text));

    if (Array.isArray(item.sources) && item.sources.length > 0) {
      const srcWrap = el('div', 'sources-wrap');
      srcWrap.appendChild(el('div', 'sources-label', `引用来源（${item.sources.length}）`));
      const grid = el('div', 'sources-grid');
      for (const src of item.sources) {
        grid.appendChild(renderSourceCard(src));
      }
      srcWrap.appendChild(grid);
      block.appendChild(srcWrap);
    }

    turnUI.body.appendChild(block);
  }

  // Footer with Trace button for users who have trace permission
  clearNode(turnUI.footer);
  if (turnId && hasPermission('trace')) {
    turnUI.footer.classList.remove('hidden');
    turnUI.footer.appendChild(el('span', 'source-loc mono', `轮次 ${turnId}`));
    const traceBtn = el('button', 'btn btn-outline btn-xs', '查看检索排名');
    traceBtn.type = 'button';
    traceBtn.addEventListener('click', () => openTurnTrace(turnId));
    turnUI.footer.appendChild(traceBtn);
  } else {
    turnUI.footer.classList.add('hidden');
  }

  els.followupBar.classList.remove('hidden');
  scrollChatToBottom();
}

function renderTurnError(turnUI, message) {
  turnUI.dot.classList.remove('streaming');
  clearNode(turnUI.body);
  turnUI.footer.classList.add('hidden');
  turnUI.body.appendChild(el('div', 'error-banner', message));
  scrollChatToBottom();
}

export async function sendQuestion(rawText) {
  const question = rawText.trim();
  if (!question || state.streaming) return;
  if (question.length > 2000) {
    showToast('问题长度不能超过 2000 个字符', 'warn');
    return;
  }

  const prevConversationId = state.conversationId;
  appendUserMessage(question);
  els.questionInput.value = '';
  autoResizeTextarea();
  updateCharCount();
  setSendingState(true);

  const turnUI = createAssistantTurnCard();
  const sendStart = performance.now();
  let ttftMs = null;
  let receivedStart = false;
  let receivedTerminal = false;
  let currentTurnId = null;
  const tempPartNodes = new Map(); // partNumber -> textNode container

  const payload = { question };
  if (prevConversationId) {
    payload.conversation_id = prevConversationId;
  }

  const controller = new AbortController();
  state.streamAbort = controller;

  const processEvent = (evt) => {
    if (!evt || receivedTerminal) return;
    let parsed;
    try {
      parsed = JSON.parse(evt.data);
    } catch {
      return;
    }

    if (evt.event === 'start') {
      receivedStart = true;
      currentTurnId = parsed.turn_id || null;
      if (parsed.conversation_id) {
        state.conversationId = parsed.conversation_id;
        updateConversationIndicator();
      }
      return;
    }

    if (evt.event === 'delta') {
      const partNum = parsed.part || 1;
      const chunkText = typeof parsed.text === 'string' ? parsed.text : '';
      if (!chunkText) return;

      if (ttftMs === null && chunkText.trim().length > 0) {
        ttftMs = performance.now() - sendStart;
        const ttftText =
          ttftMs < 1000 ? `首字 ${Math.round(ttftMs)} ms` : `首字 ${(ttftMs / 1000).toFixed(2)} s`;
        clearNode(turnUI.metrics);
        turnUI.metrics.appendChild(createMetricPill(ttftText));
      }

      if (turnUI.loading.parentNode) {
        turnUI.loading.parentNode.removeChild(turnUI.loading);
      }

      let textEl = tempPartNodes.get(partNum);
      if (!textEl) {
        const block = el('div', 'part-block');
        if (partNum > 1 || tempPartNodes.size > 0) {
          const pHead = el('div', 'part-header');
          pHead.appendChild(el('span', 'part-index', `子问题 ${partNum}`));
          block.appendChild(pHead);
        }
        textEl = el('div', 'part-text', '');
        block.appendChild(textEl);
        turnUI.body.appendChild(block);
        tempPartNodes.set(partNum, textEl);
      }
      textEl.textContent += chunkText;
      scrollChatToBottom();
      return;
    }

    if (evt.event === 'done') {
      receivedTerminal = true;
      const parts = Array.isArray(parsed.parts) ? parsed.parts : [];
      if (ttftMs === null && parts.some((p) => p.text && p.text.trim().length > 0)) {
        ttftMs = performance.now() - sendStart;
      }
      renderDoneParts(turnUI, parts, currentTurnId, ttftMs);
      return;
    }

    if (evt.event === 'error') {
      receivedTerminal = true;
      // Discard temporary streamed text and do not keep broken new conversation context
      if (!prevConversationId && receivedStart) {
        state.conversationId = null;
        updateConversationIndicator();
      }
      renderTurnError(turnUI, formatErrorText(parsed, '生成过程中发生错误，请稍后重试。'));
    }
  };

  try {
    const result = await streamChatRequest(payload, {
      signal: controller.signal,
      onEvent: processEvent,
    });

    if (result.unauthorized) {
      return;
    }

    if (result.unsupportedStream) {
      renderTurnError(turnUI, '浏览器不支持流式读取响应，请更换现代浏览器。');
      return;
    }

    if (!result.ok) {
      if (result.status === 404 && prevConversationId) {
        state.conversationId = null;
        updateConversationIndicator();
        renderTurnError(
          turnUI,
          `${formatErrorText(result.errBody, '当前对话已失效')}，请点击“新对话”重新提问。`
        );
      } else if (result.status === 409) {
        renderTurnError(
          turnUI,
          formatErrorText(result.errBody, '当前对话有上一轮正在生成，请稍候再试。')
        );
      } else {
        renderTurnError(
          turnUI,
          formatErrorText(result.errBody, `请求失败（HTTP ${result.status}）`)
        );
      }
      return;
    }

    if (!receivedTerminal) {
      if (!prevConversationId) {
        state.conversationId = null;
        updateConversationIndicator();
      }
      renderTurnError(turnUI, '连接已中断且未收到完成事件，临时内容已丢弃，请手动重新提问。');
    }
  } catch (err) {
    if (err && err.name === 'AbortError') {
      return;
    }
    if (!prevConversationId) {
      state.conversationId = null;
      updateConversationIndicator();
    }
    renderTurnError(turnUI, err.message || '网络异常，请稍后重试。');
  } finally {
    if (state.streamAbort === controller) {
      state.streamAbort = null;
    }
    setSendingState(false);
  }
}
