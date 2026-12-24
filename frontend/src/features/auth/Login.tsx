import { useState, type FormEvent } from "react";
import { ArrowRight, Eye, EyeOff, LockKeyhole, UserRound } from "lucide-react";
import { Brand } from "../../components/Mark";
import { login, type Types, ApiError } from "../../api/client";

function Landscape() {
  return (
    <svg
      className="landscape"
      viewBox="0 0 700 600"
      preserveAspectRatio="xMidYMax slice"
      aria-hidden="true"
    >
      <defs>
        <linearGradient id="forest" x2="0.2" y2="1">
          <stop stopColor="#239478" />
          <stop offset="1" stopColor="#0d5148" />
        </linearGradient>
      </defs>
      <circle cx="482" cy="210" r="63" fill="#f4b776" />
      <path d="M0 300 Q160 315 370 268 T700 238 V600 H0" fill="#c1e6d6" />
      <path d="M0 330Q180 140 400 285 T720 300V610H0" fill="#83c7b1" />
      <path d="M-20 440C220 510 430 206 720 200V610H-20" fill="#4aab91" />
      <path d="M-10 284C160 280 370 520 720 305V610H-10" fill="url(#forest)" />
      {Array.from({ length: 34 }, (_, i) => (
        <path
          key={i}
          d={`M-8 ${284 + i * 8} C180 ${295 + i * 4} 342 ${540 + i * 10} 720 ${303 + i * 9}`}
          stroke="#c3efdb"
          opacity=".44"
          strokeWidth="1.2"
          fill="none"
        />
      ))}
      {Array.from({ length: 24 }, (_, i) => (
        <path
          key={i}
          d={`M340 ${341 + i * 2.35} Q520 ${217 + i * 5} 720 ${200 + i * 4}`}
          stroke="#d3f4dc"
          opacity=".45"
          fill="none"
        />
      ))}
    </svg>
  );
}

export default function Login({
  onLogin,
}: {
  onLogin: (user: Types["UserResponse"]) => void;
}) {
  const [show, setShow] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      onLogin(
        await login({
          username: String(form.get("username")).trim(),
          password: String(form.get("password")),
        }),
      );
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 401
          ? "账号或密码不正确，请重新输入"
          : "暂时无法登录，请稍后重试",
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <main className="login">
      <section className="cover">
        <Brand />
        <h1>
          让每个答案，
          <br />
          都有据可查。
        </h1>
        <Landscape />
      </section>
      <div className="sign">
        <form onSubmit={submit}>
          <Brand />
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
          <div className="error" role="alert">
            {error}
          </div>
          <button className="primary" disabled={busy}>
            {busy ? "正在登录…" : "登录"}
            <ArrowRight />
          </button>
        </form>
      </div>
    </main>
  );
}
