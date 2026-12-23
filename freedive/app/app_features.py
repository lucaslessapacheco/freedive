"""What FreeDive does without the model, and around a request."""

from __future__ import annotations

import json
import sys
import threading
import time

import freedive_core as core
from i18n import tr
import instant
import routines
import numbered

if sys.platform == "win32":
    import winapi as osapi
else:
    import linuxapi as osapi

from app_paths import HISTORY, HISTORY_KEEP, SETTINGS, TITLE
from app_run import Run


class Features:
    """FreeDive's instant actions, routines, before/after pictures and update check (mixed into FreeDive)."""

    def check_update(self, force: bool = False) -> None:
        """Once a day, when the user agreed: is there a newer FreeDive on GitHub?
        Only GitHub's public releases page is asked; nothing about the PC is sent
        but the request itself. Nothing is downloaded: the window offers the link."""
        s = self.settings
        if s.update_check != "on" or (not force and time.time() - s.update_checked < core.UPDATE_EVERY):
            return

        def go():
            import importlib.metadata
            import urllib.request

            try:
                req = urllib.request.Request(core.RELEASES_API, headers={"User-Agent": "FreeDive-update-check",
                                                                         "Accept": "application/vnd.github+json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    tag = str(json.loads(r.read(200_000)).get("tag_name") or "")
                current = importlib.metadata.version("freedive")
            except Exception:  # noqa: BLE001 - offline, blocked or no brain: try again tomorrow
                return
            with self.lock:
                s.update_checked = time.time()
                core.save_settings(SETTINGS, s)
                self.update = {"version": tag.lstrip("vV"), "current": current, "url": core.RELEASES_PAGE} \
                    if tag and core.newer(tag, current) else None
            self.bump()

        threading.Thread(target=go, daemon=True, name="update-check").start()

    def _note(self, text: str, reply: str, title: str = "") -> None:
        """A request FreeDive answered itself (routines): in the history and the bar."""
        with self.lock:
            self.runs.append(Run(id=len(self.runs) + 1, text=" ".join(text.split()), mode=self.settings.mode, app=None,
                                 status="done", title=title or tr("Rotina"), steps=[["say", reply]]))
        self.bubble.user(" ".join(text.split()))
        self.bubble.agent(reply)
        self.bubble.state("done")
        self.bump()

    def _routine_command(self, rc: "routines.Command", text: str, mode: str, app: str | None) -> bool:
        """Record, save, run, list or delete a routine; repeat the last request.
        False when it is not one after all (a routine not found: the model takes it)."""
        saved = self.settings.routines
        if rc.kind == "record":
            self.recording = (rc.name, [])
            self._note(text, tr("Gravando a rotina “{name}”. Faça os pedidos; diga “para de gravar” no fim.",
                               name=rc.name))
        elif rc.kind == "stop":
            if self.recording is None:
                self._note(text, tr("Nenhuma rotina está sendo gravada."))
                return True
            name, steps = self.recording
            self.recording = None
            if not steps:
                self._note(text, tr("A rotina “{name}” ficou vazia; não salvei.", name=name))
                return True
            self._save_routine(name, steps)
            self._note(text, tr("Rotina “{name}” salva com {n} passo{s}. Diga “roda a rotina {name}” para "
                               "repetir.",
                               name=name, n=len(steps), s="s" if len(steps) != 1 else ""))
        elif rc.kind == "define":
            self._save_routine(rc.name, list(rc.steps))
            self._note(text, tr("Rotina “{name}” salva: ", name=rc.name) + "; ".join(rc.steps) + ".")
        elif rc.kind == "list":
            every = {**{n: len(v) for n, v in saved.items()}, **{n: len(v["steps"]) for n, v in self.lessons.items()}}
            self._note(text, (tr("Suas rotinas: ") + "; ".join(tr("{n} ({n2} passos)", n=n, n2=k) for n, k in every.items()) + ".")
                       if every else tr("Você ainda não tem rotinas. Diga “grava a rotina” e um nome para começar."))
        elif rc.kind == "delete" and self.lesson_delete(rc.name):
            self._note(text, tr("Rotina “{name}” apagada.", name=rc.name))
        elif rc.kind == "delete":
            if rc.name not in saved:
                self._note(text, tr("Não achei a rotina “{name}”.", name=rc.name))
                return True
            with self.lock:
                del saved[rc.name]
                core.save_settings(SETTINGS, self.settings)
            self._note(text, tr("Rotina “{name}” apagada.", name=rc.name))
        elif rc.kind == "again":
            if not self._last_request:
                self._note(text, tr("Ainda não há um pedido para repetir."))
                return True
            last, last_mode, last_app = self._last_request
            self.start_run(last, last_mode, last_app, from_live=True)
        elif rc.kind == "schedule":
            if rc.name not in saved and rc.name not in self.lessons:
                self._note(text, tr("Não achei a rotina “{name}”. Crie antes: “grava a rotina {name}”.",
                                   name=rc.name))
                return True
            if mode == "drive" and not self.drive_consent:
                raise core.RequestError(tr("Aceite os termos do Tela toda na janela do FreeDive primeiro."))
            with self.lock:
                self.settings.schedules[rc.name] = {"at": rc.at, "days": list(rc.days), "mode": mode}
                core.save_settings(SETTINGS, self.settings)
            when = tr("todo dia") if len(rc.days) == 7 else tr("de segunda a sexta") if rc.days == (0, 1, 2, 3, 4) else \
                tr(["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"][rc.days[0]]) if len(rc.days) == 1 \
                else tr("nos dias escolhidos")
            self._note(text, tr("Rotina “{name}” agendada: {when} às {at}, no modo {mode}, enquanto o FreeDive "
                               "estiver aberto.",
                               name=rc.name, when=when, at=rc.at, mode=tr(core.MODES.get(mode, mode))))
        elif rc.kind == "unschedule":
            with self.lock:
                had = self.settings.schedules.pop(rc.name, None)
                core.save_settings(SETTINGS, self.settings)
            self._note(text, tr("Rotina “{name}” sem horário agora.", name=rc.name) if had else tr("A rotina “{name}” não tinha horário.",
                                                                                         name=rc.name))
        elif rc.kind == "run" and rc.name in self.lessons:
            self._last_request = (text, mode, app)
            self.run_lesson(rc.name, mode, app, text)
        elif rc.kind == "run":
            if rc.name not in saved:
                return False
            steps = list(saved[rc.name])
            self._last_request = (text, mode, app)  # "faz de novo" runs the routine again
            self.routine_running = True
            threading.Thread(target=self._run_routine, args=(rc.name, steps, mode, app), daemon=True,
                             name="routine").start()
        return True

    def _scheduler(self) -> None:
        """Runs the routines whose time has come (routines.due), while FreeDive is open."""
        import datetime

        last: dict[str, str] = {}
        while True:
            time.sleep(15)
            try:
                now = datetime.datetime.now()
                if not (self.running() or self.routine_running):
                    self.agent_runs = False
                for name in routines.due(self.settings.schedules, now, last):
                    last[name] = now.strftime("%Y-%m-%d %H:%M")
                    sch = self.settings.schedules[name]
                    steps = list(self.settings.routines.get(name, []))
                    mode = sch.get("mode", "dry-run")
                    if name in self.lessons and not (self.running() or self.routine_running or self.teaching):
                        self.run_lesson(name, mode if mode != "drive" or self.drive_consent else "dry-run", None,
                                        tr("rotina {name} (agendada)", name=name), asked=False)
                        continue
                    if not steps or self.running() or self.routine_running:
                        continue  # nothing to run, or busy: the next time it comes round
                    if mode == "drive" and not self.drive_consent:
                        mode = "dry-run"
                    self.routine_running = True
                    self._note(tr("rotina {name} (agendada)", name=name), tr("Começando a rotina “{name}” das {at}.",
                                                              name=name, at=sch["at"]))
                    threading.Thread(target=self._run_routine, args=(name, steps, mode, None), daemon=True,
                                     name="routine-scheduled").start()
            except Exception:  # noqa: BLE001 - a bad entry never stops the clock
                continue

    def _save_routine(self, name: str, steps: list[str]) -> None:
        with self.lock:
            if name not in self.settings.routines and len(self.settings.routines) >= routines.MAX_ROUTINES:
                raise core.RequestError(tr("Já são {MAX_ROUTINES} rotinas: apague uma antes.",
                                          MAX_ROUTINES=routines.MAX_ROUTINES))
            self.settings.routines[name] = steps[:routines.MAX_STEPS]
            if self.lessons.pop(name, None) is not None:  # one routine per name
                self.save_lessons()
            core.save_settings(SETTINGS, self.settings)

    def _run_routine(self, name: str, steps: list[str], mode: str, app: str | None) -> None:
        """Each step in order: instant ones at once, the others through the model;
        a step that does not finish stops the routine."""
        try:
            for i, step in enumerate(steps, 1):
                self.bubble.state("working", tr("Rotina {name}: passo {i} de {n}", name=name, i=i, n=len(steps)))
                before = len(self.runs)
                try:
                    self.start_run(step, mode, app, from_live=True)
                except core.RequestError as e:
                    self._note(step, tr("A rotina “{name}” parou no passo {i}: {e}", name=name, i=i, e=e))
                    return
                end = time.monotonic() + max(30, self.settings.seconds)
                while self.running() and time.monotonic() < end:
                    time.sleep(0.2)
                last = self.runs[-1] if len(self.runs) > before else None
                if last is None or last.status not in ("done",):
                    self._note(step, tr("A rotina “{name}” parou no passo {i}: {v}.",
                                       name=name, i=i, v=last.title if last else tr("não começou")))
                    return
            self._note(tr("rotina {name}", name=name), tr("Rotina “{name}” feita: {n} passo{s}.",
                                           name=name, n=len(steps), s="s" if len(steps) != 1 else ""))
        finally:
            self.routine_running = False

    def _numbers(self, act: "instant.Action", text: str, mode: str) -> bool:
        """\"mostra os números\", \"clica no 2\", \"esconde os números\" (numbered.py). The
        numbers are shown in any mode; a click only in Tela toda, and never on
        a control that sends, deletes or pays. False: not here (the model takes it)."""
        if not osapi.can_number():
            return False
        do = act.extra.get("do")
        if do == "hide":
            self._numbered = None
            self.bubble.badges([])
            self._note(text, tr("Números escondidos."), title=tr("Na hora"))
            return True
        if do == "show":
            if self.bar_is_open:
                self.bubble.bar_give_back()
            main = osapi.find_app_window(TITLE)
            if main and osapi.foreground() == main:
                osapi.minimize(main)
            time.sleep(0.15)
            hwnd = osapi.foreground()
            items = numbered.pick(osapi.read_controls(hwnd)) if hwnd else []
            if not items:
                self._note(text, tr("Não consegui ler os botões desta janela. Peça em palavras o que quer clicar."), title=tr("Na hora"))
                return True
            self._numbered = (hwnd, items, time.monotonic())
            self.bubble.badges([(i["n"], i["x"], i["y"]) for i in items])
            self._note(text, tr("{n} números na tela. Diga “clica no” e o número.", n=len(items)), title=tr("Na hora"))
            return True
        n = act.extra.get("n")
        got = self._numbered
        if not got or time.monotonic() - got[2] > numbered.KEEP_S:
            self._note(text, tr("Diga “mostra os números” primeiro."), title=tr("Na hora"))
            return True
        hwnd, items, _ = got
        it = next((i for i in items if i["n"] == n), None)
        if it is None:
            self._note(text, tr("Não há o número {n} agora.", n=n), title=tr("Na hora"))
            return True
        name = it.get("name") or it.get("role") or ""
        if numbered.risky(name):
            self._note(text, tr("O {n} é “{name}”: esse eu não clico por número. Clique você, ou peça em "
                               "palavras.",
                               n=n, name=name),
                       title=tr("Na hora"))
            return True
        if mode != "drive":
            self._note(text, tr("Simulação: eu clicaria no {n} ({name}). Nada foi tocado.", n=n, name=name), title=tr("Simulação"))
            return True
        if osapi.foreground() != hwnd:
            self._note(text, tr("A janela mudou: diga “mostra os números” de novo."), title=tr("Na hora"))
            return True
        try:
            osapi.click(*numbered.center(it))
        except OSError:
            return False
        self._numbered = None
        self.bubble.badges([])
        self._note(text, tr("Cliquei no {n}: {name}.", n=n, name=name) if name else tr("Cliquei no {n}.", n=n), title=tr("Feito na hora"))
        return True

    def _instant(self, act: "instant.Action", text: str, mode: str) -> bool:
        """A short, safe request done at once, with no model (instant.py): in
        Tela toda it acts on the window in front; in Simulação it only says what
        it would do. False when it cannot here (the model takes the request)."""
        if act.kind == "again":
            last = self._last_scroll
            if not last or time.monotonic() - last[1] > instant.MORE_SECONDS:
                return False
            act = instant.Action("scroll", tr("Mais um pouco"), notches=instant.SCROLL_SMALL * (1 if last[0] > 0 else -1))
        if act.kind == "numbers":
            return self._numbers(act, text, mode)
        if mode == "drive":
            if act.kind in ("keys", "scroll") and not osapi.can_instant():
                return False
            # Keys go to the app the user was in, not to FreeDive's own bar or window.
            if self.bar_is_open:
                self.bubble.bar_give_back()
            main = osapi.find_app_window(TITLE)
            if main and osapi.foreground() == main:
                osapi.minimize(main)
            time.sleep(0.12)
            try:
                if act.kind == "keys":
                    osapi.send_combo(act.keys)
                elif act.kind == "scroll":
                    osapi.wheel(act.notches)
                elif not osapi.open_target(act.target):
                    return False
            except (OSError, ValueError):
                return False
            if act.kind == "scroll":
                self._last_scroll = (act.notches, time.monotonic())
            reply = act.label
        else:
            reply = tr("Simulação: eu faria isto: {v}. Nada foi tocado.", v=act.label.lower())
        with self.lock:
            run = Run(id=len(self.runs) + 1, text=" ".join(text.split()), mode=mode, app=None, status="done",
                      title=tr("Feito na hora") if mode == "drive" else tr("Simulação"),
                      steps=[["act", act.label], ["say", reply]])
            self.runs.append(run)
            self.settings.remember(run.text)
            core.save_settings(SETTINGS, self.settings)
            if (turn := core.turn_of(run.text, run.steps, run.status)) is not None:
                self.convo = (self.convo + [dict(turn, at=time.time())])[-12:]
        self.bubble.user(run.text)
        self.bubble.agent(reply)
        self.bubble.state("done")
        self.bump()
        return True

    def _shoot(self, run: Run, which: str, delay: float = 0.0) -> None:
        """The screen as it is, kept on this PC only (data/history), for the
        history's before and after. FreeDive's own bar and pointer are left out
        of every capture. The newest HISTORY_KEEP requests keep theirs."""
        if delay:
            time.sleep(delay)
        try:
            from PIL import ImageGrab

            img = ImageGrab.grab(all_screens=True)
            img.thumbnail((1600, 1600))
            HISTORY.mkdir(parents=True, exist_ok=True)
            img.convert("RGB").save(HISTORY / f"{run.shot}-{which}.jpg", quality=70)
            old = sorted(HISTORY.glob("*.jpg"))
            for f in old[: max(0, len(old) - 2 * HISTORY_KEEP)]:
                f.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - a picture missing never stops a request
            return
        with self.lock:
            run.shots.append(which)
        self.bump()
