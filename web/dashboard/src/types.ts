// Mirrors the backend's Pydantic response models exactly (see
// src/dispatch/api/auth/schemas.py, api/approvals.py, api/calls.py). Kept
// as one file, by hand, rather than codegen — three small endpoints don't
// earn an OpenAPI-client pipeline.

export interface MeResponse {
  user_id: string;
  tenant_id: string;
  role: string;
  csrf_token: string;
}

export interface LoginResponse extends MeResponse {
  full_name: string | null;
}

export interface PendingApproval {
  approval_id: string;
  job_id: string;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
  diagnosis_summary: string | null;
  quoted_amount: string | null;
}

export interface ApprovalDecision {
  approval_id: string;
  status: string;
  decided_by_user_id: string | null;
  decided_at: string | null;
}

export interface CallSummary {
  call_id: string;
  customer_id: string | null;
  status: string;
  created_at: string;
}

export interface CallTurnOut {
  turn_index: number;
  role: string;
  content: string;
  created_at: string;
}

export interface CallDetail extends CallSummary {
  turns: CallTurnOut[];
}
