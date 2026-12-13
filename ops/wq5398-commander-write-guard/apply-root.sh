#!/usr/bin/env bash
# wq#5398 stage 2 of 2: point dc-gateway at the guarded wrapper, restart it, prove it, or put it back.
# Root, DETACHED, attended (the Commander path changes only via detached systemd-run):
#   sudo systemd-run --unit=wq5398-dc-guard --collect /home/lumen/foreman/ops/wq5398-commander-write-guard/apply-root.sh
#   sudo systemd-run --unit=wq5398-dc-guard-rollback --collect /home/lumen/foreman/ops/wq5398-commander-write-guard/apply-root.sh --rollback
# Progress and the verdict go to /home/lumen/logs/wq5398-apply.log. The restart ends every Commander
# session and the processes it started: check list_sessions / running work first (RUNBOOK.md).
set -uo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
G=/home/lumen/.local/share/mcp/_guard
MP=/home/lumen/opt/mcp-proxy
UNIT=/etc/systemd/system/dc-gateway.service
DROPIN=/etc/systemd/system/dc-gateway.service.d/40-wq5398-write-guard.conf
LOG=/home/lumen/logs/wq5398-apply.log
URL=http://127.0.0.1:3100/mcp
# The ExecStart the drop-in was written against. If the live unit has moved on, the drop-in would
# silently undo that change, so stop and have the drop-in updated instead.
BASE='ExecStart=/home/lumen/opt/mcp-proxy/mcp-proxy --host 0.0.0.0 --port 3100 --stateless --pass-environment --allow-origin * --log-level WARNING -- /home/lumen/opt/mcp-proxy/dc-stdio-wrapper.sh'

say() { echo "$(date '+%F %T %Z') $*" | tee -a "$LOG"; }

restart_until() {  # restart dc-gateway, then give the command in "$@" 90 s to succeed
  systemctl daemon-reload
  systemctl restart dc-gateway.service
  local i
  for i in $(seq 1 30); do
    sleep 3
    "$@" >/dev/null 2>&1 && return 0
  done
  return 1
}

rollback() {
  rm -f "$DROPIN"
  if restart_until /usr/bin/python3 "$SRC/../wq3294-commander-ha/mcp_probe.py" "$URL"; then
    say "ROLLED BACK: drop-in removed, dc-gateway answers on the unguarded wrapper"
  else
    say "ROLLBACK INCOMPLETE: drop-in removed but dc-gateway does not answer at $URL. journalctl -u dc-gateway -n 50"
    return 1
  fi
}

[ "$(id -u)" = 0 ] || { echo "run as root via systemd-run (see the header)"; exit 2; }
if [ "${1:-}" = --rollback ]; then
  say "rollback requested"
  rollback
  exit
fi

grep -qxF -- "$BASE" "$UNIT" || { say "ABORT, nothing changed: $UNIT ExecStart is not the one this drop-in replaces"; exit 2; }
cmp -s "$SRC/dc-guarded-wrapper.sh" "$MP/dc-guarded-wrapper.sh" \
  && cmp -s "$SRC/commander_write_guard.py" "$G/commander_write_guard.py" \
  && cmp -s "$SRC/../wq4514-mcp-install-batch/lumen_mcp_guard.py" "$G/lumen_mcp_guard.py" \
  || { say "ABORT, nothing changed: stage 1 files are missing or differ from this checkout (run deploy.sh as lumen)"; exit 2; }

say "applying: drop-in $DROPIN, restarting dc-gateway"
install -D -m 0644 "$SRC/40-wq5398-write-guard.conf" "$DROPIN"
if restart_until /usr/bin/python3 "$SRC/verify_deploy.py" "$URL"; then
  say "LIVE: $(/usr/bin/python3 "$SRC/verify_deploy.py" "$URL" 2>&1 | tail -1)"
  exit 0
fi
say "FAILED: guarded gateway did not verify in 90 s: $(/usr/bin/python3 "$SRC/verify_deploy.py" "$URL" 2>&1 | tail -3 | tr '\n' ' ')"
say "rolling back"
rollback
exit 1
