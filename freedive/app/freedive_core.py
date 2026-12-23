"""FreeDive: the decisions, with no window and no Windows API.

Everything here is plain Python so it is tested on any OS
(freedive/tests/test_core.py). The window (freedive_app.pyw) and the Win32
helpers (winapi.py) only call into this.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from i18n import UI_LANGUAGES, tr

APP_NAME = "FreeDive"
APP_ID = "FreeDive.App"
CREDENTIAL_PREFIX = "FreeDive/"
DEFAULT_TASK_SECONDS = 180


@dataclass(frozen=True)
class Provider:
    label: str
    default_model: str  # full vendor:model spec
    key_env: str | None  # None: needs no key
    hint: str
    models: tuple[str, ...] = ()  # suggestions for the model field; any other name may be typed
    effort_env: str | None = None  # the brain's environment variable for reasoning effort, if any


PROVIDERS: dict[str, Provider] = {
    "chatgpt": Provider("ChatGPT · CLI", "chatgpt:", None, "Pela sua conta, com o Codex logado neste PC.",
                        ("gpt-6.1-terra", "gpt-6-luna"), "FREEDIVE_CODEX_EFFORT"),
    "claude-code": Provider("Claude · CLI", "claude-code:sonnet", None, "Pela sua conta, com o Claude Code logado neste PC.",
                            ("sonnet", "opus", "haiku", "fable"), "FREEDIVE_CLAUDE_EFFORT"),
    "openrouter": Provider(
        "OpenRouter", "openrouter:google/gemini-3.1-flash-lite", "OPENROUTER_API_KEY", "Uma chave dá acesso a vários modelos.",
        ("google/gemini-3.1-flash-lite", "anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5", "openai/gpt-6.1-terra"),
    ),
    "openai": Provider("ChatGPT · API", "openai:gpt-6.1-terra", "OPENAI_API_KEY", "Com chave de API de platform.openai.com.",
                       ("gpt-6.1-terra", "gpt-6-luna")),
    "anthropic": Provider(
        "Claude · API", "anthropic:claude-haiku-5-5", "ANTHROPIC_API_KEY",
        "Com chave de API de console.anthropic.com.",
        ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"),
    ),
    "gemini": Provider("Google Gemini", "gemini:gemini-3.1-flash-lite", "GEMINI_API_KEY", "Chave do Google AI Studio.",
                       ("gemini-3.1-flash-lite",)),
    "ollama": Provider(
        "Ollama (no seu PC)", "ollama:qwen3-vl", None, "Nada sai do computador. Precisa do Ollama rodando.",
        ("qwen3-vl", "gemma3", "llava"),
    ),
    "demo": Provider("Demonstração", "fake:demo", None, "Roteiro fixo, sem chave e sem internet."),
}

@dataclass(frozen=True)
class Family:
    """One line in the settings: an AI, reached by its CLI sign-in, an API key, or both."""

    id: str
    label: str
    cli: str | None  # provider id through the signed-in CLI
    api: str | None  # provider id with a key (or a local server / the demo)


FAMILIES: tuple[Family, ...] = (
    Family("chatgpt", "ChatGPT", "chatgpt", "openai"),
    Family("claude", "Claude", "claude-code", "anthropic"),
    Family("openrouter", "OpenRouter", None, "openrouter"),
    Family("gemini", "Google Gemini", None, "gemini"),
    Family("ollama", "Ollama (no seu PC)", None, "ollama"),
    Family("demo", "Demonstração", None, "demo"),
)


def family_of(provider: str) -> Family:
    return next(f for f in FAMILIES if provider in (f.cli, f.api))


# What each mode does, in the words the window shows. Drive (the whole
# screen, real keyboard and mouse) runs only after the user agreed in the
# window; the client then gets --drive-consent.
MODES: dict[str, str] = {"dry-run": "Simulação", "background": "No app", "drive": "Tela toda", "guide": "Guia"}

THEMES = ("system", "light", "dark")
EFFORTS = ("low", "medium", "high")

# Speech to text. Local runs the brain's on-device models (freedive.audio.local_speech).
VOICE_ENGINES = {
    "local": "No PC (nada sai do computador)",
    "openai": "OpenAI (precisa da chave; o áudio vai para a OpenAI)",
}
VOICE_MODELS = {  # spec: (label, approximate download in MB)
    "parakeet:v3": ("Parakeet v3, multilíngue, o mais preciso", 670),
    "whisper:small": ("Whisper small, mais leve", 250),
}
OPENAI_STT_MODEL = "gpt-4o-mini-transcribe"

# Live mode: one realtime model hears the microphone and watches the screen all
# the time, and acts through the same commands, modes and safety gate. Only
# realtime APIs do this, so it needs a key (the CLIs have no realtime route).
LOCAL_LIVE = "local"
LIVE_PROVIDERS = {  # spec: (label, key it needs)
    # No key: the PC's voice model cuts and transcribes each sentence, and
    # each one goes to the chosen model as a request (the user's own plan).
    LOCAL_LIVE: ("Pela sua assinatura (sem chave)", ""),
    "gemini-live:gemini-4-live": ("Gemini Live (Google)", "GEMINI_API_KEY"),
    "openai-realtime:gpt-realtime-2.1": ("OpenAI Realtime", "OPENAI_API_KEY"),
}
LIVE_RATE = 24_000  # Live audio: 24 kHz, mono, 16-bit
LIVE_SECONDS = 3600  # one Live session at most


def live_problem(settings: "Settings", keys: dict[str, str]) -> str | None:
    """Why Live mode cannot start, in plain words, or None."""
    label, env = LIVE_PROVIDERS[settings.live_provider]
    if env and not keys.get(env):
        where = "Google Gemini" if env == "GEMINI_API_KEY" else tr("ChatGPT com o CLI desligado")
        return (tr("O ao vivo usa o {label}, que precisa da chave {env}. Cole a chave em "
                  "Configurações > Modelo > {where}.",
                  label=tr(label), env=env, where=where))
    return None


STOP_WORDS = {"para", "pare", "parar", "stop", "cancela", "cancelar", "chega", "espera"}


def voice_level(pcm: bytes) -> float:
    """0..1 for the companion's listening rings: the chunk's loudness (RMS of
    16-bit samples), with ordinary speech near the middle."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if not a:
        return 0.0
    rms = math.sqrt(sum(x * x for x in a) / len(a))
    return max(0.0, min(1.0, (rms - 300) / 4000))


def _plain_words(text: str) -> list[str]:
    """Lower case, no accents, no punctuation, without "free dive" / "ei"."""
    import unicodedata

    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = "".join(c if c.isalnum() else " " for c in t).split()
    return [w for w in words if w not in ("free", "dive", "freedive", "ei", "hey", "oi")]


# Said to turn FreeDive off: the microphone stops, the bar closes, a request stops.
OFF_PHRASES = {
    "desliga", "desligar", "desligue", "pode desligar", "desliga ai", "desliga tudo", "desliga o microfone",
    "desliga o mic", "desligar o microfone", "para de ouvir", "pare de ouvir", "para de escutar", "pare de escutar",
    "fecha", "fechar", "fecha a barra", "fechar a barra", "fecha ai", "tchau", "encerra", "encerrar", "chega por hoje",
    "pode fechar", "turn off", "stop listening", "close", "bye",
}


# "Para de me ouvir agora", "pode desligar o microfone", "stop listening please":
# a verb that stops and a word for the listening, in any order.
_OFF_VERBS = {"para", "pare", "parar", "paro", "desliga", "desligar", "desligue", "chega", "encerra", "encerrar",
              "stop", "quit", "turn"}
_OFF_OBJECTS = {"ouvir", "ouvindo", "escutar", "escutando", "microfone", "mic", "audio", "listening", "microphone"}


def voice_command(text: str) -> str | None:
    """A short sentence that is a command to FreeDive itself, not a request:
    "off" (turn off: microphone, bar and any request), "stop" (stop the
    request), or None."""
    words = _plain_words(text)
    if not 0 < len(words) <= 7:
        return None
    phrase = " ".join(words)
    if phrase in OFF_PHRASES or phrase.removesuffix(" por favor") in OFF_PHRASES:
        return "off"
    if set(words) & _OFF_VERBS and set(words) & _OFF_OBJECTS:
        return "off"
    if len(words) > 5:
        return None
    if all(w in STOP_WORDS for w in words) and len(words) <= 2:
        return "stop"
    return None


# Words a Portuguese or Spanish speaker's short command turns into when the
# local model hears it as English ("para de ouvir" came out as "Just yeah.").
_ENGLISH_FILLER = {
    "just", "yeah", "yes", "yep", "yup", "the", "you", "and", "it", "its", "is", "so", "oh", "uh", "um", "hmm", "mm",
    "huh", "ok", "okay", "thank", "thanks", "right", "well", "i", "a", "what", "this", "that", "to", "of", "in", "on",
    "my", "me", "we", "hi", "hello", "wow", "all", "be", "do", "not", "no", "now", "go", "there", "here",
}


def misheard(text: str, language: str = "pt-BR") -> bool:
    """True for a few English filler words when the user speaks Portuguese or
    Spanish: almost surely a short phrase the local model got wrong, not a
    request to run ("Just yeah.")."""
    if not language.lower().startswith(("pt", "es")):
        return False
    words = _plain_words(text)
    return 0 < len(words) <= 4 and all(w in _ENGLISH_FILLER for w in words)


_ASKS = (
    "o que voce acha", "oque voce acha", "o que vc acha", "o q vc acha", "voce acha", "vc acha", "tu acha", "acha que",
    "o que acha", "qual a sua opiniao", "sua opiniao", "o que sugere", "voce sugere", "vc sugere", "sugestao", "sugestoes",
    "tem alguma ideia", "tem uma ideia", "alguma ideia", "faz sentido", "compensa", "vale a pena", "e melhor", "seria melhor",
    "por que", "porque voce", "pq voce", "pq vc", "o que voce esta fazendo", "o que voce ta fazendo", "o que ta fazendo",
    "o que esta fazendo", "ta dando certo", "deu certo", "esta certo", "ta certo", "me explica", "explica", "como assim",
    "o que significa", "what do you think", "any ideas", "why",
)
_QUESTION_START = ("o que", "oque", "qual", "quais", "quanto", "quantos", "quantas", "como", "por que", "porque", "pq",
                   "quando", "onde", "quem", "sera", "sera que", "e se", "what", "how", "why", "should")


def is_chat(text: str) -> bool:
    """A question or a remark to talk about, not a new order: while a request
    runs, it is answered on the side and the request goes on. "O que você
    acha?", "tem uma ideia melhor?", "por que clicou ali?" are; "abre o
    WhatsApp", "agora manda pra Ana" are not."""
    words = _plain_words(text)
    if not words:
        return False
    phrase = " ".join(words)
    if any(f" {a} " in f" {phrase} " for a in _ASKS):
        return True
    if text.strip().endswith("?"):
        return True
    return any(phrase == q or phrase.startswith(q + " ") for q in _QUESTION_START)


def is_stop_word(text: str) -> bool:
    """`para!`, `Pare.`, `chega`: a sentence that only stops the running request."""
    import unicodedata

    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = [w for w in "".join(c if c.isalnum() else " " for c in t).split() if w not in ("free", "dive", "ai", "ei")]
    return 0 < len(words) <= 2 and all(w in STOP_WORDS for w in words)


def to_16k(pcm24: bytes) -> bytes:
    """PCM16 at 24 kHz to 16 kHz (the voice models' rate): linear interpolation."""
    import numpy as np

    x = np.frombuffer(pcm24[: len(pcm24) // 2 * 2], dtype="<i2").astype(np.float32)
    if x.size < 2:
        return b""
    n = int(x.size * 2 / 3)
    y = np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x)
    return np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes()


class EchoGuard:
    """FreeDive's own spoken replies, as heard by the microphone. Without
    headphones the reply comes back through the mic and would be transcribed
    as a new request; a sentence that lies mostly inside a stretch where
    FreeDive was speaking is its own voice. Times are time.monotonic()."""

    def __init__(self, keep: int = 20):
        self.spans: list[list[float]] = []  # [start, end]; end is None while speaking
        self.keep = keep

    def speaking(self, on: bool, now: float) -> None:
        if on:
            if not (self.spans and self.spans[-1][1] is None):
                self.spans.append([now, None])
        elif self.spans and self.spans[-1][1] is None:
            self.spans[-1][1] = now
        self.spans = self.spans[-self.keep:]

    def heard_own(self, start: float, end: float, share: float = 0.7) -> bool:
        if end <= start:
            return False
        inside = 0.0
        for a, b in self.spans:
            b = end if b is None else b + 0.4  # the room's echo outlasts the voice a little
            inside += max(0.0, min(end, b) - max(start, a))
        return inside >= share * (end - start)


class Utterances:
    """Sentences out of a microphone stream (PCM16, 24 kHz): speech starts
    when the level stays over the noise floor, and the sentence ends after a
    pause: `short_end_ms` for a short request ("rola pra baixo"), `end_ms`
    once it is longer. Short noises and silences never come out.

    Early transcription: `early_ms` into the pause, a short sentence is handed
    out ahead (`feed_ex`), so it can be transcribed while the pause is still
    being waited for. If the voice comes back, that early one is dropped; if
    not, the final sentence names it and its text is used as it is."""

    FRAME = 480  # 20 ms

    def __init__(self, end_ms: int = 600, min_ms: int = 350, max_s: float = 30.0, pre_ms: int = 300,
                 short_end_ms: int = 400, short_s: float = 2.5, early_ms: int = 180):
        self.end_frames = end_ms // 20
        self.short_end_frames = short_end_ms // 20
        self.short_frames = int(short_s * 50)
        self.early_frames = early_ms // 20
        self.min_frames = min_ms // 20
        self.max_frames = int(max_s * 50)
        self.pre_frames = pre_ms // 20
        self.buf = b""
        self.floor = 300.0  # noise level, adapted while nobody speaks
        self.pre: list[bytes] = []
        self.speech: list[bytes] = []
        self.voiced = 0
        self.quiet = 0
        self.run = 0  # loud frames in a row, before speech starts
        self.active = False
        self.early_id = 0  # the early sentence handed out for this one (0: none)
        self.early_voiced = -1
        self._ids = 0

    def threshold(self) -> float:
        return max(500.0, self.floor * 3.0)

    def feed(self, pcm: bytes) -> list[bytes]:
        return [s for s, _ in self.feed_ex(pcm)[0]]

    def feed_ex(self, pcm: bytes) -> tuple[list[tuple[bytes, int]], list[tuple[int, bytes]]]:
        """(sentences, early ones): each sentence with the id of the early one
        it equals (0: none); each early one with its id."""
        import numpy as np

        out: list[tuple[bytes, int]] = []
        early: list[tuple[int, bytes]] = []
        self.buf += pcm
        step = self.FRAME * 2
        while len(self.buf) >= step:
            frame, self.buf = self.buf[:step], self.buf[step:]
            x = np.frombuffer(frame, dtype="<i2").astype(np.float32)
            level = float(np.sqrt(np.mean(x * x)))
            loud = level > self.threshold()
            if not self.active:
                if not loud:
                    self.floor = 0.95 * self.floor + 0.05 * max(50.0, level)
                self.pre = (self.pre + [frame])[-self.pre_frames:]
                self.run = self.run + 1 if loud else 0
                if self.run >= 3:  # 60 ms of voice
                    self.active, self.speech, self.voiced, self.quiet = True, list(self.pre), self.run, 0
                    self.pre = []
                    self.early_id, self.early_voiced = 0, -1
                continue
            self.speech.append(frame)
            if loud:
                self.voiced += 1
                self.quiet = 0
            else:
                self.quiet += 1
            spoken = len(self.speech) - self.quiet
            short = spoken <= self.short_frames
            if (self.quiet == self.early_frames and short and self.voiced >= self.min_frames
                    and self.early_voiced != self.voiced):
                self._ids += 1
                self.early_id, self.early_voiced = self._ids, self.voiced
                early.append((self.early_id, b"".join(self.speech)))
            end = self.short_end_frames if short else self.end_frames
            if self.quiet >= end or len(self.speech) >= self.max_frames:
                if self.voiced >= self.min_frames:
                    same = self.early_id if self.early_voiced == self.voiced else 0
                    out.append((b"".join(self.speech), same))
                self.active, self.speech, self.run = False, [], 0
                self.early_id, self.early_voiced = 0, -1
        return out, early


def live_command(exe: str, port: int, provider: str, mode: str, app: str | None,
                 drive_consent: bool = False, allow_fake: bool = False) -> list[str]:
    """The client in Live mode: microphone on stdin, events on stdout.
    allow_fake: the scripted fake:fixture model (development tests, no key)."""
    if provider == LOCAL_LIVE or (provider not in LIVE_PROVIDERS and not (allow_fake and provider == "fake:fixture")):
        raise RequestError(tr("Provedor do ao vivo desconhecido."))
    if mode not in MODES:
        raise RequestError(tr("Modo desconhecido: {mode}", mode=mode))
    if mode == "background" and not app:
        raise RequestError(tr("No modo No app, escolha o app em que o FreeDive pode agir."))
    if mode == "drive" and not drive_consent:
        raise ConsentNeeded(tr("Permita o modo Tela toda primeiro."))
    cmd = [exe, "--brain", f"ws://127.0.0.1:{port}/v1/session", "--live", provider, "--mode", mode]
    if mode == "drive":
        cmd += ["--drive-consent", "--ask-confirm"]
    if mode == "background":
        cmd.append("--ask-confirm")
    if app:
        cmd += ["--private", app]
    return cmd + ["--seconds", str(LIVE_SECONDS)]


CONTINUE_SECONDS = 12  # a sentence this soon after a request began finishes it, instead of replacing it
REVIEW_SECONDS = 2  # Skydive's pattern: a short pause to review, then it goes on (once per request)
_SENSITIVE = re.compile(
    r"\bpag(ar|amentos?|ue|uei|ando|a|o)\b|fatura|invoice|pay|compr(ar|a)|buy|checkout|carrinho|cart(ao|ão)|card|"
    r"cvv|cvc|pix|transfer|boleto|"
    r"banc|bank|senha|password|pass\b|pwd|login|log in|sign in|entrar|credencia|credential|token|c(o|ó)digo|code",
    re.IGNORECASE,
)


# What makes a whole request about money or passwords. Narrower than the list
# above: "apaga a tarefa Comprar pão" is not a purchase.
_SENSITIVE_REQUEST = re.compile(
    r"\bpag(ar|amentos?|ue|uei|ando|a|o|ue[mi])\b|\bfatura|\binvoice|\bpay\b|\bpix\b|\btransfer|\bboleto|\bcheckout|"
    r"finaliz\w* (a |o )?(compra|pedido)|\bfecha\w* (a |o )?(compra|pedido)|\bbuy\b|\bpurchase|"
    r"\bsenha|\bpassword|\bcvv\b|\bcart(ão|ao) de cr(é|e)dito",
    re.IGNORECASE,
)


# The text a type line writes: "type "comprar café"" buys nothing; where it
# goes does (field "Senha", field "Número do cartão").
_TYPED_TEXT = re.compile(r'^(\s*type\s+(?:#\d+\s+)?)"(?:[^"\\]|\\.)*"', re.IGNORECASE)


# A delete button that names what it deletes: in "Excluir Comprar pão" the
# "comprar" is a task's name, and nothing is bought. Only that word: a card, a
# password or a payment after the verb still asks.
_DELETED_NAME = re.compile(
    r'(\([^"()]*"\s*(?:excluir|apagar|remover|deletar|delete|remove)\b[^"]*?)\b(?:comprar|buy)\b', re.IGNORECASE)


# A click the brain could not name (safety/gate.py UNNAMED): nobody knows what
# it presses, so it is a question, never the review pause.
UNNAMED_TARGET = "(the click target has no name)"


def is_sensitive(summary: str, request: str = "") -> bool:
    """A risk question about money or credentials: the user says yes
    explicitly. Others (send, delete) get a review pause instead. A request
    about money ("paga essa fatura") makes every question in it explicit: a
    click by position carries no name ("click 565 268" on Pagar agora)."""
    if UNNAMED_TARGET in summary:
        return True
    target = _DELETED_NAME.sub(r"\1", _TYPED_TEXT.sub(r'\1""', summary))
    return bool(_SENSITIVE.search(target) or (request and _SENSITIVE_REQUEST.search(request)))


def frame(kind: int, payload: bytes) -> bytes:
    """One message on the client's stdin: kind byte, big-endian u32 length, payload."""
    return bytes([kind]) + len(payload).to_bytes(4, "big") + payload


def frame_audio(pcm: bytes) -> bytes:
    return frame(1, pcm)


def frame_answer(confirm_id: str, approved: bool) -> bytes:
    return frame(2, json.dumps({"id": confirm_id, "approved": bool(approved)}).encode())


def parse_live_line(line: str) -> tuple[str, dict] | None:
    """One stdout line of the client in Live mode, as (kind, data), or None.

    kinds: state, transcript, activity (the brain's live.* events), result
    (a command ran), say, confirm, stopped, other."""
    line = line.strip()
    if not line:
        return None
    for event, kind in (("live.state ", "state"), ("live.transcript ", "transcript"), ("live.activity ", "activity"),
                        ("ask ", "ask"), ("ink ", "ink"), ("cursor ", "cursor")):
        if line.startswith(event):
            try:
                data = json.loads(line[len(event):])
            except ValueError:
                return None
            return (kind, data) if isinstance(data, dict) else None
    if m := _RESULT.match(line):
        return "result", {"ok": m.group(2) == "true", "error": m.group(3)}
    if line.startswith("say: "):
        return "say", {"text": line[5:]}
    if line.startswith("confirm "):
        ok, _, what = line[len("confirm "):].partition(": ")
        return "confirm", {"approved": ok == "true", "what": what}
    if line.startswith("stopped:"):
        return "stopped", {}
    return "other", {"text": line}
PCM_RATE = 16_000  # what the window records: 16 kHz, mono, 16-bit
MAX_TALK_SECONDS = 60


def check_pcm(pcm: bytes) -> str | None:
    """Why a recording cannot be transcribed, or None."""
    if len(pcm) % 2:
        return tr("Áudio inválido.")
    seconds = len(pcm) / 2 / PCM_RATE
    if seconds < 0.25:
        return tr("Fale um pouco mais: o áudio ficou curto demais.")
    if seconds > MAX_TALK_SECONDS:
        return tr("Fale no máximo {MAX_TALK_SECONDS} segundos por vez.", MAX_TALK_SECONDS=MAX_TALK_SECONDS)
    return None


def stt_language(language: str) -> str:
    """The ISO 639-1 code a speech model takes ("pt-BR" -> "pt"; auto -> "")."""
    return "" if language in ("", "auto") else language.split("-")[0].lower()


@dataclass
class Settings:
    provider: str = "demo"
    model: str = ""  # empty: the provider's default
    mode: str = "dry-run"
    language: str = "pt-BR"  # of the requests: what the voice model listens for
    ui_language: str = "auto"  # of the window, bar and replies FreeDive writes itself (i18n.py)
    hotkey: str = "ctrl+space"
    voice_hotkey: str = "ctrl+shift+space"  # turns the microphone on and off from anywhere
    seconds: int = DEFAULT_TASK_SECONDS
    theme: str = "system"  # system (follows Windows), light or dark
    effort: str = "low"  # low, medium or high: for providers that take it (the CLIs)
    drive_terms: bool = False  # the user accepted the Tela toda terms (asked until they do)
    voice_engine: str = "local"  # local (on this PC) or openai (needs OPENAI_API_KEY)
    voice_model: str = "parakeet:v3"  # the local speech model
    speak_replies: bool = False  # read replies aloud with a Windows voice
    barge_in: bool = False  # interrupt the spoken reply by talking (with headphones: no echo to tell apart)
    voice_name: str = ""  # that voice ("" = the first Portuguese one on this PC)
    send_on_release: bool = True  # releasing the talk shortcut sends the request
    live_provider: str = LOCAL_LIVE  # Live mode: the user's plan, or a realtime model with a key
    bubble: bool = True  # FreeDive's words in a bubble next to the pointer
    history: list[str] = field(default_factory=list)
    memory_on: bool = True  # the model gets the notes and recent requests as context
    memory_notes: list[str] = field(default_factory=list)  # what the user asked it to remember
    bar_pos: str = "center"  # the bar at the top of the screen: left, center or right
    bar_voice: bool = True  # the bar opens listening (Ctrl+D switches to typing)
    action_speed: str = "instant"  # Tela toda: how long FreeDive's own cursor glides to each spot
    # Claude plan: Haiku runs the plain steps, the chosen model plans and fixes. Off by
    # default: on the task benchmark it was slower and missed more (it repeats steps).
    fast_steps: bool = False
    screen_elements: bool = True  # whole screen: the window in front's controls go to the model, clicked by name
    think_first: bool = True  # Claude plan: hidden extended thinking before each step (off: faster)
    # Widest screenshot sent to the model (640-1920). 1280 by default: on the task
    # benchmark, as many tasks done as 1920 and a faster first answer (fewer image tokens).
    frame_width: int = 1280
    shield: bool = True  # privacy shield: private data covered on the screen before the model sees it
    plan_fallback: bool = True  # when one plan (ChatGPT or Claude) hits its limit, the other goes on
    routines: dict = field(default_factory=dict)  # name -> requests, done again in order (routines.py)
    schedules: dict = field(default_factory=dict)  # routine name -> {"at": "HH:MM", "days": [0..6], "mode"}
    repeats: dict = field(default_factory=dict)  # requests done more than once, to suggest a routine (lessons.py)
    other_ais: bool = False  # other AIs on this PC may ask FreeDive for tasks (mcp_server.py)
    update_check: str = "ask"  # ask | on | off: look once a day for a new version on GitHub (asked first)
    update_checked: float = 0.0  # when it last looked (epoch seconds)

    def add_note(self, text: str) -> str:
        """Keep a note (the newest first); returns it as kept."""
        text = " ".join(text.split())[:MAX_NOTE_CHARS]
        if text:
            self.memory_notes = [text] + [n for n in self.memory_notes if n.lower() != text.lower()]
            del self.memory_notes[MAX_NOTES:]
        return text

    def model_spec(self) -> str:
        p = PROVIDERS.get(self.provider, PROVIDERS["demo"])
        spec = self.model.strip()
        if not spec:
            return p.default_model
        # A bare model name gets the provider's vendor prefix.
        vendor = p.default_model.split(":", 1)[0]
        return spec if ":" in spec else f"{vendor}:{spec}"

    def remember(self, text: str, keep: int = 15) -> None:
        text = text.strip()
        if not text:
            return
        self.history = [text] + [h for h in self.history if h != text]
        del self.history[keep:]


def load_settings(path: Path) -> Settings:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    s = Settings()
    for k, v in raw.items() if isinstance(raw, dict) else ():
        if hasattr(s, k) and isinstance(v, type(getattr(s, k))):
            setattr(s, k, v)
    if s.provider not in PROVIDERS:
        s.provider = "demo"
    if s.mode not in MODES or s.mode == "drive":
        s.mode = "dry-run"  # never open in Tela toda: it is chosen, and agreed to, each launch
    if s.live_provider not in LIVE_PROVIDERS:
        s.live_provider = LOCAL_LIVE
    if s.voice_engine not in VOICE_ENGINES:
        s.voice_engine = "local"
    if s.voice_model not in VOICE_MODELS:
        s.voice_model = "parakeet:v3"
    if len(s.voice_name) > 200:
        s.voice_name = ""
    if s.effort not in EFFORTS:
        s.effort = "low"
    if not isinstance(s.frame_width, int) or isinstance(s.frame_width, bool) or not 640 <= s.frame_width <= 1920:
        s.frame_width = 1920
    if s.ui_language not in UI_LANGUAGES:
        s.ui_language = "auto"
    if s.theme not in THEMES:
        s.theme = "system"
    if s.bar_pos not in BAR_POSITIONS:
        s.bar_pos = "center"
    if s.update_check not in ("ask", "on", "off"):
        s.update_check = "ask"
    if s.action_speed not in ACTION_SPEEDS:
        s.action_speed = "instant"
    if not 10 <= s.seconds <= 3600:
        s.seconds = DEFAULT_TASK_SECONDS
    s.history = [h for h in s.history if isinstance(h, str)][:15]
    s.memory_notes = [" ".join(n.split())[:MAX_NOTE_CHARS] for n in s.memory_notes if isinstance(n, str) and n.strip()]
    del s.memory_notes[MAX_NOTES:]
    return s


def save_settings(path: Path, s: Settings) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(s), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


LOCAL_PROVIDERS = ("ollama", "demo")  # the model runs on the PC, or is a script


def decider_for(keys: dict[str, str], provider: str = "") -> str:
    """The fast safety/decision model. It sees the action and the screen, so
    with a model on the PC (Ollama) or the Demo it stays offline whatever
    keys are saved; otherwise OpenAI's when its key is saved, else offline."""
    if provider in LOCAL_PROVIDERS:
        return "local"
    return "openai:gpt-6-luna" if keys.get("OPENAI_API_KEY") else "local"


def missing_key(s: Settings, keys: dict[str, str]) -> str | None:
    """The key env name the chosen provider needs and does not have."""
    env = PROVIDERS[s.provider].key_env
    return env if env and not keys.get(env) else None


def brain_command(python: str, s: Settings, keys: dict[str, str], port: int, runs_dir: str) -> list[str]:
    return [
        python,
        "-B",
        "-m",
        "freedive.cli",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--provider",
        s.model_spec(),
        "--decider",
        decider_for(keys, s.provider),
        "--stt-language",
        s.language,
        "--runs-dir",
        runs_dir,
    ]


def brain_env(base: dict[str, str], keys: dict[str, str], settings: "Settings | None" = None,
              accounts: dict[str, str] | None = None) -> dict[str, str]:
    """The brain's environment: the user's, with the saved keys on top.

    Keys of other vendors already in the environment are dropped so a stale
    shell variable is never used behind the user's back: the window's
    settings are the only source.
    """
    from_vendors = {
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "CLAUDE_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
    }
    env = {k: v for k, v in base.items() if k.upper() not in from_vendors}
    env.update({k: v for k, v in keys.items() if v})
    for p in PROVIDERS.values():  # only the chosen provider's effort, never a stale one
        if p.effort_env:
            env.pop(p.effort_env, None)
    if settings is not None and (var := PROVIDERS[settings.provider].effort_env):
        env[var] = settings.effort
    env.pop(FAST_PROVIDER_ENV, None)
    env.pop(SHIELD_ENV, None)
    env.pop(FALLBACK_ENV, None)
    if settings is not None and (other := fallback_spec(settings, accounts or {})):
        env[FALLBACK_ENV] = other
    if settings is not None and settings.shield:
        env[SHIELD_ENV] = "1"
    env.pop(THINKING_ENV, None)
    if settings is not None and not settings.think_first and settings.provider == "claude-code":
        env[THINKING_ENV] = "off"
    if settings is not None and (fast := fast_planner_spec(settings)):
        env[FAST_PROVIDER_ENV] = fast
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


FAST_PROVIDER_ENV = "FREEDIVE_FAST_PROVIDER"
THINKING_ENV = "FREEDIVE_CLAUDE_THINKING"
SHIELD_ENV = "FREEDIVE_SHIELD"
FALLBACK_ENV = "FREEDIVE_FALLBACK_PROVIDER"
_OTHER_PLAN = {"chatgpt": "claude-code", "claude-code": "chatgpt"}


def fallback_spec(s: "Settings", accounts: dict[str, str]) -> str | None:
    """The other plan, when it is signed in on this PC: ChatGPT under Claude, or the reverse."""
    other = _OTHER_PLAN.get(s.provider)
    if not s.plan_fallback or other is None:
        return None
    cli = account_of(other)
    return PROVIDERS[other].default_model if cli and accounts.get(cli) == "signed-in" else None
FAST_CLAUDE = "claude-code:haiku"


def fast_planner_spec(s: "Settings") -> str | None:
    """The faster model for plain steps (the brain's fast planner), or None:
    Claude Haiku under the Claude plan, unless the plan already is Haiku."""
    if not s.fast_steps or s.provider != "claude-code":
        return None
    main = s.model_spec()
    return None if main == FAST_CLAUDE or "haiku" in main.lower() else FAST_CLAUDE


RELEASES_API = "https://api.github.com/repos/lucaslessapacheco/freedive/releases/latest"
RELEASES_PAGE = "https://github.com/lucaslessapacheco/freedive/releases/latest"
UPDATE_EVERY = 24 * 3600


def version_tuple(v: str) -> tuple[int, ...]:
    """'v0.4.0' -> (0, 4, 0); anything after the numbers is ignored."""
    nums = re.findall(r"\d+", str(v).lstrip("vV").split("-")[0])
    return tuple(int(n) for n in nums[:3]) or (0,)


def newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


class RequestError(ValueError):
    pass


class ConsentNeeded(RequestError):
    """Tela toda was asked for before the user accepted its terms in the window."""


MAX_NOTES, MAX_NOTE_CHARS = 30, 200
MAX_MEMORY_CHARS = 2000  # the brain's limit for memory.set
_REMEMBER = re.compile(
    r"^\s*(?:(?:ei|hey|free\s*dive)[\s,]+)?(?:lembr[ae](?:-se)?|anot[ae]|guard[ae]|grav[ae]|memoriz[ae]|remember)"
    r"(?:\s+(?:de|que|isso|isto|that|this))*\s*[:,]?\s+(.{3,})$",
    re.IGNORECASE | re.DOTALL,
)


def remember_request(text: str) -> str | None:
    """`lembra que eu uso o Chrome` -> `eu uso o Chrome`: a note for the
    memory, not a task. None for anything else."""
    m = _REMEMBER.match(text.strip())
    if not m:
        return None
    note = m.group(1).strip().rstrip(".!")
    return note if len(note) >= 3 else None


CONVERSATION_MINUTES = 15  # a conversation goes on while its last turn is this recent
MAX_TURNS = 6
IGNORED = "(ignorado)"  # the reply to a sentence that was not meant for FreeDive
SPOKEN_HINT = (
    "O pedido atual foi falado ao microfone e transcrito; pode ter erros de transcrição, "
    "ou ser conversa com outra pessoa na sala. Se não for um pedido para você, não faça nada "
    'e termine só com: done "{ignored}"'
)


def conversation_text(turns: list[dict], now: float) -> str:
    """The conversation so far (oldest first), so a follow-up such as "abre
    esse email" knows what "esse" is: each request, what was done, the reply."""
    live = [t for t in turns if now - t.get("at", 0) <= CONVERSATION_MINUTES * 60][-MAX_TURNS:]
    if not live:
        return ""
    lines = [tr("Conversa até agora (a mais antiga primeiro). O pedido atual continua esta "
               "conversa:")]
    for turn in live:
        lines.append(tr("- Usuário: {ask}", ask=turn["ask"][:200]))
        if turn.get("did"):
            lines.append(tr("  Você fez: {did}", did=turn["did"][:240]))
        if turn.get("reply"):
            lines.append(tr("  Você respondeu: {reply}", reply=turn["reply"][:240]))
    return "\n".join(lines)


def is_ignored(text: str) -> bool:
    return IGNORED in text


# A step that only says a pause to review happened, in either language.
REVIEW_STEPS = ("Revisado", "Revisando", "Reviewed", "Reviewing")


def turn_of(ask: str, steps: list, status: str) -> dict | None:
    """A finished request as a conversation turn: what was asked, the actions
    (in short) and the last reply. None for one that was not meant for us."""
    reply = next((t for k, t in reversed(steps) if k in ("done", "say") and t), "")
    if is_ignored(reply):
        return None
    acts = [t for k, t in steps if k == "act" and not t.startswith(REVIEW_STEPS)]
    did = "; ".join(acts[-5:])
    if status == "stopped":
        reply = (reply + " " if reply else "") + tr("(parado pelo usuário antes de terminar)")
    elif status == "error":
        reply = (reply + " " if reply else "") + tr("(não terminou)")
    return {"ask": " ".join(ask.split()), "did": did, "reply": reply}


# The bar's modes, in the order its chip goes through them (No app needs an app: the window).
BAR_MODES = {"dry-run": "Só ver", "guide": "Guia", "drive": "Tela toda"}
MODE_SHORT = dict(BAR_MODES, background="No app")
BAR_POSITIONS = ("left", "center", "right")

# Tela toda: the companion (the Drop) flies to each spot before it clicks, as
# FreeDive's does, and the user's pointer goes back where it was. Speed, as in
# FreeDive's settings: its flight speed, in percent (0.55-1.2 s at 100).
ACTION_SPEEDS = {"deliberate": ("Cuidadosa", 65), "balanced": ("Equilibrada", 100), "fast": ("Rápida", 160),
                 "instant": ("Instantânea", 400)}
AGENT_CURSOR_ENV = "FREEDIVE_AGENT_CURSOR"


FRAME_WIDTH_ENV = "FREEDIVE_FRAME_WIDTH"


def client_env(base: dict[str, str], mode: str, speed: str, frame_width: int = 1920) -> dict[str, str]:
    """The client's environment: Tela toda asks for the agent's own cursor;
    the screenshot width cap goes along when it is below the client's own."""
    env = {k: v for k, v in base.items() if k not in (AGENT_CURSOR_ENV, FRAME_WIDTH_ENV)}
    if mode == "drive":
        env[AGENT_CURSOR_ENV] = str(ACTION_SPEEDS.get(speed, ACTION_SPEEDS["balanced"])[1])
    if 640 <= frame_width < 1920:
        env[FRAME_WIDTH_ENV] = str(frame_width)
    return env


def check_cursor(d: dict) -> dict | None:
    """A `cursor {...}` line, checked: a point, a press flag, a glide of 0-2000 ms."""
    at = d.get("at") if isinstance(d, dict) else None
    if not (isinstance(at, list) and len(at) == 2 and all(isinstance(n, (int, float)) and not isinstance(n, bool)
                                                           and abs(n) < 100_000 for n in at)):
        return None
    ms = d.get("ms", 0)
    if not isinstance(ms, int) or isinstance(ms, bool) or not 0 <= ms <= 2000:
        return None
    return {"at": [int(at[0]), int(at[1])], "press": d.get("press") is True, "ms": ms}


def next_bar_mode(mode: str) -> str:
    order = list(BAR_MODES)
    return order[(order.index(mode) + 1) % len(order)] if mode in order else order[0]


def bar_spot(center_x: float, left: int, right: int) -> str:
    """Where a dropped bar snaps: the third of the screen its middle is in."""
    third = (right - left) / 3
    return "left" if center_x < left + third else "right" if center_x > right - third else "center"


def memory_text(s: Settings, skip: str = "", conversation: str = "", spoken: bool = False) -> str:
    """What the model gets as memory: the conversation going on and how the
    request came (these first: the most useful), the user's notes, then recent
    requests (newest first), within the brain's limit. Notes and recent
    requests only while the memory is on."""
    parts = [p for p in (conversation, tr(SPOKEN_HINT, ignored=IGNORED) if spoken else "") if p]
    if not s.memory_on:
        return "\n\n".join(parts)[:MAX_MEMORY_CHARS]
    if s.memory_notes:
        parts.append(tr("O usuário pediu para lembrar:\n") + "\n".join(f"- {n}" for n in s.memory_notes))
    recent = [h for h in s.history if h != skip][:10]
    if recent:
        parts.append(tr("Pedidos recentes (o mais novo primeiro):\n") + "\n".join(f"- {h}" for h in recent))
    return "\n\n".join(parts)[:MAX_MEMORY_CHARS]


def client_command(exe: str, port: int, text: str, mode: str, app: str | None, seconds: int,
                   drive_consent: bool = False, memory_file: str | None = None,
                   screen_elements: bool = False) -> list[str]:
    text = " ".join(text.split())
    if not text:
        raise RequestError(tr("Escreva o que o FreeDive deve fazer."))
    if mode not in MODES:
        raise RequestError(tr("Modo desconhecido: {mode}", mode=mode))
    if mode == "background" and not app:
        raise RequestError(tr("No modo No app, escolha o app em que o FreeDive pode agir."))
    if mode == "drive" and not drive_consent:
        raise ConsentNeeded(tr("Permita o modo Tela toda primeiro."))
    cmd = [exe, "--brain", f"ws://127.0.0.1:{port}/v1/session", "--text", text, "--mode", mode]
    if mode == "drive":
        # Typing and Return where focus is unknown are allowed (the user accepted
        # the terms); every risk question (send, delete, pay, passwords) is asked.
        cmd += ["--drive-consent", "--ask-confirm"]
    if mode == "background":
        # Only the chosen app receives the text, so a typed space or Return
        # where focus is unknown is allowed there too; risk questions are asked.
        cmd.append("--ask-confirm")
    if app:
        cmd += ["--private", app]
    elif screen_elements:
        # The whole screen: the client also reads the window in front's controls
        # (only that window, never one hidden from captures), so the model can
        # press "Salvar" by name instead of guessing where it is.
        cmd.append("--foreground-elements")
    if memory_file:
        cmd += ["--memory-file", memory_file]
    cmd += ["--seconds", str(seconds)]
    return cmd


_RESULT = re.compile(r"^(c_\w+) ok=(true|false)\s*(.*)$")


@dataclass
class Outcome:
    ok: bool
    said: list[str]
    done: int
    failed: list[str]
    stopped: bool
    error: str

    def summary(self) -> str:
        lines = list(self.said)
        if self.stopped:
            lines.append(tr("Parado: você apertou Esc duas vezes."))
        if self.done or self.failed:
            lines.append(tr("{done} passo(s) feito(s)", done=self.done) + (tr(", {n} recusado(s)", n=len(self.failed)) if self.failed else ""))
        lines += [tr("  recusado: {f}", f=f) for f in self.failed]
        if self.error:
            lines.append(tr("Erro: {e}", e=self.error))
        return "\n".join(lines) or (tr("Pronto.") if self.ok else tr("Não terminou."))


# The client's own stderr lines that are information, not errors.
_INFO = ("FreeDive is sharing", "FreeDive shares")


def parse_client(stdout: str, stderr: str, code: int) -> Outcome:
    said, failed, done, stopped = [], [], 0, False
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("say: "):
            said.append(line[5:])
        elif line.startswith("stopped:"):
            stopped = True
        elif line.startswith("confirm false: "):
            failed.append(tr("recusado pela segurança: ") + line[len("confirm false: "):])
        elif m := _RESULT.match(line):
            if m.group(2) == "true":
                done += 1
            else:
                failed.append(m.group(3) or m.group(1))
    errors = [l.strip() for l in stderr.splitlines() if l.strip() and not l.strip().startswith(_INFO)]
    return Outcome(ok=code == 0, said=said, done=done, failed=failed, stopped=stopped, error=friendly(" ".join(errors)) if code else "")


def friendly(err: str) -> str:
    """Plain-language versions of the client's common errors."""
    e = err.lower()
    if "cannot reach the brain" in e or "handshake failed" in e:
        return tr("O cérebro do FreeDive não respondeu. Feche e abra o app de novo.")
    if "no visible window" in e or "no running" in e:
        return tr("O app escolhido não tem janela visível. Abra-o (sem minimizar) e tente de "
                 "novo.")
    if "timed out before the task ended" in e:
        return tr("Demorou demais e foi interrompido. Tente um pedido menor ou aumente o tempo "
                 "nas configurações.")
    if m := re.search(r"lesson_lost: step (\d+) of (\d+)", e):
        return tr("Parei no passo {n} de {total}: a tela está diferente de quando você ensinou. Nada depois dele foi "
                 "feito.",
                 n=m.group(1), total=m.group(2))
    if "lesson_app" in e:
        return tr("Não consegui abrir o app dessa rotina. Abra-o e peça de novo.")
    if "no_target_app" in e:
        return tr("Em segundo plano, escolha o app em que o FreeDive pode agir.")
    return err


# Signed-in agent CLIs this PC has (freedive.accounts ids) -> the provider each one enables.
ACCOUNT_PROVIDERS = {"codex": "chatgpt", "claude": "claude-code"}
_ACCOUNT_OF = {v: k for k, v in ACCOUNT_PROVIDERS.items()}
_HOWTO = {
    "codex": ("O Codex", "npm install -g @openai/codex", "codex login, e escolha Sign in with ChatGPT"),
    "claude": ("O Claude Code", "o instalador de code.claude.com", "claude, e entre com a sua conta"),
}


def account_of(provider: str) -> str | None:
    """The agent CLI (freedive.accounts id) a sign-in provider runs, or None."""
    return _ACCOUNT_OF.get(provider)


def account_problem(provider: str, accounts: dict[str, str]) -> str | None:
    """Why a sign-in provider cannot run, in plain words; None when it can (or needs no sign-in)."""
    cli = account_of(provider)
    if cli is None:
        return None
    state = accounts.get(cli)
    if state == "signed-in":
        return None
    name, install, login = (tr(x) for x in _HOWTO[cli])
    if state in (None, "missing"):
        return tr("{name} não foi encontrado neste PC. Instale com {install}, depois rode "
                 "{login}.",
                 name=name, install=install, login=login)
    if state == "api-key-only":
        return tr("{name} está logado com chave de API. Rode {login}.", name=name, login=login)
    if state == "signed-out":
        return tr("{name} não está logado. Rode {login} num terminal.", name=name, login=login)
    return tr("Não consegui confirmar o login. Rode {login} num terminal.", login=login)


def default_provider(accounts: dict[str, str], keys: dict[str, str]) -> str:
    """First run: a signed-in CLI (ChatGPT, then Claude), a saved key, or the demo."""
    for cli, provider in ACCOUNT_PROVIDERS.items():
        if accounts.get(cli) == "signed-in":
            return provider
    for k, p in PROVIDERS.items():
        if p.key_env and keys.get(p.key_env):
            return k
    return "demo"


def model_label(s: "Settings") -> str:
    spec = s.model_spec().split(":", 1)[1]
    return f"{tr(PROVIDERS[s.provider].label)} · {spec or tr('modelo padrão')}"


def saved_port(text: str) -> int | None:
    """The window's port from last time, when it is one a user program may use."""
    text = text.strip()
    if not text.isdigit():
        return None
    port = int(text)
    return port if 1024 <= port <= 65535 else None


def apps_for_picker(names: list[str]) -> list[str]:
    """Executable names (without .exe) for "Só neste app", deduplicated, sorted,
    without FreeDive itself and shell plumbing."""
    skip = {"explorer", "applicationframehost", "textinputhost", "shellexperiencehost", "searchhost",
            "startmenuexperiencehost", "systemsettings", "pythonw", "python", "freedive-windows"}
    out = {n.removesuffix(".exe").removesuffix(".EXE") for n in names if n}
    return sorted((n for n in out if n.lower() not in skip), key=str.lower)


# ---------------------------------------------------------------- live steps

_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')  # a quoted string; \" and \\ inside are escapes


def _quoted(rest: str) -> str:
    m = _QUOTED.search(rest)
    return re.sub(r"\\(.)", r"\1", m.group(1)) if m else rest.strip()


def describe_command(line: str) -> tuple[str, str] | None:
    """A planner command line, as a step for people: (kind, text).

    kind is say, done, act or look. None for lines nobody needs to see.
    """
    line = line.strip()
    if not line:
        return None
    verb, _, rest = line.partition(" ")
    verb = verb.lower()
    target = rest.split()[0] if rest.split() and rest.split()[0].startswith("#") else ""
    # A question from the brain names the element: press #10 (button "Finalizar compra").
    # Or a click by position: click 565 268 (button "Pagar agora").
    if UNNAMED_TARGET in rest:
        return "act", tr("Clicar num ponto da tela que não consegui identificar. Confira antes")
    named = re.search(r'\((?:[^"()]*)"((?:[^"\\]|\\.)*)"[^"]*\)\s*$', rest) if target or verb in ("click", "double") else None
    name = re.sub(r"\\(.)", r"\1", named.group(1)) if named else ""
    if named:
        rest = rest[: named.start()].rstrip()
    on = tr(" em “{name}”", name=name) if name else tr(" no elemento {target}", target=target) if target else ""
    if verb == "say":
        return "say", _quoted(rest)
    if verb == "done":
        return "done", _quoted(rest) or tr("Pronto")
    if verb == "type":
        enter = "\\n" in rest  # a typed line break: the text, then Enter
        text = _quoted(rest.replace("\\n", ""))
        return "act", tr("Digitando “{what}”{on}", what=text, on=on) + (tr(" e apertando Enter") if enter else "")
    if verb in ("click", "double", "focus"):
        what = {"click": tr("Clicando"), "double": tr("Clique duplo"), "focus": tr("Focando")}[verb]
        if name:
            return "act", tr("{what} em “{name}”", what=what, name=name)
        return "act", tr("{what} no elemento {target}", what=what, target=target) if target else tr("{what} na tela", what=what)
    if verb == "press":
        if target:
            return "act", tr("Apertando “{name}”", name=name) if name else tr("Acionando o elemento {target}",
                                                                   target=target)
        return "act", tr("Tecla {v}", v=rest.strip())
    if verb == "scroll":
        return "act", tr("Rolando a tela")
    if verb == "drag":
        return "act", tr("Arrastando")
    if verb == "open":
        return "act", tr("Abrindo {v}", v=_quoted(rest))
    if verb == "move":
        return "look", tr("Indo até o ponto")
    if verb == "wait":
        return "look", tr("Esperando a tela responder")
    if verb == "point":
        return "act", tr("Apontando {v}", v=_quoted(rest)).rstrip()
    if verb in ("inspect", "note", "task", "hold", "release", "copy", "clear", "erase"):
        return None
    if verb in ("ink", "circle", "arrow", "highlight", "box", "ellipse", "line", "stroke", "step", "label",
                "card", "text", "pen", "marker", "answer"):
        label = _QUOTED.search(rest)
        return "look", tr("Indicou na tela") + (f": {label.group(1)}" if label else "")
    return "act", line


def read_new_events(path: Path, offset: int) -> tuple[list[dict], int]:
    """New complete JSON lines of a brain run log after byte `offset`."""
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            chunk = f.read()
    except OSError:
        return [], offset
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], offset
    events = []
    for raw in chunk[: end + 1].splitlines():
        try:
            events.append(json.loads(raw))
        except ValueError:
            continue
    return events, offset + end + 1


def add_timings(acc: dict, events: list[dict]) -> dict:
    """Collects the brain's own clocks for one request (its run log): when it
    began, each model turn's first word, and each action's clocks."""
    for e in events:
        t = e.get("t")
        if isinstance(t, (int, float)) and "start" not in acc:
            acc["start"] = float(t)
        if e.get("type") == "turn_done" and isinstance(e.get("ttft_ms"), (int, float)):
            acc.setdefault("ttft", []).append(float(e["ttft_ms"]))
        elif e.get("type") == "timing" and isinstance(e.get("clocks"), dict):
            c = e["clocks"]
            acc.setdefault("actions", []).append({k: c.get(k) for k in ("inference", "dispatch", "app_response", "total")})
            if isinstance(e.get("dispatched_t"), (int, float)) and "first" not in acc:
                acc["first"] = float(e["dispatched_t"])
    return acc


def timing_summary(acc: dict, total_s: float | None) -> list[list[str]]:
    """The timings panel: [label, value] rows, in Portuguese, only what was measured."""
    def nums(key: str) -> list[float]:
        return [a[key] for a in acc.get("actions", []) if isinstance(a.get(key), (int, float))]

    def sec(ms: float) -> str:
        return f"{ms / 1000:.1f} s".replace(".", tr(",")) if ms >= 1000 else f"{ms:.0f} ms"

    rows = []
    if "first" in acc and "start" in acc and acc["first"] >= acc["start"]:
        rows.append([tr("Até a primeira ação"), sec((acc["first"] - acc["start"]) * 1000)])
    if ttft := acc.get("ttft"):
        rows.append([tr("Modelo começou a responder (média)"), sec(sum(ttft) / len(ttft))])
    if inf := nums("inference"):
        rows.append([tr("Modelo escrevendo cada passo (média)"), sec(sum(inf) / len(inf))])
    if app := nums("app_response"):
        rows.append([tr("Tela reagiu (média)"), sec(sum(app) / len(app))])
    if acts := acc.get("actions"):
        rows.append([tr("Ações"), str(len(acts))])
    if rows and total_s is not None and total_s >= 0:
        rows.append([tr("Total"), sec(total_s * 1000)])
    return rows


def steps_from_events(events: list[dict]) -> list[tuple[str, str]]:
    out = []
    for e in events:
        if e.get("type") == "timing" and isinstance(e.get("command"), str):
            if (d := describe_command(e["command"])) is not None:
                out.append(d)
        elif e.get("type") == "fallback":
            now = "Claude" if "claude" in str(e.get("now", "")) else "ChatGPT"
            was = "Claude" if "claude" in str(e.get("was", "")) else "ChatGPT"
            out.append(("act", tr("O limite do {was} acabou: continuei pelo {now}", was=was, now=now)))
        elif e.get("type") == "lesson_repair":
            out.append(("look", tr("Passo {n}: a tela mudou, a IA procura o lugar certo", n=e.get("n", "?"))))
        elif e.get("type") == "shield" and isinstance(e.get("covered"), dict):
            what = {"cpf": "CPF", "cnpj": "CNPJ", "card": tr("cartão"), "cvv": tr("código de segurança"), "balance": tr("saldo")}
            names = ", ".join(what.get(k, k) for k in e["covered"])
            out.append(("look", tr("Escudo de privacidade: cobri {names} antes de mandar a tela", names=names)))
        elif e.get("type") == "run_done" and e.get("error"):
            out.append(("error", friendly(str(e["error"]))))
    return out
