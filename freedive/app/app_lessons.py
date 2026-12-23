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
import sheet

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from app_paths import CLIENT, LESSON_RUN, LESSONS, SETTINGS, TITLE

MAX_ROW_FAILURES = 3  # lines failing in a row before a spreadsheet stops: the app is not where it should be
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
        self.sheet: dict | None = None  # the spreadsheet loaded: its lines, columns and each line's result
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
            "sheet": self._sheet_state(),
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
        def approved() -> None:
            with self.lock:
                saved = self.lessons.get(name)
                if saved is None or saved["steps"] != steps:
                    raise core.RequestError(tr("Essa rotina mudou: peça de novo."))
                saved["approved"] = lessons.fingerprint(steps)
                self.save_lessons()
            self._start_lesson(name, steps, 0, mode, app)

        listed = "; ".join(f"{i}. {lessons.describe(s)}" for i, s in enumerate(steps, 1))
        self._ask_whole(tr("Repetir “{name}” sem perguntar de novo: {steps}. Pagamentos e senhas eu sempre pergunto.",
                           name=name, steps=listed), name, approved)

    def _ask_whole(self, summary: str, name: str, approved) -> None:
        """One question in the window for everything that follows; `approved` runs on a yes."""
        ident = f"lesson-{time.time_ns()}"

        def answered(data: bytes) -> None:
            if data == core.frame_answer(ident, True):
                approved()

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
                try:
                    run = self._play(name, text, part, mode, app)
                except core.RequestError as e:
                    self._note(text, tr("A rotina “{name}” não começou: {e}", name=name, e=e))
                    return
                if run is None or run.status != "done":
                    return  # its own line in the history says why
            end = start + len(part)
            if end < len(steps):  # a password field: the user's turn
                self.lesson_wait = (name, steps, end + 1, mode, app)
                self._note(text, tr("Agora é com você: digite a senha e diga “continua”."))
                self.bubble.state("waiting", tr("Esperando você"))
        finally:
            self.routine_running = False
            self.bump()

    def _play(self, name: str, text: str, part: list[dict], mode: str, app: str | None):
        """Repeat these steps now and wait for the end: the run, or None."""
        LESSON_RUN.parent.mkdir(parents=True, exist_ok=True)
        LESSON_RUN.write_text(json.dumps({"name": name, "steps": part}, ensure_ascii=False), encoding="utf-8")
        before = len(self.runs)
        self.lesson_steps = part
        try:
            self.start_run(text, mode, app, from_live=True, lesson=str(LESSON_RUN))
            while self.running():
                time.sleep(0.2)
        finally:
            self.lesson_steps = None
            LESSON_RUN.unlink(missing_ok=True)  # it can hold what the user typed
        return self.runs[-1] if len(self.runs) > before else None

    # ------------------------------------------------------------ once per line of a spreadsheet

    def _sheet_state(self) -> dict | None:
        s = self.sheet
        if s is None:
            return None
        done = s["results"]
        return {"id": s["id"], "name": s["name"], "file": s["file"], "headers": s["headers"], "sample": s["rows"][0],
                "total": len(s["rows"]), "columns": s["columns"], "running": s["running"],
                "ok": sum(r[0] == "ok" for r in done), "failed": sum(r[0] == "failed" for r in done),
                "tried": len(done)}

    def sheet_load(self, name: str, file: str, data: bytes) -> None:
        if name not in self.lessons:
            raise core.RequestError(tr("Não achei a rotina “{name}”.", name=name))
        steps = self.lessons[name]["steps"]
        if self.sheet is not None and self.sheet["running"]:
            raise core.RequestError(tr("Espere a planilha atual terminar, ou pare com Esc duas vezes."))
        if any(s["action"] == lessons.YOURS for s in steps):
            raise core.RequestError(tr("Essa rotina tem uma senha no meio. Entre no sistema antes e ensine só o que se "
                                      "repete em cada linha."))
        try:
            headers, rows = sheet.read(file, data)
        except sheet.SheetError as e:
            raise core.RequestError(str(e)) from None
        columns = sheet.match(steps, headers)
        if not columns:
            raise core.RequestError(tr("Essa rotina não escreve em nenhum campo: não há onde pôr a planilha."))
        self.sheet = {"id": str(time.time_ns()), "name": name, "file": file[:120], "headers": headers, "rows": rows,
                      "columns": columns, "steps": steps, "results": [], "running": False}
        self.bump()

    def sheet_close(self) -> None:
        if self.sheet is not None and self.sheet["running"]:
            raise core.RequestError(tr("Espere a planilha atual terminar, ou pare com Esc duas vezes."))
        self.sheet = None
        self.bump()

    def sheet_run(self, ident: str, picked: dict, mode: str, app: str | None) -> None:
        """Run the routine for each line not tried yet, after one yes for all of them."""
        s = self.sheet
        if s is None or s["id"] != ident or self.lessons.get(s["name"], {}).get("steps") != s["steps"]:
            raise core.RequestError(tr("Essa rotina mudou: escolha a planilha de novo."))
        if mode not in ("drive", "background"):
            raise core.RequestError(tr("Escolha Tela toda ou No app para rodar a planilha."))
        if mode == "drive" and not self.drive_consent:
            raise core.ConsentNeeded(tr("Permita o modo Tela toda primeiro."))
        if mode == "background" and not app:
            raise core.RequestError(tr("No modo No app, escolha o app em que o FreeDive pode agir."))
        if mode == "background" and len(lessons.apps(s["steps"])) > 1:
            raise core.RequestError(tr("Essa rotina usa mais de um app: rode no modo Tela toda."))
        fields = {c["step"] for c in s["columns"]}
        columns = {int(k): v for k, v in picked.items() if str(k).isdigit() and int(k) in fields
                   and type(v) is int and 0 <= v < len(s["headers"])}
        if not columns:
            raise core.RequestError(tr("Escolha pelo menos uma coluna."))
        left = len(s["rows"]) - len(s["results"])
        if not left:
            raise core.RequestError(tr("Todas as linhas já foram tentadas."))

        def approved() -> None:
            with self.lock:
                if self.sheet is not s or self.running() or self.routine_running:
                    raise core.RequestError(tr("Espere o pedido atual terminar, ou pare com Esc duas vezes."))
                self.routine_running = s["running"] = True
                self.agent_runs = False
                for c in s["columns"]:
                    c["column"] = columns.get(c["step"], -1)
            threading.Thread(target=self._sheet_work, args=(s, columns, mode, app), daemon=True, name="sheet").start()

        first = sheet.filled(s["steps"], columns, s["rows"][len(s["results"])])
        listed = "; ".join(f"{i}. {lessons.describe(x)}" for i, x in enumerate(first, 1))
        self._ask_whole(tr("Rodar “{name}” para {n} linhas de {file}. A primeira fica assim: {steps}. Pagamentos e "
                           "senhas eu sempre pergunto.",
                           name=s["name"], n=left, file=s["file"], steps=listed), s["name"], approved)

    def _sheet_work(self, s: dict, columns: dict[int, int], mode: str, app: str | None) -> None:
        name, rows, results, in_a_row, why = s["name"], s["rows"], s["results"], 0, ""
        try:
            while len(results) < len(rows):
                i = len(results)
                text = tr("{name}: linha {i} de {n}", name=name, i=i + 1, n=len(rows))
                try:
                    run = self._play(name, text, sheet.filled(s["steps"], columns, rows[i]), mode, app)
                except core.RequestError as e:
                    why = str(e)
                    break  # nothing of this line was done
                if run is not None and run.status == "done":
                    results.append(("ok", ""))
                    in_a_row = 0
                else:
                    results.append(("failed", (run.detail or run.title) if run else tr("não começou")))
                    in_a_row += 1
                self.bump()
                if run is None or run.status == "stopped":
                    why = tr("Parado")
                    break
                if in_a_row >= MAX_ROW_FAILURES:
                    why = tr("{n} linhas seguidas não terminaram", n=in_a_row)
                    break
        finally:
            s["running"] = self.routine_running = False
        ok = sum(r[0] == "ok" for r in results)
        self._note(tr("planilha {file}", file=s["file"]),
                   tr("{ok} de {n} linhas feitas em “{name}”. Sem terminar: {bad}.", ok=ok, n=len(rows), name=name,
                      bad=len(results) - ok) + (f" {why}." if why else ""))

    def sheet_report(self) -> bytes:
        s = self.sheet
        if s is None:
            raise core.RequestError(tr("Não há planilha aberta."))
        return sheet.report(s["headers"], s["rows"], list(s["results"]))
