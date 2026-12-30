#!/usr/bin/env python3
"""python3 selfcheck.py : planted leaks must block, clean text must pass, errors must block."""
import json, os, pathlib, subprocess, sys, tempfile, time

H = pathlib.Path(__file__).resolve().parent
LEAK = ["up at 192.168.8.10", "tail 100.101.102.103", "gw 10.1.2.3", "the 192.168.8.x subnet",
 "ip-100-101-102-103", "addr fd7a:115c:a1e0::1234", "ether 64:00:6a:11:22:33", "0011.2233.4455",
 "node.tail0abc.ts.net", "see mcp.lumennode.uk", "cat /home/bob/notes", "~/.ssh/id_ed25519",
 r"C:\Users\bob\x", "ssh admin@gateway", "a.person@corp.io", "-----BEGIN OPENSSH PRIVATE" + " KEY-----",
 "ghp_" + "A1" * 18, "password=" + "hunter2hunter", "postgres://u:pw@db/x", "curl -u admin:hunter2 http://x",
 "fixed in wq#1234", "rebooted zeus again", "then ssh set and check",
 '<meta name="description" content="bench at 10.9.8.7">', "<!-- /scratch/build/x -->",
 '<script type="application/ld+json">{"url":"http://172.16.5.5/"}</script>',
 '<span>192.168</span><span>.</span><span>8.9</span>', "192&#46;168&#46;1&#46;1",
 "%2Fhome%2Fbob%2Fx", "192.1\u200b68.1.1", ("p.json", '{"a": "192\\u002e168.1.1"}'),
 ("p.json", '{"password": "' + 'hunter2hunter"}'), ("p.json", '{"10.1.2.3": {"a": 1}}'),
 ("p.json", '{"a": "10.1.2.3", "a": "x"}'), ("a.js", 'const h = "192\\u002e168.1.1"')]
CLEAN = ["use 192.0.2.10 and 2001:db8::5, mac 00:00:5e:00:53:01", "listen on 127.0.0.1 or 0.0.0.0",
 "flag set at 12:30:45, ratio 3:1", "npm i pagefind@1.6.0", "std::vector<int> v; a@example.com",
 "Hugo 0.172.4 on kernel 6.18.56", "https://example.com/data/file.json", "edit /etc/fstab",
 ("e.jsonl", '{"t": "a\\n@pytest.fixture\\ndef f(token: int,\\n TOKEN = 0"}\n')]
CONV = {"chat_messages": [
 {"sender": "human", "content": [{"type": "text", "text": "why is zeus at 10.1.2.3 slow? 900 ms"}]},
 {"sender": "assistant", "content": [{"type": "thinking", "thinking": "private"},
  {"type": "text", "text": "It should drop to 5 ms."},
  {"type": "tool_use", "input": {"command": "ssh bob@10.1.2.3 'uname -r; cat /home/bob/t.log'"}},
  {"type": "tool_result", "content": [{"type": "text",
   "text": "6.18.56\nlatency 41 ms mac 64:00:6a:11:22:33 password=" + "hunter2hunter"}]}]}]}

def main():
    with tempfile.TemporaryDirectory() as d:
        d = pathlib.Path(d)
        (d / "deny").write_text("zeus\nre:(?:ssh\\s+|@)set\\b\n")
        (d / "none").write_text("")
        (d / "site").mkdir()
        def py(script, *a):
            return subprocess.run([sys.executable, "-I", H / script, *a], capture_output=True, text=True)
        def gate(target, deny="deny"):
            return py("publish_gate.py", "--deny", d / deny, "--allow", d / "none",
                      "--images", d / "none", target).returncode
        def one(case, deny="deny"):
            name, body = case if isinstance(case, tuple) else ("p.html", case)
            for f in (d / "site").iterdir(): f.unlink()
            if body is not None:
                (d / "site" / name).write_bytes(body if isinstance(body, bytes) else body.encode())
            return gate(d / "site", deny)
        fails = [f"missed leak: {c!r}" for c in LEAK if one(c) != 1]
        fails += [f"false positive: {c!r}" for c in CLEAN if one(c) != 0]
        closed = [("empty dir", one(None), 2), ("empty denylist", one("x", "none"), 2),
                  ("no denylist", one("x", "nope"), 2), ("bad utf8", one(b"\xff\xfe\x00"), 2),
                  ("bad json", one(("p.json", "{")), 2), ("unknown type", one(("p.sqlite", "x")), 1),
                  ("unapproved image", one(("a.webp", b"RIFF")), 1)]
        os.utime(d / "deny", (time.time() - 9 * 86400,) * 2)
        closed.append(("stale denylist", one("x"), 2))
        os.utime(d / "deny")
        fails += [f"fail-open: {n} rc={got}" for n, got, want in closed if got != want]

        (d / "c.json").write_text(json.dumps(CONV))
        py("mask.py", d / "c.json", d / "evidence.jsonl", d / "deny")
        out = (d / "evidence.jsonl").read_text()
        fails += [f"unmasked: {v}" for v in ("zeus", "10.1.2.3", "/home/", "hunter2", "64:00:6a", "private\"") if v in out]
        if gate(d / "evidence.jsonl") != 0: fails.append("gate rejects masked evidence")
        for name, body, want in (("grounded", "```bash\n6.18.56\n```\nLatency was 41 ms.\n", 0),
                                 ("invented", "```bash\nsysctl -w vm.swappiness=1\n```\nIt fell to 5 ms.\n", 1)):
            (d / "d.md").write_text(body)
            if py("ground.py", d / "d.md", d / "evidence.jsonl").returncode != want:
                fails.append(f"grounding: {name}")
        print("\n".join(fails) or f"OK: {len(LEAK)} leaks blocked, {len(CLEAN)} clean passed, "
              f"{len(closed)} fail-closed cases, mask + grounding pass")
        return 1 if fails else 0

if __name__ == "__main__":
    sys.exit(main())
