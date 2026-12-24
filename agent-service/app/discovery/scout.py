"""More companies than the ones that came with the app.

A public list names about 14,000 companies with a public job feed (companies.json). Most have nothing in the user's cities.
While the app is open and no form is being filled, this looks through them once a month, a few requests at a time, and writes
down the ones with jobs there whose titles fit (boards.json in the app's own data). Looking for jobs reads those companies too.

It asks for titles and places only, of feeds that are published for this, without a login. It keeps to robots.txt, slows down
when a server asks for it, and leaves a source alone that refuses. It goes on where it stopped when the app was closed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.robotparser import RobotFileParser

import httpx

from app.discovery.boards import OpenJob, why_not_by_title
from app.matching.places import canonical, other_names, state_of

log = logging.getLogger(__name__)
COMPANIES = Path(__file__).with_name("companies.json")
AGENT = "auto-job-applier (personal job search; one user)"
AT_ONCE = {"greenhouse": 5, "lever": 3, "ashby": 3}
PART = 40  # companies between two looks at whether the app needs the line for something else
AGAIN_SECONDS = 30 * 86400
REFUSALS = 25  # so many times "no" from one source, and it is left alone for this round
NO_LINE = 20  # tries, ten minutes apart in the end; then the next start of the app goes on
_ASHBY = re.compile(r"window\.__appData\s*=\s*")


class Refused(Exception):
    """The server doesn't want to be asked now."""


def place_names(cities: list[str]) -> list[str]:
    """How companies write these cities. Lever gives the jobs of a place only for its exact name."""
    out = ["India", "Remote - India", "Remote, India", "India - Remote", "India (Remote)", "Remote (India)", "India Remote", "Remote India"]
    for city in cities:
        for name in dict.fromkeys([city, canonical(city).title(), *(n.title() for n in other_names(city))]):
            state = state_of(city)
            out += [name, f"{name}, India", *([f"{name}, {state}", f"{name}, {state}, India"] if state else [])]
    return list(dict.fromkeys(out))


def _url(ats: str, token: str, places: list[str]) -> str:
    t = quote(token, safe="%")
    return {"greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{t}/jobs",
            "lever": f"https://api.lever.co/v0/postings/{t}?mode=json&" + "&".join("location=" + quote(p) for p in places),
            "ashby": f"https://jobs.ashbyhq.com/{t}"}[ats]  # its feed carries every text; this page has the same list without them


def _jobs(ats: str, answer: httpx.Response) -> list[tuple[str, str]]:
    """(title, place) of each open job."""
    if ats == "greenhouse":
        return [(j.get("title") or "", (j.get("location") or {}).get("name") or "") for j in answer.json().get("jobs") or []]
    if ats == "lever":
        cats = lambda j: j.get("categories") or {}  # noqa: E731
        return [(j.get("text") or "", "; ".join(cats(j).get("allLocations") or [cats(j).get("location") or ""]) + (" remote" if j.get("workplaceType") == "remote" else ""))
                for j in answer.json() or []]
    if not (m := _ASHBY.search(answer.text)):
        return []
    data, _ = json.JSONDecoder().raw_decode(answer.text, m.end())
    return [(j.get("title") or "", "; ".join([j.get("locationName") or "", *((x.get("locationName") or "") for x in j.get("secondaryLocations") or [])])
             + (" remote" if (j.get("workplaceType") or "").lower() == "remote" else "")) for j in (data.get("jobBoard") or {}).get("jobPostings") or []]


class Scout:
    def __init__(self, folder: Path, *, cities: list[str], years: float | None, wait: Callable[[], bool] = lambda: False,
                 companies: dict[str, dict[str, str]] | None = None, http: httpx.AsyncClient | None = None, sleep=asyncio.sleep) -> None:
        self.folder, self.cities, self.years, self.wait = folder, cities, years, wait
        self.companies = companies if companies is not None else json.loads(COMPANIES.read_text(encoding="utf-8"))
        self._http, self._sleep = http, sleep
        self._places = place_names(cities)
        # Another city or another list means another round.
        self._of = f"{zlib.crc32(json.dumps([sorted(map(canonical, cities)), self.companies], sort_keys=True).encode()):08x}"
        self.state = self._read()

    def _read(self) -> dict[str, Any]:
        try:
            state = json.loads((self.folder / "scout.json").read_text(encoding="utf-8"))
            if state["of"] == self._of:
                return state
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {"of": self._of, "next": {}, "left_alone": {}, "found": {}, "finished": None}

    def _write(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        found = sorted(((k.split(":", 1), v) for k, v in self.state["found"].items()), key=lambda x: (-x[1], x[0]))
        boards = [{"ats": ats, "token": token, "name": self.companies.get(ats, {}).get(token) or "", "fits": n} for (ats, token), n in found]
        for name, data in (("scout.json", self.state), ("boards.json", boards)):
            part = self.folder / f"{name}.new"
            try:
                part.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                part.replace(self.folder / name)  # never half a file, also when the app is closed at this moment
            except OSError as exc:  # Windows, while something else reads it: the next part writes it again
                log.info("%s not written: %s", name, exc)

    @property
    def looked_at(self) -> int:
        return sum(self.state["next"].values())

    async def run(self) -> int:
        """Look through what is left of this round. Returns how many companies fit; 0 when there was nothing to do."""
        if not self.cities:
            return 0
        if self.state["finished"]:
            if time.time() - self.state["finished"] < AGAIN_SECONDS:
                return 0
            self.state.update(next={}, left_alone={}, finished=None)  # what was found stays until its company is looked at again
        started, http = time.time(), self._http or httpx.AsyncClient(timeout=30, follow_redirects=True, headers={"User-Agent": AGENT})
        try:
            whole = await asyncio.gather(*(self._source(http, ats, list(tokens)) for ats, tokens in self.companies.items()))
        finally:
            if self._http is None:
                await http.aclose()
        if all(whole):
            self.state["finished"] = time.time()
        self._write()
        log.info("looked through %d companies in %.0f s: %d fit; left alone: %s", self.looked_at, time.time() - started, len(self.state["found"]), self.state["left_alone"] or "none")
        return len(self.state["found"])

    async def _allowed(self, http: httpx.AsyncClient, ats: str) -> bool:
        url = httpx.URL(_url(ats, "example", self._places[:1]))
        try:
            r = await http.get(f"https://{url.host}/robots.txt")
        except httpx.HTTPError:
            return True  # the line is down, or there is none: the first companies will show it
        if r.status_code != 200 or "html" in r.headers.get("content-type", ""):
            return True
        rules = RobotFileParser()
        rules.parse(r.text.splitlines())
        return rules.can_fetch(AGENT, str(url))

    async def _source(self, http: httpx.AsyncClient, ats: str, tokens: list[str]) -> bool:
        """Look through one service's companies. False when it couldn't be reached: there is something left for the next time."""
        s, at_once, refused = self.state, asyncio.Semaphore(AT_ONCE.get(ats, 3)), 0
        if ats in s["left_alone"] or s["next"].get(ats, 0) >= len(tokens):
            return True
        if not await self._allowed(http, ats):
            s["left_alone"][ats] = "its robots.txt says no"
            return True

        async def one(token: str) -> int | Exception:
            async with at_once:
                try:
                    return await self._fitting(http, ats, token)
                except (Refused, httpx.TransportError) as exc:
                    return exc

        offline = 0
        while (at := s["next"].get(ats, 0)) < len(tokens):
            while self.wait():
                await self._sleep(5)
            part = tokens[at:at + PART]
            answers = await asyncio.gather(*(one(t) for t in part))
            if all(isinstance(a, httpx.TransportError) for a in answers):  # no internet: the same ones again, later
                if (offline := offline + 1) > NO_LINE:
                    return False
                await self._sleep(min(600, 60 * offline))
                continue
            offline = 0
            for token, n in zip(part, answers):
                if isinstance(n, int) and n:
                    s["found"][f"{ats}:{token}"] = n
                elif isinstance(n, int):
                    s["found"].pop(f"{ats}:{token}", None)
            refused += sum(isinstance(a, Refused) for a in answers)
            s["next"][ats] = at + len(part)
            if refused > REFUSALS:
                s["left_alone"][ats] = "it refused too often"
                log.info("%s refused %d times; left alone until the next round", ats, refused)
            self._write()
            if ats in s["left_alone"]:
                break
        return True

    async def _fitting(self, http: httpx.AsyncClient, ats: str, token: str) -> int:
        """How many of the company's open jobs are in the user's cities and have a title that fits."""
        for pause in (5.0, 15.0, None):
            r = await http.get(_url(ats, token, self._places))
            if r.status_code != 429 and r.status_code < 500:
                break
            if pause is None:
                raise Refused(str(r.status_code))
            asked = r.headers.get("retry-after") or ""
            await self._sleep(min(60.0, float(asked)) if asked.isdigit() else pause)
        if r.status_code in {401, 403}:
            raise Refused(str(r.status_code))
        if r.status_code != 200:
            return 0  # the company is gone from there
        try:
            jobs = _jobs(ats, r)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            log.info("%s:%s not understood: %s", ats, token, exc)
            return 0
        return sum(why_not_by_title(OpenJob(ats, token, "", "", title, "", place, ""), cities=self.cities, years=self.years) is None for title, place in jobs)
