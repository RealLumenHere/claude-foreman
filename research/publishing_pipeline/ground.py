#!/usr/bin/env python3
"""Every command, output line and measured number in a draft must exist in tool evidence."""
import json, re, sys
from pathlib import Path
norm = lambda s: re.sub(r"\s+", " ", s).strip()
FENCE = re.compile(r"^(`{3,}|~{3,})([^\n]*)\n(.*?)^\1\s*$", re.M | re.S)
VERSION = r"\bv?\d+\.\d+\.\d+\b"
UNIT = r"\b\d+(?:\.\d+)?\s?(?:%|(?:ms|s|min|h|MB|GB|TB|MiB|GiB|MHz|GHz|W|V|A|C|fps|tok/s|x)\b)"

def check(draft, rows):
    ev = [norm(r["text"]) for r in rows if r["kind"] in ("command", "output")]
    bad = []
    for m in FENCE.finditer(draft):
        if 'provenance="unverified"' in m[2]: continue      # rendered with that label
        for line in m[3].splitlines():
            l = norm(line.removeprefix("$ "))
            if l and l != "..." and not any(l in e if len(l) >= 12 else l in e.split() or l == e for e in ev):
                bad.append(("code", l))
    prose = FENCE.sub("", draft)
    for n in re.findall(UNIT, prose) + re.findall(VERSION, prose):
        if not any(re.search(rf"(?<![\d.]){re.escape(n)}(?![\w.]?\d)", e) for e in ev):
            bad.append(("number", n))
    return bad

if __name__ == "__main__":
    rows = [json.loads(l) for l in Path(sys.argv[2]).read_text().splitlines()]
    if not any(r["kind"] in ("command", "output") for r in rows):
        sys.exit("GROUNDING ERROR: no tool evidence")
    bad = check(Path(sys.argv[1]).read_text(), rows)
    for kind, v in bad: print(f"ungrounded {kind}: {v}")
    sys.exit(1 if bad else 0)
