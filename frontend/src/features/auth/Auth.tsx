import { useRef, useState, type FormEvent } from "react";
import {
  ArrowRight,
  Eye,
  EyeOff,
  KeyRound,
  LockKeyhole,
  UserRound,
  ShieldCheck,
} from "lucide-react";
import { Brand } from "../../components/Brand";
import { ApiError, message } from "../../api/client";
import { signIn } from "../../api/auth";
import { roles } from "../../constants";
import type { User } from "../../types";
import city from "../../assets/city.svg";

function Password({
  id,
  label,
  register,
}: {
  id: string;
  label: string;
  register: boolean;
}) {
  const [show, setShow] = useState(false);
  return (
    <label>
      {label}
      <span className="input">
        <LockKeyhole />
        <input
          name={id}
          type={show ? "text" : "password"}
          required
          maxLength={register ? 128 : undefined}
          minLength={register ? 8 : 1}
          placeholder={
            id === "confirm"
              ? "请再次输入密码"
              : register
                ? "8 至 128 个字符"
                : "请输入密码"
          }
          autoComplete={register ? "new-password" : "current-password"}
        />
        <button
          className="icon"
          type="button"
          aria-label={(show ? "隐藏" : "显示") + label}
          onClick={() => setShow(!show)}
        >
          {show ? <EyeOff /> : <Eye />}
        </button>
      </span>
    </label>
  );
}

export default function Auth({
  onSuccess,
  notice,
}: {
  onSuccess: (u: User) => void;
  notice: string;
}) {
  const [register, setRegister] = useState(false);
  const [error, setError] = useState(notice);
  const [busy, setBusy] = useState(false);
  const [username, setUsername] = useState("");
  const form = useRef<HTMLFormElement>(null);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const data = new FormData(e.currentTarget);
    const password = String(data.get("password"));
    const invite = String(data.get("invite") || "").trim();
    if (!username.trim()) return setError("请输入用户名");
    if (register) {
      if (
        !/^[a-z][a-z0-9_]{2,31}$/i.test(username.trim()) ||
        /^demo_/i.test(username.trim())
      )
        return setError(
          "用户名需以字母开头，使用 3 至 32 位字母、数字或下划线，不能以 demo_ 开头",
        );
      if (!password.trim() || [...password].length < 8)
        return setError("密码至少 8 个字符，不能全为空格");
      if (password !== data.get("confirm"))
        return setError("两次输入的密码不一致");
    }
    setBusy(true);
    setError("");
    try {
      const user = await signIn(register, {
        username: username.trim(),
        password,
        ...(register && invite ? { invite_code: invite } : {}),
      });
      onSuccess(user);
    } catch (e) {
      const errors: Record<number, string> = {
        401: "用户名或密码不正确",
        403: "邀请码无效或尚未开放注册",
        409: "该用户名已被使用，请更换",
        422: "请检查用户名和密码格式",
      };
      setError(
        e instanceof ApiError ? errors[e.status] || message(e) : message(e),
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="auth-page">
      <section className="scene">
        <Brand />
        <div className="headline">
          <h1>企业知识助手</h1>
          <p>从考勤到报销，查制度，也能核对原文。</p>
        </div>
        <img src={city} alt="" draggable="false" />
      </section>
      <section className="access">
        <div className="account">
          <h2>{register ? "注册账号" : "欢迎回来"}</h2>
          <p>
            {register ? "注册后将以普通员工身份登录。" : "登录你的渝兴汽车账号"}
          </p>
          <form key={String(register)} ref={form} onSubmit={submit}>
            <label>
              用户名
              <span className="input">
                <UserRound />
                <input
                  required
                  autoComplete="username"
                  value={username}
                  maxLength={32}
                  placeholder={
                    register ? "以字母开头，3 至 32 位" : "请输入用户名"
                  }
                  onChange={(e) => setUsername(e.target.value)}
                />
              </span>
            </label>
            <Password label="密码" id="password" register={register} />
            {register && (
              <>
                <Password label="确认密码" id="confirm" register />
                <label>
                  邀请码 <small>本机演示可留空</small>
                  <span className="input">
                    <KeyRound />
                    <input
                      name="invite"
                      type="password"
                      placeholder="请输入企业邀请码"
                      maxLength={256}
                      autoComplete="off"
                    />
                  </span>
                </label>
              </>
            )}
            {error && <div role="alert">{error}</div>}
            <button type="submit" className="primary submit" disabled={busy}>
              {busy ? "正在提交…" : register ? "注册并登录" : "登录"}
              <ArrowRight />
            </button>
          </form>
          <div className="switch">
            {register ? "已有账号？" : "还没有账号？"}
            <button
              disabled={busy}
              onClick={() => {
                setRegister(!register);
                setError("");
                setUsername("");
              }}
            >
              {register ? "返回登录" : "注册账号"}
            </button>
          </div>
          {!register && (
            <div className="demo">
              <div>选择演示账号</div>
              <div>
                {Object.entries({ ...roles, admin: "管理员" }).map(
                  ([id, title]) => (
                    <button
                      key={id}
                      className={username === "demo_" + id ? "chosen" : ""}
                      disabled={busy}
                      onClick={() => {
                        setUsername("demo_" + id);
                        setError("");
                        const input =
                          form.current?.querySelector<HTMLInputElement>(
                            "[name=password]",
                          );
                        if (input) {
                          input.value = "";
                          input.focus();
                        }
                      }}
                    >
                      {title}
                    </button>
                  ),
                )}
              </div>
            </div>
          )}
        </div>
        <div className="privacy">
          <ShieldCheck />
          仅检索你有权查看的资料
        </div>
      </section>
    </main>
  );
}
