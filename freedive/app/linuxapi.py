"""FreeDive's Linux calls: the same names as winapi.py, so the app runs on both.

- API keys in the desktop's keyring (Secret Service: GNOME Keyring, KWallet),
  never in a file. Without a keyring, a key cannot be saved: the ChatGPT or
  Claude plan, Ollama, or an environment variable still work.
- The global hotkey: XGrabKey on X11. Wayland gives no global keys to apps, so
  on GNOME the hotkey becomes a desktop shortcut that runs `freedive --bar`,
  which signals this process (SIGUSR1; --voice is SIGUSR2).
- The microphone through PulseAudio or PipeWire (parec), or ALSA (arecord).
- FreeDive's window and the visible apps through EWMH on X11. Wayland does not
  let one app move, focus or list another's windows: those calls do nothing
  there and the app works without them.
- Input idle time (the review pause): X11's MIT-SCREEN-SAVER, or GNOME's
  IdleMonitor on Wayland. Without either, `can_watch_input()` is False and
  every question goes to the window instead of the timed review.

Optional modules (installed by install.sh): python-xlib, SecretStorage.
"""

from __future__ import annotations

import atexit
import contextlib
import fcntl
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from i18n import tr

NAME = "linux"
HAS_BAR = False  # no floating bar: the shortcut brings the window up, or listens
CLIENT_EXE = "freedive-linux"
POPEN: dict = {"start_new_session": True}  # the children leave with us (kill_child_with_me), not with a terminal
BROWSER_EXTRA = ["--class=FreeDive", "--ozone-platform-hint=auto"]
SKIP_APPS = {"gnome-shell", "plasmashell", "xfdesktop", "xfce4-panel", "nautilus-desktop", "xwayland", "python",
             "python3", "freedive-linux", "freedive", "kwin_x11", "kwin_wayland", "mutter", "xdg-desktop-portal"}


def session_type() -> str:
    """x11, wayland or tty (XDG_SESSION_TYPE, then what the environment shows)."""
    t = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    if t in ("x11", "wayland"):
        return t
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    return "x11" if os.environ.get("DISPLAY") else "tty"


def desktop() -> str:
    return (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()


def _x11():
    """A new X connection, or None (no python-xlib, no DISPLAY, or Wayland
    without XWayland). Each caller closes its own: python-xlib is not thread-safe."""
    if session_type() != "x11" or not os.environ.get("DISPLAY"):
        return None
    try:
        from Xlib import display

        return display.Display()
    except Exception:  # noqa: BLE001 - no X: the calls below do nothing
        return None


def runtime_python(home) -> list:
    return [home / "runtime" / "bin" / "python3", home / "runtime" / "bin" / "python"]


# ---------------------------------------------------------------- credentials (Secret Service)

def _collection():
    try:
        import secretstorage
    except ImportError as e:
        raise OSError(tr("o chaveiro do sistema (Secret Service) não está disponível")) from e
    try:
        conn = secretstorage.dbus_init()
        coll = secretstorage.get_default_collection(conn)
        if coll.is_locked():
            coll.unlock()
        if coll.is_locked():
            raise OSError(tr("o chaveiro do sistema está trancado"))
        return coll
    except secretstorage.exceptions.SecretStorageException as e:
        raise OSError(tr("o chaveiro do sistema não respondeu: {e}", e=e)) from e


def _attrs(target: str) -> dict:
    return {"application": "FreeDive", "target": target}


def cred_write(target: str, secret: str) -> None:
    coll = _collection()
    coll.create_item(f"FreeDive: {target}", _attrs(target), secret.encode("utf-8"), replace=True)


def cred_read(target: str) -> str | None:
    try:
        coll = _collection()
    except OSError:
        return None
    for item in coll.search_items(_attrs(target)):
        return item.get_secret().decode("utf-8")
    return None


def cred_delete(target: str) -> None:
    try:
        coll = _collection()
    except OSError:
        return
    for item in list(coll.search_items(_attrs(target))):
        item.delete()


# ---------------------------------------------------------------- hotkey

KEYSYM = {"space": "space", "enter": "Return", "f1": "F1", "f2": "F2", "f8": "F8", "f9": "F9"}
KEYSYM.update({chr(c): chr(c) for c in range(ord("a"), ord("z") + 1)})
MODS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "super"}


def parse_hotkey(text: str) -> tuple[frozenset, str]:
    """('ctrl', 'shift'), 'space' from 'ctrl+shift+space'. The same rules and
    messages as Windows."""
    mods, key = set(), None
    for part in text.lower().replace(" ", "").split("+"):
        if part in MODS:
            mods.add(MODS[part])
        elif part in KEYSYM:
            key = KEYSYM[part]
        else:
            raise ValueError(tr("tecla desconhecida: {part}", part=part))
    if key is None or not mods:
        raise ValueError(tr("o atalho precisa de um modificador e uma tecla, como ctrl+space"))
    return frozenset(mods), key


def gnome_accel(mods: frozenset, key: str) -> str:
    """'<Control><Shift>space': GNOME's way of writing a shortcut."""
    names = {"ctrl": "<Control>", "shift": "<Shift>", "alt": "<Alt>", "super": "<Super>"}
    return "".join(names[m] for m in ("ctrl", "shift", "alt", "super") if m in mods) + key


GNOME_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
GNOME_PATH = "/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/freedive-{}/"


def _gsettings(*args: str) -> str | None:
    if not shutil.which("gsettings"):
        return None
    try:
        r = subprocess.run(["gsettings", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def parse_gvariant_paths(text: str) -> list[str]:
    """The list of custom shortcut paths gsettings prints ("@as []" or "['/a/', '/b/']")."""
    return re.findall(r"'([^']*)'", text or "")


def gnome_bind(slot: str, accel: str, command: str) -> bool:
    """A GNOME custom shortcut (Settings > Keyboard > Custom Shortcuts), kept in sync with FreeDive's setting."""
    current = _gsettings("get", GNOME_KEYS, "custom-keybindings")
    if current is None:
        return False
    path = GNOME_PATH.format(slot)
    paths = parse_gvariant_paths(current)
    if path not in paths:
        paths.append(path)
        if _gsettings("set", GNOME_KEYS, "custom-keybindings", str(paths)) is None:
            return False
    schema = f"{GNOME_KEYS}.custom-keybinding:{path}"
    ok = all(_gsettings("set", schema, k, v) is not None
             for k, v in (("name", f"FreeDive ({slot})"), ("command", command), ("binding", accel)))
    return ok


def freedive_command() -> str:
    """The `freedive` launcher install.sh puts in ~/.local/bin."""
    found = shutil.which("freedive")
    return found or str(Path.home() / ".local" / "bin" / "freedive")


class Hotkey:
    """Calls `on_press()` (from its own thread) when the hotkey goes down.
    X11: a key grab on the root window. Wayland on GNOME: a desktop shortcut
    that runs `freedive --bar` (or --voice); see listen_commands. Elsewhere on
    Wayland, `error` says how to make the shortcut by hand."""

    def __init__(self, text: str, on_press, on_release=None, hotkey_id: int = 1):
        self.text, self.on_press, self.on_release, self.hotkey_id = text, on_press, on_release, hotkey_id
        self.error: str | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        try:
            mods, key = parse_hotkey(text)
        except ValueError as e:
            self.error = str(e)
            return
        flag = "--bar" if hotkey_id == 1 else "--voice"
        if session_type() == "wayland":
            if "gnome" in desktop() and gnome_bind("bar" if hotkey_id == 1 else "voice", gnome_accel(mods, key),
                                                   f"{freedive_command()} {flag}"):
                return
            self.error = (tr("no Wayland, crie um atalho do sistema para o comando: {command} {flag}",
                            command=freedive_command(), flag=flag))
            return
        self._thread = threading.Thread(target=self._run, args=(mods, key), daemon=True, name="hotkey")
        self._thread.start()
        self._ready.wait(2)

    def _run(self, mods: frozenset, key: str) -> None:
        try:
            from Xlib import XK, X, error
        except ImportError:
            self.error = tr("falta o python-xlib (reinstale o FreeDive)")
            self._ready.set()
            return
        d = _x11()
        if d is None:
            self.error = tr("sem tela X11 para o atalho")
            self._ready.set()
            return
        try:
            root = d.screen().root
            mask = 0
            for m in mods:
                mask |= {"ctrl": X.ControlMask, "shift": X.ShiftMask, "alt": X.Mod1Mask, "super": X.Mod4Mask}[m]
            code = d.keysym_to_keycode(XK.string_to_keysym(key))
            caught = error.CatchError(error.BadAccess)
            # The same grab with Caps Lock and Num Lock on, or the hotkey dies with them.
            for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
                root.grab_key(code, mask | extra, True, X.GrabModeAsync, X.GrabModeAsync, onerror=caught)
            d.sync()
            if caught.get_error():
                self.error = tr("outro programa já usa esse atalho")
                self._ready.set()
                return
            self._ready.set()
            last = 0.0
            while not self._stop.is_set():
                select.select([d], [], [], 0.25)
                while d.pending_events():
                    ev = d.next_event()
                    if ev.type == X.KeyPress and ev.detail == code:
                        now = time.monotonic()
                        held = now - last < 0.35  # auto-repeat while the keys stay down: once per press
                        last = now
                        if not held:
                            with contextlib.suppress(Exception):
                                self.on_press()
            for extra in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
                root.ungrab_key(code, mask | extra)
            d.sync()
        finally:
            self._ready.set()
            with contextlib.suppress(Exception):
                d.close()

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- one FreeDive, and its commands

def _lock_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/freedive-{os.getuid()}"
    Path(base).mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(base) / "freedive.lock"


_lock = None
SIGNALS = {"bar": signal.SIGUSR1, "voice": signal.SIGUSR2, "show": signal.SIGWINCH}


def single_instance(name: str) -> bool:
    """True for the first FreeDive of this user; the lock (and our pid in it) is held until exit."""
    global _lock
    f = open(_lock_path(), "a+")  # noqa: SIM115 - held open on purpose
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    _lock = f
    return True


def forward(args: list[str]) -> bool:
    """A second `freedive` (the desktop shortcut, or the menu): hand the
    command to the running one and leave."""
    cmd = "bar" if "--bar" in args else "voice" if "--voice" in args else "show"
    try:
        pid = int(_lock_path().read_text().strip())
        os.kill(pid, SIGNALS[cmd])
        return True
    except (OSError, ValueError):
        return False


def listen_commands(handlers: dict) -> None:
    """Signals from `forward`, on the main thread: each handler only starts a thread."""
    for cmd, fn in handlers.items():
        with contextlib.suppress(ValueError, OSError):
            signal.signal(SIGNALS[cmd], lambda *_a, fn=fn: fn())
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, lambda *_a: sys.exit(0))


# ---------------------------------------------------------------- children

_children: list = []


def kill_child_with_me(proc) -> None:
    """The brain and the client end with FreeDive (also on SIGTERM, via atexit)."""
    _children.append(proc)


@atexit.register
def _end_children() -> None:
    for p in _children:
        with contextlib.suppress(Exception):
            if p.poll() is None:
                p.terminate()
    for p in _children:
        with contextlib.suppress(Exception):
            p.wait(3)
        with contextlib.suppress(Exception):
            if p.poll() is None:
                p.kill()


# ---------------------------------------------------------------- the desktop

def system_is_dark() -> bool:
    scheme = _gsettings("get", "org.gnome.desktop.interface", "color-scheme") or ""
    if "dark" in scheme:
        return True
    theme = _gsettings("get", "org.gnome.desktop.interface", "gtk-theme") or os.environ.get("GTK_THEME", "")
    if "dark" in theme.lower():
        return True
    for tool in ("kreadconfig6", "kreadconfig5"):
        if shutil.which(tool):
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                r = subprocess.run([tool, "--group", "General", "--key", "ColorScheme"], capture_output=True,
                                   text=True, timeout=3)
                return "dark" in r.stdout.lower()
    return False


def set_app_id(app_id: str) -> None:
    pass  # the window's WM_CLASS is FreeDive (BROWSER_EXTRA) and the .desktop file says so


def dpi_aware() -> None:
    pass


def message_box(text: str, title: str) -> None:
    for cmd in (["zenity", "--error", f"--title={title}", f"--text={text}"],
                ["kdialog", "--title", title, "--error", text],
                ["notify-send", "-a", title, title, text]):
        if shutil.which(cmd[0]):
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(cmd, timeout=600)
                return
    print(f"{title}: {text}", file=sys.stderr)


BROWSERS = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge",
            "microsoft-edge-stable", "brave-browser", "brave")


def browser_path() -> str | None:
    """A Chromium-based browser: its --app window is FreeDive's window."""
    override = os.environ.get("FREEDIVE_BROWSER")
    if override:
        return shutil.which(override) or (override if Path(override).exists() else None)
    for name in BROWSERS:
        if p := shutil.which(name):
            return p
    return None


def browser_profile(browser: str, default: Path) -> Path:
    """A snap browser may only write in its own folder: the profile goes there."""
    real = os.path.realpath(browser)
    if real.startswith("/snap/") or "/snap/bin/" in browser:
        name = Path(browser).name.split("-")[0]
        return Path.home() / "snap" / name / "common" / "freedive-profile"
    return default


# ---------------------------------------------------------------- windows (X11, EWMH)

def _prop(d, win, name: str):
    from Xlib import X

    with contextlib.suppress(Exception):
        p = win.get_full_property(d.intern_atom(name), X.AnyPropertyType)
        return p.value if p else None
    return None


def _title(d, win) -> str:
    v = _prop(d, win, "_NET_WM_NAME") or _prop(d, win, "WM_NAME")
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v or "")


def _clients(d):
    root = d.screen().root
    ids = _prop(d, root, "_NET_CLIENT_LIST") or []
    return [d.create_resource_object("window", int(i)) for i in ids]


def _hidden(d, win) -> bool:
    states = _prop(d, win, "_NET_WM_STATE") or []
    return d.intern_atom("_NET_WM_STATE_HIDDEN") in list(states)


def _comm(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return ""


def visible_app_executables() -> list[str]:
    """The programs with a visible window (the app picker), as /proc comm
    names, which `freedive-linux --private NAME` matches. X11 only."""
    d = _x11()
    if d is None:
        return []
    out = []
    try:
        for w in _clients(d):
            pid = (_prop(d, w, "_NET_WM_PID") or [0])[0]
            if not pid or pid == os.getpid() or _hidden(d, w) or not _title(d, w).strip():
                continue
            name = _comm(int(pid))
            if name and name.lower() not in SKIP_APPS and _title(d, w) != "FreeDive":
                out.append(name)
    finally:
        d.close()
    return out


def find_app_window(title: str) -> int | None:
    """FreeDive's own window (the browser's --app window with that title)."""
    d = _x11()
    if d is None:
        return None
    try:
        for w in _clients(d):
            if _title(d, w) == title:
                cls = _prop(d, w, "WM_CLASS") or b""
                cls = cls.decode("latin-1", "replace") if isinstance(cls, bytes) else str(cls)
                if "freedive" in cls.lower() or "chrom" in cls.lower() or "edge" in cls.lower() or "brave" in cls.lower():
                    return int(w.id)
    finally:
        d.close()
    return None


def foreground() -> int:
    d = _x11()
    if d is None:
        return 0
    try:
        v = _prop(d, d.screen().root, "_NET_ACTIVE_WINDOW")
        return int(v[0]) if v else 0
    finally:
        d.close()


def _client_message(d, win_id: int, name: str, data: list[int]) -> None:
    from Xlib import X
    from Xlib.protocol import event

    root = d.screen().root
    ev = event.ClientMessage(window=d.create_resource_object("window", win_id), client_type=d.intern_atom(name),
                             data=(32, (data + [0] * 5)[:5]))
    root.send_event(ev, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
    d.flush()


def minimize(hwnd: int) -> None:
    d = _x11()
    if d is None or not hwnd:
        return
    try:
        _client_message(d, hwnd, "WM_CHANGE_STATE", [3])  # IconicState
    finally:
        d.close()


def focus(hwnd: int) -> None:
    d = _x11()
    if d is None or not hwnd:
        return
    try:
        from Xlib import X

        _client_message(d, hwnd, "_NET_ACTIVE_WINDOW", [2, X.CurrentTime, 0])
    finally:
        d.close()


def restore_quietly(hwnd: int) -> None:
    """Back from minimized and asking for attention, without taking the keyboard."""
    d = _x11()
    if d is None or not hwnd:
        return
    try:
        d.create_resource_object("window", hwnd).map()
        _client_message(d, hwnd, "_NET_WM_STATE", [1, d.intern_atom("_NET_WM_STATE_DEMANDS_ATTENTION"), 0, 2])
    finally:
        d.close()


def focus_app(title: str) -> bool:
    """The hotkey without a bar: FreeDive's window comes up, or goes away if
    it is already in front. False where that is impossible (Wayland)."""
    hwnd = find_app_window(title)
    if not hwnd:
        return False
    if foreground() == hwnd:
        minimize(hwnd)
    else:
        focus(hwnd)
    return True


def xft_scale(d) -> float:
    with contextlib.suppress(Exception):
        res = d.screen().root.get_full_property(d.intern_atom("RESOURCE_MANAGER"), d.intern_atom("STRING"))
        if res:
            m = re.search(rb"Xft\.dpi:\s*([0-9.]+)", res.value if isinstance(res.value, bytes) else bytes(res.value))
            if m:
                return max(1.0, float(m.group(1)) / 96)
    return 1.0


def dock_left(hwnd: int, width_dip: int = 448) -> None:
    """The window on the left edge, top to bottom of the work area (EWMH)."""
    d = _x11()
    if d is None or not hwnd:
        return
    try:
        area = _prop(d, d.screen().root, "_NET_WORKAREA")
        if area and len(area) >= 4:
            x, y, _w, h = (int(v) for v in area[:4])
        else:
            g = d.screen()
            x, y, h = 0, 0, g.height_in_pixels
        w = int(width_dip * xft_scale(d))
        flags = 1 | (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11) | (2 << 12)  # NorthWest, x y w h, from a pager
        _client_message(d, hwnd, "_NET_MOVERESIZE_WINDOW", [flags, x, y, w, h])
    finally:
        d.close()


# ---------------------------------------------------------------- did the user touch anything?

def _idle_ms() -> int | None:
    """Milliseconds since the last mouse or keyboard input, or None if this desktop won't say."""
    if session_type() == "x11":
        d = _x11()
        if d is None:
            return None
        try:
            if not d.has_extension("MIT-SCREEN-SAVER"):
                return None
            from Xlib.ext import screensaver  # noqa: F401 - registers the request

            return int(d.screensaver_query_info(d.screen().root).idle)
        except Exception:  # noqa: BLE001
            return None
        finally:
            d.close()
    if "gnome" in desktop() and shutil.which("gdbus"):
        try:
            r = subprocess.run(["gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                                "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                                "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime"],
                               capture_output=True, text=True, timeout=1)
            m = re.search(r"(\d+)", r.stdout)
            return int(m.group(1)) if r.returncode == 0 and m else None
        except (OSError, subprocess.TimeoutExpired):
            return None
    return None


def can_watch_input() -> bool:
    return _idle_ms() is not None


class InputWatch:
    """Did the user touch the mouse or keyboard since this was made? From the
    idle time: it falls below the time elapsed once anything happens. None:
    this desktop does not say (the caller then treats it as not reviewable)."""

    SLACK_MS = 150

    def __init__(self):
        self.start = time.monotonic()

    def moved(self) -> bool | None:
        idle = _idle_ms()
        if idle is None:
            return None
        return idle + self.SLACK_MS < (time.monotonic() - self.start) * 1000


# ---------------------------------------------------------------- microphone

def recorder(rate: int) -> list[str] | None:
    """A command that writes the default microphone to stdout: mono s16le at `rate`."""
    if shutil.which("parec"):  # PulseAudio, and PipeWire's pulse server
        return ["parec", "--raw", "--format=s16le", f"--rate={rate}", "--channels=1", "--latency-msec=50"]
    if shutil.which("arecord"):
        return ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", "1"]
    return None


class Mic:
    """The default microphone, mono 16-bit PCM at `rate`: each 100 ms chunk
    goes to `on_pcm(bytes)` from the mic's own thread."""

    def __init__(self, on_pcm, rate: int = 24_000):
        self.on_pcm, self.rate = on_pcm, rate
        self._proc: subprocess.Popen | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        cmd = recorder(self.rate)
        if cmd is None:
            raise OSError(tr("o microfone não abriu: instale pulseaudio-utils (parec) ou alsa-utils "
                            "(arecord)"))
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        except OSError as e:
            raise OSError(tr("o microfone não abriu ({e})", e=e)) from e
        self._thread = threading.Thread(target=self._run, daemon=True, name="mic")
        self._thread.start()

    def _run(self) -> None:
        chunk = self.rate * 2 // 10
        out = self._proc.stdout
        try:
            while not self._stop.is_set():
                data = out.read(chunk)
                if not data:
                    break
                self.on_pcm(data)
        except Exception:  # noqa: BLE001 - as on Windows: a failing consumer ends the mic
            pass
        finally:
            self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(2)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(1)


# ---------------------------------------------------------------- instant commands (instant.py)
# X11: keys and the wheel through XTEST, to the window in front. Wayland gives
# apps no such input: send_combo and wheel raise, and the request goes to the
# model, which acts through the client. Apps and folders open everywhere.

_KEYSYM = {"ctrl": "Control_L", "shift": "Shift_L", "alt": "Alt_L", "win": "Super_L", "tab": "Tab",
           "home": "Home", "end": "End", "left": "Left", "right": "Right", "up": "Up", "down": "Down",
           "f5": "F5", "+": "equal", "-": "minus", "pageup": "Prior", "pagedown": "Next"}


def can_instant() -> bool:
    d = _x11()
    if d is None:
        return False
    try:
        return bool(d.has_extension("XTEST"))
    finally:
        d.close()


def send_combo(keys) -> None:
    from Xlib import X, XK
    from Xlib.ext import xtest

    d = _x11()
    if d is None:
        raise OSError(tr("sem X11 aqui"))
    try:
        codes = []
        for k in keys:
            sym = XK.string_to_keysym(_KEYSYM.get(k, k))
            code = d.keysym_to_keycode(sym)
            if not code:
                raise OSError(tr("tecla desconhecida: {k}", k=k))
            codes.append(code)
        for c in codes:
            xtest.fake_input(d, X.KeyPress, c)
        for c in reversed(codes):
            xtest.fake_input(d, X.KeyRelease, c)
        d.sync()
    finally:
        d.close()


def wheel(notches: int) -> None:
    from Xlib import X
    from Xlib.ext import xtest

    d = _x11()
    if d is None:
        raise OSError(tr("sem X11 aqui"))
    try:
        button = 5 if notches > 0 else 4
        for _ in range(abs(notches) * 3):  # an X wheel click is a smaller step than Windows' notch
            xtest.fake_input(d, X.ButtonPress, button)
            xtest.fake_input(d, X.ButtonRelease, button)
        d.sync()
    finally:
        d.close()


_XDG_DIRS = {"downloads": "DOWNLOAD", "documents": "DOCUMENTS", "desktop": "DESKTOP", "pictures": "PICTURES",
             "videos": "VIDEOS", "music": "MUSIC"}
_LINUX_APPS = {"chrome": ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"],
               "msedge": ["microsoft-edge", "microsoft-edge-stable"], "firefox": ["firefox"],
               "calc": ["gnome-calculator", "kcalc", "galculator", "mate-calc"],
               "notepad": ["gnome-text-editor", "gedit", "kate", "mousepad", "xed"],
               "explorer": ["nautilus", "dolphin", "thunar", "nemo", "pcmanfm"],
               "settings": ["gnome-control-center", "systemsettings"], "code": ["code"], "spotify": ["spotify"]}


def open_target(target: str) -> bool:
    import shutil

    kind, _, name = target.partition(":")
    try:
        if kind == "folder" and name in _XDG_DIRS:
            path = ""
            if shutil.which("xdg-user-dir"):
                path = subprocess.run(["xdg-user-dir", _XDG_DIRS[name]], capture_output=True, text=True,
                                      timeout=3).stdout.strip()
            path = path or os.path.expanduser("~")
            subprocess.Popen(["xdg-open", path], start_new_session=True)
            return True
        if kind == "app":
            if name == "browser":
                subprocess.Popen(["xdg-open", "https://www.google.com"], start_new_session=True)
                return True
            for exe in _LINUX_APPS.get(name, []):
                if shutil.which(exe):
                    subprocess.Popen([exe], start_new_session=True)
                    return True
    except (OSError, subprocess.SubprocessError):
        return False
    return False


# ---------------------------------------------------------------- numbers on the controls (numbered.py): Windows only for now

def read_controls(hwnd: int, timeout: float = 8.0) -> list[dict]:
    return []


def click(x: int, y: int) -> None:
    raise OSError("numbers on the controls: Windows only")


def can_number() -> bool:
    return False
