import { useState } from "react";
import { Home, PracticeJob } from "./home";
import { Island } from "./island";
import { Memory } from "./memory";
import { Documents, Profile } from "./profile";
import { ApplicationPanel, Jobs } from "./jobs";
import { Domains, Health, Skills, Tracker } from "./admin";

const TABS = ["Memory", "Status", "Profile", "Documents", "Jobs", "Application", "Tracker", "Skills", "Domains"] as const;
type Tab = (typeof TABS)[number];

export default function App() {
  // The floating island loads this same page with #island, in a window of its own (app/island.py).
  if (location.hash === "#island") return <Island />;
  return <Tabs />;
}

function Tabs() {
  // The island opens this page at the Memory tab (/?page=memory).
  const [tab, setTab] = useState<Tab | "Home">(() => (new URLSearchParams(location.search).get("page") === "memory" ? "Memory" : "Home"));
  const [taskId, setTaskId] = useState<string | null>(() => localStorage.getItem("aja.task"));

  const openTask = (id: string) => {
    localStorage.setItem("aja.task", id);
    setTaskId(id);
    setTab("Application");
  };

  return (
    <>
      <header>
        <button className={tab === "Home" ? "on" : ""} onClick={() => setTab("Home")}>Home</button>
        {TABS.map((t) => (
          <button key={t} className={t === tab ? "on" : ""} onClick={() => setTab(t)}>{t}</button>
        ))}
      </header>
      <main>
        {tab === "Home" && <Home onDetails={() => setTab("Status")} />}
        {tab === "Memory" && <Memory />}
        {tab === "Status" && <><Health /><PracticeJob /></>}
        {tab === "Profile" && <Profile />}
        {tab === "Documents" && <Documents />}
        {tab === "Jobs" && <Jobs onApply={openTask} />}
        {tab === "Application" && <ApplicationPanel taskId={taskId} />}
        {tab === "Tracker" && <Tracker onOpen={openTask} />}
        {tab === "Skills" && <Skills />}
        {tab === "Domains" && <Domains />}
      </main>
    </>
  );
}
