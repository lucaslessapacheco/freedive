#!/usr/bin/env bash
# The installed Linux app, started for real on a virtual screen (CI: under
# xvfb-run and dbus-run-session). A fake browser stands in for Chromium: it
# records how it was started and stays up like a window would.
#
#   dbus-run-session -- xvfb-run -a bash freedive/tests/linux_smoke.sh
set -euo pipefail

DEST="${FREEDIVE_DEST:-$HOME/.local/share/freedive}"
WORK=$(mktemp -d)
APP_PID=""
cleanup() {
  [ -n "$APP_PID" ] && kill "$APP_PID" 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT
fail() { echo "::error::$1 | $(tail -n 6 "$WORK/app.log" 2>/dev/null | tr '\n' ' ' | cut -c1-900)"; echo "FAIL: $1" >&2; echo "--- app log" >&2; cat "$WORK/app.log" >&2 || true; exit 1; }

cat >"$WORK/browser" <<EOF
#!/bin/sh
printf '%s\n' "\$@" >"$WORK/browser-args"
exec sleep 300
EOF
chmod +x "$WORK/browser"

rm -f "$DEST/data/dev-url.txt"
export FREEDIVE_BROWSER="$WORK/browser" FREEDIVE_DEV=1 FREEDIVE_LAYER_FORCE=1 XDG_SESSION_TYPE=x11
"$HOME/.local/bin/freedive" >"$WORK/app.log" 2>&1 &
APP_PID=$!

for _ in $(seq 150); do
  [ -s "$DEST/data/dev-url.txt" ] && break
  kill -0 "$APP_PID" 2>/dev/null || fail "the app exited at start"
  sleep 0.2
done
[ -s "$DEST/data/dev-url.txt" ] || fail "no window URL after 30 s"
URL=$(cat "$DEST/data/dev-url.txt")
PORT=$(printf '%s' "$URL" | sed -E 's#http://127.0.0.1:([0-9]+)/.*#\1#')
TOKEN=$(printf '%s' "$URL" | sed -E 's#.*[?&]t=([^&]+).*#\1#')
echo "window server on port $PORT"

# To a file first: grep -q stops reading at the match, and curl then fails on the closed pipe.
curl -fsS --retry 10 --retry-connrefused --retry-delay 1 -o "$WORK/page.html" "$URL" || fail "the window page was not served"
grep -q "<title>FreeDive</title>" "$WORK/page.html" || fail "the window page did not load"
curl -fsS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$PORT/api/state" | grep -q 403 && true
STATE=$(curl -fsS -H "X-FD: $TOKEN" "http://127.0.0.1:$PORT/api/state") || fail "/api/state refused the token"
printf '%s' "$STATE" | python3 -c '
import json, sys
s = json.load(sys.stdin)
print("state keys:", ", ".join(sorted(s)[:12]), "...")
err = s.get("companion_error") or ""
if "Traceback" in err:
    print(err); sys.exit(1)
' || fail "the companion raised"
curl -fsS -H "X-FD: $TOKEN" "http://127.0.0.1:$PORT/api/apps" >/dev/null || fail "/api/apps failed"

grep -q -- "--app=$URL" "$WORK/browser-args" || fail "the browser did not get the --app window"
grep -q -- "--class=FreeDive" "$WORK/browser-args" || fail "the browser did not get the FreeDive window class"

# A second `freedive` hands its command to the running one and leaves at once.
timeout 10 "$HOME/.local/bin/freedive" --bar || fail "a second freedive did not hand over"
[ "$(pgrep -fc "$DEST/app/freedive_app.pyw")" = 1 ] || fail "a second FreeDive started"

kill -TERM "$APP_PID"
for _ in $(seq 50); do kill -0 "$APP_PID" 2>/dev/null || break; sleep 0.2; done
kill -0 "$APP_PID" 2>/dev/null && fail "the app did not stop on SIGTERM"
APP_PID=""
sleep 1
if pgrep -f "$DEST/runtime/bin/python3 -B -m freedive.cli serve" >/dev/null; then
  fail "the brain outlived the app"
fi
if grep -q "Traceback" "$WORK/app.log"; then
  fail "a Python error in the app log"
fi
echo "linux smoke ok"
