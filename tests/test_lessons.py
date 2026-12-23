"""A task shown once, repeated on a synthetic app: no screen, no input, no model service."""

import asyncio

import pytest

from freedive.commands import Command, parse_line
from freedive.providers.fake import FakeProvider
from freedive.tasks.lessons import MAX_STEPS, Lesson, Step
from test_protocol_spec import envelope, errors
from test_routine_steps import table
from test_routines import app

NAME = dict(n=1, role="field", title="Nome", x=4, y=10, w=80, h=16)
SAVE = dict(n=2, role="button", title="Salvar", x=90, y=10, w=30, h=16)
PAY = dict(n=3, role="button", title="Pagar agora", x=90, y=60, w=30, h=16)


def step(action="press", el=SAVE, **more):
    d = dict(action=action, app="erp", window="Cadastro", **more)
    if el:
        at = [(el["x"] + el["w"] / 2) / 128, (el["y"] + el["h"] / 2) / 96]
        d.update(role=el["role"], title=el["title"], at=at)
    return d


def lesson(*steps, name="cadastrar cliente"):
    return dict(name=name, steps=list(steps))


FORM = lesson(step("type", NAME, value='Ana "A" Lima'), step())


def test_lines_name_the_live_control_whatever_its_number_and_place():
    live = table(dict(NAME, n=8, y=40), dict(SAVE, n=5, x=10))
    lines = [s.line(live) for s in Lesson.read(FORM).steps]
    assert lines == ['type #8 "Ana \\"A\\" Lima"', "press #5"]
    cmds = [parse_line(x, width=128, height=96, elements=live) for x in lines]
    assert all(isinstance(c, Command) for c in cmds) and cmds[0].args["text"] == 'Ana "A" Lima'
    assert Step.read(step("double")).line(live) == "double 25 18"
    assert Step.read(step("right")).line(live) == "click 25 18 right"
    assert Step.read(step("key", None, value="control+s")).line(live) == "press control+s"
    assert Step.read(step("scroll", None, ticks=-3, at=[0.5, 0.5])).line(live) == "scroll 64 48 0 120"


def test_two_controls_with_the_name_need_the_place_and_never_a_guess():
    s = Step.read(step())
    twin = dict(SAVE, n=9, y=70)
    assert s.line(table(SAVE, twin)) == "press #2"  # one is where it was
    assert s.line(table(dict(SAVE, y=40), twin)) is None  # neither is
    assert s.line(table(dict(SAVE, enabled=False))) is None
    assert s.line(table(dict(SAVE, y=40), truncated=True)) is None  # there may be another one off the list


def test_a_count_in_the_name_may_change_but_a_number_may_not():
    inbox = Step.read(step(el=dict(SAVE, title="Entrada (3)")))
    assert inbox.line(table(dict(SAVE, title="Entrada (12)"))) == "press #2"
    bill = Step.read(step(el=dict(SAVE, title="Fatura 102")))
    assert bill.line(table(dict(SAVE, title="Fatura 103"))) is None


@pytest.mark.parametrize(
    "bad",
    [
        {},
        lesson(),
        dict(FORM, extra=1),
        lesson(*[step()] * (MAX_STEPS + 1)),
        lesson(dict(action="open")),
        lesson(dict(action="press")),
        lesson(step("key", None, value='s"\npress return')),
        lesson(step(at=[2, 0]) if False else dict(step(), at=[2, 0])),
        lesson(step("scroll", None, ticks=10**6)),
        lesson(step("type", NAME, value="x" * 2001)),
    ],
)
def test_a_malformed_lesson_is_refused(bad):
    with pytest.raises(ValueError):
        Lesson.read(bad)


def test_the_protocol_takes_a_lesson():
    assert not errors(envelope("input.text.append", {"text": "x", "lesson": FORM}))
    assert errors(envelope("input.text.append", {"text": "x", "lesson": lesson(dict(action="run"))}))


def frames(*screens):
    """What the app shows after each command."""
    todo = list(screens)

    def after(client):
        if todo:
            client.frame(*todo.pop(0))
        return after if todo else None

    return after


def run(tmp_path, monkeypatch, go, planner=None):
    async def main():
        async with app(tmp_path, monkeypatch, mode="background", enabled=False) as client:
            if planner:
                monkeypatch.setattr("freedive.server.session.get_provider", lambda *_: planner)
            await go(client)

    monkeypatch.setattr("freedive.server.lessons.FIND_S", 0.3)
    asyncio.run(main())


def test_it_repeats_without_the_model(tmp_path, monkeypatch):
    async def go(client):
        client.frame(NAME, SAVE)
        client.after = frames((NAME, dict(SAVE, n=7)), (PAY,))
        done = await client.ask("cadastrar cliente", lesson=FORM)
        assert done["state"] == "done"
        assert client.lines == ['type #1 "Ana \\"A\\" Lima"', "press #7"]

    run(tmp_path, monkeypatch, go)  # building a planner fails the test


def test_the_model_does_only_the_step_that_changed(tmp_path, monkeypatch):
    planner = FakeProvider(script=['press #4\ndone "ok"\n'])

    async def go(client):
        saved = dict(SAVE, n=4, title="Gravar cadastro")
        client.frame(NAME, saved)
        client.after = frames((NAME, saved), (NAME, SAVE), (NAME, SAVE), (NAME,))
        done = await client.ask("cadastrar cliente", lesson=lesson(*FORM["steps"], step()))
        assert done["state"] == "done"
        assert [x for x in client.lines if not x.startswith("done")][1:] == ["press #4", "press #2"]
        assert len(planner.calls) == 2  # the step, and one look to confirm it

    run(tmp_path, monkeypatch, go, planner)


def test_it_stops_when_the_model_says_the_step_cannot_be_done(tmp_path, monkeypatch):
    planner = FakeProvider(script=['done "CANNOT: the page is the login page"\n'] * 3)

    async def go(client):
        client.frame(PAY)
        await client.ask("cadastrar cliente", lesson=FORM)
        assert not [x for x in client.lines if not x.startswith("done")]
        assert "step 1 of 2" in client.data("error")[-1]["message"]

    run(tmp_path, monkeypatch, go, planner)


def test_paying_is_still_a_question_and_a_no_ends_it(tmp_path, monkeypatch):
    async def go(client):
        client.approve = False
        client.frame(PAY, SAVE)
        await client.ask("pagar", lesson=lesson(step(el=PAY), step()))
        assert client.lines == []
        assert "Pagar agora" in client.data("confirm.request")[0]["summary"]

    run(tmp_path, monkeypatch, go)


def test_a_failure_that_may_have_reached_the_app_is_not_tried_again(tmp_path, monkeypatch):
    async def go(client):
        client.frame(NAME, SAVE)
        client.reply = {"ok": False, "error": "timeout"}
        await client.ask("salvar", lesson=lesson(step(), step()))
        assert client.lines == ["press #2"]

    run(tmp_path, monkeypatch, go)


def test_dry_run_and_guide_refuse_a_lesson(tmp_path, monkeypatch):
    async def main():
        async with app(tmp_path, monkeypatch) as client:
            with pytest.raises(ValueError, match="acting mode"):
                await client.session.start("x", user=True, lesson=Lesson.read(FORM))

    asyncio.run(main())
