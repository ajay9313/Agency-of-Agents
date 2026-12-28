import { type FormEvent, useState } from "react";
import { api, ApiError, setStoredToken } from "../api";
import type { User } from "../types";

interface Props {
  onSuccess: (user: User) => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}

export function LoginScreen({ onSuccess, theme, onToggleTheme }: Props) {
  const [username, setUsername] = useState("agency_operator");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const session = await api.login(username.trim(), password);
      setStoredToken(session.access_token);
      onSuccess(session.user);
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === "ACCOUNT_LOCKED") {
          setError("Too many failed attempts. Please wait a few minutes and try again.");
        } else if (err.code === "INVALID_CREDENTIALS") {
          setError("Incorrect username or password.");
        } else {
          setError("Could not sign in. Please try again.");
        }
      } else {
        setError("Server is unreachable right now. Make sure the app is running.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wrap">
      <form className="login-card" onSubmit={handleSubmit}>
        <div className="space-between" style={{ marginBottom: 6 }}>
          <h1 style={{ margin: 0 }}>Agency of Agents</h1>
          <button type="button" className="secondary small" onClick={onToggleTheme}>
            {theme === "light" ? "Warm Dark" : "Clean Light"}
          </button>
        </div>
        <p>Sign in to view projects, track work, and review approvals.</p>

        {error && <div className="alert">{error}</div>}

        <div className="field">
          <label htmlFor="username">Username</label>
          <input
            id="username"
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
          />
        </div>

        <div className="field">
          <label htmlFor="password">Password</label>
          <input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>

        <button type="submit" disabled={busy} style={{ width: "100%", marginTop: 6 }}>
          {busy ? "Signing in..." : "Sign in"}
        </button>
      </form>
    </div>
  );
}
