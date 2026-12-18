#!/bin/bash
# Keep the Windows fast bridge resident: SSH master + tunnel + agent ping.
# Runs as a systemd service (chai-keepalive). Logs to keepalive.log beside this file.
export HOME="${HOME:-$HOME}"
DIR="$HOME/workspace/fastbridge"
LOG="$DIR/keepalive.log"
PORT=28765
SOCK="$HOME/.ssh/cm/win"
TOKEN_FILE="$HOME/.ssh/chaiagent_token"

log() {
  echo "$(date '+%F %T') $*" >> "$LOG"
  # bound log size
  if [ -f "$LOG" ] && [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 1048576 ]; then
    tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
}

agent_ok() {
  [ -f "$TOKEN_FILE" ] || return 1
  local tok; tok=$(cat "$TOKEN_FILE")
  curl --noproxy '*' -s -m 25 -X POST "http://127.0.0.1:$PORT/" -H 'Content-Type: application/json' \
    -H "X-Chai-Token: $tok" -d '{"op":"ping"}' 2>/dev/null | grep -q '"ok":true'
}

rebuild() {
  local proxy=""
  if [ -n "${HTTPS_PROXY:-}" ]; then proxy="$HTTPS_PROXY";
  elif [ -f "$HOME/.ssh/proxy_url" ]; then proxy=$(cat "$HOME/.ssh/proxy_url"); fi
  if [ -z "$proxy" ]; then log "no proxy known, cannot rebuild"; return 1; fi
  local PH PU PP
  read PH PU PP <<EOF
$(python3 -c "import urllib.parse,sys; u=urllib.parse.urlparse(sys.argv[1]); print(u.hostname, u.username, u.password)" "$proxy")
EOF
  local PC="socat - PROXY:$PH:%h:%p,proxyport=3130,proxyauth=$PU:$PP"
  mkdir -p "$HOME/.ssh/cm"
  ssh -S "$SOCK" -O exit user@your-host 2>/dev/null || true
  sleep 1
  rm -f "$SOCK"
  ssh -fN -M -S "$SOCK" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30 \
    -i "$HOME/.ssh/id_ed25519_win" -o "ProxyCommand=$PC" -o ControlPersist=0 \
    -o ServerAliveInterval=10 -o ServerAliveCountMax=30 -o ExitOnForwardFailure=yes \
    -L "$PORT:127.0.0.1:$PORT" user@your-host 2>>"$LOG"
  local rc=$?
  if [ $rc -eq 0 ]; then log "master rebuilt"; else log "rebuild failed rc=$rc"; fi
  return $rc
}

log "keepalive started"
while true; do
  if agent_ok; then
    sleep 20
  else
    log "agent ping failed, rebuilding tunnel"
    rebuild
    sleep 5
    if agent_ok; then log "tunnel restored"; else log "still down after rebuild"; sleep 25; fi
  fi
done
