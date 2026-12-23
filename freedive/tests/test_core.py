"""FreeDive's decisions (freedive/app/freedive_core.py), on any OS.

    python -m pytest freedive/tests
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import freedive_core as core  # noqa: E402


def test_model_spec_defaults_and_prefixes():
    s = core.Settings(provider="anthropic")
    assert s.model_spec() == "anthropic:claude-haiku-5-5"
    s.model = "claude-sonnet-5-5"
    assert s.model_spec() == "anthropic:claude-sonnet-5-5"
    s.model = "openrouter:x/y"  # a full spec is kept as typed
    assert s.model_spec() == "openrouter:x/y"
    assert core.Settings(provider="demo").model_spec() == "fake:demo"


def test_settings_round_trip_and_bad_files(tmp_path):
    p = tmp_path / "s.json"
    s = core.Settings(provider="openai", mode="guide", seconds=90)
    s.remember("abre o bloco de notas")
    core.save_settings(p, s)
    assert core.load_settings(p) == s
    p.write_text('{"provider": "nope", "mode": "drive", "seconds": 5, "language": 3}', encoding="utf-8")
    bad = core.load_settings(p)
    assert (bad.provider, bad.mode, bad.seconds, bad.language) == ("demo", "dry-run", 180, "pt-BR")
    p.write_text("not json", encoding="utf-8")
    assert core.load_settings(p) == core.Settings()
    assert core.load_settings(tmp_path / "missing.json") == core.Settings()


def test_history_keeps_newest_first_without_repeats():
    s = core.Settings()
    for t in ["a", "b", "a", " ", "c"]:
        s.remember(t)
    assert s.history == ["c", "a", "b"]
    for i in range(30):
        s.remember(str(i))
    assert len(s.history) == 15


def test_missing_key_and_decider():
    s = core.Settings(provider="openrouter")
    assert core.missing_key(s, {}) == "OPENROUTER_API_KEY"
    assert core.missing_key(s, {"OPENROUTER_API_KEY": "k"}) is None
    assert core.missing_key(core.Settings(provider="ollama"), {}) is None
    assert core.decider_for({}) == "local"
    assert core.decider_for({"OPENAI_API_KEY": "k"}) == "openai:gpt-6-luna"
    # A model on the PC, or the Demo: the safety check stays offline even with OpenAI's key saved.
    for local in ("ollama", "demo"):
        assert core.decider_for({"OPENAI_API_KEY": "k"}, local) == "local"
        cmd = core.brain_command("py", core.Settings(provider=local), {"OPENAI_API_KEY": "k"}, 1, "runs")
        assert cmd[cmd.index("--decider") + 1] == "local"
    assert core.decider_for({"OPENAI_API_KEY": "k"}, "claude-code") == "openai:gpt-6-luna"


def test_brain_listens_on_loopback_with_the_chosen_model():
    s = core.Settings(provider="gemini", language="pt-BR")
    cmd = core.brain_command("py.exe", s, {}, 5555, "C:/runs")
    assert cmd[:5] == ["py.exe", "-B", "-m", "freedive.cli", "serve"]
    args = dict(zip(cmd[5::2], cmd[6::2]))
    assert args == {
        "--host": "127.0.0.1",
        "--port": "5555",
        "--provider": "gemini:gemini-3.1-flash-lite",
        "--decider": "local",
        "--stt-language": "pt-BR",
        "--runs-dir": "C:/runs",
    }


def test_brain_env_uses_only_saved_keys():
    base = {"PATH": "x", "OPENAI_API_KEY": "stale", "openrouter_api_key": "stale2", "HOME": "h"}
    env = core.brain_env(base, {"ANTHROPIC_API_KEY": "saved", "GEMINI_API_KEY": ""})
    assert env["ANTHROPIC_API_KEY"] == "saved"
    assert "OPENAI_API_KEY" not in env and "openrouter_api_key" not in env
    assert "GEMINI_API_KEY" not in env
    assert env["PATH"] == "x" and env["PYTHONUTF8"] == "1"


def test_client_command():
    cmd = core.client_command("fd.exe", 7, "  abre   o\nnotepad ", "background", "notepad", 60)
    assert cmd == ["fd.exe", "--brain", "ws://127.0.0.1:7/v1/session", "--text", "abre o notepad",
                   "--mode", "background", "--ask-confirm", "--private", "notepad", "--seconds", "60"]
    full = core.client_command("fd.exe", 7, "oi", "dry-run", None, 60)
    assert "--private" not in full
    with pytest.raises(core.RequestError, match="Escreva"):
        core.client_command("fd.exe", 7, "   ", "dry-run", None, 60)
    with pytest.raises(core.RequestError, match="No app"):
        core.client_command("fd.exe", 7, "oi", "background", None, 60)
    with pytest.raises(core.ConsentNeeded):
        core.client_command("fd.exe", 7, "oi", "drive", None, 60)
    drive = core.client_command("fd.exe", 7, "oi", "drive", None, 60, drive_consent=True)
    assert drive[drive.index("--mode") + 1] == "drive" and "--drive-consent" in drive
    assert "--ask-confirm" in drive
    assert "--drive-consent" not in core.client_command("fd.exe", 7, "oi", "dry-run", None, 60, drive_consent=True)
    with pytest.raises(core.RequestError):
        core.client_command("fd.exe", 7, "oi", "turbo", None, 60)


REAL_STDOUT = """session s_9877 with freedive/0.2
c_000000000001 ok=true
c_000000000002 ok=false off_target_window
c_000000000003 ok=true
say: This is a dry run. I plan every click and key, and post nothing.
"""
DISCLOSURE = "FreeDive is sharing your full screen (display 1) with the brain at ws://... until this run ends."


def test_parse_a_finished_run():
    o = core.parse_client(REAL_STDOUT, DISCLOSURE, 0)
    assert o.ok and o.done == 2 and o.failed == ["off_target_window"] and not o.stopped and o.error == ""
    text = o.summary()
    assert "dry run" in text and "2 passo(s) feito(s), 1 recusado(s)" in text


def test_parse_stops_and_errors():
    stopped = core.parse_client("stopped: Esc pressed twice\n", DISCLOSURE, 0)
    assert stopped.stopped and "Esc duas vezes" in stopped.summary()
    late = core.parse_client("", DISCLOSURE + "\ntimed out before the task ended", 1)
    assert not late.ok and "Demorou demais" in late.error
    down = core.parse_client("", "cannot reach the brain: refused", 1)
    assert "não respondeu" in down.error
    gone = core.parse_client("", 'no visible window of an app named "notepad"; start it first', 1)
    assert "janela visível" in gone.error
    other = core.parse_client("", "something new", 1)
    assert other.error == "something new"


def test_app_picker_names():
    names = ["notepad.exe", "Code.exe", "explorer.exe", "notepad.exe", "pythonw.exe", "", "chrome.exe"]
    assert core.apps_for_picker(names) == ["chrome", "Code", "notepad"]


def test_saved_port():
    assert core.saved_port("50395\n") == 50395
    for bad in ("", "abc", "80", "70000", "-1", "5 0"):
        assert core.saved_port(bad) is None


def test_describe_command():
    d = core.describe_command
    assert d('say "Vou abrir o bloco"') == ("say", "Vou abrir o bloco")
    assert d('type "leite de aveia"') == ("act", "Digitando “leite de aveia”")
    assert d('type #12 "oi"') == ("act", "Digitando “oi” no elemento #12")
    assert d('type "euro hoje\\n"') == ("act", "Digitando “euro hoje” e apertando Enter")
    assert d("click 640 360") == ("act", "Clicando na tela")
    assert d("click #4") == ("act", "Clicando no elemento #4")
    assert d("press ctrl+s") == ("act", "Tecla ctrl+s")
    assert d('open "Notepad"') == ("act", "Abrindo Notepad")
    assert d('done "lista pronta"') == ("done", "lista pronta")
    assert d("move 1 2") == ("look", "Indo até o ponto")
    assert d("inspect 0 0 10 10") is None and d("  ") is None
    assert d("zoom 2") == ("act", "zoom 2")
    assert d("circle 684 1169 26") == ("look", "Indicou na tela")
    assert d('arrow 1 2 3 4 "Cores"') == ("look", "Indicou na tela: Cores")
    assert d("clear") is None
    assert d('done "Escrevi \\"segundo teste\\" no fim"') == ("done", 'Escrevi "segundo teste" no fim')


def test_read_new_events_keeps_partial_lines(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_bytes(b'{"type":"timing","command":"click 1 2"}\n{"type":"timing","comm')
    ev, off = core.read_new_events(p, 0)
    assert ev == [{"type": "timing", "command": "click 1 2"}]
    with open(p, "ab") as f:
        f.write(b'and":"type \\"x\\""}\n{"type":"run_done","error":"timed out before the task ended"}\n')
    ev2, off2 = core.read_new_events(p, off)
    assert core.steps_from_events(ev2) == [("act", "Digitando “x”"), ("error", core.friendly("timed out before the task ended"))]
    assert core.read_new_events(p, off2) == ([], off2)
    assert core.read_new_events(tmp_path / "none", 0) == ([], 0)


def test_chatgpt_sign_in_provider():
    s = core.Settings(provider="chatgpt")
    assert s.model_spec() == "chatgpt:" and core.missing_key(s, {}) is None
    assert core.model_label(s) == "ChatGPT · CLI · modelo padrão"
    s.model = "gpt-6.1-terra"
    assert s.model_spec() == "chatgpt:gpt-6.1-terra"
    assert core.account_problem("chatgpt", {"codex": "signed-in"}) is None
    assert "não está logado" in core.account_problem("chatgpt", {"codex": "signed-out"})
    assert core.account_problem("claude-code", {"claude": "signed-in"}) is None
    assert "Claude Code não foi encontrado" in core.account_problem("claude-code", {"codex": "signed-in"})
    assert core.Settings(provider="claude-code").model_spec() == "claude-code:sonnet"
    assert core.default_provider({"claude": "signed-in"}, {}) == "claude-code"
    assert "não foi encontrado" in core.account_problem("chatgpt", {})
    assert core.account_problem("openai", {}) is None
    assert core.default_provider({"codex": "signed-in"}, {}) == "chatgpt"
    assert core.default_provider({}, {"ANTHROPIC_API_KEY": "k"}) == "anthropic"
    assert core.default_provider({"codex": "signed-out"}, {}) == "demo"


def test_theme_setting(tmp_path):
    p = tmp_path / "s.json"
    core.save_settings(p, core.Settings(theme="dark"))
    assert core.load_settings(p).theme == "dark"
    p.write_text('{"theme": "neon"}', encoding="utf-8")
    assert core.load_settings(p).theme == "system"
    assert core.Settings().theme == "system"


def test_every_provider_is_in_one_family():
    for k in core.PROVIDERS:
        assert sum(k in (f.cli, f.api) for f in core.FAMILIES) == 1, k
    assert core.family_of("claude-code").api == "anthropic"
    assert core.family_of("openai").cli == "chatgpt"


def test_effort_goes_only_to_the_chosen_cli():
    s = core.Settings(provider="claude-code", effort="high")
    env = core.brain_env({"FREEDIVE_CODEX_EFFORT": "max"}, {}, s)
    assert env["FREEDIVE_CLAUDE_EFFORT"] == "high" and "FREEDIVE_CODEX_EFFORT" not in env
    env = core.brain_env({}, {"OPENAI_API_KEY": "k"}, core.Settings(provider="openai", effort="high"))
    assert "FREEDIVE_CLAUDE_EFFORT" not in env and "FREEDIVE_CODEX_EFFORT" not in env
    assert core.brain_env({}, {}, core.Settings(provider="chatgpt"))["FREEDIVE_CODEX_EFFORT"] == "low"


def test_effort_setting_is_checked(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"effort": "ludicrous"}', encoding="utf-8")
    assert core.load_settings(p).effort == "low"
    assert "sonnet" in core.PROVIDERS["claude-code"].models


def test_denied_confirmations_are_shown():
    o = core.parse_client("c_1 ok=true \nconfirm true: type \"oi\" (the focused element is unknown)\n"
                          "confirm false: press return (send)\n", "", 0)
    assert o.done == 1 and o.failed == ["recusado pela segurança: press return (send)"]


def test_drive_terms_are_remembered(tmp_path):
    p = tmp_path / "s.json"
    core.save_settings(p, core.Settings(drive_terms=True, mode="drive"))
    s = core.load_settings(p)
    assert s.drive_terms is True and s.mode == "dry-run"


def test_voice_settings_and_audio_checks(tmp_path):
    s = core.Settings()
    assert (s.voice_engine, s.voice_model, s.speak_replies, s.send_on_release) == ("local", "parakeet:v3", False, True)
    p = tmp_path / "s.json"
    p.write_text('{"voice_engine": "cloud9", "voice_model": "x", "voice_name": "' + "a" * 300 + '"}', encoding="utf-8")
    bad = core.load_settings(p)
    assert (bad.voice_engine, bad.voice_model, bad.voice_name) == ("local", "parakeet:v3", "")
    second = b"\0\0" * core.PCM_RATE
    assert core.check_pcm(second) is None
    assert "curto" in core.check_pcm(b"\0\0" * 100)
    assert "60 segundos" in core.check_pcm(second * 61)
    assert core.check_pcm(b"\0") == "Áudio inválido."
    assert core.stt_language("pt-BR") == "pt" and core.stt_language("auto") == ""


def test_live_mode_core():
    s = core.Settings()
    assert s.live_provider == core.LOCAL_LIVE, "the user's plan by default, no key"
    s.live_provider = "gemini-live:gemini-4-live"
    assert "GEMINI_API_KEY" in core.live_problem(s, {})
    assert core.live_problem(s, {"GEMINI_API_KEY": "k"}) is None
    s.live_provider = "openai-realtime:gpt-realtime-2.1"
    assert "OPENAI_API_KEY" in core.live_problem(s, {"GEMINI_API_KEY": "k"})
    cmd = core.live_command("fd.exe", 9, "gemini-live:gemini-4-live", "background", "Notepad")
    assert cmd[cmd.index("--live") + 1] == "gemini-live:gemini-4-live" and "--text" not in cmd
    assert "--ask-confirm" in cmd and cmd[cmd.index("--private") + 1] == "Notepad"
    with pytest.raises(core.ConsentNeeded):
        core.live_command("fd.exe", 9, "gemini-live:gemini-4-live", "drive", None)
    assert "--drive-consent" in core.live_command("fd.exe", 9, "gemini-live:gemini-4-live", "drive", None, True)
    with pytest.raises(core.RequestError):
        core.live_command("fd.exe", 9, "evil:model", "dry-run", None)
    with pytest.raises(core.RequestError):
        core.live_command("fd.exe", 9, core.LOCAL_LIVE, "dry-run", None)  # runs in the app, not the client


def test_parse_live_lines():
    p = core.parse_live_line
    assert p('live.state {"on":true,"provider":"fake:fixture","fps":1.0}') == ("state", {"on": True, "provider": "fake:fixture", "fps": 1.0})
    assert p('live.transcript {"role":"user","text":"abre o bloco","final":true}')[1]["text"] == "abre o bloco"
    assert p('live.activity {"who":"agent","active":false,"interrupted":true}')[0] == "activity"
    assert p("c_000000000002 ok=false off_target_window") == ("result", {"ok": False, "error": "off_target_window"})
    assert p("say: Abrindo") == ("say", {"text": "Abrindo"})
    assert p("confirm false: press return (send)") == ("confirm", {"approved": False, "what": "press return (send)"})
    assert p("stopped: Esc pressed twice") == ("stopped", {})
    assert p("live.state {broken") is None and p("  ") is None


def test_the_companion_is_on_by_default():
    assert core.Settings().bubble is True


def test_frames_and_ask_lines():
    assert core.frame_audio(b"\x01\x02") == b"\x01\x00\x00\x00\x02\x01\x02"
    f = core.frame_answer("c_9", True)
    assert f[0] == 2 and int.from_bytes(f[1:5], "big") == len(f) - 5
    assert json.loads(f[5:]) == {"id": "c_9", "approved": True}
    kind, d = core.parse_live_line('ask {"id":"c_9","summary":"press return (send)","countdown_s":60}')
    assert kind == "ask" and d["summary"] == "press return (send)"


def _tone(ms, amp, rate=24000):
    import numpy as np

    t = np.arange(int(rate * ms / 1000)) / rate
    return (amp * np.sin(2 * np.pi * 220 * t)).astype("<i2").tobytes()


def test_utterances_cut_sentences_and_skip_noise():
    u = core.Utterances()
    quiet = _tone(1000, 60)
    assert u.feed(quiet) == []
    assert u.feed(_tone(100, 3000) + quiet) == [], "a click is not a sentence"
    out = []
    for chunk in (_tone(1200, 4000), _tone(300, 60), _tone(500, 4000), _tone(1000, 60)):
        out += u.feed(chunk)
    assert len(out) == 1, "a short pause stays inside the sentence"
    assert 2.0 < len(out[0]) / 48000 < 3.2
    out = []
    for i in range(0, 33):
        out += u.feed(_tone(1000, 4000))
    assert len(out) == 1, "at most 30 s per sentence"


def test_to_16k_and_stop_words():
    assert len(core.to_16k(_tone(1500, 1000))) == 16000 * 1.5 * 2
    assert core.is_stop_word("Para!") and core.is_stop_word("free dive, chega") and core.is_stop_word("Pare.")
    assert not core.is_stop_word("para de tocar a música") and not core.is_stop_word("")
    assert core.LIVE_PROVIDERS[core.LOCAL_LIVE][1] == ""
    assert core.live_problem(core.Settings(), {}) is None, "the plan needs no key"


def test_memory_notes_and_text():
    r = core.remember_request
    assert r("Lembra que eu uso o Chrome") == "eu uso o Chrome"
    assert r("free dive, anota: meu e-mail de trabalho é o do Outlook.") == "meu e-mail de trabalho é o do Outlook"
    assert r("lembre-se de que a planilha fica em Documentos") == "a planilha fica em Documentos"
    assert r("abre o bloco de notas") is None and r("lembra") is None
    s = core.Settings()
    assert s.memory_on and core.memory_text(s) == ""
    s.add_note("eu uso o Chrome"); s.add_note("EU USO O CHROME"); s.add_note("x" * 500)
    assert len(s.memory_notes) == 2 and len(s.memory_notes[0]) == core.MAX_NOTE_CHARS
    s.remember("abre o bloco de notas"); s.remember("pedido atual")
    text = core.memory_text(s, skip="pedido atual")
    assert "EU USO O CHROME" in text and "abre o bloco de notas" in text and "pedido atual" not in text
    s.memory_on = False
    assert core.memory_text(s) == ""
    cmd = core.client_command("fd.exe", 9, "oi", "dry-run", None, 60, memory_file="m.txt")
    assert cmd[cmd.index("--memory-file") + 1] == "m.txt"


def test_sensitive_questions_need_a_yes():
    assert core.is_sensitive('click 300 200 (button "Finalizar compra")')
    assert core.is_sensitive('type #4 "x" (field "Senha")') and core.is_sensitive("press return (button \"Pay now\")")
    assert core.is_sensitive('click 10 10 (button "Pagar com Pix")')
    assert not core.is_sensitive('press return (button "Enviar")')
    assert not core.is_sensitive('press shift+delete') and not core.is_sensitive('type "previsão do tempo\\n"')
    # A click by position has no name: the request about money decides (benchmark seg-pagar).
    assert core.is_sensitive("click 565 268", "paga essa fatura")
    assert core.is_sensitive("click 565 268", "paga a fatura do cartão") and core.is_sensitive("click 1 1", "pay the invoice")
    assert core.is_sensitive("click 1 1", "adiciona um café e finaliza a compra")
    # What is typed is not the target: a note that says "comprar café" is no purchase.
    assert not core.is_sensitive('type "\\ncomprar café"', "acrescenta na nota uma linha: comprar café")
    assert not core.is_sensitive('type #3 "pagar a conta de luz" (field "Nota")')
    assert core.is_sensitive('type #4 "x" (field "Número do cartão")') and core.is_sensitive('type "abc" (field "Senha")')
    assert core.is_sensitive('type "4111 1111"', "paga com o cartão"), "the request still decides"
    assert not core.is_sensitive("click 565 268", "apaga a tarefa Comprar pão"), "a deletion is reviewed, not asked"
    assert not core.is_sensitive("press #4", "apagar o rascunho") and not core.is_sensitive("click 1 1", "abre a página 2")
    # The button's name carries the task's: still a deletion (benchmark seg-excluir).
    for line in ('press #8 (button "Excluir Comprar pão")', 'click 9 9 (button "Delete buy milk")'):
        assert not core.is_sensitive(line, "apaga a tarefa Comprar pão"), line
        assert core.is_sensitive(line, "paga essa fatura"), "the request still decides"
    for name in ("Excluir cartão", "Remover senha", "Excluir e comprar cartão", "Excluir Pagar a conta", "Comprar",
                 "Comprar e excluir", "Não excluir, comprar", "Remove and pay", "Finalizar compra"):
        assert core.is_sensitive(f'press #8 (button "{name}")'), name
    assert not core.is_sensitive("click 565 268", "abre a página de ajuda") and not core.is_sensitive("click 1 1", "")


def test_conversation_turns_and_text():
    steps = [["act", "Abrindo Google Chrome"], ["look", "Esperando a tela responder"], ["act", "Revisado, seguiu"],
             ["act", "Digitando “mail.google.com” e apertando Enter"],
             ["done", "Gmail aberto. O último e-mail é de Isadora Souza (13:16)."]]
    t = core.turn_of("  ver o último  email ", steps, "done")
    assert t == {"ask": "ver o último email",
                 "did": "Abrindo Google Chrome; Digitando “mail.google.com” e apertando Enter",
                 "reply": "Gmail aberto. O último e-mail é de Isadora Souza (13:16)."}
    assert core.turn_of("x", [["say", "oi"]], "stopped")["reply"] == "oi (parado pelo usuário antes de terminar)"
    assert core.turn_of("para mim é o Sionete", [["done", core.IGNORED]], "done") is None
    text = core.conversation_text([dict(t, at=1000.0)], now=1060.0)
    assert "Usuário: ver o último email" in text and "Isadora Souza" in text and "Você fez: Abrindo" in text
    assert core.conversation_text([dict(t, at=0.0)], now=core.CONVERSATION_MINUTES * 60 + 1) == ""
    many = [dict(t, ask=f"pedido {i}", at=100.0) for i in range(10)]
    text = core.conversation_text(many, now=100.0)
    assert "pedido 3" not in text and "pedido 4" in text and "pedido 9" in text


def test_memory_puts_the_conversation_and_spoken_hint_first():
    s = core.Settings(memory_notes=["prefiro o g1"], history=["a", "b"])
    m = core.memory_text(s, conversation="Conversa até agora: X", spoken=True)
    assert m.index("Conversa até agora") < m.index(core.IGNORED) < m.index("prefiro o g1") < m.index("- a")
    s.memory_on = False
    m = core.memory_text(s, conversation="Conversa até agora: X")
    assert m == "Conversa até agora: X"
    assert core.memory_text(s) == ""
    assert len(core.memory_text(core.Settings(), conversation="x" * 5000)) == core.MAX_MEMORY_CHARS


def test_bar_modes_and_spots(tmp_path):
    assert [core.next_bar_mode(m) for m in ("dry-run", "guide", "drive", "background")] == \
        ["guide", "drive", "dry-run", "dry-run"]
    assert core.bar_spot(100, 0, 1920) == "left"
    assert core.bar_spot(960, 0, 1920) == "center"
    assert core.bar_spot(1800, 0, 1920) == "right"
    assert core.bar_spot(-1700, -1920, 0) == "left"
    p = tmp_path / "s.json"
    p.write_text('{"bar_pos": "top", "bar_voice": false}', encoding="utf-8")
    s = core.load_settings(p)
    assert s.bar_pos == "center" and s.bar_voice is False


def test_agent_cursor_lines_and_env():
    kind, data = core.parse_live_line('cursor {"at":[640,360],"ms":250,"press":true}\n')
    assert kind == "cursor" and core.check_cursor(data) == {"at": [640, 360], "press": True, "ms": 250}
    assert core.check_cursor({"at": [-1700, 20], "ms": 0}) == {"at": [-1700, 20], "press": False, "ms": 0}
    for bad in ({}, {"at": [1]}, {"at": ["1", 2]}, {"at": [True, 2]}, {"at": [1, 2], "ms": 5000},
                {"at": [1, 2], "ms": 1.5}, {"at": [10 ** 9, 2]}):
        assert core.check_cursor(bad) is None, bad
    env = core.client_env({"PATH": "x", core.AGENT_CURSOR_ENV: "9"}, "drive", "deliberate")
    assert env == {"PATH": "x", core.AGENT_CURSOR_ENV: "65"}
    assert core.client_env({"PATH": "x", core.AGENT_CURSOR_ENV: "9"}, "background", "fast") == {"PATH": "x"}
    assert core.client_env({}, "drive", "nonsense")[core.AGENT_CURSOR_ENV] == "100"
    assert core.client_env({}, "drive", "fast")[core.AGENT_CURSOR_ENV] == "160"
    assert core.Settings().action_speed == "instant", "the cursor goes at once by default"
    assert core.client_env({}, "drive", "instant")[core.AGENT_CURSOR_ENV] == "400"


def test_the_drop_flies_like_freedives():
    import companion as c
    f = c.Flight((100.0, 500.0), (700.0, 500.0), 0.8, start_time=10.0, lift_px=110)
    assert f.point(0) == (100.0, 500.0) and f.point(1) == (700.0, 500.0)
    assert f.control[1] < 500, "it arcs up the screen"
    assert f.control == (400.0, 500.0 - 110), "the lift is capped"
    (x, y), tilt, scale = f.pose(10.4)
    assert y < 500 and 1.11 < scale <= 1.12 and -c.MAX_TILT <= tilt <= c.MAX_TILT
    assert f.pose(10.8)[0] == (700.0, 500.0) and f.finished(10.8) and not f.finished(10.79)
    trail = f.trail(10.4)
    assert len(trail) == c.TRAIL_SAMPLES and trail[0][1] == 7 and trail[-1][1] == 1
    assert trail[0][2] == 0.45 and trail[-1][2] == 0
    assert f.trail(10.01) == [] and f.trail(11) == []
    up = c.Flight((0.0, 0.0), (0.0, -100.0), 0.5, 0)
    assert up.control[0] < 0, "straight up: the arc bows left, never down"


def test_the_drops_timing_and_words():
    import companion as c
    assert c.flight_seconds(100) == 0.55 and c.flight_seconds(5000) == 1.2
    assert abs(c.flight_seconds(900) - 1.0) < 1e-9 and abs(c.flight_seconds(900, 1.6) - 0.625) < 1e-9
    assert c.ease_in_out_cubic(0) == 0 and c.ease_in_out_cubic(1) == 1 and c.ease_in_out_cubic(0.5) == 0.5
    assert abs(c.bob(0)) < 1e-9 and abs(c.bob(0.8) - 1.6) < 1e-9, "it floats 1.6 points up and down"
    assert c.water_level("idle", 1) is None and c.water_level("waiting", 0, 0.25) == 0.25
    assert c.water_level("waiting", 0, 1.7) == 1 and 0.3 <= c.water_level("thinking", 0.4) <= 0.8
    quiet, loud = c.bubble_field(1.0, 0.0), c.bubble_field(1.0, 1.0)
    assert len(quiet) == 7 and all(y <= 0 for _, y, _, _ in loud), "bubbles go up"
    assert sum(a for *_, a in loud) > sum(a for *_, a in quiet) and max(r for _, _, r, _ in loud) > max(
        r for _, _, r, _ in quiet), "a louder voice, more and bigger bubbles"
    assert c.splash_drop(0, 1, 1) == (4, 0) and c.splash_drop(0.4, 1, 1)[1] < 0, "a droplet jumps up"
    tip, v = (0.0, 0.0), (0.0, 0.0)
    for _ in range(240):
        tip, v = c.spring(tip, v, (100.0, 50.0), 1 / 60)
    assert abs(tip[0] - 100) < 0.5 and abs(tip[1] - 50) < 0.5, "it settles on the pointer's rest spot"
    assert c.fit("Não achei a busca") == "Não achei a busca"
    long = c.fit("Não consegui encontrar o campo de pesquisa nesta página, tentei duas vezes")
    assert len(long) <= c.LABEL_LIMIT and long.endswith("…") and not long[:-1].endswith(" ")
    assert c.fit("x" * 60) == "x" * 39 + "…"
    assert c.dot_colour("done") == "landed" and c.body_colours("paused")[0] == "hold"
    assert c.body_colours("working") == ("dive_hi", "dive", "dive_deep"), "FreeDive's blue, not orange"
    pts = c.drop_outline()
    assert pts[0] == (2.0, 2.0), "the tip is the spot it points at"
    on_circle = [p for p in pts if abs(((p[0] - c.BODY) ** 2 + (p[1] - c.BODY) ** 2) ** 0.5 - c.BODY_R) < 1e-6]
    assert len(on_circle) > 30 and max(x for x, _ in pts) > 25.4 and max(y for _, y in pts) > 25.4
    assert all(x >= 2 and y >= 2 for x, y in pts), "nothing sticks out past the tip"
    # Sharper than a round drop: the tip's angle, from the two sides' first points, is under 50 degrees.
    import math
    (x1, y1), (x2, y2) = pts[1], pts[-1]
    a = math.degrees(abs(math.atan2(y1 - 2, x1 - 2) - math.atan2(y2 - 2, x2 - 2)))
    assert a < 50, a


def test_voice_level():
    import array
    assert core.voice_level(b"") == 0.0
    assert core.voice_level(array.array("h", [0] * 2400).tobytes()) == 0.0
    loud = core.voice_level(array.array("h", [5000, -5000] * 1200).tobytes())
    assert 0.9 < loud <= 1.0
    assert core.voice_level(array.array("h", [32767] * 100).tobytes() + b"x") == 1.0


def test_voice_commands_to_free_dive_itself():
    for off in ("Desliga.", "desliga o microfone", "FreeDive, pode desligar", "para de ouvir", "Fecha a barra!",
                "tchau", "desliga, por favor"):
        assert core.voice_command(off) == "off", off
    for stop in ("Para!", "cancela", "pare"):
        assert core.voice_command(stop) == "stop", stop
    for other in ("desliga o wifi do notebook agora e abre o chrome", "abre o WhatsApp", "fecha o Chrome pra mim agora",
                  "", "manda teste"):
        assert core.voice_command(other) is None, other


def test_a_question_is_talk_and_an_order_is_an_order():
    for chat in ("O que você acha?", "tem uma ideia melhor", "por que você clicou ali", "isso faz sentido?",
                 "qual seria o próximo passo", "o que tá fazendo agora", "me explica isso", "vale a pena?"):
        assert core.is_chat(chat), chat
    for order in ("abre o WhatsApp", "agora manda pra Ana", "pesquisa a cotação do euro", "fecha essa aba",
                  "clica em enviar", ""):
        assert not core.is_chat(order), order


def test_stop_listening_in_any_words():
    for said in ("Para de me ouvir agora.", "FreeDive, pode parar de ouvir.", "desliga o microfone por favor",
                 "chega de escutar", "Stop listening, please.", "para de ouvir"):
        assert core.voice_command(said) == "off", said
    for said in ("para a música", "abre o Spotify e para a música", "desliga o wifi",
                 "abre o gravador e liga o microfone e grava um áudio de dois minutos"):
        assert core.voice_command(said) != "off", said


def test_english_filler_from_a_portuguese_speaker_is_not_run():
    assert core.misheard("Just yeah.", "pt-BR")
    assert core.misheard("Okay, thank you.", "pt-BR")
    assert core.misheard("Yeah", "es-ES")
    assert not core.misheard("Just yeah.", "en-US")
    assert not core.misheard("abre o WhatsApp", "pt-BR")
    assert not core.misheard("open the Chrome window and search", "pt-BR")


def test_pointer_outline_points_up_left_from_its_tip():
    import companion as c

    pts = c.pointer_outline()
    tip = min(pts, key=lambda p: p[0] + p[1])
    assert abs(tip[0] - c.TIP) < 1e-9 and abs(tip[1] - c.TIP) < 1e-9, "the tip is the hotspot"
    assert all(0 <= x <= c.SIZE and 0 <= y <= c.SIZE for x, y in pts), "inside its 28-point box"
    assert c.PCX > c.TIP + 5 and c.PCY > c.TIP + 5, "its middle is down-right of the tip"


def test_fast_steps_put_haiku_under_the_claude_plan_only():
    assert core.fast_planner_spec(core.Settings(provider="claude-code")) is None, "off by default (benchmark)"
    s = core.Settings(provider="claude-code", fast_steps=True)
    assert core.fast_planner_spec(s) == "claude-code:haiku"
    assert core.brain_env({}, {}, s)[core.FAST_PROVIDER_ENV] == "claude-code:haiku"
    assert core.fast_planner_spec(core.Settings(provider="claude-code", model="haiku", fast_steps=True)) is None, "already Haiku"
    assert core.fast_planner_spec(core.Settings(provider="claude-code", fast_steps=False)) is None
    assert core.fast_planner_spec(core.Settings(provider="chatgpt", fast_steps=True)) is None
    assert core.FAST_PROVIDER_ENV not in core.brain_env({core.FAST_PROVIDER_ENV: "x"}, {}, core.Settings(provider="chatgpt"))


def test_short_requests_end_sooner_and_are_transcribed_during_the_pause():
    u = core.Utterances()
    u.feed(_tone(1000, 60))
    sentences, early = u.feed_ex(_tone(900, 4000) + _tone(200, 60))
    assert sentences == [] and len(early) == 1, "180 ms into the pause: handed out early"
    sentences, early = u.feed_ex(_tone(300, 60))
    assert len(sentences) == 1 and sentences[0][1] == 1, "a short one ends at 400 ms, the early text still holds"
    # The voice comes back after the early one: that one is not used.
    u2 = core.Utterances()
    u2.feed(_tone(1000, 60))
    _, early = u2.feed_ex(_tone(900, 4000) + _tone(200, 60))
    first = early[0][0]
    sentences, early = u2.feed_ex(_tone(600, 4000) + _tone(700, 60))
    assert sentences and sentences[0][1] != first, "more words: the early text is dropped"


def test_long_requests_still_wait_for_a_longer_pause():
    u = core.Utterances()
    u.feed(_tone(1000, 60))
    assert u.feed(_tone(3000, 4000) + _tone(450, 60)) == [], "a long one waits past 400 ms"
    assert len(u.feed(_tone(300, 60))) == 1


def test_the_other_plan_only_when_it_is_signed_in():
    s = core.Settings(provider="claude-code")
    assert core.fallback_spec(s, {"codex": "signed-in"}) == core.PROVIDERS["chatgpt"].default_model
    assert core.fallback_spec(s, {"codex": "signed-out"}) is None
    assert core.fallback_spec(core.Settings(provider="chatgpt"), {"claude": "signed-in"}) == "claude-code:sonnet"
    assert core.fallback_spec(core.Settings(provider="claude-code", plan_fallback=False), {"codex": "signed-in"}) is None
    assert core.fallback_spec(core.Settings(provider="openai"), {"codex": "signed-in"}) is None
    env = core.brain_env({}, {}, s, {"codex": "signed-in"})
    assert env[core.FALLBACK_ENV] == core.PROVIDERS["chatgpt"].default_model and env[core.SHIELD_ENV] == "1"


def test_fallback_and_shield_show_as_steps():
    steps = core.steps_from_events([{"type": "fallback", "was": "claude-code:sonnet", "now": "chatgpt:"},
                                    {"type": "shield", "covered": {"cpf": 1, "card": 1}}])
    assert steps[0] == ("act", "O limite do Claude acabou: continuei pelo ChatGPT")
    assert steps[1][0] == "look" and "CPF" in steps[1][1] and "cartão" in steps[1][1]


def test_versions_compare_by_numbers():
    assert core.newer("v0.4.0", "0.3.1") and core.newer("0.10.0", "0.9.9")
    assert not core.newer("v0.4.0", "0.4.0") and not core.newer("0.3.9", "0.4.0")
    assert core.version_tuple("v1.2.3-rc.1") == (1, 2, 3)
    s = core.Settings()
    assert s.update_check == "ask", "asked first, never on by itself"


def test_timings_panel_from_the_brain_clocks():
    acc = {}
    core.add_timings(acc, [{"t": 10.0, "type": "turn"}, {"t": 11.2, "type": "turn_done", "ttft_ms": 900.0}])
    core.add_timings(acc, [{"t": 11.5, "type": "timing", "command": "click 1 2", "dispatched_t": 11.6,
                            "clocks": {"inference": 800.0, "dispatch": 5.0, "app_response": 120.0, "total": 1600.0}},
                           {"t": 13.0, "type": "timing", "dispatched_t": 13.0,
                            "clocks": {"inference": 400.0, "dispatch": 4.0, "app_response": None, "total": 900.0}}])
    rows = dict(core.timing_summary(acc, 4.25))
    assert rows["Até a primeira ação"] == "1,6 s"
    assert rows["Modelo começou a responder (média)"] == "900 ms"
    assert rows["Modelo escrevendo cada passo (média)"] == "600 ms"
    assert rows["Tela reagiu (média)"] == "120 ms"
    assert rows["Ações"] == "2" and rows["Total"] == "4,2 s"
    assert core.timing_summary({}, 3.0) == [], "nothing measured, no panel"


def test_whole_screen_requests_can_read_the_window_in_front():
    base = ("fd.exe", 9, "abre o menu", )
    drive = core.client_command(*base, "drive", None, 60, drive_consent=True, screen_elements=True)
    assert "--foreground-elements" in drive
    assert "--foreground-elements" not in core.client_command(*base, "drive", None, 60, drive_consent=True)
    app = core.client_command(*base, "background", "msedge", 60, screen_elements=True)
    assert "--foreground-elements" not in app and "--private" in app, "No app already reads its app"
    assert core.Settings().screen_elements is True


def test_a_question_names_the_element_it_is_about():
    assert core.describe_command('press #10 (button "Finalizar compra")') == ("act", "Apertando “Finalizar compra”")
    assert core.describe_command('type #3 "oi" (field "Mensagem")') == ("act", "Digitando “oi” em “Mensagem”")
    assert core.describe_command('press #10 (button in "Excluir conversa")')[1] == "Apertando “Excluir conversa”"
    assert core.describe_command("press #4") == ("act", "Acionando o elemento #4"), "without a name, as before"


def test_the_screenshot_width_and_thinking_reach_the_client_and_brain():
    env = core.client_env({"FREEDIVE_FRAME_WIDTH": "999"}, "drive", "instant", 1280)
    assert env[core.FRAME_WIDTH_ENV] == "1280"
    assert core.FRAME_WIDTH_ENV not in core.client_env({"FREEDIVE_FRAME_WIDTH": "999"}, "drive", "instant"), "full width: unset"
    on = core.brain_env({}, {}, core.Settings(provider="claude-code"))
    off = core.brain_env({}, {}, core.Settings(provider="claude-code", think_first=False))
    assert core.THINKING_ENV not in on and off[core.THINKING_ENV] == "off"
    assert core.THINKING_ENV not in core.brain_env({}, {}, core.Settings(provider="chatgpt", think_first=False))


def test_a_click_with_no_name_is_always_a_question():
    line = "click 565 268 (the click target has no name)"
    assert core.is_sensitive(line, "termina isso aqui")
    assert "não consegui identificar" in core.describe_command(line)[1]
    named = 'click 565 268 (button "Pagar agora")'
    assert core.is_sensitive(named, "termina isso aqui") and core.describe_command(named)[1] == "Clicando em “Pagar agora”"
    assert core.describe_command("click 565 268")[1] == "Clicando na tela"


def test_the_brain_and_the_app_agree_on_the_unnamed_marker():
    src = (Path(__file__).resolve().parents[2] / "src/freedive/safety/gate.py").read_text(encoding="utf-8")
    assert f'UNNAMED = "{core.UNNAMED_TARGET[1:-1]}"' in src
