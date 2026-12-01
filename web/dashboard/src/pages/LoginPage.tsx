import { useState } from "react";
import { ApiError, getApiBaseUrl, login, setApiBaseUrl } from "../api/client";
import type { LoginResponse } from "../types";

function ApiUrlSetting() {
  const [value, setValue] = useState(getApiBaseUrl());
  const [saved, setSaved] = useState(false);

  return (
    <details style={{ marginBottom: "1rem" }}>
      <summary style={{ cursor: "pointer", color: "#5b6472" }}>API URL</summary>
      <p className="subtitle" style={{ marginTop: "0.5rem" }}>
        Only change this if the API isn't running at the default local address — e.g. a
        Cloudflare Tunnel URL (see docs/adr/0019), which changes every time the tunnel restarts.
      </p>
      <div style={{ display: "flex", gap: "0.5rem" }}>
        <input
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
            setSaved(false);
          }}
          placeholder="http://localhost:8000"
        />
        <button
          type="button"
          onClick={() => {
            setApiBaseUrl(value);
            setSaved(true);
          }}
        >
          Save
        </button>
      </div>
      {saved && <p className="subtitle">Saved — next request uses this URL.</p>}
    </details>
  );
}

export function LoginPage({ onLoggedIn }: { onLoggedIn: (session: LoginResponse) => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const session = await login(email, password);
      onLoggedIn(session);
    } catch (err) {
      // Same generic message the backend returns for both "no such
      // email" and "wrong password" — the UI must not narrow it further
      // (that would reintroduce the account-enumeration leak the backend
      // deliberately closed with a constant-time placeholder check).
      setError(err instanceof ApiError ? err.message : "Something went wrong. Try again.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div>
      <h1>Dispatch Agent</h1>
      <p className="subtitle">Operator sign-in</p>
      <ApiUrlSetting />
      {error && <div className="error-banner">{error}</div>}
      <form className="login-form" onSubmit={handleSubmit}>
        <input
          type="email"
          placeholder="you@yourtradebusiness.com"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          autoComplete="email"
          required
        />
        <input
          type="password"
          placeholder="Password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="current-password"
          required
        />
        <button type="submit" disabled={submitting}>
          {submitting ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  );
}
