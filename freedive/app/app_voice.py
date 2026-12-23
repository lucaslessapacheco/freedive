"""Voice: the speech model, a live voice session through a provider, and local live listening."""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import subprocess
import sys
import threading
import time

import freedive_core as core
from i18n import tr
from overlay import Overlay

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi


class Voice:
    """Speech to text for the talk button and the hold-to-talk shortcut.

    Local (the default) runs the brain's on-device models
    (freedive.audio.local_speech): nothing leaves the PC. OpenAI sends the
    recording to its transcription API with the saved key."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.installing: str | None = None
        self.progress = 0.0
        self.error = ""

    @staticmethod
    def _local():
        try:
            from freedive.audio import local_speech

            return local_speech
        except Exception:  # noqa: BLE001 - an install without the local-stt extra
            return None

    def status(self, settings: core.Settings, keys: dict[str, str]) -> dict:
        ls = self._local()
        runtime = bool(ls and ls.runtime_available())
        installed = bool(runtime and ls.installed(settings.voice_model))
        if settings.voice_engine == "openai":
            ready, why = bool(keys.get("OPENAI_API_KEY")), tr("Falta a chave da OpenAI (Configurações, ChatGPT com o CLI desligado).")
        elif not runtime:
            ready, why = False, tr("A voz local não está instalada. Rode o instalador do FreeDive de novo.")
        elif not installed:
            ready, why = False, tr("Baixe o modelo de voz em Configurações > Voz.")
        else:
            ready, why = True, ""
        return {
            "engine": settings.voice_engine, "model": settings.voice_model, "runtime": runtime, "installed": installed,
            "ready": ready, "problem": "" if ready else why, "installing": self.installing, "progress": self.progress,
            "error": self.error, "speak": settings.speak_replies, "voice_name": settings.voice_name,
            "barge_in": settings.barge_in,
            "send_on_release": settings.send_on_release,
            "models": [{"id": k, "label": tr(v[0]), "mb": v[1], "installed": bool(runtime and ls.installed(k))}
                       for k, v in core.VOICE_MODELS.items()],
            "engines": [{"id": k, "label": tr(v)} for k, v in core.VOICE_ENGINES.items()],
        }

    def install(self, spec: str) -> None:
        ls = self._local()
        if not ls or not ls.runtime_available():
            raise core.RequestError(tr("A voz local não está instalada. Rode o instalador do FreeDive de novo."))
        if spec not in core.VOICE_MODELS:
            raise core.RequestError(tr("Modelo de voz desconhecido."))
        if self.installing:
            return
        self.installing, self.progress, self.error = spec, 0.0, ""
        self.on_change()
        last = [0.0]

        def progress(p: float) -> None:
            self.progress = p
            if p - last[0] >= 0.01:  # a notice per 1 %, not per chunk
                last[0] = p
                self.on_change()

        def go():
            try:
                ls.install(spec, progress)
            except Exception as e:  # noqa: BLE001 - shown in the window
                self.error = str(e)
            self.installing = None
            self.on_change()

        threading.Thread(target=go, daemon=True, name="voice-install").start()

    def warm(self, settings: core.Settings) -> None:
        """Load the local model now (a few seconds), so the first words do not wait."""
        ls = self._local()
        if settings.voice_engine == "local" and ls and ls.runtime_available() and ls.installed(settings.voice_model):
            ls.preload(settings.voice_model)

    def transcribe(self, pcm: bytes, settings: core.Settings, keys: dict[str, str]) -> str:
        if why := core.check_pcm(pcm):
            raise core.RequestError(why)
        language = core.stt_language(settings.language)
        if settings.voice_engine == "openai":
            key = keys.get("OPENAI_API_KEY")
            if not key:
                raise core.RequestError(tr("Falta a chave da OpenAI para a voz."))
            from freedive.audio.stt import OpenAITranscription

            stt = OpenAITranscription(core.OPENAI_STT_MODEL, key, "https://api.openai.com/v1", "openai", language)
            return asyncio.run(stt.transcribe(pcm, core.PCM_RATE))
        ls = self._local()
        if not ls:
            raise core.RequestError(tr("A voz local não está instalada. Rode o instalador do FreeDive de novo."))
        try:
            return asyncio.run(ls.LocalTranscription(settings.voice_model, language).transcribe(pcm, core.PCM_RATE))
        except ls.LocalSpeechError as e:
            raise core.RequestError(str(e)) from None


class Live:
    """Live mode: the client in an always-on realtime session. The window
    streams the microphone here (24 kHz PCM16), it goes to the client's stdin,
    and the client's stdout lines (transcripts, activity, results) come back
    as state for the window."""

    def __init__(self, on_change, bubble: Overlay | None = None, on_ask=None):
        self.on_change = on_change
        self.bubble = bubble
        self.on_ask = on_ask  # a risk question for the user: (confirm id, summary, seconds, writer)
        self.proc: subprocess.Popen | None = None
        self.write_lock = threading.Lock()
        self.reset()

    def reset(self, error: str = "") -> None:
        self.on, self.starting, self.provider, self.mode, self.app = False, False, "", "", None
        self.error = error
        self.user_active = self.agent_active = False
        self.user_text = self.agent_text = ""
        self.log: list[list[str]] = []  # [kind, text], newest last

    def info(self) -> dict:
        return {"on": self.on, "starting": self.starting, "provider": self.provider, "mode": self.mode,
                "app": self.app, "error": self.error, "user_active": self.user_active,
                "agent_active": self.agent_active, "user_text": self.user_text, "agent_text": self.agent_text,
                "log": self.log[-40:]}

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, cmd: list[str], provider: str, mode: str, app: str | None) -> None:
        self.stop()
        self.reset()
        self.starting, self.provider, self.mode, self.app = True, provider, mode, app
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     **osapi.POPEN)
        osapi.kill_child_with_me(self.proc)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True, name="live-out").start()
        self.on_change()

    def _note(self, kind: str, text: str) -> None:
        if text:
            self.log.append([kind, text])
            del self.log[:-80]

    def _read(self, proc: subprocess.Popen) -> None:
        for raw in proc.stdout:
            parsed = core.parse_live_line(raw.decode("utf-8", "replace"))
            if parsed is None:
                continue
            kind, d = parsed
            if kind == "state":
                self.starting = False
                self.on = bool(d.get("on"))
                if d.get("error"):
                    self.error = core.friendly(str(d["error"]))
            elif kind == "transcript":
                text = str(d.get("text") or "")
                if d.get("role") == "user":
                    self.user_text = text
                    if self.bubble:
                        self.bubble.user(text)
                    if d.get("final"):
                        self._note("user", text)
                else:
                    self.agent_text = text
                    if self.bubble:
                        self.bubble.agent(text)
                    if d.get("final"):
                        self._note("agent", text)
            elif kind == "activity":
                if d.get("who") == "user":
                    self.user_active = bool(d.get("active"))
                else:
                    self.agent_active = bool(d.get("active"))
            elif kind == "result":
                self._note("act" if d["ok"] else "error", tr("Passo feito") if d["ok"] else tr("Recusado: {error}",
                                                                                          error=d["error"]))
            elif kind == "say":
                self._note("agent", d["text"])
                if self.bubble:
                    self.bubble.agent(d["text"])
            elif kind == "confirm" and not d["approved"]:
                self._note("error", tr("Recusado pela segurança: {what}", what=d["what"]))
            elif kind == "stopped":
                self._note("error", tr("Parado: Esc duas vezes"))
            elif kind == "ink" and self.bubble:
                self.bubble.ink(d)
            elif kind == "ask" and self.on_ask:
                self.on_ask(str(d.get("id")), str(d.get("summary")), float(d.get("countdown_s") or 60), self.write)
            self.on_change()
        err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
        code = proc.wait()
        if proc is self.proc:
            if code and not self.error:
                self.error = core.friendly(err.splitlines()[-1] if err else tr("o ao vivo parou"))
            self.on = self.starting = False
            self.user_active = self.agent_active = False
            self.proc = None
            if self.bubble:
                self.bubble.hide()
            self.on_change()

    def write(self, data: bytes) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None or not proc.stdin:
            raise core.RequestError(tr("O ao vivo não está ligado."))
        with self.write_lock:
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except OSError:
                raise core.RequestError(tr("O ao vivo parou.")) from None

    def feed(self, pcm: bytes) -> None:
        self.write(core.frame_audio(pcm))

    def stop(self) -> None:
        proc = self.proc
        if proc is None:
            return
        with self.write_lock:
            try:
                if proc.stdin:
                    proc.stdin.close()  # the client says live.stop and exits
            except OSError:
                pass
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()


class LocalLive:
    """Live mode on the user's own plan, no key: the window streams the
    microphone here (24 kHz PCM16), the PC's voice model cuts and transcribes
    each sentence, and each one becomes a request to the chosen model. Said
    while a request runs, "para" stops it; anything else waits for the end.
    Same face to the window as `Live`."""

    def __init__(self, on_change, bubble: Overlay, transcribe, submit, busy, stop_run, redirect):
        self.on_change, self.bubble = on_change, bubble
        self.transcribe, self.submit, self.busy, self.stop_run = transcribe, submit, busy, stop_run
        self.redirect = redirect  # a new instruction while one runs: that one stops, this one starts
        self.q: "queue.Queue[bytes | None]" = queue.Queue()
        self.cutter = core.Utterances()
        self.echo = core.EchoGuard()  # FreeDive's own spoken replies, heard back by the mic
        self.barge_in = lambda: False  # interrupt by voice (headphones): set by FreeDive
        self.early: dict[int, "concurrent.futures.Future"] = {}  # early transcriptions, by id (Utterances)
        self.early_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="early-stt")
        self.worker: threading.Thread | None = None
        self.mic: osapi.Mic | None = None  # the bar listens here; the window streams its own instead
        self.turn_off = lambda: None  # "desliga": set by FreeDive
        self.chat = lambda text: None  # a question while a request runs: set by FreeDive
        self.language = lambda: "pt-BR"  # the user's language: set by FreeDive
        self.reset()

    def reset(self, error: str = "") -> None:
        self.on, self.starting, self.provider, self.mode, self.app = False, False, "", "", None
        self.error = error
        self.user_active = self.agent_active = False
        self.user_text = self.agent_text = ""
        self.log: list[list[str]] = []

    def info(self) -> dict:
        return {"on": self.on, "starting": self.starting, "provider": self.provider, "mode": self.mode,
                "app": self.app, "error": self.error, "user_active": self.user_active,
                "agent_active": self.agent_active, "user_text": self.user_text, "agent_text": self.agent_text,
                "log": self.log[-40:]}

    def running(self) -> bool:
        return self.on

    def _note(self, kind: str, text: str) -> None:
        if text:
            self.log.append([kind, text])
            del self.log[:-80]

    def start(self, label: str, mode: str, app: str | None, mic: bool = False) -> None:
        self.stop()
        self.reset()
        self.on, self.provider, self.mode, self.app = True, label, mode, app
        self.cutter = core.Utterances()
        self.early = {}
        self.q = queue.Queue()
        self.worker = threading.Thread(target=self._work, args=(self.q,), daemon=True, name="local-live")
        self.worker.start()
        if mic:
            self.mic = osapi.Mic(self.feed, core.LIVE_RATE)
            try:
                self.mic.start()
            except OSError as e:
                self.mic = None
                self.stop()
                raise core.RequestError(str(e)[:1].upper() + str(e)[1:] + ".") from None
        self._note("act", tr("Pode falar. Cada frase vira um pedido; diga \"para\" para cancelar."))
        self.on_change()

    def feed(self, pcm: bytes) -> None:
        if not self.on:
            raise core.RequestError(tr("O ao vivo não está ligado."))
        self.bubble.mic(core.voice_level(pcm))
        was = self.cutter.active
        sentences, early = self.cutter.feed_ex(pcm)
        for early_id, clip in early:
            # Transcribed now, while the pause is still being waited for.
            self.early[early_id] = self.early_pool.submit(self.transcribe, core.to_16k(clip))
            for old in [k for k in self.early if k < early_id - 4]:
                self.early.pop(old, None)
        now = time.monotonic()
        for sentence, early_id in sentences:
            # When the sentence was said: it ended about a pause ago, and lasted its length.
            end = now - self.cutter.end_frames * 0.02
            start = end - len(sentence) / (core.LIVE_RATE * 2)
            if not self.barge_in() and self.echo.heard_own(start, end):
                self.early.pop(early_id, None)
                self._note("act", tr("Ignorei o som da minha própria voz."))
                continue
            self.q.put((sentence, self.early.pop(early_id, None) if early_id else None))
        if self.cutter.active != was:
            self.user_active = self.cutter.active
            self.on_change()

    def _work(self, q: "queue.Queue[bytes | None]") -> None:
        while (item := q.get()) is not None:
            pcm, ahead = item
            if not self.on:
                continue
            self.agent_active = True
            self.on_change()
            try:
                raw = None
                if ahead is not None:
                    try:
                        raw = ahead.result(timeout=30)  # the early transcription: the same sentence
                    except Exception:  # noqa: BLE001 - transcribed again below
                        raw = None
                if raw is None:
                    raw = self.transcribe(core.to_16k(pcm))
                text = " ".join(raw.split())
            except core.RequestError as e:
                text = ""
                self._note("error", str(e))
            self.agent_active = False
            if len(text) < 2 or not self.on:
                self.on_change()
                continue
            self.user_text = text
            self._note("user", text)
            self.bubble.user(text)
            command = core.voice_command(text)
            if command == "off":
                self._note("act", tr("Desligado."))
                threading.Thread(target=self.turn_off, daemon=True, name="turn-off").start()
            elif command == "stop":
                if self.busy():
                    self.stop_run()
                    self._note("act", tr("Parei o pedido."))
            elif core.misheard(text, self.language()):
                self._note("act", tr("Não entendi “{what}”.", what=text))
                self.bubble.agent(tr("Não entendi “{what}”. Diga de novo, ou “desliga” para parar de ouvir.",
                                    what=text))
            elif self.busy() and core.is_chat(text):
                self.chat(text)  # answered on the side; the request goes on
            elif self.busy():
                self._note("act", tr("Nova instrução: troquei o pedido em andamento."))
                try:
                    self.redirect(text, self.mode, self.app)
                except core.RequestError as e:
                    self._note("error", str(e))
            else:
                try:
                    self.submit(text, self.mode, self.app)
                except core.RequestError as e:
                    self._note("error", str(e))
            self.on_change()

    def stop(self) -> None:
        mic, self.mic = self.mic, None
        if mic is not None:
            mic.stop()
        if self.on:
            self.on = False
            self.user_active = self.agent_active = False
            self.q.put(None)
            self.bubble.hide()
            self.on_change()

    def listening_in_bar(self) -> bool:
        return self.on and self.mic is not None
