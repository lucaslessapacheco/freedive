<h1 align="center">
  <img src="assets/freedive/logo.png" alt="" width="112"><br>
  FreeDive
</h1>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows" alt="Windows 10 and 11">
  <img src="https://img.shields.io/badge/Linux-beta-FCC624?logo=linux&logoColor=black" alt="Linux (beta)">
  <a href="https://github.com/lucaslessapacheco/freedive/releases/latest"><img src="https://img.shields.io/github/downloads/lucaslessapacheco/freedive/total?label=downloads&color=4AA3DC" alt="Downloads of FreeDive-Setup.exe"></a>
  <img src="https://img.shields.io/badge/API%20key-not%20needed-1FA971" alt="No API key needed">
  <a href="https://freedive.run"><img src="https://img.shields.io/badge/site-freedive.run-4AA3DC" alt="freedive.run"></a>
  <a href="https://github.com/sponsors/lucaslessapacheco"><img src="https://img.shields.io/badge/sponsor-GitHub-E8756D?logo=githubsponsors&logoColor=white" alt="Sponsor on GitHub"></a>
  <a href="https://x.com/_freedive"><img src="https://img.shields.io/badge/follow-%40__freedive-0F1720?logo=x&logoColor=white" alt="Follow FreeDive on X"></a>
</p>

<p align="center"><b>A Skydive-style screen agent for Windows and Linux. Say it, it dives in.</b><br>
<a href="https://freedive.run">freedive.run</a></p>

<p align="center">
  <a href="https://github.com/lucaslessapacheco/freedive/releases/latest/download/FreeDive-Setup.exe"><img src="https://img.shields.io/badge/Download-Windows-0078D4?style=for-the-badge&logo=windows&logoColor=white" alt="Download for Windows (FreeDive-Setup.exe)" height="40"></a>
  &nbsp;
  <a href="https://github.com/lucaslessapacheco/freedive/releases/latest/download/FreeDive-linux-x86_64.tar.gz"><img src="https://img.shields.io/badge/Download-Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black" alt="Download for Linux (FreeDive-linux-x86_64.tar.gz)" height="40"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freedive/hero-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freedive/hero-light.png">
    <img src="assets/freedive/hero-light.png" alt="FreeDive at work: the bar at the top of the screen holds the request &quot;What's the euro worth in reais today?&quot; in Whole screen mode, and FreeDive's blue pointer dives to a browser's search field, leaving a trail of bubbles, with a tag beside it that reads &quot;Clicking the search field&quot;." width="820">
  </picture>
</p>

FreeDive is a voice and screen agent for Windows 10 and 11, and for Linux (beta). Press **Ctrl+Space**, say or type
what you want, and it looks at the screen, plans the steps and does them: in one app without
touching your mouse, or on the whole screen with a companion that dives to each spot before it
clicks. It runs on **the ChatGPT or Claude plan you already pay for**, through the Codex or Claude
Code CLI signed in on your PC, so no API key is needed. Speech is turned into text on your PC.

## Install

**Windows 10 or 11: [download FreeDive-Setup.exe](https://github.com/lucaslessapacheco/freedive/releases/latest/download/FreeDive-Setup.exe)**
and open it. No administrator, git, Rust or terminal. It installs into `%USERPROFILE%\FreeDive`,
adds a **FreeDive** shortcut to the Start menu (and, if you tick it, the desktop), and at the end
downloads a Python for FreeDive and the brain's libraries into that folder (internet needed once).
Tick "Download the on-device voice now" to get the speech model (about 670 MB) right away; else the
app offers it in Settings > Voice. Windows may warn that the publisher is unknown, because the
installer is not signed yet: More info, then Run anyway. Uninstall it from Windows' Apps list.

### Build from source

No administrator rights are needed.

```powershell
winget install Rustlang.Rustup          # Rust
winget install astral-sh.uv             # Python, managed by uv
# plus Visual Studio Build Tools with "Desktop development with C++"
git clone https://github.com/lucaslessapacheco/freedive
cd freedive
powershell -ExecutionPolicy Bypass -File freedive\install.ps1
```

The installer puts the Python brain, the native client and the app in `%USERPROFILE%\FreeDive`,
downloads the on-device speech model once (Parakeet v3, about 670 MB, checked against its
SHA-256), and adds a **FreeDive** shortcut to the Start menu and the desktop.

| Option | Does |
|---|---|
| `-Dest D:\Apps\FreeDive` | installs somewhere else |
| `-KeepBuild` | keeps the Rust build folder, so the next install is faster |
| `-NoVoiceModel` | skips the speech model download (the app offers it later) |
| `-NoShortcuts` | no Start menu or desktop shortcut |

### Linux (beta)

X11 or Wayland, into your home folder, no `sudo`, no Rust and no compiler. One line:

```bash
curl -fsSL https://freedive.run/linux.sh | bash
```

It downloads `FreeDive-linux-x86_64.tar.gz` from the latest release, checks its SHA-256 and runs its
`install.sh`. Or click **Download Linux** above, unpack it, and run `./install.sh` in the folder.
It needs Python 3.12 or 3.13 (Ubuntu 24.04 and Fedora have it; elsewhere install
[uv](https://docs.astral.sh/uv/) first) and, for the window, Chromium, Chrome, Edge or Brave:

```bash
sudo apt install python3-venv python3-tk chromium pulseaudio-utils   # Debian/Ubuntu
```

**From source** (to change the code): Rust, uv and a C compiler, then the same installer builds the
client itself:

```bash
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh   # Rust
curl -LsSf https://astral.sh/uv/install.sh | sh                  # Python, managed by uv
sudo apt install build-essential chromium pulseaudio-utils       # Debian/Ubuntu; Fedora: gcc chromium pulseaudio-utils
git clone https://github.com/lucaslessapacheco/freedive
cd freedive
bash freedive/install.sh
```

It installs into `~/.local/share/freedive`, adds the `freedive` command and a **FreeDive** entry
in your applications menu. Options: `--dest DIR`, `--no-voice-model`, `--keep-build`, `--no-launch`.
For Wayland screen capture, install `libpipewire-0.3-dev` and `clang` before it.

How it differs from Windows:

- **The window** opens in Chromium, Chrome, Edge or Brave (app mode).
- **Keys** go to the desktop keyring (GNOME Keyring, KWallet). Without one, use your ChatGPT or
  Claude plan, or Ollama.
- **Ctrl+Space** brings FreeDive's window forward on X11. Wayland does not let apps take the
  keyboard, so there the shortcut (a GNOME custom shortcut FreeDive creates) turns on the voice,
  and **Ctrl+Shift+Space** does the same everywhere. On KDE Wayland, make a shortcut to
  `freedive --bar` yourself.
- **The companion** needs a compositor (GNOME and KDE have one). On Wayland it rests in the corner
  of the screen instead of following the pointer. X11 has no way to keep it out of screenshots,
  so the model may see it.
- **The review pause** (cancel by touching the mouse) runs where the desktop reports input idle
  time: X11 and GNOME. Elsewhere every question waits for your answer in the window.

**First run.** FreeDive looks for a signed-in Codex CLI (your ChatGPT plan), then Claude Code
(your Claude plan), then a saved key; with none of them it starts on **Demo**, a scripted model
that needs no key and no network. Change it any time in Settings (the gear).

## Why FreeDive

- **Timings.** Each finished request has a "Tempos" panel: time to the first action, how long the
  model took to start and to write each step, how fast the screen reacted, and the total.
- **Click check.** When the screen changes after a click but not around the point clicked, the model
  is told to check the click landed before it goes on.
- **Privacy shield.** Before the screen goes to the AI, FreeDive covers ID numbers (CPF, CNPJ),
  card numbers, security codes and account balances, on your PC, with Windows' own text
  recognition (about 20 ms a frame) or, on Linux, Tesseract (`sudo apt install tesseract-ocr`). The model is told the boxes are FreeDive's and works around them.
- **Both plans, no key.** It runs on the ChatGPT or Claude plan you already pay for. With both
  signed in, when one hits its usage limit mid-request, the other goes on with the same step.
- **Instant.** Common commands ("rola pra baixo", "nova aba", "abre o Chrome") run in half a
  second with no model. See [Instant commands](#instant-commands).
- **Routines.** Record once and run it again: see [Routines](#routines).
- **Before and after.** Each Whole screen or In app request keeps a picture of the screen before
  and after, on your PC only (the latest 20), so you can check what changed.
- **Teaches instead of doing.** Guide mode points and explains where to click: for learning a new
  system, or for anyone who finds the mouse hard.
- **Light.** A 14 MB installer, no administrator, runs on a modest PC.
- **For teams.** It fills in forms and works legacy systems that have no API, the way a person would.

## How it works

```mermaid
flowchart LR
    B[Ctrl+Space bar<br/>voice or typing] --> V[Speech to text<br/>on your PC]
    V --> R[Request<br/>+ the conversation<br/>+ your notes]
    B --> R
    R --> P[The brain<br/>plans one command per line]
    P -->|your ChatGPT or Claude plan,<br/>or an API key| M[(Model)]
    P --> G[Safety gate<br/>review, confirmation]
    G --> C[Windows client<br/>UI Automation, SendInput]
    C --> S[Your apps]
    S -->|screen frames,<br/>monitor of the active window| P
    C -.->|where it acts| D((Companion))
    U[You: Esc twice,<br/>mouse or keyboard] -.->|stop| C
```

- **The brain** (Python) is a planner that writes one command per line (`click`, `type`,
  `press`, `scroll`, `open`, ...), each line checked by the safety gate as it streams.
- **The client** is native, in Rust: Windows.Graphics.Capture for the
  screen, UI Automation to press, focus and fill controls, SendInput for the real keyboard and
  mouse, low-level hooks to notice you.
- **The app** (`freedive/`) is the part you see: the bar, the companion, the window and Settings.

## Features

- **The bar, as Skydive opens.** Ctrl+Space shows a bar at the top of the screen: speak or type,
  pick the mode, Stop, minimize. Drag it to a top corner and it stays there. See [The bar](#the-bar).
- **The companion.** FreeDive's own blue pointer, the logo, next to yours, that shows what FreeDive is
  doing, in the language of a dive: bubbles while it listens, water while it thinks, a dive to
  each spot before the click, a splash on it. Your pointer goes back where you left it. See
  [The companion](#the-companion).
- **Your plan, no key.** ChatGPT through the Codex CLI or Claude through Claude Code, each locked
  down to returning command lines. API keys work too: OpenAI, Anthropic, Google Gemini,
  OpenRouter, and Ollama on your PC. See [Models](#models).
- **Voice that stays on your PC.** Parakeet v3 (multilingual) or Whisper small run locally; nothing
  is sent. Talk in the room that is not meant for FreeDive is dropped.
- **A conversation, not one-shot commands.** Each request knows the last 15 minutes: what you
  asked, what it did, what it answered. "Open that email" works on the tab already open. Say a new
  instruction while it works and it switches to it.
- **Four modes.** Dry run, In app (your pointer never moves), Whole screen and Guide (points and
  draws, never acts). See [Modes](#modes).
- **Skydive's safety pattern.** Before sending or deleting it shows what it is about to do and
  waits 4 seconds; touch the mouse or keyboard to cancel. Payments, cards, passwords and sign-in
  need an explicit Yes. Esc twice stops everything. See [Safety](#safety).
- **Any number of monitors.** It sees the monitor of the active window and follows the app it
  brings forward. An app already open is brought forward, never started twice.
- **English or Portuguese.** The window, the bar and the replies follow the system's language, or the
  one you pick in Settings. You can ask in any language either way.
- **Memory.** "Remember that I use Chrome" becomes a note, kept on your PC, sent as context.
- **Live mode.** Always listening: on your plan (each sentence becomes a request), or with Gemini
  Live or OpenAI Realtime and a key.
- **Keys stay safe.** In Windows Credential Manager, encrypted by Windows; the window only ever
  shows a SHA-256 fingerprint, once.

## The bar

**Ctrl+Space** opens the bar at the top of the screen; the same shortcut, or its **X**, minimizes
it. Change the shortcut in Settings.

| Part | What it does |
|---|---|
| The field | Type a request and press **Enter**. While it works, type a new instruction. |
| Microphone | On, every sentence you say becomes a request. **Ctrl+D** turns it on and off. |
| Mode chip | Dry run, Guide or Whole screen; click to switch. |
| Stop | Ends the running request; the bar stays. **Esc twice** does the same. |
| The card below | What it heard, the step it is on, and its reply. |

The bar opens listening. A new instruction while a request runs stops that request and starts
the new one, which knows what the other did. A sentence that is talk in the room ("pass me the
car keys") is recognized and dropped without doing anything. Screen captures leave the bar out,
so the model never sees or clicks it.

## Instant commands

Short, common requests run at once, with no model and no screenshot (Whole screen; in Dry run it
only says what it would do). Said or typed, in Portuguese, English or Spanish, as the whole request:

| Say | Does |
|---|---|
| "rola pra baixo", "scroll down", "sobe", "um pouco pra baixo", "mais um pouco" | scrolls under the pointer |
| "vai pro topo", "go to the bottom" | Ctrl+Home, Ctrl+End |
| "nova aba", "próxima aba", "aba 3", "última aba", "reabre a aba fechada" | browser tabs |
| "volta", "avança", "atualiza a página", "barra de endereço", "procura na página" | browser |
| "aumenta o zoom", "zoom out", "zoom normal" | zoom |
| "seleciona tudo", "copia", "desfaz", "troca de janela", "mostra a área de trabalho" | keys |
| "abre o Chrome", "abre a calculadora", "abre o bloco de notas", "abre a pasta Downloads" | apps and folders |
| "mostra os números", "show the numbers" | a numbered badge on each clickable control of the window in front (up to 48, read with Windows UI Automation; Windows only for now) |
| "clica no 2", "click 12", "número 7" | clicks that control and puts the pointer back; never on Send, Delete, Pay or Sign out, and in Dry run it only says which |
| "esconde os números" | takes the badges away (they also go after 25 s) |

Anything longer, and anything that types, presses Enter, deletes or sends, goes to the model and its
review as before. For speech, a short request ends after 0.4 s of quiet and is transcribed during that
pause, so "rola pra baixo" acts about half a second after you stop talking.

## Routines

| Say or type | Does |
|---|---|
| "grava a rotina bom dia" ... "para de gravar" | records the requests in between |
| "cria a rotina bom dia: abre o Chrome; nova aba; abre a pasta Downloads" | saves it in one go |
| "roda a rotina bom dia" (or "rotina bom dia") | runs it, step by step |
| "lista as rotinas", "apaga a rotina bom dia" | lists, deletes |
| "faz de novo" | repeats the last request or routine |
| "roda a rotina bom dia todo dia às 9h", "... de segunda a sexta às 8h30", "tira o horário da rotina bom dia" | runs it at that time, in the mode it was scheduled in, while FreeDive is open |

Steps that are instant commands run with no model; the others go to the model as ordinary requests.
A step that does not finish stops the routine.

### Teach once (Windows)

Say "aprende a rotina fechamento" ("learn the routine closing"), or press **Teach**
in Settings, and do the task once. Say "pronto" ("done") or press Esc twice. FreeDive
then repeats it by the name of each button and field, without the AI. When a control is
not where it was, the AI does that one step and the routine goes on; after three of
those it stops and says at which step.

- You approve the whole list of steps once. If the steps change, it asks again.
  Payments and passwords are asked every time.
- Passwords are never read: the routine stops there, you type it and say "continua" ("continue").
- What you type in other fields is kept in `data/lessons.json` on your computer, so the
  routine can type it again. Do not teach with data you do not want saved there.
- A request you make three times in two weeks is offered as a routine.

**A spreadsheet, line by line.** Press **Spreadsheet** next to a taught routine and pick an
`.xlsx` or `.csv`. Columns go to the fields with the same name, and you can change that. One
yes covers every line; each line is tried once, and a report says which ones finished. Three
failures in a row stop it.

## Other AIs (MCP)

Claude, Codex, Cursor and other MCP clients on the same computer can ask FreeDive to do a
task on the screen. It is off until you turn on **Settings > Other AIs**, which also shows
the command to copy:

```
claude mcp add freedive -- "<FreeDive>\runtime\Scripts\python.exe" "<FreeDive>\app\mcp_server.py"
```

| Tool | What it does |
|---|---|
| `freedive_run` | asks for a task in Dry run, In app or Whole screen |
| `freedive_status` | the steps, the reply, and what waits for you |
| `freedive_routines` | the names of your routines |
| `freedive_stop` | stops the current task |

FreeDive has to be open. For these requests every sending, deleting and paying step is asked in
the FreeDive window, and the other AI cannot answer. It also cannot create, change or schedule routines,
add to the memory, or turn on Whole screen for you.

## The companion

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/freedive/companion-states-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="assets/freedive/companion-states-light.png">
    <img src="assets/freedive/companion-states-light.png" alt="The FreeDive companion in eight cards: Idle floats by the pointer; Listening, bubbles rise with your voice; Thinking, it fills with water; Working, it dives to the spot leaving bubbles; Click, a splash; Waiting, amber, its water drains with the countdown; Error, it drips once and says Can't find Search; Done, it comes up with a check.">
  </picture>
</p>

FreeDive's own pointer, the logo in blue, with a tag fastened beside it
holding a dot, the word and a stop button, and a speech bubble under the tag. It is always on
screen, floating by your pointer, and speaks the language of a dive:

| State | Looks | When |
|---|---|---|
| Idle | floats, as on the surface, following your pointer | nothing is running |
| Listening | bubbles rise from it with your voice; louder, more and bigger | you are speaking to it |
| Thinking | it fills with water that rises and falls | the model is planning |
| Working | it dives to the spot in an arc, leaving a trail of bubbles | it acts; the tag says the step |
| Click | a splash: flat rings and droplets where it clicked | the click |
| Waiting | amber; its water drains with the countdown | the review before sending or deleting |
| Error | it drips once; the tag says why in plain words | a request could not finish |
| Done | it comes up with a little jump, a check and a green splash | the request finished |

In Whole screen, the client waits for the pointer to land (0.14 to 0.3 s at the default speed) before it
clicks, then puts your pointer back where it was: the agent's cursor and yours never share.
Settings > Action speed picks how fast it dives: Deliberate, Balanced, Fast or Instant (default). In
Guide, pointing at something is the pointer diving there and staying a few seconds. It is drawn
with Pillow into a per-pixel-alpha window (soft edges, glow, shadow), screen captures leave it
out, and Settings > Companion on screen turns it off.

## Modes

| Mode | What it does | Your pointer | When you touch the mouse or keyboard |
|---|---|---|---|
| Dry run (default) | Plans and shows the steps. Clicks and types nothing. | untouched | nothing to stop |
| In app | Acts only inside the app you pick, through its own controls (UI Automation, messages to that app). Never opens another app or link. Only that app's windows are captured; the rest is black. | never moves | nothing: keep working in other apps |
| Whole screen | Your real keyboard and mouse, like a person, on any monitor. Asks you to accept its terms once. | FreeDive's pointer dives, your pointer comes back | you take over: it stops at once and lets go of held keys |
| Guide | Explains, points (FreeDive's pointer dives there) and draws circles, arrows and boxes. Never clicks or types. | never moves | nothing: follow along |

In every mode, **Esc twice** within one second stops everything.

## Safety

- **Review before sending or deleting, as Skydive does.** The pointer turns amber and its tag counts down
  with what it is about to do ("Send the message to Ana") and waits 2 seconds, once per request. Touch the mouse or
  keyboard and it is cancelled; otherwise it goes on.
- **An explicit Yes for what matters most.** Anything about payments, cards, Pix, banks,
  passwords, sign-in or verification codes waits for **Yes** in the window.
- **Your input wins.** In Whole screen, moving the mouse or typing stops the request at once, and
  the agent's own input is tagged so it never stops itself. It refuses to type while you hold
  Shift, Ctrl, Alt or Win.
- **Esc twice stops everything**, in every mode, and held keys and buttons are released.
- **In app stays in the app.** It never opens other apps or links.
- **Passwords stay out.** Password field values are never read or sent.
- **Its own things are invisible to the model.** The bar, the companion and Guide's
  drawings are excluded from every screen capture (`WDA_EXCLUDEFROMCAPTURE`), so it never clicks
  them.
- **The window is local only.** Its server listens on 127.0.0.1 with a new random token each run,
  and checks the Host header.

## Models

Each AI is one line in Settings. ChatGPT and Claude have a **CLI** switch:

| Choice | Uses | Needs |
|---|---|---|
| ChatGPT · CLI | your ChatGPT plan through the Codex CLI, locked down (no shell, apps, web search or MCP servers, read-only, ephemeral) | `codex login` once |
| Claude · CLI | your Claude plan through Claude Code, headless and locked down (no tools, MCP servers, hooks or saved session) | `claude` signed in once |
| ChatGPT · API, Claude · API | the OpenAI or Anthropic API | an API key |
| Google Gemini, OpenRouter | their APIs | an API key |
| Ollama | a model on your PC (`qwen3-vl` by default) | Ollama running |
| Demo | a scripted model, offline | nothing |

The CLI routes let you choose the model (for Claude: Sonnet, Opus, Haiku, Fable) and the effort
(Fast, Balanced, Thorough). Check that your plan's terms allow this use, especially before you
share FreeDive with others.

**Speech to text.** On your PC by default: Parakeet v3 (multilingual, about 670 MB) or Whisper
small (about 250 MB), downloaded once into `%USERPROFILE%\.freedive\models` and checked against
their SHA-256. A sentence takes about half a second. OpenAI's transcription is optional and needs
its key. Spoken replies (off by default) use a Windows voice.

**Live mode.** The Live button keeps listening. On your plan (the default, no key) the PC's voice
model cuts each sentence and each becomes a request; "para" stops the running one. With spoken
replies on and no headphones, FreeDive ignores its own voice coming back through the mic; with
headphones, turn on "Interromper falando" and starting to talk cuts the reply off. With a key,
Gemini Live or OpenAI Realtime hears you and watches the screen continuously.

## What leaves your computer

| What | Goes to | When |
|---|---|---|
| Screen frames (in In app: that app's windows only), with ID numbers, cards and balances covered by the privacy shield (Windows, and Linux with tesseract-ocr) | the model you picked (through the CLI, your OpenAI or Anthropic account) | once per planning turn, while a request runs |
| Before/after pictures of the screen | nowhere: `data\history`, the latest 20 requests | Whole screen and In app requests |
| The request, the conversation of the last 15 minutes, your notes | the same model | with each request |
| A taught routine (its steps and what it types) and a spreadsheet | nowhere: `data\lessons.json`; the spreadsheet is not kept | only a step whose control is missing goes to the same model, with that step's text and the screen |
| Your voice | by default nowhere: transcribed on your PC | unless you pick OpenAI's transcription or a realtime Live model |
| The action and the screen, for the safety check | OpenAI, when its key is saved (offline otherwise, and always offline with Ollama or Demo) | before clicks and typing |
| API keys | nowhere: Windows Credential Manager, entries `FreeDive/...` | handed only to the brain process FreeDive starts |

There is no telemetry: settings, notes and logs stay in `%USERPROFILE%\FreeDive\data`. A mode that
keeps the screen, the text and the voice on the PC whatever keys are saved is not validated yet, so
this page makes no such promise.

## Measured on a real PC

Single runs on a Windows 11 laptop with two monitors, Claude Opus through the Claude Code CLI,
from Enter to the answer. Not a benchmark.

| Request | Mode | Result | Time |
|---|---|---|---|
| Weather forecast on Google | In app (Chrome) | answered | 14 s |
| US dollar in reais | In app (Chrome) | R$ 5,77 | 9 s |
| Ibovespa | In app (Chrome) | 163,131.81, +0.41 % | 10 s |
| Champions League table | Whole screen | top five read back | 13 s |
| Euro in reais | Whole screen | R$ 6,16 | 15 s |
| "Capital of France?" | Dry run | Paris | 5 s |

The Whole screen runs were measured before the companion's flight; each click now waits 0.55 to
1.2 s for it to land (less on Fast).

## FreeDive compared

| | FreeDive | OpenAI Skydive | Opensky |
|---|---|---|---|
| Platform | Windows 10 and 11, Linux (beta) | macOS 26 or later, Windows 10 and 11 (since December 18) | macOS, Windows, Linux |
| Model | your ChatGPT or Claude plan, any API key, or local (Ollama) | OpenAI | your ChatGPT plan, API keys, or a local model |
| Needs | a ChatGPT or Claude plan you already have, or a key | ChatGPT Pro or Business Premium, with a weekly limit of hours (Plus and Business Standard: a trial until January 2) | a ChatGPT plan, a key, or nothing (local) |
| Your voice | turned into text on your PC | streamed as audio to OpenAI's model | turned into text on your computer (Mac, Windows); live mode sends it |
| Private data on screen | ID numbers, cards and balances covered before the screen leaves your PC | OpenAI says it does not keep the images | with the local model, nothing leaves |
| Without the AI | instant commands, scheduled routines, numbers on buttons | not stated | built-in commands run on the computer |
| Open source | yes, MIT | no | yes, MIT |
| Opens with | Ctrl+Space, a bar at the top | Control+Space, a panel at the top | |

Details as of December 2026, from [OpenAI's Skydive page](https://openai.com/index/meet-skydive/) and the
[Opensky README](https://github.com/saadkamal/opensky). FreeDive is not affiliated with either. On a Mac,
Opensky is a good pick: FreeDive does not run there yet.

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File $HOME\FreeDive\uninstall.ps1
```

It removes the shortcuts, the `FreeDive/...` keys in Credential Manager and the install folder.
`-KeepKeys` and `-KeepData` keep the keys and your settings.

On Linux: `bash ~/.local/share/freedive/uninstall.sh` (also removes the keyring entries and the
GNOME shortcuts; `--keep-keys`, `--keep-data`).

## FAQ

**Do I need an API key?** No. If the Codex CLI (ChatGPT) or Claude Code is signed in on your PC,
FreeDive uses your plan. Without either, Demo runs offline, and Ollama runs a model locally.

**Will it take over my mouse?** Only in Whole screen, which asks you to accept its terms once.
Even there, FreeDive's pointer dives to each spot and your pointer comes back after every click. Dry
run posts nothing, and In app acts through the app's own controls while your pointer stays put.

**Why does the window look like Edge?** It is an Edge app window (no address bar, no tabs), which
every Windows 11 PC has. So the microphone permission for the window is Edge's; it is asked once.

**It stopped as soon as I touched the mouse.** That is Whole screen's takeover: your input wins.
Keep your hands off until it finishes, or use In app, where you can keep working.

**Can it see my passwords?** Password field values are never read. The screen is sent to the
model you picked while a request runs, and to OpenAI for the safety check when its key is saved;
use In app to share one app only. See [What leaves your computer](#what-leaves-your-computer).

**Does it work with several monitors?** Yes. It sees the monitor of the active window, and when it
brings an app forward on another monitor, the next screenshot follows it.

## Roadmap

- A signed installer (today's FreeDive-Setup.exe is not signed yet).
- Pause and resume after a takeover, as Skydive does when you stop moving the pointer.
- Custom instructions in Settings ("use Outlook for email").
- More languages for the interface (English and Portuguese today; requests work in any language).

## Development

```powershell
# Python: one environment with the pinned dependencies, the tests' and the shield's.
# Keep it at a short path: the Windows OCR packages (shield) break past 260 characters.
uv venv --python 3.13 $HOME\.freedive-dev
uv pip install --python $HOME\.freedive-dev\Scripts\python.exe -e ".[dev,local-stt,shield]"
# The app's decisions, and the brain
& $HOME\.freedive-dev\Scripts\python.exe -m pytest freedive/tests tests --ignore=tests/test_install_script.py
# Rust: the native client (a short target folder avoids Windows' 260-character path limit)
$env:CARGO_TARGET_DIR = "$env:TEMP\fft"
cargo test --locked --manifest-path clients\Cargo.toml --workspace
cargo clippy --locked --manifest-path clients\Cargo.toml --workspace --all-targets -- -D warnings
```

| Path | What it is |
|---|---|
| `freedive/app/freedive_app.pyw` | the app: state, requests, the bar's and the companion's wiring |
| `freedive/app/app_*.py` | its parts: paths, the brain's process, voice, a request, instant actions and routines, taught routines, other AIs, the local server and window |
| `freedive/app/instant.py`, `routines.py`, `numbered.py` | instant commands, routines, numbers on the controls (no model) |
| `freedive/app/lessons.py`, `sheet.py`, `mcp_server.py` | taught routines, spreadsheets, the MCP server for other AIs |
| `freedive/app/freedive_core.py` | every decision, no UI (tested) |
| `freedive/app/companion.py` | the companion: its flight, states and drawing |
| `freedive/app/overlay.py` | the bar and Guide's drawings (Tk) |
| `freedive/app/ui.html` | the window and Settings |
| `freedive/app/winapi.py`, `linuxapi.py` | the OS calls, one module per OS with the same names |
| `freedive/app/x11layer.py` | Linux: the companion's and Guide's see-through layers |
| `freedive/install.ps1`, `uninstall.ps1` | install and remove on Windows |
| `freedive/install.sh`, `uninstall.sh` | install and remove on Linux |
| `clients/windows`, `clients/linux` | the native clients (Rust) |
| `src/freedive` | the brain (Python) |

`FREEDIVE_DEV=1` writes the window's address to `data/dev-url.txt` so a script can drive the
app; [freedive/README.md](freedive/README.md) has the app's internals.

## Sponsor

FreeDive is free and stays that way. If it saves you time, [sponsor it on GitHub](https://github.com/sponsors/lucaslessapacheco).

## License

MIT. See [LICENSE](LICENSE).
