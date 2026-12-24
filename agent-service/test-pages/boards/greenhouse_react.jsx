// A made-up company's form built like the real job-boards.greenhouse.io (looked at on 24 December 2026): React over a page that the
// server has drawn already, and its dropdowns are the library react-select. Built by tests/test_own_chrome.py when react-select is there.
import { useRef, useState } from "react";
import { hydrateRoot } from "react-dom/client";
import Select from "react-select";
import AsyncSelect from "react-select/async";

const PLACES = ["Bangalore, Karnataka, India", "Bangalore Rural, Karnataka, India", "Pune, Maharashtra, India", "Hyderabad, Telangana, India"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
const YES_NO = ["Yes", "No"];
const opts = (list) => list.map((label) => ({ label, value: label }));
const look = (id, label, required) => ({ inputId: id, instanceId: id, classNamePrefix: "select", "aria-labelledby": `${id}-label`, placeholder: "Select...", required, label });

function Field({ id, label, required, children }) {
  return <div className="field-wrapper"><div className="select"><div className="select__container">
    <label id={`${id}-label`} htmlFor={id} className="label">{label}{required && <span aria-hidden="true">*</span>}</label>{children}</div></div></div>;
}
const Pick = ({ id, label, options, required, many, value, set }) => <Field id={id} label={label} required={required}>
  <Select {...look(id, label, required)} options={opts(options)} isMulti={many} closeMenuOnSelect={!many} value={value ?? null} onChange={set} /></Field>;
const Text = ({ id, label, required, type = "text", value, set }) => <div className="field-wrapper"><label id={`${id}-label`} htmlFor={id}>{label}{required && <span aria-hidden="true">*</span>}</label>
  <input id={id} aria-label={label} aria-required={!!required} type={type} maxLength={255} value={value ?? ""} onChange={(e) => set(e.target.value)} /></div>;

export function Form() {
  const [v, setV] = useState({}), [file, setFile] = useState(null), [done, setDone] = useState(null), [wrong, setWrong] = useState([]);
  const ready = useRef(0);
  const bind = (id) => ({ id, value: v[id], set: (x) => setV((old) => ({ ...old, [id]: x })) });
  const upload = (e) => {
    const name = e.target.files[0]?.name;
    ready.current ||= Date.now();
    if (!name || performance.now() < (window.uploaderReady ?? 0)) return; // its uploader isn't loaded yet: nothing happens
    setTimeout(() => setFile(name), 700);
  };
  const need = ["first_name", "last_name", "email", "phone", "country", "candidate-location", "company-name-0", "title-0", "start-date-month-0", "start-date-year-0", "question_1", "question_2", "question_3"];
  const submit = (e) => {
    e.preventDefault();
    const empty = need.filter((k) => !v[k] || (Array.isArray(v[k]) && !v[k].length));
    if (!file) empty.push("resume");
    if (!v.consent) empty.push("consent");
    setWrong(empty);
    if (empty.length) return;
    const plain = Object.fromEntries(Object.entries(v).map(([k, x]) => [k, Array.isArray(x) ? x.map((y) => y.label) : x?.label ?? x]));
    fetch("/posted", { method: "POST", body: JSON.stringify({ ...plain, resume: file, trusted: e.nativeEvent.isTrusted }) }).then(() => setTimeout(() => { history.pushState({}, "", `${location.pathname}/confirmation`); setDone(true); }, 500));
  };
  if (done) return <main><h1>Thank you for applying</h1><p>Your application has been received.</p></main>;
  return <main><h1>Backend Engineer</h1><div>Bengaluru</div>
    <form id="application-form" className="application--form" onSubmit={submit} noValidate>
      <Text {...bind("first_name")} label="First Name" required /><Text {...bind("last_name")} label="Last Name" required /><Text {...bind("email")} label="Email" required />
      <fieldset className="phone-input"><legend>Phone</legend><Pick {...bind("country")} label="Country" options={["India +91", "Indonesia +62", "United States +1"]} required /><Text {...bind("phone")} type="tel" label="Phone" required /></fieldset>
      <Field id="candidate-location" label="Location (City)" required><AsyncSelect {...look("candidate-location", "Location (City)", true)} value={v["candidate-location"] ?? null} onChange={bind("candidate-location").set}
        loadOptions={(text) => new Promise((ok) => setTimeout(() => ok(opts(PLACES.filter((p) => text && p.toLowerCase().includes(text.toLowerCase())))), 400))} /></Field>
      <div role="group" aria-labelledby="upload-label-resume"><div id="upload-label-resume">Resume/CV<span>*</span></div>
        {file ? <div className="file-upload__filename"><p>{file}</p><button type="button" aria-label="Remove file" onClick={() => setFile(null)}>x</button></div>
          : <><button type="button" onClick={() => document.getElementById("resume").click()}>Attach</button><label className="visually-hidden" htmlFor="resume">Attach</label><input id="resume" className="visually-hidden" type="file" accept=".pdf,.docx" onChange={upload} /></>}</div>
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
