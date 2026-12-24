// What the floating island shows and when it opens, kept apart from React so it can be tested alone
// (ui/test/island_check.mjs). The island itself is ui/src/island.tsx, in its own window (app/island.py).

export type Phase = "idle" | "found" | "working" | "ask" | "review" | "done" | "failed" | "scored";
// Blue is working, yellow needs the user, green finished, red stopped.
export type Tone = "work" | "you" | "done" | "bad";

export interface Step { text: string; started: number; ended?: number }

// The steps the app writes, said in a few words for the one-line island.
const SHORT: Record<string, string> = {
  "Looking for jobs that fit you": "Looking for jobs",
  "Reading the job and scoring it against your profile": "Reading the job",
  "Picking your resume and filling the form": "Filling the form",
  "Writing the answers from your resume": "Writing your answers",
  "Typing in the answers and checking the form": "Typing your answers",
  "Typing in your changes": "Typing your changes",
  "Reading the page you left and carrying on": "Carrying on",
  "Waiting for your answers": "I need you",
  "Waiting for your approval": "Check, then send",
  "Handing the form to your Chrome": "Opening your Chrome",
};

export function short(text: string | undefined): string {
  return text ? SHORT[text] ?? text : "Working";
}

export function tone(phase: Phase, control: boolean): Tone {
  if (control || phase === "ask" || phase === "review" || phase === "found") return "you";
  if (phase === "failed") return "bad";
  if (phase === "done" || phase === "scored") return "done";
  return "work";
}

export function title(phase: Phase, message: string, steps: Step[], control: boolean, own?: { ready: boolean; stage: string } | null): string {
  if (own && phase === "ask" && !control)
    return !own.ready ? "Set up your Chrome" : own.stage === "opening" ? "Opening your Chrome" : own.stage === "pressed" ? "Waiting for the site" : own.stage === "refused" ? "Try once more" : "Press Submit in Chrome";
  if (control) return phase === "working" ? "Stopping after this action" : "You have control";
  switch (phase) {
    case "idle": return "Ready";
    case "found": return "Jobs for you";
    case "working": return short(steps.at(-1)?.text);
    case "ask": return "I need you";
    case "review": return "Check, then send";
    case "failed": return "Stopped";
    case "scored": return "Scored";
    case "done":
      return /^Submitted/.test(message) ? "Submitted" : /^Cancelled/.test(message) ? "Not sent" : "Finished";
  }
}

// The island opens by itself when it needs the user or has a result, and closes again when the work
// goes on. Between phase changes it keeps whatever the user chose (open or small). null means "keep".
export function openOnChange(before: Phase | null, now: Phase): boolean | null {
  if (before === now) return null;
  if (now === "working" || now === "idle") return false;
  return true;
}

// The clock on the one-line island: time spent on the current step.
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

// Answers to "I learned this last time. Do it?"
export const USE_CHOICES: Record<string, string> = { yes: "Yes, do it", no: "No, I'll do it myself" };

// The island is the product's own window; if the app stops answering this many polls in a row
// (one a second), the island closes itself.
export const GONE_AFTER = 8;

// A question for a text box that a plain Yes or No answers: "Would that be comfortable for you?"
export function yesOrNo(question: string): boolean {
  const last = question.replace(/[*\u2731]/g, "").trim().split(/(?<=[.!?])\s+/).at(-1) ?? "";
  return /\?$/.test(last) && /^(?:(?:if so|also|and),? )?(?:are|is|do|does|did|can|could|have|has|will|would|were|was)\b/i.test(last) && !/\bor\b.*\?$/i.test(last);
}

// Which found jobs are ticked at first: the best one of each of the first three companies.
export function firstTicks(jobs: { id: number; company: string }[], most = 3): number[] {
  const seen = new Set<string>(), out: number[] = [];
  for (const j of jobs) {
    if (out.length >= most) break;
    if (seen.has(j.company)) continue;
    seen.add(j.company);
    out.push(j.id);
  }
  return out;
}
