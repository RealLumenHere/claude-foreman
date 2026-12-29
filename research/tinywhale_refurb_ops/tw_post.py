#!/usr/bin/env python3
"""Tiny Whale repair notes -> Hugo page bundle. Only allowlisted headings are copied,
then a leak gate runs on the finished page. Output is always draft: true."""
import argparse, datetime as dt, json, re, sys
from pathlib import Path
sys.dont_write_bytecode = True
import tw

PUBLIC = ["Symptom", "Diagnosis", "Fix", "Result", "What I would check first next time"]
REQUIRED = PUBLIC[:4]
PATTERNS = {
    "IP address": r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
    "MAC address": r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b",
    "email": r"[\w.+-]+@[\w-]+\.\w+",
    "phone": r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)",
    "eBay order number": r"\b\d{2}-\d{5}-\d{5}\b",
    "tracking number": r"\b(?:9\d{19,21}|1Z[0-9A-Z]{16})\b",
    "street address": r"\b\d{1,5} (?:[A-Z][a-z]+ ){1,3}(?:St|Street|Ave|Avenue|Rd|Road|Dr|Drive|Ln|Lane|Blvd|Way|Ct)\b",
    "file path": r"(?:/(?:home|scratch|mnt|srv|etc)/|\b[A-Z]:\\)",
    "money": r"\$\s?\d",
    "hash": r"\b[0-9a-f]{32,}\b",
}
# Extend in $TW_HOME/deny.txt (one term per line): node names, vendors the shop runs on, buyers.
DENY = ["surface pro", "surface laptop", "surface go", "winforge", "tailscale"]


def parse(text):
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not m:
        sys.exit("notes need a --- front matter block with unit, title, slug")
    meta = {k.strip(): v.strip().strip('"') for k, v in
            (line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)}
    parts = re.split(r"^## +(.+?)\s*$", m.group(2), flags=re.M)
    return meta, dict(zip(parts[1::2], (b.strip() for b in parts[2::2])))


def leaks(page, serials):
    found = [f"{name}: {m.group(0)!r}" for name, rx in PATTERNS.items() for m in re.finditer(rx, page)]
    extra = tw.HOME / "deny.txt"
    deny = DENY + (extra.read_text().split("\n") if extra.exists() else [])
    found += [f"denied term: {w!r}" for w in deny
              if w.strip() and re.search(rf"\b{re.escape(w.strip())}\b", page, re.I)]
    found += [f"serial number ending {s[-4:]}" for s in serials if len(s) >= 5 and s.lower() in page.lower()]
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("notes")
    ap.add_argument("--site", required=True, help="Hugo site root")
    ap.add_argument("--photos-checked", action="store_true",
                    help="you looked at every photo for stickers, labels, addresses, screens")
    a = ap.parse_args()
    meta, sec = parse(Path(a.notes).read_text(encoding="utf-8"))
    c = tw.db()
    unit = tw.get(c, meta.get("unit", ""))
    photos = tw.photos_of(unit["id"])
    problems = [f"section '{h}' missing or under 10 words" for h in REQUIRED
                if len(sec.get(h, "").split()) < 10]
    if not meta.get("title"):
        problems.append("no title")
    if sum(len(sec.get(h, "").split()) for h in PUBLIC) < 150:
        problems.append("under 150 words of real notes; not worth a page")
    if len(photos) < 2:
        problems.append("fewer than 2 photos")
    if not a.photos_checked:
        problems.append("look at the photos, then pass --photos-checked")
    body = ""
    if unit["receipt"]:
        r = json.loads(unit["receipt"])
        s = tw.specs(r)
        rows = [("Model", s["model"]), ("CPU", r["cpu"]["model"]), ("RAM", f"{s['ram_gb']} GB"),
                ("Storage", tw.drives(s) or "none"),
                ("Battery health", f"{s['battery']}%" if s["battery"] else "n/a")]
        body = "## Bench numbers\n\n| Item | Measured |\n|---|---|\n"
        body += "".join(f"| {k} | {v} |\n" for k, v in rows) + "\n"
    body += "".join(f"## {h}\n\n{sec[h]}\n\n" for h in PUBLIC if sec.get(h))
    body += "".join(f"![{meta.get('title', '')}, photo {n}]({n:02d}.jpg)\n\n" for n in range(1, len(photos) + 1))
    slug = re.sub(r"[^a-z0-9]+", "-", (meta.get("slug") or meta.get("title", "")).lower()).strip("-")
    front = {"title": meta.get("title", ""), "slug": slug,
             "summary": sec.get("Result", "").split("\n")[0][:160]}
    page = ("---\n" + "".join(f"{k}: {json.dumps(v)}\n" for k, v in front.items())
            + f"date: {dt.datetime.now().astimezone().isoformat(timespec='seconds')}\n"
            + "tags: [\"repair\"]\ndraft: true\n---\n\n" + body)
    serials = {x["serial"] for x in c.execute("SELECT serial FROM unit") if x["serial"]}
    if unit["receipt"]:
        serials |= {d["serial"] for d in json.loads(unit["receipt"])["storage"] if d["serial"]}
    # the generated date line is ours; scan everything a human typed or a bench measured
    problems += leaks(re.sub(r"^date: .*$", "", page, flags=re.M), serials)
    dropped = [h for h in sec if h not in PUBLIC]
    if problems:
        sys.exit("REFUSED, nothing written:\n  - " + "\n  - ".join(problems))
    out = Path(a.site) / "content" / "walkthroughs" / slug
    if not slug or out.exists():
        sys.exit(f"REFUSED: empty slug or {out} already exists")
    out.mkdir(parents=True)
    for n, p in enumerate(photos, 1):
        (out / f"{n:02d}.jpg").write_bytes(tw.strip_jpeg(p.read_bytes()))
    (out / "index.md").write_text(page, encoding="utf-8")
    print(f"{out}/index.md (draft). Not copied: {dropped or 'nothing'}")


if __name__ == "__main__":
    main()
