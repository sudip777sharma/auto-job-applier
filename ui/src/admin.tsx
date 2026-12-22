import { useState } from "react";
import { api, STATUSES } from "./api";
import { useData } from "./hooks";

type Health = Record<string, { ok: boolean; error?: string; [k: string]: unknown }> & { ready: boolean };

export function Health() {
  const { data, error, reload } = useData<Health>("/api/health");
  if (!data) return <section>{error ?? "Checking services…"}</section>;
  const rows = ["postgres", "ollama", "mcp", "mirage", "harness", "ui"];
  return (
    <section>
      <h2>Services {data.ready ? <span className="ok">ready</span> : <span className="bad">not ready</span>}</h2>
      <table><tbody>{rows.map((r) => {
        const h = data[r] as { ok: boolean; error?: string };
        return <tr key={r}><td>{r}</td><td className={h.ok ? "ok" : "bad"}>{h.ok ? "ok" : "down"}</td>
          <td className="muted">{h.error ?? JSON.stringify(h)}</td></tr>;
      })}</tbody></table>
      <button className="ghost" onClick={reload}>Check again</button>
    </section>
  );
}

interface Row {
  task_id: string; status: string; company: string; title: string; location: string; url: string; source: string;
  score: number | null; resume_title: string | null; resume_version: number | null; created_at: string;
  submitted_at: string | null; follow_up_on: string | null; notes: string;
}

export function Tracker({ onOpen }: { onOpen: (id: string) => void }) {
  const { data, reload } = useData<Row[]>("/api/applications");
  const [msg, setMsg] = useState<string | null>(null);
  const patch = async (id: string, body: Record<string, unknown>) => {
    try { await api.patch(`/api/applications/${id}`, body); await reload(); } catch (e) { setMsg((e as Error).message); }
  };
  return (
    <section>
      <h2>Applications</h2>
      {msg && <div className="err">{msg}</div>}
      <table><thead><tr><th>Role</th><th>Status</th><th>Score</th><th>Resume</th><th>Dates</th><th>Follow up</th><th>Notes</th><th /></tr></thead>
        <tbody>{data?.map((r) => (
          <tr key={r.task_id}>
            <td><a href={r.url} target="_blank" rel="noreferrer">{r.title}</a><div className="muted">{r.company} · {r.location} · {r.source}</div></td>
            <td><select value={r.status} onChange={(e) => patch(r.task_id, { status: e.target.value })}>{STATUSES.map((s) => <option key={s}>{s}</option>)}</select></td>
            <td>{r.score ?? "–"}</td>
            <td>{r.resume_title ? `${r.resume_title} v${r.resume_version}` : "–"}</td>
            <td className="muted">found {new Date(r.created_at).toLocaleDateString()}{r.submitted_at && <><br />applied {new Date(r.submitted_at).toLocaleDateString()}</>}</td>
            <td><input type="date" value={r.follow_up_on ?? ""} onChange={(e) => patch(r.task_id, { follow_up_on: e.target.value || null })} /></td>
            <td><input defaultValue={r.notes} onBlur={(e) => e.target.value !== r.notes && patch(r.task_id, { notes: e.target.value })} /></td>
            <td><button className="ghost" onClick={() => onOpen(r.task_id)}>Open</button></td>
          </tr>))}</tbody></table>
    </section>
  );
}

export function Skills() {
  const { data, reload } = useData<{ id: number; name: string; domain: string; purpose: string; status: string; current_version: number; ok_runs: number; failed_runs: number }[]>("/api/skills");
  return (
    <section>
      <h2>Learned procedures</h2>
      <p className="muted">Drafts come from your demonstrations. A procedure is used only after you confirm it and a dry run finds every step on the page; it becomes trusted after two successful runs.</p>
      <table><thead><tr><th>Name</th><th>Site</th><th>Status</th><th>Runs</th><th /></tr></thead>
        <tbody>{data?.map((s) => (
          <tr key={s.id}><td><b>{s.name}</b> v{s.current_version}<div className="muted">{s.purpose}</div></td><td>{s.domain}</td>
            <td>{s.status}</td><td>{s.ok_runs} ok / {s.failed_runs} failed</td>
            <td>{s.status !== "retired" && <button className="ghost" onClick={async () => { await api.post(`/api/skills/${s.id}/retire`); await reload(); }}>Retire</button>}</td></tr>))}</tbody></table>
    </section>
  );
}

export function Domains() {
  const { data, reload } = useData<{ domains: { host: string; status: string; note: string }[]; suggested: string[] }>("/api/domains");
  const [host, setHost] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const decide = async (h: string, status: string) => {
    try { await api.post("/api/domains", { host: h, status }); setMsg(null); await reload(); } catch (e) { setMsg((e as Error).message); }
  };
  const decided = new Set(data?.domains.map((d) => d.host));
  return (
    <section>
      <h2>Sites the agent may open</h2>
      <p className="muted">Approving a site lets the agent navigate there in its own browser. It still never signs in, solves checks or submits for you.</p>
      {msg && <div className="err">{msg}</div>}
      <table><tbody>{data?.domains.map((d) => (
        <tr key={d.host}><td>{d.host}</td><td className={d.status === "approved" ? "ok" : "bad"}>{d.status}</td>
          <td><button className="ghost" onClick={() => decide(d.host, d.status === "approved" ? "blocked" : "approved")}>{d.status === "approved" ? "Block" : "Approve"}</button></td></tr>))}</tbody></table>
      <div className="row"><input placeholder="e.g. careers.example.com" value={host} onChange={(e) => setHost(e.target.value)} />
        <button className="act" disabled={!host.trim()} onClick={() => decide(host, "approved")}>Approve</button></div>
      <h3>Suggestions</h3>
      <div className="row">{data?.suggested.filter((s) => !decided.has(s)).map((s) => <button key={s} className="ghost" onClick={() => decide(s, "approved")}>+ {s}</button>)}</div>
    </section>
  );
}
