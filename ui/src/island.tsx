// The floating island: the one-screen flow in a small window of its own (app/island.py) that stays on
// top while the agent works in its browser. One line while working; it opens by itself when it needs
// an answer, when the form is ready to check, or when a run ends, and closes when the work goes on.
//
// It is the product's own page, never inside a job site. Text from job pages goes in as React text.
// Nothing is sent to an employer from here except by the submit button on the review.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, Interrupt, Question } from "./api";
import { AutoState, NEXT_CHOICES, Sources } from "./home";
import { clock, GONE_AFTER, openOnChange, Phase, title, tone, USE_CHOICES } from "./island-logic";

declare global {
  interface Window { pywebview?: { api?: { fit?: (w: number, h: number) => void; quit?: () => void } } }
}

type Send = (path: string, body: unknown) => Promise<boolean>;

const TAKE = "Use the agent's browser yourself. The agent stops between two actions and does nothing there until you press Resume.";
// Observation is on while the user has control, and they're told so (the agent's browser also shows it).
const WATCHING = "While you have control I note what you click and choose, never what you type, passwords or codes, so I can learn the steps. You decide whether I keep them.";

export function Island() {
  const [s, setS] = useState<AutoState | null>(null);
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const phase = useRef<Phase | null>(null);
  const lost = useRef(0);
  const root = useRef<HTMLDivElement>(null);

  const apply = (d: AutoState) => {
    const change = openOnChange(phase.current, d.phase);
    phase.current = d.phase;
    if (change !== null) setOpen(change);
    if (d.control) setOpen(false);
    setS(d);
  };

  useEffect(() => {
    document.body.className = "isle-body";
    let alive = true;
    const tick = async () => {
      try {
        const d = await api.get<AutoState>("/api/auto/state?island=1");
        lost.current = 0;
        if (alive) apply(d);
      } catch {
        // The app is gone (closed, or started again with a new key): the island goes too.
        if (++lost.current >= GONE_AFTER) window.pywebview?.api?.quit?.();
      }
    };
    void tick();
    const t = window.setInterval(tick, 1000);
    return () => { alive = false; window.clearInterval(t); };
  }, []);

  // The window is as big as what it shows. island.py resizes it without taking the keyboard.
  useLayoutEffect(() => {
    const fit = () => {
      const box = root.current?.getBoundingClientRect();
      if (box) window.pywebview?.api?.fit?.(Math.ceil(box.width), Math.ceil(box.height));
    };
    fit();
    window.addEventListener("pywebviewready", fit);
    return () => window.removeEventListener("pywebviewready", fit);
  });

  const send: Send = async (path, body) => {
    setNotice(""); setBusy(true);
    try { await api.post(path, body); apply(await api.get<AutoState>("/api/auto/state?island=1")); return true; }
    catch (e) { setNotice(e instanceof ApiError && typeof e.detail === "string" ? e.detail : "That didn't go through. Try again."); return false; }
    finally { setBusy(false); }
  };

  if (!s) return <div ref={root} className="pill" data-tone="work"><span>Starting</span></div>;
  const control = !!s.control;
  const t = tone(s.phase, control);
  const name = title(s.phase, s.message, s.steps, control);
  const last = s.steps.at(-1);

  const take = () => send("/api/auto/control", { action: "take" });
  if (!open) {
    return (
      <div ref={root} className="pill pywebview-drag-region" data-tone={t} role="status"
        title={control ? WATCHING : undefined}>
        <span>{name}</span>
        {control && <small className="watching">noting clicks</small>}
        {s.phase === "working" && !control && last && <time>{clock(s.now - last.started)}</time>}
        {s.phase === "working" && !control && <button disabled={busy} title={TAKE} onClick={take}>Take control</button>}
        {control
          ? <button disabled={busy} onClick={() => send("/api/auto/control", { action: "resume" })}>Resume</button>
          : <button className="grow" aria-label="Open" title="Open" onClick={() => setOpen(true)}>▾</button>}
      </div>
    );
  }

  const waiting = s.phase === "ask" || s.phase === "review";
  return (
    <div ref={root} className="panel">
      <div className="state pywebview-drag-region" data-tone={t} role="status">
        <div className="now"><h2>{name}</h2>
          <button className="shrink" aria-label="Make it small" title="Make it small" onClick={() => setOpen(false)}>▴</button></div>
        {s.job && <div className="job" title={`${s.job.title}, ${s.job.company}`}>{s.job.title}, {s.job.company}</div>}
      </div>
      <div className="body">
        {notice && <p className="bad">{notice}</p>}
        {(s.interrupt?.notes ?? []).map((n) => <p key={n} className="note">{n}</p>)}
        {s.phase === "ask" && s.interrupt && !s.interrupt.paused && <Ask key={s.interrupt.task_id + s.steps.length} it={s.interrupt} send={send} busy={busy} />}
        {s.phase === "review" && s.interrupt && <Review key={s.interrupt.nonce} it={s.interrupt} send={send} busy={busy} />}
        {s.phase === "working" && <p>{last?.text ?? "Working"}</p>}
        {(s.phase === "done" || s.phase === "failed" || s.phase === "scored") && <p>{s.message}</p>}
        {(s.phase === "idle" || s.phase === "done" || s.phase === "failed" || s.phase === "scored") && <Start send={send} busy={busy} />}
        {s.saved.length > 0 && s.phase !== "ask" && <p className="soft">Saved for next time: {s.saved.join(", ")}</p>}
      </div>
      {(waiting || s.phase === "working") && (
        <div className="foot">
          <button className="other" disabled={busy} title={TAKE} onClick={take}>Take control</button>
        </div>
      )}
    </div>
  );
}

function Start({ send, busy }: { send: Send; busy: boolean }) {
  const [url, setUrl] = useState("");
  const go = () => { if (url.trim()) void send("/api/auto/start", { url: url.trim() }); };
  return (
    <div className="start">
      <input type="text" placeholder="Paste a job link" aria-label="Job link" value={url}
        onChange={(e) => setUrl(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(); }} />
      <button className="go" disabled={busy || !url.trim()} onClick={go}>Start</button>
      <p className="soft">Real job sites are read and scored; filling them stays off until you turn it on. <a href="/" target="_blank" rel="noreferrer">Open my profile</a></p>
    </div>
  );
}

// One question at a time.
function Ask({ it, send, busy }: { it: Interrupt; send: Send; busy: boolean }) {
  const questions = it.questions ?? [];
  const learned = it.learned_skill && !it.learned_skill.decided ? it.learned_skill : null;
  const [skillChoice, setSkillChoice] = useState<boolean | null>(null);
  const [at, setAt] = useState(0);
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(questions.map((q) => [q.ref, q.proposed ?? ""])));
  const [keep, setKeep] = useState<Record<string, boolean>>(() => Object.fromEntries(questions.map((q) => [q.ref, !!q.memory?.default])));
  const q: Question | undefined = questions[Math.min(at, questions.length - 1)];
  const more = at < questions.length - 1;
  const finish = (confirm_skill: boolean | null = skillChoice) => send("/api/auto/reply", {
    answers: values, remember: Object.keys(keep).filter((k) => keep[k]), ...(confirm_skill === null ? {} : { confirm_skill }) });
  const skillBox = learned && (
    <div className="learned">
      <p className="what">I learned these steps{learned.host ? ` on ${learned.host}` : ""}:</p>
      <ol>{(learned.plain ?? learned.procedure.steps.map((x) => `${x.action} ${x.label}`)).map((x, i) => <li key={i}>{x}</li>)}</ol>
      <p className="soft">Keep them and I'll offer them the next time this comes up there. They never submit, sign in or tick a declaration.</p>
      {questions.length === 0
        ? <div className="row">
            <button className="other" disabled={busy} onClick={() => void finish(false)}>Forget</button>
            <button className="go" disabled={busy} onClick={() => void finish(true)}>Keep</button>
          </div>
        : <div className="row">
            <button className={skillChoice === false ? "go" : "other"} onClick={() => setSkillChoice(false)}>Forget</button>
            <button className={skillChoice === true ? "go" : "other"} onClick={() => setSkillChoice(true)}>Keep</button>
          </div>}
    </div>
  );
  const next = () => (more ? setAt(at + 1) : void finish());
  const foot = (
    <div className="row">
      {at > 0 && <button className="other" onClick={() => setAt(at - 1)}>Back</button>}
      <button className="go" disabled={busy} onClick={next}>{more ? "Next" : "Continue"}</button>
    </div>
  );
  if (!q) return <div className="ask">{skillBox}{!learned && foot}</div>;
  const label = q.label || "A box without a name";
  const count = questions.length > 1 && <p className="soft">Question {at + 1} of {questions.length}</p>;
  if (q.outcome === "user_only" || q.outcome === "upload")
    return <div className="ask">{at === 0 && skillBox}{count}<label className="what">{label}</label>
      <p>{q.outcome === "upload" ? q.reason : `${q.reason}. Take control to do it in the agent's browser, then press Resume, or do it there and press Continue.`}</p>{foot}</div>;
  const set = (v: string) => setValues({ ...values, [q.ref]: v });
  return (
    <div className="ask">
      {at === 0 && skillBox}
      {count}
      <label className="what" htmlFor={`a-${q.ref}`}>{label}</label>
      {(q.outcome === "confirm_next" || q.outcome === "use_skill") && <p className="warn">{q.reason}</p>}
      {q.options.length > 0
        ? <select id={`a-${q.ref}`} value={values[q.ref]} onChange={(e) => set(e.target.value)}>
            <option value="">Choose</option>
            {q.options.map((o) => <option key={o} value={o}>
              {q.outcome === "confirm_next" ? NEXT_CHOICES[o] ?? o : q.outcome === "use_skill" ? USE_CHOICES[o] ?? o : o}</option>)}
          </select>
        : q.outcome === "needs_generation"
          ? <textarea id={`a-${q.ref}`} value={values[q.ref]} onChange={(e) => set(e.target.value)} />
          : <input id={`a-${q.ref}`} type="text" value={values[q.ref]} onChange={(e) => set(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") next(); }} autoFocus />}
      {q.outcome === "needs_generation" && <p className="warn">Your resume doesn't cover this, so it needs your words.</p>}
      {q.outcome === "needs_approval" && <p className="warn">This is sensitive. It is filled only for this application.</p>}
      <Sources claims={q.claims} />
      {q.memory && (
        <label className="keep"><input type="checkbox" checked={keep[q.ref]} onChange={(e) => setKeep({ ...keep, [q.ref]: e.target.checked })} />
          {q.memory.sensitive ? "Save this. I'll still ask before using it." : "Remember this for next time"}</label>
      )}
      {foot}
    </div>
  );
}

// Every value, drafted answers editable, and nothing sent until the submit button here is pressed.
function Review({ it, send, busy }: { it: Interrupt; send: Send; busy: boolean }) {
  const drafted = (it.filled ?? []).filter((f) => f.source === "generated:confirmed");
  const unsure = new Set((it.uncertain ?? []).map((u) => u.ref));
  const [edits, setEdits] = useState<Record<string, string>>(() => Object.fromEntries(drafted.map((f) => [f.ref, f.value])));
  const changed = Object.fromEntries(drafted.filter((f) => edits[f.ref] !== f.value).map((f) => [f.ref, edits[f.ref]]));
  return (
    <div className="review">
      <dl className="slip">
        {(it.filled ?? []).map((f) => (
          <div key={f.ref} className={f.source === "generated:confirmed" ? "written" : ""}>
            <dt>{f.label || "A box without a name"}</dt>
            <dd>{f.source === "generated:confirmed"
              ? <><textarea aria-label={f.label} value={edits[f.ref]} onChange={(e) => setEdits({ ...edits, [f.ref]: e.target.value })} />
                  <span className="warn">Drafted from your resume. Change anything that isn't true.</span>
                  <Sources claims={it.generated?.[f.ref]?.claims} /></>
              : f.value}
              {unsure.has(f.ref) && f.source !== "generated:confirmed" && <span className="warn"> I guessed what this box is for. Check it.</span>}</dd>
          </div>
        ))}
        <div><dt>Resume</dt><dd>{it.resume?.file ?? "Not attached"}</dd></div>
      </dl>
      {(it.empty ?? []).length > 0 && <p className="warn">Left empty: {it.empty!.map((x) => x.label || x.role).join(", ")}</p>}
      <div className="row">
        <button className="other" disabled={busy} onClick={() => send("/api/auto/reply", { approve: false })}>Don't send</button>
        {Object.keys(changed).length > 0
          ? <button className="go" disabled={busy} onClick={() => send("/api/auto/reply", { edits: changed })}>Type my changes</button>
          : <button className="go" disabled={busy} onClick={() => send("/api/auto/reply", { approve: true })}>{it.submit_label || "Submit"}</button>}
      </div>
    </div>
  );
}
