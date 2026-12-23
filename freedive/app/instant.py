"""Instant commands: short, common requests that FreeDive does at once, with
no model and no screenshot ("rola pra baixo", "nova aba", "abre o Chrome").

A request is matched as a whole: after polite words are taken off, the rest
must be one of the phrases below, in Portuguese, English or Spanish. Anything
else, or anything longer, goes to the model as before. Only safe steps are
here: scrolling, tabs, history, zoom, opening an app or a folder, selecting
and copying. Typing, Enter, deleting and sending always go through the model
and its review.

`match(text)` returns an Action, or None. Pure: the OS layer (winapi,
linuxapi) carries it out.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from i18n import tr

SCROLL_NOTCHES = 5  # one "rola pra baixo": five wheel notches
SCROLL_SMALL = 2  # "um pouco"
MORE_SECONDS = 15.0  # "mais um pouco" repeats the last scroll within this time


@dataclass(frozen=True)
class Action:
    kind: str  # keys | scroll | open | again
    label: str  # what it does, in Portuguese, for the bar and the history
    keys: tuple[str, ...] = ()  # kind keys: one combo, e.g. ("ctrl", "t")
    notches: int = 0  # kind scroll: + down, - up
    target: str = ""  # kind open: an app or a shell folder
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- normalizing

_LEAD = re.compile(
    r"^(?:(?:free ?dive|ei|hey|oi|ola|hola|ok|okay)\s+)?"
    r"(?:(?:por favor|please|por favor,?)\s+)?"
    r"(?:(?:voce pode|vc pode|pode|consegue|da pra|could you|can you|would you|puedes|podrias|me)\s+)?",
)
_TAIL = re.compile(r"\s+(?:por favor|please|pra mim|para mim|pa mim|ai|agora|now|ahora|aqui)$")


def normalize(text: str) -> str:
    """Lower case, no accents or punctuation, polite words off."""
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9+ ]+", " ", t)
    t = " ".join(t.split())
    for _ in range(3):
        before = t
        t = _LEAD.sub("", t).strip()
        t = _TAIL.sub("", t).strip()
        if t == before:
            break
    return t


# ---------------------------------------------------------------- the phrases

_NUM = {"um": 1, "uma": 1, "one": 1, "uno": 1, "una": 1, "primeira": 1, "first": 1, "primera": 1,
        "dois": 2, "duas": 2, "two": 2, "dos": 2, "segunda": 2, "second": 2,
        "tres": 3, "three": 3, "terceira": 3, "third": 3, "tercera": 3,
        "quatro": 4, "four": 4, "cuatro": 4, "cinco": 5, "five": 5,
        "seis": 6, "six": 6, "sete": 7, "seven": 7, "siete": 7, "oito": 8, "eight": 8, "ocho": 8}

_DOWN = r"(?:baixo|down|abajo)"
_UP = r"(?:cima|up|arriba)"
_LITTLE = r"(?:(?:um|uma) (?:pouco|pouquinho)|a (?:bit|little)|un poco|un poquito)"

# Each entry: (regex on the normalized text, builder). First match wins.
_RULES: list[tuple[re.Pattern, object]] = []


def _rule(pattern: str):
    def add(fn):
        _RULES.append((re.compile(rf"^(?:{pattern})$"), fn))
        return fn
    return add


def _scroll(n: int, label: str) -> Action:
    return Action("scroll", label, notches=n)


@_rule(rf"(?:rola(?:r)?|scroll|desplaza(?:r|te)?|baja|desce(?:r)?) (?:a pagina |the page |la pagina )?{_LITTLE}"
       rf"(?: (?:pra|para|hacia)?\s?{_DOWN})?|(?:rola(?:r)?|scroll|desplaza(?:r|te)?) (?:a pagina |the page |la pagina )?"
       rf"(?:pra |para |hacia )?{_DOWN} {_LITTLE}|desce {_LITTLE}|scroll down {_LITTLE}")
def _down_small(m):
    return _scroll(SCROLL_SMALL, tr("Rolar um pouco para baixo"))


@_rule(rf"(?:rola(?:r)?|scroll|desplaza(?:r|te)?|sube|sobe) (?:a pagina |the page |la pagina )?{_LITTLE} "
       rf"(?:pra |para |hacia )?{_UP}|(?:rola(?:r)?|scroll|desplaza(?:r|te)?) (?:a pagina |the page |la pagina )?"
       rf"(?:pra |para |hacia )?{_UP} {_LITTLE}|sobe {_LITTLE}|sube {_LITTLE}")
def _up_small(m):
    return _scroll(-SCROLL_SMALL, tr("Rolar um pouco para cima"))


@_rule(rf"(?:rola(?:r)?|scroll|desplaza(?:r|te)?|move) (?:a pagina |the page |la pagina )?(?:pra |para |hacia )?{_DOWN}"
       rf"|desce(?:r)?(?: a pagina)?|baja(?: la pagina)?|page down|pagina abajo")
def _down(m):
    return _scroll(SCROLL_NOTCHES, tr("Rolar para baixo"))


@_rule(rf"(?:rola(?:r)?|scroll|desplaza(?:r|te)?|move) (?:a pagina |the page |la pagina )?(?:pra |para |hacia )?{_UP}"
       rf"|sobe(?:r)?(?: a pagina)?|sube(?: la pagina)?|page up|pagina arriba")
def _up(m):
    return _scroll(-SCROLL_NOTCHES, tr("Rolar para cima"))


@_rule(r"mais um pouco|um pouco mais|mais um pouquinho|um pouquinho mais|a (?:bit|little) more|un poco mas")
def _again(m):
    return Action("again", tr("Mais um pouco"))


@_rule(r"(?:vai|volta|sobe) (?:pro|para o|ao) (?:topo|inicio|comeco)(?: da pagina)?|(?:scroll|go) to the top"
       r"|ve al (?:inicio|principio)|sube al principio")
def _top(m):
    return Action("keys", tr("Ir para o topo"), keys=("ctrl", "home"))


@_rule(r"(?:vai|desce) (?:pro|para o|ao) (?:fim|final)(?: da pagina)?|(?:scroll|go) to the (?:bottom|end)"
       r"|ve al final|baja al final")
def _bottom(m):
    return Action("keys", tr("Ir para o fim"), keys=("ctrl", "end"))


@_rule(r"(?:abre |abrir |abra |open |opens |open a |abre una |abrir una )?(?:uma )?(?:nova aba|new tab|nueva pestana)")
def _new_tab(m):
    return Action("keys", tr("Nova aba"), keys=("ctrl", "t"))


@_rule(r"(?:reabre|reabrir|reopen|reabre la) (?:a )?(?:aba fechada|ultima aba fechada|closed tab|last closed tab"
       r"|pestana cerrada)")
def _reopen(m):
    return Action("keys", tr("Reabrir a aba fechada"), keys=("ctrl", "shift", "t"))


@_rule(r"(?:vai (?:pra|para) a )?(?:proxima aba|aba seguinte)|next tab|(?:go to the )?next tab|siguiente pestana"
       r"|pestana siguiente")
def _next_tab(m):
    return Action("keys", tr("Próxima aba"), keys=("ctrl", "tab"))


@_rule(r"(?:(?:volta|vai) (?:pra|para)(?: a)? )?aba anterior|previous tab|(?:go to the )?previous tab|pestana anterior")
def _prev_tab(m):
    return Action("keys", tr("Aba anterior"), keys=("ctrl", "shift", "tab"))


@_rule(r"(?:vai (?:pra|para) a |muda (?:pra|para) a )?ultima aba|(?:go to the |switch to the )?last tab|ultima pestana")
def _last_tab(m):
    return Action("keys", tr("Última aba"), keys=("ctrl", "9"))


@_rule(r"(?:(?:vai|muda|volta|go|switch|ve|cambia) )?(?:(?:pra|para|to|a) )?(?:(?:a|the|la) )?"
       r"(?:aba|tab|pestana) (?:numero |number )?(?P<n>[1-8]|um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|one|two"
       r"|three|four|five|six|seven|eight|uno|una|dos|cuatro|siete|ocho)"
       r"|(?:vai (?:pra|para) a )?(?P<o>primeira|segunda|terceira) aba")
def _tab_n(m):
    raw = m.group("n") or m.group("o")
    n = int(raw) if raw.isdigit() else _NUM[raw]
    return Action("keys", tr("Aba {n}", n=n), keys=("ctrl", str(n)))


@_rule(r"volta(?:r)?(?: a pagina| uma pagina| pagina)?|pagina anterior|go back|back|vuelve(?: atras)?|atras|regresa")
def _back(m):
    return Action("keys", tr("Voltar"), keys=("alt", "left"))


@_rule(r"avanca(?:r)?(?: a pagina| uma pagina)?|proxima pagina|go forward|forward|adelante|avanza")
def _forward(m):
    return Action("keys", tr("Avançar"), keys=("alt", "right"))


@_rule(r"(?:atualiza|recarrega|atualizar|recarregar)(?: a pagina)?|reload(?: the page)?|refresh(?: the page)?"
       r"|(?:recarga|actualiza)(?: la pagina)?")
def _reload(m):
    return Action("keys", tr("Recarregar a página"), keys=("f5",))


@_rule(r"(?:vai (?:pra|para) a )?barra de endereco|address bar|barra de direcciones")
def _address(m):
    return Action("keys", tr("Barra de endereço"), keys=("ctrl", "l"))


@_rule(r"(?:procura|buscar|busca|pesquisa) na pagina|find on (?:the )?page|buscar en la pagina")
def _find(m):
    return Action("keys", tr("Procurar na página"), keys=("ctrl", "f"))


@_rule(r"(?:aumenta|aumentar|mais)(?: o)? zoom|da (?:um )?zoom|zoom in|mas zoom|aumenta(?:r)? el zoom|acerca")
def _zoom_in(m):
    return Action("keys", tr("Aumentar o zoom"), keys=("ctrl", "+"))


@_rule(r"(?:diminui|diminuir|menos)(?: o)? zoom|zoom out|menos zoom|(?:disminuye|reduce)(?: el)? zoom|aleja")
def _zoom_out(m):
    return Action("keys", tr("Diminuir o zoom"), keys=("ctrl", "-"))


@_rule(r"zoom normal|tira o zoom|volta o zoom(?: ao normal)?|reset(?: the)? zoom|restablece el zoom|zoom al 100")
def _zoom_reset(m):
    return Action("keys", tr("Zoom normal"), keys=("ctrl", "0"))


@_rule(r"seleciona(?:r)? tudo|select all|selecciona(?:r)? todo")
def _select_all(m):
    return Action("keys", tr("Selecionar tudo"), keys=("ctrl", "a"))


@_rule(r"copia(?:r)?(?: isso| o texto| a selecao)?|copy(?: that| it| the selection)?|copia(?: eso| la seleccion)?")
def _copy(m):
    return Action("keys", tr("Copiar"), keys=("ctrl", "c"))


@_rule(r"desfaz(?:er)?|undo|deshace(?:r)?")
def _undo(m):
    return Action("keys", tr("Desfazer"), keys=("ctrl", "z"))


@_rule(r"(?:troca|trocar|alterna|alternar|muda|mudar) (?:de )?janela|switch (?:apps|windows)"
       r"|cambia(?:r)? de ventana|alt tab")
def _switch(m):
    return Action("keys", tr("Trocar de janela"), keys=("alt", "tab"))


@_rule(r"mostra(?:r)? a area de trabalho|show (?:the )?desktop|muestra el escritorio|minimiza tudo")
def _desktop(m):
    return Action("keys", tr("Mostrar a área de trabalho"), keys=("win", "d"))


# Apps and folders FreeDive may open. The value is what the OS layer opens.
APPS = {
    "chrome": ("Google Chrome", "chrome"), "google chrome": ("Google Chrome", "chrome"),
    "navegador": ("o navegador", "browser"), "browser": ("o navegador", "browser"),
    "edge": ("Microsoft Edge", "msedge"), "microsoft edge": ("Microsoft Edge", "msedge"),
    "firefox": ("Firefox", "firefox"),
    "calculadora": ("Calculadora", "calc"), "calculator": ("Calculadora", "calc"),
    "bloco de notas": ("Bloco de Notas", "notepad"), "notepad": ("Bloco de Notas", "notepad"),
    "bloc de notas": ("Bloco de Notas", "notepad"),
    "explorador de arquivos": ("Explorador de Arquivos", "explorer"), "explorador": ("Explorador de Arquivos", "explorer"),
    "file explorer": ("Explorador de Arquivos", "explorer"), "explorer": ("Explorador de Arquivos", "explorer"),
    "explorador de archivos": ("Explorador de Arquivos", "explorer"), "arquivos": ("Explorador de Arquivos", "explorer"),
    "configuracoes": ("Configurações", "settings"), "settings": ("Configurações", "settings"),
    "configuracion": ("Configurações", "settings"),
    "word": ("Word", "winword"), "excel": ("Excel", "excel"), "powerpoint": ("PowerPoint", "powerpnt"),
    "whatsapp": ("WhatsApp", "whatsapp"), "teams": ("Teams", "teams"), "spotify": ("Spotify", "spotify"),
    "vs code": ("VS Code", "code"), "vscode": ("VS Code", "code"), "visual studio code": ("VS Code", "code"),
}
FOLDERS = {
    "downloads": ("Downloads", "downloads"), "transferencias": ("Downloads", "downloads"),
    "descargas": ("Downloads", "downloads"),
    "documentos": ("Documentos", "documents"), "documents": ("Documentos", "documents"),
    "area de trabalho": ("Área de Trabalho", "desktop"), "desktop": ("Área de Trabalho", "desktop"),
    "escritorio": ("Área de Trabalho", "desktop"),
    "imagens": ("Imagens", "pictures"), "fotos": ("Imagens", "pictures"), "pictures": ("Imagens", "pictures"),
    "imagenes": ("Imagens", "pictures"),
    "videos": ("Vídeos", "videos"), "musicas": ("Músicas", "music"), "music": ("Músicas", "music"),
    "musica": ("Músicas", "music"),
}
_OPEN = r"(?:abre|abrir|abra|abri|inicia|open|launch|start|abre el|abre la|abrir el|abrir la)"
_ART = r"(?:o |a |os |as |el |la |the |my |meu |minha |meus |minhas |mi |mis )?"


@_rule(rf"{_OPEN} {_ART}(?:pasta |folder |carpeta )?(?:de |do |da |dos |das )?{_ART}(?P<f>" +
       "|".join(sorted(FOLDERS, key=len, reverse=True)) + r")(?: folder)?")
def _folder(m):
    name, target = FOLDERS[m.group("f")]
    return Action("open", tr("Abrir a pasta {name}", name=tr(name)), target="folder:" + target)


@_rule(rf"{_OPEN} {_ART}(?:app |aplicativo |programa |aplicacion )?(?P<a>" +
       "|".join(re.escape(k) for k in sorted(APPS, key=len, reverse=True)) + r")(?: app)?")
def _app(m):
    name, target = APPS[m.group("a")]
    return Action("open", tr("Abrir {name}", name=tr(name)), target="app:" + target)


_MORE_NUM = {"nove": 9, "nine": 9, "nueve": 9, "dez": 10, "ten": 10, "diez": 10, "onze": 11, "eleven": 11, "once": 11,
             "doze": 12, "twelve": 12, "doce": 12, "treze": 13, "thirteen": 13, "trece": 13, "quatorze": 14,
             "catorze": 14, "fourteen": 14, "catorce": 14, "quinze": 15, "fifteen": 15, "quince": 15,
             "dezesseis": 16, "sixteen": 16, "dieciseis": 16, "dezessete": 17, "seventeen": 17, "diecisiete": 17,
             "dezoito": 18, "eighteen": 18, "dieciocho": 18, "dezenove": 19, "nineteen": 19, "diecinueve": 19,
             "vinte": 20, "twenty": 20, "veinte": 20}
_NUM_WORDS = "|".join(sorted({**_NUM, **_MORE_NUM}, key=len, reverse=True))


@_rule(r"(?:mostra(?:r)?|mostre|exibe|show|muestra(?:r)?|pon) (?:os |the |los )?(?:numeros|numbers)(?: nos botoes)?"
       r"|numera(?:r)? (?:os )?botoes|numeros|numbers")
def _numbers_show(m):
    return Action("numbers", tr("Mostrar os números"), extra={"do": "show"})


@_rule(r"(?:esconde(?:r)?|tira(?:r)?|some com|hide|oculta(?:r)?|quita(?:r)?) (?:os |the |los )?(?:numeros|numbers)")
def _numbers_hide(m):
    return Action("numbers", tr("Esconder os números"), extra={"do": "hide"})


@_rule(rf"(?:clica(?:r)?|clique|aperta(?:r)?|toca(?:r)?|click|press|tap|haz clic|pulsa(?:r)?|dale)"
       rf"(?: (?:no|na|em|on|en|el|la|o|a))?(?: (?:numero|number|botao|button|boton))? (?P<n>\d{{1,2}}|{_NUM_WORDS})"
       rf"|(?:numero|number) (?P<m>\d{{1,2}}|{_NUM_WORDS})")
def _numbers_click(m):
    raw = m.group("n") or m.group("m")
    n = int(raw) if raw.isdigit() else {**_NUM, **_MORE_NUM}[raw]
    return Action("numbers", tr("Clicar no {n}", n=n), extra={"do": "click", "n": n})


def match(text: str) -> Action | None:
    """The instant action for the whole request, or None (the model takes it)."""
    t = normalize(text)
    if not t or len(t) > 60:
        return None
    for rx, build in _RULES:
        m = rx.match(t)
        if m:
            return build(m)
    return None
