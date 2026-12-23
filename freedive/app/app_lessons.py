"""Teaching a routine by doing it once, and running it (mixed into FreeDive)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import freedive_core as core
from i18n import tr
import lessons

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from app_paths import CLIENT, LESSON_RUN, LESSONS, SETTINGS, TITLE

TEACH_MAX_S = 30 * 60  # a lesson left on by mistake ends by itself


class Lessons:
    def load_lessons(self) -> None:
        try:
            saved = json.loads(LESSONS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.lessons = lessons.clean(saved)
        self.teaching: dict | None = None  # {"name", "steps", "proc"} while the user shows a task
        self.lesson_steps: list[dict] | None = None  # the approved steps of the lesson running now
        self.lesson_wait: tuple | None = None  # stopped at a password: what "continua" runs

    def save_lessons(self) -> None:
        LESSONS.parent.mkdir(parents=True, exist_ok=True)
        tmp = LESSONS.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.lessons, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, LESSONS)

    def lessons_state(self) -> dict:
        t = self.teaching
        return {
            "can": sys.platform == "win32",
            "teaching": {"name": t["name"], "steps": [lessons.describe(s) for s in t["steps"][-6:]], "n": len(t["steps"])}
            if t else None,
            "suggest": lessons.suggested(self.settings.repeats, {*self.lessons, *self.settings.routines}),
            "waiting": self.lesson_wait[0] if self.lesson_wait else None,
            "saved": [{"name": n, "steps": [lessons.describe(s) for s in v["steps"]], "apps": lessons.apps(v["steps"])}
                      for n, v in self.lessons.items()],
        }

    # ------------------------------------------------------------ teaching

    def lesson_command(self, text: str, mode: str, app: str | None) -> bool:
        """Requests about lessons: start, end, go on after a password. False: not one."""
        if self.teaching is not None:
            if lessons.ends(text):
                self.teach_stop()
                return True
            raise core.RequestError(tr("Estou olhando você fazer. Diga “pronto” quando acabar."))
        if self.lesson_wait is not None and lessons.goes_on(text):
            name, steps, at, was_mode, was_app = self.lesson_wait
            self.lesson_wait = None
            self._start_lesson(name, steps, at, was_mode, was_app)
            return True
        if name := lessons.teaches(text):
            self.teach_start(name)
            return True
        return False

    def teach_start(self, name: str) -> None:
        name = lessons.name_of(name)
        if not name:
            raise core.RequestError(tr("Dê um nome para a rotina."))
        if sys.platform != "win32":
            raise core.RequestError(tr("Ensinar fazendo ainda só funciona no Windows. Aqui, use “grava a rotina” e "
                                      "faça os pedidos."))
        if self.running() or self.routine_running or self.live.running():
            raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
        if not CLIENT.exists():
            raise core.RequestError(tr("Não achei o cliente do FreeDive. Rode o instalador de novo."))
        with self.lock:
            if self.teaching is not None:
                raise core.RequestError(tr("Estou olhando você fazer. Diga “pronto” quando acabar."))
            if name not in self.lessons and len(self.lessons) >= lessons.MAX_ROUTINES:
                raise core.RequestError(tr("Já são {MAX_ROUTINES} rotinas: apague uma antes.",
                                          MAX_ROUTINES=lessons.MAX_ROUTINES))
            proc = subprocess.Popen([str(CLIENT), "--teach"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, **osapi.POPEN)
            osapi.kill_child_with_me(proc)
            self.teaching = {"name": name, "steps": [], "proc": proc}
        threading.Thread(target=self._watch, args=(self.teaching,), daemon=True, name="teach").start()
        threading.Timer(TEACH_MAX_S, self._teach_over, args=(self.teaching,)).start()
        if hwnd := osapi.find_app_window(TITLE):
            osapi.minimize(hwnd)
        self._note(tr("aprende a rotina {name}", name=name),
                   tr("Pode fazer: estou olhando os cliques e o que você escreve. Senhas eu não leio. Diga “pronto” "
                      "ou aperte Esc duas vezes no fim."))
        self.bubble.state("working", tr("Olhando você fazer: {name}", name=name))

    def _teach_over(self, lesson: dict) -> None:
        if self.teaching is lesson:
            self.teach_stop()

    def teach_stop(self) -> None:
        """Close the recorder's stdin: it says what was still being typed and ends."""
        t = self.teaching
        if t is None:
            raise core.RequestError(tr("Nenhuma rotina está sendo gravada."))
        try:
            t["proc"].stdin.close()
        except OSError:
            pass

    def _watch(self, t: dict) -> None:
        steps, escaped, started = t["steps"], False, False
        for raw in t["proc"].stdout:
            line = raw.decode("utf-8", "replace").strip()
            kind, _, rest = line.partition(" ")
            if line == "teaching":
                started = True
            elif line == "esc-twice":
                escaped = True
                steps[:] = lessons.without_escapes(steps)
            elif kind in ("taught", lessons.YOURS):
                try:
                    lessons.recorded(kind, json.loads(rest), steps)
                except ValueError:
                    continue
                if not escaped or steps[-1].get("value") != "escape":
                    self.bubble.state("working", lessons.describe(steps[-1]))
                self.bump()
        t["proc"].wait()
        if escaped:
            steps[:] = lessons.without_escapes(steps)
        name = t["name"]
        with self.lock:
            self.teaching = None
            if steps:
                self.lessons[name] = {"steps": list(steps), "approved": ""}
                if self.settings.routines.pop(name, None) is not None:  # one routine per name
                    core.save_settings(SETTINGS, self.settings)
                self.save_lessons()
        said = tr("aprende a rotina {name}", name=name)
        if not started:
            self._note(said, tr("Não consegui olhar a tela. Tente de novo."))
        elif not steps:
            self._note(said, tr("A rotina “{name}” ficou vazia; não salvei.", name=name))
        else:
            self._note(said, tr("Aprendi “{name}”: {n} passo{s}. Diga “roda a rotina {name}” para eu repetir.",
                               name=name, n=len(steps), s="s" if len(steps) != 1 else ""))

    def count_repeat(self, run) -> None:
        """A request that worked and did something on the screen: the third time, the window offers a routine."""
        if self.settings.memory_on and not self.routine_running and run.status == "done" and run.mode != "dry-run" \
                and any(s[0] == "act" for s in run.steps):
            with self.lock:
                self.settings.repeats = lessons.count(self.settings.repeats, run.text, time.time())
                core.save_settings(SETTINGS, self.settings)

    def suggestion(self, key: str, accept: bool) -> None:
        """The answer to the offer: save the request as a routine, or never offer it again."""
        with self.lock:
            r = self.settings.repeats.get(key)
            if not isinstance(r, dict):
                raise core.RequestError(tr("Essa sugestão não existe mais."))
            if not accept:
                r["no"] = True
                core.save_settings(SETTINGS, self.settings)
        if accept:
            self._save_routine(lessons.name_of(key), [r["text"]])
        self.bump()

    def lesson_delete(self, name: str) -> bool:
        with self.lock:
            if self.lessons.pop(name, None) is None:
                return False
            self.settings.schedules.pop(name, None)
            self.save_lessons()
        self.bump()
        return True

    # ------------------------------------------------------------ running

    def run_lesson(self, name: str, mode: str, app: str | None, text: str = "", asked: bool = True) -> None:
        """Repeat a taught routine. Dry run and Guide only say the steps. The
        first time, and whenever its steps change, the user approves the whole
        list; `asked` False (the scheduler) never asks: not approved, not run."""
        steps = self.lessons[name]["steps"]
        text = text or tr("roda a rotina {name}", name=name)
        if mode not in ("drive", "background"):
            listed = "; ".join(f"{i}. {lessons.describe(s)}" for i, s in enumerate(steps, 1))
            self._note(text, tr("Eu faria isto: {steps}. Nada foi tocado. Escolha Tela toda para repetir de verdade.",
                               steps=listed), title=tr("Simulação"))
            return
        if mode == "drive" and not self.drive_consent:
            raise core.ConsentNeeded(tr("Permita o modo Tela toda primeiro."))
        if mode == "background" and len(lessons.apps(steps)) > 1:
            raise core.RequestError(tr("Essa rotina usa mais de um app: rode no modo Tela toda."))
        if self.lessons[name]["approved"] == lessons.fingerprint(steps):
            self._start_lesson(name, steps, 0, mode, app)
            return
        if not asked:
            self._note(text, tr("Não rodei “{name}”: rode uma vez e aprove antes de deixar no horário.", name=name))
            return
        self._ask_lesson(name, steps, mode, app)

    def _ask_lesson(self, name: str, steps: list[dict], mode: str, app: str | None) -> None:
        ident = f"lesson-{time.time_ns()}"

        def answered(data: bytes) -> None:
            if data != core.frame_answer(ident, True):
                return
            with self.lock:
                saved = self.lessons.get(name)
                if saved is None or saved["steps"] != steps:
                    raise core.RequestError(tr("Essa rotina mudou: peça de novo."))
                saved["approved"] = lessons.fingerprint(steps)
                self.save_lessons()
            self._start_lesson(name, steps, 0, mode, app)

        listed = "; ".join(f"{i}. {lessons.describe(s)}" for i, s in enumerate(steps, 1))
        summary = tr("Repetir “{name}” sem perguntar de novo: {steps}. Pagamentos e senhas eu sempre pergunto.",
                     name=name, steps=listed)
        with self.lock:
            self.asks[ident] = {"id": ident, "summary": summary, "say": tr("Repetir “{name}”?", name=name), "deadline": time.time() + 120}
            self.ask_writers[ident] = answered
        self.bubble.agent(tr("Confira os passos de “{name}” na janela do FreeDive e aprove uma vez.", name=name))
        if hwnd := osapi.find_app_window(TITLE):
            osapi.restore_quietly(hwnd)
        self.bump()

    def _start_lesson(self, name: str, steps: list[dict], start: int, mode: str, app: str | None) -> None:
        """Run from step `start` to the next password, or to the end."""
        with self.lock:
            if self.running() or self.routine_running:
                raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
            self.routine_running = True
        threading.Thread(target=self._lesson_work, args=(name, steps, start, mode, app), daemon=True,
                         name="lesson").start()

    def _lesson_work(self, name: str, steps: list[dict], start: int, mode: str, app: str | None) -> None:
        text = tr("roda a rotina {name}", name=name)
        try:
            part = next((p for at, p in lessons.parts(steps) if at == start), [])
            if part:
                LESSON_RUN.parent.mkdir(parents=True, exist_ok=True)
                LESSON_RUN.write_text(json.dumps({"name": name, "steps": part}, ensure_ascii=False), encoding="utf-8")
                before = len(self.runs)
                self.lesson_steps = steps
                try:
                    self.start_run(text, mode, app, from_live=True, lesson=str(LESSON_RUN))
                except core.RequestError as e:
                    self._note(text, tr("A rotina “{name}” não começou: {e}", name=name, e=e))
                    return
                while self.running():
                    time.sleep(0.2)
                if len(self.runs) <= before or self.runs[-1].status != "done":
                    return  # its own line in the history says why
            end = start + len(part)
            if end < len(steps):  # a password field: the user's turn
                self.lesson_wait = (name, steps, end + 1, mode, app)
                self._note(text, tr("Agora é com você: digite a senha e diga “continua”."))
                self.bubble.state("waiting", tr("Esperando você"))
        finally:
            self.lesson_steps = None
            self.routine_running = False
            LESSON_RUN.unlink(missing_ok=True)  # it can hold what the user typed
            self.bump()
