#!/usr/bin/env python3
"""CCC export -> masked evidence.jsonl. Runs BEFORE any model sees the transcript."""
import json, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from publish_gate import ADDR, RULES, deny_rules, hits

class Masker:
    def __init__(self, deny):
        self.deny, self.seen = deny, {}
    def sub(self, rule, value):
        n = self.seen.setdefault((rule, value.lower()), sum(k[0] == rule for k in self.seen) + 1)
        if rule == "ip-address": return f"192.0.2.{n}" if n < 255 else "[IP]"
        if rule == "mac": return f"00:00:5e:00:53:{n:02x}" if n < 256 else "[MAC]"
        if rule == "denylist": return f"node-{n}"
        return f"[{rule.upper()}-{n}]"
    def __call__(self, s):
        for _ in range(3):            # to a fixed point
            found = {(r, m[0]) for r, m, v in hits(s, self.deny) if v == s}
            if not found: break
            for rule, val in sorted(found, key=lambda x: -len(x[1])):
                if val in s:
                    s = s.replace(val, self.sub("ip-address" if rule == "lan-prefix" else rule, val))
        return s

def evidence(conv):
    for m in conv["chat_messages"]:
        for b in m.get("content") or []:
            t = b.get("type")
            if t == "text": yield m["sender"], b.get("text", "")
            elif t == "tool_use": yield "command", "\n".join(str(v) for v in (b.get("input") or {}).values())
            elif t == "tool_result":
                c = b.get("content")
                yield "output", c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c or [])
            # thinking and image blocks are dropped on purpose

def main(src, out, deny):
    mask = Masker(deny_rules(deny))
    rows = [{"id": i, "kind": k, "text": mask(t)} for i, (k, t) in enumerate(evidence(json.loads(Path(src).read_text()))) if t]
    Path(out).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    print(f"{len(rows)} evidence blocks, {len(mask.seen)} distinct values masked")

if __name__ == "__main__":
    main(*sys.argv[1:4])
