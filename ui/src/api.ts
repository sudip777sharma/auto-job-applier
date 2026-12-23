// Thin typed wrapper over the FastAPI backend.

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
}

async function call<T>(method: string, path: string, body?: unknown, form?: FormData): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: form ? undefined : body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: form ?? (body !== undefined ? JSON.stringify(body) : undefined),
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) throw new ApiError(res.status, data?.detail ?? data ?? res.statusText);
  return data as T;
}

export const api = {
  get: <T,>(p: string) => call<T>("GET", p),
  post: <T,>(p: string, b?: unknown) => call<T>("POST", p, b ?? {}),
  put: <T,>(p: string, b: unknown) => call<T>("PUT", p, b),
  patch: <T,>(p: string, b: unknown) => call<T>("PATCH", p, b),
  del: <T,>(p: string) => call<T>("DELETE", p),
  upload: <T,>(p: string, f: FormData) => call<T>("POST", p, undefined, f),
};

export type Json = null | boolean | number | string | Json[] | { [k: string]: Json };

// Where an answer can be kept for next time (the home screen's "Remember this" box).
export interface Memory { kind: "fact" | "answer"; key: string | null; default: boolean; sensitive: boolean }
export interface Question {
  tell?: boolean; // the reason is news to the user, so show it
  saved?: string | null; // what is remembered for this, when the form's choices don't have it
  ref: string; key?: string; label: string; role: string; options: string[]; outcome: string; reason: string; proposed: string | null;
  memory?: Memory | null;
  // user_only: a consent or a personal question is answered here by the user's own press; a password never is.
  // A personal answer can be remembered. A consent never is: most wait for the review and go with the press that sends.
  kind?: "declaration" | "personal" | "credential";
  claims?: { text: string; sources: { citation: string; text: string }[] }[];
}
// check: why the user should look at this value before it is sent (picked from the resume, sensitive, from another company).
export interface Filled { ref: string; label: string; value: string; source: string; role?: string; options?: string[]; check?: string }
export interface Evidence { chunk_id: number; citation: string; text: string }
export interface Interrupt {
  kind: "needs_input" | "approve_submit";
  task_id: string;
  questions?: Question[];
  can_take_control?: boolean;
  learned_skill?: { id: number; name: string; purpose: string; procedure: { steps: { action: string; role: string; label: string }[] };
    decided?: boolean; plain?: string[]; host?: string } | null;
  paused?: boolean;
  again?: boolean;  // the same thing is still open on the page after the last Continue
  notes?: string[];
  visual?: { agreement: number | null; only_visual: string[]; error: string | null } | null;
  company?: string; role?: string; website?: string; page_url?: string; page_heading?: string | null; submit_label?: string;
  empty?: { label: string; role: string; required: boolean; section: string | null; reason: string }[];
  on_page?: { label: string; role: string; value: string | null; section: string | null }[];
  resume?: { label: string | null; file: string | null; ordered?: boolean };
  filled?: Filled[];
  agree?: { label: string; value: string; done: boolean }[]; // statements that pressing send agrees to
  generated?: Record<string, { answer: string; evidence: Evidence[]; source: string;
    claims?: { text: string; sources: { citation: string; text: string }[] }[] }>;
  uncertain?: Filled[];
  nonce?: string;
}
export interface TaskInfo {
  task_id: string; kind?: string; status: string; interrupt: Interrupt | null; result: Record<string, Json> | null; error: string | null;
}
export interface Job {
  id: number; source: string; url: string; company: string; title: string; location: string; score: number | null;
  match: { reasons: string[]; missing_required: string[]; matched_required: string[]; missing_preferred: string[]; confidence: number; hard_reject: string | null } | null;
  application_status: string | null;
}
export interface Doc { id: number; kind: string; title: string; original_name: string; version: number; chunks: number; embedded: number; archived: boolean; is_original: boolean }
export const STATUSES = ["shortlisted", "preparing", "waiting_user", "ready_for_review", "submitted", "submitted_unconfirmed",
  "interview", "offer", "rejected", "withdrawn", "cancelled", "stuck", "failed"];
