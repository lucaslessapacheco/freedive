#!/usr/bin/env bash
# FreeDive for Linux: installs from this checkout, or from the ready-made
# package (FreeDive-linux-x86_64.tar.gz, with the client already built), into
# your home folder, no sudo.
#
#   bash freedive/install.sh [--dest DIR] [--no-voice-model] [--no-launch] [--keep-build]
#
# What it does (the same steps as install.ps1 on Windows):
#   1. checks Rust (cargo), a C compiler, uv or Python 3.12+, and tells you what is missing
#   2. the brain: a Python 3.12 environment in DIR/runtime with FreeDive and its
#      exact pins (pyproject.toml), on-device speech, and the Linux app's two
#      extras (python-xlib, SecretStorage)
#   3. the native client: cargo build --locked of clients/linux (with Wayland
#      capture when libpipewire's headers are there)
#   4. the app files in DIR/app, the `freedive` command in ~/.local/bin, and
#      FreeDive in your applications menu
#
# Default DIR: ~/.local/share/freedive. Nothing outside DIR, ~/.local/bin/freedive
# and ~/.local/share/applications/freedive.desktop is written; uninstall.sh
# removes all of it. Downloads: Python packages, Rust crates (both pinned), and
# the speech model (about 670 MB, checked against its SHA-256) unless --no-voice-model.
set -euo pipefail
# Messages in the computer's language: Portuguese, or English for the rest.
case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in pt*) PT=1 ;; *) PT= ;; esac
m() { if [ -n "$PT" ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }


ROOT=$(cd "$(dirname "$0")/.." && pwd)
DEST="${FREEDIVE_DEST:-$HOME/.local/share/freedive}"
VOICE=1
LAUNCH=1
KEEP_BUILD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dest) DEST="$2"; shift 2 ;;
    --no-voice-model) VOICE=0; shift ;;
    --no-launch) LAUNCH=0; shift ;;
    --keep-build) KEEP_BUILD=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "$(m "opção desconhecida: $1" "unknown option: $1")" >&2; exit 2 ;;
  esac
done

BIN_DIR="$HOME/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
STEP=0
step() { STEP=$((STEP + 1)); printf '\n[%s/4] %s\n' "$STEP" "$1"; }
fail() { printf '\n%s: %s\n' "$(m "Não deu" "Failed")" "$1" >&2; exit 1; }
warn() { printf '  %s: %s\n' "$(m "aviso" "note")" "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

[ "$(uname -s)" = "Linux" ] || fail "$(m "este instalador é para Linux (no Windows use install.ps1)" "this installer is for Linux (on Windows use install.ps1)")"
# The ready-made package brings the client built (bin/): no Rust and no compiler then.
PREBUILT=0
[ -x "$ROOT/bin/freedive-linux" ] && PREBUILT=1
[ -f "$ROOT/pyproject.toml" ] && { [ -d "$ROOT/clients/linux" ] || [ "$PREBUILT" = 1 ]; } ||
  fail "$(m "rode a partir da pasta do FreeDive (git clone ou o pacote para Linux)" "run it from FreeDive's folder (git clone or the Linux package)")"

# ---------------------------------------------------------------- 1. checks
step "$(m "Conferindo o que precisa" "Checking what it needs")"
if [ "$PREBUILT" = 0 ]; then
  have cargo || fail "$(m "falta o Rust. Instale com: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh" "Rust is missing. Install it with: curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh")"
  have cc || have gcc || have clang || fail "$(m "falta um compilador C. Ubuntu/Debian: sudo apt install build-essential  ·  Fedora: sudo dnf install gcc" "a C compiler is missing. Ubuntu/Debian: sudo apt install build-essential  ·  Fedora: sudo dnf install gcc")"
fi
PYTHON=""
if ! have uv; then
  for p in python3.13 python3.12 python3; do
    if have "$p" && "$p" -c 'import sys, venv; sys.exit(0 if (3, 12) <= sys.version_info[:2] < (3, 14) else 1)' 2>/dev/null; then
      PYTHON=$(command -v "$p"); break
    fi
  done
  [ -n "$PYTHON" ] || fail "$(m "falta o uv (ou Python 3.12/3.13 com venv). Instale o uv com: curl -LsSf https://astral.sh/uv/install.sh | sh" "uv is missing (or Python 3.12/3.13 with venv). Install uv with: curl -LsSf https://astral.sh/uv/install.sh | sh")"
fi
BROWSER=""
for b in chromium chromium-browser google-chrome google-chrome-stable microsoft-edge microsoft-edge-stable brave-browser brave; do
  have "$b" && BROWSER="$b" && break
done
[ -n "$BROWSER" ] || warn "$(m "nenhum navegador Chromium encontrado (Chromium, Chrome, Edge ou Brave): a janela do FreeDive abre num deles" "no Chromium browser found (Chromium, Chrome, Edge or Brave): FreeDive's window opens in one of them")"
have parec || have arecord || warn "$(m "sem parec nem arecord: o microfone direto não funciona (a voz pela janela funciona)" "no parec and no arecord: the direct microphone does not work (voice through the window does)")"
FEATURES=""
# The package's client with Wayland capture needs libpipewire and a recent glibc:
# it is used only where every library it links loads (ldd finds them all).
PIPEWIRE_OK=0
if [ "$PREBUILT" = 1 ] && [ -x "$ROOT/bin/freedive-linux-pipewire" ] && have ldd &&
   ldd "$ROOT/bin/freedive-linux-pipewire" >/dev/null 2>&1 &&
   ! ldd "$ROOT/bin/freedive-linux-pipewire" 2>&1 | grep -q 'not found'; then
  PIPEWIRE_OK=1
fi
if [ "$PREBUILT" = 1 ]; then
  [ "$PIPEWIRE_OK" = 1 ] ||
    warn "$(m "sem a biblioteca do PipeWire (ou com uma glibc antiga): no Wayland a captura de tela fica de fora (no X11 funciona)" "no PipeWire library (or an old glibc): no screen capture on Wayland (X11 works)")"
  echo "$(m "  Python ok, cliente já compilado${BROWSER:+, navegador: $BROWSER}" "  Python ok, client already built${BROWSER:+, browser: $BROWSER}")"
else
  if have pkg-config && pkg-config --exists libpipewire-0.3 && have clang; then
    FEATURES="--features pipewire"
  else
    warn "$(m "sem libpipewire-0.3-dev e clang: no Wayland a captura de tela fica de fora (no X11 funciona)" "no libpipewire-0.3-dev and clang: no screen capture on Wayland (X11 works)")"
  fi
  echo "$(m "  Rust, compilador e Python ok${BROWSER:+, navegador: $BROWSER}" "  Rust, compiler and Python ok${BROWSER:+, browser: $BROWSER}")"
fi

# A running FreeDive from this folder stops before its files are replaced.
pkill -f "$DEST/app/freedive_app.pyw" 2>/dev/null || true
pkill -f "$DEST/bin/freedive-linux" 2>/dev/null || true
mkdir -p "$DEST/app" "$DEST/bin" "$DEST/data"
chmod 700 "$DEST" "$DEST/data"

# ---------------------------------------------------------------- 2. brain
step "$(m "Instalando o cérebro (Python) em $DEST/runtime" "Installing the brain (Python) in $DEST/runtime")"
RUNTIME="$DEST/runtime"
PY="$RUNTIME/bin/python3"
SRC_COPY="$DEST/brain-src"
rm -rf "$SRC_COPY"
mkdir -p "$SRC_COPY"
cp "$ROOT/pyproject.toml" "$ROOT/README.md" "$ROOT/LICENSE" "$SRC_COPY/"
( cd "$ROOT" && tar --exclude='__pycache__' --exclude='*.egg-info' -cf - src ) | ( cd "$SRC_COPY" && tar -xf - )
SPEC="freedive[local-stt,linux-app] @ file://$SRC_COPY"
if have uv; then
  export UV_LINK_MODE=copy
  [ -x "$PY" ] || uv venv --quiet --python 3.12 "$RUNTIME" || fail "$(m "uv venv falhou" "uv venv failed")"
  uv pip install --quiet --python "$PY" --reinstall-package freedive "$SPEC" || fail "$(m "a instalação do cérebro falhou" "installing FreeDive's brain failed")"
else
  [ -x "$PY" ] || "$PYTHON" -m venv "$RUNTIME" || fail "$(m "python -m venv falhou (Ubuntu: sudo apt install python3-venv)" "python -m venv failed (Ubuntu: sudo apt install python3-venv)")"
  "$PY" -m pip install --quiet --disable-pip-version-check --force-reinstall --no-deps "$SRC_COPY" || fail "$(m "a instalação do cérebro falhou" "installing FreeDive's brain failed")"
  "$PY" -m pip install --quiet --disable-pip-version-check "$SPEC" || fail "$(m "a instalação do cérebro falhou" "installing FreeDive's brain failed")"
fi
rm -rf "$SRC_COPY"
"$PY" -B -c "import freedive.cli, pydantic_core; print('  $(m "cérebro" "brain") ok')" || fail "$(m "o cérebro não carrega" "the brain does not load")"
"$PY" -B -c "import Xlib, secretstorage" || fail "$(m "faltam os módulos do app para Linux" "the app's Linux modules are missing")"
have tesseract || warn "$(m "sem tesseract: o escudo de privacidade fica desligado (Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-por)" "no tesseract: the privacy shield stays off (Ubuntu: sudo apt install tesseract-ocr tesseract-ocr-por)")"
"$PY" -B -c "import tkinter" 2>/dev/null || warn "$(m "este Python não tem tkinter: a gota na tela fica de fora (Ubuntu: sudo apt install python3-tk)" "this Python has no tkinter: no pointer on the screen (Ubuntu: sudo apt install python3-tk)")"
if "$PY" -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.runtime_available() else 1)"; then
  if [ "$VOICE" = 1 ] && ! "$PY" -B -c "from freedive.audio import local_speech as l; import sys; sys.exit(0 if l.installed('parakeet:v3') else 1)"; then
    echo "$(m "  baixando o modelo de voz local (cerca de 670 MB, uma vez só)..." "  downloading the local speech model (about 670 MB, once)...")"
    "$PY" -B -m freedive.cli speech-model install parakeet:v3 | tail -n 1 ||
      warn "$(m "o modelo de voz não baixou agora; o FreeDive oferece de novo em Configurações > Voz" "the speech model did not download now; FreeDive offers it again in Settings > Voice")"
  fi
  echo "$(m "  voz local ok" "  local speech ok")"
else
  warn "$(m "a voz local não carrega neste Python; a voz pelo seu plano (OpenAI) continua disponível" "local speech does not load in this Python; speech through OpenAI (your own key) is still available")"
fi

# ---------------------------------------------------------------- 3. client
if [ "$PREBUILT" = 1 ]; then
  step "$(m "Instalando o cliente nativo (já compilado)" "Installing the native client (already built)")"
  CLIENT="$ROOT/bin/freedive-linux"
  [ "$PIPEWIRE_OK" = 1 ] && CLIENT="$ROOT/bin/freedive-linux-pipewire"
  install -m 755 "$CLIENT" "$DEST/bin/freedive-linux"
else
  step "$(m "Compilando o cliente nativo (pode levar alguns minutos na primeira vez)" "Building the native client (a few minutes the first time)")"
  BUILD="$DEST/build"
  # shellcheck disable=SC2086 # FEATURES is one flag pair or nothing
  CARGO_TARGET_DIR="$BUILD" cargo build --locked --release --quiet --manifest-path "$ROOT/clients/Cargo.toml" \
    -p freedive-linux --bin freedive-linux $FEATURES || fail "$(m "a compilação do cliente falhou" "building the client failed")"
  install -m 755 "$BUILD/release/freedive-linux" "$DEST/bin/freedive-linux"
  [ "$KEEP_BUILD" = 1 ] || rm -rf "$BUILD"
fi
echo "$(m "  cliente ok" "  client ok")"

# ---------------------------------------------------------------- 4. app
step "$(m "Copiando o app e criando o atalho no menu" "Copying the app and adding it to the menu")"
for f in freedive_app.pyw app_paths.py i18n.py lang_en.json app_brain.py app_voice.py app_run.py app_features.py app_window.py freedive_core.py overlay.py companion.py instant.py routines.py numbered.py lessons.py app_lessons.py sheet.py app_agents.py mcp_server.py linuxapi.py x11layer.py ui.html logo.svg icon.png; do
  install -m 644 "$ROOT/freedive/app/$f" "$DEST/app/$f"
done
install -m 755 "$ROOT/freedive/uninstall.sh" "$DEST/uninstall.sh"
install -m 644 "$ROOT/freedive/README.md" "$DEST/README.md"
install -m 644 "$ROOT/LICENSE" "$DEST/LICENSE.txt"

mkdir -p "$BIN_DIR" "$APPS_DIR"
cat >"$BIN_DIR/freedive" <<EOF
#!/bin/sh
# FreeDive (installed by freedive/install.sh). freedive --bar / --voice: the shortcuts.
exec "$PY" -B "$DEST/app/freedive_app.pyw" "\$@"
EOF
chmod 755 "$BIN_DIR/freedive"
cat >"$APPS_DIR/freedive.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=FreeDive
Comment=Say what to do on the screen
Comment[pt_BR]=Diga o que fazer na tela
Exec=$BIN_DIR/freedive
Icon=$DEST/app/icon.png
Terminal=false
Categories=Utility;Accessibility;
StartupWMClass=FreeDive
EOF
have update-desktop-database && update-desktop-database -q "$APPS_DIR" 2>/dev/null || true
echo "$(m "  app ok: procure FreeDive no menu, ou rode: freedive" "  app ok: look for FreeDive in the menu, or run: freedive")"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "$(m "$BIN_DIR não está no PATH: o comando é $BIN_DIR/freedive" "$BIN_DIR is not in PATH: the command is $BIN_DIR/freedive")" ;; esac

if [ "$LAUNCH" = 1 ]; then
  setsid -f "$BIN_DIR/freedive" >/dev/null 2>&1 </dev/null || true
  echo
  echo "$(m "Pronto. O FreeDive abriu. Ctrl+Espaço traz a janela; Ctrl+Shift+Espaço liga a voz." "Done. FreeDive is open. Ctrl+Space brings the window; Ctrl+Shift+Space turns the microphone on.")"
else
  echo
  echo "$(m "Pronto." "Done.")"
fi
