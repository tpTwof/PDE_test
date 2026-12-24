/* ==========================================================================
   登录、登出与会话视图切换
   ========================================================================== */

import {
  ROLE_LABELS,
  PERM_LABELS,
  state,
  els,
  el,
  clearNode,
  showToast,
  formatErrorText,
  hasPermission,
  stopAllJobsPolling,
} from './shared.js';
import { apiFetch, setUnauthorizedHandler } from './http.js';

const USERNAME_RE = /^[A-Za-z][A-Za-z0-9_]{2,31}$/;

const hooks = {
  onSessionCleared: null,
  onEnterApp: null,
};

let loginSubmitting = false;
let registerSubmitting = false;

export function configureAuth({ onSessionCleared, onEnterApp } = {}) {
  hooks.onSessionCleared = typeof onSessionCleared === 'function' ? onSessionCleared : null;
  hooks.onEnterApp = typeof onEnterApp === 'function' ? onEnterApp : null;
}

export function clearAuthSecrets() {
  els.loginPassword.value = '';
  els.registerPassword.value = '';
  els.registerPasswordConfirm.value = '';
  els.registerInviteCode.value = '';
}

export function setAuthMode(mode) {
  const nextMode = mode === 'register' ? 'register' : 'login';
  state.authMode = nextMode;

  clearAuthSecrets();
  els.loginError.classList.add('hidden');
  els.registerError.classList.add('hidden');

  const isRegister = nextMode === 'register';
  els.authTabLogin.classList.toggle('active', !isRegister);
  els.authTabLogin.setAttribute('aria-selected', String(!isRegister));
  els.authTabRegister.classList.toggle('active', isRegister);
  els.authTabRegister.setAttribute('aria-selected', String(isRegister));

  els.loginPanel.classList.toggle('hidden', isRegister);
  els.registerPanel.classList.toggle('hidden', !isRegister);

  if (!els.loginView.classList.contains('hidden')) {
    if (isRegister) {
      els.registerUsername.focus();
    } else {
      els.loginUsername.focus();
    }
  }
}

export function clearAllSessionData() {
  if (state.streamAbort) {
    state.streamAbort.abort();
    state.streamAbort = null;
  }
  state.streaming = false;
  state.user = null;
  state.activeTab = 'chat';
  state.conversationId = null;
  state.documents = [];
  stopAllJobsPolling();

  // Clear UI state thoroughly
  clearNode(els.userBadges);
  clearNode(els.messagesList);
  clearNode(els.previewBody);
  clearNode(els.traceModalBody);
  clearNode(els.docsTbody);
  clearNode(els.jobsList);

  els.previewDrawer.classList.add('hidden');
  els.traceModal.classList.add('hidden');
  els.policyModal.classList.add('hidden');
  els.chatWelcome.classList.remove('hidden');
  els.followupBar.classList.add('hidden');
  els.questionInput.value = '';
  clearAuthSecrets();
  els.registerForm.reset();
  els.uploadForm.reset();
  els.jobLookupInput.value = '';
  els.loginError.classList.add('hidden');
  els.registerError.classList.add('hidden');
  document.querySelectorAll('.role-chip').forEach((b) => b.classList.remove('selected'));

  if (hooks.onSessionCleared) {
    hooks.onSessionCleared();
  }
}

export function enterLoginView(notice) {
  clearAllSessionData();
  els.bootScreen.classList.add('hidden');
  els.appView.classList.add('hidden');
  els.loginView.classList.remove('hidden');
  setAuthMode('login');
  if (notice) {
    showToast(notice, 'warn');
  }
}

export function renderUserBadges() {
  clearNode(els.userBadges);
  if (!state.user) return;

  const roleName = ROLE_LABELS[state.user.role] || state.user.role;
  els.userBadges.appendChild(el('span', 'badge badge-blue', roleName));

  if (Array.isArray(state.user.permissions)) {
    for (const perm of state.user.permissions) {
      const label = PERM_LABELS[perm] || perm;
      els.userBadges.appendChild(el('span', 'badge badge-teal', label));
    }
  }
}

export function enterAppView(user) {
  state.user = user;
  els.bootScreen.classList.add('hidden');
  els.loginView.classList.add('hidden');
  els.appView.classList.remove('hidden');
  els.loginError.classList.add('hidden');
  els.registerError.classList.add('hidden');
  clearAuthSecrets();
  els.registerForm.reset();

  renderUserBadges();
  const canMaintain = hasPermission('maintain');
  els.navAdminTab.classList.toggle('hidden', !canMaintain);
  if (hooks.onEnterApp) {
    hooks.onEnterApp(user);
  }
}

export async function bootstrapSession() {
  try {
    const { data } = await apiFetch('/auth/me', {
      method: 'GET',
      skipAuthRedirect: true,
    });
    if (data && data.user_id) {
      enterAppView(data);
      return;
    }
    enterLoginView();
  } catch {
    enterLoginView();
  }
}

export async function handleLoginSubmit(e) {
  e.preventDefault();
  if (loginSubmitting) return;

  const username = els.loginUsername.value.trim();
  const password = els.loginPassword.value;

  els.loginError.classList.add('hidden');
  if (!username || !password) {
    els.loginError.textContent = '请输入用户名和密码';
    els.loginError.classList.remove('hidden');
    return;
  }

  loginSubmitting = true;
  els.loginSubmit.disabled = true;
  try {
    const { data } = await apiFetch('/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
      skipAuthRedirect: true,
    });
    enterAppView(data);
    showToast(`欢迎回来，${ROLE_LABELS[data.role] || data.role}`, 'success');
  } catch (err) {
    els.loginError.textContent =
      err.status === 401 ? '账号或密码错误' : err.message || '登录失败，请稍后重试';
    els.loginError.classList.remove('hidden');
  } finally {
    loginSubmitting = false;
    els.loginSubmit.disabled = false;
  }
}

function validateRegisterInput(username, password, passwordConfirm) {
  if (!username) {
    return '请输入用户名';
  }
  if (!USERNAME_RE.test(username)) {
    return '用户名须为 3–32 位字母、数字或下划线，且以字母开头';
  }
  if (/^demo_/i.test(username)) {
    return '用户名不能以 demo_ 开头';
  }
  if (password.length < 8 || password.length > 128) {
    return '密码长度须为 8–128 个字符';
  }
  if (password.trim().length === 0) {
    return '密码不能全为空白字符';
  }
  if (password !== passwordConfirm) {
    return '两次输入的密码不一致';
  }
  return null;
}

function mapRegisterError(err) {
  const reqId = err && err.body ? err.body.request_id : null;
  if (err.status === 409) {
    return formatErrorText({ message: '该用户名已被占用，请更换其他用户名', request_id: reqId }, '该用户名已被占用');
  }
  if (err.status === 403) {
    return formatErrorText({ message: '邀请码无效或当前未开放注册', request_id: reqId }, '邀请码无效或当前未开放注册');
  }
  if (err.status === 422) {
    return formatErrorText({ message: '输入格式有误，请检查用户名、密码和邀请码', request_id: reqId }, '输入格式有误');
  }
  if (err.status === 429) {
    return formatErrorText({ message: '请求过于频繁，请稍后再试', request_id: reqId }, '请稍后再试');
  }
  return err.message || '注册失败，请稍后重试';
}

export async function handleRegisterSubmit(e) {
  e.preventDefault();
  if (registerSubmitting) return;

  const username = els.registerUsername.value.trim();
  const password = els.registerPassword.value;
  const passwordConfirm = els.registerPasswordConfirm.value;
  const inviteCode = els.registerInviteCode.value.trim();

  els.registerError.classList.add('hidden');
  const validationErr = validateRegisterInput(username, password, passwordConfirm);
  if (validationErr) {
    els.registerError.textContent = validationErr;
    els.registerError.classList.remove('hidden');
    return;
  }

  const payload = { username, password };
  if (inviteCode) {
    payload.invite_code = inviteCode;
  }

  registerSubmitting = true;
  els.registerSubmit.disabled = true;
  try {
    const { data } = await apiFetch('/auth/register', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      skipAuthRedirect: true,
    });
    enterAppView(data);
    showToast(`注册成功，欢迎加入，${ROLE_LABELS[data.role] || data.role}`, 'success');
  } catch (err) {
    els.registerError.textContent = mapRegisterError(err);
    els.registerError.classList.remove('hidden');
  } finally {
    registerSubmitting = false;
    els.registerSubmit.disabled = false;
  }
}

export async function handleLogout() {
  els.logoutBtn.disabled = true;
  try {
    await apiFetch('/auth/logout', {
      method: 'POST',
      skipAuthRedirect: true,
    });
  } catch {
    // Clear local session regardless of network/server error
  } finally {
    els.logoutBtn.disabled = false;
    enterLoginView('已安全退出登录');
  }
}

// Register 401 handler on HTTP/SSE layer without introducing circular imports
setUnauthorizedHandler((notice) => enterLoginView(notice));
