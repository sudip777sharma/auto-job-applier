// Everything the app remembers: what it uses on forms, where it came from, and what it said before. Each line can be
// changed or forgotten here. It lives in the database on this computer only.
import { useState } from "react";
import { api } from "./api";
import { useData } from "./hooks";

interface Before { value: string; until: string }
interface Fact { key: string; name: string; value: string; where: string; since: string; personal: boolean; used: boolean; before: Before[] }
interface Answer { id: number; question: string; answer: string; company: string; used: number; since: string; by_app: boolean; before: Before[] }
interface Known { facts: Fact[]; answers: Answer[] }

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const capital = (t: string) => (t ? t[0].toUpperCase() + t.slice(1) : t);

export function Memory() {
  const { data, error, reload } = useData<Known>("/api/memory");
  const [find, setFind] = useState("");
  const [problem, setProblem] = useState("");
  if (!data) return <section>{error ?? "Loading…"}</section>;

  const has = (...texts: string[]) => texts.some((t) => t.toLowerCase().includes(find.trim().toLowerCase()));
  const facts = data.facts.filter((f) => has(f.name, f.value)), answers = data.answers.filter((a) => has(a.question, a.answer));
  const act = async (work: () => Promise<unknown>) => {
    try { await work(); setProblem(""); await reload(); return true; } catch (e) { setProblem((e as Error).message); return false; }
  };
  return (
    <div className="memory">
      <section>
        <h2>What I remember about you</h2>
        <p className="soft">Used on every form without asking you again, and shown to you before anything is sent. It stays on this computer.</p>
        <input type="text" placeholder="Find something" aria-label="Find something" value={find} onChange={(e) => setFind(e.target.value)} />
        {problem && <p className="bad">{problem}</p>}
      </section>
      <section>
        <h2>Facts</h2>
        {facts.length === 0 && <p className="soft">Nothing found.</p>}
        <ul>{facts.map((f) => <Line key={f.key} name={f.name} value={f.value} before={f.before}
          note={`${capital(f.where)}, ${day(f.since)}${f.personal ? ". Personal: only ever what you said" : ""}${f.used ? "" : ". Not confirmed by you, so never used on a form"}`}
          change={(v) => act(() => api.put(`/api/memory/facts/${f.key}`, { value: v }))} forget={() => act(() => api.del(`/api/memory/facts/${f.key}`))} />)}</ul>
      </section>
      <section>
        <h2>Answers to questions</h2>
        <p className="soft">I use these when a form asks the same thing, also in other words.</p>
        {answers.length === 0 && <p className="soft">{find ? "Nothing found." : "None yet. They appear here as you answer questions on forms."}</p>}
        <ul>{answers.map((a) => <Line key={a.id} name={capital(a.question)} value={a.answer} before={a.before} long={a.answer.length > 80}
          note={`${a.by_app ? "I worked it out and you sent it" : "You said it"}${a.company ? ` for ${a.company}` : ""}, ${day(a.since)}. ${a.used === 0 ? "Not used again yet" : a.used === 1 ? "Used once since" : `Used ${a.used} times since`}`}
          change={(v) => act(() => api.put(`/api/memory/answers/${a.id}`, { value: v }))} forget={() => act(() => api.del(`/api/memory/answers/${a.id}`))} />)}</ul>
      </section>
    </div>
  );
}

function Line({ name, value, note, before, long, change, forget }: { name: string; value: string; note: string; before: Before[]; long?: boolean;
  change: (v: string) => Promise<boolean>; forget: () => Promise<boolean> }) {
  const [draft, setDraft] = useState<string | null>(null);
  const [sure, setSure] = useState(false);
  const save = async () => { if (draft?.trim() && (draft.trim() === value || await change(draft.trim()))) setDraft(null); };
  return (
    <li>
      <div className="said"><span className="name">{name}</span>
        {draft === null ? <span className="value">{value}</span>
          : long ? <textarea aria-label={name} value={draft} onChange={(e) => setDraft(e.target.value)} autoFocus />
            : <input type="text" aria-label={name} value={draft} autoFocus onChange={(e) => setDraft(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") setDraft(null); }} />}
        <span className="soft">{note}</span>
        {before.length > 0 && <details><summary>Before</summary>{before.map((b, i) => <div key={i} className="soft">{b.value}, until {day(b.until)}</div>)}</details>}</div>
      <div className="do">
        {draft !== null ? <><button onClick={() => setDraft(null)}>Cancel</button><button className="primary" onClick={() => void save()}>Save</button></>
          : sure ? <><span className="soft">Forget it for good?</span><button onClick={() => setSure(false)}>Keep</button><button className="danger" onClick={() => void forget()}>Forget</button></>
            : <><button onClick={() => setDraft(value)}>Change</button><button onClick={() => setSure(true)}>Forget</button></>}
      </div>
    </li>
  );
}
