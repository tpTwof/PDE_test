import { useState, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { getMe, type Types } from "./api/client";
import Login from "./features/auth/Login";
import Chat from "./features/chat/Chat";
import "./styles.css";
function App() {
  const [user, setUser] = useState<Types["UserResponse"] | null>();
  useEffect(() => {
    const expire = () => setUser(null);
    window.addEventListener("expired", expire);
    getMe().then(setUser).catch(expire);
    return () => window.removeEventListener("expired", expire);
  }, []);
  if (user === undefined) return null;
  return user ? (
    <Chat
      user={user}
      onLogout={() => setUser(null)}
      onRefreshUser={() => getMe().then(setUser).catch(() => setUser(null))}
    />
  ) : (
    <Login onLogin={setUser} />
  );
}
createRoot(document.getElementById("root")!).render(<App />);
