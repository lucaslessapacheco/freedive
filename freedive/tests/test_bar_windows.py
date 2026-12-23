"""The bar on a real Windows desktop: it lands on screen when shown, and its
buttons answer a click (not a drag). Both broke once without any test failing:
UpdateLayeredWindow refused the window after Tk's deiconify (error 87), and the
drag area was tested before the buttons."""

import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "app"))

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the bar is Windows-only")


@pytest.fixture
def bar():
    import tkinter as tk

    import bar as B

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no desktop")
    root.withdraw()
    calls = []

    class Actions:
        def __getattr__(self, name):
            return lambda *a, **k: calls.append(name)

    b = B.Bar(root, Actions(), lambda *a: "center", dark=True)
    b.calls = calls
    yield b
    b.hide()
    root.destroy()


def _rect(hwnd):
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def test_the_bar_lands_on_screen_every_time_it_opens(bar):
    import ctypes

    for _ in range(2):
        bar.show(0, False)
        bar.update({"working": True, "status": "Abrindo", "mic": "off", "mode": "Tela toda", "pos": "center", "error": ""})
        bar.render()
        bar.root.update()
        x, y, w, h = _rect(bar.hwnd)
        assert ctypes.windll.user32.IsWindowVisible(bar.hwnd)
        assert w > 300 and h > 40, f"the bar is not drawn: {w}x{h} at {x},{y}"
        assert x > -10000 and y > -10000, "the bar stayed off screen"
        bar.hide()
        bar.root.update()


def test_each_button_answers_a_click(bar):
    bar.show(0, False)
    bar.update({"working": True, "status": "", "mic": "on", "mode": "Tela toda", "pos": "center", "error": ""})
    bar.render()

    class Click:
        x_root = y_root = 0

    for name, action in (("mic", "mic"), ("stop", "stop"), ("mode", "mode"), ("x", "close")):
        x0, y0, x1, y1 = bar.rects[name]
        e = Click()
        e.x, e.y = (x0 + x1) / 2, (y0 + y1) / 2
        assert bar._hit(e.x, e.y) == name, f"{name} is under the drag area"
        bar._press(e)
        assert bar.calls[-1] == action
    fx0, fy0, fx1, fy1 = bar.rects["field"]
    assert bar._hit((fx0 + fx1) / 2, (fy0 + fy1) / 2) == "field"


def test_while_freedive_acts_on_the_screen_the_bar_lets_clicks_through(bar):
    """The bar is left out of the screenshots: a whole-screen click aimed at what
    is under it (a search field near the top) must reach that, not the bar."""
    import ctypes
    from ctypes import wintypes

    bar.show(0, False)
    bar.update({"working": True, "hands_off": True})
    bar.render()
    bar.root.update()
    ex = lambda: ctypes.windll.user32.GetWindowLongW(bar.hwnd, -20)  # GWL_EXSTYLE
    assert ex() & 0x20, "transparent to the mouse while acting"
    x, y, w, h = _rect(bar.hwnd)
    hit = ctypes.windll.user32.WindowFromPoint(wintypes.POINT(x + w // 2, y + h // 2))
    assert hit != bar.hwnd, "a click in the middle of the bar goes to what is under it"
    bar.update({"working": False, "hands_off": False})
    bar.root.update()
    assert not ex() & 0x20, "clickable again when the request ends"


def test_a_request_shows_the_bar_without_taking_the_front(bar):
    """The window the request acts on stays in front (benchmark seg-email, first
    request: the bar took the front, so no elements were read for 4 seconds)."""
    import ctypes

    u = ctypes.windll.user32
    bar.root.deiconify()
    bar.root.geometry("300x200+50+400")
    bar.root.update()
    mine = u.GetParent(bar.root.winfo_id()) or bar.root.winfo_id()
    u.SetForegroundWindow(mine)
    bar.root.update()
    if u.GetForegroundWindow() != mine:
        pytest.skip("this desktop gives no window the front")
    bar.show(mine, False)
    bar.root.update()
    assert u.GetForegroundWindow() == mine
    bar.hide()
    bar.show(mine, True)  # opened to type in: it does come to the front
    bar.root.update()
    assert u.GetForegroundWindow() == bar.hwnd
