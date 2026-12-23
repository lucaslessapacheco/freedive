"""Routines taught by doing them once (app/lessons.py, app/app_lessons.py)."""

import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import freedive_core as core  # noqa: E402
import lessons  # noqa: E402

SAVE = {"action": "press", "app": "erp", "role": "button", "title": "Salvar", "at": [0.5, 0.5]}
NAME = {"action": "type", "app": "erp", "role": "field", "title": "Nome", "value": "Ana"}
PASSWORD = {"action": "yours", "app": "erp", "role": "field", "title": "Senha"}


def test_which_requests_teach_end_and_go_on():
    for text in ("aprende a rotina Fechamento", "vou te ensinar a rotina fechamento", "Olha como eu faço o fechamento",
                 "watch me do the fechamento", "learn the routine fechamento"):
        assert lessons.teaches(text) == "fechamento", text
    for text in ("aprende inglês comigo", "olha o meu email", "ensina como fazer bolo", "roda a rotina fechamento"):
        assert lessons.teaches(text) == "", text
    assert lessons.ends("Pronto!") and lessons.ends("that's it") and not lessons.ends("pronto para enviar o email")
    assert lessons.goes_on("continua") and not lessons.goes_on("continua o texto do email")


def test_a_password_step_never_keeps_a_value():
    steps: list = []
    lessons.recorded("taught", NAME, steps)
    lessons.recorded("yours", {"action": "unclear", "title": "Senha", "value": "leaked"}, steps)
    lessons.recorded("taught", {"action": "run", "value": "x"}, steps)
    assert [s["action"] for s in steps] == ["type", "yours"] and "leaked" not in json.dumps(steps)


def test_the_file_is_read_carefully_and_parts_stop_at_passwords():
    good = {"steps": [NAME, PASSWORD, SAVE], "approved": "x"}
    assert lessons.clean({"Fechamento": good, "ruim": {"steps": [{"action": "run"}]}, "vazia": {"steps": []}, "n": 3}) \
        == {"fechamento": good}
    assert lessons.clean([1]) == {}
    assert lessons.parts([NAME, PASSWORD, SAVE]) == [(0, [NAME]), (2, [SAVE])]
    assert lessons.parts([PASSWORD, SAVE]) == [(0, []), (1, [SAVE])]
    esc = {"action": "key", "value": "escape"}
    assert lessons.without_escapes([SAVE, esc, esc]) == [SAVE]
    assert lessons.without_escapes([esc, SAVE]) == [esc, SAVE]


def test_only_the_approved_controls_pass():
    assert lessons.approved_before('press #4 (button "Salvar")', [SAVE])
    assert not lessons.approved_before('press #4 (button "Excluir")', [SAVE])
    assert not lessons.approved_before("click 10 20", [SAVE])
    assert lessons.fingerprint([SAVE]) != lessons.fingerprint([dict(SAVE, title="Excluir")])


class Bubble:
    def __getattr__(self, _):
        return lambda *a, **k: None


@pytest.fixture
def fd(tmp_path, monkeypatch):
    import app_lessons as A

    monkeypatch.setattr(A, "LESSONS", tmp_path / "lessons.json")
    monkeypatch.setattr(A, "LESSON_RUN", tmp_path / "run.json")
    monkeypatch.setattr(A, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(A.osapi, "find_app_window", lambda *_: None)

    class App(A.Lessons):
        def __init__(self):
            self.lock, self.bubble, self.runs, self.notes, self.sent = threading.RLock(), Bubble(), [], [], []
            self.asks, self.ask_writers, self.routine_running, self.drive_consent = {}, {}, False, True
            self.settings = core.Settings()
            self.load_lessons()

        def bump(self): ...
        def running(self): return False

        def _note(self, text, reply, title=""):
            self.notes.append(reply)

        def start_run(self, text, mode, app, from_live=False, lesson=None):
            self.sent.append(json.loads(Path(lesson).read_text(encoding="utf-8")))
            self.runs.append(type("R", (), {"status": "done"}))

    a = App()
    a.lessons = {"fechamento": {"steps": [NAME, PASSWORD, SAVE], "approved": ""}}
    return a


def settle(fd):
    end = time.time() + 3
    while fd.routine_running and time.time() < end:
        time.sleep(0.01)
    assert not fd.routine_running


def test_it_asks_once_stops_at_the_password_and_goes_on(fd, tmp_path):
    fd.run_lesson("fechamento", "drive", None)
    assert not fd.sent and len(fd.asks) == 1
    (ident, writer), = fd.ask_writers.items()
    assert "Ana" in fd.asks[ident]["summary"]
    writer(core.frame_answer(ident, True))
    settle(fd)
    assert [s["title"] for s in fd.sent[0]["steps"]] == ["Nome"]
    assert fd.lesson_wait and not (tmp_path / "run.json").exists()
    assert fd.lesson_command("continua", "drive", None)
    settle(fd)
    assert [s["title"] for s in fd.sent[1]["steps"]] == ["Salvar"]
    fd.asks.clear()
    fd.run_lesson("fechamento", "drive", None)
    settle(fd)
    assert not fd.asks and len(fd.sent) == 3
    fd.load_lessons()
    assert fd.lessons["fechamento"]["approved"], "kept on disk"


def test_a_no_runs_nothing_and_the_scheduler_never_runs_unapproved(fd):
    fd.run_lesson("fechamento", "drive", None)
    (ident, writer), = fd.ask_writers.items()
    writer(core.frame_answer(ident, False))
    fd.run_lesson("fechamento", "drive", None, asked=False)
    fd.run_lesson("fechamento", "dry-run", None)
    settle(fd)
    assert not fd.sent and not fd.lessons["fechamento"]["approved"]
    fd.lessons["fechamento"]["steps"].append(dict(SAVE, app="excel"))
    with pytest.raises(core.RequestError):
        fd.run_lesson("fechamento", "background", "erp")


def test_the_third_time_in_two_weeks_suggests_a_routine_and_a_no_is_kept():
    day = 86400
    r: dict = {}
    for t in (0, day):
        r = lessons.count(r, "Baixa o relatório  de vendas", t)
    assert lessons.suggested(r, set()) is None
    assert lessons.suggested(lessons.count(r, "baixa o relatorio de vendas!", 30 * day), set()) is None, "too far apart"
    r = lessons.count(r, "baixa o relatório de vendas", 2 * day)
    got = lessons.suggested(r, set())
    assert got["name"] == "baixa o relatorio de vendas" and lessons.suggested(r, {got["name"]}) is None
    r[got["key"]]["no"] = True
    r = lessons.count(r, "baixa o relatório de vendas", 3 * day)
    assert lessons.suggested(r, set()) is None
    assert lessons.count("bad", "x", 0)["x"]["at"] == [0] and lessons.suggested({"a": 3}, set()) is None


def test_only_requests_that_did_something_count(fd):
    from app_run import Run

    did = Run(1, "abre o relatório", "drive", None, status="done", steps=[["act", "x"]])
    fd.count_repeat(did)
    for other in (dict(status="error"), dict(mode="dry-run"), dict(steps=[["say", "oi"]])):
        fd.count_repeat(Run(**{**did.__dict__, "text": "outro", **other}))
    assert list(fd.settings.repeats) == ["abre o relatorio"]
    fd.settings.memory_on = False
    fd.count_repeat(did)
    assert len(fd.settings.repeats["abre o relatorio"]["at"]) == 1
