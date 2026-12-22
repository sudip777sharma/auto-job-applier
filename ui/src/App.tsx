import { useState } from "react";
import { Home } from "./home";
import { Documents, Profile } from "./profile";
import { ApplicationPanel, Jobs } from "./jobs";
import { Domains, Health, Skills, Tracker } from "./admin";

const TABS = ["Status", "Profile", "Documents", "Jobs", "Application", "Tracker", "Skills", "Domains"] as const;
type Tab = (typeof TABS)[number];

export default function App() {
  const [tab, setTab] = useState<Tab | "Home">("Home");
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
        {tab === "Status" && <Health />}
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
