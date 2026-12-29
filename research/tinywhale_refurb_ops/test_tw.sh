#!/usr/bin/env bash
# Offline tests: synthetic receipt, synthetic photos, FIXTURE eBay template. No network, no root.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export TW_HOME="$T/home" PYTHONDONTWRITEBYTECODE=1
tw() { python3 "$here/tw.py" "$@"; }
ok() { echo "ok   $1"; }
no() { if "${@:2}" >"$T/out" 2>&1; then echo "FAIL $1"; cat "$T/out"; exit 1; fi; ok "$1"; }

python3 - "$T" "$here" <<'PY'
import json, sys, copy
T, here = sys.argv[1:]
r = {"schema": "tw-receipt/1", "captured_at": "2026-12-28T10:00:00-08:00",
 "system": {"vendor": "LENOVO", "product": "20L6TEST", "version": "ThinkPad T480", "serial": "PF0TEST123", "bios": "1"},
 "cpu": {"model": "Intel(R) Core(TM) i5-8350U CPU @ 1.70GHz", "threads": 8},
 "memory": {"total_mib": 15800, "modules": [{"size": "8 GB"}, {"size": "8 GB"}], "test": {"result": "pass"}},
 "storage": [{"dev": "nvme0n1", "model": "TEST SSD", "serial": "S4TESTSERIAL", "bytes": 256060514304,
              "passed": True, "percent_used": 4, "verdict": "pass"}],
 "battery": [{"name": "BAT0", "health_pct": 82.4, "cycles": 311}],
 "display": [{"connector": "eDP-1", "internal": True, "native": "1920x1080", "diag_in": 14.0}],
 "io": {}, "checks": {"keyboard": "pass", "screen": "pass", "grade": "B", "usb_ports": ["1-1", "1-2"]},
 "locks": {"bios_password": "clear", "absolute": "clear", "mdm_autopilot": "clear"},
 "verdict": {"status": "pass", "problems": []}, "duration_s": 120}
json.dump(r, open(f"{T}/good.json", "w"))
x = copy.deepcopy(r); x["system"].update(serial="LOCKED99999"); x["locks"]["absolute"] = "locked"
json.dump(x, open(f"{T}/locked.json", "w"))
x = copy.deepcopy(r); x["system"].update(vendor="Microsoft Corporation", product="Surface Pro 7", serial="X1")
json.dump(x, open(f"{T}/surface.json", "w"))
try:
    import jsonschema
    jsonschema.validate(r, json.load(open(f"{here}/tw-receipt.schema.json")))
    print("ok   synthetic receipt matches schema")
except ImportError:
    print("skip schema check (python3-jsonschema not installed)")
# the header below is a TEST FIXTURE modelled on the drafts template, not an eBay file
open(f"{T}/template.csv", "w").write("#INFO,fixture\nAction(SiteID=US|Country=US|Currency=USD|Version=1193|CC=UTF-8),"
 "Custom label (SKU),Category ID,Title,UPC,Price,Quantity,Item photo URL,Condition ID,Description,Format\n")
PY

U=$(tw intake "$T/good.json" --kind laptop --cost 60 --source lot-test)
[ "$U" = "$(tw intake "$T/good.json" --kind laptop --cost 60 --source lot-test)" ]; ok "re-bench keeps unit id $U"
no "Surface intake refused" tw intake "$T/surface.json" --kind tablet --cost 1 --source x
draft() { tw draft "$1" --price 189 --template "$T/template.csv" --out "$T/drafts.csv"; }
no "draft refused before photos and wipe" draft "$U"
grep -q "fewer than" "$T/out"; grep -q "not recorded as sanitized" "$T/out"

mkdir -p "$T/shots"
ffmpeg -loglevel error -f lavfi -i color=c=gray:s=64x64 -frames:v 1 "$T/base.jpg"
python3 - "$T" "$U" <<'PY'
import sys
T, u = sys.argv[1:]
j = open(f"{T}/base.jpg", "rb").read()
exif = b"Exif\x00\x00GPSFAKE-37.77,-122.41"
tagged = j[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + j[2:]
for n in range(4):
    open(f"{T}/shots/{u}_{n}.jpg", "wb").write(tagged)
PY
tw photos "$U" --src "$T/shots" >/dev/null
no "EXIF removed" grep -rq GPSFAKE "$TW_HOME/photos"
ffmpeg -loglevel error -i "$TW_HOME/photos/$U/${U}_01.jpg" -f null -; ok "stripped JPEG still decodes"
tw wiped "$U" --method purge --technique "NVMe sanitize, block erase" --tool test
draft "$U" >/dev/null; ok "draft row written"
python3 - "$T" "$U" <<'PY'
import csv, sys
T, u = sys.argv[1:]
rows = list(csv.reader(open(f"{T}/drafts.csv")))
d = dict(zip(rows[1], rows[2]))
assert d["Custom label (SKU)"] == u and d["Category ID"] == "177" and len(d["Title"]) <= 80
assert "PF0TEST123" not in str(rows) and "S4TESTSERIAL" not in str(rows)
print("ok   CSV mapped by header, no serials; title =", d["Title"])
PY
no "second draft of same unit refused" draft "$U"
grep -q "status is drafted" "$T/out"
L=$(tw intake "$T/locked.json" --kind laptop --cost 60 --source lot-test)
no "locked unit refused" draft "$L"
grep -q "lock absolute is locked" "$T/out"

tw label "$U" > "$T/label.zpl"; grep -q "BCN" "$T/label.zpl"; grep -q "$U" "$T/label.zpl"
no "ZPL label has unit id, no serial" grep -q PF0TEST123 "$T/label.zpl"
python3 - "$here" "$T" <<'PY'
import copy, json, sys
sys.path.insert(0, sys.argv[1])
import tw
r = json.load(open(sys.argv[2] + "/good.json"))
for raw, want in (("Intel(R) Xeon(R) CPU E5-2699 v4 @ 2.20GHz", "E5-2699 v4"),
                  ("Intel(R) Celeron(R) N4100 CPU", "Celeron N4100"),
                  ("AMD Ryzen 5 PRO 4650U with Radeon", "Ryzen 5 PRO 4650U")):
    x = copy.deepcopy(r); x["cpu"]["model"] = raw
    assert tw.specs(x)["cpu"] == want, (raw, tw.specs(x)["cpu"])
x = copy.deepcopy(r)
x["storage"] = [{"bytes": 240057409536}, {"bytes": 2000398934016, "hdd": True}]
assert tw.drives(tw.specs(x)) == "240GB SSD + 2TB HDD", tw.drives(tw.specs(x))
x["storage"] = [{"bytes": 500107862016}]
assert tw.drives(tw.specs(x)) == "500GB SSD"
print("ok   CPU names and drive sizes/types")
PY
tw shipmark | grep -q "SURFACE TRANSPORTATION ONLY"; ok "ground-only mark"
tw sold "$U" --paid 2026-12-30T14:00 --order test | grep -q "2027-01-05"; ok "ship-by skips weekend + New Year"
tw due | grep -q "$U"; tw shipped "$U" --tracking TEST; tw due > "$T/due"; no "handling queue" grep -q "$U" "$T/due"
[ -f "$(tw backup)" ]; ok "db backup"

cat > "$T/notes.md" <<EOF
---
unit: $U
title: "ThinkPad T480 that would not charge"
slug: t480-would-not-charge
---
## Symptom
$(printf 'The laptop ran from the adapter but the battery never gained any charge. %.0s' 1 2 3)
## Diagnosis
$(printf 'Measured the adapter first, then the port, then swapped in a known good battery to isolate it. %.0s' 1 2 3)
## Fix
$(printf 'Reseated the internal connector, cleaned the contacts and replaced the worn cable assembly. %.0s' 1 2 3)
## Result
$(printf 'Charging now works and held steady through a full cycle on the bench without any dropouts. %.0s' 1 2 3)
## Private
Buyer Jane Example, 12 Sample Street, order 12-34567-89012.
EOF
mkdir -p "$T/site"
post() { python3 "$here/tw_post.py" "$1" --site "$T/site" --photos-checked; }
post "$T/notes.md" >/dev/null
P="$T/site/content/walkthroughs/t480-would-not-charge/index.md"
grep -q "draft: true" "$P"; no "post built, private section dropped" grep -qE "Jane|Sample Street|12-34567|PF0TEST123" "$P"
sed -e 's/slug: .*/slug: dirty/' -e 's/^Reseated/Host 10.1.2.3, serial PF0TEST123, paid $40, Surface Pro. Reseated/' "$T/notes.md" > "$T/dirty.md"
no "leak gate refuses dirty notes" post "$T/dirty.md"
for w in "IP address" "serial number" "money" "denied term"; do grep -q "$w" "$T/out"; done; ok "gate names all four leaks"
[ ! -e "$T/site/content/walkthroughs/dirty" ]; ok "nothing written on refusal"
echo "ALL PASS"
