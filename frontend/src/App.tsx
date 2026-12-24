import { useEffect, useState } from "react";
import { LogOut, MessageCircle, Files } from "lucide-react";
import { Brand } from "./components/Brand";
import { ApiError, message } from "./api/client";
import { type User } from "./types";
import { roles } from "./constants";
import { me, logout } from "./api/auth";
import Auth from "./features/auth/Auth";
import Chat from "./features/chat/Chat";
import Admin from "./features/admin/Admin";

export default function App() {
  const [user, setUser] = useState<User | null>();
  const [error, setError] = useState("");
  const [admin, setAdmin] = useState(false);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => {
    const ctrl = new AbortController();
    function expire() {
      setUser(null);
      setAdmin(false);
      setError("登录已过期，请重新登录");
    }
    window.addEventListener("session-expired", expire);
    me(ctrl.signal)
      .then(setUser)
      .catch((e) => {
        if (ctrl.signal.aborted) return;
        if (!(e instanceof ApiError && e.status === 401)) setError(message(e));
        setUser(null);
      });
    return () => {
      ctrl.abort();
      window.removeEventListener("session-expired", expire);
    };
  }, []);

  async function handleLogout() {
    setLeaving(true);
    try {
      await logout();
      setUser(null);
      setAdmin(false);
      setError("");
    } catch {
      setError("退出失败，请检查网络后重试");
    } finally {
      setLeaving(false);
    }
  }
  if (user === undefined)
    return (
      <div className="loading">
        <Brand />
        正在检查登录状态…
      </div>
    );
  if (!user)
    return (
      <Auth
        notice={error}
        onSuccess={(u) => {
          setError("");
          setUser(u);
        }}
      />
    );
  const maintain = user.permissions.includes("maintain");
  return (
    <div className="workspace">
      <header className="top">
        <Brand />
        <span className="product">企业知识助手</span>
        {maintain && (
          <nav>
            <button
              className={!admin ? "active" : ""}
              onClick={() => setAdmin(false)}
            >
              <MessageCircle />
              知识问答
            </button>
            <button
              className={admin ? "active" : ""}
              onClick={() => setAdmin(true)}
            >
              <Files />
              文档维护
            </button>
          </nav>
        )}
        <div className="identity">
          <span className="avatar">
            {user.user_id.slice(0, 1).toUpperCase()}
          </span>
          <div>
            <strong>{user.user_id}</strong>
            <small>{maintain ? "维护管理员" : roles[user.role]}</small>
          </div>
        </div>
        <button
          className="icon"
          aria-label="退出登录"
          title="退出登录"
          onClick={handleLogout}
          disabled={leaving}
        >
          <LogOut />
        </button>
      </header>
      {error && <div role="alert">{error}</div>}
      <Chat visible={!admin} trace={user.permissions.includes("trace")} />
      {maintain && <Admin visible={admin} />}
    </div>
  );
}
