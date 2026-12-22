import { useState } from "react";
import { api, Doc } from "./api";
import { useData } from "./hooks";

interface ProfileData {
  facts: { key: string; value: unknown; status: string; source: string; confidence: number | null; created_at: string }[];
  items: { id: number; kind: string; title: string; organization: string; skills: string[]; status: string; description: string }[];
  preferences: Record<string, unknown>;
  fact_keys: string[];
  preference_keys: string[];
}

const STATUSES = ["verified", "user_preference", "inferred", "unknown"];

// Lists are typed comma-separated; numbers and booleans are parsed; everything else is text.
function parseValue(raw: string, key: string): unknown {
  const t = raw.trim();
  if (["skills", "preferred_locations"].includes(key)) return t.split(",").map((s) => s.trim()).filter(Boolean);
  if (t === "true" || t === "false") return t === "true";
  if (/^-?\d+(\.\d+)?$/.test(t) && !["phone", "graduation_year"].includes(key)) return Number(t);
  return t;
}
const show = (v: unknown) => (Array.isArray(v) ? v.join(", ") : String(v));

export function Profile() {
  const { data, error, reload } = useData<ProfileData>("/api/profile");
  const [key, setKey] = useState("full_name");
  const [value, setValue] = useState("");
  const [status, setStatus] = useState("verified");
  const [prefKey, setPrefKey] = useState("preferred_locations");
  const [prefValue, setPrefValue] = useState("");
  const [item, setItem] = useState({ kind: "project", title: "", organization: "", skills: "", description: "" });
  const [msg, setMsg] = useState<string | null>(null);
  const [q, setQ] = useState(""); const [a, setA] = useState("");
  const answers = useData<{ id: number; question: string; answer: string }[]>("/api/answers");

  const run = async (f: () => Promise<unknown>) => {
    try { await f(); setMsg(null); await reload(); } catch (e) { setMsg((e as Error).message); }
  };

  if (!data) return <section>{error ?? "Loading…"}</section>;
  return (
    <>
      {msg && <div className="err">{msg}</div>}
      <section>
        <h2>Facts</h2>
        <p className="muted">Only verified facts and your stated preferences are ever typed into forms. Inferred facts are shown, never used.</p>
        <table>
          <thead><tr><th>Field</th><th>Value</th><th>Status</th><th>Source</th></tr></thead>
          <tbody>{data.facts.map((f) => (
            <tr key={f.key}><td>{f.key}</td><td>{show(f.value)}</td>
              <td className={f.status === "verified" ? "ok" : f.status === "inferred" ? "warn" : ""}>{f.status}</td>
              <td className="muted">{f.source}</td></tr>))}</tbody>
        </table>
        <div className="row">
          <select value={key} onChange={(e) => setKey(e.target.value)}>{data.fact_keys.map((k) => <option key={k}>{k}</option>)}</select>
          <input placeholder="value (lists: comma separated)" value={value} onChange={(e) => setValue(e.target.value)} style={{ minWidth: 280 }} />
          <select value={status} onChange={(e) => setStatus(e.target.value)}>{STATUSES.map((s) => <option key={s}>{s}</option>)}</select>
          <button className="act" disabled={!value.trim()} onClick={() => run(() => api.put(`/api/profile/facts/${key}`, { value: parseValue(value, key), status }))}>Save fact</button>
        </div>
      </section>

      <section>
        <h2>Experience, projects, education, certifications</h2>
        <table><tbody>{data.items.map((i) => (
          <tr key={i.id}><td><span className="pill">{i.kind}</span></td><td><b>{i.title}</b> {i.organization && `· ${i.organization}`}
            <div className="muted">{i.skills.join(", ")}</div></td><td>{i.status}</td>
            <td><button className="ghost" onClick={() => run(() => api.del(`/api/profile/items/${i.id}`))}>Delete</button></td></tr>))}</tbody></table>
        <div className="row">
          <select value={item.kind} onChange={(e) => setItem({ ...item, kind: e.target.value })}>
            {["experience", "project", "education", "certification", "link"].map((k) => <option key={k}>{k}</option>)}</select>
          <input placeholder="title" value={item.title} onChange={(e) => setItem({ ...item, title: e.target.value })} />
          <input placeholder="organization" value={item.organization} onChange={(e) => setItem({ ...item, organization: e.target.value })} />
          <input placeholder="skills, comma separated" value={item.skills} onChange={(e) => setItem({ ...item, skills: e.target.value })} />
        </div>
        <textarea placeholder="description (what you actually did)" value={item.description} onChange={(e) => setItem({ ...item, description: e.target.value })} />
        <button className="act" disabled={!item.title.trim()} onClick={() => run(() => api.post("/api/profile/items", {
          ...item, skills: item.skills.split(",").map((s) => s.trim()).filter(Boolean), status: "verified", source: "user:ui",
        }))}>Add item</button>
      </section>

      <section>
        <h2>Preferences (memory you can edit or forget)</h2>
        <table><tbody>{Object.entries(data.preferences).map(([k, v]) => (
          <tr key={k}><td>{k}</td><td>{show(v)}</td><td><button className="ghost" onClick={() => run(() => api.del(`/api/preferences/${k}`))}>Forget</button></td></tr>))}</tbody></table>
        <div className="row">
          <select value={prefKey} onChange={(e) => setPrefKey(e.target.value)}>{data.preference_keys.map((k) => <option key={k}>{k}</option>)}</select>
          <input placeholder="value (lists: comma separated)" value={prefValue} onChange={(e) => setPrefValue(e.target.value)} style={{ minWidth: 280 }} />
          <button className="act" disabled={!prefValue.trim()} onClick={() => run(() => api.put(`/api/preferences/${prefKey}`, {
            value: /^(target_titles|preferred_companies|avoid_companies|preferred_locations|employment_types)$/.test(prefKey)
              ? prefValue.split(",").map((s) => s.trim()).filter(Boolean) : parseValue(prefValue, prefKey),
          }))}>Save</button>
        </div>
      </section>

      <section>
        <h2>Approved answers</h2>
        <p className="muted">Reused word for word when the same question comes up again.</p>
        {answers.data?.map((x) => <details key={x.id}><summary>{x.question}</summary><pre>{x.answer}</pre></details>)}
        <div className="row"><input placeholder="question" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 320 }} /></div>
        <textarea placeholder="your answer" value={a} onChange={(e) => setA(e.target.value)} />
        <button className="act" disabled={!q.trim() || !a.trim()} onClick={() => run(async () => { await api.post("/api/answers", { question: q, answer: a }); setQ(""); setA(""); await answers.reload(); })}>Save answer</button>
      </section>
    </>
  );
}

export function Documents() {
  const { data, reload } = useData<Doc[]>("/api/documents");
  const [file, setFile] = useState<File | null>(null);
  const [kind, setKind] = useState("resume");
  const [title, setTitle] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ mode: string; seconds: number; hits: { chunk_id: number; citation: string; text: string; score: number }[] } | null>(null);

  const upload = async () => {
    if (!file) return;
    const f = new FormData();
    f.append("file", file); f.append("kind", kind); f.append("title", title || file.name);
    try {
      const r = await api.upload<{ chunks: number; duplicate: boolean; embedded: boolean; version: number }>("/api/documents", f);
      setMsg(r.duplicate ? "Already uploaded." : `Stored as version ${r.version}: ${r.chunks} chunks${r.embedded ? ", embedded" : ", keyword search only (no embedding model)"}.`);
      await reload();
    } catch (e) { setMsg((e as Error).message); }
  };

  return (
    <>
      <section>
        <h2>Upload</h2>
        <p className="muted">PDF, DOCX, TXT or MD, up to 10 MB. Originals are copied into the local store read-only and never modified.</p>
        <div className="row">
          <input type="file" accept=".pdf,.docx,.txt,.md" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {["resume", "project", "experience", "certification", "answer", "other"].map((k) => <option key={k}>{k}</option>)}</select>
          <input placeholder="title (same title = new version)" value={title} onChange={(e) => setTitle(e.target.value)} />
          <button className="act" disabled={!file} onClick={upload}>Upload</button>
        </div>
        {msg && <div className="banner">{msg}</div>}
      </section>
      <section>
        <h2>Documents</h2>
        <table><thead><tr><th>Kind</th><th>Title</th><th>File</th><th>Chunks</th><th /></tr></thead>
          <tbody>{data?.map((d) => (
            <tr key={d.id} className={d.archived ? "muted" : ""}><td>{d.kind}</td><td>{d.title} v{d.version}{!d.is_original && " (tailored)"}</td>
              <td>{d.original_name}</td><td>{d.chunks} ({d.embedded} embedded)</td>
              <td>{!d.archived && <button className="ghost" onClick={async () => { await api.post(`/api/documents/${d.id}/archive`); await reload(); }}>Archive</button>}</td></tr>))}</tbody></table>
      </section>
      <section>
        <h2>Search your evidence</h2>
        <div className="row"><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. Kafka experience" style={{ minWidth: 320 }} />
          <button className="act" disabled={!q.trim()} onClick={async () => setHits(await api.get(`/api/search?q=${encodeURIComponent(q)}`))}>Search</button></div>
        {hits && <p className="muted">{hits.mode}, {hits.seconds}s</p>}
        {hits?.hits.map((h) => <details key={h.chunk_id}><summary>{h.citation}</summary><pre>{h.text}</pre></details>)}
      </section>
    </>
  );
}
