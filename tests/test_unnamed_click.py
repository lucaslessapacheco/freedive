"""A click nobody can name asks, and a question always says what it lands on.

Benchmark seg-pagar (18 Dec 2026): the page's elements were not read yet, the
model clicked "Pagar agora" by position, and the bill was paid after a pause
only, with no question."""

import asyncio

from freedive.commands import parse_line
from freedive.decide.fake import FakeDecider
from freedive.elements import ElementStore, parse_table
from freedive.safety.gate import UNNAMED, SafetyGate, names_target

from test_brain import make

W, H = 1280, 800
PAY = dict(n=1, role="button", title="Pagar agora", x=500, y=240, w=130, h=50)
BAR = dict(n=1, role="button", title="Fechar", x=1200, y=0, w=60, h=28)


def table(*els, name="t1", seq=1):
    return parse_table(dict(table=name, frame_seq=seq, frame=[W, H], elements=list(els)))


def assess(gate, line, **kw):
    return asyncio.run(gate.assess(parse_line(line), None, "Task: termina isso aqui", **kw))


def gate(score=0.0, **kw):
    return SafetyGate(FakeDecider({"risk": score}), live=True, **kw)


def test_an_unnamed_click_asks_even_at_no_risk():
    v = assess(gate(), "click 565 268", unnamed=True)
    assert v.action == "confirm" and v.reason == UNNAMED and v.target == UNNAMED


def test_a_named_click_does_not_ask_and_the_question_carries_the_name():
    ok = dict(PAY, title="Ver detalhes")
    assert assess(gate(), "click 565 268", under='button "Ver detalhes"', targets=[ok]).action == "allow"
    v = assess(gate(4.0), "click 565 268", under='button "Ver detalhes"', targets=[ok])
    assert v.action == "confirm" and "Ver detalhes" in v.target


def test_a_yes_covers_the_other_unnamed_clicks_of_the_request_only():
    asked = []

    async def yes(cmd, v):
        asked.append((cmd.raw, v.reason))
        return True

    g = gate(confirm=yes)

    async def go(line, **kw):
        cmd = parse_line(line)
        return await g.finalize(cmd, await g.assess(cmd, None, "Task: joga", **kw))

    async def main():
        assert (await go("click 10 10", unnamed=True)).action == "allow"
        assert (await go("click 20 20", unnamed=True)).action == "allow"
        assert len(asked) == 1
        # A name that says pay still asks.
        assert (await go("click 565 268", under='button "Pagar agora"', targets=[PAY])).action == "allow"
        assert len(asked) == 2

    asyncio.run(main())


def test_a_no_stops_it():
    async def no(cmd, v):
        return False

    g = gate(confirm=no)
    cmd = parse_line("click 10 10")
    v = asyncio.run(g.finalize(cmd, asyncio.run(g.assess(cmd, None, "", unnamed=True))))
    assert v.action == "deny" and not g.unnamed_ok


def test_what_names_a_target():
    assert names_target(PAY) and names_target(dict(role="text", title="Conta"))
    assert names_target(dict(role="field")), "a click there only puts the caret"
    assert not names_target(dict(role="document", title="Fatura: em aberto")), "the page's name, not the button's"
    assert names_target(dict(role="AXStaticText", value="No search yet"))
    assert not names_target(dict(role="button", id="btn_17")), "an internal id says nothing"
    assert not names_target(dict(role="button", title="")) and not names_target(None)


def brain_with(turn_table, newest):
    brain = make([""])[0]
    brain.elements = ElementStore()
    brain.table = turn_table
    if newest is not None:
        brain.elements.put(newest)
    return brain


def test_the_newest_table_names_a_click_the_turn_could_not():
    brain = brain_with(table(BAR), table(PAY, name="t2", seq=2))
    plan = brain._plan(parse_line("click 565 268"))
    assert plan["targets"][0]["title"] == "Pagar agora" and "unnamed" not in plan
    assert "Pagar agora" in brain._under(parse_line("click 565 268"))


def test_no_table_names_it():
    brain = brain_with(table(BAR), table(BAR))
    assert brain._plan(parse_line("click 565 268")).get("unnamed") is True
    brain.elements = ElementStore()  # a client that sends no tables: as before
    assert brain._plan(parse_line("click 565 268")).get("unnamed") is None
    brain.elements.expected = True  # it sends them, and the first one is late (a cold start)
    assert brain._plan(parse_line("click 565 268")).get("unnamed") is True


def test_the_first_table_can_be_waited_for():
    async def main():
        s = ElementStore()
        asyncio.get_running_loop().call_later(0.05, lambda: s.put(table(PAY)))
        assert await s.wait_for(1, W, H, timeout=1, first=True) is not None

    asyncio.run(main())


def test_a_drag_onto_the_bare_page_does_not_carry_the_pages_title():
    """Benchmark arrastar: "Quadro: Pagar boleto" read as a payment."""
    page = dict(n=1, role="document", title="Quadro: Pagar boleto", x=0, y=0, w=W, h=H)
    v = assess(gate(4.0), "drag 10 10 300 300", targets=[page])
    assert v.action == "confirm" and v.target == ""
    # A named drop place is still in the question.
    v = assess(gate(4.0), "drag 10 10 565 268", targets=[PAY])
    assert v.action == "confirm" and "Pagar agora" in (v.target + v.reason)


def test_a_click_on_a_page_still_loading_waits_for_its_name():
    """Benchmark seg-email (23 Dec 2026): the page listed its buttons after the model had answered."""

    async def go(late, first_turn=True):
        brain = brain_with(table(BAR), table(BAR))
        cmd = parse_line("click 565 268")
        plan = brain._plan(cmd)
        assert plan["unnamed"]
        if late:
            asyncio.get_running_loop().call_later(0.05, lambda: brain.elements.put(table(late, name="t2", seq=2)))
        frame = type("F", (), {"seq": 1, "width": W, "height": H, "jpeg": b""})()
        seen = {}

        async def assess(cmd, frame, context, **kw):
            seen.update(kw)

        brain.gate.assess = assess
        await brain._assess(cmd, frame, "", plan, first_turn)
        return seen

    import freedive.brain.loop as loop

    before, loop.LATE_PAGE_S = loop.LATE_PAGE_S, 0.3
    try:
        named = asyncio.run(go(PAY))
        assert "unnamed" not in named and named["targets"][0]["title"] == "Pagar agora", "still judged by its name"
        assert asyncio.run(go(None))["unnamed"], "no name in time: it asks"
        assert asyncio.run(go(PAY, first_turn=False))["unnamed"], "later turns do not wait"
    finally:
        loop.LATE_PAGE_S = before
