#!/bin/sh
# Alert when the Gatus API changes state, not on every timer tick.
F=${STATE_FILE:-/var/lib/sentinel-watch/state}
now=up
curl -sf -m 10 http://127.0.0.1:8418/api/v1/endpoints/statuses >/dev/null || now=down
was=$(cat "$F" 2>/dev/null || echo up)
[ "$now" = "$was" ] && exit 0
prio=default
[ "$now" = down ] && prio=urgent
ntfy-send -t lumen-alerts -p "$prio" -T "Gatus $now" "Gatus API is $now" && echo "$now" > "$F"
