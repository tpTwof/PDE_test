export const SSO_ERROR_MESSAGES: Record<string, string> = {
  disabled: "该企业账号已停用，请联系系统管理员",
  state_invalid: "企业单点登录状态无效或已过期，请重新发起登录",
  code_invalid: "企业身份授权码无效或已过期，请重新登录",
  cancelled: "已取消企业单点登录授权",
  not_enabled: "当前环境未启用企业单点登录",
  unavailable: "企业身份服务暂时不可用，请稍后重试",
  failed: "企业单点登录失败，请重试或联系系统管理员",
};

export function resolveSsoError(code: string | null | undefined): string {
  if (!code) return "";
  return SSO_ERROR_MESSAGES[code] ?? SSO_ERROR_MESSAGES.failed;
}

export function consumeSsoErrorFromUrl(): string {
  if (typeof window === "undefined") return "";
  const url = new URL(window.location.href);
  const code = url.searchParams.get("sso_error");
  if (!code) return "";
  url.searchParams.delete("sso_error");
  const next = `${url.pathname}${url.search}${url.hash}`;
  window.history.replaceState(window.history.state, "", next || "/");
  return resolveSsoError(code);
}
