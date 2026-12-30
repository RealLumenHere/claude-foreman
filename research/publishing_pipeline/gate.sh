#!/usr/bin/env bash
# usage: gate.sh PATH...   rc 0 clean, 1 findings, 2 could not verify
set -u
H=$(cd "$(dirname "$0")" && pwd)
C=${GATE_CONF:-$HOME/.config/publish-gate}     # outside every repo, mode 0700
command -v gitleaks >/dev/null || { echo "GATE ERROR: gitleaks missing" >&2; exit 2; }
for p in "$@"; do
  gitleaks dir "$p" --no-banner --redact --exit-code 1 >/dev/null 2>&1
  case $? in 0) ;; 1) echo "gitleaks: finding in $p" >&2; exit 1 ;; *) exit 2 ;; esac
done
exec python3 -I "$H/publish_gate.py" --deny "$C/deny.txt" --allow "$C/allow.txt" \
  --images "$C/images.sha256" "$@"
