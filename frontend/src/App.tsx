import { useEffect, useState } from "react";
import { api, getStoredToken, setStoredToken } from "./api";
import { ApprovalsQueue } from "./components/ApprovalsQueue";
import { LoginScreen } from "./components/LoginScreen";
import { LogsView } from "./components/LogsView";
import { ProjectDetail } from "./components/ProjectDetail";
import { ProjectsDashboard } from "./components/ProjectsDashboard";
import { ReportsView } from "./components/ReportsView";
import { TaskMonitor } from "./components/TaskMonitor";
import type { User } from "./types";

type NavSection = "projects" | "tasks" | "approvals" | "reports" | "logs";

export function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(true);
  const [section, setSection] = useState<NavSection>("projects");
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
      setSection("projects");
      setUser(null);
    }
  }

  function openProject(projectId: string) {
    setSelectedProjectId(projectId);
    setSection("projects");
  }

  function switchSection(next: NavSection) {
    setSection(next);
    if (next !== "projects") {
      setSelectedProjectId(null);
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
        <div className="topbar-left">
          <div
            className="brand"
            onClick={() => {
              setSelectedProjectId(null);
              setSection("projects");
            }}
          >
            Agency of Agents &middot; Control Plane
          </div>
          <nav className="topnav" aria-label="Primary navigation">
            {(
              [
                ["projects", "Projects"],
                ["tasks", "Task Monitor"],
                ["approvals", "Approvals"],
                ["reports", "Reports"],
                ["logs", "Logs"],
              ] as [NavSection, string][]
            ).map(([key, label]) => (
              <button
                key={key}
                className={`nav-btn ${section === key ? "active" : ""}`}
                onClick={() => switchSection(key)}
              >
                {label}
              </button>
            ))}
          </nav>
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
        {section === "projects" &&
          (selectedProjectId ? (
            <ProjectDetail
              projectId={selectedProjectId}
              user={user}
              onBack={() => setSelectedProjectId(null)}
            />
          ) : (
            <ProjectsDashboard user={user} onSelectProject={openProject} />
          ))}

        {section === "tasks" && <TaskMonitor user={user} onOpenProject={openProject} />}
        {section === "approvals" && <ApprovalsQueue user={user} onOpenProject={openProject} />}
        {section === "reports" && <ReportsView onOpenProject={openProject} />}
        {section === "logs" && <LogsView onOpenProject={openProject} />}
      </main>
    </div>
  );
}
