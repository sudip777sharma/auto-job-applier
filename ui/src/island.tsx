// The floating island: the one-screen flow in a small window of its own (app/island.py) that stays on
// top while the agent works in its browser. One line while working; it opens by itself when it needs
// an answer, when the form is ready to check, or when a run ends, and closes when the work goes on.
//
// It is the product's own page, never inside a job site. Text from job pages goes in as React text.
// Nothing is sent to an employer from here except by the submit button on the review.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError, Filled, Interrupt, Question } from "./api";
import { AutoState, Jobs, More, NEXT_CHOICES, Now, own, Own, OwnAnswer, Results, secs, sendLabel, Sources, split, Statements } from "./home";
import { clock, GONE_AFTER, openOnChange, Phase, short, title, tone, USE_CHOICES, yesOrNo } from "./island-logic";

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
    // Looked at more often while the app works, so that a form that is ready shows at once.
    let t = 0;
    const again = async () => { await tick(); if (alive) t = window.setTimeout(again, phase.current === "working" && lost.current === 0 ? 350 : 1000); };
    void again();
    return () => { alive = false; window.clearTimeout(t); };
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
  const chrome = s.phase === "ask" && s.interrupt?.questions?.[0]?.key === "own_chrome" ? s.own : null;
  const name = title(s.phase, s.message, s.steps, control, chrome);
  const last = s.steps.at(-1);

  const take = () => send("/api/auto/control", { action: "take" });
  if (!open) {
    return (
      <div ref={root} className="pill pywebview-drag-region" data-tone={t} role="status"
        title={control ? WATCHING : undefined}>
        <span className={s.phase === "working" && !control ? "live" : ""} data-kind={s.doing?.kind ?? "do"}>
          {s.phase === "working" && !control ? s.doing?.text ?? name : name}</span>
        {control && <small className="watching">noting clicks</small>}
        {s.phase === "working" && !control && last && <time title={`This step: ${name}`}>{clock(s.now - (s.doing ?? last).started)}</time>}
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
        {s.job && <div className="job" title={`${s.job.title}, ${s.job.company}`}>
          {s.filling && s.filling.of > 1 ? `${s.filling.n} of ${s.filling.of}: ` : ""}{s.job.title}, {s.job.company}</div>}
        {waiting && s.next && <div className="job">Next: {s.next.company}, {s.next.ready ? "ready" : "being filled now"}</div>}
      </div>
      <div className="body">
        {notice && <p className="bad">{notice}</p>}
        {(s.interrupt?.notes ?? []).map((n) => <p key={n} className="note">{n}</p>)}
        {chrome && s.interrupt && <InChrome own={chrome} reason={s.interrupt.questions?.[0]?.reason ?? ""} send={send} busy={busy} />}
        {s.phase === "ask" && s.interrupt && !s.interrupt.paused && !chrome && <Ask key={s.interrupt.task_id + s.steps.length} it={s.interrupt} send={send} busy={busy} />}
        {s.phase === "review" && s.interrupt && <Review key={s.interrupt.nonce} it={s.interrupt} send={send} busy={busy} />}
        {s.phase === "working" && <Now s={s} />}
        {(s.phase === "done" || s.phase === "failed" || s.phase === "scored") && <p>{s.message}</p>}
        {(s.phase === "found" || s.phase === "done") && <More s={s} send={send} />}
        {!!s.helper && (s.phase === "found" || s.phase === "idle" || s.phase === "done") && <details className="helper"><summary>Put my helper into your Chrome. One minute, once</summary>
          <p>Some companies refuse the app's own browser, or mail you a code. With the helper, their forms open in your own Chrome, already filled, and you press Submit there.</p>
          <SetUp folder={s.helper} />
          <p className="soft">This line goes away when it's there.</p></details>}
        {s.phase === "found" && s.found && <><p className="soft">{s.message}.</p><Jobs key={s.found.at} found={s.found} send={send} busy={busy} /></>}
        {(s.results ?? []).length > 0 && s.phase !== "ask" && s.phase !== "review" && <Results s={s} />}
        {(s.phase === "idle" || s.phase === "done" || s.phase === "failed" || s.phase === "scored") && <Start send={send} busy={busy} />}
        {s.steps.length > 0 && s.phase !== "idle" && <Progress s={s} />}
        {s.saved.length > 0 && s.phase !== "ask" && <p className="soft">Saved for next time: {s.saved.join(", ")}</p>}
      </div>
      {(waiting || s.phase === "working") && (
        <div className="foot">
          {!chrome && <button className="other" disabled={busy} title={TAKE} onClick={take}>Take control</button>}
          {waiting && <button className="other" disabled={busy} title="Leave this form. Nothing is sent."
            onClick={() => void send("/api/auto/skip", {})}>{s.filling && s.filling.n < s.filling.of ? "Skip to the next job" : "Leave this form"}</button>}
        </div>
      )}
    </div>
  );
}

// Every step of this run: what is done, what is running, and how long each took. While it works, also the last few
// things it did. While it waits for the user, one line that opens.
function Progress({ s }: { s: AutoState }) {
  const list = (
    <ol className="steps">{s.steps.map((x, i) => (
      <li key={i} className={x.ended ? "over" : "now"}><span>{short(x.text)}</span><time>{secs((x.ended ?? s.now) - x.started)}</time></li>))}</ol>
  );
  const recent = (s.activity ?? []).filter((a) => a.ended && a.text !== "Reading the page").slice(-5).reverse();
  if (s.phase !== "working") return <details className="progress"><summary>Progress</summary>{list}</details>;
  return (
    <div className="progress">{list}
      {recent.length > 0 && <ul className="recent">{recent.map((a) => <li key={a.n}><span>{a.text}</span><time>{secs(a.ended! - a.started)}</time></li>)}</ul>}
    </div>
  );
}

function Start({ send, busy }: { send: Send; busy: boolean }) {
  const [url, setUrl] = useState("");
  const go = () => { if (url.trim()) void send("/api/auto/start", { url: url.trim() }); };
  return (
    <div className="start">
      <button className="go" disabled={busy} onClick={() => void send("/api/auto/find", {})}>Find jobs for me</button>
      <p className="soft">Or give me one job:</p>
      <input type="text" placeholder="Paste a job link" aria-label="Job link" value={url}
        onChange={(e) => setUrl(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") go(); }} />
      {url.trim() && <button className="go" disabled={busy} onClick={go}>Start</button>}
      <p className="soft"><button className="link" onClick={() => void send("/api/open", { to: "/?page=memory" })}>What I remember about you</button></p>
    </div>
  );
}

// What to put on one screen: values the app already has, to confirm together; then each new question by itself;
// then the consents and personal questions together, since only the user's own press answers them.
export function pages(questions: Question[]): Question[][] {
  const known = questions.filter((q) => !own(q) && !!q.proposed && (q.outcome === "needs_approval" || q.outcome === "needs_user"));
  const mine = questions.filter(own);
  const rest = questions.filter((q) => !known.includes(q) && !mine.includes(q));
  return [...(known.length > 1 ? [known] : known.map((q) => [q])), ...rest.map((q) => [q]), ...(mine.length ? [mine] : [])];
}

function Control({ q, value, set, enter }: { q: Question; value: string; set: (v: string) => void; enter?: () => void }) {
  const say = (o: string) => (q.outcome === "confirm_next" ? NEXT_CHOICES[o] ?? o : q.outcome === "use_skill" ? USE_CHOICES[o] ?? o : o);
  if (q.options.length > 0 && q.options.length <= 3 && q.options.every((o) => say(o).length <= 34))
    return <div className="yesno" role="radiogroup" aria-label={q.label}>{q.options.map((o) =>
      <button key={o} role="radio" aria-checked={value === o} className={value === o ? "go" : "other"} onClick={() => set(o)}>{say(o)}</button>)}</div>;
  if (q.options.length > 0)
    return <select id={`a-${q.ref}`} value={value} onChange={(e) => set(e.target.value)}>
      <option value="">Choose</option>
      {q.options.map((o) => <option key={o} value={o}>{say(o)}</option>)}
    </select>;
  if (q.outcome === "needs_generation")
    return <textarea id={`a-${q.ref}`} value={value} onChange={(e) => set(e.target.value)} />;
  return <>
    {yesOrNo(q.label) && <div className="yesno">{["Yes", "No"].map((x) =>
      <button key={x} className={value === x ? "go" : "other"} onClick={() => set(x)}>{x}</button>)}</div>}
    <input id={`a-${q.ref}`} type="text" value={value} onChange={(e) => set(e.target.value)}
      onKeyDown={(e) => { if (e.key === "Enter") enter?.(); }} autoFocus={!!enter} /></>;
}

function Ask({ it, send, busy }: { it: Interrupt; send: Send; busy: boolean }) {
  const questions = it.questions ?? [];
  const screens = pages(questions);
  const learned = it.learned_skill && !it.learned_skill.decided ? it.learned_skill : null;
  const [skillChoice, setSkillChoice] = useState<boolean | null>(null);
  const [at, setAt] = useState(0);
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(questions.map((q) => [q.ref, q.proposed ?? ""])));
  const [keep, setKeep] = useState<Record<string, boolean>>(() => Object.fromEntries(questions.map((q) => [q.ref, !!q.memory?.default])));
  const screen = screens[Math.min(at, screens.length - 1)] ?? [];
  const more = at < screens.length - 1;
  const finish = (confirm_skill: boolean | null = skillChoice) => send("/api/auto/reply", {
    ...split(questions, values), remember: Object.keys(keep).filter((k) => keep[k]), ...(confirm_skill === null ? {} : { confirm_skill }) });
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
  const confirming = screen.length > 1 && !own(screen[0]);
  const foot = (
    <div className="row">
      {at > 0 && <button className="other" onClick={() => setAt(at - 1)}>Back</button>}
      <button className="go" disabled={busy} onClick={next}>{confirming ? "These are right" : more ? "Next" : "Continue"}</button>
    </div>
  );
  if (screen.length === 0) return <div className="ask">{skillBox}{!learned && foot}</div>;
  const head = <>{at === 0 && skillBox}{screens.length > 1 && <p className="soft">Question {at + 1} of {screens.length}</p>}</>;
  const put = (q: Question) => (v: string) => setValues({ ...values, [q.ref]: v });
  const name = (q: Question) => q.label.replace(/[*\u2731]/g, "").trim() || "A box without a name";
  const again = it.again ? "This is still open on the form. " : "";

  if (own(screen[0])) {
    const kept = screen.filter((q) => q.memory);
    return <div className="ask">{head}
      {screen.map((q) => <div className="mine" key={q.ref}><p className="what">{name(q)}</p>
        <OwnAnswer q={q} value={values[q.ref]} set={put(q)} />
        {q.saved && <p className="warn">You saved {q.saved}, but this form doesn't offer that.</p>}</div>)}
      {kept.length > 0 && <label className="keep"><input type="checkbox" checked={kept.every((q) => keep[q.ref])}
        onChange={(e) => setKeep({ ...keep, ...Object.fromEntries(kept.map((q) => [q.ref, e.target.checked])) })} />
        <span>Remember {kept.length === 1 ? "this" : "these"} for every form. {kept.length === 1 ? "It stays" : "They stay"} on this computer.</span></label>}
      {(again || screen.some((q) => q.kind === "declaration")) && <p className="soft">{again}{screen.some((q) => q.kind === "declaration")
        ? "I agree to something only when you say so here, and never remember it." : ""}</p>}{foot}</div>;
  }
  if (confirming)
    return <div className="ask">{head}<p className="what">Are these still right?</p>
      {screen.map((q) => <div className="known" key={q.ref}><label htmlFor={`a-${q.ref}`}>{name(q)}</label>
        <Control q={q} value={values[q.ref]} set={put(q)} />
        <span className="soft">{sentence(q.reason)}</span></div>)}{foot}</div>;

  const q = screen[0];
  if (q.key === "site_code")  // typed on the site's own page, by the user; the app goes on by itself when the site says it arrived
    return <div className="ask">{head}<label className="what">{name(q)}</label><p>{q.reason}.</p>
      <div className="row"><button className="other" disabled={busy} onClick={next}>It's done, look now</button></div></div>;
  if (q.outcome === "user_only" || q.outcome === "upload")
    return <div className="ask">{head}<label className="what">{name(q)}</label>
      <p>{q.outcome === "upload" ? q.reason : `${again}${q.reason}. Take control to do it in the agent's browser, then press Resume, or do it there and press Continue.`}</p>{foot}</div>;
  return (
    <div className="ask">
      {head}
      <label className="what" htmlFor={`a-${q.ref}`}>{name(q)}</label>
      {(q.outcome === "confirm_next" || q.outcome === "use_skill" || q.outcome === "verification_failed" || q.tell) && <p className="warn">{q.reason}.</p>}
      <Control key={q.ref} q={q} value={values[q.ref]} set={put(q)} enter={next} />
      {q.outcome === "needs_generation" && <p className="warn">Your resume doesn't cover this, so it needs your words.</p>}
      {q.outcome === "needs_approval" && <p className="warn">Check this one: {q.reason}.</p>}
      {q.saved && <p className="warn">You saved {q.saved}, but this form doesn't offer that.</p>}
      {q.outcome === "needs_user" && q.proposed && <p className="warn">This is {q.reason}.</p>}
      <Sources claims={q.claims} />
      {q.memory && (
        <label className="keep"><input type="checkbox" checked={!!keep[q.ref]} onChange={(e) => setKeep({ ...keep, [q.ref]: e.target.checked })} />
          Remember this for next time</label>
      )}
      {foot}
    </div>
  );
}

// A form for a site that takes no application from the app's browser. The extension in the user's own Chrome has filled it
// there; the user checks it and presses Submit on the page. The first time, the extension has to be put into Chrome.
function InChrome({ own, reason, send, busy }: { own: Own; reason: string; send: Send; busy: boolean }) {
  const here = own.or_here && <button className="other" disabled={busy} onClick={() => void send("/api/auto/own", { action: "here" })}>Send it from the app instead</button>;
  if (!own.ready)
    return <div className="ask">
      <p>{reason}.</p>
      <p>Do this once, it takes a minute:</p>
      <SetUp folder={own.folder} />
      <p className="soft">Is it in the list already? Then switch it on there. I notice it by myself and open the form. It only fills what I give it, and it never presses Submit.</p>
      {here && <div className="row">{here}</div>}
    </div>;
  return <div className="ask">
    {own.stage === "opening" && <p>I'm opening the form in your own Chrome and filling it there.</p>}
    {own.stage === "filled" && <p>{own.filled} answers and your resume are in the form in your Chrome. Check it there and press Submit. I go on by myself when it arrived.</p>}
    {own.stage === "pressed" && <p>You pressed Submit. I'm waiting for the site to say that it arrived.</p>}
    {own.stage === "refused" && <p className="warn">The site said: {own.said} It's filled again in your Chrome. Press Submit once more, or skip this one.</p>}
    {(own.missing ?? []).length > 0 && <p className="warn">Fill these yourself there: {own.missing!.join(", ")}</p>}
    <div className="row">
      <button className="other" disabled={busy} onClick={() => void send("/api/auto/own", { action: "open" })}>Open it again</button>
      <button className="other" disabled={busy} onClick={() => void send("/api/auto/own", { action: "sent" })}>It went through</button>
      {here}
    </div>
  </div>;
}

function SetUp({ folder }: { folder: string }) {
  const [copied, setCopied] = useState("");
  const copy = (text: string) => void navigator.clipboard?.writeText(text).then(() => setCopied(text), () => setCopied(""));
  const Copy = ({ text }: { text: string }) => <button className="link" onClick={() => copy(text)}>{copied === text ? "Copied" : "Copy"}</button>;
  return <ol className="setup">
    <li>Open this address in your own Chrome: <code>chrome://extensions</code> <Copy text="chrome://extensions" /></li>
    <li>Turn on <b>Developer mode</b>, at the top right, and leave it on. Without it Chrome switches the helper off.</li>
    <li>Press <b>Load unpacked</b> and choose this folder: <code>{folder}</code> <Copy text={folder} /></li>
  </ol>;
}

const sentence = (text: string) => (text ? text[0].toUpperCase() + text.slice(1) : "");

// Every value, and nothing sent until the button here is pressed. What the app picked, reused or finds sensitive comes
// first. Any value can be changed here, and the change is remembered for the next form.
function Review({ it, send, busy }: { it: Interrupt; send: Send; busy: boolean }) {
  const filled = it.filled ?? [];
  const drafted = (f: Filled) => f.source === "generated:confirmed";
  const unsure = new Set((it.uncertain ?? []).map((u) => u.ref));
  const [edits, setEdits] = useState<Record<string, string>>(() => Object.fromEntries(filled.filter(drafted).map((f) => [f.ref, f.value])));
  const changed = Object.fromEntries(filled.filter((f) => (edits[f.ref] ?? "").trim() && edits[f.ref] !== f.value).map((f) => [f.ref, edits[f.ref]]));
  const first = filled.filter((f) => f.check), rest = filled.filter((f) => !f.check);
  const agreeing = (it.agree ?? []).length;
  const set = (f: Filled) => (v: string) => setEdits({ ...edits, [f.ref]: v });
  const row = (f: Filled) => (
    <div key={f.ref} className={drafted(f) ? "written" : ""}>
      <dt>{f.label.replace(/[*\u2731]/g, "").trim() || "A box without a name"}</dt>
      <dd>{drafted(f)
        ? <><textarea aria-label={f.label} value={edits[f.ref]} onChange={(e) => set(f)(e.target.value)} />
            <span className="warn">Drafted from your resume. Change anything that isn't true.</span>
            <Sources claims={it.generated?.[f.ref]?.claims} /></>
        : f.ref in edits
          ? <Control q={{ ref: f.ref, label: f.label, role: f.role ?? "textbox", options: f.options ?? [], outcome: "needs_user", reason: "", proposed: f.value }}
              value={edits[f.ref]} set={set(f)} />
          : <>{f.value} {!f.source.startsWith("user:agreed") && <button className="link" onClick={() => set(f)(f.value)}>Change</button>}</>}
        {f.check && <span className="soft why">{f.check}</span>}
        {unsure.has(f.ref) && !drafted(f) && <span className="warn"> I guessed what this box is for. Check it.</span>}</dd>
    </div>
  );
  return (
    <div className="review">
      <p className="soft">{filled.length + (it.resume?.file ? 1 : 0)} things go in{agreeing > 0 ? `, and sending agrees to ${agreeing === 1 ? "one statement" : `${agreeing} statements`}` : ""}. Scroll to check them all.</p>
      {first.length > 0 && <><p className="what">Look at these first</p><dl className="slip first">{first.map(row)}</dl><p className="what">The rest</p></>}
      <dl className="slip">
        {rest.map(row)}
        <div><dt>Resume</dt><dd>{it.resume?.file ?? "Not attached"}{it.resume?.file && <> <button className="link"
          onClick={() => void send("/api/open", { to: `/api/applications/${it.task_id}/resume` })}>See it</button></>}
          {it.resume?.ordered && <span className="soft"> Your words, in order for this job.</span>}</dd></div>
      </dl>
      {(it.empty ?? []).length > 0 && <p className="warn">Left empty: {it.empty!.map((x) => x.label || x.role).join(", ")}</p>}
      <Statements list={it.agree} />
      <div className="row">
        <button className="other" disabled={busy} onClick={() => send("/api/auto/reply", { approve: false })}>Don't send</button>
        {Object.keys(changed).length > 0
          ? <button className="go" disabled={busy} onClick={() => send("/api/auto/reply", { edits: changed })}>Type my changes</button>
          : <button className="go" disabled={busy} onClick={() => send("/api/auto/reply", { approve: true })}>{sendLabel(it)}</button>}
      </div>
    </div>
  );
}
