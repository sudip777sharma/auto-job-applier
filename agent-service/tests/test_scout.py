"""More companies, found by the app itself in a long public list (app/discovery/scout.py). Made-up companies, no network."""

import asyncio
import json

import httpx
import pytest

from app.discovery import scout as module
from app.discovery.scout import PART, Scout, place_names

CITIES = ["Bangalore", "Pune"]


class Web:
    """The three services. ``jobs``: what each made-up company has open: (title, place)."""

    def __init__(self, **jobs):
        self.jobs, self.asked, self.robots = jobs, [], ""
        self.refuse: set[str] = set()  # hosts that say 403
        self.busy: dict[str, int] = {}  # token: so many times 429 first
        self.offline = 0  # so many requests without a line
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self.reply))

    def reply(self, request):
        host, path = request.url.host, request.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text=self.robots, headers={"content-type": "text/plain"})
        token = next(p for p in path.split("/") if p and p not in {"v1", "v0", "boards", "postings", "jobs"})
        if self.offline > 0:
            self.offline -= 1
            raise httpx.ConnectError("no line")
        self.asked.append(token)
        if host in self.refuse:
            return httpx.Response(403)
        if self.busy.get(token):
            self.busy[token] -= 1
            return httpx.Response(429, headers={"retry-after": "7"})
        if token not in self.jobs:
            return httpx.Response(404)
        rows = self.jobs[token]
        if "greenhouse" in host:
            return httpx.Response(200, json={"jobs": [{"title": t, "location": {"name": p}} for t, p in rows]})
        if "lever" in host:
            assert "Bengaluru, Karnataka, India" in request.url.params.get_list("location")
            return httpx.Response(200, json=[{"text": t, "categories": {"location": p}} for t, p in rows])
        data = {"jobBoard": {"jobPostings": [{"title": t, "locationName": p.split("|")[0], "secondaryLocations": [{"locationName": x} for x in p.split("|")[1:]]} for t, p in rows]}}
        return httpx.Response(200, text=f"<script>window.__appData = {json.dumps(data)};\nother();</script>")


JAVA = ("Java Developer", "Bengaluru, India")


def scout(folder, web, companies, **more):
    slept = []

    async def sleep(s):
        slept.append(s)
        await asyncio.sleep(0)

    s = Scout(folder, cities=CITIES, years=2.4, http=web.http, companies=companies, sleep=sleep, **more)
    s.slept = slept
    return s


def boards(folder):
    return [(b["ats"], b["token"], b["name"], b["fits"]) for b in json.loads((folder / "boards.json").read_text())]


async def test_companies_with_jobs_that_fit_are_written_down(tmp_path):
    web = Web(acme=[JAVA, ("Software Engineer", "Pune"), ("Staff Engineer, Java", "Pune")], far=[("Java Developer", "Paris")], sales=[("Account Manager", "Pune")],
              beta=[("Backend Engineer", "Pune")], gamma=[("SDE 2", "London|Bangalore")])
    s = scout(tmp_path, web, {"greenhouse": {"acme": "Acme Ltd", "far": "", "sales": "", "gone": ""}, "lever": {"beta": ""}, "ashby": {"gamma": "Gamma", "empty": ""}})
    assert await s.run() == 3 and s.looked_at == 7
    assert boards(tmp_path) == [("greenhouse", "acme", "Acme Ltd", 2), ("ashby", "gamma", "Gamma", 1), ("lever", "beta", "", 1)]


async def test_it_goes_on_where_it_stopped_and_starts_again_after_a_month(tmp_path, monkeypatch):
    names = {f"c{n:03d}": "" for n in range(PART * 2 + 5)}
    web = Web(**{n: [JAVA] for n in names})
    first = scout(tmp_path, web, {"greenhouse": names})

    real = first._write

    def write_and_close():  # the app is closed after the first part
        real()
        raise asyncio.CancelledError

    first._write = write_and_close
    with pytest.raises(asyncio.CancelledError):
        await first.run()
    assert len(web.asked) == PART and len(boards(tmp_path)) == PART
    assert await scout(tmp_path, web, {"greenhouse": names}).run() == len(names)
    assert len(web.asked) == len(names) == len(set(web.asked)), "none is asked twice"
    assert await scout(tmp_path, web, {"greenhouse": names}).run() == 0 and len(web.asked) == len(names), "this month is done"

    later = module.time.time() + module.AGAIN_SECONDS + 1
    monkeypatch.setattr(module.time, "time", lambda: later)
    del web.jobs["c000"]
    web.jobs["c001"] = [("Java Developer", "Oslo")]
    assert await scout(tmp_path, web, {"greenhouse": names}).run() == len(names) - 2, "closed jobs are taken off"
    # Other cities are another round, from the start.
    assert Scout(tmp_path, cities=["Chennai"], years=2.4, companies={"greenhouse": names}).state["next"] == {}


async def test_a_source_that_refuses_is_left_alone_and_the_others_go_on(tmp_path):
    names = {f"c{n:03d}": "" for n in range(PART * 5)}
    web = Web(beta=[JAVA])
    web.refuse = {"boards-api.greenhouse.io"}
    s = scout(tmp_path, web, {"greenhouse": names, "lever": {"beta": ""}})
    assert await s.run() == 1 and s.state["left_alone"] == {"greenhouse": "it refused too often"} and len(web.asked) <= PART + 1
    asked = len(web.asked)
    assert await scout(tmp_path, web, {"greenhouse": names, "lever": {"beta": ""}}).run() == 0 and len(web.asked) == asked


async def test_robots_txt_is_kept(tmp_path):
    web = Web(acme=[JAVA])
    web.robots = "User-agent: *\nDisallow: /"
    s = scout(tmp_path, web, {"greenhouse": {"acme": ""}})
    assert await s.run() == 0 and not web.asked and "robots.txt" in s.state["left_alone"]["greenhouse"]


async def test_it_waits_for_a_busy_server_for_the_line_and_for_the_user_s_forms(tmp_path):
    web = Web(acme=[JAVA], beta=[JAVA])
    web.busy, web.offline = {"acme": 2}, 2
    waits = iter([True, True, False, False, False])
    s = scout(tmp_path, web, {"greenhouse": {"acme": "", "beta": ""}}, wait=lambda: next(waits, False))
    assert await s.run() == 2
    assert s.slept[:3] == [5, 5, 60] and s.slept.count(7.0) == 2, "twice for a form, once without a line, and as long as the server asked"


async def test_a_service_that_can_t_be_reached_is_tried_again_at_the_next_start(tmp_path):
    web = Web(acme=[JAVA])
    web.offline = 10_000
    s = scout(tmp_path, web, {"greenhouse": {"acme": ""}})
    assert await s.run() == 0 and s.state["finished"] is None and len(s.slept) == module.NO_LINE and max(s.slept) == 600
    web.offline = 0
    assert await scout(tmp_path, web, {"greenhouse": {"acme": ""}}).run() == 1


async def test_an_answer_nobody_understands_stops_nothing(tmp_path):
    web = Web(good=[JAVA])
    real = web.reply
    web.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>maintenance") if "odd" in r.url.path else real(r)))
    s = scout(tmp_path, web, {"greenhouse": {"odd": "", "good": ""}, "ashby": {"odd2": ""}, "lever": {"odd3": ""}})
    assert await s.run() == 1


async def test_a_file_that_is_in_use_is_written_the_next_time(tmp_path, monkeypatch):
    names = {f"c{n:03d}": "" for n in range(PART + 1)}
    web, real, locked = Web(**{n: [JAVA] for n in names}), module.Path.replace, [True, True]

    def replace(self, target):
        if locked:
            locked.pop()
            raise PermissionError(32, "used by another process")
        return real(self, target)

    monkeypatch.setattr(module.Path, "replace", replace)
    assert await scout(tmp_path, web, {"greenhouse": names}).run() == len(names) == len(boards(tmp_path))


def test_how_companies_write_a_city():
    names = place_names(["Bangalore"])
    assert {"Bangalore", "Bengaluru", "Bengaluru, India", "Bengaluru, Karnataka, India", "Remote - India"} <= set(names) and len(names) == len(set(names))


def test_the_long_list_that_comes_with_the_app():
    companies = json.loads(module.COMPANIES.read_text(encoding="utf-8"))
    assert {k: len(v) > 2000 for k, v in companies.items()} == {"greenhouse": True, "lever": True, "ashby": True}
    assert module.COMPANIES.with_name("companies.LICENSE").read_text(encoding="utf-8").count("MIT License") == 1
