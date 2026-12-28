import { FormEvent, useState } from "react";
import { api, ApiError, setStoredToken } from "../api";
import type { User } from "../types";

interface Props {
  onSuccess: (user: User) => void;
}

export function LoginScreen({ onSuccess }: Props) {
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
          setError("Account is temporarily locked due to repeated failed login attempts. Try again later.");
        } else if (err.code === "INVALID_CREDENTIALS") {
          setError("Invalid username or password.");
        } else {
          setError(`Sign-in failed (${err.code}).`);
        }
      } else {
        setError("Could not reach the Control Plane API on http://127.0.0.1:8002.");
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-wrap">
      <form className="login-card" onSubmit={handleSubmit}>
        <h1>Agency of Agents</h1>
        <p>Sign in with your operator account to manage projects, tasks, and governance gates.</p>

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
          {busy ? "Signing in..." : "Sign In"}
        </button>
      </form>
    </div>
  );
}
