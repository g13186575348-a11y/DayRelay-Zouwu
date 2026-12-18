#!/bin/bash
# Talk to ChaiAgent on the user's Windows desktop through a persistent SSH tunnel.
# Usage:
#   agent-client.sh ping
#   agent-client.sh windows
#   agent-client.sh shot [outfile.jpg] [hwnd]
#   agent-client.sh ps "<powershell script>"
#   agent-client.sh click <x> <y> [hwnd]
#   agent-client.sh type "<text>" [hwnd]
#   agent-client.sh uia <hwnd>
#   agent-client.sh batch <file.json>
set -u
TOKEN_FILE="$HOME/.ssh/chaiagent_token"
PORT=28765
SOCK="$HOME/.ssh/cm/win"

agent_ok() {
  local tok; tok=$(cat "$TOKEN_FILE" 2>/dev/null) || return 1
  curl --noproxy '*' -s -m 25 -X POST "http://127.0.0.1:$PORT/" -H 'Content-Type: application/json' \
    -H "X-Chai-Token: $tok" -d '{"op":"ping"}' 2>/dev/null | grep -q '"ok":true'
}

ensure_tunnel() {
  if agent_ok; then return 0; fi
  python3 - <<'PY'
import os, urllib.parse
u = urllib.parse.urlparse(os.environ['HTTPS_PROXY'])
open('/tmp/proxy.env','w').write(f"{u.hostname} {u.username} {u.password}\n")
PY
  read PH PU PP < /tmp/proxy.env
  printf '%s' "$HTTPS_PROXY" > "$HOME/.ssh/proxy_url"; chmod 600 "$HOME/.ssh/proxy_url"
  PC="socat - PROXY:$PH:%h:%p,proxyport=3130,proxyauth=$PU:$PP"
  mkdir -p "$HOME/.ssh/cm"
  # If a master exists but the forward is missing, add the forward; else start a master with the forward built in.
  ssh -S "$SOCK" -O forward -L "$PORT:127.0.0.1:$PORT" user@your-host 2>/dev/null || \
  ssh -fN -M -S "$SOCK" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30 \
    -i "$HOME/.ssh/id_ed25519_win" -o "ProxyCommand=$PC" -o ControlPersist=2h \
    -o ServerAliveInterval=10 -o ServerAliveCountMax=30 -o ExitOnForwardFailure=yes \
    -L "$PORT:127.0.0.1:$PORT" user@your-host 2>/dev/null || true
  for i in 1 2 3 4 5 6; do
    if agent_ok; then return 0; fi
    sleep 1
  done
  return 1
}

call() {
  local json="$1"
  local tok; tok=$(cat "$TOKEN_FILE")
  curl --noproxy '*' -s -m 60 -X POST "http://127.0.0.1:$PORT/" -H 'Content-Type: application/json' -H "X-Chai-Token: $tok" -d "$json"
}

# Self-heal: VM replacements wipe /etc, taking the chai-keepalive unit with them.
# Restore it on first use after a replacement instead of waiting for the hourly check.
# Throttled by a stamp file so ordinary calls stay fast.
_ka_stamp="/tmp/chai-keepalive-checked"
if [ ! -f "$_ka_stamp" ] || [ $(( $(date +%s) - $(stat -c %Y "$_ka_stamp" 2>/dev/null || echo 0) )) -gt 600 ]; then
  touch "$_ka_stamp"
  if [ "$(systemctl is-active chai-keepalive.service 2>/dev/null)" != "active" ]; then
    cp "$HOME/workspace/fastbridge/systemd/chai-keepalive.service" /etc/systemd/system/ 2>/dev/null && \
    systemctl daemon-reload 2>/dev/null && systemctl enable --now chai-keepalive.service 2>/dev/null || true
  fi
fi

# Fast path: local listener check is instant; only rebuild when it is gone.
if ! ss -tln 2>/dev/null | grep -q ":$PORT "; then
  ensure_tunnel || { echo "TUNNEL_FAIL"; exit 1; }
fi

case "${1:-ping}" in
  ping) call '{"op":"ping"}'; echo ;;
  windows) call '{"op":"windows"}' | python3 -m json.tool ;;
  shot)
    out="${2:-$HOME/workspace/fastbridge/shot.jpg}"
    if [ -n "${3:-}" ]; then json="{\"op\":\"shot\",\"hwnd\":$3,\"scale\":0.7,\"quality\":75}";
    else json='{"op":"shot","scale":0.6,"quality":70}'; fi
    call "$json" | python3 -c "import sys,json,base64; d=json.load(sys.stdin); open('$out','wb').write(base64.b64decode(d['shot'])); print('SHOT_SAVED $out')"
    ;;
  ps) python3 -c "import json,sys; print(json.dumps({'op':'ps','script':sys.argv[1]}))" "$2" > /tmp/agent_req.json; call "$(cat /tmp/agent_req.json)" | python3 -m json.tool ;;
  click)
    if [ -n "${4:-}" ]; then json="{\"op\":\"click\",\"x\":$2,\"y\":$3,\"hwnd\":$4}";
    else json="{\"op\":\"click\",\"x\":$2,\"y\":$3}"; fi
    call "$json"; echo ;;
  type) python3 -c "import json,sys; d={'op':'type','text':sys.argv[1]}; d.update({'hwnd':int(sys.argv[2])} if len(sys.argv)>2 and sys.argv[2] else {}); print(json.dumps(d))" "$2" "${3:-}" > /tmp/agent_req.json; call "$(cat /tmp/agent_req.json)"; echo ;;
  uia) call "{\"op\":\"uia\",\"hwnd\":$2}" | python3 -m json.tool ;;
  batch) call "$(cat "$2")" | python3 -m json.tool ;;
  term-open) call '{"op":"term_open","shell":"powershell"}'; echo ;;
  term-state) call '{"op":"term_state"}'; echo ;;
  term-close) call '{"op":"term_close"}'; echo ;;
  term) python3 -c "import json,sys; t=sys.argv[2] if len(sys.argv)>2 and sys.argv[2] else '20000'; print(json.dumps({'op':'term_run','cmd':sys.argv[1],'timeout_ms':int(t)}))" "$2" "${3:-}" > /tmp/agent_req.json; call "$(cat /tmp/agent_req.json)" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('output','')); print('--- done:',d.get('done'),'elapsed_ms:',d.get('elapsed_ms'))" ;;
  term-send) python3 -c "import json,sys; print(json.dumps({'op':'term_send','text':sys.argv[1]}))" "$2" > /tmp/agent_req.json; call "$(cat /tmp/agent_req.json)"; echo ;;
  term-read) call "{\"op\":\"term_read\",\"from\":${2:-0}}" | python3 -m json.tool ;;
  *) echo "unknown command $1"; exit 1 ;;
esac
