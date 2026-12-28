import { useEffect, useState } from "react";
import { api, getStoredToken, setStoredToken } from "./api";
import { ApprovalsQueue } from "./components/ApprovalsQueue";
import { GuideView } from "./components/GuideView";
import { LoginScreen } from "./components/LoginScreen";
import { LogsView } from "./components/LogsView";
import { ProjectDetail } from "./components/ProjectDetail";
import { ProjectsDashboard } from "./components/ProjectsDashboard";
import { ReportsView } from "./components/ReportsView";
import { TaskMonitor } from "./components/TaskMonitor";
import type { User } from "./types";

type NavSection = "projects" | "tasks" | "approvals" | "reports" | "activity" | "guide";
type Theme = "light" | "dark";

const THEME_KEY = "agency_theme";

const NAV_ITEMS: [NavSection, string][] = [
  ["projects", "Projects"],
  ["tasks", "Tasks"],
  ["approvals", "Approvals"],
  ["reports", "Reports"],
  ["activity", "Activity"],
  ["guide", "Guide"],
];

function getInitialTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light";
  } catch {
    return "light";
  }
}

export function App() {
  const [user, setUser] = useState<User | null>(null);
  const [checking, setChecking] = useState(true);
  const [section, setSection] = useState<NavSection>("projects");
  const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);
  const [theme, setTheme] = useState<Theme>(getInitialTheme);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem(THEME_KEY, theme);
    } catch {
      // Ignore storage restrictions
    }
  }, [theme]);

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
      // Ignore network errors on sign-out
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

  function openGuide() {
    setSelectedProjectId(null);
    setSection("guide");
  }

  function switchSection(next: NavSection) {
    setSection(next);
    if (next !== "projects") setSelectedProjectId(null);
  }

  function toggleTheme() {
    setTheme((t) => (t === "light" ? "dark" : "light"));
  }

  if (checking) return <div className="login-wrap muted">Loading...</div>;
  if (!user) return <LoginScreen onSuccess={(u) => setUser(u)} theme={theme} onToggleTheme={toggleTheme} />;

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
            Agency of Agents
          </div>
          <nav className="topnav" aria-label="Main navigation">
            {NAV_ITEMS.map(([key, label]) => (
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
          <button
            className="secondary small"
            onClick={toggleTheme}
            title="Switch between Clean Light and Warm Minimal Dark"
          >
            {theme === "light" ? "Warm Dark" : "Clean Light"}
          </button>
          <span className="role-chip" title={`Signed in as ${user.username}`}>
            {user.is_admin ? "Admin" : "Member"}
          </span>
          <button className="secondary small" onClick={() => void handleLogout()}>
            Sign out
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
            <ProjectsDashboard user={user} onSelectProject={openProject} onOpenGuide={openGuide} />
          ))}

        {section === "tasks" && <TaskMonitor user={user} onOpenProject={openProject} onOpenGuide={openGuide} />}
        {section === "approvals" && <ApprovalsQueue user={user} onOpenProject={openProject} onOpenGuide={openGuide} />}
        {section === "reports" && <ReportsView onOpenProject={openProject} onOpenGuide={openGuide} />}
        {section === "activity" && <LogsView onOpenProject={openProject} onOpenGuide={openGuide} />}
        {section === "guide" && <GuideView />}
      </main>
    </div>
  );
}
