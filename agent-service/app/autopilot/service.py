"""The one-screen flow, run inside the app.

One action runs everything: read the job, score it, pick the resume, fill the form,
draft answers from the resume, then stop for the user's answers and for approval.
Every rule of the application workflow still applies (approved sites, the grounding
check on drafts, approval before submit), because this calls the same code as the API.

What the user sees is kept in the ``autopilot_runs`` table, so a run waiting for the
user is still there after a restart. The application itself resumes from its
LangGraph checkpoint; after a restart the workflow opens the form again before it
types anything, and an old approval no longer matches the page, so the user is
shown a fresh review.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb

from app.api import actions
from app.api.runtime import Desk, Runtime
from app.autopilot.memory import learn_from_sent, memory_for, remember
from app.browser.domains import set_domain
from app.browser.gateway import SubmitLedger
from app.core import activity
from app.discovery import boards as feeds
from app.discovery.finder import UNFINISHED, find_jobs
from app.storage import repository as repo
from app.workflow.application_graph import FROM_HERE, arrived, refused_there, says_it_arrived

log = logging.getLogger(__name__)

POLL_SECONDS = 0.1
ISLAND_SEEN_SECONDS = 5.0  # the island polls every second; longer than this and it is gone
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
ENDED = frozenset({"withdrawn", "cancelled", "failed"})
OVER = frozenset({"done", "failed"})  # phases in which a run has nothing left to do
NO_LINE_PAUSES = (10.0, 20.0, 30.0, 60.0)  # the app often starts before the laptop is online
WAITING = frozenset({"ask", "review"})
LOOK_AGAIN_SECONDS = 12 * 3600
FINISHED = {
    "submitted": "Submitted. The page confirmed it.",
    "submitted_unconfirmed": "Send was pressed, but the site didn't say it arrived. Look for a mail from them before trying again.",
    "cancelled": "Cancelled. Nothing was submitted.",
    "duplicate": "You already have an application for this job.",
    "stuck": "I couldn't finish this form. Open Details to see where it stopped.",
    "closed": "That job is closed. Nothing was filled in.",
    "refused_by_site": "This site doesn't take applications from the app's browser, so this one wasn't sent.",
    "not_sent": "You said it didn't go through. It stays on your list, so you can try it again.",
}
# Skipped after send was pressed: what that means for this application, by what the site was waiting for.
SKIPPED_AFTER_SEND = {
    "site_code": "Skipped. It wasn't sent, because the site was still waiting for the code from your mail.",
    "human_check": "Skipped. It wasn't sent, because the site's check wasn't done.",
    "after_send": "Skipped. Send was pressed once and the site didn't say it arrived. Look for a mail from them before trying again.",
}


# Said when something in the app itself broke, so that nobody looks for the reason at the company.
FAULT = "A fault in the app stopped this form, not the company. Nothing was sent. You can fill it again"


class FlowError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


CHECK_LOOK_SECONDS = 3.0
LATE_SECONDS = 900.0  # after a skip, how long the page is still looked at for an application that arrives anyway
CHROME_ASKS_SECONDS = 25.0  # a page opened in the user's Chrome asks for its form well within this, if the extension is there


def _round_over(results: list[dict[str, Any]]) -> str:
    sent = sum(bool(r["sent"]) for r in results)
    return f"All {len(results)} are done: {sent} sent, {len(results) - sent} not sent"


class RunStore:
    """One row per run; the newest row is what the home page shows."""

    def __init__(self, runtime: Runtime) -> None:
        self._pool = runtime.pool

    def latest(self) -> tuple[int, dict[str, Any]] | None:
        with self._pool.connection() as c:
            row = c.execute("SELECT id, data FROM autopilot_runs ORDER BY id DESC LIMIT 1").fetchone()
        return (row["id"], row["data"]) if row else None

    def last_found(self) -> dict[str, Any] | None:
        """The newest search for jobs, whatever run it is kept with."""
        with self._pool.connection() as c:
            row = c.execute("SELECT data->'found' AS found FROM autopilot_runs WHERE jsonb_typeof(data->'found') = 'object' "
                            "ORDER BY id DESC LIMIT 1").fetchone()
        return row["found"] if row else None

    def create(self, data: dict[str, Any]) -> int:
        with self._pool.connection() as c:
            row = c.execute("INSERT INTO autopilot_runs (data) VALUES (%s) RETURNING id", (Jsonb(data),)).fetchone()
            c.commit()
        return int(row["id"])

    def save(self, run_id: int, data: dict[str, Any]) -> None:
        with self._pool.connection() as c:
            c.execute("UPDATE autopilot_runs SET data = %s, updated_at = now() WHERE id = %s", (Jsonb(data), run_id))
            c.commit()


@dataclass
class Ahead:
    """The next chosen job's form, filled in the agent's other browser while the user looks at the current one. It stops
    where every form stops, for the user's answers or their approval, and is shown when its turn comes."""

    job_id: int
    desk: Desk
    voice: activity.Voice = field(default_factory=activity.Voice)  # quiet until its turn
    task_id: str | None = None
    resume: str = ""
    work: asyncio.Task | None = None
    look_again: bool = False  # the user said something new since it was filled
    failed: bool = False  # it is filled anew when its turn comes


AHEAD_FAULTS = 2  # after this many, the forms are filled one after another again


def idle() -> dict[str, Any]:
    return {"phase": "idle", "url": "", "steps": [], "job": None, "interrupt": None, "task_id": None, "message": "",
            "saved": [], "drafts": {}, "restored": False, "started": time.time(), "control": False,
            "found": None,  # what the last search for jobs brought
            # Filling the chosen jobs one after another: those still to do, which one this is, and how the others went.
            "queue": [], "filling": None, "results": [], "fault": False,
            "own": None,  # a form that ends in the user's own Chrome: how far it is there
            "next": None}  # the next job, which is being filled meanwhile: {title, company, ready}


class Autopilot:
    def __init__(self, runtime: Runtime) -> None:
        self.rt = runtime
        self.store = RunStore(runtime)
        self._work: asyncio.Task | None = None
        self._watching: asyncio.Task | None = None  # kept so it isn't dropped half way
        self._late: asyncio.Task | None = None
        self._ahead: Ahead | None = None
        self._ahead_faults = 0
        self._window: asyncio.Task | None = None
        self._island_seen = 0.0
        latest = self.store.latest()
        self.run_id, self.state = latest if latest else (None, idle())
        if self.state["phase"] not in {"working", "ask", "review"}:
            self.run_id, self.state = None, idle()  # yesterday's result isn't news after a restart
            # The last list is shown again only while there is something on it. Otherwise the app looks again (look_at_start).
            if (found := self.store.last_found()) and found.get("jobs") and time.time() - found["at"] < LOOK_AGAIN_SECONDS and \
                    found.get("boards") == len(feeds.known_boards()):  # an update can bring more companies
                self.state.update(phase="found", found=found, message=self._found_line(found))
        self.state = {**idle(), **self.state}
        self.state.setdefault("control", False)
        self._since = time.time()  # when the work that goes on now was started
        self._companies = 0  # known since the list was made, when a look for more companies found some

    # ------------------------------------------------------------ state

    @property
    def busy(self) -> bool:
        return self._work is not None and not self._work.done()

    @property
    def at_work(self) -> bool:
        """Is a form being read or filled, in either window, or are jobs being looked for?"""
        return self.busy or (self._ahead is not None and self._ahead.work is not None and not self._ahead.work.done())

    def more_companies(self) -> None:
        """A look for more companies is over. The next look for jobs reads them too, and the panel says so."""
        self._companies = len(feeds.known_boards())

    def view(self, *, from_island: bool = False) -> dict[str, Any]:
        """What the panel shows. The island asks with ``from_island``, which is how the browser
        page knows the floating window is up (and says so) and that it is gone if it stops asking."""
        now = time.time()
        if from_island:
            self._island_seen = now
        listed = (self.state.get("found") or {}).get("boards") or 0
        return {**self.state, "now": now, "busy": self.busy, "island": now - self._island_seen < ISLAND_SEEN_SECONDS,
                "more": max(0, self._companies - listed) if listed else 0,
                "helper": "" if self.rt.own.ready else str(self.rt.own.folder),  # the folder to load, while the helper isn't in the user's Chrome
                **activity.view()}

    def _save(self) -> None:
        if self.run_id is not None:
            try:
                self.store.save(self.run_id, self.state)
            except Exception:  # the screen still works from memory; the log says why it didn't persist
                log.exception("autopilot state not saved")

    def _step(self, text: str) -> None:
        now = time.time()
        if self.state["steps"]:
            self.state["steps"][-1].setdefault("ended", now)
        self.state["steps"].append({"text": text, "started": now})
        self._save()

    def _finish(self, phase: str, message: str) -> None:
        if self.state["steps"]:
            self.state["steps"][-1].setdefault("ended", time.time())
        self.state.update(phase=phase, message=message, interrupt=None, drafts={}, control=False)
        activity.rest()
        if (gw := self.rt.gateway) is not None:
            gw.hand_back()  # a Take control that never took effect must not stop the next run
        self._save()

    def _ready_line(self, company: str, since: float, gateway: Any) -> None:
        """For the log: how long it took until the user could look at the form, and where the time went."""
        log.info("form of %s ready after %.1f s; browser: %s", company or "?", time.time() - since, gateway.spent() if gateway is not None else "-")

    def _launch(self, work: Awaitable[None]) -> None:
        self._since = time.time()

        async def one(part: Awaitable[None]) -> None:
            try:
                await part
            except actions.ActionError as exc:
                detail = exc.detail.get("reason") if isinstance(exc.detail, dict) else exc.detail
                self._finish("failed", str(detail))
            except Exception as exc:  # shown on the page, full trace in the log
                log.exception("autopilot failed")
                self._finish("failed", f"{type(exc).__name__}: {exc}")

        async def guarded() -> None:
            await one(work)
            # The chosen jobs, one after another: when one is over, whatever way, the next one starts.
            while self.state.get("filling") and self.state["phase"] in OVER:
                if self.state.get("fault"):
                    now = self.state["filling"]
                    if not now.get("again"):  # the app's own fault: once more, with a new connection to the browser
                        await self.rt.renew_browser()
                        self.state.update(phase="working", message="", fault=False, filling={**now, "again": True})
                        self._step("That stopped because of a fault in the app. Trying this form once more")
                        await one(self._fill_chosen(now["id"]))
                        continue
                    if self.state["results"] and self.state["results"][-1].get("fault"):
                        self._stop_queue()  # two forms in a row: the next ones would go the same way
                        return
                if (job := self._next_job()) is None:
                    return
                await one(self._fill_chosen(job["id"]))

        self._work = asyncio.get_running_loop().create_task(guarded())

    # ------------------------------------------------------------ restart

    async def recover(self) -> None:
        """After a restart: show what the saved application is waiting for, from its checkpoint."""
        if self.state["phase"] not in {"working", "ask", "review"}:
            return
        task_id = self.state.get("task_id")
        if not task_id:
            self._finish("failed", "The app stopped while it was reading the job. Start again.")
            return
        with self.rt.pool.connection() as c:
            saved = await self.rt.application_state(task_id, repo.load_profile(c))
        waiting = saved and saved["interrupt"]
        if waiting:
            self.state["restored"] = True
            sent = SubmitLedger(self.rt.settings.state_dir / "submits").pressed_for(task_id)
            if waiting.get("paused") or sent or self._asked(waiting) == ["own_chrome"]:
                self._show(waiting, again=True)
                return
            # The browser lost the form with the restart, and the app may know more now than when it asked: open the
            # form again, fill what it can, and ask only what is still open.
            self._step("Opening the form again")
            again: dict[str, Any] = {"reread": True} if waiting["kind"] == "approve_submit" else {"answers": {}, "by_user": True}
            self.state.update(phase="working", interrupt=None, control=False)

            async def work() -> None:
                actions.resume_application(self.rt, task_id, again)
                await self._follow()

            self._launch(work())
            return
        status = (saved or {}).get("values", {}).get("status") if saved else None
        if status not in FINISHED:
            self._give_up(task_id)
        self._finish("failed" if status not in FINISHED else "done",
                     FINISHED.get(status or "", "The app stopped while it was working. Open Details to see where."))

        if self.state.get("filling"):
            self._launch(asyncio.sleep(0))  # the other chosen jobs still wait their turn

    def look_at_start(self) -> None:
        """Called once when the app starts: look for jobs if there is no fresh list and nothing is waiting."""
        if self.rt.settings.find_jobs_at_start and self.state["phase"] == "idle" and not self.busy:
            self.find()

    # ------------------------------------------------------------ finding jobs, and filling the chosen ones

    @staticmethod
    def _found_line(found: dict[str, Any]) -> str:
        n = len(found.get("jobs") or [])
        read = found.get("boards", 0) - found.get("failed", 0)
        looked = f"{found.get('looked_at', 0):,} open jobs at {read} {'company' if read == 1 else 'companies'}"
        return (f"{n} {'job fits' if n == 1 else 'jobs fit'} you, out of {looked}" if n else
                f"I looked at {looked}. None fits you right now. I'll look again next time the app starts")

    def _free(self) -> None:
        if self.busy:
            raise FlowError(409, "A run is already going")
        if self.state["phase"] in WAITING:
            raise FlowError(409, "A form is waiting for you. Finish it or skip it first")

    def find(self) -> None:
        """Look for open jobs that fit, in companies' public job feeds. Reads only; no form is opened."""
        self._free()
        activity.clear()
        self.state = {**idle(), "phase": "working"}
        self.run_id = self.store.create(self.state)
        self._launch(self._find())

    async def _find(self) -> None:
        self._step("Looking for jobs that fit you")

        def look() -> dict[str, Any]:
            with self.rt.pool.connection() as c:
                return find_jobs(c, say=activity.say)

        for pause in (*NO_LINE_PAUSES, None):
            found = await asyncio.to_thread(look)
            if found["failed"] < found["boards"]:
                break
            if pause is None:  # none could be read: that says nothing about the jobs
                return self._finish("failed", "I couldn't reach any company's job list. Check the internet connection, then press Find jobs for me")
            activity.say("Waiting for the internet")
            await asyncio.sleep(pause)
        self.state["found"] = found
        self._finish("found" if found["jobs"] else "done", self._found_line(found))

    def skip_found(self, job_id: int) -> None:
        """Not this one: it isn't shown again."""
        with self.rt.pool.connection() as c:
            c.execute("UPDATE jobs SET skipped_at = now() WHERE id = %s", (job_id,))
            c.commit()
        if found := self.state.get("found"):
            found["jobs"] = [j for j in found["jobs"] if j["id"] != job_id]
            if self.state["phase"] == "found":
                self.state["message"] = self._found_line(found)
            self._save()

    def fill(self, job_ids: list[int]) -> None:
        """Fill the chosen jobs' forms, one after another. Each stops for the user before anything is sent."""
        self._free()
        found = self.state.get("found") or {}
        listed = {j["id"]: j for j in found.get("jobs") or []}
        chosen = [{k: listed[i][k] for k in ("id", "title", "company")} for i in dict.fromkeys(job_ids) if i in listed]
        if not chosen:
            raise FlowError(422, "Choose at least one job")
        self._close_unfinished([j["id"] for j in chosen])
        with self.rt.pool.connection() as c:
            for row in c.execute("SELECT COALESCE(apply_url, url) AS url FROM jobs WHERE id = ANY(%s)",
                                 ([j["id"] for j in chosen],)).fetchall():
                if host := urlsplit(row["url"]).hostname:
                    set_domain(c, host, "approved", "you chose a job there")
        self.state = {**idle(), "phase": "working", "found": found, "queue": chosen[1:], "filling": {**chosen[0], "n": 1, "of": len(chosen)}}
        self.run_id = self.store.create(self.state)
        self._ahead, self._ahead_faults = None, 0
        self._launch(self._fill_chosen(chosen[0]["id"]))
        if len(chosen) > 1 and self.rt.other_desk() is not None:
            self._window = asyncio.get_running_loop().create_task(self._open_other_window())

    def _close_unfinished(self, job_ids: list[int]) -> None:
        """Only the form on the panel can be continued. An older one for these jobs that never got as far as send
        would refuse a new try, so it is closed."""
        ledger = SubmitLedger(self.rt.settings.state_dir / "submits")
        with self.rt.pool.connection() as c:
            for row in c.execute("SELECT task_id FROM applications WHERE job_id = ANY(%s) AND status = ANY(%s)", (job_ids, list(UNFINISHED))).fetchall():
                repo.set_status(c, row["task_id"], "submitted_unconfirmed" if ledger.pressed_for(row["task_id"]) else "withdrawn")

    def _result(self) -> dict[str, Any]:
        """How the current job went, for the list the user sees."""
        now = self.state["filling"]
        return {"id": now["id"], "title": now["title"], "company": now["company"], "message": self.state["message"],
                "sent": self.state["message"] == FINISHED["submitted"], "fault": bool(self.state.get("fault"))}

    def _stop_queue(self) -> None:
        """A fault stopped two forms in a row. The rest is left as it is, so it can be filled once this is fixed."""
        left = len(self.state["queue"])
        self.state.update(results=[*self.state["results"], self._result()], filling=None, queue=[])
        self._drop_handled()
        self._finish("failed", "A fault in the app, not at the companies, stopped two forms in a row. Nothing was sent for them. "
                     + (f"I haven't touched the other {left}. " if left else "") + "Close the app and start it again, then fill them once more")

    def _drop_handled(self) -> None:
        """Take this round's jobs off the list, except those that only a fault of the app stopped."""
        over = {r["id"] for r in self.state["results"] if not r.get("fault")}
        if found := self.state.get("found"):
            self.state["found"] = {**found, "jobs": [j for j in found["jobs"] if j["id"] not in over]}

    def _next_job(self) -> dict[str, Any] | None:
        """Note how the job that just ended went, and make the next one current. None when all are done."""
        s = self.state
        now = s["filling"]
        results = [*s["results"], self._result()]
        if not s["queue"]:
            s.update(filling=None, results=results)
            self._drop_handled()
            if len(results) > 1:
                self._finish("done", _round_over(results))
            else:
                self._save()
            return None
        job = s["queue"][0]
        activity.clear()
        self.state = {**idle(), "phase": "working", "found": s["found"], "queue": s["queue"][1:], "results": results,
                      "filling": {**job, "n": now["n"] + 1, "of": now["of"]}}
        self.run_id = self.store.create(self.state)
        return job

    def _job_row(self, job_id: int) -> dict[str, Any]:
        with self.rt.pool.connection() as c:
            return c.execute("""SELECT j.id, COALESCE(j.apply_url, j.url) AS url, j.company, j.title, a.score, a.match, a.analysis
                                FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id WHERE j.id = %s""", (job_id,)).fetchone()

    async def _fill_chosen(self, job_id: int) -> None:
        job = self._job_row(job_id)
        self.state["url"] = job["url"]
        ahead, self._ahead = self._ahead, None
        if ahead is not None and ahead.job_id == job_id and await self._take_over(ahead, job):
            return
        await self._front()
        self._about(job, [])
        self._close_unfinished([job_id])  # also one that was being filled ahead when the app stopped
        await self._apply(job["id"], url=job["url"])

    # ------------------------------------------------------------ the next form, while the user looks at this one

    async def _open_other_window(self) -> None:
        """The second window opens at the start of a round, not while the user is typing into the first."""
        desk, here = self.rt.other_desk(), self.rt.desk
        try:
            async with desk.lock:
                await desk.browser()
                await desk.answers()
            if self.rt.desk is here and not self.state.get("control"):
                await self._front()
        except Exception as exc:  # the forms are filled one after another then
            log.info("the second browser isn't there: %s", exc)

    def _start_ahead(self) -> None:
        """The user is reading or answering: fill the next chosen job's form meanwhile."""
        if self._ahead is not None or not self.state.get("filling") or not self.state["queue"] or self._ahead_faults >= AHEAD_FAULTS or \
                (desk := self.rt.other_desk()) is None:
            return
        self._ahead = ahead = Ahead(self.state["queue"][0]["id"], desk)
        ahead.work = asyncio.get_running_loop().create_task(self._fill_ahead(ahead))
        self._say_next(ready=False)

    async def _fill_ahead(self, ahead: Ahead) -> None:
        """Up to where the user is needed. What stops it is said when its turn comes, not now."""
        since = time.time()
        with activity.quietly(ahead.voice):
            try:
                if ahead.task_id is None:
                    self._close_unfinished([ahead.job_id])
                    started = actions.start_application(self.rt, ahead.job_id, url=self._job_row(ahead.job_id)["url"], desk=ahead.desk)
                    ahead.task_id, ahead.resume = started.task_id, started.resume
                while True:
                    task = await self._wait(ahead.task_id)
                    waiting = task["interrupt"] if task["status"] == "waiting_user" else None
                    if not waiting:
                        break
                    drafts, only = self._drafts(waiting)
                    if only:
                        actions.resume_application(self.rt, ahead.task_id, {"answers": drafts})
                    elif ahead.look_again and self._asked(waiting) != ["own_chrome"]:
                        ahead.look_again = False
                        actions.resume_application(self.rt, ahead.task_id, {"reread": True} if waiting["kind"] == "approve_submit" else {"answers": {}, "by_user": True})
                    else:
                        break
                if task["status"] == "error":  # its turn starts it anew, at the other desk
                    log.warning("the form that was filled ahead stopped: %s", task["error"])
                    self._give_up(ahead.task_id, str(task["error"] or ""))
                    ahead.failed = True
                    self._ahead_faults += 1
            except actions.ActionError as exc:  # the user has to choose something first: asked when its turn comes
                log.info("not filled ahead: %s", exc)
                ahead.failed = True
            except Exception:
                log.exception("filling ahead failed")
                ahead.failed = True
                self._ahead_faults += 1
        if not ahead.failed:
            self._ready_line(next((q["company"] for q in self.state.get("queue") or [] if q["id"] == ahead.job_id), ""), since, ahead.desk.gateway)
        if self._ahead is ahead:
            self._say_next(ready=True)

    def _ahead_knows_more(self) -> None:
        """The user just said something new. The form filled ahead gets it too, before anyone sees it."""
        ahead = self._ahead
        if ahead is None or ahead.failed:
            return
        ahead.look_again = True
        if ahead.work is not None and ahead.work.done():
            ahead.work = asyncio.get_running_loop().create_task(self._fill_ahead(ahead))
            self._say_next(ready=False)

    def _say_next(self, *, ready: bool) -> None:
        ahead = self._ahead
        job = next((j for j in self.state["queue"] if ahead is not None and j["id"] == ahead.job_id), None)
        self.state["next"] = {"title": job["title"], "company": job["company"], "ready": ready} if job and not ahead.failed else None
        self._save()

    async def _take_over(self, ahead: Ahead, job: dict[str, Any]) -> bool:
        """Its turn: from now on the user sees this form, at whatever point it is. False when it has to be filled anew."""
        if ahead.failed:
            return False
        before, self.rt.desk = self.rt.desk, ahead.desk
        ahead.voice.loud = True
        self._about(job, [])
        self._step("Picking your resume and filling the form")
        await self._front()
        if ahead.work is not None:
            await ahead.work
        if ahead.failed or ahead.task_id is None:
            self.rt.desk = before
            self.state["steps"].pop()
            return False
        self.state["task_id"] = ahead.task_id
        self.state["job"]["resume"] = ahead.resume
        self._save()
        await self._follow()
        return True

    def skip(self) -> None:
        """Leave the form that is waiting. Nothing is sent; the next chosen job starts."""
        if self.busy or self.state["phase"] not in WAITING:
            raise FlowError(409, "No form is waiting for you")
        asked = self._asked(self.state.get("interrupt"))
        self.rt.own.forget()
        sent = SubmitLedger(self.rt.settings.state_dir / "submits").pressed_for(self.state["task_id"])
        with self.rt.pool.connection() as c:
            repo.set_status(c, self.state["task_id"], "submitted_unconfirmed" if sent and asked == ["after_send"] else "withdrawn")
        task, form, job = self.state["task_id"], self.state.get("url") or "", (self.state.get("filling") or {}).get("id")
        self._finish("done", SKIPPED_AFTER_SEND.get(asked[0], FINISHED["submitted_unconfirmed"]) if sent and len(asked) == 1 else "Skipped. Nothing was sent.")
        if sent and asked != ["own_chrome"]:
            self._late = asyncio.get_running_loop().create_task(self._arrived_after_all(self.rt.desk, task, form, job))
        if self.state.get("filling"):
            self._launch(asyncio.sleep(0))

    async def _arrived_after_all(self, desk: Desk, task_id: str, form: str, job_id: int | None) -> None:
        """The user skipped a form whose send was pressed, and then typed the code in the page all the same: the tracker
        and the count say so. Looks only while that page is open and nothing else happens at that desk."""
        end = time.time() + LATE_SECONDS
        while time.time() < end:
            await asyncio.sleep(CHECK_LOOK_SECONDS)
            here = self.rt.desk is desk
            if desk.lock.locked() or (here and (self.busy or self.state["phase"] in WAITING)) or (gw := desk.gateway) is None:
                return
            try:
                with activity.quietly(activity.Voice()):
                    page = await gw.snapshot()
            except Exception as exc:  # the page is changing, or the user is in the middle of it
                log.info("couldn't look at the page of the skipped form: %s", exc)
                continue
            if urlsplit(page.url).hostname != urlsplit(form).hostname:
                return
            if not says_it_arrived(page, form):
                continue
            with self.rt.pool.connection() as c:
                repo.set_status(c, task_id, "submitted")
                repo.append_event(c, task_id, "arrived_after_skip", {"page": page.url})
            results = [{**r, "sent": True, "message": FINISHED["submitted"]} if job_id is not None and r["id"] == job_id else r for r in self.state.get("results") or []]
            self.state["results"] = results
            if self.state["phase"] in OVER:
                self.state["message"] = _round_over(results) if len(results) > 1 else FINISHED["submitted"]
            self._save()
            return

    # ------------------------------------------------------------ flow

    def start(self, url: str) -> None:
        if self.busy:
            raise FlowError(409, "A run is already going")
        practice = not url
        if practice:  # a fresh address each time, so each run is its own job entry
            url = f"{self.rt.settings.practice_url}?run={int(time.time())}"
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise FlowError(422, "That isn't a web link")
        activity.clear()
        self.state = {**idle(), "phase": "working", "url": url}
        self.run_id = self.store.create(self.state)
        self._launch(self._run(url, practice))

    async def _wait(self, task_id: str) -> dict[str, Any]:
        while True:
            info = self.rt.tasks.get(task_id)
            if info is not None and info.status not in {"running", "queued"}:
                return {"status": info.status, "interrupt": info.interrupt, "result": info.result or {},
                        "error": info.error}
            await asyncio.sleep(POLL_SECONDS)

    async def _front(self) -> None:
        """Bring the agent's browser window to the front, so the user sees the work. Best effort."""
        try:
            await (await self.rt.browser()).bring_to_front()
        except Exception as exc:  # the run doesn't depend on it
            log.info("couldn't bring the agent's browser to the front: %s", exc)

    async def _run(self, url: str, practice: bool) -> None:
        await self._front()
        self._step("Reading the job and scoring it against your profile")
        found = await self._wait(actions.start_discovery(self.rt, site="url", url=url, one_job=True).task_id)
        result = found["result"]
        if found["status"] == "error":
            return self._finish("failed", found["error"] or "The job page couldn't be read.")
        if host := result.get("needs_domain"):
            return self._finish("failed", f"You haven't allowed {host} yet. Add it under Details, Domains.")
        if blocker := result.get("blocker"):
            if blocker["kind"] == "closed":
                return self._finish("failed", f"{blocker['detail']}. Nothing was filled in.")
            return self._finish("failed", f"{blocker['detail']}. Handle it in the agent's browser, then start again.")
        best = self._best_job(result.get("job_ids") or [])
        if best is None:
            return self._finish("failed", "No job was found on that page.")
        self._about(best, result.get("errors") or [])
        local = urlsplit(best["url"]).hostname in LOCAL_HOSTS
        if not local and not self.rt.settings.fill_real_sites:
            return self._finish("scored", "Scored. Filling real job sites is off. Turn it on with AJA_FILL_REAL_SITES=1 "
                                          "once the browser checks pass on this computer.")
        if practice:
            self._retire_practice_runs()
        await self._apply(best["id"])

    def _about(self, job: dict[str, Any], errors: list[str]) -> None:
        match, analysis = job.get("match") or {}, job.get("analysis") or {}
        self.state["job"] = {"id": job["id"], "title": analysis.get("title") or job["title"],
                             "company": analysis.get("company") or job["company"], "score": job["score"],
                             "reasons": match.get("reasons", []), "missing": match.get("missing_required", []), "errors": errors}
        self._save()

    async def _apply(self, job_id: int, *, url: str | None = None) -> None:
        self._step("Picking your resume and filling the form")
        started = actions.start_application(self.rt, job_id, url=url)
        self.state["task_id"] = started.task_id
        self.state["job"]["resume"] = started.resume
        self._save()
        await self._follow()

    def _best_job(self, ids: list[int]) -> dict[str, Any] | None:
        if not ids:
            return None
        with self.rt.pool.connection() as c:
            rows = c.execute("""SELECT j.id, j.url, j.company, j.title, a.score, a.match, a.analysis
                                FROM jobs j LEFT JOIN job_analysis a ON a.job_id = j.id WHERE j.id = ANY(%s)""",
                             (list(ids),)).fetchall()
        return max(rows, key=lambda j: j["score"] if j["score"] is not None else -1) if rows else None

    def _retire_practice_runs(self) -> None:
        """Earlier practice runs are the same made-up job, which the tracker would refuse as a duplicate."""
        prefix = self.rt.settings.practice_url
        with self.rt.pool.connection() as c:
            rows = c.execute("SELECT p.task_id, p.status FROM applications p JOIN jobs j ON j.id = p.job_id "
                             "WHERE j.url LIKE %s", (prefix + "%",)).fetchall()
            for row in rows:
                if row["status"] not in ENDED:
                    repo.set_status(c, row["task_id"], "withdrawn")

    async def _follow(self) -> None:
        task = await self._wait(self.state["task_id"])
        if task["status"] == "waiting_user" and task["interrupt"]:
            if self._type_drafts(task["interrupt"]):
                self._step("Writing the answers from your resume")
                actions.resume_application(self.rt, self.state["task_id"], {"answers": self.state["drafts"]})
                return await self._follow()
            self._show(task["interrupt"])
            return
        if task["status"] == "error":
            log.warning("application %s stopped: %s", self.state["task_id"], task["error"])
            message = self._give_up(self.state["task_id"], str(task["error"] or ""))
            self.state["fault"] = message == FAULT
            return self._finish("failed", message)
        status = (task["result"] or {}).get("status") or task["status"]
        self._finish("done", FINISHED.get(status, f"Finished: {status}"))

    def _give_up(self, task_id: str, why: str = "") -> str:
        """Close an application that stopped with an error, so that the job can be tried again; what to tell the user."""
        sent = SubmitLedger(self.rt.settings.state_dir / "submits").pressed_for(task_id)
        with self.rt.pool.connection() as c:
            repo.set_status(c, task_id, "submitted_unconfirmed" if sent else "failed")
        if sent:
            return "I pressed send once and then lost contact with the browser. Check your mail or the company's page before trying again"
        technical = not why or re.search(r"\w+_\w+|###|Error:|Traceback|\bexception\b", why)
        return FAULT if technical else why

    @staticmethod
    def _drafts(waiting: dict[str, Any]) -> tuple[dict[str, str], bool]:
        """The drafts written from the resume, and whether they are all that was asked.

        Drafts are typed in without asking: they already passed the grounding check, and
        the user reads and can edit them on the review screen, where nothing has been sent.
        """
        questions = waiting.get("questions") or []
        drafts = {q["ref"]: q["proposed"] for q in questions if q.get("outcome") == "confirm_generated" and q.get("proposed")} if waiting.get("kind") == "needs_input" else {}
        return drafts, bool(drafts) and len(drafts) == len(questions)

    def _type_drafts(self, waiting: dict[str, Any]) -> bool:
        self.state["drafts"], only = self._drafts(waiting)
        return only

    @staticmethod
    def _asked(waiting: dict[str, Any] | None) -> list[str | None]:
        return [q.get("key") for q in (waiting or {}).get("questions") or []]

    def _show(self, waiting: dict[str, Any], *, again: bool = False) -> None:
        for note in waiting.get("notes") or []:  # what the agent did by itself, e.g. a skill it used
            self._step(note)
        if waiting.get("paused"):
            self.state.update(phase="ask", interrupt=waiting, control=True)
            self._step("You have control of the agent's browser")
            return
        asks = waiting.get("kind") == "needs_input"
        if asks:
            self._type_drafts(waiting)
            drafts = self.state["drafts"]
            questions = [{**q, "memory": m.as_dict() if (m := memory_for(q)) else None}
                         for q in waiting.get("questions") or [] if q["ref"] not in drafts]
            waiting = {**waiting, "questions": questions}
        activity.rest()
        keys = [q.get("key") for q in waiting.get("questions") or []]
        self._step("Waiting for the code from your mail" if keys == ["site_code"] else "Waiting for you to press Submit in your Chrome" if keys == ["own_chrome"]
                   else "Waiting for your answers" if asks else "Waiting for your approval")
        # A Take control that arrived as the run reached this point still stands.
        self.state.update(phase="ask" if asks else "review", interrupt=waiting, control=bool(self.state.get("control")))
        self._save()
        self._ready_line((self.state.get("job") or self.state.get("filling") or {}).get("company") or "", self._since, self._gateway())
        if keys == ["own_chrome"]:
            self.rt.own.turn(self.state["task_id"])
            self._to_your_chrome(open_it=not again)
        if asks and len(keys) == 1 and keys[0] in {"human_check", "site_code", "after_send"}:
            self._watching = asyncio.get_running_loop().create_task(self._go_on_after_check(waiting, keys[0]))
        self._start_ahead()

    async def _go_on_after_check(self, waiting: dict[str, Any], key: str) -> None:
        """The user does the site's human check, or types the code it mailed, in the agent's browser. Once the check is
        gone, or the site says that the application arrived, go on without another click."""
        from app.discovery.adapters import GenericAdapter  # noqa: PLC0415
        form = self.state.get("url") or ""
        sent = SubmitLedger(self.rt.settings.state_dir / "submits").pressed_for(self.state["task_id"])

        while True:
            await asyncio.sleep(CHECK_LOOK_SECONDS)
            if self.busy or self.state.get("interrupt") is not waiting or self.state["phase"] != "ask":
                return
            if self.state.get("control") and not sent:
                return  # before the form: the user gives the browser back when they are done there
            if (gw := self._gateway()) is None:
                return
            try:
                page = await gw.snapshot()
            except Exception as exc:  # the page is changing, or the user is in the middle of it
                log.info("couldn't look at what the site is waiting for: %s", exc)
                continue
            finally:
                activity.rest()
            check = GenericAdapter().detect_blocker(page)
            over = says_it_arrived(page, form) or (key == "human_check" and (check is None or check.kind != "challenge"))
            if over and self.state.get("interrupt") is waiting and not self.busy:
                self.reply(answers={})
                return

    # ------------------------------------------------------------ the user's own Chrome

    def _own(self, **now: Any) -> None:
        self.state["own"] = {"ready": self.rt.own.ready, "folder": str(self.rt.own.folder), "or_here": not self.rt.own.only_there((self.rt.own.form or {}).get("url")), **now}
        self._save()

    def _to_your_chrome(self, *, open_it: bool) -> None:
        """Open the form in the user's Chrome, where the extension fills it. Without the extension, the island says how to put it there."""
        own = self.rt.own
        if not own.ready:
            return self._own(stage="setup")
        if not open_it:
            before = {k: v for k, v in (self.state.get("own") or {}).items() if k not in {"ready", "folder", "or_here"}}
            if before.get("stage") in {"filled", "pressed", "refused"}:
                return self._own(**before)  # the app was started again; the page in the user's Chrome is still there
        self._own(stage="opening")
        own.open()
        if self._watching is not None:
            self._watching.cancel()
        self._watching = asyncio.get_running_loop().create_task(self._no_answer_there(self.state.get("interrupt")))

    async def _no_answer_there(self, waiting: dict[str, Any] | None) -> None:
        """The page was opened, and nothing asked for its form: the extension isn't there. Say how to put it in."""
        await asyncio.sleep(CHROME_ASKS_SECONDS)
        if self.state.get("interrupt") is waiting and (self.state.get("own") or {}).get("stage") == "opening" and not self.rt.own.asked:
            self.rt.own.silent()
            self._own(stage="setup")

    def _in_your_chrome(self) -> bool:
        return self.state["phase"] == "ask" and not self.busy and self._asked(self.state.get("interrupt")) == ["own_chrome"]

    def own_chrome(self, action: str) -> None:
        if not self._in_your_chrome():
            raise FlowError(409, "No form is waiting in your Chrome")
        if action == "sent":
            self.reply(answers={"own_chrome": "yes"})
        elif action == "here":  # shown for the user's approval in the island, and sent from the agent's browser
            self.reply(answers={"own_chrome": FROM_HERE})
        else:
            self._to_your_chrome(open_it=True)

    def chrome_hello(self, version: str) -> bool:
        """The extension is there (just put in, or Chrome just started). True when it should load itself again."""
        own = self.rt.own
        own.heard(version)
        if own.old(version):
            return True
        back, own.reloading = own.reloading, False
        if self._in_your_chrome() and (back or (self.state.get("own") or {}).get("stage") == "setup"):
            self._to_your_chrome(open_it=True)  # not when Chrome merely started: it is opening the form's page at that moment
        return False

    def chrome_form(self, url: str, text: str, version: str = "") -> dict[str, Any]:
        """A page in the user's Chrome asks: is there a form for me, or did the waiting one just arrive?"""
        own = self.rt.own
        own.heard(version)
        if not self._in_your_chrome() or not own.is_for(url):
            return {"form": None}
        if done := self._arrived_there(url, ""):  # at first only the address counts: a form's page can thank for the interest too
            return done
        if own.at_form(url) and own.old(version):
            return {"form": None, "reload": True}  # it says hello when it is back, and the page is opened again
        own.seen_text = text
        form, said = own.hand_over(url), refused_there(text)
        if form and said:
            before = self.state.get("own") or {}
            self._own(stage="refused", said=said, filled=before.get("filled"), missing=before.get("missing") or [])
        return {"form": form, "said": said}

    def chrome_said(self, url: str, text: str, *, filled: int | None, missing: list[str], pressed: bool, changed: list[tuple[str, str]] = ()) -> dict[str, Any]:
        own = self.rt.own
        if not self._in_your_chrome() or not own.is_for(url):
            return {}
        if changed:
            self._learn({"filled": [{"ref": f"there{i}", "label": label} for i, (label, _) in enumerate(changed)]},
                        {f"there{i}": value for i, (_, value) in enumerate(changed)}, (self.state.get("job") or {}).get("company") or "")
            self._save()
            return {}
        known = {" ".join(x.split()) for x in own.seen_text.splitlines()}
        text = "\n".join(x for x in text.splitlines() if " ".join(x.split()) not in known) if pressed else ""
        if done := self._arrived_there(url, text):
            return done
        before = self.state.get("own") or {}
        if said := refused_there(text):
            self._own(stage="refused", said=said, filled=before.get("filled"), missing=before.get("missing") or [])
        elif filled is not None:
            self._own(stage="refused" if before.get("said") else "filled", said=before.get("said"), filled=filled, missing=missing)
        elif pressed:
            self._own(stage="pressed", filled=before.get("filled"), missing=[])
        return {}

    def _arrived_there(self, url: str, text: str) -> dict[str, Any] | None:
        if not arrived(text, url, (self.rt.own.form or {}).get("url") or ""):
            return None
        company = (self.state.get("job") or {}).get("company") or ""
        self.reply(answers={"own_chrome": "yes"})
        return {"arrived": True, "company": company}

    def reply(self, *, answers: dict[str, str] | None = None, remember_refs: list[str] | None = None,
              approve: bool | None = None, edits: dict[str, str] | None = None,
              confirm_skill: bool | None = None, declared: dict[str, str] | None = None) -> None:
        waiting = self.state.get("interrupt")
        if self.busy or not waiting:
            raise FlowError(409, "Nothing is waiting for an answer right now")
        if waiting.get("paused"):
            raise FlowError(409, "You have control. Press Resume to hand it back")
        if self.state.get("control"):  # answering is handing back too
            if (gw := self._gateway()) is not None:
                gw.hand_back()
        company = (self.state.get("job") or {}).get("company") or ""
        if waiting["kind"] == "approve_submit":
            edits = {ref: v.strip() for ref, v in (edits or {}).items() if v.strip()}
            if edits:  # typed in again and reviewed again; what was wrong once shouldn't be wrong on the next form
                payload, text = {"answers": edits}, "Typing in your changes"
                self._learn(waiting, edits, company)
            elif approve is None:
                raise FlowError(422, "Choose submit or cancel")
            else:
                payload = {"approve": approve, "nonce": waiting.get("nonce")}
                text = "Submitting" if approve else "Cancelling"
                if approve:
                    with self.rt.pool.connection() as c:
                        learn_from_sent(c, waiting.get("filled") or [], company)
        else:
            given = {ref: v.strip() for ref, v in (answers or {}).items() if v and v.strip()}
            with self.rt.pool.connection() as c:  # a personal answer comes as "declared"; a consent does too, and is never kept
                self.state["saved"] += remember(c, waiting.get("questions") or [], {**given, **{r: str(v) for r, v in (declared or {}).items() if v}},
                                                set(remember_refs or []), company)
            if given or declared:
                self._ahead_knows_more()
            payload = {"answers": {**self.state.get("drafts", {}), **given}, "declared": declared or {}, "by_user": True}
            if confirm_skill is not None:
                payload["confirm_skill"] = confirm_skill
            asked = [q.get("key") for q in waiting.get("questions") or []]
            text = "Reading what the site says" if asked in (["site_code"], ["after_send"], ["human_check"], ["own_chrome"]) else "Typing in the answers and checking the form"
        self.state.update(phase="working", interrupt=None, restored=False, control=False)
        self._step(text)
        task_id = self.state["task_id"]

        async def work() -> None:
            actions.resume_application(self.rt, task_id, payload)
            await self._follow()

        self._launch(work())

    def _learn(self, waiting: dict[str, Any], edits: dict[str, str], company: str) -> None:
        """A value the user corrected, on the review or on the page in their own Chrome, replaces what was remembered for it."""
        questions = [{"ref": f["ref"], "label": f["label"], "role": f.get("role") or "textbox", "options": f.get("options") or [], "outcome": "needs_user"}
                     for f in waiting.get("filled") or [] if f["ref"] in edits]
        keep = {q["ref"] for q in questions if (m := memory_for(q)) and m.default}
        with self.rt.pool.connection() as c:
            self.state["saved"] = list(dict.fromkeys([*self.state["saved"], *remember(c, questions, edits, keep, company)]))
        self._ahead_knows_more()

    # ------------------------------------------------------------ the user takes control

    def _gateway(self):
        return self.rt.gateway  # None until the agent's browser was first used

    async def take_control(self) -> None:
        """The user works in the agent's browser, at any time.

        While the run waits for them it is immediate. While the agent works, it takes effect between
        two browser actions: the action under way finishes, and nothing more happens in the browser
        until they press Resume. What they click and choose is noted (never what they type) so the
        agent can learn the steps; the island says so.
        """
        if self.state.get("control"):
            return
        if self.state["phase"] not in {"working", "ask", "review"}:
            raise FlowError(409, "Nothing is running")
        self.state["control"] = True
        self.state["handoff_started"] = int(time.time() * 1000)
        self.state["handoff_labels"] = [q.get("label", "") for q in (self.state.get("interrupt") or {}).get("questions") or []]
        if self.busy:
            gw = self._gateway() or await self.rt.browser()
            gw.request_pause()
            self._step("Stopping at the next step; then you have control")
            return
        try:  # waiting: the page is the user's now, nothing the agent armed may stop them
            await (await self.rt.browser()).release_barrier()
        except Exception as exc:
            log.info("couldn't release the send barrier for the user: %s", exc)
        self._step("You have control of the agent's browser")

    def _handoff(self) -> dict[str, Any]:
        waiting = self.state.get("interrupt") or {}
        labels = self.state.get("handoff_labels") or []
        goal = (f"get past this on the form: {', '.join(x for x in labels if x)}" if any(labels)
                else "carry on with the application from this page")
        return {"started_ms": self.state.get("handoff_started") or 0, "ended_ms": int(time.time() * 1000),
                "goal": goal[:300], "labels": [x for x in labels if x][:10],
                "kind": waiting.get("kind")}

    def resume_control(self) -> None:
        """The user gives control back. The agent reads the page again and carries on from it, and learns
        from what they did if it is worth learning (the island then asks Keep or Forget)."""
        if not self.state.get("control"):
            raise FlowError(409, "You don't have control right now")
        gw = self._gateway()
        handoff = self._handoff()
        self.state["control"] = False
        if gw is not None:
            gw.hand_back()
        waiting = self.state.get("interrupt")
        if self.busy or not waiting:
            # Handed back before the agent reached a stopping point (or while it read the job page):
            # it simply goes on.
            self._step("Carrying on")
            return
        payload: dict[str, Any] = ({"reread": True, "handoff": handoff} if waiting["kind"] == "approve_submit"
                                   else {"answers": dict(self.state.get("drafts", {})), "after_control": True,
                                         "handoff": handoff, "by_user": True})
        self.state.update(phase="working", interrupt=None, restored=False)
        self._step("Reading the page you left and carrying on")
        task_id = self.state["task_id"]

        async def work() -> None:
            actions.resume_application(self.rt, task_id, payload)
            await self._follow()

        self._launch(work())
