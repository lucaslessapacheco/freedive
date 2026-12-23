"""FreeDive's bar: the field at the top of the screen that Ctrl+Space opens.

Drawn with Pillow into a per-pixel-alpha layered window, like the companion
(soft edges, a real shadow, crisp text at the screen's scale), with the text
field drawn here too: typing, the caret, accents, paste, Backspace, the
arrows. Left out of every screen capture, so the model never sees or clicks
it. Built and driven on the Tk thread by `Overlay`; `actions` gets the
user's clicks and keys: submit(text), mic(), stop(), mode(), close(),
moved(spot).

Layout, in points (scaled to the monitor):

    [drop] text field ......................  [mode ▾] [stop] [mic] [x]
    ┌ card ─────────────────────────────────────────────────────────────┐
    │ “what it heard”                                                    │
    │ ••• the step it is on                                              │
    │ the reply                                                          │
    └────────────────────────────────────────────────────────────────────┘
"""

from __future__ import annotations

import math
import time

import companion as C
from i18n import tr

W, H = 620, 56  # the pill, in points
CARD_GAP = 10
PAD = 22


def wrap(text: str, font, width_px: float, max_lines: int) -> list[str]:
    """Lines of at most `width_px`, whole words, "…" when cut."""
    lines, line = [], ""
    words = text.split(" ")
    for i, word in enumerate(words):
        nxt = word if not line else line + " " + word
        if font.getlength(nxt) <= width_px or not line:
            line = nxt
            continue
        lines.append(line)
        line = word
        if len(lines) == max_lines:
            lines[-1] = lines[-1].rstrip(".,;:") + "…"
            return lines
    if line:
        lines.append(line)
    return lines[:max_lines]


class TextField:
    """The field's text and caret, edited by keys (pure: tested)."""

    def __init__(self):
        self.text, self.caret, self.all = "", 0, False

    def insert(self, s: str) -> None:
        s = " ".join(s.replace("\r", "").split("\n"))
        if self.all:
            self.text, self.caret, self.all = "", 0, False
        self.text = self.text[: self.caret] + s + self.text[self.caret:]
        self.caret += len(s)

    def key(self, keysym: str, ctrl: bool = False) -> None:
        if self.all and keysym in ("BackSpace", "Delete"):
            self.text, self.caret, self.all = "", 0, False
            return
        self.all = False
        if keysym == "BackSpace" and self.caret:
            cut = self.caret - 1
            if ctrl:  # a whole word
                while cut > 0 and self.text[cut - 1] == " ":
                    cut -= 1
                while cut > 0 and self.text[cut - 1] != " ":
                    cut -= 1
            self.text, self.caret = self.text[:cut] + self.text[self.caret:], cut
        elif keysym == "Delete":
            self.text = self.text[: self.caret] + self.text[self.caret + 1:]
        elif keysym == "Left":
            self.caret = max(0, self.caret - 1)
        elif keysym == "Right":
            self.caret = min(len(self.text), self.caret + 1)
        elif keysym == "Home":
            self.caret = 0
        elif keysym == "End":
            self.caret = len(self.text)

    def select_all(self) -> None:
        self.all = bool(self.text)
        self.caret = len(self.text)

    def take(self) -> str:
        text = self.text.strip()
        self.text, self.caret, self.all = "", 0, False
        return text


class Bar:
    def __init__(self, root, actions, spot_fn, dark: bool):
        import os
        import tkinter as tk

        self.root, self.actions, self.spot_fn, self.dark = root, actions, spot_fn, dark
        self.state = {"working": False, "status": "", "mic": "off", "mode": "", "pos": "center", "error": "",
                      "hands_off": False}
        self.user_text = self.agent_text = ""
        self.level = 0.0
        self.field = TextField()
        self.open = False
        self.prev = 0
        self.work = (0, 0, 1920, 1080)
        self.dirty = True
        self.focused = False
        self.last_esc = 0.0
        self.drag: tuple[int, int, int, int] | None = None  # pointer and window at the press
        self.drag_xy: tuple[int, int] | None = None
        self.rects: dict[str, tuple[float, float, float, float]] = {}  # hit areas, window pixels
        self.fonts: dict = {}
        self.bg_cache: dict = {}
        self.xy = (0, 0)
        self.size = (1, 1)
        self.last_draw = 0.0
        win = self.win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.geometry("1x1+-32000+-32000")
        win.update_idletasks()
        self.hwnd = C.user32.GetParent(win.winfo_id()) or win.winfo_id()
        C.user32.SetWindowLongW(self.hwnd, C.GWL_EXSTYLE,
                                C.user32.GetWindowLongW(self.hwnd, C.GWL_EXSTYLE) | C.WS_EX_LAYERED | C.WS_EX_TOOLWINDOW)
        if not (os.environ.get("FREEDIVE_DEV") == "1" and os.environ.get("FREEDIVE_BUBBLE_CAPTURE") == "1"):
            C.user32.SetWindowDisplayAffinity(self.hwnd, C.WDA_EXCLUDEFROMCAPTURE)
        win.bind("<Key>", self._key)
        win.bind("<Button-1>", self._press)
        win.bind("<B1-Motion>", self._motion)
        win.bind("<ButtonRelease-1>", self._release)
        win.bind("<Motion>", self._hover)
        win.bind("<FocusIn>", lambda e: self._focus(True))
        win.bind("<FocusOut>", lambda e: self._focus(False))
        win.withdraw()
        self.shown = False

    # ---- colours and fonts
    def k(self) -> dict:
        if self.dark:
            return {"surface": (24, 28, 36), "line": (255, 255, 255, 22), "ink": (238, 242, 247), "muted": (150, 160, 174),
                    "chip": (36, 44, 56), "blue": (124, 196, 240), "deep": (91, 176, 230), "shadow": (0, 0, 0)}
        return {"surface": (255, 255, 255), "line": (34, 113, 179, 34), "ink": (24, 34, 46), "muted": (110, 122, 136),
                "chip": (236, 245, 252), "blue": (34, 113, 179), "deep": (74, 163, 220), "shadow": (11, 58, 99)}

    def font(self, px: float, weight: str = "regular"):
        from PIL import ImageFont

        key = (round(px), weight)
        if key not in self.fonts:
            name = {"regular": "segoeui.ttf", "semibold": "seguisb.ttf", "italic": "segoeuii.ttf"}[weight]
            try:
                self.fonts[key] = ImageFont.truetype(name, key[0])
            except OSError:
                self.fonts[key] = ImageFont.load_default()
        return self.fonts[key]

    # ---- open, close
    def show(self, prev: int, focus: bool = True) -> None:
        self.prev = prev
        px, py = C.pointer()
        mon = C.user32.MonitorFromPoint(C.wintypes.POINT(px, py), 2)

        class MI(C.ctypes.Structure):
            _fields_ = [("cbSize", C.wintypes.DWORD), ("rcMonitor", C.wintypes.RECT), ("rcWork", C.wintypes.RECT),
                        ("dwFlags", C.wintypes.DWORD)]

        mi = MI(cbSize=C.ctypes.sizeof(MI))
        C.ctypes.windll.user32.GetMonitorInfoW(mon, C.ctypes.byref(mi))
        w = mi.rcWork
        self.work = (w.left, w.top, w.right, w.bottom)
        self.open, self.dirty, self.drag_xy = True, True, None
        self.win.deiconify()
        self.win.update_idletasks()
        relayer(self.hwnd)  # Tk's deiconify leaves it layered the other way: UpdateLayeredWindow would fail
        self.render()
        if focus:
            C.user32.SetForegroundWindow(self.hwnd)
            self.win.focus_force()

    def hide(self) -> None:
        self.open = False
        if self.shown:
            C.user32.ShowWindow(self.hwnd, 0)
            self.shown = False
        self.win.withdraw()

    def give_back(self) -> None:
        if C.user32.GetForegroundWindow() == self.hwnd and self.prev and C.ctypes.windll.user32.IsWindow(self.prev):
            C.user32.SetForegroundWindow(self.prev)

    def _focus(self, on: bool) -> None:
        self.focused, self.dirty = on, True

    # ---- state from the app
    def update(self, state: dict) -> None:
        if "hands_off" in state and bool(state["hands_off"]) != self.state.get("hands_off"):
            self._click_through(bool(state["hands_off"]))
        self.state.update(state)
        self.dirty = True

    def _click_through(self, on: bool) -> None:
        """While FreeDive acts on the whole screen the bar lets the mouse
        through: it is left out of the screenshots, so the model cannot see
        it, and a click meant for what is under it (an address bar, a search
        field near the top) must not land in the bar. Esc twice still stops."""
        ex = C.user32.GetWindowLongW(self.hwnd, C.GWL_EXSTYLE)
        want = ex | 0x20 if on else ex & ~0x20  # WS_EX_TRANSPARENT
        if want != ex:
            C.user32.SetWindowLongW(self.hwnd, C.GWL_EXSTYLE, want)

    def texts(self, user: str, agent: str) -> None:
        if (user, agent) != (self.user_text, self.agent_text):
            self.user_text, self.agent_text, self.dirty = user, agent, True

    def set_level(self, level: float) -> None:
        self.level = level

    def tick(self) -> None:
        if not self.open:
            return
        now = time.monotonic()
        animating = self.state["working"] or self.state["mic"] != "off" or self.focused
        if self.dirty or (animating and now - self.last_draw > 0.06):
            self.render()

    # ---- keys
    def _key(self, e):
        ctrl = bool(e.state & 0x4)
        sym = e.keysym
        if sym in ("Return", "KP_Enter"):
            text = self.field.take()
            if text:
                self.give_back()
                self.actions.submit(text)
        elif sym == "Escape":
            now = time.monotonic()
            if self.state["working"]:
                if now - self.last_esc < 1.0:
                    self.actions.stop()  # Esc twice: stop, as in Tela toda
                self.last_esc = now
            elif self.field.text:
                self.field.take()
            else:
                self.actions.close()
        elif ctrl and sym.lower() == "d":
            self.actions.mic()
        elif ctrl and sym.lower() == "v":
            try:
                self.field.insert(self.root.clipboard_get())
            except Exception:  # noqa: BLE001 - nothing to paste
                pass
        elif ctrl and sym.lower() == "a":
            self.field.select_all()
        elif sym in ("BackSpace", "Delete", "Left", "Right", "Home", "End"):
            self.field.key(sym, ctrl)
        elif e.char and len(e.char) == 1 and e.char.isprintable() and not ctrl:
            self.field.insert(e.char)
        else:
            return None
        self.dirty = True
        return "break"

    # ---- mouse: buttons, drag to a top corner
    def _hit(self, x: float, y: float) -> str:
        """The button or field under the point; the pill (drag) only where none is."""
        inside = [n for n, (x0, y0, x1, y1) in self.rects.items() if x0 <= x <= x1 and y0 <= y <= y1]
        for name in inside:
            if name != "pill":
                return name
        return "pill" if inside else ""

    def _hover(self, e) -> None:
        hit = self._hit(e.x, e.y)
        self.win.configure(cursor="hand2" if hit in ("x", "mic", "stop", "mode") else
                           ("xterm" if hit == "field" else "fleur" if hit == "pill" else ""))

    def _press(self, e) -> None:
        hit = self._hit(e.x, e.y)
        action = {"x": self.actions.close, "mic": self.actions.mic, "stop": self.actions.stop,
                  "mode": self.actions.mode}.get(hit)
        if action:
            action()
            return
        C.user32.SetForegroundWindow(self.hwnd)
        self.win.focus_force()
        if hit == "pill":
            self.drag = (e.x_root, e.y_root, *self.xy)

    def _motion(self, e) -> None:
        if self.drag:
            px, py, wx, wy = self.drag
            self.drag_xy = (wx + e.x_root - px, wy + e.y_root - py)
            self.render()

    def _release(self, e) -> None:
        if not self.drag:
            return
        moved = self.drag_xy is not None and abs(self.drag_xy[0] - self.drag[2]) > 4
        self.drag = None
        if moved:
            left, _, right, _ = self.work
            self.state["pos"] = self.spot_fn(self.drag_xy[0] + self.size[0] / 2, left, right)
            self.actions.moved(self.state["pos"])
        self.drag_xy = None
        self.dirty = True
        self.render()

    # ---- drawing
    def _xy(self, w_px: int, s: float) -> tuple[int, int]:
        if self.drag_xy:
            return self.drag_xy
        left, top, right, _ = self.work
        m = int(16 * s)
        x = {"left": left + m, "right": right - w_px - m}.get(self.state["pos"], (left + right - w_px) // 2)
        return x, top + int(6 * s)

    def _background(self, size, pill_h, card_h, s):
        """Shadows and surfaces, cached by size: only the contents change per frame."""
        from PIL import Image, ImageDraw, ImageFilter

        key = (size, pill_h, card_h, round(s, 2), self.dark)
        if key in self.bg_cache:
            return self.bg_cache[key]
        k = self.k()
        S2 = C.SS
        img = Image.new("RGBA", size, (0, 0, 0, 0))
        pad = PAD * s * S2
        boxes = [(pad, pad, size[0] - pad, pad + pill_h, pill_h / 2)]
        if card_h:
            top = pad + pill_h + CARD_GAP * s * S2
            boxes.append((pad, top, size[0] - pad, top + card_h, 18 * s * S2))
        sh = Image.new("RGBA", size, (0, 0, 0, 0))
        dsh = ImageDraw.Draw(sh)
        for x0, y0, x1, y1, r in boxes:
            dsh.rounded_rectangle((x0, y0 + 6 * s * S2, x1, y1 + 6 * s * S2), radius=r, fill=k["shadow"] + (70,))
        img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(12 * s * S2)))
        d = ImageDraw.Draw(img)
        for x0, y0, x1, y1, r in boxes:
            d.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=k["surface"] + (246,), outline=k["line"],
                                width=max(1, int(s * S2)))
        if len(self.bg_cache) > 24:
            self.bg_cache.clear()
        self.bg_cache[key] = img
        return img

    def render(self) -> None:
        from PIL import Image, ImageDraw

        if not self.open:
            return
        self.dirty = False
        self.last_draw = now = time.monotonic()
        k, S2 = self.k(), C.SS
        s = C.scale_at((self.work[0] + self.work[2]) / 2, self.work[1] + 40)
        u = s * S2  # image pixels per point
        pad = PAD * u
        pill_w, pill_h = W * u, H * u
        cy = pad + pill_h / 2
        rects: dict[str, tuple[float, float, float, float]] = {}

        # The card's lines first: its height sets the window's.
        card_w = pill_w - 2 * 20 * u
        lines: list[tuple[str, tuple, object]] = []
        if self.state["error"]:
            for ln in wrap(self.state["error"], self.font(13 * u, "semibold"), card_w, 2):
                lines.append((ln, (232, 117, 109), self.font(13 * u, "semibold")))
        if self.user_text:
            f = self.font(13 * u, "italic")
            for ln in wrap("“" + self.user_text + "”", f, card_w, 2):
                lines.append((ln, k["muted"], f))
        status = ""
        if self.state["mic"] == "transcribing":
            status = tr("Entendendo o que você disse")
        elif self.state["working"]:
            status = self.state["status"] or tr("Trabalhando")
        if status:
            lines.append(("\0" + status, k["muted"], self.font(13 * u)))
        if self.agent_text:
            f = self.font(14.5 * u, "semibold")
            for ln in wrap(self.agent_text, f, card_w, 6):
                lines.append((ln, k["ink"], f))
        line_h = 21 * u
        card_h = (len(lines) * line_h + 26 * u) if lines else 0
        size = (int(pill_w + 2 * pad), int(pad + pill_h + (CARD_GAP * u + card_h if card_h else 0) + pad))
        img = self._background(size, pill_h, card_h, s).copy()
        d = ImageDraw.Draw(img)
        rects["pill"] = (pad, pad, pad + pill_w, pad + pill_h)

        # The pointer, FreeDive's mark, at the left; it breathes while working.
        drop_box = 22 * u
        dx, dy = pad + 18 * u, cy - drop_box / 2
        pulse = 1 + (0.06 * math.sin(now * 4) if self.state["working"] else 0)
        pts = [(dx + (x / 28) * drop_box * pulse, dy + (y / 28) * drop_box * pulse) for x, y in C.pointer_outline(6)]
        grad = Image.new("RGBA", img.size, (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for i in range(int(drop_box) + 2):
            t = i / max(1, drop_box)
            c0, c1 = (166, 219, 247), (34, 113, 179)
            col = tuple(int(c0[j] + (c1[j] - c0[j]) * t) for j in range(3))
            gd.line((dx, dy + i, dx + drop_box * 1.1, dy + i), fill=col + (255,))
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).polygon(pts, fill=255)
        img.paste(grad, (0, 0), mask)
        d = ImageDraw.Draw(img)
        d.line(pts + [pts[0]], fill=(255, 255, 255, 230), width=max(1, int(1.2 * u)), joint="curve")

        # Right side, from the edge: X, microphone, Stop (working), the mode.
        r_btn = 17 * u
        x_c = pad + pill_w - 26 * u
        fx = self.font(17 * u)
        d.text((x_c, cy), "×", font=fx, fill=k["muted"], anchor="mm")
        rects["x"] = (x_c - 14 * u, cy - 14 * u, x_c + 14 * u, cy + 14 * u)
        mic_c = x_c - 42 * u
        on = self.state["mic"] != "off"
        d.ellipse((mic_c - r_btn, cy - r_btn, mic_c + r_btn, cy + r_btn), fill=(232, 117, 109) if on else k["chip"])
        if on:  # the voice's level, as four bars
            lv = max(0.08, min(1.0, self.level))
            for i, wob in enumerate((0.55, 1.0, 0.8, 0.45)):
                h = (4 + 14 * lv * wob * (0.75 + 0.25 * math.sin(now * 9 + i * 1.7))) * u
                bx = mic_c + (i - 1.5) * 5.2 * u
                d.rounded_rectangle((bx - 1.4 * u, cy - h / 2, bx + 1.4 * u, cy + h / 2), radius=1.4 * u, fill="white")
        else:
            ink = k["muted"]
            d.rounded_rectangle((mic_c - 3.2 * u, cy - 8 * u, mic_c + 3.2 * u, cy + 2 * u), radius=3.2 * u, outline=ink,
                                width=max(1, int(1.7 * u)))
            d.arc((mic_c - 6.5 * u, cy - 6 * u, mic_c + 6.5 * u, cy + 6 * u), 20, 160, fill=ink, width=max(1, int(1.7 * u)))
            d.line((mic_c, cy + 6 * u, mic_c, cy + 9 * u), fill=ink, width=max(1, int(1.7 * u)))
        rects["mic"] = (mic_c - r_btn, cy - r_btn, mic_c + r_btn, cy + r_btn)
        right = mic_c - r_btn - 10 * u
        if self.state["working"]:
            st_c = right - r_btn
            d.ellipse((st_c - r_btn, cy - r_btn, st_c + r_btn, cy + r_btn), fill=k["ink"])
            q = 5.2 * u
            d.rounded_rectangle((st_c - q, cy - q, st_c + q, cy + q), radius=1.6 * u, fill=k["surface"])
            rects["stop"] = (st_c - r_btn, cy - r_btn, st_c + r_btn, cy + r_btn)
            right = st_c - r_btn - 10 * u
        fm = self.font(12.5 * u, "semibold")
        label = self.state["mode"] or tr("Só ver")
        cw = fm.getlength(label) + 34 * u
        d.rounded_rectangle((right - cw, cy - 14 * u, right, cy + 14 * u), radius=14 * u, fill=k["chip"])
        d.text((right - cw + 13 * u, cy), label, font=fm, fill=k["blue"], anchor="lm")
        tx = right - 15 * u
        d.polygon([(tx - 3.6 * u, cy - 1.8 * u), (tx + 3.6 * u, cy - 1.8 * u), (tx, cy + 2.6 * u)], fill=k["blue"])
        rects["mode"] = (right - cw, cy - 14 * u, right, cy + 14 * u)

        # The field: the text (its end when long), the caret, or the placeholder.
        fx0 = pad + 52 * u
        fx1 = right - cw - 14 * u
        rects["field"] = (fx0, pad, fx1, pad + pill_h)
        ff = self.font(15.5 * u)
        text, caret = self.field.text, self.field.caret
        if text:
            shown, start = text, 0
            while ff.getlength(shown) > fx1 - fx0 and start < len(text):
                start += 1
                shown = text[start:]
            if self.field.all:
                d.rounded_rectangle((fx0 - 2 * u, cy - 11 * u, fx0 + ff.getlength(shown) + 2 * u, cy + 11 * u),
                                    radius=4 * u, fill=k["chip"])
            d.text((fx0, cy), shown, font=ff, fill=k["ink"], anchor="lm")
            cx = fx0 + ff.getlength(text[start:max(start, caret)])
        else:
            hint = (tr("Diga ou escreva uma pergunta ou outra instrução…") if self.state["working"]
                    else tr("Fale ou escreva o que o FreeDive deve fazer…"))
            if self.state["mic"] != "off" and not self.state["working"]:
                hint = tr("Ouvindo… diga o que quer, ou “desliga”")
            while ff.getlength(hint) > fx1 - fx0 and len(hint) > 4:
                hint = hint[:-2].rstrip() + "…"
            d.text((fx0, cy), hint, font=ff, fill=k["muted"], anchor="lm")
            cx = fx0
        if self.focused and (now % 1.0) < 0.55:
            d.rounded_rectangle((cx, cy - 10 * u, cx + 1.6 * u, cy + 10 * u), radius=0.8 * u, fill=k["deep"])

        # The card.
        if lines:
            y = pad + pill_h + CARD_GAP * u + 13 * u
            lx = pad + 20 * u
            for text_, colour, f in lines:
                if text_.startswith("\0"):  # the step it is on, with three dots that move
                    for i in range(3):
                        a = 0.35 + 0.65 * max(0.0, math.sin(now * 5 - i * 0.7))
                        r = 2.4 * u
                        ccx = lx + 3 * u + i * 8 * u
                        d.ellipse((ccx - r, y + line_h / 2 - r, ccx + r, y + line_h / 2 + r),
                                  fill=k["deep"] + (int(255 * a),))
                    d.text((lx + 28 * u, y + line_h / 2), text_[1:], font=f, fill=colour, anchor="lm")
                else:
                    d.text((lx, y + line_h / 2), text_, font=f, fill=colour, anchor="lm")
                y += line_h

        out = img.reduce(S2)
        w_px, h_px = out.size
        x, yy = self._xy(w_px, s)
        self.xy, self.size = (x, yy), (w_px, h_px)
        self.rects = {n: tuple(v / S2 for v in r) for n, r in rects.items()}
        self._blit(out, x, yy)

    def _blit(self, img, x: int, y: int) -> None:
        put_on_screen(self, img, x, y)


def relayer(hwnd: int) -> None:
    """Drops and sets WS_EX_LAYERED again. A window that Tk made layered with
    SetLayeredWindowAttributes (it does so when it shows one) refuses
    UpdateLayeredWindow (error 87) until its layered style is set afresh."""
    ex = C.user32.GetWindowLongW(hwnd, C.GWL_EXSTYLE)
    C.user32.SetWindowLongW(hwnd, C.GWL_EXSTYLE, ex & ~C.WS_EX_LAYERED)
    C.user32.SetWindowLongW(hwnd, C.GWL_EXSTYLE, ex | C.WS_EX_LAYERED)


def put_on_screen(self, img, x: int, y: int) -> None:
    """Puts the picture on screen with per-pixel alpha (UpdateLayeredWindow)."""
    import numpy as np

    w, h = img.size
    a = np.asarray(img, dtype=np.uint16)
    alpha = a[..., 3:4]
    pre = (a[..., :3] * alpha // 255).astype(np.uint8)
    bgra = np.dstack([pre[..., 2], pre[..., 1], pre[..., 0], alpha[..., 0].astype(np.uint8)])
    screen = C.user32.GetDC(None)
    mem = C.gdi32.CreateCompatibleDC(screen)
    bih = C._BIH(C.ctypes.sizeof(C._BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    bits = C.ctypes.c_void_p()
    bmp = C.gdi32.CreateDIBSection(screen, C.ctypes.byref(bih), 0, C.ctypes.byref(bits), None, 0)
    try:
        if not bmp:
            return
        C.ctypes.memmove(bits, bgra.tobytes(), w * h * 4)
        old = C.gdi32.SelectObject(mem, bmp)
        blend = C._BLEND(0, 0, 255, 1)

        def update() -> bool:
            return bool(C.user32.UpdateLayeredWindow(self.hwnd, screen, C.ctypes.byref(C.wintypes.POINT(x, y)),
                                                     C.ctypes.byref(C._SIZE(w, h)), mem,
                                                     C.ctypes.byref(C.wintypes.POINT(0, 0)), 0, C.ctypes.byref(blend), 2))

        if not update():  # layered with SetLayeredWindowAttributes (Tk, on a show): reset it once and again
            relayer(self.hwnd)
            update()
        C.gdi32.SelectObject(mem, old)
    finally:
        if bmp:
            C.gdi32.DeleteObject(bmp)
        C.gdi32.DeleteObject(mem)
        C.user32.ReleaseDC(None, screen)
    if not self.shown:
        # Never activated here: a request shows it over the window it acts on,
        # which must stay in front (keys would land here, and the client reads
        # no elements from FreeDive's own windows). show(focus=True) activates it.
        C.user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
        C.user32.SetWindowPos(self.hwnd, C.HWND_TOPMOST, 0, 0, 0, 0, C.SWP_NOMOVE | C.SWP_NOSIZE | C.SWP_NOACTIVATE)
        self.shown = True
