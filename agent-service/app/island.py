"""The floating island: a small window that stays on top and grows when the app needs the user.

It is a window of its own, never part of a job site's page, so a site can't read it or press its
buttons. It shows the product's own local page (``/#island``) and only adds what a page can't do:
stay on top, change size by itself, and do both without taking the keyboard from the window the
user is typing in.

Started by the launcher (``app/launcher.py``) with the address in the environment variable
``AJA_ISLAND_URL``: the address carries this launch's key, so it is kept off the command line,
where other programs on the computer can read it.

Based on the reviewer's version (round 5). Run on Linux with a window manager by the reviewer;
not run on Windows yet.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any

WINDOWS = sys.platform == "win32"
PILL = (232, 44)          # the small size, in CSS pixels
TOP_GAP = 10              # from the top of the screen
MIN_SIZE, MAX_SIZE = (120, 40), (480, 620)
PILL_MAX_HEIGHT = 52      # up to this height the window is a pill; above it, softly rounded corners
OPEN_CORNER = 36

# SetWindowPos flags. SWP_NOACTIVATE is the one that matters: without it, growing the island would
# take the keyboard from the form the user is typing in. pywebview's own resize() does that on Windows.
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
MONITOR_DEFAULTTONEAREST = 2

log = logging.getLogger("aja.island")


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int


def clamp_size(width: float, height: float) -> tuple[int, int]:
    """The page asks for its own size; keep it to what an island can be."""
    return (max(MIN_SIZE[0], min(MAX_SIZE[0], round(width))), max(MIN_SIZE[1], min(MAX_SIZE[1], round(height))))


def placement(now: Rect, area: Rect, width: int, height: int) -> tuple[int, int]:
    """Where the window goes after a size change: around its current top centre (so a dragged island
    stays where the user put it), and wholly inside the monitor's work area."""
    x = max(area.left, min((now.left + now.right - width) // 2, area.right - width))
    y = max(area.top, min(now.top, area.bottom - height))
    return x, y


def corner(height_css: int, scale: float, height_px: int) -> int:
    """A pill when small, softly rounded when open."""
    return height_px if height_css <= PILL_MAX_HEIGHT else round(OPEN_CORNER * scale)


class Bridge:
    """What the page may ask of the window (pywebview's js_api). Names starting with _ are hidden from it."""

    def __init__(self) -> None:
        self._window: Any = None
        self._size = PILL

    def fit(self, width: float, height: float) -> None:
        self._size = clamp_size(width, height)
        self._place()

    def quit(self) -> None:
        if self._window is not None:
            self._window.destroy()

    def _place(self) -> None:
        if self._window is None:
            return
        width, height = self._size
        if WINDOWS:
            _windows_place(self._window.native.Handle.ToInt64(), width, height)
            return
        import webview  # noqa: PLC0415

        self._window.resize(width, height)
        screen = _first_screen(webview)
        if screen is not None:
            self._window.move(screen.x + (screen.width - width) // 2, screen.y + TOP_GAP)


def _first_screen(webview: Any) -> Any:
    try:
        return webview.screens[0]
    except Exception:  # no display information: the window manager places it
        return None


def _windows_place(hwnd: int, width: int, height: int, *, user32: Any = None, gdi32: Any = None) -> None:
    """Resize around the island's top centre, inside the monitor it is on, without activating it.

    ``user32`` and ``gdi32`` are passed in by the tests; on Windows they are the system DLLs.
    """
    from ctypes import wintypes  # noqa: PLC0415

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]

    if user32 is None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)  # type: ignore[attr-defined]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.MonitorFromWindow.argtypes, user32.MonitorFromWindow.restype = [wintypes.HWND, wintypes.DWORD], wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
        gdi32.CreateRoundRectRgn.argtypes, gdi32.CreateRoundRectRgn.restype = [ctypes.c_int] * 6, wintypes.HANDLE

    scale = (user32.GetDpiForWindow(hwnd) or 96) / 96
    w, h = round(width * scale), round(height * scale)
    now, monitor = wintypes.RECT(), MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
    user32.GetWindowRect(hwnd, ctypes.byref(now))
    user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), ctypes.byref(monitor))
    work = monitor.rcWork
    x, y = placement(Rect(now.left, now.top, now.right, now.bottom), Rect(work.left, work.top, work.right, work.bottom),
                     w, h)
    curve = corner(height, scale, h)
    region = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, curve, curve)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
    user32.SetWindowRgn(hwnd, region, True)  # Windows owns the region from here


def main() -> int:
    url = os.environ.get("AJA_ISLAND_URL")
    if not url:
        print("Started without an address; the launcher starts this.")
        return 2
    try:
        import webview  # noqa: PLC0415
    except ImportError:
        print("pywebview isn't installed; the panel stays in the browser page.")
        return 3
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    bridge = Bridge()
    screen = _first_screen(webview)
    x = screen.x + (screen.width - PILL[0]) // 2 if screen else None
    y = screen.y + TOP_GAP if screen else None
    bridge._window = webview.create_window(
        "Auto Job Applier", url, js_api=bridge, width=PILL[0], height=PILL[1], min_size=MIN_SIZE,
        x=x, y=y, frameless=True, easy_drag=False, on_top=True, shadow=False, text_select=True,
        background_color="#28358f")  # focus stays True: the user types answers here
    bridge._window.events.shown += bridge._place
    webview.start()
    return 0


if __name__ == "__main__":
    sys.exit(main())
