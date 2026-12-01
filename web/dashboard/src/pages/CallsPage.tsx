import { useEffect, useState } from "react";
import { ApiError, getCall, listCalls } from "../api/client";
import type { CallDetail, CallSummary } from "../types";

export function CallsPage() {
  const [calls, setCalls] = useState<CallSummary[] | null>(null);
  const [selected, setSelected] = useState<CallDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    listCalls()
      .then(setCalls)
      .catch((err) => setError(err instanceof ApiError ? err.message : "Couldn't load calls."));
  }, []);

  async function openCall(callId: string) {
    setError(null);
    try {
      setSelected(await getCall(callId));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load that call.");
    }
  }

  if (selected) {
    return (
      <div>
        <button onClick={() => setSelected(null)}>← Back to calls</button>
        <h2 style={{ marginTop: "0.75rem" }}>Call {selected.call_id.slice(0, 8)}</h2>
        <p className="subtitle">
          {selected.status} · {new Date(selected.created_at).toLocaleString()}
        </p>
        {selected.turns.map((turn) => (
          <div className="turn" key={turn.turn_index}>
            <div className="turn-role">{turn.role}</div>
            <div>{turn.content}</div>
          </div>
        ))}
      </div>
    );
  }

  return (
    <div>
      {error && <div className="error-banner">{error}</div>}
      {calls !== null && calls.length === 0 && <p className="empty-state">No calls yet.</p>}
      {calls?.map((call) => (
        <button className="card call-row" key={call.call_id} onClick={() => openCall(call.call_id)}>
          <span>Call {call.call_id.slice(0, 8)}</span>
          <span>
            {call.status} · {new Date(call.created_at).toLocaleString()}
          </span>
        </button>
      ))}
    </div>
  );
}
