/* ==========================================================================
   渝兴汽车 · 企业知识助手 — 原生前端应用入口（启动、导航与事件绑定）
   Strictly conforms to /api/v1 OpenAPI 3.1 contract & docs/接口文档.md
   ========================================================================== */

import { $, els, state, hasPermission } from './js/shared.js';
import {
  configureAuth,
  setAuthMode,
  bootstrapSession,
  handleLoginSubmit,
  handleRegisterSubmit,
  handleLogout,
} from './js/auth.js';
import {
  updateConversationIndicator,
  updateCharCount,
  autoResizeTextarea,
  setSendingState,
  startNewConversation,
  sendQuestion,
} from './js/chat.js';
import { closeSourcePreview } from './js/citations.js';
import {
  loadAdminDocuments,
  renderDocumentsTable,
  handlePolicySubmit,
  handleUploadSubmit,
  handleRebuild,
  handleManualJobLookup,
  renderJobsList,
} from './js/admin.js';

// ==================== Navigation ====================
function switchTab(tab) {
  if (tab === 'admin' && !hasPermission('maintain')) {
    return;
  }
  state.activeTab = tab;

  document.querySelectorAll('.nav-tab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.tab === tab);
  });

  els.chatPanel.classList.toggle('hidden', tab !== 'chat');
  els.adminPanel.classList.toggle('hidden', tab !== 'admin');

  if (tab === 'admin') {
    loadAdminDocuments();
    renderJobsList();
  }
}

// ==================== Event Bindings ====================
function bindEvents() {
  // Role quick-fill chips (username only; user enters password)
  document.querySelectorAll('.role-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.role-chip').forEach((b) => b.classList.remove('selected'));
      btn.classList.add('selected');
      els.loginUsername.value = btn.dataset.username || '';
      els.loginError.classList.add('hidden');
      els.loginPassword.focus();
    });
  });

  els.authTabLogin.addEventListener('click', () => setAuthMode('login'));
  els.authTabRegister.addEventListener('click', () => setAuthMode('register'));
  els.gotoRegisterBtn.addEventListener('click', () => setAuthMode('register'));
  els.gotoLoginBtn.addEventListener('click', () => setAuthMode('login'));

  els.loginForm.addEventListener('submit', handleLoginSubmit);
  els.registerForm.addEventListener('submit', handleRegisterSubmit);
  els.logoutBtn.addEventListener('click', handleLogout);

  // Navigation tabs
  document.querySelectorAll('.nav-tab').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  // Chat actions
  els.newChatBtn.addEventListener('click', startNewConversation);

  els.questionInput.addEventListener('input', () => {
    autoResizeTextarea();
    updateCharCount();
  });

  els.questionInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      sendQuestion(els.questionInput.value);
    }
  });

  els.chatForm.addEventListener('submit', (e) => {
    e.preventDefault();
    sendQuestion(els.questionInput.value);
  });

  document.querySelectorAll('.sample-card, .followup-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const q = btn.dataset.q || '';
      if (q) sendQuestion(q);
    });
  });

  els.previewCloseBtn.addEventListener('click', closeSourcePreview);

  // Modal close buttons & backdrop click
  document.querySelectorAll('[data-close-modal]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const target = $(btn.dataset.closeModal);
      if (target) target.classList.add('hidden');
    });
  });

  [els.traceModal, els.policyModal].forEach((modal) => {
    modal.addEventListener('click', (e) => {
      if (e.target === modal) modal.classList.add('hidden');
    });
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      els.traceModal.classList.add('hidden');
      els.policyModal.classList.add('hidden');
    }
  });

  // Admin actions
  els.adminRefreshBtn.addEventListener('click', loadAdminDocuments);
  els.uploadForm.addEventListener('submit', handleUploadSubmit);
  els.jobLookupForm.addEventListener('submit', handleManualJobLookup);
  els.policyForm.addEventListener('submit', handlePolicySubmit);

  document.querySelectorAll('[data-rebuild-dept]').forEach((btn) => {
    btn.addEventListener('click', () => handleRebuild(btn.dataset.rebuildDept));
  });

  els.filterDept.addEventListener('change', renderDocumentsTable);
  els.filterState.addEventListener('change', renderDocumentsTable);
  els.filterKeyword.addEventListener('input', renderDocumentsTable);
}

// ==================== Init ====================
configureAuth({
  onSessionCleared: () => {
    updateCharCount();
    updateConversationIndicator();
    setSendingState(false);
  },
  onEnterApp: () => {
    switchTab('chat');
  },
});

bindEvents();
bootstrapSession();
