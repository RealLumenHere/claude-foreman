#!/usr/bin/env bash
# One-time LibreChat setup on Lumen. Never overwrites an existing env file. Starts nothing.
set -euo pipefail
umask 077
SRC=$(cd "$(dirname "$0")" && pwd)
CFG=$HOME/.config/librechat
UNITS=$HOME/.config/containers/systemd
MASTER_ENV=${MASTER_ENV:-/home/lumen/agent/.env}
GW=${GW:-http://127.0.0.1:4000}
# Addresses are looked up here so that none are committed to the repo.
LLM_URL=${LLM_URL:-http://$(tailscale ip -4 | head -1):4000/v1}
URL=${URL:-https://$(tailscale status --json | jq -r '.Self.DNSName' | sed 's/\.$//'):8443}

command -v podman >/dev/null || { echo "podman missing: sudo apt install -y podman passt" >&2; exit 1; }

# Require a gateway that has the December 2026 security fixes.
ver=$(curl -sf -m 10 "$GW/health/readiness" | jq -r '.litellm_version // empty')
if [ -z "$ver" ] || [ "$(printf '%s\n%s\n' 1.114.1 "$ver" | sort -V | head -1)" != 1.114.1 ]; then
  echo "LiteLLM version '${ver:-unknown}' is below 1.114.1; upgrade first." >&2
  exit 1
fi

install -d "$CFG" "$UNITS" "$HOME/bin" "$HOME/.config/systemd/user"
if [ ! -s "$CFG/librechat.env" ]; then
  master=$(sed -n 's/^LITELLM_MASTER_KEY=//p' "$MASTER_ENV" | tr -d "\"'")
  [ -n "$master" ] || { echo "no LITELLM_MASTER_KEY in $MASTER_ENV" >&2; exit 1; }
  # printf is a builtin and curl reads the header from stdin: the key never reaches argv.
  key=$(printf 'Authorization: Bearer %s' "$master" | curl -sf -H @- -H 'Content-Type: application/json' \
        -d @"$SRC/key_request.json" "$GW/key/generate" | jq -re .key)
  {
    cat <<ENV
HOST=0.0.0.0
PORT=3080
MONGO_URI=mongodb://chat-mongo:27017/LibreChat
LITELLM_BASE_URL=$LLM_URL
DOMAIN_CLIENT=$URL
DOMAIN_SERVER=$URL
ENDPOINTS=custom,agents
ALLOW_EMAIL_LOGIN=true
ALLOW_REGISTRATION=true
ALLOW_SOCIAL_LOGIN=false
SEARCH=false
SCHEDULES_SINGLE_PROCESS=true
ENV
    echo "CREDS_KEY=$(openssl rand -hex 32)"
    echo "CREDS_IV=$(openssl rand -hex 16)"
    echo "JWT_SECRET=$(openssl rand -hex 32)"
    echo "JWT_REFRESH_SECRET=$(openssl rand -hex 32)"
    printf 'LITELLM_CHAT_KEY=%s\n' "$key"
  } > "$CFG/librechat.env.tmp"
  mv "$CFG/librechat.env.tmp" "$CFG/librechat.env"
fi
# 0644 on purpose: the container's uid 1000 maps to a subuid and must be able to read it. No secrets inside.
install -m 644 "$SRC/librechat.yaml" "$CFG/librechat.yaml"
install -m 644 "$SRC"/quadlet/* "$UNITS"/
install -m 755 "$SRC/chat_archive.py" "$HOME/bin/chat-archive"
install -m 644 "$SRC"/systemd/chat-archive.* "$HOME/.config/systemd/user/"

PG="docker exec lumen-pgvector"
$PG psql -U lumen -d postgres -tAc "select 1 from pg_database where datname='chat_archive'" | grep -q 1 \
  || $PG createdb -U lumen chat_archive
if [ ! -d "$HOME/chat-archive/.git" ]; then
  git init -q "$HOME/chat-archive"
  git -C "$HOME/chat-archive" config user.name "Lumen Industries"
  git -C "$HOME/chat-archive" config user.email lumen@lumennode.uk
fi
systemctl --user daemon-reload
echo "installed. nothing started."
