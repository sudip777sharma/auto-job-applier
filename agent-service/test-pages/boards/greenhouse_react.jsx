// A made-up company's form that behaves like the real job-boards.greenhouse.io (tried there on 24 December 2026): React over a page
// that the server has drawn already, dropdowns from the library react-select, and these ways of its own:
// - a list opens when a key or the mouse button comes up, not when it goes down, and closes after each choice;
// - the country says "India +91" in its list and only a flag and "+91" once it is chosen;
// - a place is searched on the server, and looked up once more after it is chosen;
// - a file goes up at once and its box is gone meanwhile. When the line breaks, the page waits forever.
// Built by tests/test_own_chrome.py when react-select is there.
import { useEffect, useState } from "react";
import { hydrateRoot } from "react-dom/client";
import Select, { components } from "react-select";

const PLACES = ["Bangalore, Karnataka, India", "Bangalore Rural, Karnataka, India", "Pune, Maharashtra, India", "Hyderabad, Telangana, India"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const YES_NO = ["Yes", "No"];
const opts = (list) => list.map((label) => ({ label, value: label }));
const look = (id, label, required) => ({ inputId: id, instanceId: id, classNamePrefix: "select", "aria-labelledby": `${id}-label`, placeholder: "Select...", required, label });

function Field({ id, label, required, children }) {
  return <div className="field-wrapper"><div className="select"><div className="select__container">
    <label id={`${id}-label`} htmlFor={id} className="label">{label}{required && <span aria-hidden="true">*</span>}</label>{children}</div></div></div>;
}
const Control = (props) => <div onKeyUp={props.selectProps.onKeyUp} onMouseUp={props.selectProps.onMouseUp}><components.Control {...props} /></div>;
function Pick({ id, label, options, required, many, value, set, more }) {
  const [open, setOpen] = useState(false);
  return <Field id={id} label={label} required={required}>
    <Select {...look(id, label, required)} options={typeof options[0] === "string" ? opts(options) : options} isMulti={many} value={value ?? null} menuIsOpen={open}
      onKeyUp={(e) => (e.code === "Escape" || e.code === "Tab" ? setOpen(false) : e.code !== "Enter" && setOpen(true))} onBlur={() => setOpen(false)} onMouseUp={() => setOpen(!open)}
      onChange={(x) => { set(x); setOpen(false); }} {...more} components={{ Control, ...more?.components }} /></Field>;
}
const COUNTRIES = [["us", "United States +1"], ["ca", "Canada +1"], ["in", "India +91"], ["id", "Indonesia +62"]].map(([value, label]) => ({ value, label }));
const Flag = ({ of }) => <div className={`iti__flag iti__${of}`} />;
const COUNTRY = { formatOptionLabel: (o) => <><Flag of={o.value} />{o.label}</>,
  components: { SingleValue: (p) => <components.SingleValue {...p}><Flag of={p.data.value} /><span>{p.data.label.split(" ").at(-1)}</span></components.SingleValue> } };
function Place({ value, set, ...rest }) {
  const [typed, setTyped] = useState(""), [found, setFound] = useState([]);
  useEffect(() => {
    if (!typed) return;
    const t = setTimeout(() => setFound(opts(PLACES.filter((p) => p.toLowerCase().includes(typed.toLowerCase())))), 400);
    return () => clearTimeout(t);
  }, [typed]);
  return <Pick {...rest} options={found} value={value} set={(x) => setTimeout(() => set(x), 300)} more={{ onInputChange: setTyped, components: { NoOptionsMessage: () => null } }} />;
}
// The number as the phone library writes it while one types.
const number = (v) => { const d = v.replace(/\D/g, "").slice(0, 10); return d.length > 5 ? `${d.slice(0, 5)} ${d.slice(5)}` : d; };
function Upload({ id, label, file, set }) {
  const [going, setGoing] = useState(null), [wrong, setWrong] = useState("");
  const send = (e) => {
    const chosen = e.target.files[0];
    if (!chosen) return;
    if (performance.now() < (window.uploaderReady ?? 0)) { e.target.value = ""; return setWrong("Cannot read properties of undefined (reading 'uploadFile')"); } // its uploader isn't loaded yet
    setWrong(""); setGoing(0);
    const x = new XMLHttpRequest();
    x.upload.onprogress = (p) => setGoing(p.loaded / p.total * 100);
    x.onloadend = () => { if (x.status >= 200 && x.status < 300) { setGoing(null); set(chosen.name); } }; // and nothing at all when the line broke
    x.open("POST", "/upload"); x.send(chosen);
  };
  return <div role="group" aria-labelledby={`upload-label-${id}`} className="file-upload"><div id={`upload-label-${id}`}>{label}{id === "resume" && <span className="required">*</span>}</div>
    {going !== null ? <div role="progressbar" aria-valuenow={going} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${going}%` }} /></div>
      : file ? <div className="file-upload__filename"><p>{file}</p><button type="button" aria-label="Remove file" onClick={() => set(null)}>x</button></div>
        : <><button type="button" onClick={() => document.getElementById(id).click()}>Attach</button><label className="visually-hidden" htmlFor={id}>Attach</label><input id={id} className="visually-hidden" type="file" accept=".pdf,.docx" onChange={send} /></>}
    {wrong && <p className="helper-text--error">{wrong}</p>}</div>;
}
const Text = ({ id, label, required, type = "text", value, set }) => <div className="field-wrapper"><label id={`${id}-label`} htmlFor={id}>{label}{required && <span aria-hidden="true">*</span>}</label>
  <input id={id} aria-label={label} aria-required={!!required} type={type} maxLength={255} value={value ?? ""} onChange={(e) => set(e.target.value)} /></div>;

export function Form() {
  const [v, setV] = useState({}), [file, setFile] = useState(null), [letter, setLetter] = useState(null), [done, setDone] = useState(null), [wrong, setWrong] = useState([]);
  const bind = (id) => ({ id, value: v[id], set: (x) => setV((old) => ({ ...old, [id]: x })) });
  const need = ["first_name", "last_name", "email", "phone", "country", "candidate-location", "company-name-0", "title-0", "start-date-month-0", "start-date-year-0", "question_1", "question_2", "question_3"];
  const submit = (e) => {
    e.preventDefault();
    const empty = need.filter((k) => !v[k] || (Array.isArray(v[k]) && !v[k].length));
    if (!file) empty.push("resume");
    if (!v.consent) empty.push("consent");
    setWrong(empty);
    if (empty.length) return;
    const plain = Object.fromEntries(Object.entries(v).map(([k, x]) => [k, Array.isArray(x) ? x.map((y) => y.label) : x?.label ?? x]));
    fetch("/posted", { method: "POST", body: JSON.stringify({ ...plain, resume: file, cover_letter: letter, trusted: e.nativeEvent.isTrusted }) }).then(() => setTimeout(() => { history.pushState({}, "", `${location.pathname}/confirmation`); setDone(true); }, 500));
  };
  if (done) return <main><h1>Thank you for applying</h1><p>Your application has been received.</p></main>;
  return <main><h1>Backend Engineer</h1><div>Bengaluru</div>
    <form id="application-form" className="application--form" onSubmit={submit} noValidate>
      <Text {...bind("first_name")} label="First Name" required /><Text {...bind("last_name")} label="Last Name" required /><Text {...bind("email")} label="Email" required />
      <fieldset className="phone-input"><legend>Phone</legend><Pick {...bind("country")} label="Country" options={COUNTRIES} more={COUNTRY} required /><Text {...bind("phone")} set={(x) => bind("phone").set(number(x))} type="tel" label="Phone" required /></fieldset>
      <Place {...bind("candidate-location")} label="Location (City)" required />
      <Upload id="resume" label="Resume/CV" file={file} set={setFile} /><Upload id="cover_letter" label="Cover Letter" file={letter} set={setLetter} />
      <Text {...bind("company-name-0")} label="Company name" required /><Text {...bind("title-0")} label="Title" required />
      <Pick {...bind("start-date-month-0")} label="Start date month" options={MONTHS} required /><Text {...bind("start-date-year-0")} label="Start date year" required />
      <Pick {...bind("question_1")} label="What is your notice period?" options={["Immediate", "30 days", "60 days", "90 days"]} required />
      <Pick {...bind("question_2")} label="Which programming languages have you used? (select all that apply)" options={["Java", "Kotlin", "Python", "Go"]} many required />
      <Pick {...bind("question_3")} label="Are you 18 years of age or older?" options={YES_NO} required />
      <Text {...bind("question_4")} label="LinkedIn Profile" />
      <Pick {...bind("gender")} label="Gender" options={["Male", "Female", "Decline To Self Identify"]} />
      <label><input type="checkbox" id="consent" checked={!!v.consent} onChange={(e) => bind("consent").set(e.target.checked)} aria-required="true" /> I agree to the privacy notice*</label>
      {wrong.length > 0 && <p role="alert">These are required: {wrong.join(", ")}</p>}
      <button type="submit" className="btn btn--pill">Submit application</button>
    </form></main>;
}

if (typeof document !== "undefined") {
  const late = Number(new URLSearchParams(document.currentScript?.src.split("?")[1] ?? "").get("late") ?? 900); // the page is drawn, and works only a moment later
  setTimeout(() => { window.uploaderReady = performance.now() + 600; hydrateRoot(document.getElementById("root"), <Form />); }, late);
}
