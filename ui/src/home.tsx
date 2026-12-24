// The one-screen flow: one button reads the job, scores it, fills the form, drafts answers
// from the resume, then asks only for what is missing and waits for approval.
// All text from job pages is rendered as text by React, never as markup.
import { useEffect, useRef, useState } from "react";
import { api, ApiError, Interrupt, Question } from "./api";
import { USE_CHOICES, firstTicks } from "./island-logic";

interface Step { text: string; started: number; ended?: number }
export interface AutoState {
  phase: "idle" | "found" | "working" | "ask" | "review" | "done" | "failed" | "scored";
  url: string; steps: Step[]; message: string; saved: string[]; restored: boolean; busy: boolean; now: number;
  job: { title: string; company: string; score: number | null; reasons: string[]; missing: string[]; errors: string[]; resume?: string } | null;
  interrupt: Interrupt | null;
  control?: boolean; island?: boolean;
  doing?: Doing | null; activity?: Doing[];
  found?: Found | null; filling?: { title: string; company: string; n: number; of: number } | null;
  results?: { id: number; title: string; company: string; message: string; sent: boolean }[];
  own?: Own | null;
  helper?: string; // the folder of the helper for the user's own Chrome, as long as it isn't there
  more?: number; // companies with jobs in the user's cities that were found after this list was made
  next?: { title: string; company: string; ready: boolean } | null; // the next chosen job, filled in the agent's other browser meanwhile
}
// A form that ends in the user's own Chrome (agent-service/chrome-extension): whether the extension is there, and how far it is.
export interface Own { ready: boolean; folder: string; or_here?: boolean; stage: "setup" | "opening" | "filled" | "pressed" | "refused"; filled?: number; missing?: string[]; said?: string }
export interface FoundJob { id: number; title: string; company: string; location: string; url: string; score: number; have: string[];
  missing: string[]; years: string }
export interface Found { at: number; jobs: FoundJob[]; looked_at: number; boards: number; failed: number; tailor?: boolean }
export interface Doing { n: number; text: string; kind: "do" | "think"; started: number; ended?: number }

export const secs = (n: number) => { const s = Math.max(0, n); return s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`; };
const ENDED = new Set(["done", "failed", "scored"]);
export const NEXT_CHOICES: Record<string, string> = {
  next: "It only moves to the next step: press it, and remember that for this site",
  submit: "It sends the application: show me the review first",
};

export function Home({ onDetails }: { onDetails: () => void }) {
  const [s, setS] = useState<AutoState | null>(null);
  const [notice, setNotice] = useState("");
  const [down, setDown] = useState(false);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try { const d = await api.get<AutoState>("/api/auto/state"); if (alive) { setS(d); setDown(false); } }
      catch { if (alive) setDown(true); }
    };
    void tick();
    const t = window.setInterval(tick, 1000);
    return () => { alive = false; window.clearInterval(t); };
  }, []);

  const send = async (path: string, body: unknown) => {
    setNotice("");
    try { await api.post(path, body); setS(await api.get<AutoState>("/api/auto/state")); }
    catch (e) { setNotice(e instanceof ApiError && typeof e.detail === "string" ? e.detail : "That didn't work. Try again."); }
  };

  if (down) return <section className="bad">The app isn't answering. Check that its window is still open.</section>;
  if (!s) return <section>Loading…</section>;
  return (
    <div className="home">
      {notice && <section className="bad">{notice}</section>}
      {s.island && <section className="soft">The panel is floating at the top of your screen. You can answer there or here.</section>}
      {s.restored && <section className="warn">The app restarted while this was waiting for you. The form is opened again before anything is typed or sent.</section>}
      {s.phase === "idle" && <Start label="Start" send={send} />}
      {s.phase === "found" && s.found && <section><h2>Jobs for you</h2><p className="soft">{s.message}</p><More s={s} send={send} />
        <Jobs key={s.found.at} found={s.found} send={send} busy={false} /></section>}
      {ENDED.has(s.phase) && <section><h2 className={s.phase === "failed" ? "bad" : ""}>{s.message}</h2></section>}
      {s.phase === "ask" && s.interrupt && !s.interrupt.paused && <Ask key={s.interrupt.task_id + s.steps.length} it={s.interrupt} send={send} />}
      {s.phase === "review" && s.interrupt && <Review key={s.interrupt.nonce} it={s.interrupt} send={send} />}
      <Control s={s} send={send} />
      {s.phase === "working" && <section><h2>Working</h2><Now s={s} /><p className="soft">The model runs on your laptop, so this can take a few minutes. You can leave this page open.</p></section>}
      {s.saved.length > 0 && <section><h2>Saved for next time</h2><p>{s.saved.join(", ")}</p></section>}
      {s.job && <JobCard job={s.job} />}
      {s.steps.length > 0 && <Steps steps={s.steps} now={s.now} />}
      {(s.results ?? []).length > 0 && <section><h2>How they went</h2><Results s={s} /></section>}
      {(ENDED.has(s.phase) || s.phase === "found") && <Start label="Something else" send={send} />}
      <News />
      <p><button className="link" onClick={onDetails}>Details</button></p>
    </div>
  );
}

// What came with the version that runs. A newer one arrives by itself when the app starts.
function News() {
  const [about, setAbout] = useState<{ at: string; new: string[] } | null>(null);
  useEffect(() => { api.get<{ at: string; new: string[] }>("/api/about").then(setAbout, () => undefined); }, []);
  if (!about?.new.length) return null;
  return <details><summary>What's new ({about.at})</summary><ul>{about.new.map((x) => <li key={x}>{x}</li>)}</ul></details>;
}

// The jobs the app found by itself. Ticked ones are filled one after another; each stops for a check before it is sent.
export function Jobs({ found, send, busy }: { found: Found; send: (p: string, b: unknown) => Promise<unknown>; busy: boolean }) {
  const [on, setOn] = useState<Record<number, boolean>>(() => Object.fromEntries(firstTicks(found.jobs).map((id) => [id, true])));
  const [tailor, setTailor] = useState(found.tailor !== false);
  const chosen = found.jobs.filter((j) => on[j.id]).map((j) => j.id);
  return (
    <div className="jobs">
      <ul>{found.jobs.map((j) => (
        <li key={j.id}>
          <label><input type="checkbox" checked={!!on[j.id]} onChange={(e) => setOn({ ...on, [j.id]: e.target.checked })} />
            <span><b>{j.title}</b><br />{j.company}, {j.location}</span></label>
          <p className="soft">{[j.years, j.have.length ? `You have ${j.have.join(", ")}` : "", j.missing.length ? `Not in your profile: ${j.missing.join(", ")}` : ""]
            .filter(Boolean).join(". ")}</p>
          <p className="links"><a href={j.url} target="_blank" rel="noreferrer">Read the job</a>
            <button className="link" onClick={() => void send("/api/open", { to: `/api/jobs/${j.id}/resume` })}>My resume for it</button>
            <button className="link" onClick={() => void send("/api/auto/skip", { job: j.id })}>Not for me</button></p>
        </li>))}</ul>
      <button className="primary go" disabled={busy || chosen.length === 0} onClick={() => void send("/api/auto/fill", { jobs: chosen })}>
        {chosen.length === 0 ? "Choose a job" : chosen.length === 1 ? "Fill this one" : `Fill these ${chosen.length}`}</button>
      <label className="keep"><input type="checkbox" checked={tailor} onChange={(e) => { setTailor(e.target.checked);
        void api.put("/api/preferences/tailor_resume", { value: e.target.checked }); }} />
        Put my resume in order for each job. The words stay the same.</label>
      <p className="soft">Your details and resume go into each company's form. Nothing is sent until you check it and press send.</p>
    </div>
  );
}

export function More({ s, send }: { s: AutoState; send: (p: string, b: unknown) => Promise<unknown> }) {
  if (!s.more) return null;
  return <p className="more">Since this look I found {s.more} more {s.more === 1 ? "company" : "companies"} with jobs in your cities. <button className="link" disabled={s.busy}
    onClick={() => void send("/api/auto/find", {})}>Look again</button></p>;
}

export function Results({ s }: { s: AutoState }) {
  return <ul className="results">{(s.results ?? []).map((r) => <li key={r.id}><b>{r.sent ? "Sent" : "Not sent"}</b> {r.title}, {r.company}
    {!r.sent && <span className="soft"> {r.message}</span>}</li>)}</ul>;
}

function Start({ label, send }: { label: string; send: (p: string, b: unknown) => Promise<void> }) {
  const [url, setUrl] = useState("");
  const ref = useRef<HTMLInputElement>(null);
  return (
    <section>
      <h2>{label}</h2>
      <p><button className="primary" onClick={() => send("/api/auto/find", {})}>Find jobs for me</button></p>
      <p className="soft">Looks through companies' own job boards for open jobs that fit your profile and cities. Or give it one job:</p>
      <div className="row">
        <input ref={ref} type="text" placeholder="Paste a job link" aria-label="Job link" value={url} onChange={(e) => setUrl(e.target.value)} />
        <button onClick={() => (url.trim() ? send("/api/auto/start", { url }) : ref.current?.focus())}>Score this job</button>
      </div>
    </section>
  );
}

function JobCard({ job }: { job: NonNullable<AutoState["job"]> }) {
  return (
    <section>
      <h2>{job.title}, {job.company}</h2>
      <p>{job.score === null ? "Not scored" : `Match: ${Math.round(job.score)} out of 100`}{job.resume ? ` · Resume: ${job.resume}` : ""}</p>
      {job.reasons.length > 0 && <ul>{job.reasons.map((r) => <li key={r}>{r}</li>)}</ul>}
      {job.missing.length > 0 && <p className="warn">Required but not in your profile: {job.missing.join(", ")}</p>}
      {job.errors.map((e) => <p key={e} className="bad">{e}</p>)}
    </section>
  );
}

// What is happening this second, in a few words: "Thinking: job skills", "Filling 8 boxes".
export function Now({ s }: { s: AutoState }) {
  const d = s.doing;
  return <p className="doing" data-kind={d?.kind ?? "do"}><i aria-hidden="true" /><span>{d?.text ?? "Working"}</span>
    {d && <time>{secs(s.now - d.started)}</time>}</p>;
}

// What pressing send also agrees to, word for word. It goes on the form only after that press.
export function Statements({ list }: { list?: Interrupt["agree"] }) {
  if (!list?.length) return null;
  return (
    <div className="statements">
      <p className="what">Sending also agrees to {list.length === 1 ? "this" : `these ${list.length}`}</p>
      <ul>{list.map((a, i) => <li key={i}>{a.label}{a.value && a.value !== "true" && <> <b>{a.value}</b></>}
        {a.done && <span className="soft"> Already on the form.</span>}</li>)}</ul>
    </div>
  );
}

// Consent boxes and personal questions. Only the user's own press answers them; nothing is ticked beforehand.
export function OwnAnswer({ q, value, set }: { q: Question; value: string; set: (v: string) => void }) {
  if (q.role === "checkbox" || q.role === "switch")
    return <div className="agree"><button type="button" aria-pressed={value === "true"} onClick={() => set(value === "true" ? "" : "true")}>
      {value === "true" ? "✓ You agreed. It will be ticked for you" : "I agree, tick it for me"}</button></div>;
  if (q.options.length > 0 && q.options.length <= 3 && q.options.every((o) => o.length <= 34))
    return <div className="yesno" role="radiogroup" aria-label={q.label}>{q.options.map((o) =>
      <button key={o} type="button" role="radio" aria-checked={value === o} className={value === o ? "go" : "other"} onClick={() => set(o)}>{o}</button>)}</div>;
  if (q.options.length > 0)
    return <select id={`own-${q.ref}`} aria-label={q.label} value={value} onChange={(e) => set(e.target.value)}>
      <option value="">Choose</option>{q.options.map((o) => <option key={o} value={o}>{o}</option>)}</select>;
  return <input id={`own-${q.ref}`} aria-label={q.label} type="text" value={value} onChange={(e) => set(e.target.value)} />;
}
export const sendLabel = (it: Interrupt) => ((it.agree ?? []).length > 0 ? "Agree and send" : it.submit_label || "Submit");
export const own = (q: Question) => q.outcome === "user_only" && (q.kind === "declaration" || q.kind === "personal");
// The answers in two parts: ordinary ones, and the user's own consents and personal answers.
export function split(questions: Question[], values: Record<string, string>) {
  const mine = new Set(questions.filter(own).map((q) => q.ref));
  const pick = (want: boolean) => Object.fromEntries(Object.entries(values).filter(([ref]) => mine.has(ref) === want));
  return { answers: pick(false), declared: pick(true) };
}

function Steps({ steps, now }: { steps: Step[]; now: number }) {
  return (
    <section>
      <h2>Progress</h2>
      <ol className="steps">{steps.map((x, i) => (
        <li key={i}><span className={x.ended ? "" : "now"}>{x.text}</span><time>{secs((x.ended ?? now) - x.started)}</time></li>
      ))}</ol>
    </section>
  );
}

export function Sources({ claims }: { claims?: Question["claims"] }) {
  if (!claims?.length) return null;
  return (
    <details><summary>Where this came from in your resume</summary>
      {claims.map((c, i) => (
        <div key={i}><div>{c.text}</div>{c.sources.map((x, j) => <pre key={j}>{`${x.citation}\n${x.text}`}</pre>)}</div>
      ))}
    </details>
  );
}

function Ask({ it, send }: { it: NonNullable<AutoState["interrupt"]>; send: (p: string, b: unknown) => Promise<void> }) {
  const questions = it.questions ?? [];
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(questions.map((q) => [q.ref, q.proposed ?? ""])));
  const [keep, setKeep] = useState<Record<string, boolean>>(() => Object.fromEntries(questions.map((q) => [q.ref, !!q.memory?.default])));
  const [busy, setBusy] = useState(false);
  const learned = it.learned_skill && !it.learned_skill.decided ? it.learned_skill : null;
  const [keepSkill, setKeepSkill] = useState(false);
  return (
    <section>
      <h2>I need you for these</h2>
      {learned && <div className="q"><label>I learned these steps{learned.host ? ` on ${learned.host}` : ""}</label>
        <ol>{(learned.plain ?? []).map((x, i) => <li key={i}>{x}</li>)}</ol>
        <label className="keep"><input type="checkbox" checked={keepSkill} onChange={(e) => setKeepSkill(e.target.checked)} />
          Keep these steps and offer them the next time this comes up there (they never submit, sign in or tick a declaration)</label></div>}
      {questions.map((q) => {
        const label = q.label || "A field without a name";
        if (own(q))
          return <div className="q" key={q.ref}><label>{label}</label>
            <div className="soft">{it.again ? "This is still open on the form. " : ""}{q.reason}.</div>
            <OwnAnswer q={q} value={values[q.ref]} set={(v) => setValues({ ...values, [q.ref]: v })} />
            {q.memory && <label className="keep"><input type="checkbox" checked={!!keep[q.ref]} onChange={(e) => setKeep({ ...keep, [q.ref]: e.target.checked })} />
              Remember this for every form. It stays on this computer</label>}</div>;
        if (q.outcome === "user_only" || q.outcome === "upload")
          return <div className="q" key={q.ref}><label>{label}</label>
            <div className="warn">{q.outcome === "upload" ? q.reason : "Only you can do this one. Do it in the agent's browser: the separate Chrome window this app opened for applying, not your usual browser. Every page in it shows \"Agent browser\" at the bottom-left. Then press Continue."}</div></div>;
        if (q.outcome === "confirm_next" || q.outcome === "use_skill")
          return <div className="q" key={q.ref}><label>{label}</label><div className="warn">{q.reason}</div>
            <select value={values[q.ref]} onChange={(e) => setValues({ ...values, [q.ref]: e.target.value })}>
              <option value="">Choose</option>
              {q.options.map((o) => <option key={o} value={o}>{(q.outcome === "use_skill" ? USE_CHOICES : NEXT_CHOICES)[o] ?? o}</option>)}
            </select></div>;
        const set = (v: string) => setValues({ ...values, [q.ref]: v });
        return (
          <div className="q" key={q.ref}>
            <label htmlFor={`q-${q.ref}`}>{label}</label>
            {q.options.length > 0
              ? <select id={`q-${q.ref}`} value={values[q.ref]} onChange={(e) => set(e.target.value)}>
                  <option value="">Choose</option>{q.options.map((o) => <option key={o} value={o}>{o}</option>)}</select>
              : q.outcome === "needs_generation"
                ? <textarea id={`q-${q.ref}`} value={values[q.ref]} onChange={(e) => set(e.target.value)} />
                : <input id={`q-${q.ref}`} type="text" value={values[q.ref]} onChange={(e) => set(e.target.value)} />}
            {q.outcome === "needs_generation" && <div className="warn">Your resume doesn't say enough to write this one, so it needs your words.</div>}
            {q.outcome === "needs_approval" && <div className="warn">Check this one: {q.reason}.</div>}
            {q.saved && <div className="warn">You saved {q.saved}, but this form doesn't offer that.</div>}
            {q.outcome === "needs_user" && q.proposed && <div className="warn">This is {q.reason}.</div>}
            {q.outcome === "verification_failed" && <div className="warn">{q.reason}</div>}
            <Sources claims={q.claims} />
            {q.memory && (
              <label className="keep"><input type="checkbox" checked={keep[q.ref]} onChange={(e) => setKeep({ ...keep, [q.ref]: e.target.checked })} />
                Remember this for next time</label>
            )}
          </div>
        );
      })}
      <div className="row"><button className="primary" disabled={busy} onClick={() => {
        setBusy(true);
        void send("/api/auto/reply", { ...split(questions, values), remember: Object.keys(keep).filter((k) => keep[k]),
          ...(learned ? { confirm_skill: keepSkill } : {}) });
      }}>Continue</button></div>
    </section>
  );
}

function Review({ it, send }: { it: NonNullable<AutoState["interrupt"]>; send: (p: string, b: unknown) => Promise<void> }) {
  const unsure = new Set((it.uncertain ?? []).map((u) => u.ref));
  const drafted = (it.filled ?? []).filter((f) => f.source === "generated:confirmed");
  const [edits, setEdits] = useState<Record<string, string>>(() => Object.fromEntries(drafted.map((f) => [f.ref, f.value])));
  const [busy, setBusy] = useState(false);
  const changed = Object.fromEntries(drafted.filter((f) => edits[f.ref] !== f.value).map((f) => [f.ref, edits[f.ref]]));
  const go = (body: unknown) => { setBusy(true); void send("/api/auto/reply", body); };
  return (
    <section>
      <h2>Check before it's sent</h2>
      <p>{it.role}, {it.company}. Site: {it.website}</p>
      <table><tbody>
        {(it.filled ?? []).map((f) => (
          <tr key={f.ref}>
            <td>{f.label || "A field without a name"}</td>
            <td>
              {f.source === "generated:confirmed"
                ? <><textarea aria-label={f.label} value={edits[f.ref]} onChange={(e) => setEdits({ ...edits, [f.ref]: e.target.value })} />
                    <div className="warn">Drafted for you from your resume. Change anything that isn't true.</div>
                    <Sources claims={it.generated?.[f.ref]?.claims} /></>
                : f.value}
              {f.check && <div className="warn">{f.check}</div>}
              {unsure.has(f.ref) && f.source !== "generated:confirmed" && <div className="warn">The model guessed what this field is. Check it.</div>}
            </td>
          </tr>
        ))}
        <tr><td>Resume</td><td>{it.resume?.file ?? "Not attached"}</td></tr>
      </tbody></table>
      {(it.on_page ?? []).length > 0 && <p className="soft">Already on the page, not typed by the agent: {it.on_page!.map((x) => `${x.label}: ${x.value ?? ""}`).join(", ")}</p>}
      {(it.empty ?? []).length > 0 && <p className="warn">Left empty: {it.empty!.map((x) => x.label || x.role).join(", ")}</p>}
      <Statements list={it.agree} />
      <div className="row">
        {Object.keys(changed).length > 0
          ? <button className="primary" disabled={busy} onClick={() => go({ edits: changed })}>Type my changes and review again</button>
          : <button className="primary" disabled={busy} onClick={() => go({ approve: true })}>{sendLabel(it)}</button>}
        <button disabled={busy} onClick={() => go({ approve: false })}>Don't send</button>
      </div>
    </section>
  );
}

// For tests only: a made-up job on this computer, shown under Details, never in the island.
export function PracticeJob() {
  const [notice, setNotice] = useState("");
  return (
    <section>
      <h2>Practice job (for tests)</h2>
      <p className="muted">Runs the whole flow on a made-up job on this computer. Nothing goes to a company. Follow it on Home or in the island.</p>
      <button onClick={async () => {
        try { await api.post("/api/auto/start", { url: "" }); setNotice("Started."); }
        catch (e) { setNotice(e instanceof ApiError && typeof e.detail === "string" ? e.detail : "That didn't work."); }
      }}>Run the practice job</button>
      {notice && <p className="muted">{notice}</p>}
    </section>
  );
}

// Take control and Resume, here too, for when the island isn't running.
function Control({ s, send }: { s: AutoState; send: (p: string, b: unknown) => Promise<void> }) {
  if (!["working", "ask", "review"].includes(s.phase)) return null;
  if (s.control)
    return <section className="warn"><h2>{s.phase === "working" ? "Stopping after this action" : "You have control"}</h2>
      <p>Use the agent's browser. I note what you click and choose, never what you type, passwords or codes, so I can learn the steps; you decide whether I keep them.</p>
      <button className="primary" onClick={() => send("/api/auto/control", { action: "resume" })}>Resume</button></section>;
  if (s.interrupt?.paused) return null;
  return <p><button onClick={() => send("/api/auto/control", { action: "take" })}>Take control</button>{" "}
    <span className="soft">Use the agent's browser yourself; I stop between two actions until you press Resume.</span></p>;
}

