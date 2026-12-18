#!/bin/bash
# Fast SSH to user's Windows: persistent multiplexed master connection.
python3 - <<'PY'
import os, urllib.parse
u = urllib.parse.urlparse(os.environ['HTTPS_PROXY'])
open('/tmp/proxy.env','w').write(f"{u.hostname} {u.username} {u.password}\n")
PY
read PH PU PP < /tmp/proxy.env
printf '%s' "$HTTPS_PROXY" > "$HOME/.ssh/proxy_url"; chmod 600 "$HOME/.ssh/proxy_url"
PC="socat - PROXY:$PH:%h:%p,proxyport=3130,proxyauth=$PU:$PP"
mkdir -p "$HOME/.ssh/cm"
OPTS=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30 -i "$HOME/.ssh/id_ed25519_win" -o "ProxyCommand=$PC" -o ControlMaster=auto -o "ControlPath=$HOME/.ssh/cm/win" -o ControlPersist=30m -o ServerAliveInterval=15 -o Compression=yes)
if [ "$1" = "scp-get" ]; then
  scp "${OPTS[@]}" "user@your-host:$2" "$3"
elif [ "$1" = "scp-put" ]; then
  scp "${OPTS[@]}" "$2" "user@your-host:$3"
elif [ "$1" = "stop" ]; then
  ssh "${OPTS[@]}" -O exit user@your-host 2>&1 || true
else
  ssh "${OPTS[@]}" user@your-host "$1"
fi
