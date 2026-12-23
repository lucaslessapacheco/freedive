"""FreeDive's Windows calls, through ctypes: no extra dependency.

- Windows Credential Manager for API keys (never a file on disk).
- A global hotkey (RegisterHotKey) on its own thread.
- The executables that have a visible top-level window (the app picker).
- A job object, so the brain dies with the window even after a crash.
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
import winreg
from ctypes import wintypes

from i18n import tr

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

# ---------------------------------------------------------------- credentials

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2
ERROR_NOT_FOUND = 1168


class CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


PCREDENTIAL = ctypes.POINTER(CREDENTIAL)
advapi32.CredWriteW.argtypes = [PCREDENTIAL, wintypes.DWORD]
advapi32.CredWriteW.restype = wintypes.BOOL
advapi32.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(PCREDENTIAL)]
advapi32.CredReadW.restype = wintypes.BOOL
advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
advapi32.CredDeleteW.restype = wintypes.BOOL
advapi32.CredFree.argtypes = [ctypes.c_void_p]


def cred_write(target: str, secret: str) -> None:
    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    c = CREDENTIAL()
    c.Type = CRED_TYPE_GENERIC
    c.TargetName = target
    c.CredentialBlobSize = len(blob)
    c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
    c.Persist = CRED_PERSIST_LOCAL_MACHINE
    c.UserName = "FreeDive"
    if not advapi32.CredWriteW(ctypes.byref(c), 0):
        raise OSError(ctypes.get_last_error(), tr("Não foi possível salvar a chave no Gerenciador de Credenciais"))


def cred_read(target: str) -> str | None:
    p = PCREDENTIAL()
    if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
        if ctypes.get_last_error() == ERROR_NOT_FOUND:
            return None
        raise OSError(ctypes.get_last_error(), tr("Não foi possível ler a chave do Gerenciador de Credenciais"))
    try:
        c = p.contents
        return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
    finally:
        advapi32.CredFree(p)


def cred_delete(target: str) -> None:
    if not advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != ERROR_NOT_FOUND:
        raise OSError(ctypes.get_last_error(), tr("Não foi possível apagar a chave"))


# ---------------------------------------------------------------- hotkey

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
VK = {"space": 0x20, "enter": 0x0D, "f1": 0x70, "f2": 0x71, "f8": 0x77, "f9": 0x78}
VK.update({chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)})

user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def parse_hotkey(text: str) -> tuple[int, int]:
    mods, vk = MOD_NOREPEAT, None
    for part in text.lower().replace(" ", "").split("+"):
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part == "win":
            mods |= MOD_WIN
        elif part in VK:
            vk = VK[part]
        else:
            raise ValueError(tr("tecla desconhecida: {part}", part=part))
    if vk is None or mods == MOD_NOREPEAT:
        raise ValueError(tr("o atalho precisa de um modificador e uma tecla, como ctrl+space"))
    return mods, vk


user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short


class Hotkey:
    """Calls `on_press()` (from its own thread) each time the hotkey goes down,
    and `on_release(seconds_held)` when its key comes back up: hold to talk."""

    def __init__(self, text: str, on_press, on_release=None, hotkey_id: int = 1):
        self.text, self.on_press, self.on_release = text, on_press, on_release
        self.hotkey_id = hotkey_id
        self._tid = 0
        self._ready = threading.Event()
        self.error: str | None = None
        self._thread = threading.Thread(target=self._run, name="hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(2)

    def _run(self) -> None:
        self._tid = kernel32.GetCurrentThreadId()
        try:
            mods, vk = parse_hotkey(self.text)
        except ValueError as e:
            self.error = str(e)
            self._ready.set()
            return
        if not user32.RegisterHotKey(None, self.hotkey_id, mods, vk):
            self.error = tr("outro programa já usa esse atalho")
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self.on_press()
                if self.on_release:
                    # RegisterHotKey reports the press only: watch the key itself
                    # until it is up (or 2 minutes, a stuck key) for the release.
                    start = time.monotonic()
                    while user32.GetAsyncKeyState(vk) < 0 and time.monotonic() - start < 120:
                        time.sleep(0.02)
                    self.on_release(time.monotonic() - start)
        user32.UnregisterHotKey(None, self.hotkey_id)

    def stop(self) -> None:
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)


# ---------------------------------------------------------------- windows of apps

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
GWL_EXSTYLE, WS_EX_TOOLWINDOW = -20, 0x80
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]


def _exe_of(pid: int) -> str | None:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return None
    finally:
        kernel32.CloseHandle(h)


def visible_app_executables() -> list[str]:
    """Executable names of processes with a visible, titled, non-tool window."""
    names: list[str] = []
    own = os.getpid()

    @WNDENUMPROC
    def each(hwnd, _):
        if (
            user32.IsWindowVisible(hwnd)
            and not user32.IsIconic(hwnd)
            and user32.GetWindowTextLengthW(hwnd) > 0
            and not user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW
        ):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != own and (exe := _exe_of(pid.value)):
                if exe.lower() == "applicationframehost.exe":
                    exe = _hosted_app_exe(hwnd) or exe  # a Store app: the app inside the frame
                names.append(exe)
        return True

    user32.EnumWindows(each, 0)
    return names


def _hosted_app_exe(frame: int) -> str | None:
    """A Store app's window is a frame owned by ApplicationFrameHost; the app
    itself (CalculatorApp.exe, Notepad.exe) owns the CoreWindow inside it."""
    found: list[str] = []

    @WNDENUMPROC
    def child(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "Windows.UI.Core.CoreWindow":
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if exe := _exe_of(pid.value):
                found.append(exe)
                return False
        return True

    user32.EnumChildWindows(frame, child, 0)
    return found[0] if found else None


# ---------------------------------------------------------------- job object

JobObjectExtendedLimitInformation = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

_job = None


def kill_with_me(proc_handle: int) -> None:
    """Tie a child process to this one: Windows ends it when FreeDive exits."""
    global _job
    if _job is None:
        job = kernel32.CreateJobObjectW(None, None)
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info))
        _job = job  # never closed: closing it is what kills the children
    kernel32.AssignProcessToJobObject(_job, proc_handle)


# ---------------------------------------------------------------- misc

kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
_mutex = None


def single_instance(name: str) -> bool:
    """True for the first FreeDive of this user session; held until exit."""
    global _mutex
    _mutex = kernel32.CreateMutexW(None, False, f"Local\\{name}")
    return ctypes.get_last_error() != ERROR_ALREADY_EXISTS


user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
SW_SHOWNOACTIVATE = 4






def windows_is_dark() -> bool:
    """Windows' own app theme (Settings > Personalization > Colors)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def set_app_id(app_id: str) -> None:
    """Own taskbar button and icon instead of Python's."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError):
        pass




# ---------------------------------------------------------------- the Edge app window


user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
SW_MINIMIZE = 6


def edge_path() -> str | None:
    """msedge.exe, from App Paths, then the usual install folders."""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                p = winreg.QueryValue(k, None)
                if p and os.path.exists(p):
                    return p
        except OSError:
            pass
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
        if base and os.path.exists(p := os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")):
            return p
    return None


def find_app_window(title: str) -> int | None:
    """The visible Chromium-class top-level window with exactly this title."""
    found: list[int] = []

    @WNDENUMPROC
    def each(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "Chrome_WidgetWin_1" and user32.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, text, 256)
            if text.value == title:
                found.append(hwnd)
                return False
        return True

    user32.EnumWindows(each, 0)
    return found[0] if found else None


def minimize(hwnd: int) -> None:
    user32.ShowWindow(hwnd, SW_MINIMIZE)


def restore_quietly(hwnd: int) -> None:
    """Back on screen without taking the keyboard, taskbar button flashing."""
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    user32.FlashWindow(hwnd, True)


def focus(hwnd: int) -> None:
    """Bring forward and activate (for the hotkey: the user asked for it).
    Windows lets a process that just received a hotkey set the foreground."""
    user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def last_input_tick() -> int:
    """The tick of the last mouse or keyboard input on this desktop (the
    user's, while the agent is waiting on a review)."""
    info = _LASTINPUTINFO(cbSize=ctypes.sizeof(_LASTINPUTINFO))
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
    return int(info.dwTime)


# ---------------------------------------------------------------- microphone

class _WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD), ("nSamplesPerSec", wintypes.DWORD),
                ("nAvgBytesPerSec", wintypes.DWORD), ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
                ("cbSize", wintypes.WORD)]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD), ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_size_t), ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD),
                ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


class Mic:
    """The default microphone, mono 16-bit PCM at `rate`, through winmm: each
    100 ms chunk goes to `on_pcm(bytes)` from the mic's own thread. Windows'
    privacy switch for desktop apps decides whether it may open."""

    WHDR_DONE, BUFFERS = 0x1, 8

    def __init__(self, on_pcm, rate: int = 24_000):
        self.on_pcm, self.rate = on_pcm, rate
        self._h = wintypes.HANDLE()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        winmm = ctypes.WinDLL("winmm")
        self._winmm = winmm
        fmt = _WAVEFORMATEX(1, 1, self.rate, self.rate * 2, 2, 16, 0)
        err = winmm.waveInOpen(ctypes.byref(self._h), wintypes.UINT(0xFFFFFFFF), ctypes.byref(fmt), None, None, 0)
        if err:
            raise OSError(tr("o microfone não abriu (erro {err}): veja se há um microfone e se o Windows "
                            "deixa apps usá-lo",
                            err=err))
        size = self.rate * 2 // 10
        self._bufs = [ctypes.create_string_buffer(size) for _ in range(self.BUFFERS)]
        self._hdrs = [_WAVEHDR(ctypes.cast(b, ctypes.c_void_p), size, 0, 0, 0, 0, None, 0) for b in self._bufs]
        for h in self._hdrs:
            winmm.waveInPrepareHeader(self._h, ctypes.byref(h), ctypes.sizeof(h))
            winmm.waveInAddBuffer(self._h, ctypes.byref(h), ctypes.sizeof(h))
        winmm.waveInStart(self._h)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="mic", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        i = 0
        while not self._stop.is_set():
            h = self._hdrs[i]
            if not h.dwFlags & self.WHDR_DONE:
                time.sleep(0.01)
                continue
            data = ctypes.string_at(self._bufs[i], h.dwBytesRecorded)
            h.dwFlags &= ~self.WHDR_DONE
            h.dwBytesRecorded = 0
            self._winmm.waveInAddBuffer(self._h, ctypes.byref(h), ctypes.sizeof(h))
            i = (i + 1) % self.BUFFERS
            if data:
                try:
                    self.on_pcm(data)
                except Exception:  # noqa: BLE001 - the listener stopped: so does the mic
                    self._stop.set()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(1)
        if self._h:
            self._winmm.waveInReset(self._h)
            for h in self._hdrs:
                self._winmm.waveInUnprepareHeader(self._h, ctypes.byref(h), ctypes.sizeof(h))
            self._winmm.waveInClose(self._h)
            self._h = wintypes.HANDLE()


user32.GetForegroundWindow.restype = wintypes.HWND


def foreground() -> int:
    return int(user32.GetForegroundWindow() or 0)


# ---------------------------------------------------------------- the window as a side panel

class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def dock_left(hwnd: int, width_dip: int = 448) -> None:
    """The window as a side panel: on the left edge of its monitor, the full
    height of the work area (top to the taskbar), `width_dip` wide at the
    monitor's scale. Windows 11's invisible resize borders are taken off, so
    the visible edges meet the screen's."""
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    work = mi.rcWork
    scale = max(1.0, (user32.GetDpiForWindow(hwnd) or 96) / 96)
    if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    width = int(width_dip * scale)
    x, y, h = work.left, work.top, work.bottom - work.top
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    user32.SetWindowPos(hwnd, None, x, y, width, h, SWP_NOZORDER | SWP_NOACTIVATE)
    # The frame Windows draws is inside the window rectangle: grow by the difference.
    outer, frame = wintypes.RECT(), wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(outer))
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(frame), ctypes.sizeof(frame))
    except OSError:
        return
    left, top = frame.left - outer.left, frame.top - outer.top
    right, bottom = outer.right - frame.right, outer.bottom - frame.bottom
    if frame.right > frame.left and max(left, top, right, bottom) < 40:
        user32.SetWindowPos(hwnd, None, x - left, y - top, width + left + right, h + top + bottom,
                            SWP_NOZORDER | SWP_NOACTIVATE)


# ---------------------------------------------------------------- the same names as linuxapi.py

NAME = "windows"
HAS_BAR = True  # the floating bar at the top (bar.py)
CLIENT_EXE = "freedive-windows.exe"
POPEN = {"creationflags": 0x08000000}  # CREATE_NO_WINDOW: no console flashes
browser_path = edge_path
system_is_dark = windows_is_dark


def runtime_python(home) -> list:
    """Where install.ps1 puts the brain's Python."""
    return [home / "runtime" / "Scripts" / "python.exe"]


def kill_child_with_me(proc) -> None:
    kill_with_me(int(proc._handle))


def message_box(text: str, title: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)


def dpi_aware() -> None:
    """Per-monitor DPI aware: the pointer and the bubble share physical pixels."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except OSError:
        pass


class InputWatch:
    """Did the user touch the mouse or keyboard since this was made? Windows
    always knows (GetLastInputInfo); `moved()` never returns None here."""

    def __init__(self):
        self.start = last_input_tick()

    def moved(self) -> bool | None:
        return last_input_tick() != self.start


def can_watch_input() -> bool:
    return True


BROWSER_EXTRA: list[str] = []


def browser_profile(browser: str, default):
    return default


def focus_app(title: str) -> bool:
    return False  # the bar does this on Windows


def forward(args: list[str]) -> bool:
    """Linux hands `--bar`/`--voice` to the running FreeDive; Windows has its own hotkey."""
    return False


def listen_commands(handlers: dict) -> None:
    pass


# ---------------------------------------------------------------- instant commands (instant.py)
# Keys and the wheel go to the window in front, as if typed (SendInput);
# apps and folders open through the shell. Nothing else is touched.

_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP, _MOUSEEVENTF_WHEEL = 0x1, 0x2, 0x800
_VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "tab": 0x09, "home": 0x24, "end": 0x23,
       "left": 0x25, "right": 0x27, "up": 0x26, "down": 0x28, "f5": 0x74, "+": 0xBB, "-": 0xBD,
       "pageup": 0x21, "pagedown": 0x22}
_EXTENDED = {0x24, 0x23, 0x25, 0x27, 0x26, 0x28, 0x21, 0x22, 0x5B}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("u", _INPUTUNION)]


def _vk(name: str) -> int:
    if name in _VK:
        return _VK[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"unknown key {name}")


def _send(inputs: list) -> None:
    arr = (_INPUT * len(inputs))(*inputs)
    sent = ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(_INPUT))
    if sent != len(inputs):
        raise OSError(tr("o Windows não aceitou as teclas"))


def send_combo(keys) -> None:
    """One key combination, e.g. ("ctrl", "t"): the keys down in order, then up."""
    codes = [_vk(k) for k in keys]

    def key(vk, up):
        flags = (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED else 0) | (_KEYEVENTF_KEYUP if up else 0)
        return _INPUT(1, _INPUTUNION(ki=_KEYBDINPUT(vk, 0, flags, 0, 0)))

    _send([key(vk, False) for vk in codes] + [key(vk, True) for vk in reversed(codes)])


def wheel(notches: int) -> None:
    """The mouse wheel under the pointer: + down, - up (one notch = 120)."""
    delta = ctypes.c_ulong((-120 * notches) & 0xFFFFFFFF).value
    _send([_INPUT(0, _INPUTUNION(mi=_MOUSEINPUT(0, 0, delta, _MOUSEEVENTF_WHEEL, 0, 0)))])


_SHELL_FOLDERS = {"downloads": "shell:Downloads", "documents": "shell:Personal", "desktop": "shell:Desktop",
                  "pictures": "shell:My Pictures", "videos": "shell:My Video", "music": "shell:My Music"}
_APP_OPEN = {"browser": "https://www.google.com", "settings": "ms-settings:", "whatsapp": "whatsapp:",
             "teams": "msteams:", "spotify": "spotify:"}


def open_target(target: str) -> bool:
    """`app:chrome`, `folder:downloads`: opened through the shell. False if it cannot."""
    import os
    import subprocess

    kind, _, name = target.partition(":")
    try:
        if kind == "folder" and name in _SHELL_FOLDERS:
            subprocess.Popen(["explorer.exe", _SHELL_FOLDERS[name]], creationflags=0x08000000)
            return True
        if kind == "app":
            os.startfile(_APP_OPEN.get(name, name))
            return True
    except OSError:
        return False
    return False


def can_instant() -> bool:
    return True


# ---------------------------------------------------------------- numbers on the controls (numbered.py)

def read_controls(hwnd: int, timeout: float = 8.0) -> list[dict]:
    """The clickable controls of one window (controls.ps1, UI Automation):
    names and places only. [] when it cannot read them."""
    import json
    import subprocess
    from pathlib import Path

    script = Path(__file__).with_name("controls.ps1")

    def read() -> list[dict]:
        try:
            out = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                                  "-Hwnd", str(int(hwnd))], capture_output=True, text=True, timeout=timeout,
                                 creationflags=0x08000000)
            items = json.loads(out.stdout or "[]")
        except (OSError, ValueError, subprocess.SubprocessError):
            return []
        return [i for i in items if isinstance(i, dict) and all(isinstance(i.get(k), int) for k in ("x", "y", "w", "h"))]

    items = read()
    # Chrome, Edge and other Chromium windows build the page's accessibility tree
    # only once something asks for it: the first reads find just the title bar's
    # buttons, and the page shows up a moment later (up to about a second).
    for _ in range(3):
        if len(items) > 4:
            break
        time.sleep(0.4)
        again = read()
        if len(again) > len(items):
            items = again
    return items


def click(x: int, y: int) -> None:
    """A left click at a screen point; the user's pointer goes back where it was."""
    p = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    ctypes.windll.user32.SetCursorPos(int(x), int(y))
    time.sleep(0.03)
    down, up = 0x0002, 0x0004
    _send([_INPUT(0, _INPUTUNION(mi=_MOUSEINPUT(0, 0, 0, down, 0, 0))),
           _INPUT(0, _INPUTUNION(mi=_MOUSEINPUT(0, 0, 0, up, 0, 0)))])
    time.sleep(0.05)
    ctypes.windll.user32.SetCursorPos(p.x, p.y)


def can_number() -> bool:
    return True
