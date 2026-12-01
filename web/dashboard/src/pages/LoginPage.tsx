import { useState } from "react";
import { ApiError, login } from "../api/client";
import type { LoginResponse } from "../types";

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
