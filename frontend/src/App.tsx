import { useEffect, useState } from "react";
import { api, getStoredToken, setStoredToken } from "./api";
import { LoginScreen } from "./components/LoginScreen";
import { ProjectDetail } from "./components/ProjectDetail";
import { ProjectsDashboard } from "./components/ProjectsDashboard";
import type { User } from "./types";

export function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(true);
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);

  useEffect(() => {
    const tok = getStoredToken();
    if (!tok) {
      setChecking(false);
      return;
    }
    api
      .me()
      .then((res) => setUser(res.user))
      .catch(() => {
        setStoredToken(null);
        setUser(null);
      })
      .finally(() => setChecking(false));
  }, []);

  async function handleLogout() {
    try {
      await api.logout();
    } catch {
      // Ignore network errors on logout
    } finally {
      setStoredToken(null);
      setSelectedProjectId(null);
      setUser(null);
    }
  }

  if (checking) {
    return <div className="login-wrap muted">Verifying operator session...</div>;
  }

  if (!user) {
    return <LoginScreen onSuccess={(u) => setUser(u)} />;
  }

  return (
    <div>
      <header className="topbar">
        <div className="brand" onClick={() => setSelectedProjectId(null)}>
          Agency of Agents &middot; Control Plane
        </div>
        <div className="topbar-right">
          <span>
            {user.username} ({user.is_admin ? "Admin" : "Operator"})
          </span>
          <button className="secondary" onClick={() => void handleLogout()}>
            Sign Out
          </button>
        </div>
      </header>

      <main className="container">
        {selectedProjectId ? (
          <ProjectDetail
            projectId={selectedProjectId}
            user={user}
            onBack={() => setSelectedProjectId(null)}
          />
        ) : (
          <ProjectsDashboard
            user={user}
            onSelectProject={(id) => setSelectedProjectId(id)}
          />
        )}
      </main>
    </div>
  );
}
