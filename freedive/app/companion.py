"""FreeDive's companion: FreeDive's own pointer (the logo) next to yours, showing
what FreeDive is doing, in the language of a dive:

    idle       floats, as on the surface, following your pointer
    listening  bubbles rise with your voice
    thinking   it fills with water that rises and falls
    working    it dives to where it acts, leaving bubbles, and splashes on the click
    waiting    amber; its water drains with the countdown before sending or deleting
    error      it drips once; the tag says why in plain words
    done       it comes up with a little jump, a check and a green splash

A tag fastened to its round end (as on FreeDive's logo) holds a dot, the
word and a stop button; a speech bubble hangs under the tag. Drawn with
Pillow into a per-pixel-alpha layered window (soft edges, glow, shadow),
left out of every screen capture, never focused; only the stop button takes
a click.

The pure parts (flight, bubbles, water, splash, spring, words) come first
and are tested; `Companion` draws, on the Tk thread.
"""

from __future__ import annotations

import ctypes
import math
import sys
import time

from i18n import tr

if sys.platform == "win32":
    from ctypes import wintypes

# ---------------------------------------------------------------- FreeDive's tokens (Theme.swift)

PALETTE = {  # name: (light, dark)
    "dive": (0x4AA3DC, 0x5BB0E6),  # the logo's sky blue: the drop
    "dive_hi": (0xA6DBF7, 0xB8E3FA),
    "dive_deep": (0x2271B3, 0x2F82C4),
    "coral": (0xE8756D, 0xF08A82),  # the logo's soft red: the voice, the click
    "sky": (0x7CC4F0, 0x9AD3F5),
    "hold": (0xF2A600, 0xFFBB2E),
    "hold_deep": (0xD48A00, 0xE8A010),
    "cutaway": (0xE3365A, 0xFF5577),
    "landed": (0x1FA971, 0x38C98B),
    "ink": (0x15171C, 0xF3F4F7),
    "ink2": (0x5A606C, 0xA4A9B5),
    "surface": (0xFFFFFF, 0x1D1F26),
}

SIZE = 28  # the drop's box, in points; the tip (hotspot) is at (2, 2)
TIP = 2
BODY = 17.5  # the round end's centre (x = y), and its radius
BODY_R = 8.0
TIP_TO_CENTER = BODY - TIP
REST = (24, 20)  # where it rests from the pointer
PILL_GAP = 22
TRAIL_SAMPLES, TRAIL_STEP = 12, 0.022
MAX_TILT = 40
RIPPLE_S = 0.6
GUIDE_HOLD_S = 6.0

STATES = ("idle", "listening", "thinking", "working", "waiting", "paused", "error", "done")
# The countdown tag before something is sent: "Enviar para Ana · em 3 s".
COUNTDOWN = "{summary} · em {secs} s"
CANCEL_HINT = "Esc ou mouse cancela"

WORDS = {"idle": "", "listening": "Ouvindo", "thinking": "Pensando", "working": "Mergulhando",
         "waiting": "Esperando você", "paused": "Pausado", "error": "Erro", "done": "Pronto"}
LABEL_LIMIT = 40


def rgb(name: str, dark: bool) -> tuple[int, int, int]:
    v = PALETTE[name][1 if dark else 0]
    return (v >> 16) & 255, (v >> 8) & 255, v & 255


def dot_colour(state: str) -> str:
    return {"waiting": "hold", "paused": "hold", "error": "cutaway", "done": "landed",
            "listening": "coral"}.get(state, "dive")


def body_colours(state: str) -> tuple[str, str, str]:
    """The Drop's gradient, top-left to bottom-right."""
    if state in ("waiting", "paused"):
        return "hold", "hold", "hold_deep"
    if state == "error":
        return "cutaway", "cutaway", "cutaway"
    return "dive_hi", "dive", "dive_deep"


def fit(text: str, limit: int = LABEL_LIMIT) -> str:
    """One line within `limit` characters: whole words, then "…" (CompanionNotice.fit)."""
    one = " ".join(str(text).split())
    if len(one) <= limit:
        return one
    out = ""
    for word in one.split(" "):
        nxt = word if not out else out + " " + word
        if len(nxt) > limit - 1:
            break
        out = nxt
    if not out:
        out = one[: limit - 1]
    out = out.rstrip(",;:-")
    return out + "…"


def ease_in_out_cubic(u: float) -> float:
    return 4 * u * u * u if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2


def flight_seconds(distance_pt: float, factor: float = 1.0) -> float:
    """FreeDive's flight time for a distance in points (the Windows client
    waits the same before it clicks)."""
    return min(max(distance_pt / 900, 0.55), 1.2) / factor


class Flight:
    """The Drop's path from S to T: a quadratic Bezier that always arcs up
    the screen (Flight.swift). Points are global pixels; `lift_px` caps the
    arc (110 points at the screen's scale)."""

    def __init__(self, start, end, duration: float, start_time: float, lift_px: float = 110.0):
        self.start, self.end = start, end
        self.duration, self.start_time = max(duration, 0.01), start_time
        sx, sy = start
        tx, ty = end
        dx, dy = tx - sx, ty - sy
        d = max(0.001, math.hypot(dx, dy))
        nx, ny = -dy / d, dx / d
        if ny > 0 or (ny == 0 and nx > 0):  # the normal that points up the screen
            nx, ny = -nx, -ny
        lift = min(d * 0.22, lift_px)
        self.control = ((sx + tx) / 2 + nx * lift, (sy + ty) / 2 + ny * lift)

    def progress(self, t: float) -> float:
        return min(max((t - self.start_time) / self.duration, 0.0), 1.0)

    def finished(self, t: float) -> bool:
        return t >= self.start_time + self.duration

    def point(self, e: float) -> tuple[float, float]:
        a, b, c = (1 - e) ** 2, 2 * (1 - e) * e, e * e
        return (a * self.start[0] + b * self.control[0] + c * self.end[0],
                a * self.start[1] + b * self.control[1] + c * self.end[1])

    def tangent(self, e: float) -> tuple[float, float]:
        (sx, sy), (cx, cy), (tx, ty) = self.start, self.control, self.end
        return 2 * (1 - e) * (cx - sx) + 2 * e * (tx - cx), 2 * (1 - e) * (cy - sy) + 2 * e * (ty - cy)

    def pose(self, t: float) -> tuple[tuple[float, float], float, float]:
        """Tip point, tilt in degrees, scale."""
        u = self.progress(t)
        e = ease_in_out_cubic(u)
        tx, ty = self.tangent(e)
        angle = math.degrees(math.atan2(ty, tx)) + 135  # the tip points up-left (-135 degrees) at rest
        while angle > 180:
            angle -= 360
        while angle < -180:
            angle += 360
        w = math.sin(math.pi * u)
        tilt = max(-MAX_TILT, min(MAX_TILT, angle * w))
        return self.point(e), tilt, 1 + 0.12 * w

    def trail(self, t: float) -> list[tuple[tuple[float, float], float, float]]:
        """Dots behind it: (point, diameter in points, opacity), newest first."""
        if self.finished(t):
            return []
        out = []
        for i in range(1, TRAIL_SAMPLES + 1):
            ti = t - i * TRAIL_STEP
            if ti <= self.start_time:
                break
            k = (i - 1) / (TRAIL_SAMPLES - 1)
            out.append((self.point(ease_in_out_cubic(self.progress(ti))), 7 - 6 * k, 0.45 * (1 - k)))
        return out


def spring(tip, velocity, target, dt: float, k: float = 120.0, ratio: float = 0.72):
    """One step of the follow spring (critically damped-ish)."""
    damp = 2 * math.sqrt(k) * ratio
    ax = k * (target[0] - tip[0]) - damp * velocity[0]
    ay = k * (target[1] - tip[1]) - damp * velocity[1]
    v = (velocity[0] + ax * dt, velocity[1] + ay * dt)
    return (tip[0] + v[0] * dt, tip[1] + v[1] * dt), v


def drop_outline(steps: int = 40, side_steps: int = 10, pinch: float = 1.1) -> list[tuple[float, float]]:
    """FreeDive's drop in its 28-point box, a diver's drop: a sharp tip at
    (2, 2) (the spot it points at), sides that curve in a little as they
    run to the round end (r 8, centre 17.5, 17.5), and the round end the
    long way round. Closed back at the tip."""
    tx = ty = float(TIP)
    c, r = BODY, BODY_R
    d = math.hypot(c - tx, c - ty)
    toward_tip = math.atan2(ty - c, tx - c)
    beta = math.acos(r / d)  # tangent points, either side of the tip's direction
    a1, a2 = toward_tip + beta, toward_tip - beta + 2 * math.pi
    t1 = (c + r * math.cos(a1), c + r * math.sin(a1))
    t2 = (c + r * math.cos(a2), c + r * math.sin(a2))

    def side(p0, p1):
        # A quadratic curve whose control point is pulled toward the axis: a concave side.
        mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
        ux, uy = (c - tx) / d, (c - ty) / d
        t = (mx - tx) * ux + (my - ty) * uy
        fx, fy = tx + ux * t, ty + uy * t
        n = math.hypot(fx - mx, fy - my) or 1.0
        cx_, cy_ = mx + (fx - mx) / n * pinch, my + (fy - my) / n * pinch
        return [((1 - u) ** 2 * p0[0] + 2 * (1 - u) * u * cx_ + u * u * p1[0],
                 (1 - u) ** 2 * p0[1] + 2 * (1 - u) * u * cy_ + u * u * p1[1])
                for u in (i / side_steps for i in range(1, side_steps))]

    pts = [(tx, ty)] + side((tx, ty), t1)
    for i in range(steps + 1):
        a = a1 + (a2 - a1) * i / steps
        pts.append((c + r * math.cos(a), c + r * math.sin(a)))
    pts += list(reversed(side((tx, ty), t2)))
    return pts


# FreeDive's pointer (the logo): a rounded arrowhead whose tip is the spot it
# points at. The same corners as the logo (make_pointer_svg.py), in the
# 28-point box, tip at (TIP, TIP).
POINTER_HEAD = ((-0.5, 0.55), (-0.22, -0.55), (0.03, -0.08), (0.55, 0.12))
POINTER_RADII = (0.16, 0.14, 0.12, 0.14)
POINTER_SCALE = 0.29 * 86.4  # logo units to points
POINTER_DEPTH = (1.35, 1.6)  # the short extruded side, as on the 3D logo


def _pointer_points(corner_steps: int) -> list[tuple[float, float]]:
    pts = [(x * POINTER_SCALE, -y * POINTER_SCALE) for x, y in POINTER_HEAD]
    rs = [r * 54 * 1.75 * 0.29 for r in POINTER_RADII]
    out = []
    n = len(pts)
    for i, p in enumerate(pts):
        a, b = pts[i - 1], pts[(i + 1) % n]

        def toward(q, r):
            vx, vy = q[0] - p[0], q[1] - p[1]
            d = math.hypot(vx, vy)
            return p[0] + vx / d * r, p[1] + vy / d * r

        p1, p2 = toward(a, rs[i]), toward(b, rs[i])
        for j in range(corner_steps + 1):
            u = j / corner_steps
            out.append(((1 - u) ** 2 * p1[0] + 2 * (1 - u) * u * p[0] + u * u * p2[0],
                        (1 - u) ** 2 * p1[1] + 2 * (1 - u) * u * p[1] + u * u * p2[1]))
    m = min(out, key=lambda q: q[0] + q[1])  # the tip: the point furthest up-left
    return [(x - m[0] + TIP, y - m[1] + TIP) for x, y in out]


def pointer_outline(corner_steps: int = 8) -> list[tuple[float, float]]:
    """FreeDive's pointer in its 28-point box: tip at (2, 2), rounded corners."""
    return _pointer_points(corner_steps)


def _pointer_centre() -> tuple[float, float]:
    q = _pointer_points(8)
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(q, q[1:] + q[:1]):
        c = x0 * y1 - x1 * y0
        a, cx, cy = a + c, cx + (x0 + x1) * c, cy + (y0 + y1) * c
    return cx / (3 * a), cy / (3 * a)


PCX, PCY = _pointer_centre()  # the pointer's middle: it turns about it, the tag hangs off it
_P = _pointer_points(8)
P_TOP, P_BOTTOM = min(y for _, y in _P), max(y for _, y in _P)
P_RIGHT = max(x for x, _ in _P) - PCX
P_BELOW = P_BOTTOM - PCY
del _P


# ---------------------------------------------------------------- the dive: water, bubbles, a splash

def bob(t: float) -> float:
    """Points up or down: resting, it floats as on the surface."""
    return 1.6 * math.sin(2 * math.pi * t / 3.2)


def water_level(state: str, t: float, left_fraction: float | None = None) -> float | None:
    """How full of water the drop is, 0..1, or None when it shows none.
    Thinking: the water rises and falls. Waiting: it drains with the countdown."""
    if state == "waiting" and left_fraction is not None:
        return max(0.0, min(1.0, left_fraction))
    if state == "thinking":
        return 0.55 + 0.25 * math.sin(2 * math.pi * t / 1.6)
    return None


def bubble_field(t: float, level: float, n: int = 7) -> list[tuple[float, float, float, float]]:
    """Bubbles rising with the voice: (dx, dy, radius, alpha) in points from
    where they start; louder means bigger and more of them."""
    out = []
    for i in range(n):
        seed = (i * 0.618) % 1
        ph = (t * (0.7 + 0.4 * seed) + i / n) % 1.0
        x = 2.6 * math.sin(2 * math.pi * (ph * 1.4 + seed)) + (seed - 0.5) * 8
        y = -ph * 30
        r = 1.4 + 2.6 * seed * (0.45 + level)
        a = (1 - ph) * min(1.0, 0.25 + level * 1.5) * (1.0 if seed < 0.25 + level else 0.35)
        out.append((x, y, r, a))
    return out


def splash_drop(q: float, dx: float, height: float) -> tuple[float, float]:
    """A droplet thrown up by the click, q = 0..1 of the splash: points from
    the spot (it rises, then falls back)."""
    return dx * (4 + 11 * q), -(height * 16 * q - 18 * q * q)


# ---------------------------------------------------------------- Win32: a per-pixel-alpha window

WIN = sys.platform == "win32"

if WIN:

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    shcore = ctypes.WinDLL("shcore")


    class _BLEND(ctypes.Structure):
        _fields_ = [("op", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("alpha", ctypes.c_ubyte), ("fmt", ctypes.c_ubyte)]


    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


    class _SIZE(ctypes.Structure):
        _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           ctypes.POINTER(_SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           wintypes.DWORD, ctypes.POINTER(_BLEND), wintypes.DWORD]
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    wintypes.UINT]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HANDLE
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(_BIH), wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                       wintypes.HANDLE, wintypes.DWORD]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    shcore.GetDpiForMonitor.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(wintypes.UINT),
                                        ctypes.POINTER(wintypes.UINT)]

    GWL_EXSTYLE = -20
    WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x80, 0x08000000
    WDA_EXCLUDEFROMCAPTURE = 0x11
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x2, 0x1, 0x10


    def pointer() -> tuple[int, int]:
        p = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y


    def scale_at(x: float, y: float) -> float:
        """Pixels per point on the monitor at x, y (1.25 at 125 %)."""
        mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)
        dx, dy = wintypes.UINT(96), wintypes.UINT(96)
        try:
            shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy))
        except OSError:
            pass
        return max(1.0, dx.value / 96)
else:  # Linux: x11layer.py puts the same pictures on the screen
    from x11layer import pointer, scale_at  # noqa: F401


# ---------------------------------------------------------------- the companion

SS = 2  # drawn at twice the size, then reduced: smooth edges


class Companion:
    """Drawn on the Tk thread. `Overlay` queues the calls; `frame()` runs
    from Tk's `after` while it is on screen."""

    def __init__(self, root, dark: bool = False, on_stop=None):
        import os

        import numpy  # noqa: F401 - checked here: the frame needs it
        from PIL import ImageFont  # noqa: F401

        import tkinter as tk

        self.root, self.dark, self.on_stop = root, dark, on_stop
        self.last_error = ""
        self.clickable = False
        self.layer = None
        if WIN:
            win = self.win = tk.Toplevel(root)
            win.overrideredirect(True)
            win.geometry("1x1+-32000+-32000")
            win.update_idletasks()
            self.hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
            user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
                                  | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
            if not (os.environ.get("FREEDIVE_DEV") == "1" and os.environ.get("FREEDIVE_BUBBLE_CAPTURE") == "1"):
                user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)
            win.bind("<Button-1>", self._click)
        else:
            import x11layer

            self.win = self.hwnd = None
            self.layer = x11layer.Layer("FreeDive companion")
        self.fonts: dict = {}
        self._pieces: dict = {}
        now = time.monotonic()
        px, py = pointer()
        s = scale_at(px, py)
        self.tip = (px + REST[0] * s, py + REST[1] * s)
        self.velocity = (0.0, 0.0)
        self.state, self.label = "idle", ""
        self.changed_at = now
        self.error_at: float | None = None
        self.reset_at: float | None = None
        self.burst_at: float | None = None
        self.flight: Flight | None = None
        self.flight_ripples = True
        self.hold_until: float | None = None
        self.ripple: tuple[tuple[float, float], float] | None = None
        self.bubble: dict | None = None  # text, style (say or transcript), start
        self.confirm: dict | None = None  # summary, total, start
        self.mic_raw = self.mic = 0.0
        self.engaged = False  # the bar is open, or it listens, or a request runs
        self.quiet = False  # the bar shows the words: no speech bubble
        self.enabled = True
        self.shown = False
        self.ticking = False
        self.last = now
        self.stop_rect: tuple[float, float, float, float] | None = None
        self.origin = (0, 0)

    # ---- commands (Tk thread)
    def set_state(self, state: str, text: str | None = None) -> None:
        now = time.monotonic()
        if state not in STATES:
            state = "idle"
        if state != self.state:
            self.changed_at = now
        self.state = state
        self.label = fit(text) if text is not None else tr(WORDS[state])
        self.error_at = now if state == "error" else None
        if state == "done":
            self.burst_at = now
        self.reset_at = now + 4 if state in ("error", "done") else None
        if state != "waiting":
            self.confirm = None
        self.wake()

    def say(self, text: str) -> None:
        text = " ".join(str(text).split())
        if text:
            self.bubble = {"text": text[:400], "style": "say", "start": time.monotonic()}
            self.wake()

    def transcript(self, text: str) -> None:
        text = " ".join(str(text).split())
        if text:
            self.bubble = {"text": text[:200], "style": "transcript", "start": time.monotonic()}
            self.wake()

    def clear_bubble(self) -> None:
        self.bubble = None

    def mic_level(self, level: float) -> None:
        self.mic_raw = max(0.0, min(1.0, level))

    def fly(self, x: float, y: float, press: bool, ms: int, sent: float | None = None) -> None:
        """To a spot the agent acts on; lands when the client clicks."""
        start = sent if sent is not None else time.monotonic()
        s = scale_at(x, y)
        self.flight = Flight(self.tip, (float(x), float(y)), max(ms, 1) / 1000, start, 110 * s)
        self.flight_ripples = press
        self.hold_until = None
        if self.state not in ("working", "waiting"):
            self.set_state("working", self.label if self.state == "working" else None)
        self.wake()

    def point(self, x: float, y: float, label: str = "") -> None:
        """Guide: fly there and stay a while; the label goes in the bubble."""
        now = time.monotonic()
        s = scale_at(x, y)
        d = math.hypot(x - self.tip[0], y - self.tip[1]) / s
        self.flight = Flight(self.tip, (float(x), float(y)), flight_seconds(d), now, 110 * s)
        self.flight_ripples = False
        self.hold_until = now + self.flight.duration + GUIDE_HOLD_S
        if label:
            self.say(label)
        self.wake()

    def ask(self, summary: str, seconds: float) -> None:
        self.set_state("waiting", tr("Esperando você"))
        self.confirm = {"summary": fit(summary, 48), "total": max(1.0, seconds), "start": time.monotonic()}
        self.wake()

    def end_ask(self) -> None:
        self.confirm = None
        if self.state == "waiting":
            self.set_state("working")

    def set_engaged(self, on: bool) -> None:
        if on != self.engaged:
            self.engaged = on
            self.wake()

    def set_quiet(self, on: bool) -> None:
        self.quiet = on

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        self.wake()

    # ---- frames
    def visible(self, now: float) -> bool:
        """On screen while FreeDive is in use (the bar open, listening, a request),
        and a moment more to finish a check or an error; gone when the bar is
        closed. Settings turns it off altogether."""
        if not self.enabled:
            return False
        recent = any(t is not None and now - t < 1.2 for t in (self.burst_at, self.error_at))
        return self.engaged or recent

    def wake(self) -> None:
        if not self.ticking:
            self.ticking = True
            self.root.after(0, self.frame)

    def frame(self) -> None:
        now = time.monotonic()
        try:
            self._advance(now)
            show = self.visible(now)
            if show:
                self._render(now)
            elif self.shown:
                if WIN:
                    user32.ShowWindow(self.hwnd, 0)
                else:
                    self.layer.hide()
                self.shown = False
        except Exception:  # noqa: BLE001 - a frame must never take Tk down
            import traceback

            self.last_error = traceback.format_exc()
            show = False
        moving = self.flight is not None or math.hypot(*self.velocity) > 2 or self.ripple or self.burst_at
        busy_ui = self.state in ("listening", "thinking", "waiting") or self.bubble is not None
        if show:
            # Smooth while it moves or shows something; resting, a slow float is enough.
            self.root.after(16 if (moving or busy_ui) else 50, self.frame)
        else:
            self.ticking = False

    def _advance(self, t: float) -> None:
        dt = min(0.05, max(0.001, t - self.last))
        self.last = t
        tau = 0.04 if self.mic_raw > self.mic else 0.18  # 40 ms attack, 180 ms release
        self.mic += (self.mic_raw - self.mic) * (1 - math.exp(-dt / tau))
        f = self.flight
        if f is not None:
            if f.finished(t):
                self.tip = f.end
                self.flight = None
                self.velocity = (0.0, 0.0)
                if self.flight_ripples:
                    self.ripple = (f.end, t)
            else:
                self.tip = f.pose(t)[0]
        else:
            holding = self.hold_until is not None and t < self.hold_until
            if not holding and self.state not in ("working", "waiting"):
                px, py = pointer()
                s = scale_at(px, py)
                self.tip, self.velocity = spring(self.tip, self.velocity, (px + REST[0] * s, py + REST[1] * s), dt)
        if self.hold_until is not None and t >= self.hold_until:
            self.hold_until = None
        if self.reset_at is not None and t > self.reset_at:
            self.reset_at = None
            self.set_state("idle", "")
        if self.bubble and self.bubble["style"] == "say":
            if self._bubble_opacity(t) <= 0:
                self.bubble = None
        if self.ripple and t - self.ripple[1] > RIPPLE_S:
            self.ripple = None
        if self.burst_at and t - self.burst_at > 0.7:
            self.burst_at = None
        if self.confirm and t - self.confirm["start"] > self.confirm["total"] + 0.5:
            self.confirm = None

    def _bubble_opacity(self, t: float) -> float:
        b = self.bubble
        if not b or b["style"] != "say":
            return 1.0
        typed = min(0.9, 0.022 * len(b["text"]))
        fade_at = b["start"] + typed + 3 + 0.04 * len(b["text"].split())
        return 1.0 if t < fade_at else max(0.0, 1 - (t - fade_at) / 0.4)

    # ---- drawing
    def _font(self, size_px: float, weight: str = "semibold"):
        from PIL import ImageFont

        key = (round(size_px), weight)
        if key not in self.fonts:
            name = {"semibold": "seguisb.ttf", "bold": "segoeuib.ttf", "regular": "segoeui.ttf",
                    "medium": "seguisb.ttf", "mono": "consolab.ttf"}[weight]
            if not WIN:
                import x11layer

                name = x11layer.font_file(weight) or name
            try:
                self.fonts[key] = ImageFont.truetype(name, key[0])
            except OSError:
                try:
                    self.fonts[key] = ImageFont.load_default(key[0])
                except TypeError:  # Pillow before 10.1: a fixed size
                    self.fonts[key] = ImageFont.load_default()
        return self.fonts[key]

    def _c(self, name: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
        r, g, b = rgb(name, self.dark)
        return r, g, b, int(255 * max(0.0, min(1.0, alpha)))

    def _render(self, t: float) -> None:
        import numpy as np
        from PIL import Image, ImageDraw, ImageFilter

        s = scale_at(*self.tip)
        k = s * SS  # image pixels per point
        state = self.state
        flying = self.flight is not None
        tilt, fscale = 0.0, 1.0
        if flying:
            _, tilt, fscale = self.flight.pose(t)
        float_y = 0.0 if flying else bob(t)  # it floats, as on the surface
        pop = 0.0
        if self.burst_at is not None and t - self.burst_at < 0.45:  # done: it comes up with a little jump
            pop = math.sin(math.pi * (t - self.burst_at) / 0.45)
        tip = (self.tip[0], self.tip[1] + (float_y - 3 * pop) * s)
        center = (tip[0] + (PCX - TIP) * s, tip[1] + (PCY - TIP) * s)
        left_fraction = None
        if self.confirm:
            c = self.confirm
            left_fraction = max(0.0, c["total"] - (t - c["start"])) / c["total"]
        level = water_level(state, t, left_fraction)

        # What goes in this frame, and the box around it all (global pixels).
        boxes = [(center[0] - 40 * s, center[1] - 52 * s, center[0] + 40 * s, center[1] + 40 * s)]
        trail = self.flight.trail(t) if flying else []
        for (px, py), _, _ in trail:
            boxes.append((px - 8 * s, py - 14 * s, px + 8 * s, py + 8 * s))
        if self.ripple:
            (rx, ry), _ = self.ripple
            boxes.append((rx - 34 * s, ry - 24 * s, rx + 34 * s, ry + 16 * s))
        tag = self._tag_layout(s, center) if (self.confirm or self.label) else None
        if tag:
            boxes.append(tag["box"])
        bubble = None
        if self.bubble and not self.quiet:
            bubble = self._bubble_layout(s, center, t, tag)
            if bubble:
                boxes.append(bubble["box"])
        x0 = int(min(b[0] for b in boxes)) - 2
        y0 = int(min(b[1] for b in boxes)) - 2
        x1 = int(max(b[2] for b in boxes)) + 2
        y1 = int(max(b[3] for b in boxes)) + 2
        img = Image.new("RGBA", ((x1 - x0) * SS, (y1 - y0) * SS), (0, 0, 0, 0))

        def L(p):  # global pixel -> image pixel
            return (p[0] - x0) * SS, (p[1] - y0) * SS

        d = ImageDraw.Draw(img)
        line = max(1, int(1.2 * k))
        # A trail of bubbles behind a dive, drifting up as they fade.
        for i, ((px, py), dia, a) in enumerate(trail):
            cx, cy = L((px, py - i * 0.9 * s))
            r = (0.8 + dia * 0.32) * k
            d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=self._c("sky", 0.25 * a),
                      outline=self._c("dive", min(1.0, a * 1.8)), width=line)
        # The splash where it clicked: two flat rings and a few droplets.
        if self.ripple:
            p, r0 = self.ripple
            cx, cy = L(p)
            for lag in (0.0, 0.22):
                q = (t - r0) / RIPPLE_S - lag
                if 0 <= q < 1:
                    rx_, ry_ = (5 + 20 * q) * k, (5 + 20 * q) * 0.34 * k
                    d.ellipse((cx - rx_, cy - ry_, cx + rx_, cy + ry_), outline=self._c("coral", 0.75 * (1 - q)),
                              width=max(1, int(1.8 * k * (1 - q) + 1)))
            q = (t - r0) / RIPPLE_S
            if q < 1:
                for dx, h in ((-1, 1.0), (-0.45, 1.35), (0.45, 1.3), (1, 0.95)):
                    ex, ey = splash_drop(q, dx, h)
                    r = 1.3 * k * (1 - 0.5 * q)
                    d.ellipse((cx + ex * k - r, cy + ey * k - r, cx + ex * k + r, cy + ey * k + r),
                              fill=self._c("sky", 1 - q))
        ccx, ccy = (round(v) for v in L(center))
        # Listening: bubbles rise from its round end with your voice.
        if state == "listening":
            ox_, oy_ = L((center[0] + 4 * s, center[1] - 9 * s))
            for bx, by, br, ba in bubble_field(t, self.mic):
                cx, cy = ox_ + bx * k, oy_ + by * k
                r = br * k
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=self._c("coral", 0.22 * ba),
                          outline=self._c("coral", ba), width=max(1, int(1.5 * k)))
                hl = r * 0.35  # a glint: it reads as a bubble
                d.ellipse((cx - r * 0.5 - hl, cy - r * 0.5 - hl, cx - r * 0.5 + hl, cy - r * 0.5 + hl),
                          fill=(255, 255, 255, int(220 * ba)))
        # Done: a splash of the landed colour under it.
        if self.burst_at is not None and t - self.burst_at < 0.7:
            q = (t - self.burst_at) / 0.7
            bx_, by_ = ccx, ccy + (P_BELOW + 3) * k
            rx_, ry_ = (6 + 16 * q) * k, (6 + 16 * q) * 0.32 * k
            d.ellipse((bx_ - rx_, by_ - ry_, bx_ + rx_, by_ + ry_), outline=self._c("landed", 0.7 * (1 - q)),
                      width=max(1, int(2 * k * (1 - q) + 1)))
        # Error: it drips once.
        if self.error_at is not None and t - self.error_at < 0.7:
            e = (t - self.error_at) / 0.7
            dx_, dy_ = ccx - 2 * k, ccy + (P_BELOW + 1 + 16 * e * e) * k
            r = 1.8 * k
            d.ellipse((dx_ - r, dy_ - r * 1.3, dx_ + r, dy_ + r), fill=self._c("cutaway", 1 - e))

        # The pointer: tilted and scaled in a dive, about its middle.
        sc = fscale * (1 + 0.12 * pop)
        a = math.radians(tilt)
        ca, sa = math.cos(a), math.sin(a)

        def place(pt):
            x, y = (pt[0] - PCX) * sc, (pt[1] - PCY) * sc
            return ccx + (x * ca - y * sa) * k, ccy + (x * sa + y * ca) * k

        outline = [place(p) for p in pointer_outline()]
        half_box = int(34 * k)
        ox, oy = int(ccx) - half_box, int(ccy) - half_box
        size = (2 * half_box, 2 * half_box)
        local = [(x - ox, y - oy) for x, y in outline]
        key = None if (level is not None or tilt) else (state, self.dark, round(k, 2), round(sc, 4))
        piece = self._pieces.get(key) if key else None
        if piece is None:
            mask = Image.new("L", size, 0)
            ImageDraw.Draw(mask).polygon(local, fill=255)
            piece = Image.new("RGBA", size, (0, 0, 0, 0))
            glow_c = {"waiting": "hold", "paused": "hold", "error": "cutaway"}.get(state, "dive_deep")
            glow_a = 0.5 if state == "working" else 0.38
            blurred = mask.filter(ImageFilter.GaussianBlur(7 * k / 2))
            glow = Image.new("RGBA", size, self._c(glow_c)[:3] + (0,))
            glow.putalpha(blurred.point(lambda v: int(v * glow_a)))
            piece.alpha_composite(glow, (0, int(4 * k)))
            # Its short extruded side, as on the 3D logo: the shape again, a little down-right, deeper.
            side = Image.new("RGBA", size, (0, 0, 0, 0))
            sd = ImageDraw.Draw(side)
            side_c = self._c({"waiting": "hold_deep", "paused": "hold_deep", "error": "cutaway"}.get(state, "dive_deep"))
            for i in range(6, 0, -1):
                ddx, ddy = POINTER_DEPTH[0] * i / 6, POINTER_DEPTH[1] * i / 6
                rx_, ry_ = (ddx * ca - ddy * sa) * k * sc, (ddx * sa + ddy * ca) * k * sc
                sd.polygon([(x + rx_, y + ry_) for x, y in local], fill=side_c)
            piece.alpha_composite(side)
            c1, c2, c3 = (np.array(self._c(n)[:3], dtype=np.float32) for n in body_colours(state))
            ys, xs = np.mgrid[0:size[1], 0:size[0]].astype(np.float32)
            half = 15 * k * sc
            u = np.clip(((xs - (half_box - half)) + (ys - (half_box - half))) / (4 * half), 0, 1)[..., None]
            if level is not None:  # an empty glass above the water line: lighter
                c1, c2 = c1 + (255 - c1) * 0.55, c2 + (255 - c2) * 0.55
            grad = np.where(u < 0.5, c1 + (c2 - c1) * (u / 0.5), c2 + (c3 - c2) * ((u - 0.5) / 0.5))
            body = Image.fromarray(np.dstack([grad, np.full(u.shape, 255, np.float32)]).astype(np.uint8), "RGBA")
            piece.paste(body, (0, 0), mask)
            if level is not None:
                # The water inside: its level, and a moving wave on top.
                top_pt, bottom_pt = P_TOP + 1.5, P_BOTTOM
                surface = bottom_pt - (bottom_pt - top_pt) * level
                wy = half_box + (surface - PCY) * k * sc
                wave = wy + np.sin(xs / (3.2 * k) + t * 5) * 0.9 * k
                water = (ys >= wave).astype(np.float32) * (np.asarray(mask, dtype=np.float32) / 255)
                w1, w2 = (np.array(self._c(n)[:3], dtype=np.float32) for n in
                          (("hold", "hold_deep") if state in ("waiting", "paused") else ("dive", "dive_deep")))
                v = np.clip((ys - wy) / (12 * k), 0, 1)[..., None]
                wc = w1 + (w2 - w1) * v
                layer = Image.fromarray(np.dstack([wc, water * 255]).astype(np.uint8), "RGBA")
                piece.alpha_composite(layer)
            # Shine along the edge by the tip, and a white edge.
            ang = math.atan2(13.0, 3.2)  # the left edge's direction, tip to bottom corner
            cs_, sn_ = math.cos(ang), math.sin(ang)
            shine = []
            for i in range(24):
                q = i * 2 * math.pi / 24
                ex, ey = 3.6 * math.cos(q), 1.1 * math.sin(q)
                px_, py_ = place((TIP + 4.6 + ex * cs_ - ey * sn_, TIP + 5.6 + ex * sn_ + ey * cs_))
                shine.append((px_ - ox, py_ - oy))
            layer = Image.new("RGBA", size, (0, 0, 0, 0))
            ImageDraw.Draw(layer).polygon(shine, fill=(255, 255, 255, 105))
            piece.alpha_composite(layer)
            ImageDraw.Draw(piece).line(local + [local[0]], fill=(255, 255, 255, 245), width=max(1, int(1.5 * k)),
                                       joint="curve")
            if key:
                if len(self._pieces) > 96:
                    self._pieces.clear()
                self._pieces[key] = piece
        img.alpha_composite(piece, (ox, oy))  # inside: the frame's box leaves 40 points round the centre
        d = ImageDraw.Draw(img)
        gx, gy = place((PCX, PCY + 0.5))
        if state == "error":
            d.text((gx, gy), "!", font=self._font(9.5 * k, "bold"), fill="white", anchor="mm")
        elif state == "done":
            d.line([(gx - 3 * k, gy + 0.2 * k), (gx - 0.9 * k, gy + 2.3 * k), (gx + 3.2 * k, gy - 2.4 * k)],
                   fill="white", width=max(1, int(1.8 * k)), joint="curve")
        if tag:
            self._draw_tag(img, tag, L, s, t)
        if bubble:
            self._draw_bubble(img, bubble, L, s, t)
        self._blit(img.reduce(SS), x0, y0)
        self.origin = (x0, y0)

    # ---- the tag beside the drop
    def _work_area(self, x: float, y: float) -> tuple[int, int, int, int]:
        if not WIN:
            import x11layer

            return x11layer.work_area(x, y)
        mon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        mi = MI(cbSize=ctypes.sizeof(MI))
        ctypes.windll.user32.GetMonitorInfoW(mon, ctypes.byref(mi))
        w = mi.rcWork
        return w.left, w.top, w.right, w.bottom

    def _tag_layout(self, s: float, center) -> dict | None:
        """A tag fastened to the drop's round end, as on FreeDive's logo:
        a dot, the word, a stop button. Flipped left near the screen's edge."""
        f = self._font(11.5 * s * SS)
        if self.confirm:
            c = self.confirm
            secs = math.ceil(max(0.0, c["total"] - (time.monotonic() - c["start"])))
            text = tr(COUNTDOWN, summary=c["summary"], secs=secs)
            hint = tr(CANCEL_HINT)
            fh = self._font(10.5 * s * SS, "regular")
            width = (10 + 6 + 7) * s + f.getlength(text) / SS + 8 * s + fh.getlength(hint) / SS + 12 * s
        elif self.label:
            text, hint = self.label, ""
            width = (10 + 6 + 7) * s + f.getlength(text) / SS + (7 + 16 + 4) * s
        else:
            return None
        height = 24 * s
        gap = (P_RIGHT + 4) * s
        flip = center[0] + gap + width > self._work_area(*center)[2]
        x = center[0] - gap - width if flip else center[0] + gap
        y = center[1] - height / 2
        return {"box": (x - 12 * s, y - 6 * s, x + width + 12 * s, y + height + 16 * s), "x": x, "y": y,
                "w": width, "h": height, "text": text, "hint": hint, "flip": flip}

    def _surface(self, img, shape_box, L, radius_px: float, s: float, tail: str | None = None,
                 tail_at: float | None = None) -> None:
        """A floating surface: fill, hairline, a soft shadow, and a notch
        pointing at the drop (left, right or up)."""
        from PIL import Image, ImageDraw, ImageFilter

        x0, y0 = L((shape_box[0], shape_box[1]))
        x1, y1 = L((shape_box[2], shape_box[3]))
        r = radius_px * SS
        sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).rounded_rectangle((x0, y0 + 5 * s * SS, x1, y1 + 5 * s * SS), radius=r,
                                             fill=(11, 58, 99, int(255 * 0.16)))
        img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(8 * s * SS / 2)))
        d = ImageDraw.Draw(img)
        fill = self._c("surface", 0.97)
        line = (255, 255, 255, 26) if self.dark else (34, 113, 179, 40)
        n = 6 * s * SS
        if tail in ("left", "right"):
            cy = (y0 + y1) / 2
            tx = x0 - n if tail == "left" else x1 + n
            ex = x0 + 2 if tail == "left" else x1 - 2
            d.polygon([(ex, cy - n * 0.8), (tx, cy), (ex, cy + n * 0.8)], fill=fill, outline=line)
        elif tail == "up":
            cx = tail_at if tail_at is not None else x0 + 18 * s * SS
            d.polygon([(cx - n * 0.8, y0 + 2), (cx, y0 - n), (cx + n * 0.8, y0 + 2)], fill=fill, outline=line)
        d.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=fill, outline=line, width=max(1, int(s)))

    def _draw_tag(self, img, p: dict, L, s: float, t: float) -> None:
        from PIL import ImageDraw

        x, y, w, h = p["x"], p["y"], p["w"], p["h"]
        self._surface(img, (x, y, x + w, y + h), L, h / 2, s, tail="right" if p["flip"] else "left")
        d = ImageDraw.Draw(img)
        cy = L((0, y + h / 2))[1]
        f = self._font(11.5 * s * SS)
        dot_x = L((x + 13 * s, 0))[0]
        a = 0.55 + 0.45 * math.cos(2 * math.pi * t / 1.2) if self.state == "listening" else 1.0
        r = 2.8 * s * SS
        d.ellipse((dot_x - r, cy - r, dot_x + r, cy + r), fill=self._c(dot_colour(self.state), a))
        tx = L((x + 23 * s, 0))[0]
        d.text((tx, cy), p["text"], font=f, fill=self._c("ink"), anchor="lm")
        if p["hint"]:
            hx = tx + f.getlength(p["text"]) + 8 * s * SS
            d.text((hx, cy), p["hint"], font=self._font(10.5 * s * SS, "regular"), fill=self._c("ink2"), anchor="lm")
            self.stop_rect = None
            return
        if self.state == "thinking":  # the word ripples like the water
            from PIL import Image, ImageChops

            width = f.getlength(p["text"])
            sx = tx + width * ((t % 1.6) / 1.6)
            band = Image.new("RGBA", img.size, self._c("dive")[:3] + (0,))
            words = Image.new("L", img.size, 0)
            ImageDraw.Draw(words).text((tx, cy), p["text"], font=f, fill=255, anchor="lm")
            m = Image.new("L", img.size, 0)
            ImageDraw.Draw(m).rectangle((sx - width * 0.2, 0, sx + width * 0.2, img.size[1]), fill=255)
            band.putalpha(ImageChops.multiply(words, m))
            img.alpha_composite(band)
            d = ImageDraw.Draw(img)
        bx = x + w - (4 + 8) * s
        bcx, _ = L((bx, 0))
        r = 8 * s * SS
        d.ellipse((bcx - r, cy - r, bcx + r, cy + r), fill=self._c("dive", 0.14))
        q = 3.2 * s * SS
        d.rounded_rectangle((bcx - q, cy - q, bcx + q, cy + q), radius=1.4 * s * SS, fill=self._c("dive_deep"))
        gy = y + h / 2
        self.stop_rect = (bx - 8 * s, gy - 8 * s, bx + 8 * s, gy + 8 * s)

    # ---- the speech bubble
    def _wrap(self, text: str, f, width_px: float) -> list[str]:
        lines, line = [], ""
        for word in text.split(" "):
            nxt = word if not line else line + " " + word
            if f.getlength(nxt) <= width_px or not line:
                line = nxt
            else:
                lines.append(line)
                line = word
            if len(lines) == 4:
                break
        if line and len(lines) < 4:
            lines.append(line)
        if len(lines) == 4 and " ".join(lines) != text:
            lines[-1] = lines[-1].rstrip(".,;:") + "…"
        return lines

    def _bubble_layout(self, s: float, center, t: float, tag: dict | None) -> dict | None:
        """Under the tag when there is one, its notch up to it; else beside the drop."""
        b = self.bubble
        if not b:
            return None
        text = b["text"]
        if b["style"] == "say":
            per = min(0.022, 0.9 / max(1, len(text)))
            text = text[: max(0, int((t - b["start"]) / per))]
        f = self._font(13 * s * SS, "medium")
        lines = self._wrap(b["text"], f, 216 * s * SS)
        shown, left = [], len(text)
        for ln in lines:
            shown.append(ln[:left])
            left = max(0, left - len(ln) - 1)
        line_h = 18 * s
        width = max(f.getlength(ln) for ln in lines) / SS + 24 * s
        height = line_h * len(lines) + 16 * s
        op = self._bubble_opacity(t)
        lift = 4 * s * (1 - op)
        if tag:
            x = tag["x"] + tag["w"] - width if tag["flip"] else tag["x"]
            y = tag["y"] + tag["h"] + 10 * s - lift
            tail, tail_x = "up", (tag["x"] + tag["w"] - 18 * s) if tag["flip"] else (tag["x"] + 18 * s)
        else:
            gap = (P_RIGHT + 4) * s
            flip = center[0] + gap + width > self._work_area(*center)[2]
            x = center[0] - gap - width if flip else center[0] + gap
            y = center[1] - height / 2 - lift
            tail, tail_x = ("right" if flip else "left"), None
        return {"box": (x - 14 * s, y - 10 * s, x + width + 14 * s, y + height + 16 * s), "x": x, "y": y, "w": width,
                "h": height, "lines": shown, "font": f, "tail": tail, "tail_x": tail_x, "opacity": op,
                "line_h": line_h}

    def _draw_bubble(self, img, b: dict, L, s: float, t: float) -> None:
        from PIL import Image, ImageDraw

        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        x, y, w, h = b["x"], b["y"], b["w"], b["h"]
        tail_at = L((b["tail_x"], 0))[0] if b["tail_x"] is not None else None
        self._surface(layer, (x, y, x + w, y + h), L, min(13 * s, h / 2), s, tail=b["tail"], tail_at=tail_at)
        d = ImageDraw.Draw(layer)
        transcript = self.bubble["style"] == "transcript"
        colour = self._c("ink2" if transcript else "ink")
        tx, ty = L((x + 12 * s, y + 8 * s))
        for i, ln in enumerate(b["lines"]):
            d.text((tx, ty + i * b["line_h"] * SS), ln, font=b["font"], fill=colour)
        if transcript and (t % 1) < 0.5:  # a blinking caret: it is still listening
            last = b["lines"][-1] if b["lines"] else ""
            cx = tx + b["font"].getlength(last) + 2 * s * SS
            cy = ty + (len(b["lines"]) - 1) * b["line_h"] * SS
            d.rectangle((cx, cy + 2 * s * SS, cx + 1.5 * s * SS, cy + 17 * s * SS), fill=self._c("coral"))
        if b["opacity"] < 1:
            layer.putalpha(layer.getchannel("A").point(lambda v: int(v * b["opacity"])))
        img.alpha_composite(layer)

    # ---- on screen
    def _blit(self, img, x: int, y: int) -> None:
        if not WIN:
            self.layer.show(img, x, y)
            self.shown = True
            self._route_clicks()
            return
        import numpy as np

        w, h = img.size
        a = np.asarray(img, dtype=np.uint16)
        alpha = a[..., 3:4]
        pre = (a[..., :3] * alpha // 255).astype(np.uint8)
        bgra = np.dstack([pre[..., 2], pre[..., 1], pre[..., 0], alpha[..., 0].astype(np.uint8)])
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bih = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(screen, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp:
                return
            ctypes.memmove(bits, bgra.tobytes(), w * h * 4)
            old = gdi32.SelectObject(mem, bmp)
            blend = _BLEND(0, 0, 255, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)), ctypes.byref(_SIZE(w, h)),
                                       mem, ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), 2)
            gdi32.SelectObject(mem, old)
        finally:
            if bmp:
                gdi32.DeleteObject(bmp)
            gdi32.DeleteObject(mem)
            user32.ReleaseDC(None, screen)
        if not self.shown:
            user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self.shown = True
        self._route_clicks()

    def _route_clicks(self) -> None:
        """Clicks go through everything but the stop button."""
        if not WIN:
            from types import SimpleNamespace

            self.layer.set_clickable(self.stop_rect if self.state != "idle" else None)
            for x, y in self.layer.clicks():
                self._click(SimpleNamespace(x_root=x, y_root=y))
            return
        px, py = pointer()
        r = self.stop_rect
        over = bool(r and r[0] <= px <= r[2] and r[1] <= py <= r[3] and self.state != "idle")
        if over != self.clickable:
            self.clickable = over
            style = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
            style = style & ~WS_EX_TRANSPARENT if over else style | WS_EX_TRANSPARENT
            user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, style)

    def _click(self, e) -> None:
        r = self.stop_rect
        if r and r[0] <= e.x_root <= r[2] and r[1] <= e.y_root <= r[3] and self.on_stop:
            self.on_stop()
