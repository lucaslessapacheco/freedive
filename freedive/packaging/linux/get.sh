#!/usr/bin/env bash
# FreeDive for Linux in one line, no Rust and no compiler:
#
#   curl -fsSL https://freedive.run/linux.sh | bash
#
# Downloads the newest FreeDive-linux-x86_64.tar.gz from the project's GitHub
# Releases, checks it against its SHA-256, unpacks it in a temporary folder and
# runs its install.sh (into ~/.local/share/freedive, no sudo). Options go to
# install.sh: curl -fsSL https://freedive.run/linux.sh | bash -s -- --no-voice-model
set -euo pipefail
# Messages in the computer's language: Portuguese, or English for the rest.
case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in pt*) PT=1 ;; *) PT= ;; esac
m() { if [ -n "$PT" ]; then printf '%s' "$1"; else printf '%s' "$2"; fi; }

REPO=lucaslessapacheco/freedive
NAME=FreeDive-linux-x86_64.tar.gz
URL="https://github.com/$REPO/releases/latest/download"
fail() { printf '%s: %s\n' "$(m "Não deu" "Failed")" "$1" >&2; exit 1; }
[ "$(uname -s)" = Linux ] || fail "$(m "este instalador é para Linux" "this installer is for Linux")"
[ "$(uname -m)" = x86_64 ] || fail "$(m "por enquanto o pacote pronto é só para x86_64 (instale pelo código: veja o README)" "the ready-made package is x86_64 only for now (install from the source: see the README)")"
command -v curl >/dev/null || fail "$(m "falta o curl" "curl is missing")"
command -v sha256sum >/dev/null || fail "$(m "falta o sha256sum (coreutils)" "sha256sum is missing (coreutils)")"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
echo "$(m "Baixando o FreeDive..." "Downloading FreeDive...")"
curl -fsSL --proto '=https' --tlsv1.2 "$URL/$NAME" -o "$TMP/$NAME" || fail "$(m "o download falhou" "the download failed")"
curl -fsSL --proto '=https' --tlsv1.2 "$URL/$NAME.sha256" -o "$TMP/$NAME.sha256" || fail "$(m "o download do SHA-256 falhou" "the SHA-256 download failed")"
( cd "$TMP" && sha256sum -c --quiet "$NAME.sha256" ) || fail "$(m "o arquivo baixado não confere com o SHA-256" "the downloaded file does not match its SHA-256")"
tar -xzf "$TMP/$NAME" -C "$TMP"
bash "$TMP/FreeDive-linux-x86_64/install.sh" "$@"
