import { useEffect, useState } from "react";
import { logout, restoreSession } from "./api/client";
import { ApprovalsPage } from "./pages/ApprovalsPage";
import { CallsPage } from "./pages/CallsPage";
import { LoginPage } from "./pages/LoginPage";
import type { LoginResponse, MeResponse } from "./types";

type Session = LoginResponse | MeResponse;
type Tab = "approvals" | "calls";

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  // null (not false) distinguishes "still checking" from "confirmed
  // logged out" — without it the login form would flash on screen for
  // every reload while restoreSession()'s request is still in flight.
  const [checkedSession, setCheckedSession] = useState(false);
  const [tab, setTab] = useState<Tab>("approvals");

  useEffect(() => {
    restoreSession()
      .then(setSession)
      .finally(() => setCheckedSession(true));
  }, []);

  async function handleLogout() {
    await logout();
    setSession(null);
  }

  if (!checkedSession) {
    return <p className="empty-state">Loading…</p>;
  }

  if (session === null) {
    return <LoginPage onLoggedIn={setSession} />;
  }

  return (
    <div>
      <div className="topbar">
        <div>
          <h1>Dispatch Agent</h1>
          <p className="subtitle">Operator dashboard</p>
        </div>
        <button onClick={handleLogout}>Sign out</button>
      </div>

      <div className="tabs" role="tablist">
        <button
          className="tab"
          role="tab"
          aria-selected={tab === "approvals"}
          onClick={() => setTab("approvals")}
        >
          Approvals
        </button>
        <button
          className="tab"
          role="tab"
          aria-selected={tab === "calls"}
          onClick={() => setTab("calls")}
        >
          Calls
        </button>
      </div>

      {tab === "approvals" ? <ApprovalsPage /> : <CallsPage />}
    </div>
  );
}
