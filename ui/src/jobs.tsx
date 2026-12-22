import { useState } from "react";
import { api, ApiError, Doc, Interrupt, Job, TaskInfo } from "./api";
import { useData, usePoll } from "./hooks";

const done = (t: TaskInfo) => t.status !== "running" && t.status !== "queued";

export function Jobs({ onApply }: { onApply: (taskId: string) => void }) {
  const jobs = useData<Job[]>("/api/jobs");
  const resumes = useData<Doc[]>("/api/documents");
  const [form, setForm] = useState({ site: "naukri", query: "", location: "", url: "", open_top: 5 });
  const [taskId, setTaskId] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [applyFor, setApplyFor] = useState<Job | null>(null);
  const [applyUrl, setApplyUrl] = useState("");
  const [resumeId, setResumeId] = useState<string>("");
  const task = usePoll<TaskInfo>(taskId ? `/api/tasks/${taskId}` : null, 1500, (t) => {
    if (done(t)) void jobs.reload();
    return done(t);
  });

  const start = async () => {
    setMsg(null);
    try {
      const r = await api.post<{ task_id: string }>("/api/discover", { ...form, url: form.url || null });
      setTaskId(r.task_id);
    } catch (e) { setMsg((e as Error).message); }
  };
  const approveDomain = async (host: string) => {
    await api.post("/api/domains", { host, status: "approved", note: "approved from discovery" });
    await start();
  };
  const apply = async () => {
    if (!applyFor) return;
    try {
      const r = await api.post<{ task_id: string }>("/api/applications", {
        job_id: applyFor.id, url: applyUrl || null, resume_document_id: resumeId ? Number(resumeId) : null,
      });
      onApply(r.task_id);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setMsg(`Pick a resume: ${JSON.stringify(e.detail)}`);
      else setMsg((e as Error).message);
    }
  };

  const result = task?.result as { needs_domain?: string; blocker?: { kind: string; detail: string }; listings?: number; seconds?: number; errors?: string[] } | null;
  return (
    <>
      <section>
        <h2>Find jobs</h2>
        <div className="row">
          <select value={form.site} onChange={(e) => setForm({ ...form, site: e.target.value })}>
            <option value="naukri">Naukri search</option><option value="indeed">Indeed search</option>
            <option value="url">A URL (job, search or careers page)</option><option value="current_page">The page open in the agent browser</option>
          </select>
          {(form.site === "naukri" || form.site === "indeed") && <>
            <input placeholder="query, e.g. Java backend developer" value={form.query} onChange={(e) => setForm({ ...form, query: e.target.value })} />
            <input placeholder="location" value={form.location} onChange={(e) => setForm({ ...form, location: e.target.value })} /></>}
          {form.site === "url" && <input placeholder="https://…" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} style={{ minWidth: 340 }} />}
          <label>open top <input type="number" min={0} max={15} value={form.open_top} onChange={(e) => setForm({ ...form, open_top: Number(e.target.value) })} style={{ width: 60 }} /></label>
          <button className="act" disabled={task?.status === "running"} onClick={start}>Search</button>
        </div>
        <p className="muted">Pages are opened at a human pace with pauses. If a site asks you to sign in or shows a human check, do it yourself in the agent browser, then search again.</p>
        {task && <div className="banner">Search: {task.status}{result?.listings !== undefined && ` · ${result.listings} listings · ${result.seconds}s`}
          {task.error && <div className="bad">{task.error}</div>}
          {result?.needs_domain && <div>The agent hasn't been allowed on <b>{result.needs_domain}</b>.{" "}
            <button className="act" onClick={() => approveDomain(result.needs_domain!)}>Allow {result.needs_domain} and retry</button></div>}
          {result?.blocker && <div className="warn">{result.blocker.detail}. Please handle it in the agent browser, then search again.</div>}
          {result?.errors?.map((e) => <div key={e} className="bad">{e}</div>)}
        </div>}
        {msg && <div className="err">{msg}</div>}
      </section>

      {applyFor && <section>
        <h2>Apply: {applyFor.title} · {applyFor.company}</h2>
        <div className="row">
          <input placeholder="application form URL (leave empty to use the job page)" value={applyUrl} onChange={(e) => setApplyUrl(e.target.value)} style={{ minWidth: 380 }} />
          <select value={resumeId} onChange={(e) => setResumeId(e.target.value)}>
            <option value="">Pick the best resume for me</option>
            {resumes.data?.filter((d) => d.kind === "resume" && !d.archived).map((d) => <option key={d.id} value={d.id}>{d.title} v{d.version}</option>)}
          </select>
          <button className="act" onClick={apply}>Start</button>
          <button className="ghost" onClick={() => setApplyFor(null)}>Close</button>
        </div>
      </section>}

      <section>
        <h2>Jobs ({jobs.data?.length ?? 0})</h2>
        <table><thead><tr><th>Score</th><th>Role</th><th>Why</th><th /></tr></thead>
          <tbody>{jobs.data?.map((j) => (
            <tr key={j.id}>
              <td className="score">{j.score ?? "–"}</td>
              <td><a href={j.url} target="_blank" rel="noreferrer">{j.title}</a><div className="muted">{j.company} · {j.location} · {j.source}</div>
                {j.application_status && <span className="pill">{j.application_status}</span>}</td>
              <td>{j.match ? <>{j.match.hard_reject && <div className="bad">{j.match.hard_reject}</div>}
                <ul style={{ margin: 0, paddingLeft: 16 }}>{j.match.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
                <span className="muted">confidence {j.match.confidence}</span></> : <span className="muted">not analysed</span>}</td>
              <td><button className="ghost" onClick={() => { setApplyFor(j); setApplyUrl(""); }}>Apply…</button></td>
            </tr>))}</tbody></table>
      </section>
    </>
  );
}

function Questions({ it, taskId }: { it: Interrupt; taskId: string }) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [control, setControl] = useState<{ started: number } | null>(null);
  const [goal, setGoal] = useState("");
  const [busy, setBusy] = useState(false);
  const send = async (payload: Record<string, unknown>) => {
    setBusy(true);
    try { await api.post(`/api/applications/${taskId}/resume`, { payload }); } finally { setBusy(false); }
  };
  const handBack = async () => {
    const now = (await api.get<{ ms: number }>("/api/time")).ms;
    await send({ answers, handoff: { started_ms: control!.started, ended_ms: now, goal: goal || "complete this step" } });
    setControl(null);
  };
  const skill = it.learned_skill && !it.learned_skill.decided ? it.learned_skill : null;

  return (
    <section>
      <h2>The agent needs you</h2>
      {control && <div className="banner"><b>Observing your actions in the agent browser.</b> Typed text is never recorded; clicks and choices are, by label.
        <div className="row"><input placeholder="what are you doing? e.g. pick the notice period from the custom dropdown" value={goal} onChange={(e) => setGoal(e.target.value)} style={{ minWidth: 380 }} />
          <button className="act" disabled={busy} onClick={handBack}>Hand back</button></div></div>}
      {skill && <div className="banner">I learned a procedure from what you did: <b>{skill.name}</b> — {skill.purpose}
        <ol>{skill.procedure.steps.map((s, i) => <li key={i}>{s.action} {s.role} “{s.label}”</li>)}</ol>
        <button className="act" disabled={busy} onClick={() => send({ answers: {}, confirm_skill: true })}>Keep it (validate on this page)</button>{" "}
        <button className="ghost" disabled={busy} onClick={() => send({ answers: {}, confirm_skill: false })}>Discard</button></div>}
      {it.visual && <p className="muted">Screen check: {it.visual.error ?? `${Math.round((it.visual.agreement ?? 0) * 100)}% of visible text matches the page structure`}
        {it.visual.only_visual.length > 0 && ` · seen only on screen: ${it.visual.only_visual.join(", ")}`}</p>}
      <table><tbody>{(it.questions ?? []).map((q) => (
        <tr key={q.ref + q.outcome}>
          <td><b>{q.label || "(unlabelled field)"}</b><div className="muted">{q.reason}</div></td>
          <td>{q.outcome === "user_only" ? <span className="warn">Only you can do this. Do it in the agent's browser (the separate Chrome window this app opened, marked "Agent browser" at the bottom-left), then press Continue.</span>
            : q.outcome === "upload" ? <span className="warn">{q.reason}</span>
            : q.options.length ? <select value={answers[q.ref] ?? q.proposed ?? ""} onChange={(e) => setAnswers({ ...answers, [q.ref]: e.target.value })}>
              <option value="">—</option>{q.options.map((o) => <option key={o}>{o}</option>)}</select>
            : q.outcome === "needs_generation" ? <textarea value={answers[q.ref] ?? ""} onChange={(e) => setAnswers({ ...answers, [q.ref]: e.target.value })} />
            : q.outcome === "confirm_generated" ? <div>
                <textarea value={answers[q.ref] ?? q.proposed ?? ""} onChange={(e) => setAnswers({ ...answers, [q.ref]: e.target.value })} />
                {(q.claims ?? []).map((c, i) => <div key={i} className="muted"><p>{c.text}</p>{c.sources.map((src, j) => <div key={j}><b>{src.citation}</b><pre>{src.text}</pre></div>)}</div>)}
                <div className="muted">A draft from your documents. Check each sentence against its source; Continue types this text in.</div></div>
            : <input value={answers[q.ref] ?? q.proposed ?? ""} onChange={(e) => setAnswers({ ...answers, [q.ref]: e.target.value })} />}
            {q.outcome === "needs_approval" && <div className="muted">Verified value shown; continuing approves it for this application.</div>}</td>
        </tr>))}</tbody></table>
      <div className="row">
        <button className="act" disabled={busy || !!control} onClick={() => send({
          answers: Object.fromEntries(Object.entries({
            ...Object.fromEntries((it.questions ?? []).filter((q) => (q.outcome === "needs_approval" || q.outcome === "confirm_generated") && q.proposed).map((q) => [q.ref, q.proposed!])),
            ...answers,
          }).filter(([, v]) => v !== "")),
        })}>Continue</button>
        {it.can_take_control && !control && <button className="ghost" onClick={async () => setControl({ started: (await api.get<{ ms: number }>("/api/time")).ms })}>Take control</button>}
      </div>
    </section>
  );
}

function Review({ it, taskId }: { it: Interrupt; taskId: string }) {
  const [busy, setBusy] = useState(false);
  const send = async (approve: boolean) => {
    setBusy(true);
    try { await api.post(`/api/applications/${taskId}/resume`, { payload: { approve, nonce: it.nonce } }); } finally { setBusy(false); }
  };
  const uncertain = new Set((it.uncertain ?? []).map((u) => u.ref));
  return (
    <section>
      <h2>Review before submitting</h2>
      <table><tbody>
        <tr><th>Company</th><td>{it.company}</td></tr><tr><th>Role</th><td>{it.role}</td></tr>
        <tr><th>Website</th><td>{it.website} <span className="muted">{it.page_url}</span></td></tr>
        <tr><th>Job on the page</th><td>{it.page_heading ?? <span className="muted">no heading</span>}</td></tr>
        <tr><th>Resume</th><td>{it.resume?.label ?? "none"} {it.resume?.file ? <span className="ok">uploaded</span> : <span className="warn">not uploaded by the agent</span>}</td></tr>
      </tbody></table>
      <h3>What the agent filled</h3>
      <table><tbody>{(it.filled ?? []).map((f) => (
        <tr key={f.ref}><td>{f.label || f.ref}</td><td>{f.value}</td>
          <td className={uncertain.has(f.ref) ? "warn" : "muted"}>{uncertain.has(f.ref) ? "check this: " : ""}{f.source}</td></tr>))}</tbody></table>
      {Object.entries(it.generated ?? {}).map(([ref, g]) => (
        <details key={ref} open><summary>Each sentence of the generated answer, with its source ({ref})</summary>
          {(g.claims?.length ? g.claims : [{ text: g.answer, sources: g.evidence }]).map((c, i) => (
            <div key={i}><p>{c.text}</p>{c.sources.map((e, j) => <div key={j} className="muted"><b>{e.citation}</b><pre>{e.text}</pre></div>)}</div>))}
        </details>))}
      {(it.empty ?? []).length > 0 && <>
        <h3>Left empty or skipped</h3>
        <table><tbody>{(it.empty ?? []).map((f, i) => (
          <tr key={i}><td>{f.label || f.role}{f.required ? " (required)" : ""}</td><td className="warn">{f.reason}</td></tr>))}</tbody></table>
      </>}
      {(it.on_page ?? []).length > 0 && <>
        <h3>Already on the page (not typed by the agent)</h3>
        <table><tbody>{(it.on_page ?? []).map((f, i) => (
          <tr key={i}><td>{f.label || f.role}</td><td>{f.value}</td></tr>))}</tbody></table>
      </>}
      <div className="row">
        <button className="danger" disabled={busy} onClick={() => send(true)}>Submit “{it.submit_label}”</button>
        <button className="ghost" disabled={busy} onClick={() => send(false)}>Cancel</button>
      </div>
      <p className="muted">Nothing is submitted until you press Submit. Declarations and sign-ins stay yours in the browser.</p>
    </section>
  );
}

export function ApplicationPanel({ taskId }: { taskId: string | null }) {
  const task = usePoll<TaskInfo>(taskId ? `/api/tasks/${taskId}` : null, 1500, () => false);
  const events = useData<{ kind: string; data: Record<string, unknown>; at: string }[]>(taskId ? `/api/applications/${taskId}/events` : null, [task?.status]);
  if (!taskId) return <section>Start an application from the Jobs tab.</section>;
  if (!task) return <section>Loading…</section>;
  return (
    <>
      <section><h2>Application {taskId.slice(0, 8)}</h2>
        <div>Status: <b>{task.status}</b> {task.status === "running" && <span className="muted">· the agent is working in its browser</span>}</div>
        {task.error && <div className="err">{task.error}</div>}</section>
      {task.status !== "running" && task.interrupt?.kind === "needs_input" && <Questions it={task.interrupt} taskId={taskId} />}
      {task.status !== "running" && task.interrupt?.kind === "approve_submit" && <Review it={task.interrupt} taskId={taskId} />}
      <section><h2>Activity</h2>
        <table><tbody>{events.data?.map((e, i) => <tr key={i}><td className="muted">{new Date(e.at).toLocaleTimeString()}</td><td>{e.kind}</td>
          <td><pre>{JSON.stringify(e.data)}</pre></td></tr>)}</tbody></table></section>
    </>
  );
}
