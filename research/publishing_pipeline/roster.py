#!/usr/bin/env python3
"""Rebuild the gate denylist from the live tailnet. usage: roster.py [EXTRA_TERMS_FILE...]"""
import json, os, pathlib, subprocess, sys

WORDS = {"set", "sia"}      # host names that are English words: match only as ssh/@ targets
OUT = pathlib.Path(os.environ.get("GATE_CONF", pathlib.Path.home() / ".config/publish-gate")) / "deny.txt"

def main():
    st = json.loads(subprocess.run(["tailscale", "status", "--json"], check=True,
                                   capture_output=True, text=True, timeout=20).stdout)
    names = set()
    for p in [st["Self"], *(st.get("Peer") or {}).values()]:
        for v in (p.get("HostName", ""), p.get("DNSName", "").split(".")[0]):
            if len(v) > 2 and v.lower() != "localhost":
                names.add(v.lower())
    if len(names) < 5:
        sys.exit("roster too small: not replacing the denylist")
    lines = sorted(rf"re:(?:ssh\s+|@){n}\b" if n in WORDS else n for n in names)
    for extra in sys.argv[1:]:
        lines += pathlib.Path(extra).read_text().splitlines()
    os.umask(0o077)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n")
    print(f"{len(lines)} deny entries")

if __name__ == "__main__":
    main()
