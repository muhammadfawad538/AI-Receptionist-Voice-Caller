import { useEffect, useState } from "react";
import { ApiError, decideApproval, listApprovals } from "../api/client";
import type { PendingApproval } from "../types";

export function ApprovalsPage() {
  const [approvals, setApprovals] = useState<PendingApproval[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [decidingId, setDecidingId] = useState<string | null>(null);

  async function refresh() {
    try {
      setApprovals(await listApprovals());
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load approvals.");
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function handleDecision(approvalId: string, decision: "approved" | "rejected") {
    setDecidingId(approvalId);
    setError(null);
    try {
      await decideApproval(approvalId, decision);
      setApprovals((current) => current?.filter((a) => a.approval_id !== approvalId) ?? null);
    } catch (err) {
      // 409 means someone else (or another tab) already decided this one
      // — the real double-decision race this UI has to live with, not a
      // bug. Re-fetching shows the current, correct state instead of
      // leaving a stale row on screen.
      setError(
        err instanceof ApiError
          ? err.message
          : "Couldn't record that decision. Refreshing the list.",
      );
      await refresh();
    } finally {
      setDecidingId(null);
    }
  }

  if (approvals === null && error === null) {
    return <p className="empty-state">Loading…</p>;
  }

  return (
    <div>
      {error && <div className="error-banner">{error}</div>}
      {approvals !== null && approvals.length === 0 && (
        <p className="empty-state">No pending approvals.</p>
      )}
      {approvals?.map((approval) => (
        <div className="card" key={approval.approval_id}>
          <div className="card-header">
            <span className="kind-badge">{approval.kind.replaceAll("_", " ")}</span>
            {approval.quoted_amount && <span className="quote">${approval.quoted_amount}</span>}
          </div>
          {approval.diagnosis_summary && <p>{approval.diagnosis_summary}</p>}
          {typeof approval.payload.reason === "string" && <p>{approval.payload.reason}</p>}
          <div className="actions">
            <button
              className="approve"
              disabled={decidingId === approval.approval_id}
              onClick={() => handleDecision(approval.approval_id, "approved")}
            >
              Approve
            </button>
            <button
              className="reject"
              disabled={decidingId === approval.approval_id}
              onClick={() => handleDecision(approval.approval_id, "rejected")}
            >
              Reject
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
