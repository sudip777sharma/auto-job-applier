"""Round 5, part 2: the floating island. Its window code (app/island.py) with Windows' calls replaced
by recorders, the launcher's part, the take-control API, and the island page in jsdom
(ui/test/island_check.mjs). No real window was opened here: no display, no WebView2."""

from __future__ import annotations

import ctypes
import shutil
import subprocess
from pathlib import Path

import pytest

from app import island
from app.config import Settings
from app.launcher import island_command, start_island

ROOT = Path(__file__).resolve().parents[2]
JSDOM = ROOT / "agent-service" / "browser-harness" / "node_modules" / "jsdom"
UI = ROOT / "ui"


# --------------------------------------------------------------------------- size and place


@pytest.mark.parametrize("asked, got", [((232, 44), (232, 44)), ((10, 10), (120, 40)), ((900, 2000), (480, 620)),
                                        ((344.4, 470.6), (344, 471))])
def test_the_page_can_only_ask_for_island_sizes(asked, got):
    assert island.clamp_size(*asked) == got


def test_a_resize_keeps_the_top_centre_and_stays_on_the_monitor():
    area = island.Rect(0, 0, 1920, 1040)
    # around the current top centre
    assert island.placement(island.Rect(844, 10, 1076, 54), area, 344, 470) == (788, 10)
    # dragged to the right edge: pushed back inside
    assert island.placement(island.Rect(1800, 10, 2032, 54), area, 344, 470) == (1576, 10)
    # dragged low: pulled up so the open panel fits
    assert island.placement(island.Rect(800, 900, 1032, 944), area, 344, 470) == (744, 570)
    # a second monitor to the left (negative coordinates)
    assert island.placement(island.Rect(-1000, 10, -768, 54), island.Rect(-1920, 0, 0, 1040), 344, 470) == (-1056, 10)


def test_pill_when_small_rounded_when_open():
    assert island.corner(44, 1.5, 66) == 66
    assert island.corner(470, 1.5, 705) == 54


class Recorder:
    """Stands in for user32/gdi32: records every call, answers like Windows would."""

    def __init__(self, dpi=144, window=(844, 10, 1076, 54), work=(0, 0, 1920, 1040)):
        self.calls: list[tuple] = []
        self.dpi, self.window, self.work = dpi, window, work

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, args))
            if name == "GetDpiForWindow":
                return self.dpi
            if name == "GetWindowRect":
                rect = ctypes.cast(args[1], ctypes.POINTER(ctypes.wintypes.RECT)).contents
                rect.left, rect.top, rect.right, rect.bottom = self.window
            if name == "GetMonitorInfoW":
                info = args[1]._obj
                info.rcWork.left, info.rcWork.top, info.rcWork.right, info.rcWork.bottom = self.work
            if name == "CreateRoundRectRgn":
                return 99
            return 1
        return call


def test_windows_resize_never_takes_the_keyboard():
    import ctypes.wintypes  # noqa: F401  (Linux has the types; only the DLLs are Windows')

    lib = Recorder()
    island._windows_place(1234, 344, 470, user32=lib, gdi32=lib)
    (_, args), = [c for c in lib.calls if c[0] == "SetWindowPos"]
    hwnd, after, x, y, w, h, flags = args
    assert hwnd == 1234 and after == island.HWND_TOPMOST
    assert flags & island.SWP_NOACTIVATE, "growing the island would take the keyboard from the form"
    assert (w, h) == (516, 705)                     # 150 % scaling
    assert (x, y) == (702, 10)                      # around the top centre, inside the work area
    assert ("SetWindowRgn", (1234, 99, True)) in lib.calls
    assert ("CreateRoundRectRgn", (0, 0, 517, 706, 54, 54)) in lib.calls


def test_bridge_sizes_through_the_platform(monkeypatch):
    placed = []
    monkeypatch.setattr(island, "WINDOWS", True)
    monkeypatch.setattr(island, "_windows_place", lambda hwnd, w, h: placed.append((hwnd, w, h)))

    class Handle:
        def ToInt64(self):
            return 7

    class Window:
        native = type("N", (), {"Handle": Handle()})()
        destroyed = False

        def destroy(self):
            self.destroyed = True

    b = island.Bridge()
    b._window = Window()
    b.fit(1000, 10)
    assert placed == [(7, 480, 40)]
    b.quit()
    assert b._window.destroyed
    assert {n for n in dir(b) if not n.startswith("_")} == {"fit", "quit"}, "the page may only size or close the window"


def test_island_refuses_to_start_without_its_address(monkeypatch, capsys):
    monkeypatch.delenv("AJA_ISLAND_URL", raising=False)
    assert island.main() == 2


# --------------------------------------------------------------------------- the launcher


class Popen:
    def __init__(self):
        self.args = None

    def __call__(self, cmd, **kw):
        self.args = (cmd, kw)
        return "process"


def settings(tmp_path, **kw):
    return Settings(log_dir=tmp_path / "logs", api_port=8123, **kw)


def test_the_launch_key_goes_through_the_environment_not_the_command_line(tmp_path):
    popen = Popen()
    assert start_island(settings(tmp_path), "SECRET-KEY", popen=popen, find_spec=lambda n: object(), env={"PATH": "x"}) == "process"
    cmd, kw = popen.args
    assert cmd == island_command() and not any("SECRET-KEY" in part for part in cmd)
    assert kw["env"]["AJA_ISLAND_URL"] == "http://127.0.0.1:8123/?k=SECRET-KEY#island"
    assert kw["env"]["PATH"] == "x" and kw["stdin"] == subprocess.DEVNULL
    assert (tmp_path / "logs" / "island.log").exists()


def test_no_island_means_the_browser_page_keeps_the_panel(tmp_path):
    popen = Popen()
    assert start_island(settings(tmp_path), "k", popen=popen, find_spec=lambda n: None) is None
    assert start_island(settings(tmp_path, island=False), "k", popen=popen, find_spec=lambda n: object()) is None

    def broken(*a, **k):
        raise OSError("no such file")

    assert start_island(settings(tmp_path), "k", popen=broken, find_spec=lambda n: object()) is None
    assert popen.args is None


def test_pywebview_is_pinned():
    lock = (ROOT / "agent-service" / "requirements.lock").read_text()
    assert "\npywebview==6.2.1\n" in lock
    assert "pythonnet==" in lock and "sys_platform == 'win32'" in lock.split("pythonnet==", 1)[1].splitlines()[0]


# --------------------------------------------------------------------------- the island page (jsdom)


@pytest.mark.skipif(not shutil.which("node") or not JSDOM.exists() or not (UI / "node_modules" / "esbuild").exists(),
                    reason="needs node, browser-harness/node_modules (npm ci) and ui/node_modules (npm ci)")
def test_the_island_page_in_jsdom():
    out = subprocess.run(["node", str(UI / "test" / "island_check.mjs"), str(JSDOM)], cwd=UI,
                         capture_output=True, text=True, timeout=180)
    lines = [ln for ln in out.stdout.splitlines() if ln.startswith(("ok  ", "FAIL"))]
    assert out.returncode == 0 and lines and all(ln.startswith("ok") for ln in lines), \
        "\n".join(lines) or out.stderr[-2000:]
    assert len(lines) >= 41


# --------------------------------------------------------------------------- take control and resume (API, stand-in browser)

from tests.test_autopilot import NOTICE, env, practice_page, setup_profile, wait_phase  # noqa: E402,F401


def test_a_run_brings_the_agent_browser_to_the_front(env):
    make = env[0]
    with make(practice_page()) as c:
        setup_profile(c, env)
        c.post("/api/auto/start", json={"url": ""})
        wait_phase(c, "ask")
        assert c.mcp.fronted >= 1
        assert ("browser_tabs", {"action": "select", "index": 0}) in c.mcp.calls


def test_the_browser_page_knows_when_the_island_is_up(env):
    make = env[0]
    with make(practice_page()) as c:
        assert c.get("/api/auto/state").json()["island"] is False
        assert c.get("/api/auto/state?island=1").json()["island"] is True
        assert c.get("/api/auto/state").json()["island"] is True


def test_take_control_only_while_waiting(env):
    make = env[0]
    with make(practice_page()) as c:
        r = c.post("/api/auto/control", json={"action": "take"})
        assert r.status_code == 409 and "Nothing is running" in r.json()["detail"]
        assert c.post("/api/auto/control", json={"action": "resume"}).status_code == 409
        assert c.post("/api/auto/control", json={"action": "submit"}).status_code == 422


def test_take_control_then_resume_carries_on_from_what_the_user_did(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.post("/api/auto/start", json={"url": ""})
        s = wait_phase(c, "ask")
        assert [q["label"] for q in s["interrupt"]["questions"]] == [NOTICE]
        assert c.post("/api/auto/control", json={"action": "take"}).status_code == 200
        s = c.get("/api/auto/state").json()
        assert s["control"] is True and s["phase"] == "ask"
        assert c.mcp.calls[-1] == ("browser_press_key", {"key": "Pause"}), "the barrier must not stop the user"
        before = len(c.mcp.calls)
        page.find("e6").value = "45"            # the user types it in the agent's browser
        assert len(c.mcp.calls) == before, "the agent touched the browser while the user had control"
        assert c.post("/api/auto/control", json={"action": "resume"}).status_code == 200
        s = wait_phase(c, "review")
        assert s["control"] is False
        assert page.find("e6").value == "45" and "Thank you for applying" not in page.texts
        notice = next(f for f in s["interrupt"]["filled"] if f["label"] == NOTICE)
        assert notice["value"] == "45" and notice["source"] == "user:this_application"
        assert s["saved"] == [], "what the user typed in the browser is not saved to the profile"


def test_take_control_at_the_review_gives_a_fresh_review(env):
    make = env[0]
    page = practice_page()
    with make(page) as c:
        setup_profile(c, env)
        c.put("/api/profile/facts/notice_period_days", json={"value": 30})
        c.post("/api/auto/start", json={"url": ""})
        s = wait_phase(c, "review")
        old = s["interrupt"]["nonce"]
        assert c.post("/api/auto/control", json={"action": "take"}).status_code == 200
        page.find("e6").value = "90"            # the user changes a value on the form
        assert c.post("/api/auto/control", json={"action": "resume"}).status_code == 200
        s = wait_phase(c, "review")
        assert s["interrupt"]["nonce"] != old, "an approval of the old page must not be reused"
        assert page.find("e6").value == "90", "the agent typed over what the user changed"
        notice = next(f for f in s["interrupt"]["filled"] if f["label"] == NOTICE)
        assert notice["value"] == "90" and notice["source"] == "user:this_application"
        assert "Thank you for applying" not in page.texts
        # The old approval is refused.
        c.post("/api/auto/reply", json={"approve": True})
        s = wait_phase(c, "done")
        assert "Thank you for applying" in page.texts


def test_a_restart_without_a_new_browser_tab_still_opens_the_island(tmp_path):
    from app.launcher import what_opens

    assert what_opens(settings(tmp_path), no_open=True) == (False, True)
    assert what_opens(settings(tmp_path, island=False), no_open=False) == (True, False)
