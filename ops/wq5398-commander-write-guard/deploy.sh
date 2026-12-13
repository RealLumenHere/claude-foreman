#!/usr/bin/env bash
# wq#5398 stage 1 of 2: put the guard, the Commander plugin and the guarded wrapper in place.
# Run ON Lumen as user lumen, attended (RUNBOOK.md). No root, restarts nothing: dc-gateway keeps
# running the old wrapper until apply-root.sh adds the drop-in. Idempotent.
#
# Not named install.sh, and no --verify arm, on purpose: ops-deploy-drift runs every
# ops/*/install.sh --verify and files an apply ticket on a MISS, and this bundle changes the
# Commander path, which is attended-only. The read-only check is verify_deploy.py.
set -euo pipefail
SRC="$(cd "$(dirname "$0")" && pwd)"
G=/home/lumen/.local/share/mcp/_guard
MP=/home/lumen/opt/mcp-proxy
TS=$(date +%Y%m%d_%H%M%S)

[ "$(id -un)" = lumen ] || { echo "run as lumen, on Lumen"; exit 2; }
for need in "$G/venv/bin/python" "$G/lumen_mcp_guard.py" "$MP/mcp-proxy" "$MP/dc-stdio-wrapper.sh" \
            /home/lumen/.npm-global/bin/desktop-commander /home/lumen/bin/fleet-ingest; do
  [ -e "$need" ] || { echo "missing $need: nothing was changed"; exit 2; }
done

echo "== tests, from this checkout, before anything is copied =="
# Includes the real desktop-commander and the real fleet-ingest (throwaway HOME and root) and the
# whole chain behind the real mcp-proxy on a spare port. A Commander release that added or dropped
# a tool fails here: review it and extend the wrapper's --allow first.
"$G/venv/bin/python" -m pytest -q -p no:cacheprovider "$SRC" \
  "$SRC/../wq4514-mcp-install-batch/test_lumen_mcp_guard.py" "$SRC/../wq4514-mcp-install-batch/test_guard_call_timeout.py"

echo "== install (previous guard kept as lumen_mcp_guard.py.bak.$TS) =="
cp -p "$G/lumen_mcp_guard.py" "$G/lumen_mcp_guard.py.bak.$TS"
install -m 0644 "$SRC/../wq4514-mcp-install-batch/lumen_mcp_guard.py" "$G/lumen_mcp_guard.py"
install -m 0644 "$SRC/commander_write_guard.py" "$G/commander_write_guard.py"
install -m 0755 "$SRC/dc-guarded-wrapper.sh" "$MP/dc-guarded-wrapper.sh"

echo "staged. dc-gateway is unchanged. Stage 2, detached (it restarts the Commander you may be riding):"
echo "  sudo systemd-run --unit=wq5398-dc-guard --collect $SRC/apply-root.sh"
echo "  tail -f /home/lumen/logs/wq5398-apply.log"
