/* ==========================================================================
   公共常量、应用状态与安全 DOM 助手
   ========================================================================== */

export const API_BASE = '/api/v1';

export const ROLE_LABELS = {
  employee: '普通员工',
  hr: '人事专员',
  finance: '财务专员',
};

export const PERM_LABELS = {
  trace: '检索追踪',
  maintain: '文档维护',
};

export const DEPT_LABELS = {
  hr: '人力资源部',
  finance: '财务部',
};

export const STATE_LABELS = {
  pending: '待发布',
  active: '已发布',
  withdrawn: '已撤回',
};

export const JOB_STATE_LABELS = {
  queued: '排队中',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
};

export const MODE_LABELS = {
  hybrid: '双路混合检索',
  keyword: '仅关键词检索',
  none: '未触发检索',
};

export const STATUS_LABELS = {
  answered: '已核实回答',
  clarify: '需要版本澄清',
  no_evidence: '未找到依据',
  unsupported: '超出能力范围',
  evidence_only: '仅原文摘录',
};

export const REASON_LABELS = {
  embedding_timeout: '语义向量服务超时，已降级为仅关键词检索（本次不计为混合检索成功）',
  embedding_disabled: '相关资料未开启向量化外发许可，仅执行服务端关键词检索',
  index_unavailable: '向量索引暂不可用，已降级为仅关键词检索',
  generation_timeout: '回答生成服务超时，已直接展示授权原文摘录',
  generation_disabled: '相关资料未开启生成外发许可，仅展示授权原文摘录',
};

export const state = {
  user: null,
  authMode: 'login',
  activeTab: 'chat',
  conversationId: null,
  streaming: false,
  streamAbort: null,
  documents: [],
  jobs: new Map(), // job_id -> { job, typeLabel, timer }
};

// ==================== DOM References ====================
export const $ = (id) => document.getElementById(id);

export const els = {
  bootScreen: $('boot-screen'),
  toastContainer: $('toast-container'),
  loginView: $('login-view'),
  authTabLogin: $('auth-tab-login'),
  authTabRegister: $('auth-tab-register'),
  loginPanel: $('login-panel'),
  registerPanel: $('register-panel'),
  gotoRegisterBtn: $('goto-register-btn'),
  gotoLoginBtn: $('goto-login-btn'),
  loginForm: $('login-form'),
  loginUsername: $('login-username'),
  loginPassword: $('login-password'),
  loginError: $('login-error'),
  loginSubmit: $('login-submit'),
  registerForm: $('register-form'),
  registerUsername: $('register-username'),
  registerPassword: $('register-password'),
  registerPasswordConfirm: $('register-password-confirm'),
  registerInviteCode: $('register-invite-code'),
  registerError: $('register-error'),
  registerSubmit: $('register-submit'),

  appView: $('app-view'),
  userBadges: $('user-badges'),
  logoutBtn: $('logout-btn'),
  navAdminTab: $('nav-admin-tab'),
  chatPanel: $('chat-panel'),
  adminPanel: $('admin-panel'),

  convIndicator: $('conversation-indicator'),
  newChatBtn: $('new-chat-btn'),
  chatScroll: $('chat-scroll'),
  chatWelcome: $('chat-welcome'),
  messagesList: $('messages-list'),
  followupBar: $('followup-bar'),
  chatForm: $('chat-form'),
  questionInput: $('question-input'),
  charCount: $('char-count'),
  sendBtn: $('send-btn'),

  previewDrawer: $('preview-drawer'),
  previewSubtitle: $('preview-subtitle'),
  previewBody: $('preview-body'),
  previewCloseBtn: $('preview-close-btn'),

  traceModal: $('trace-modal'),
  traceModalSub: $('trace-modal-sub'),
  traceModalBody: $('trace-modal-body'),

  adminRefreshBtn: $('admin-refresh-btn'),
  uploadForm: $('upload-form'),
  uploadDept: $('upload-dept'),
  uploadVersion: $('upload-version'),
  uploadDocNo: $('upload-doc-no'),
  uploadFile: $('upload-file'),
  uploadError: $('upload-error'),
  uploadSubmit: $('upload-submit'),
  jobLookupForm: $('job-lookup-form'),
  jobLookupInput: $('job-lookup-input'),
  jobsList: $('jobs-list'),
  docCountBadge: $('doc-count-badge'),
  filterDept: $('filter-dept'),
  filterState: $('filter-state'),
  filterKeyword: $('filter-keyword'),
  docsTbody: $('docs-tbody'),

  policyModal: $('policy-modal'),
  policyModalSub: $('policy-modal-sub'),
  policyForm: $('policy-form'),
  policyDocId: $('policy-doc-id'),
  policyAllowEmbedding: $('policy-allow-embedding'),
  policyAllowGeneration: $('policy-allow-generation'),
  policyError: $('policy-error'),
  policySubmit: $('policy-submit'),
};

// ==================== Safe DOM Helpers ====================
export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export function clearNode(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

export function showToast(message, type = 'info') {
  const toast = el('div', `toast toast-${type}`, message);
  els.toastContainer.appendChild(toast);
  window.setTimeout(() => {
    if (toast.parentNode) toast.parentNode.removeChild(toast);
  }, 3600);
}

export function formatErrorText(errObj, fallback) {
  if (!errObj) return fallback;
  const msg = errObj.message || fallback;
  return errObj.request_id ? `${msg}（请求编号：${errObj.request_id}）` : msg;
}

export function hasPermission(perm) {
  return Boolean(
    state.user && Array.isArray(state.user.permissions) && state.user.permissions.includes(perm)
  );
}

export function stopAllJobsPolling() {
  for (const entry of state.jobs.values()) {
    if (entry.timer) {
      window.clearTimeout(entry.timer);
      entry.timer = null;
    }
  }
  state.jobs.clear();
}

export function buildDegradationBanner(mode, reasons, status) {
  const notes = [];
  if (Array.isArray(reasons)) {
    for (const r of reasons) {
      notes.push(REASON_LABELS[r] || `降级原因：${r}`);
    }
  }
  if (notes.length === 0 && mode === 'keyword') {
    notes.push('当前仅使用关键词检索，本次不计为混合检索成功。');
  }
  if (notes.length === 0 && status === 'evidence_only') {
    notes.push('当前仅展示授权原文摘录，未做额外推断。');
  }
  if (notes.length === 0) return null;

  const banner = el('div', 'degrade-banner');
  banner.appendChild(el('span', null, '提示：' + notes.join('；')));
  return banner;
}

export function statusBadgeClass(status) {
  switch (status) {
    case 'answered':
      return 'badge badge-teal';
    case 'clarify':
      return 'badge badge-amber';
    case 'evidence_only':
      return 'badge badge-amber';
    case 'no_evidence':
    case 'unsupported':
      return 'badge badge-neutral';
    default:
      return 'badge badge-neutral';
  }
}

export function modeBadgeClass(mode) {
  if (mode === 'hybrid') return 'badge badge-blue';
  if (mode === 'keyword') return 'badge badge-amber';
  return 'badge badge-neutral';
}
