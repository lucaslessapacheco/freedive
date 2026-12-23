"""FreeDive: talk (or type), it clicks. A Windows app over the FreeDive engine.

The window is ui.html in a Microsoft Edge app window (--app: no address bar,
its own profile). This process serves it on 127.0.0.1 only, behind a random
per-run token, and does the work: the brain, the native client, the hotkey,
Windows Credential Manager.

The app is this file (FreeDive: the state, requests, the bar, settings) and:
    app_paths.py     where the files are          app_run.py       one request
    app_brain.py     the brain's process, keys    app_voice.py     speech and live voice
    app_agents.py    other AIs using this FreeDive, when allowed (a mixin)
    app_lessons.py   routines taught by doing them once (a mixin)
    app_features.py  instant actions, routines, before/after, update check (a mixin)
    app_window.py    the local HTTP server and the Edge window

Layout of an installed FreeDive (install.ps1):
    <home>\\app\\      these files, freedive_core.py, winapi.py (linuxapi.py), ui.html, logo.svg, freedive-<hash>.ico
    <home>\\runtime\\  the Python that runs the brain (freedive package)
    <home>\\bin\\      freedive-windows.exe, the native client
    <home>\\data\\     settings.json, logs\\, runs\\, edge\\ (the window's profile)
FREEDIVE_HOME overrides <home> (development).
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import secrets
import subprocess
import sys
import threading
import time

import freedive_core as core
import i18n
from i18n import tr
import instant
import routines
import lessons
from overlay import Overlay

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from app_brain import Brain, detect_accounts, message_box, read_keys
from app_agents import Agents
from app_features import Features
from app_lessons import Lessons
from app_paths import CHAT_MEMORY, CLIENT, LANGUAGES, LOGS, MEMORY_FILE, RUNS, SETTINGS, TITLE
from app_run import Run
from app_voice import Live, LocalLive, Voice
from app_window import launch_window, make_handler, window_server


class BarActions:
    """The bar's buttons and field (called on the Tk thread: anything slow goes
    to a thread of its own)."""

    def __init__(self, fd: "FreeDive"):
        self.fd = fd

    def submit(self, text: str) -> None:
        threading.Thread(target=self.fd.bar_submit, args=(text,), daemon=True, name="bar-submit").start()

    def mic(self) -> None:
        threading.Thread(target=self.fd.bar_mic, daemon=True, name="bar-mic").start()

    def stop(self) -> None:
        self.fd.stop_run()

    def mode(self) -> None:
        self.fd.bar_next_mode()

    def close(self) -> None:
        threading.Thread(target=self.fd.close_bar, daemon=True, name="bar-close").start()

    def moved(self, spot: str) -> None:
        self.fd.bar_moved(spot)


class FreeDive(Features, Lessons, Agents):
    def __init__(self):
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)  # long-polling windows wait on it
        self.v = 0
        self.talk = {"seq": 0, "active": False, "held": 0.0}  # the hold-to-talk shortcut
        self.first_run = not SETTINGS.exists()
        self.settings = core.load_settings(SETTINGS)
        if i18n.set_language(self.settings.ui_language) == "en" and self.first_run:
            self.settings.language = "auto"  # a computer in another language: hear whatever is spoken
        self.keys = read_keys()
        self.accounts: dict[str, str] = {}
        self.brain = Brain()
        self.brain_state = ("starting", "")
        self.runs: list[Run] = []
        self.run_proc: subprocess.Popen | None = None
        self.stop_asked = False
        self.drive_consent = self.settings.drive_terms  # accepted once, kept
        self.hotkey: osapi.Hotkey | None = None
        self.token = secrets.token_urlsafe(24)
        self.voice = Voice(self.bump)
        self.bubble = Overlay(dark=osapi.system_is_dark() if self.settings.theme == "system"
                              else self.settings.theme == "dark")
        self.bubble.enabled = self.settings.bubble
        self.api_live = Live(self.bump, self.bubble, self.ask)
        self.local_live = LocalLive(self.bump, self.bubble,
                                    transcribe=lambda pcm: self.voice.transcribe(pcm, self.settings, self.keys),
                                    submit=lambda text, mode, app: self.start_run(text, mode, app, from_live=True,
                                                                                  spoken=True),
                                    busy=self.running, stop_run=self.stop_run,
                                    redirect=lambda text, mode, app: self.redirect(text, mode, app, spoken=True))
        self.convo: list[dict] = []  # the conversation going on: each request, what was done, the reply
        self.bar_is_open = False
        self.dismissed = False  # the bar closed by the user: the pointer goes too, until they speak or ask
        self.bar_mode = self.settings.mode if self.settings.mode in core.BAR_MODES else "dry-run"
        self.bar_error = ""
        if osapi.HAS_BAR:
            self.bubble.bar_actions = BarActions(self)
        self.bubble.on_stop = self.stop_run  # the companion's stop button
        self.local_live.turn_off = self.turn_off
        self.local_live.language = lambda: self.settings.language
        self.local_live.chat = self.chat
        self.local_live.barge_in = lambda: self.settings.barge_in
        self.chat_busy = False
        self.voice_hotkey: osapi.Hotkey | None = None
        self._face: tuple | None = None  # what the companion last showed for listening
        self._engaged: bool | None = None
        self.bubble.spot_fn = core.bar_spot
        self.live = self.api_live  # the one the window sees: switched when Live starts
        env = core.LIVE_PROVIDERS[self.settings.live_provider][1]
        if env and env not in self.keys:  # a realtime model chosen before, without its key: the plan instead
            self.settings.live_provider = core.LOCAL_LIVE
        self.asks: dict[str, dict] = {}  # risk questions waiting for the user
        self.settings.routines = routines.clean(self.settings.routines)
        self.load_lessons()
        self.recording: tuple[str, list[str]] | None = None  # "grava a rotina X": its name and the requests so far
        self.routine_running = False
        self._last_request: tuple[str, str, str | None] | None = None  # for "faz de novo"
        self._last_scroll: tuple[int, float] | None = None
        self._numbered: tuple | None = None  # the numbers on screen: (window, controls, when)
        self.update: dict | None = None  # a newer version on GitHub: {"version", "url"}  # the last instant scroll, for "mais um pouco"
        self.reviewed_run: int | None = None  # the request whose review already went on: no second pause
        self.ask_writers: dict[str, object] = {}
        self.port = 0

    # ------------------------------------------------------------ state

    def bump(self) -> None:
        with self.changed:
            self.v += 1
            self.changed.notify_all()
        self.sync_bar()
        self.sync_companion()

    def sync_companion(self) -> None:
        """The Drop is on screen while FreeDive is in use (the bar, listening,
        a request); while it listens and nothing runs, it shows the voice."""
        if not hasattr(self, "_face"):
            return
        live = self.live.running()
        speaking = live and (self.local_live.user_active or self.local_live.agent_active)
        engaged = bool(self.bar_is_open or self.running() or (live and (not self.dismissed or speaking)))
        if engaged != self._engaged:
            self._engaged = engaged
            self.bubble.engaged(engaged)
        face = None
        if live and not self.running():
            ll = self.local_live
            face = (("listening", None) if ll.user_active else ("thinking", tr("Entendendo"))
                    if ll.agent_active else ("idle", ""))
        if face != self._face:
            self._face = face
            if face is not None:
                self.bubble.state(*face)

    def sync_bar(self) -> None:
        """The bar shows what is going on: working or not, the step, the microphone."""
        if not getattr(self, "bar_is_open", False):
            return
        run = self.runs[-1] if self.runs else None
        working = bool(run and run.status == "running")
        status = ""
        if working and run.steps:
            kind, text = run.steps[-1]
            status = text if kind in ("act", "look") else ""
        ll = self.local_live
        mic = ("off" if not ll.listening_in_bar() else "transcribing" if ll.agent_active
               else "hearing" if ll.user_active else "on")
        self.bubble.bar_state(working=working, status=status, mic=mic, mode=tr(core.BAR_MODES[self.bar_mode]),
                              pos=self.settings.bar_pos, error=self.bar_error,
                              hands_off=working and run is not None and run.mode == "drive")

    def wait_change(self, since: int, timeout: float = 20.0) -> None:
        """Hold a window's poll until something changed (or `timeout`)."""
        with self.changed:
            self.changed.wait_for(lambda: self.v != since, timeout)

    def running(self) -> bool:
        return any(r.status == "running" for r in self.runs)

    def state(self) -> dict:
        with self.lock:
            return {
                "v": self.v,
                "brain": {"state": self.brain_state[0], "message": self.brain_state[1]},
                "running": self.running(),
                "drive_consent": self.drive_consent,
                "update": self.update, "update_check": self.settings.update_check,
                "lessons": self.lessons_state(), "agents": self.agents_state(),
                "asks": [a for a in self.asks.values() if a["deadline"] > time.time()],
                "talk": dict(self.talk),
                "voice": self.voice.status(self.settings, self.keys),
                "live": self.live.info(),
                "live_providers": [{"id": k, "label": tr(v[0]), "key_env": v[1], "key_saved": not v[1] or v[1] in self.keys}
                                   for k, v in core.LIVE_PROVIDERS.items()],
                "model_label": core.model_label(self.settings),
                "settings": {k: getattr(self.settings, k) for k in ("provider", "model", "mode", "language", "ui_language", "hotkey", "voice_hotkey", "seconds", "theme", "effort",
                                                        "bubble", "action_speed", "fast_steps", "screen_elements", "think_first", "frame_width",
                                                        "shield", "plan_fallback")},
                "history": self.settings.history,
                "memory": {"on": self.settings.memory_on, "notes": list(self.settings.memory_notes),
                           "recent": len(self.settings.history)},
                "hotkey_error": self.hotkey.error if self.hotkey else None,
                "providers": [
                    {"id": k, "label": tr(q.label), "hint": tr(q.hint), "default_model": q.default_model.split(":", 1)[1],
                     "models": list(q.models), "effort": bool(q.effort_env),
                     "key_env": q.key_env, "key_saved": bool(q.key_env and q.key_env in self.keys),
                     "account": self._account_badge(k)}
                    for k, q in core.PROVIDERS.items()
                ],
                "families": [{"id": f.id, "label": tr(f.label), "cli": f.cli, "api": f.api} for f in core.FAMILIES],
                "runs": [dataclasses.asdict(r) for r in self.runs[-20:]],
                # Development only: the companion's last drawing error, to test it.
                **({"dev_convo": self.convo[-2:], "dev_bar_open": self.bar_is_open, "dev_chat_busy": self.chat_busy}
                   if os.environ.get("FREEDIVE_DEV") == "1" else {}),
                **({"companion_error": getattr(self.bubble.companion, "last_error", "")[-800:]}
                   if os.environ.get("FREEDIVE_DEV") == "1" and self.bubble.companion is not None else {}),
            }

    def _account_badge(self, provider: str) -> str | None:
        """What the settings sheet says about a sign-in: None for key and local providers."""
        cli = core.account_of(provider)
        if cli is None:
            return None
        return {"signed-in": tr("conectado"), "signed-out": tr("não logado"), "missing": tr("não instalado")}.get(
            self.accounts.get(cli, ""), tr("verificando") if not self.accounts else tr("não confirmado"))

    # ------------------------------------------------------------ brain

    def boot(self) -> None:
        """Find the signed-in CLIs, pick a first-run provider, then start the brain."""
        self.brain_state = ("starting", tr("Procurando as IAs deste PC"))
        self.bump()

        self.check_update()
        threading.Thread(target=self._scheduler, daemon=True, name="scheduler").start()

        def go():
            self.accounts = detect_accounts()
            if self.first_run:
                with self.lock:
                    self.settings.provider = core.default_provider(self.accounts, self.keys)
                    core.save_settings(SETTINGS, self.settings)
            self.restart_brain()

        threading.Thread(target=go, daemon=True).start()

    def restart_brain(self) -> None:
        if problem := core.account_problem(self.settings.provider, self.accounts):
            self.brain.stop()
            self.brain_state = ("nokey", problem)
            self.bump()
            return
        if env := core.missing_key(self.settings, self.keys):
            self.brain.stop()
            label = tr(core.PROVIDERS[self.settings.provider].label)
            self.brain_state = ("nokey", tr("Cole a chave {env} de {label} nas Configurações (engrenagem), ou escolha "
                                           "Demonstração.",
                                           env=env, label=label))
            self.bump()
            return
        self.brain_state = ("starting", "")
        self.bump()

        def go():
            try:
                self.brain.start(self.settings, self.keys, self.accounts)
                self.brain_state = ("ready", "")
            except Exception as e:  # noqa: BLE001 - shown to the user
                self.brain_state = ("error", tr("O cérebro não iniciou: {e}", e=e))
            self.bump()

        threading.Thread(target=go, daemon=True).start()

    # ------------------------------------------------------------ runs

    def start_run(self, text: str, mode: str, app: str | None, from_live: bool = False,
                  spoken: bool = False, lesson: str | None = None, agent: bool = False) -> None:
        if lesson is None and self.lesson_command(text, mode, app):
            return
        with self.lock:
            if self.running():
                raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
            if self.live.running() and not from_live:
                raise core.RequestError(tr("O ao vivo está ligado: é só falar. Desligue-o para pedir por texto."))
            if not self.routine_running:  # a routine's steps keep who asked for it
                self.agent_runs = agent
            rc = routines.parse(text) if lesson is None else None
            act = instant.match(text) if mode in ("drive", "dry-run") and rc is None and lesson is None else None
        if rc is not None and self._routine_command(rc, text, mode, app):
            return
        if self.recording is not None and not self.routine_running:
            self.recording[1].append(" ".join(text.split())[:routines.MAX_STEP_CHARS])
        if not self.routine_running:
            self._last_request = (text, mode, app)
        if act is not None and self._instant(act, text, mode):
            return
        with self.lock:
            if self.running():
                raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
            if self.brain_state[0] != "ready" or not self.brain.alive():
                raise core.RequestError(tr("O FreeDive ainda não está pronto. Veja as Configurações."))
            if lesson is None and (note := core.remember_request(text)) is not None:
                # "lembra que ..." is a note for the memory, not a task: kept now, no model.
                note = self.settings.add_note(note)
                self.settings.memory_on = True
                core.save_settings(SETTINGS, self.settings)
                run = Run(id=len(self.runs) + 1, text=" ".join(text.split()), mode=mode, app=app, status="done",
                          title=tr("Anotado"), steps=[["say", tr("Vou lembrar: {note}", note=note)]])
                self.runs.append(run)
                self.bubble.agent(tr("Vou lembrar: {note}", note=note))
                self.bump()
                return
            if app and app not in core.apps_for_picker(osapi.visible_app_executables()):
                raise core.RequestError(tr("Não achei uma janela aberta de {app}.", app=app))
            memory = core.memory_text(self.settings, skip=" ".join(text.split()),
                                      conversation=core.conversation_text(self.convo, time.time()), spoken=spoken)
            memory_file = None
            if memory:
                MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
                MEMORY_FILE.write_text(memory, encoding="utf-8")
                memory_file = str(MEMORY_FILE)
            seconds = max(self.settings.seconds, 12 * len(self.lesson_steps or [])) if lesson else self.settings.seconds
            cmd = core.client_command(str(CLIENT), self.brain.port, text, mode, app, seconds,
                                      drive_consent=self.drive_consent, memory_file=memory_file,
                                      screen_elements=self.settings.screen_elements or lesson is not None)
            if lesson:
                cmd += ["--lesson-file", lesson]
            if not CLIENT.exists():
                raise core.RequestError(tr("Não achei o cliente do FreeDive. Rode o instalador de novo."))
            run = Run(id=len(self.runs) + 1, text=" ".join(text.split()), mode=mode, app=app)
            self.runs.append(run)
            self.settings.mode = mode
            self.settings.remember(run.text)
            core.save_settings(SETTINGS, self.settings)
            self.stop_asked = False
            self.dismissed = False
        self.bubble.clear_ink()  # a new request starts with a clean screen
        self.bubble.clear_reply()
        self._face = None
        self.bubble.state("thinking")
        if self.bar_is_open:
            self.bubble.bar_give_back()  # the agent's keys go to the app, not the bar
        else:
            # Asked in the window: the window steps aside and the bar shows the
            # request, its steps and the reply (as Skydive's panel does).
            self.open_bar(osapi.find_app_window(TITLE) or osapi.foreground(), focus=False)
        self.bubble.user(run.text)
        if mode == "drive":
            self.bubble.agent(tr("Tire a mão do mouse e do teclado: vou usar a tela. Esc duas vezes para parar."))
        self.bump()
        if mode in ("drive", "background"):
            run.shot = str(time.time_ns())
            threading.Thread(target=self._shoot, args=(run, "before"), daemon=True, name="shot").start()
        threading.Thread(target=self._work, args=(run, cmd), daemon=True).start()

    def _work(self, run: Run, cmd: list[str]) -> None:
        started = time.time()
        before = {p.name for p in RUNS.glob("*.jsonl")}
        out: list[str] = []
        err: list[str] = []
        asking = "--ask-confirm" in cmd
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.PIPE if asking else subprocess.DEVNULL,
                                    env=core.client_env(dict(os.environ), run.mode, self.settings.action_speed,
                                                        self.settings.frame_width),
                                    **osapi.POPEN)
        except OSError as e:
            self._finish(run, core.Outcome(False, [], 0, [], False, str(e)))
            return
        osapi.kill_child_with_me(proc)
        self.run_proc = proc
        stdin_lock = threading.Lock()

        def answer_to_run(data: bytes) -> None:
            with stdin_lock:
                try:
                    proc.stdin.write(data)
                    proc.stdin.flush()
                except (OSError, AttributeError, ValueError):
                    raise core.RequestError(tr("O pedido já terminou.")) from None

        def read_out():
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace")
                out.append(line)
                parsed = core.parse_live_line(line)
                if parsed and parsed[0] == "ink":
                    self.bubble.ink(parsed[1])
                elif parsed and parsed[0] == "cursor" and (c := core.check_cursor(parsed[1])):
                    self.bubble.cursor(c["at"][0], c["at"][1], c["press"], c["ms"])
                elif parsed and parsed[0] == "ask":
                    d = parsed[1]
                    self.ask(str(d.get("id")), str(d.get("summary")), float(d.get("countdown_s") or 60), answer_to_run)

        readers = [threading.Thread(target=read_out, daemon=True),
                   threading.Thread(target=lambda: err.extend(r.decode("utf-8", "replace") for r in proc.stderr),
                                    daemon=True)]
        for t in readers:
            t.start()
        # Out of the way while it looks at the screen and acts.
        time.sleep(0.3)
        if hwnd := osapi.find_app_window(TITLE):
            osapi.minimize(hwnd)
        log, offset = None, 0
        clocks: dict = {}
        while True:
            finished = proc.poll() is not None
            if log is None:
                fresh = [p for p in RUNS.glob("*.jsonl") if p.name not in before and p.stat().st_mtime >= started - 2]
                log = max(fresh, key=lambda p: p.stat().st_mtime) if fresh else None
            if log is not None:
                events, offset = core.read_new_events(log, offset)
                core.add_timings(clocks, events)
                if steps := core.steps_from_events(events):
                    with self.lock:
                        run.steps.extend(list(s) for s in steps)
                    for kind, text in steps:
                        if core.is_ignored(text):
                            continue
                        if kind == "say":
                            self.bubble.agent(text)
                        elif kind == "act":
                            self.bubble.state("working", text)
                        elif kind == "error":
                            self.bubble.state("error", text)
                    self.bump()
            if finished:
                break
            time.sleep(0.2)
        for t in readers:
            t.join(2)
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        with self.lock:  # questions of this run can no longer be answered
            for k in [k for k, w in self.ask_writers.items() if w is answer_to_run]:
                self.asks.pop(k, None)
                self.ask_writers.pop(k, None)
        self.run_proc = None
        with self.lock:
            run.timings = core.timing_summary(clocks, time.monotonic() - run.started)
        try:  # the last request's full client output, to find out what went wrong
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / "last-run.txt").write_text(
                f"{run.mode} {run.app or ''}: {run.text}\nexit {proc.returncode}\n--- stdout\n{''.join(out)}"
                f"--- stderr\n{''.join(err)}", encoding="utf-8")
        except OSError:
            pass
        self._finish(run, core.parse_client("".join(out), "".join(err), proc.returncode))

    def _finish(self, run: Run, o: core.Outcome) -> None:
        with self.lock:
            if not any(s[0] == "say" for s in run.steps):
                run.steps.extend(["say", s] for s in o.said)
            if o.stopped or self.stop_asked:
                run.status, run.title = "stopped", tr("Parado")
            elif o.ok:
                run.status = "done"
                run.title = tr("Plano pronto, nada foi clicado") if run.mode == "dry-run" else tr("Pronto")
            else:
                run.status, run.title = "error", tr("Não terminou")
            parts = []
            if o.done:
                parts.append(tr("{done} passo{s}", done=o.done, s="s" if o.done != 1 else ""))
            if o.failed:
                parts.append(tr("{n} recusado{s}: {which}",
                               n=len(o.failed), s="s" if len(o.failed) != 1 else "", which=", ".join(o.failed[:3])))
            if o.error and run.status != "stopped":
                parts.append(o.error)
            run.detail = " · ".join(parts)
            if any("interrupted by the user" in f for f in o.failed):
                # The takeover guard: the user's own mouse or keys stop Tela toda at once.
                run.status, run.title = "stopped", tr("Parei porque você mexeu no mouse ou no teclado")
                run.detail = tr("No modo Tela toda, não toque em nada enquanto ele trabalha (Esc duas vezes "
                               "para parar).")
            turn = core.turn_of(run.text, run.steps, run.status)
            if turn is None:  # not meant for FreeDive (talk in the room): as if never heard
                self.runs.remove(run)
                if run.text in self.settings.history:
                    self.settings.history.remove(run.text)
                    core.save_settings(SETTINGS, self.settings)
            else:
                self.convo = (self.convo + [dict(turn, at=time.time())])[-12:]
        if turn is not None:
            self.count_repeat(run)
        self.bump()
        self._face = None
        if run.shot:
            threading.Thread(target=self._shoot, args=(run, "after", 0.6), daemon=True, name="shot").start()
        if turn is None:
            self.bubble.hide()
            self.bubble.state("idle", "")
            self.sync_companion()
            return
        reply = turn["reply"] if run.status == "done" else ""
        if run.status == "done":
            self.bubble.state("done")
        elif run.status == "error":
            self.bubble.state("error", run.detail or run.title)
        else:
            self.bubble.state("idle", "")
        self.bubble.agent(reply or run.title + (f" · {run.detail}" if run.detail else ""))
        self.sync_companion()
        # The reply stays in the bar; the window does not pop back up.

    def ask(self, confirm_id: str, summary: str, seconds: float, writer) -> None:
        """A risk question from a running client: shown in the window, which
        comes forward, and in the bubble. The answer goes back with `writer`."""
        raw = summary
        if (d := core.describe_command(summary)) is not None:
            summary = d[1]
        with self.lock:
            request = self.runs[-1].text if self.runs and self.runs[-1].status == "running" else ""
        if self.lesson_steps and not self.agent_runs and not core.is_sensitive(raw, request) and lessons.approved_before(raw, self.lesson_steps):
            # A step of the routine the user approved whole. Money and passwords
            # still ask, and so does what the model does when the screen changed.
            try:
                writer(core.frame_answer(confirm_id, True))
            except core.RequestError:
                pass
            return
        if not core.is_sensitive(raw, request) and osapi.can_watch_input() and not self.agent_runs:
            # Sending, deleting: a short pause to review, as Skydive does. The
            # user cancels by touching the mouse or keyboard; otherwise it goes on.
            # One pause per request: once it went on, the next steps go at once.
            if self.reviewed_run is not None and self.reviewed_run == self._run_id():
                try:
                    writer(core.frame_answer(confirm_id, True))
                except core.RequestError:
                    pass
                return
            threading.Thread(target=self._review, args=(confirm_id, summary, writer), daemon=True,
                             name="review").start()
            return
        with self.lock:
            self.asks[confirm_id] = {"id": confirm_id, "summary": summary,
                                     "deadline": time.time() + max(5.0, min(seconds, 120.0))}
            self.ask_writers[confirm_id] = writer
        self.bubble.state("waiting", tr("Esperando você"))
        self.bubble.agent(tr("Posso fazer isto? {summary} (responda na janela do FreeDive)", summary=summary))
        if hwnd := osapi.find_app_window(TITLE):
            osapi.restore_quietly(hwnd)
        self.bump()

    def _run_id(self) -> int | None:
        with self.lock:
            return self.runs[-1].id if self.runs and self.runs[-1].status == "running" else None

    def _note_step(self, kind: str, text: str) -> None:
        with self.lock:
            if self.runs and self.runs[-1].status == "running":
                self.runs[-1].steps.append([kind, text])
        self.bump()

    def _review(self, confirm_id: str, summary: str, writer) -> None:
        watch = osapi.InputWatch()
        end = time.monotonic() + core.REVIEW_SECONDS
        self._note_step("look", tr("Revisando antes de fazer: {summary}", summary=summary))
        approved = True
        self.bubble.ask(summary, core.REVIEW_SECONDS)
        while end - time.monotonic() > 0:
            if watch.moved():
                approved = False
                break
            time.sleep(0.1)
        try:
            writer(core.frame_answer(confirm_id, approved))
        except core.RequestError:
            self.bubble.end_ask()
            return  # the request already ended
        self.bubble.end_ask()
        if approved:
            self.reviewed_run = self._run_id()
        else:
            self.bubble.agent(tr("Cancelado: você assumiu o controle."))
        self._note_step("act" if approved else "error",
                        tr("Revisado, seguiu") if approved else tr("Cancelado por você durante a revisão"))

    def answer(self, confirm_id: str, approved: bool) -> None:
        with self.lock:
            ask = self.asks.pop(confirm_id, None)
            writer = self.ask_writers.pop(confirm_id, None)
        if ask is None or writer is None:
            raise core.RequestError(tr("Essa pergunta já expirou."))
        writer(core.frame_answer(confirm_id, approved))
        self.bubble.state("working" if approved else "idle", None if approved else "")
        self.bubble.agent(tr("Pode fazer.") if approved else tr("Não vou fazer."))
        self.bump()
        # A request steps aside again so the agent works in the app it was in.
        if self.running() and not self.live.running() and (hwnd := osapi.find_app_window(TITLE)):
            osapi.minimize(hwnd)

    def start_live(self, mode: str, app: str | None) -> None:
        with self.lock:
            if self.running():
                raise core.RequestError(tr("Espere o pedido atual terminar antes de ligar o ao vivo."))
            if self.brain_state[0] != "ready" or not self.brain.alive():
                raise core.RequestError(tr("O FreeDive ainda não está pronto. Veja as Configurações."))
            # Development only: FREEDIVE_DEV=1 and FREEDIVE_LIVE_FAKE=1 run the scripted
            # fake:fixture model, so Live can be tested without a key.
            fake = os.environ.get("FREEDIVE_DEV") == "1" and os.environ.get("FREEDIVE_LIVE_FAKE") == "1"
            provider = "fake:fixture" if fake else self.settings.live_provider
            if provider == core.LOCAL_LIVE:
                if not (v := self.voice.status(self.settings, self.keys))["ready"]:
                    raise core.RequestError(tr("O ao vivo pela assinatura usa a voz do PC. ") + v["problem"])
                if why := core.account_problem(self.settings.provider, self.accounts):
                    raise core.RequestError(why)
                if mode == "background" and not app:
                    raise core.RequestError(tr("No modo No app, escolha o app em que o FreeDive pode agir."))
                if mode == "drive" and not self.drive_consent:
                    raise core.ConsentNeeded(tr("Permita o modo Tela toda primeiro."))
                if app and app not in core.apps_for_picker(osapi.visible_app_executables()):
                    raise core.RequestError(tr("Não achei uma janela aberta de {app}.", app=app))
                self.api_live.stop()
                self.live = self.local_live
                model = core.model_label(self.settings)  # start() below also stops the bar's microphone
                self.local_live.start(f"{tr(core.LIVE_PROVIDERS[provider][0])} · {model}", mode, app)
                threading.Thread(target=self.voice.warm, args=(self.settings,), daemon=True).start()
                return
            self.local_live.stop()
            self.live = self.api_live
            if not fake and (why := core.live_problem(self.settings, self.keys)):
                raise core.RequestError(why)
            if app and app not in core.apps_for_picker(osapi.visible_app_executables()):
                raise core.RequestError(tr("Não achei uma janela aberta de {app}.", app=app))
            cmd = core.live_command(str(CLIENT), self.brain.port, provider, mode, app,
                                    drive_consent=self.drive_consent, allow_fake=fake)
            label = tr("Teste (sem modelo)") if fake else tr(core.LIVE_PROVIDERS[provider][0])
            self.live.start(cmd, label, mode, app)

    # ------------------------------------------------------------ the bar

    def toggle_bar(self, prev: int) -> None:
        if not osapi.HAS_BAR:
            # Linux has no floating bar: the shortcut brings FreeDive's window up
            # (or puts it away) where the desktop allows it, and listens where not.
            if not osapi.focus_app(TITLE):
                self.voice_toggle(prev)
            return
        if self.bar_is_open:
            self.close_bar()
        else:
            self.open_bar(prev)

    def open_bar(self, prev: int, focus: bool = True) -> None:
        """The bar at the top. `prev` is the app the user was in: the agent's
        keys go back there. FreeDive's own window is never that app: it steps
        aside (minimized) and the app under it is the one. `focus=False`: a
        request that runs shows the bar, without the keyboard or the mic."""
        main = osapi.find_app_window(TITLE)
        if main and prev == main:
            osapi.minimize(main)
            time.sleep(0.15)  # Windows hands the foreground to the app under it
            prev = osapi.foreground()
            if prev == main:
                prev = 0
        self.bar_is_open, self.bar_error, self.dismissed = True, "", False
        self.bubble.bar_open(prev, focus)
        self.sync_bar()
        if focus and self.settings.bar_voice and not self.live.running():
            try:
                self._bar_listen()
            except core.RequestError as e:
                self.bar_error = str(e)
        self.bump()

    def close_bar(self) -> None:
        """X or the shortcut again: the bar goes, and stops listening. A
        request that runs goes on (Stop, or Esc twice, stops it)."""
        self.bar_is_open, self.dismissed = False, True
        if self.local_live.listening_in_bar():
            self.local_live.stop()
        self.bubble.bar_close()
        self.bump()

    def _bar_listen(self) -> None:
        with self.lock:
            if self.brain_state[0] != "ready" or not self.brain.alive():
                raise core.RequestError(tr("O FreeDive ainda não está pronto."))
            if not (v := self.voice.status(self.settings, self.keys))["ready"]:
                raise core.RequestError(tr("Para falar, ative a voz nas Configurações. ") + v["problem"])
            if self.bar_mode == "drive" and not self.drive_consent:
                raise core.RequestError(tr("Aceite os termos do Tela toda na janela do FreeDive primeiro."))
            self.api_live.stop()
            self.live = self.local_live
            label = f"{tr(core.LIVE_PROVIDERS[core.LOCAL_LIVE][0])} · {core.model_label(self.settings)}"
            self.local_live.start(label, self.bar_mode, None, mic=True)
        threading.Thread(target=self.voice.warm, args=(self.settings,), daemon=True).start()

    def bar_mic(self) -> None:
        """The microphone button (or Ctrl+D): listening on or off."""
        self.bar_error = ""
        if self.local_live.listening_in_bar():
            self.local_live.stop()
            self.settings.bar_voice = False
        else:
            try:
                self._bar_listen()
                self.settings.bar_voice = True
            except core.RequestError as e:
                self.bar_error = str(e)
        with self.lock:
            core.save_settings(SETTINGS, self.settings)
        self.bump()

    def bar_next_mode(self) -> None:
        mode = core.next_bar_mode(self.bar_mode)
        if mode == "drive" and not self.drive_consent:
            mode = core.next_bar_mode(mode)
            self.bar_error = tr("Tela toda: aceite os termos na janela do FreeDive para usar.")
        else:
            self.bar_error = ""
        self.bar_mode = mode
        self.local_live.mode = mode
        self.set_mode(mode)
        self.bump()

    def bar_moved(self, spot: str) -> None:
        with self.lock:
            self.settings.bar_pos = spot
            core.save_settings(SETTINGS, self.settings)
        self.bump()

    def bar_submit(self, text: str) -> None:
        self.bar_error = ""
        command = core.voice_command(text)
        if command == "off":
            self.turn_off()
            return
        if command == "stop":
            self.stop_run()
            return
        try:
            if self.running() and core.is_chat(text):
                self.chat(text)
            elif self.running():
                self.redirect(text, self.bar_mode, None)
            else:
                self.start_run(text, self.bar_mode, None, from_live=True)
        except core.ConsentNeeded:
            self.bar_error = tr("Aceite os termos do Tela toda na janela do FreeDive primeiro.")
        except core.RequestError as e:
            self.bar_error = str(e)
        self.bump()

    def turn_off(self) -> None:
        """"Desliga": the request stops, the microphone stops, the bar closes."""
        self.stop_run()
        if self.local_live.on:
            self.local_live.stop()
        if self.live.running():
            self.live.stop()
        self.settings.bar_voice = False
        with self.lock:
            core.save_settings(SETTINGS, self.settings)
        self.close_bar()
        self.bubble.agent(tr("Desligado. Ctrl+Espaço abre a barra; Ctrl+Shift+Espaço liga a voz."))

    def chat(self, text: str) -> None:
        """A question or a remark while a request runs ("o que você acha?"):
        answered in words, on the side, by a second session that only looks
        (dry run), knowing the request and its steps. The request goes on."""
        if self.chat_busy:
            self.bubble.agent(tr("Ainda pensando na sua pergunta anterior…"))
            return
        self.chat_busy = True
        threading.Thread(target=self._chat_work, args=(text,), daemon=True, name="chat").start()

    def _chat_work(self, text: str) -> None:
        import re

        try:
            self.bubble.user(text)
            self.bubble.agent(tr("Pensando na sua pergunta…"))
            self.bump()
            run = self.runs[-1] if self.runs else None
            doing = ""
            if run is not None and run.status == "running":
                acts = [t for k, t in run.steps if k == "act"][-6:]
                doing = (tr("Tarefa em andamento (siga sem interromper): {what}\n", what=run.text)
                         + (tr("Passos até agora: {v}", v='; '.join(acts)) if acts else tr("Ainda planejando.")))
            memory = core.memory_text(self.settings, skip=text, conversation="\n\n".join(
                p for p in (core.conversation_text(self.convo, time.time()), doing) if p))
            CHAT_MEMORY.parent.mkdir(parents=True, exist_ok=True)
            CHAT_MEMORY.write_text(memory, encoding="utf-8")
            task = (tr("{what}\n\n(O usuário fala com você enquanto a tarefa acima continua. Responda "
                      "em palavras, curto e direto, como numa conversa: opinião, sugestão ou "
                      "explicação. Use say e depois done. Não aja na tela e não planeje cliques.)",
                      what=text))
            cmd = core.client_command(str(CLIENT), self.brain.port, task, "dry-run", None, 90,
                                      memory_file=str(CHAT_MEMORY))
            proc = subprocess.run(cmd, capture_output=True, env=core.client_env(dict(os.environ), "dry-run", "balanced"),
                                  **osapi.POPEN, timeout=120)
            out = proc.stdout.decode("utf-8", "replace")
            reply = ""
            if m := re.search(r"session (s_[0-9a-f]+)", out):
                events, _ = core.read_new_events(RUNS / f"{m.group(1)}.jsonl", 0)
                steps = core.steps_from_events(events)
                # What it said is the answer; `done` is only its own summary of the turn.
                says = [t for k, t in steps if k == "say" and t]
                dones = [t for k, t in steps if k == "done" and t]
                reply = " ".join(says[-2:]) if says else (dones[-1] if dones else "")
            if not reply:
                o = core.parse_client(out, proc.stderr.decode("utf-8", "replace"), proc.returncode)
                reply = " ".join(o.said) or o.error or tr("Não consegui responder agora.")
            self.convo = (self.convo + [{"ask": text, "did": "", "reply": reply, "at": time.time()}])[-12:]
            self.bubble.agent(reply)
        except (OSError, subprocess.SubprocessError, core.RequestError) as e:
            self.bubble.agent(tr("Não consegui responder: {e}", e=e))
        finally:
            self.chat_busy = False
            self.bump()

    def voice_toggle(self, prev: int) -> None:
        """The voice shortcut: the microphone on (opening the bar) or off."""
        if self.local_live.listening_in_bar():
            self.bar_mic()
            return
        if not self.bar_is_open:
            self.open_bar(prev, focus=False)
        if not self.local_live.listening_in_bar():
            self.bar_mic()

    def redirect(self, text: str, mode: str, app: str | None, spoken: bool = False) -> None:
        """A new instruction while a request runs: that one stops, and this one
        starts knowing what the other did (the conversation). Said right after
        the request began ("pesquisa o Brasileirão" ... "é a Série B"), it is
        the same request, finished: the two go together."""
        with self.lock:
            run = self.runs[-1] if self.runs else None
            if (spoken and run is not None and run.status == "running"
                    and time.monotonic() - run.started < core.CONTINUE_SECONDS):
                text = f"{run.text} {text}"
        self.stop_run()
        end = time.monotonic() + 10
        while self.running() and time.monotonic() < end:
            time.sleep(0.1)
        self.start_run(text, mode, app, from_live=True, spoken=spoken)

    def stop_run(self) -> None:
        self.stop_asked = True
        if self.run_proc and self.run_proc.poll() is None:
            self.run_proc.terminate()

    # ------------------------------------------------------------ settings

    def apply_settings(self, body: dict) -> str | None:
        """Save the settings; returns a saved key's SHA-256 fingerprint (8 hex), for the one-time notice."""
        if self.running():
            raise core.RequestError(tr("Espere o pedido atual terminar para mudar as configurações."))
        self.live.stop()  # the brain restarts below: the live session would end anyway
        provider = body.get("provider")
        if provider not in core.PROVIDERS:
            raise core.RequestError(tr("Escolha um modelo."))
        hotkey = str(body.get("hotkey") or "ctrl+space").lower()
        try:
            osapi.parse_hotkey(hotkey)
        except ValueError as e:
            raise core.RequestError(tr("Atalho: {e}", e=e)) from None
        voice_hotkey = str(body.get("voice_hotkey") or self.settings.voice_hotkey).lower()
        try:
            osapi.parse_hotkey(voice_hotkey)
        except ValueError as e:
            raise core.RequestError(tr("Atalho da voz: {e}", e=e)) from None
        if voice_hotkey == hotkey:
            raise core.RequestError(tr("O atalho da voz precisa ser diferente do atalho da barra."))
        model = str(body.get("model") or "").strip()
        if len(model) > 200 or any(c.isspace() for c in model):
            raise core.RequestError(tr("O nome do modelo não pode ter espaços."))
        language = body.get("language") if body.get("language") in LANGUAGES else self.settings.language
        ui_language = body.get("ui_language") if body.get("ui_language") in i18n.UI_LANGUAGES \
            else self.settings.ui_language
        try:
            seconds = max(10, min(3600, int(body.get("seconds") or core.DEFAULT_TASK_SECONDS)))
        except (TypeError, ValueError):
            seconds = core.DEFAULT_TASK_SECONDS
        env = core.PROVIDERS[provider].key_env
        key = body.get("key")
        saved_fp = None
        if env and body.get("clear_key"):
            osapi.cred_delete(core.CREDENTIAL_PREFIX + env)
            self.keys.pop(env, None)
        elif env and isinstance(key, str) and key.strip():
            key = key.strip()
            if len(key) > 500 or any(c.isspace() for c in key):
                raise core.RequestError(tr("Essa chave não parece válida."))
            osapi.cred_write(core.CREDENTIAL_PREFIX + env, key)
            self.keys[env] = key
            saved_fp = hashlib.sha256(key.encode()).hexdigest()[:8]
        with self.lock:
            hotkey_changed = hotkey != self.settings.hotkey or voice_hotkey != self.settings.voice_hotkey
            theme = body.get("theme") if body.get("theme") in core.THEMES else self.settings.theme
            effort = body.get("effort") if body.get("effort") in core.EFFORTS else self.settings.effort
            live_provider = body.get("live_provider") if body.get("live_provider") in core.LIVE_PROVIDERS \
                else self.settings.live_provider
            bubble = body.get("bubble") is not False if "bubble" in body else self.settings.bubble
            speed = body.get("action_speed") if body.get("action_speed") in core.ACTION_SPEEDS \
                else self.settings.action_speed
            fast_steps = body.get("fast_steps") is not False if "fast_steps" in body else self.settings.fast_steps
            screen_elements = body.get("screen_elements") is not False if "screen_elements" in body \
                else self.settings.screen_elements
            think_first = body.get("think_first") is not False if "think_first" in body else self.settings.think_first
            try:
                frame_width = int(body.get("frame_width", self.settings.frame_width))
            except (TypeError, ValueError):
                frame_width = self.settings.frame_width
            if not 640 <= frame_width <= 1920:
                raise core.RequestError(tr("A largura da imagem vai de 640 a 1920."))
            shield = body.get("shield") is not False if "shield" in body else self.settings.shield
            plan_fallback = body.get("plan_fallback") is not False if "plan_fallback" in body else self.settings.plan_fallback
            voice = {
                "voice_engine": body.get("voice_engine") if body.get("voice_engine") in core.VOICE_ENGINES
                else self.settings.voice_engine,
                "voice_model": body.get("voice_model") if body.get("voice_model") in core.VOICE_MODELS
                else self.settings.voice_model,
                "speak_replies": body.get("speak_replies") is True if "speak_replies" in body else self.settings.speak_replies,
                "barge_in": body.get("barge_in") is True if "barge_in" in body else self.settings.barge_in,
                "send_on_release": body.get("send_on_release") is not False if "send_on_release" in body
                else self.settings.send_on_release,
                "voice_name": str(body.get("voice_name") or "")[:200] if "voice_name" in body else self.settings.voice_name,
            }
            self.settings = dataclasses.replace(self.settings, provider=provider, model=model, language=language,
                                                ui_language=ui_language,
                                                hotkey=hotkey, voice_hotkey=voice_hotkey, seconds=seconds, theme=theme, effort=effort,
                                                live_provider=live_provider, bubble=bubble, action_speed=speed,
                                                fast_steps=fast_steps, screen_elements=screen_elements,
                                                think_first=think_first, frame_width=frame_width, shield=shield,
                                                plan_fallback=plan_fallback, **voice)
            core.save_settings(SETTINGS, self.settings)
            i18n.set_language(ui_language)
        self.bubble.set_enabled(bubble)
        if hotkey_changed:
            self.start_hotkey()
        if (cli := core.account_of(provider)) and self.accounts.get(cli) != "signed-in":
            self.accounts = detect_accounts()
        self.restart_brain()
        return saved_fp

    def memory(self, body: dict) -> None:
        """Turn the memory on or off, add or forget a note, or forget everything
        (notes and recent requests)."""
        with self.lock:
            s = self.settings
            action = body.get("action")
            if action == "on":
                s.memory_on = body.get("on") is True
            elif action == "add":
                if not s.add_note(str(body.get("text") or "")):
                    raise core.RequestError(tr("Escreva o que o FreeDive deve lembrar."))
            elif action == "delete":
                i = body.get("index")
                if not (isinstance(i, int) and 0 <= i < len(s.memory_notes)):
                    raise core.RequestError(tr("Essa anotação não existe mais."))
                del s.memory_notes[i]
            elif action == "clear":
                s.memory_notes, s.history, s.repeats = [], [], {}
                MEMORY_FILE.unlink(missing_ok=True)
            else:
                raise core.RequestError(tr("Ação desconhecida."))
            core.save_settings(SETTINGS, s)
        self.bump()

    def accept_drive_terms(self, accepted: bool) -> None:
        """Accepted: kept in the settings for good. Declined: nothing changes,
        and the terms come back with the next Tela toda request."""
        if not accepted:
            return
        with self.lock:
            self.drive_consent = True
            self.settings.drive_terms = True
            core.save_settings(SETTINGS, self.settings)
        self.bump()

    def set_theme(self, theme: str) -> None:
        if theme in core.THEMES:
            with self.lock:
                self.settings.theme = theme
                core.save_settings(SETTINGS, self.settings)
            self.bump()

    def set_mode(self, mode: str) -> None:
        if mode in core.MODES:
            with self.lock:
                self.settings.mode = mode
                core.save_settings(SETTINGS, self.settings)

    # ------------------------------------------------------------ window

    def start_hotkey(self) -> None:
        if self.hotkey:
            self.hotkey.stop()

        def pressed():
            # As Skydive: the shortcut opens the bar at the top of the screen, and
            # minimizes it again. The process that got the hotkey may take the foreground.
            self.toggle_bar(osapi.foreground())

        self.hotkey = osapi.Hotkey(self.settings.hotkey, pressed)
        if self.voice_hotkey:
            self.voice_hotkey.stop()
        self.voice_hotkey = osapi.Hotkey(self.settings.voice_hotkey,
                                          lambda: self.voice_toggle(osapi.foreground()), hotkey_id=2)
        self.bump()

    def shutdown(self) -> None:
        self.live.stop()
        self.stop_run()
        if self.teaching is not None:
            self.teach_stop()
        self.close_door()
        self.brain.stop()
        if self.hotkey:
            self.hotkey.stop()


def main() -> None:
    if not osapi.single_instance("FreeDive.SingleInstance"):
        if osapi.forward(sys.argv[1:]):
            return
        if hwnd := osapi.find_app_window(TITLE):
            osapi.focus(hwnd)
        return
    osapi.set_app_id(core.APP_ID)
    osapi.dpi_aware()
    fd = FreeDive()
    server = window_server(make_handler(fd))
    server.daemon_threads = True
    fd.port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fd.start_hotkey()
    fd.open_door()
    fd.boot()

    def later(fn, *args):
        return lambda: threading.Thread(target=fn, args=args, daemon=True, name="command").start()

    # Linux: the desktop's own shortcut runs `freedive --bar` (or --voice), which signals this process.
    osapi.listen_commands({"bar": lambda: later(fd.toggle_bar, osapi.foreground())(),
                           "voice": lambda: later(fd.voice_toggle, osapi.foreground())(),
                           "show": lambda: later(osapi.focus_app, TITLE)()})
    if "--voice" in sys.argv[1:]:
        later(fd.voice_toggle, 0)()

    edge = launch_window(fd)
    if edge is None:
        message_box(tr("O FreeDive usa o Microsoft Edge para a janela, e ele não foi encontrado.") if sys.platform == "win32"
                    else tr("O FreeDive abre a janela num navegador Chromium (Chromium, Google Chrome, "
                           "Edge ou Brave), e nenhum foi encontrado. Instale um deles e abra o FreeDive "
                           "de novo."))
        fd.shutdown()
        return
    # Live while the window is: Edge's own process, or its window if Edge
    # handed the launch to a process it already had.
    seen = [time.monotonic() + 15]  # the first open can take a while

    def window_alive() -> bool:
        """The app lives while its window does: Edge's own process, or its
        window if Edge handed the launch to a process it already had."""
        if edge.poll() is None or osapi.find_app_window(TITLE):
            seen[0] = max(seen[0], time.monotonic())
        return time.monotonic() - seen[0] <= 4

    try:
        fd.bubble.run(window_alive)  # Tk on this thread: the bubble, and the window watch
    except Exception:  # noqa: BLE001 - no Tk: keep watching without a bubble
        while window_alive():
            time.sleep(1)
    fd.shutdown()
    server.shutdown()


if __name__ == "__main__":
    main()
