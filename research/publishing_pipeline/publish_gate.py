#!/usr/bin/env python3
"""Fail-closed leak gate. Exit 0 = clean, 1 = findings, 2 = could not verify."""
import argparse, hashlib, html, ipaddress, json, re, sys, time, unicodedata, urllib.parse
from pathlib import Path

TEXT = {".md", ".html", ".css", ".js", ".json", ".jsonl", ".xml", ".txt", ".svg", ".toml", ".yaml", ".yml"}
BINARY = {".avif", ".webp", ".png", ".jpg", ".jpeg", ".ico", ".woff2"}
DOC_NETS = [ipaddress.ip_network(n) for n in
            ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")]
OK_ADDR = {"127.0.0.1", "0.0.0.0", "255.255.255.0", "::1", "::"}
ADDR = [r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)",
        r"(?<![\w:.])[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?![\w:])"]
CGNAT = r"100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])"
RULES = {
 "lan-prefix": rf"(?<![\d.])(?:192\.168|172\.(?:1[6-9]|2\d|3[01])|{CGNAT})\.(?:\d{{1,3}}|[x*])",
 "dashed-ip": r"(?<!\d)(?:192-168|100-\d{2,3})-\d{1,3}-\d{1,3}",
 "mac": r"(?<![0-9a-f:-])(?!00[:-]00[:-]5e[:-]00[:-]53)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:-])",
 "mac-dotted": r"\b[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\b",
 "internal-host": r"\b[\w-]+(?:\.[\w-]+)*\.(?:ts\.net|lan|local|internal|home\.arpa|lumennode\.uk)\b",
 "private-path": r"(?<![\w.-])(?:(?:/(?:home|root|scratch|data|mnt|srv|Users)/|~/\.(?:ssh|secrets|config)\b)|[a-z]:\\Users\\)[^\s\"'`<>()\\;]*",
 "email": r"(?<![\w.+-])[\w.+-]+@(?!example\.(?:com|org|net)\b)[a-z][\w-]*(?:\.[a-z][\w-]*)+",
 "ssh-target": r"\b(?:ssh|scp|rsync)\b[^\n<]{0,60}?\b[a-z_][\w-]*@[\w.-]+",
 "private-key": r"-----BEGIN [A-Z ]*PRIVATE[ ]KEY-----",   # [ ]: the detector must not match its own source
 "token": r"\b(?:gh[pousr]_\w{20,}|github_pat_\w{20,}|sk-[\w-]{16,}|cf[a-z]{2}_[\w-]{20,}|AKIA[0-9A-Z]{16}"
          r"|AIza[\w-]{30,}|tskey-[\w-]{10,}|kx_mcp_\w{10,}|xox[abpr]-[\w-]{10,}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})",
 "assigned-secret": r"(?:password|passwd|secret|token|api[_-]?key)[\"']?\s*[=:]\s*[\"']?(?!<|\$|\*\*\*|REDACTED)[^\s\"'<]{6,}",
 "url-credential": r"://[^/\s:@\"']+:[^/\s@\"']+@",
 "basic-auth": r"\bcurl\b[^\n]{0,100}?\s(?:-u|--user)[ =]+[\"']?[^\s\"':$]+:[^\s\"'$]+",
 "fleet-ref": r"\bwq#?\d+|claude\.ai/(?:chat|code|share)/|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b",
}

def deny_rules(path):
    """One literal per line; 're:<regex>' for host names that are English words."""
    p = Path(path)
    if time.time() - p.stat().st_mtime > 7 * 86400:
        raise RuntimeError("denylist older than 7 days: regenerate it")
    out = [l[3:] if l.startswith("re:") else rf"(?<![\w-]){re.escape(l)}(?![\w-])"
           for l in map(str.strip, p.read_text().splitlines()) if l and not l.startswith("#")]
    if not out:
        raise RuntimeError("denylist is empty")
    return out

def views(s):
    """Raw, then decoded, then tag-stripped (highlighters split values across spans)."""
    n = re.sub("[\u00ad\u200b-\u200f\u2060\ufeff]", "", unicodedata.normalize("NFKC", s))
    n = urllib.parse.unquote(html.unescape(n))
    n = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), n)
    return (s, n, re.sub(r"<[^>\n]*>", "", n))

def hits(text, deny):
    for v in views(text):
        for rx in ADDR:
            for m in re.finditer(rx, v, re.I):
                try:
                    a = ipaddress.ip_address(m[0])
                except ValueError:
                    continue
                if m[0] not in OK_ADDR and not any(a in net for net in DOC_NETS):
                    yield "ip-address", m, v
        for name, rx in [*RULES.items(), *(("denylist", d) for d in deny)]:
            for m in re.finditer(rx, v, re.I):
                yield name, m, v

def decoded(ext, text):
    """Judge JSON by its string values, not by its escape sequences. Bad JSON raises."""
    if ext not in (".json", ".jsonl"):
        return text
    out = []
    def walk(x):
        if isinstance(x, tuple):          # one (key, value) pair; duplicates are kept
            key, v = x
            if isinstance(v, (str, int, float)): out.append(f"{key}: {v}")
            else: out.append(key); walk(v)
        elif isinstance(x, list):
            for v in x: walk(v)
        elif x is not None:
            out.append(str(x))
    for doc in text.splitlines() if ext == ".jsonl" else [text]:
        if doc.strip(): walk(json.loads(doc, object_pairs_hook=list))
    return "\n".join(out)

def scan(roots, deny, allow=frozenset(), images=frozenset()):
    found, count = set(), 0
    for root in map(Path, roots):
        if not root.exists():
            raise RuntimeError(f"missing input: {root}")
        for f in [root] if root.is_file() else sorted(root.rglob("*")):
            if f.is_symlink():
                raise RuntimeError(f"symlink: {f}")
            if f.is_dir():
                continue
            count += 1
            ext, data = f.suffix.lower(), f.read_bytes()
            names = f.relative_to(root).as_posix() if f != root else f.name
            for rule, m, v in hits(names, deny):
                if m[0] not in allow:
                    found.add((str(f), 0, rule, m[0]))
            if ext in BINARY:
                if hashlib.sha256(data).hexdigest() not in images:
                    found.add((str(f), 0, "unreviewed-binary", f.name))
                if b"Exif\0" in data or b"ns.adobe.com/xap" in data:
                    found.add((str(f), 0, "image-metadata", f.name))
            elif ext in TEXT or f.name in ("_headers", "_redirects"):
                for rule, m, v in hits(decoded(ext, data.decode("utf-8")), deny):
                    if m[0] not in allow:
                        found.add((str(f), v.count("\n", 0, m.start()) + 1, rule, m[0]))
            else:
                found.add((str(f), 0, "unknown-file-type", f.name))
    if not count:
        raise RuntimeError("nothing scanned")
    return sorted(found), count

def lines(path):
    return frozenset(l.split("  #")[0].strip() for l in Path(path).read_text().splitlines() if l.strip())

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--deny", required=True)
    ap.add_argument("--allow", required=True)
    ap.add_argument("--images", required=True, help="approved binary sha256, one per line")
    ap.add_argument("paths", nargs="+")
    a = ap.parse_args()
    try:
        found, count = scan(a.paths, deny_rules(a.deny), lines(a.allow), lines(a.images))
    except Exception as e:
        print(f"GATE ERROR (fail closed): {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for f, line, rule, value in found:          # never print the value itself
        print(f"{f}:{line}: {rule} fp={hashlib.sha256(value.encode()).hexdigest()[:10]}")
    print(f"scanned {count} files, {len(found)} findings", file=sys.stderr)
    return 1 if found else 0

if __name__ == "__main__":
    sys.exit(main())
