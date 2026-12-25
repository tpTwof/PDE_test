import { useEffect, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Building2,
  Eye,
  EyeOff,
  IdCard,
  KeyRound,
  LockKeyhole,
  UserRound,
} from "lucide-react";
import { Brand } from "../../components/Mark";
import { Select } from "../../components/Select";
import {
  ApiError,
  getAuthConfig,
  listDepartments,
  login,
  register,
  type Types,
} from "../../api/client";
import { consumeSsoErrorFromUrl } from "./sso";

export default function Login({
  onLogin,
}: {
  onLogin: (user: Types["UserResponse"]) => void;
}) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [regMode, setRegMode] = useState<"invite" | "apply">("invite");
  const [departments, setDepartments] = useState<Types["Department"][]>([]);
  const [regDept, setRegDept] = useState("");
  const [authConfig, setAuthConfig] = useState<Types["AuthConfigResponse"]>({
    sso_enabled: false,
    allow_password_login: true,
  });
  const [configLoading, setConfigLoading] = useState(true);
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    const ssoMsg = consumeSsoErrorFromUrl();
    if (ssoMsg) {
      setError(ssoMsg);
    }
    let active = true;
    getAuthConfig()
      .then((cfg) => {
        if (!active) return;
        setAuthConfig(cfg);
        if (!cfg.allow_password_login) {
          setMode("login");
        }
      })
      .catch(() => {})
      .finally(() => {
        if (active) setConfigLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (
      authConfig.allow_password_login &&
      mode === "register" &&
      !departments.length
    ) {
      listDepartments()
        .then((res) => setDepartments(res.items))
        .catch(() => {});
    }
  }, [authConfig.allow_password_login, mode, departments.length]);

  async function submitLogin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      onLogin(
        await login({
          username: String(form.get("username")).trim(),
          password: String(form.get("password")),
        }),
      );
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) {
        setError(e.message);
      } else if (e instanceof ApiError && e.status === 401) {
        setError("账号或密码不正确，请重新输入");
      } else {
        setError("暂时无法登录，请稍后重试");
      }
    } finally {
      setBusy(false);
    }
  }

  async function submitRegister(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const payload: Types["RegisterRequest"] = {
        username: String(form.get("username")).trim(),
        display_name: String(form.get("display_name")).trim(),
        password: String(form.get("password")),
      };
      if (regMode === "invite") {
        payload.invitation_code = String(form.get("invitation_code")).trim();
      } else {
        if (!regDept) {
          setError("请选择申请部门");
          setBusy(false);
          return;
        }
        payload.department_id = regDept;
      }
      const res = await register(payload);
      if (res.status === "active" && res.user) {
        onLogin(res.user);
      } else {
        setNotice(res.message);
        setRegDept("");
        event.currentTarget.reset();
      }
    } catch (e) {
      if (e instanceof ApiError) {
        setError(e.message);
      } else {
        setError("暂时无法提交注册，请稍后重试");
      }
    } finally {
      setBusy(false);
    }
  }

  function switchMode(next: "login" | "register") {
    setMode(next);
    setError("");
    setNotice("");
  }

  return (
    <main className="login">
      <div className="sign">
        <div className="signCard">
          {configLoading ? (
          <div className="sso-only configLoading" aria-live="polite">
            <Brand />
            <h2>登录知页</h2>
            <p>正在加载企业认证配置…</p>
          </div>
        ) : !authConfig.allow_password_login ? (
          <div className="sso-only">
            <Brand />
            <h2>登录知页</h2>
            <p>当前环境已启用企业单点登录，请通过企业统一身份门禁进入</p>
            {error && (
              <div className="error alertError" role="alert">
                {error}
              </div>
            )}
            {authConfig.sso_enabled ? (
              <button
                type="button"
                className="primary"
                onClick={() => window.location.assign("/api/v1/auth/sso")}
              >
                <KeyRound size={18} />
                使用企业单点登录（SSO）
                <ArrowRight />
              </button>
            ) : (
              <div className="error alertError" role="alert">
                当前环境未启用任何可用登录方式，请联系系统管理员
              </div>
            )}
          </div>
        ) : mode === "login" ? (
          <form onSubmit={submitLogin}>
            <Brand />
            <div className="tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected="true"
                className="active"
              >
                登录
              </button>
              <button
                type="button"
                role="tab"
                aria-selected="false"
                onClick={() => switchMode("register")}
              >
                注册账号
              </button>
            </div>
            <h2>登录知页</h2>
            <p>使用企业账号，查询人事与财务制度</p>
            <label htmlFor="username">账号</label>
            <div className="entry">
              <UserRound />
              <input
                id="username"
                name="username"
                autoComplete="username"
                required
                maxLength={64}
                placeholder="请输入账号"
              />
            </div>
            <label htmlFor="password">密码</label>
            <div className="entry">
              <LockKeyhole />
              <input
                id="password"
                name="password"
                type={show ? "text" : "password"}
                required
                maxLength={256}
                autoComplete="current-password"
                placeholder="请输入密码"
              />
              <button
                type="button"
                aria-label={show ? "隐藏密码" : "显示密码"}
                onClick={() => setShow(!show)}
              >
                {show ? <EyeOff /> : <Eye />}
              </button>
            </div>
            {error && (
              <div className="error alertError" role="alert">
                {error}
              </div>
            )}
            <button className="primary" disabled={busy}>
              {busy ? "正在登录…" : "登录"}
              <ArrowRight />
            </button>
            {authConfig.sso_enabled && (
              <>
                <div className="authDivider" aria-hidden="true">
                  <span>或</span>
                </div>
                <a className="ssoBtn" href="/api/v1/auth/sso">
                  <KeyRound size={17} />
                  <span>使用企业单点登录（SSO）</span>
                  <ArrowRight size={16} />
                </a>
              </>
            )}
          </form>
        ) : (
          <form onSubmit={submitRegister}>
            <Brand />
            <div className="tabs" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected="false"
                onClick={() => switchMode("login")}
              >
                登录
              </button>
              <button
                type="button"
                role="tab"
                aria-selected="true"
                className="active"
              >
                注册账号
              </button>
            </div>
            <h2>注册企业账号</h2>
            <p>
              {regMode === "invite"
                ? "输入管理员发送的邀请码，立即开通个人账号"
                : "选择意向部门提交申请，管理员审核通过后即可登录"}
            </p>
            <div className="segment">
              <button
                type="button"
                className={regMode === "invite" ? "active" : ""}
                onClick={() => {
                  setRegMode("invite");
                  setError("");
                }}
              >
                邀请码注册
              </button>
              <button
                type="button"
                className={regMode === "apply" ? "active" : ""}
                onClick={() => {
                  setRegMode("apply");
                  setError("");
                }}
              >
                无邀请码申请
              </button>
            </div>
            <label htmlFor="reg-username">账号</label>
            <div className="entry">
              <UserRound />
              <input
                id="reg-username"
                name="username"
                autoComplete="username"
                required
                minLength={2}
                maxLength={64}
                pattern="[A-Za-z0-9._-]+"
                placeholder="2-64 位字母、数字、点或下划线"
              />
            </div>
            <label htmlFor="reg-display">显示名</label>
            <div className="entry">
              <IdCard />
              <input
                id="reg-display"
                name="display_name"
                required
                maxLength={128}
                placeholder="请输入姓名或昵称"
              />
            </div>
            <label htmlFor="reg-password">密码</label>
            <div className="entry">
              <LockKeyhole />
              <input
                id="reg-password"
                name="password"
                type={show ? "text" : "password"}
                required
                minLength={8}
                maxLength={256}
                autoComplete="new-password"
                placeholder="至少 8 位密码"
              />
              <button
                type="button"
                aria-label={show ? "隐藏密码" : "显示密码"}
                onClick={() => setShow(!show)}
              >
                {show ? <EyeOff /> : <Eye />}
              </button>
            </div>
            {regMode === "invite" ? (
              <>
                <label htmlFor="reg-invite">邀请码</label>
                <div className="entry">
                  <KeyRound />
                  <input
                    id="reg-invite"
                    name="invitation_code"
                    required
                    maxLength={128}
                    placeholder="请输入一次性邀请码"
                  />
                </div>
              </>
            ) : (
              <>
                <label htmlFor="reg-dept">申请部门</label>
                <Select
                  id="reg-dept"
                  name="department_id"
                  value={regDept}
                  onChange={setRegDept}
                  ariaLabel="申请部门"
                  placeholder="请选择开放部门"
                  icon={<Building2 size={18} />}
                  options={departments.map((d) => ({
                    value: d.department_id,
                    label: d.name,
                  }))}
                />
              </>
            )}
            {notice && (
              <div className="success" role="status">
                {notice}
              </div>
            )}
            {error && (
              <div className="error alertError" role="alert">
                {error}
              </div>
            )}
            <button className="primary" disabled={busy}>
              {busy
                ? "正在提交…"
                : regMode === "invite"
                  ? "完成注册"
                  : "提交审核申请"}
              <ArrowRight />
            </button>
          </form>
        )}
        </div>
      </div>
    </main>
  );
}
