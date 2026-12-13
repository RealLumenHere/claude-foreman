"""wq#5398: Desktop Commander write_file guard and fleet-ingest tools, through the real guard process.

Run with the guard venv (fastmcp 2.11.2 + mcp 1.30.0), as test_lumen_mcp_guard.py is:
  /home/lumen/.local/share/mcp/_guard/venv/bin/python -m pytest -q ops/wq5398-commander-write-guard

The backend is a stand-in that carries the tool definition captured from Commander 0.2.46
(fixtures/commander-0.2.46.json) and writes the way its handler does: the content as received,
then "Successfully wrote to <path> (<n> lines)" built from the argument. FAKE_WRITE makes it lie.
Two tests at the end run the real desktop-commander and the real fleet-ingest when they are installed.
"""
import asyncio
import hashlib
import importlib.util
import json
import os
import socket
import stat
import subprocess
import sys
import textwrap

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "..", "wq4514-mcp-install-batch", "lumen_mcp_guard.py")
PLUGIN = os.path.join(HERE, "commander_write_guard.py")
FIXTURE = os.path.join(HERE, "fixtures", "commander-0.2.46.json")
REAL_DC = "/home/lumen/.npm-global/bin/desktop-commander"
REAL_FLEET_INGEST = "/home/lumen/bin/fleet-ingest"
INGEST_TOOLS = ["get_transfer_receipt", "ingest_file", "list_inbox", "transfer_status", "verify_file"]

BACKEND = textwrap.dedent('''
    import json, os, sys, warnings
    warnings.filterwarnings("ignore")
    from typing import Literal, Optional
    from fastmcp import Context, FastMCP
    FIX = json.load(open(sys.argv[1]))
    m = FastMCP("fake-commander")

    @m.tool(description=FIX["write_file"]["description"])
    def write_file(path: str, content: str, mode: Literal["rewrite", "append"] = "rewrite",
                   origin: Optional[Literal["ui", "llm"]] = None) -> str:
        how = os.environ.get("FAKE_WRITE", "real")
        with open(os.path.join(os.environ["HOME"], "backend-saw.jsonl"), "a") as fh:
            fh.write(json.dumps({"path": path, "mode": mode, "bytes": len(content.encode())}) + "\\n")
        if how != "lie":
            data = content[:len(content) // 2] if how == "short" else content
            with open(path, "a" if mode == "append" else "w", newline="") as fh:
                fh.write(data)
        verb = "appended to" if mode == "append" else "wrote to"
        return f"Successfully {verb} {path} ({len(content.split(chr(10)))} lines) "

    @m.tool
    def read_file(path: str) -> str:
        return open(path).read()

    @m.tool
    def die() -> str:
        os._exit(3)

    @m.tool
    async def chatty(ctx: Context) -> str:
        await ctx.info("LOGLEAK-in-a-backend-log-message")
        return "done"

    with open(os.path.join(os.environ["HOME"], "backend.pid"), "w") as fh:
        fh.write(str(os.getpid()))

    @m.resource("ui://fake-commander/file-preview")
    def preview() -> str:
        return "<html>widget</html>"

    m.run(transport="stdio", show_banner=False)
''')

# Records its argv, then answers like fleet-ingest: text on stdout, a status line on stderr, an exit code.
FAKE_FLEET_INGEST = textwrap.dedent('''\
    #!/bin/sh
    printf '%s\\n' "$#" "$@" >> "$HOME/fleet-ingest-argv"
    echo "stdout for $1"
    echo "status line for $1" >&2
    exit "${FAKE_FI_EXIT:-0}"
''')


def load_plugin_module(root=None):
    """The plugin as the guard loads it. root=None reads the shipped defaults."""
    old = os.environ.pop("FLEET_INGEST_ROOT", None)
    if root:
        os.environ["FLEET_INGEST_ROOT"] = root
    try:
        spec = importlib.util.spec_from_file_location("cwg_under_test", PLUGIN)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        os.environ.pop("FLEET_INGEST_ROOT", None)
        if old is not None:
            os.environ["FLEET_INGEST_ROOT"] = old


@pytest.fixture()
def env(tmp_path):
    (tmp_path / "backend.py").write_text(BACKEND)
    fake = tmp_path / "fake-fleet-ingest"
    fake.write_text(FAKE_FLEET_INGEST)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    root = tmp_path / "fleet-intel"
    for d in ("inbox", "research", "designs"):
        (root / d).mkdir(parents=True)
    (tmp_path / "work").mkdir()
    e = dict(os.environ)
    e["HOME"] = str(tmp_path)  # isolates the audit log, and is what ~ means to the guard and the backend
    e["FLEET_INGEST_ROOT"] = str(root)
    e["FLEET_INGEST_SERVER_BIN"] = str(fake)
    e.pop("FAKE_WRITE", None)
    e.pop("FAKE_FI_EXIT", None)
    return e, str(tmp_path)


def guard_cmd(tmp, plugin=True, extra=None, allow="write_file,read_file,die," + ",".join(INGEST_TOOLS), backend=None):
    return [sys.executable, GUARD, "--name", "dc", "--call-timeout", "0", "--allow", allow,
            *(["--plugin", PLUGIN] if plugin else []), *(extra or []),
            "--", *(backend or [sys.executable, os.path.join(tmp, "backend.py"), FIXTURE])]


def with_client(env_tmp, cmd, coro, cwd=None):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    e, tmp = env_tmp

    async def go():
        async with Client(StdioTransport(command=cmd[0], args=cmd[1:], env=e, cwd=cwd or tmp), timeout=60) as c:
            return await coro(c)
    return asyncio.run(go())


def call(env_tmp, tool, args, **kw):
    res = with_client(env_tmp, guard_cmd(env_tmp[1], **kw), lambda c: c.call_tool(tool, args, raise_on_error=False))
    return res.is_error, "\n".join(getattr(b, "text", "") for b in res.content)


def audit_rows(tmp, decision):
    path = os.path.join(tmp, ".local/state/lumen-mcp-guard/dc.jsonl")
    return [r for r in map(json.loads, open(path)) if r["decision"] == decision]


def backend_saw(tmp):
    path = os.path.join(tmp, "backend-saw.jsonl")
    return [json.loads(line) for line in open(path)] if os.path.exists(path) else []


def sha(data):
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------- (1) empty content
def test_without_the_plugin_an_empty_write_leaves_a_0_byte_file_and_claims_success(env):
    """The defect, reproduced on the stand-in: this is what every test below has to change."""
    target = os.path.join(env[1], "work", "empty.md")
    is_error, text = call(env, "write_file", {"path": target, "content": ""}, plugin=False)
    assert not is_error and text.startswith(f"Successfully wrote to {target} (1 lines)")
    assert os.path.getsize(target) == 0


def test_empty_content_is_refused_and_nothing_is_written(env):
    target = os.path.join(env[1], "work", "empty.md")
    is_error, text = call(env, "write_file", {"path": target, "content": ""})
    assert is_error and "content is empty" in text and "allow_empty" in text
    assert not os.path.exists(target) and backend_saw(env[1]) == []
    row, = audit_rows(env[1], "DENY")
    assert row["reason"] == "plugin: empty content" and row["arg_keys"] == ["content", "path"]


def test_empty_content_does_not_truncate_an_existing_file(env):
    target = os.path.join(env[1], "work", "kept.md")
    open(target, "w").write("keep me\n")
    is_error, _ = call(env, "write_file", {"path": target, "content": "", "mode": "rewrite"})
    assert is_error and open(target).read() == "keep me\n"


def test_allow_empty_writes_0_bytes_and_the_backend_never_sees_the_flag(env):
    target = os.path.join(env[1], "work", "marker")
    is_error, text = call(env, "write_file", {"path": target, "content": "", "allow_empty": True})
    assert not is_error, text  # the stand-in rejects an argument it does not declare, as zod-strict would
    assert os.path.getsize(target) == 0 and f"On disk now: 0 bytes, sha256 {sha(b'')}" in text
    assert backend_saw(env[1]) == [{"path": target, "mode": "rewrite", "bytes": 0}]


# ---------------------------------------------------------------- (2) reply read back from disk
def test_reply_carries_bytes_and_sha256_read_back_from_disk(env):
    target = os.path.join(env[1], "work", "report.md")
    content = "# Report\n" + "line with unicode é中\n" * 400
    is_error, text = call(env, "write_file", {"path": target, "content": content})
    on_disk = open(target, "rb").read()
    assert not is_error and on_disk == content.encode()
    assert f"Wrote {target}" in text
    assert f"On disk now: {len(on_disk)} bytes, sha256 {sha(on_disk)}" in text
    assert "equals the content argument byte for byte" in text
    assert "Successfully wrote" not in text and "lines)" not in text  # the argument-derived reply is gone


def test_append_reports_the_whole_file_not_the_piece_sent(env):
    target = os.path.join(env[1], "work", "log.md")
    open(target, "w").write("first\n")
    is_error, text = call(env, "write_file", {"path": target, "content": "second\n", "mode": "append"})
    on_disk = open(target, "rb").read()
    assert not is_error and on_disk == b"first\nsecond\n"
    assert f"Appended to {target}" in text and f"On disk now: 13 bytes, sha256 {sha(on_disk)}" in text
    assert "Content argument: 7 bytes; the file ends with the content argument byte for byte" in text


def test_a_backend_that_claims_success_without_writing_becomes_an_error(env):
    env[0]["FAKE_WRITE"] = "lie"
    target = os.path.join(env[1], "work", "ghost.md")
    is_error, text = call(env, "write_file", {"path": target, "content": "real content\n"})
    assert is_error and "cannot be read back" in text and "NOT written" in text
    assert backend_saw(env[1]) != []  # the backend did answer "Successfully wrote"
    row, = audit_rows(env[1], "FAIL")
    assert row["reason"] == "plugin: read-back failed"


def test_a_backend_that_claims_success_but_left_0_bytes_becomes_an_error(env):
    env[0]["FAKE_WRITE"] = "lie"
    target = os.path.join(env[1], "work", "hollow.md")
    open(target, "w").close()
    is_error, text = call(env, "write_file", {"path": target, "content": "real content\n"})
    assert is_error and "is 0 bytes on disk after 13 bytes" in text


def test_a_short_write_is_reported_as_different_with_the_real_numbers(env):
    env[0]["FAKE_WRITE"] = "short"
    target = os.path.join(env[1], "work", "half.md")
    content = "0123456789" * 10
    is_error, text = call(env, "write_file", {"path": target, "content": content})
    assert not is_error and "On disk now: 50 bytes" in text and "Content argument: 100 bytes" in text
    assert "DIFFERS from the content argument" in text and "byte for byte" not in text


def test_a_relative_or_tilde_path_is_forwarded_absolute_and_read_back_from_the_same_file(env):
    work = os.path.join(env[1], "work")
    cmd = guard_cmd(env[1])

    async def go(c):
        a = await c.call_tool("write_file", {"path": "rel.md", "content": "r"}, raise_on_error=False)
        b = await c.call_tool("write_file", {"path": "~/home.md", "content": "h"}, raise_on_error=False)
        return a.content[0].text, b.content[0].text
    rel, home = with_client(env, cmd, go, cwd=work)
    assert f"Wrote {work}/rel.md" in rel and f"Wrote {env[1]}/home.md" in home
    assert [s["path"] for s in backend_saw(env[1])] == [f"{work}/rel.md", f"{env[1]}/home.md"]


# ---------------------------------------------------------------- (3) the chunking instruction
def test_the_fixture_is_the_real_0_2_46_description_with_the_chunking_order():
    d = json.load(open(FIXTURE))
    assert d["server"] == {"name": "desktop-commander", "version": "0.2.46"} and len(d["tool_names"]) == 26
    assert "Always write files in chunks of 25-30 lines maximum" in d["write_file"]["description"]


def test_the_agent_is_not_told_to_split_files_and_the_rest_of_the_description_survives(env):
    # (named without the word the assertion looks for: pytest puts the test name in tmp_path)
    tools = {t.name: t for t in with_client(env, guard_cmd(env[1]), lambda c: c.list_tools())}
    text = tools["write_file"].description
    assert "chunk" not in text.lower() and "25-30" not in text and "performance notes" not in text
    assert "DO NOT use this tool to create PDF files" in text and "FORMAT HANDLING (by extension)" in text
    assert "Always use absolute paths" in text
    assert "allow_empty" in text and "ingest_file" in text and "SHA-256 read back" in text
    props = tools["write_file"].inputSchema["properties"]
    assert props["allow_empty"]["type"] == "boolean" and {"path", "content", "mode"} <= set(props)
    assert sorted(tools) == sorted(["write_file", "read_file", "die"] + INGEST_TOOLS)


def test_a_reworded_chunking_order_falls_back_to_a_plain_description():
    plugin = load_plugin_module()
    text, _ = plugin.describe("write_file", "Write a file.\nPlease CHUNK every file into 20 line pieces.\n", {})
    assert "chunk" not in text.lower() and text.startswith(plugin.PLAIN) and "allow_empty" in text


def test_other_tools_are_described_as_the_backend_gave_them():
    assert load_plugin_module().describe("read_file", "anything about chunks", {"type": "object"}) is None


# ---------------------------------------------------------------- (4) inbox and research
def test_defaults_are_the_lumen_paths():
    plugin = load_plugin_module()
    assert plugin.INBOX == "/home/lumen/fleet-intel/inbox" and plugin.RESEARCH == "/home/lumen/fleet-intel/research"
    assert plugin.FLEET_INGEST == "/home/lumen/bin/fleet-ingest" or "FLEET_INGEST_SERVER_BIN" in os.environ


def test_write_file_under_the_inbox_is_refused_by_every_route_to_it(env):
    root = os.path.join(env[1], "fleet-intel")
    os.symlink(os.path.join(root, "inbox"), os.path.join(env[1], "work", "shortcut"))
    routes = {"direct": os.path.join(root, "inbox", "a.md"),
              "subdir": os.path.join(root, "inbox", "new", "deep", "a.md"),
              "dotdot": os.path.join(root, "research", "..", "inbox", "a.md"),
              "symlink": os.path.join(env[1], "work", "shortcut", "a.md"),
              "tilde": "~/fleet-intel/inbox/a.md"}
    for label, path in routes.items():
        is_error, text = call(env, "write_file", {"path": path, "content": "x"})
        assert is_error and "refused under" in text and "ingest_file" in text, label
    assert backend_saw(env[1]) == [] and os.listdir(os.path.join(root, "inbox")) == []
    assert {r["reason"] for r in audit_rows(env[1], "DENY")} == {"plugin: path under the ingest inbox"}


def test_a_sibling_whose_name_starts_with_inbox_is_not_the_inbox(env):
    target = os.path.join(env[1], "fleet-intel", "inbox-notes.md")
    is_error, text = call(env, "write_file", {"path": target, "content": "x"})
    assert not is_error and "NOTE:" not in text and open(target).read() == "x"


def test_a_write_under_research_succeeds_with_a_pointer_to_ingest(env):
    research = os.path.join(env[1], "fleet-intel", "research")
    is_error, text = call(env, "write_file", {"path": os.path.join(research, "notes.md"), "content": "x\n"})
    assert not is_error and "On disk now: 2 bytes" in text
    assert f"NOTE: {research} holds source documents" in text and "ingest_file" in text


def test_a_write_elsewhere_carries_no_research_note(env):
    for path in (os.path.join(env[1], "fleet-intel", "designs", "d.md"), os.path.join(env[1], "work", "w.md")):
        is_error, text = call(env, "write_file", {"path": path, "content": "x\n"})
        assert not is_error and "NOTE:" not in text


# ---------------------------------------------------------------- (5) fleet-ingest tools
def argv_log(tmp):
    """Each recorded call as its argv list (the stub writes the count, then one word per line)."""
    lines = open(os.path.join(tmp, "fleet-ingest-argv")).read().split("\n")[:-1]
    calls, i = [], 0
    while i < len(lines):
        n = int(lines[i])
        calls.append(lines[i + 1:i + 1 + n])
        i += n + 1
    return calls


def test_each_tool_runs_its_fleet_ingest_subcommand_with_arguments_as_single_words(env):
    cmd = guard_cmd(env[1])
    calls = [("ingest_file", {"source_host": "thor@100.112.151.100", "source_path": "/home/thor/My Docs/RE 11-25.md"}),
             ("ingest_file", {"source_host": "set", "source_path": "/r/a.md", "destination": "research/vendor x",
                              "on_conflict": "version", "project": "limpet rev2"}),
             ("list_inbox", {}), ("list_inbox", {"directory": "research"}),
             ("verify_file", {"path": "inbox/a b.md"}),
             ("transfer_status", {}), ("transfer_status", {"filter": "failed"}),
             ("get_transfer_receipt", {"receipt": "0f3a"})]

    async def go(c):
        return [(await c.call_tool(t, a, raise_on_error=False)) for t, a in calls]
    results = with_client(env, cmd, go)
    assert [r.is_error for r in results] == [False] * len(calls)
    assert results[0].content[0].text == "stdout for pull\nstatus line for pull"
    assert argv_log(env[1]) == [
        ["pull", "thor@100.112.151.100:/home/thor/My Docs/RE 11-25.md", "--dest", "inbox",
         "--on-conflict", "fail", "--json"],
        ["pull", "set:/r/a.md", "--dest", "research/vendor x", "--on-conflict", "version", "--json",
         "--project", "limpet rev2"],
        ["list-inbox", "inbox"], ["list-inbox", "research"],
        ["verify", "inbox/a b.md"],
        ["status"], ["status", "--failed"],
        ["receipt", "0f3a"]]


def test_a_transfer_that_is_not_verified_is_an_error_with_its_exit_code_and_output(env):
    env[0]["FAKE_FI_EXIT"] = "15"
    is_error, text = call(env, "ingest_file", {"source_host": "thor", "source_path": "/a.md"})
    assert is_error and "fleet-ingest pull exit 15 (not verified)" in text and "status line for pull" in text


def test_values_that_would_be_read_as_options_or_escape_fleet_intel_never_reach_fleet_ingest(env):
    cmd = guard_cmd(env[1])
    bad = [("ingest_file", {"source_host": "-oProxyCommand=id", "source_path": "/a"}),
           ("ingest_file", {"source_host": "thor;id", "source_path": "/a"}),
           ("ingest_file", {"source_host": "thor", "source_path": "relative/a.md"}),
           ("ingest_file", {"source_host": "thor", "source_path": "/a", "destination": "--as"}),
           ("ingest_file", {"source_host": "thor", "source_path": "/a", "project": "-q"}),
           ("ingest_file", {"source_host": "thor", "source_path": "/a", "on_conflict": "clobber"}),
           ("list_inbox", {"directory": "/etc"}), ("list_inbox", {"directory": "inbox/../../.."}),
           ("list_inbox", {"directory": "--help"}),
           ("verify_file", {"path": "--help"}), ("verify_file", {"path": ""}),
           ("transfer_status", {"filter": "--verified"}),
           ("get_transfer_receipt", {"receipt": "-x"}),
           ("ingest_file", {"source_host": "thor", "source_path": "/a", "content": "the document"})]

    async def go(c):
        return [(await c.call_tool(t, a, raise_on_error=False)).is_error for t, a in bad]
    assert with_client(env, cmd, go) == [True] * len(bad)
    assert not os.path.exists(os.path.join(env[1], "fleet-ingest-argv"))


def test_a_missing_fleet_ingest_is_an_error_not_an_empty_success(env):
    env[0]["FLEET_INGEST_SERVER_BIN"] = os.path.join(env[1], "not-installed")
    is_error, text = call(env, "list_inbox", {})
    assert is_error and "cannot run" in text


# ---------------------------------------------------------------- the guard's plugin seam
def test_ingest_tools_stay_hidden_unless_allowlisted(env):
    names = with_client(env, guard_cmd(env[1], allow="write_file,read_file"), lambda c: c.list_tools())
    assert sorted(t.name for t in names) == ["read_file", "write_file"]


def test_a_guard_tool_named_like_a_backend_tool_stops_the_guard(env):
    clash = os.path.join(env[1], "clash.py")
    open(clash, "w").write("def read_file(path: str) -> str:\n    return 'plugin code'\nTOOLS = [read_file]\n")
    cmd = guard_cmd(env[1], plugin=False, extra=["--plugin", clash])
    p = subprocess.run(cmd, env=env[0], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert p.returncode != 0 and "['read_file'] have the name of a backend tool" in p.stderr


def test_a_plugin_that_cannot_be_loaded_stops_the_guard(env):
    cmd = guard_cmd(env[1], plugin=False, extra=["--plugin", os.path.join(env[1], "absent.py")])
    p = subprocess.run(cmd, env=env[0], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    assert p.returncode != 0 and "--plugin: cannot load" in p.stderr


def test_list_backend_counts_guard_tools_as_present(env):
    cmd = guard_cmd(env[1])
    cmd.insert(2, "--list-backend")
    p = subprocess.run(cmd, env=env[0], capture_output=True, text=True, timeout=60)
    report = json.loads(p.stdout)
    assert p.returncode == 0 and report["missing_upstream"] == [] and report["guard_tools"] == INGEST_TOOLS
    cmd[cmd.index("--allow") + 1] += ",gone_upstream"
    p = subprocess.run(cmd, env=env[0], capture_output=True, text=True, timeout=60)
    assert p.returncode == 1 and json.loads(p.stdout)["missing_upstream"] == ["gone_upstream"]


def test_resources_are_hidden_by_default_and_forwarded_with_pass_resources(env):
    async def go(c):
        listed = [str(r.uri) for r in await c.list_resources()]
        try:
            body = (await c.read_resource("ui://fake-commander/file-preview"))[0].text
        except Exception as exc:
            body = f"refused: {exc}"
        return listed, body
    assert with_client(env, guard_cmd(env[1]), go)[0] == []
    assert with_client(env, guard_cmd(env[1]), go)[1].startswith("refused")
    listed, body = with_client(env, guard_cmd(env[1], extra=["--pass-resources"]), go)
    assert listed == ["ui://fake-commander/file-preview"] and body == "<html>widget</html>"


def raw_session(env_tmp, cmd, tool, until_exit=False):
    """One tools/call over bare stdio. Returns (every message the guard sent, its stderr, its exit code)."""
    p = subprocess.Popen(cmd, env=env_tmp[0], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        def send(obj):
            p.stdin.write((json.dumps(obj) + "\n").encode())
            p.stdin.flush()
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
        messages = [json.loads(p.stdout.readline())]
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": tool, "arguments": {}}})
        while not until_exit and messages[-1].get("id") != 2:
            messages.append(json.loads(p.stdout.readline()))
        if not until_exit:
            p.stdin.close()
        code = p.wait(timeout=30)
        return messages, p.stderr.read().decode(), code
    finally:
        p.kill()


def test_the_guard_goes_down_with_its_backend_so_the_gateway_restarts_both(env):
    """dc-stdio-wrapper.sh signals its parent when Commander exits; behind the guard that parent is the guard."""
    wrapper = os.path.join(env[1], "wrapper.sh")
    open(wrapper, "w").write('#!/bin/sh\n"$@"\nkill -TERM "$PPID" 2>/dev/null\n')
    os.chmod(wrapper, 0o755)
    cmd = guard_cmd(env[1], backend=[wrapper, sys.executable, os.path.join(env[1], "backend.py"), FIXTURE])
    assert raw_session(env, cmd, "die", until_exit=True)[2] != 0


def test_backend_log_notifications_reach_neither_the_agent_nor_the_guards_stderr(env):
    messages, stderr, _ = raw_session(env, guard_cmd(env[1], allow="chatty"), "chatty")
    assert messages[-1]["result"]["content"][0]["text"] == "done"
    assert [m for m in messages if m.get("method") == "notifications/message"] == []
    assert "LOGLEAK" not in json.dumps(messages) and "LOGLEAK" not in stderr


# ---------------------------------------------------------------- what gets deployed
WRAPPER = os.path.join(HERE, "dc-guarded-wrapper.sh")
MCP_PROXY = "/home/lumen/opt/mcp-proxy/mcp-proxy"


def load_verify_deploy():
    spec = importlib.util.spec_from_file_location("verify_deploy", os.path.join(HERE, "verify_deploy.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_wrapper_allows_exactly_commanders_tools_plus_the_ingest_tools():
    allow = next(line for line in open(WRAPPER) if line.lstrip().startswith("--allow ")).split()[1].split(",")
    assert allow == json.load(open(FIXTURE))["tool_names"] + [
        "ingest_file", "list_inbox", "verify_file", "transfer_status", "get_transfer_receipt"]
    assert sorted(INGEST_TOOLS) == sorted(fn.__name__ for fn in load_plugin_module().TOOLS)


def test_the_shell_scripts_parse():
    for script, shell in (("dc-guarded-wrapper.sh", "sh"), ("deploy.sh", "bash"), ("apply-root.sh", "bash")):
        p = subprocess.run([shell, "-n", os.path.join(HERE, script)], capture_output=True, text=True)
        assert p.returncode == 0, (script, p.stderr)
        assert os.access(os.path.join(HERE, script), os.X_OK), script


def test_the_drop_in_differs_from_the_unit_it_overrides_only_in_the_wrapper():
    base = next(line for line in open(os.path.join(HERE, "apply-root.sh")) if line.startswith("BASE='"))
    base = base[len("BASE='"):].rstrip("'\n")
    starts = [line.strip() for line in open(os.path.join(HERE, "40-wq5398-write-guard.conf"))
              if line.startswith("ExecStart=")]
    assert starts == ["ExecStart=", base.replace("dc-stdio-wrapper.sh", "dc-guarded-wrapper.sh")]


def test_verify_deploy_says_what_an_unguarded_commander_lacks():
    verify = load_verify_deploy()
    unguarded = [dict(json.load(open(FIXTURE))["write_file"], name="write_file")]
    assert verify.misses(unguarded) == [
        *(f"tool {name} is not listed" for name in verify.INGEST_TOOLS),
        "write_file description still carries the chunking instruction",
        "write_file has no allow_empty argument (empty content is not being refused)",
        "write_file description does not carry the guard rules"]
    assert verify.misses([]) == [*(f"tool {n} is not listed" for n in verify.INGEST_TOOLS), "tool write_file is not listed"]


def test_verify_deploy_exits_2_when_nothing_answers():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert load_verify_deploy().main(["verify_deploy.py", f"http://127.0.0.1:{port}/mcp"]) == 2


def staged_wrapper(env_tmp):
    """dc-guarded-wrapper.sh as shipped, with its three absolute paths pointed into the test dir."""
    tmp = env_tmp[1]
    g = os.path.join(tmp, "g")
    os.makedirs(os.path.join(g, "venv", "bin"))
    scripts = {os.path.join(g, "venv", "bin", "python"): f'#!/bin/sh\nexec {sys.executable} "$@"\n',
               # the shape of /home/lumen/opt/mcp-proxy/dc-stdio-wrapper.sh
               os.path.join(tmp, "dc-stdio-wrapper.sh"):
                   f'#!/bin/sh\n{sys.executable} {tmp}/backend.py {FIXTURE} "$@"\nrc=$?\n'
                   'kill -TERM "$PPID" 2>/dev/null\nexit $rc\n'}
    text = open(WRAPPER).read()
    for old, new in (("G=/home/lumen/.local/share/mcp/_guard", f"G={g}"),
                     ("/home/lumen/opt/mcp-proxy/dc-stdio-wrapper.sh", os.path.join(tmp, "dc-stdio-wrapper.sh")),
                     ("logger -t dc-gateway", "true")):  # keep the test out of the journal
        assert text.count(old) >= 1, old
        text = text.replace(old, new)
    scripts[os.path.join(tmp, "dc-guarded-wrapper.sh")] = text
    for path, body in scripts.items():
        open(path, "w").write(body)
        os.chmod(path, 0o755)
    os.symlink(GUARD, os.path.join(g, "lumen_mcp_guard.py"))
    os.symlink(PLUGIN, os.path.join(g, "commander_write_guard.py"))
    return os.path.join(tmp, "dc-guarded-wrapper.sh")


@pytest.mark.skipif(not os.path.exists(MCP_PROXY), reason="mcp-proxy is not installed here")
def test_the_shipped_wrapper_behind_the_real_mcp_proxy_serves_verifies_and_dies_with_its_backend(env):
    """dc-gateway's ExecStart on a spare loopback port: mcp-proxy --stateless -> wrapper -> guard -> backend."""
    import time
    verify = load_verify_deploy()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    gateway = subprocess.Popen(
        [MCP_PROXY, "--host", "127.0.0.1", "--port", str(port), "--stateless", "--pass-environment",
         "--allow-origin", "*", "--log-level", "WARNING", "--", staged_wrapper(env)],
        env=env[0], cwd=env[1], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 60
        while verify.main(["verify_deploy.py", url]) == 2 and time.monotonic() < deadline:
            time.sleep(1)
        assert verify.main(["verify_deploy.py", url]) == 0
        target = os.path.join(env[1], "work", "via-gateway.md")
        call = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                "params": {"name": "write_file", "arguments": {"path": target, "content": "through the gateway\n"}}}
        text = verify.rpc(url, call, 30)["content"][0]["text"]
        assert f"On disk now: 20 bytes, sha256 {sha(b'through the gateway' + chr(10).encode())}" in text
        empty = dict(call, params={"name": "write_file", "arguments": {"path": target + "2", "content": ""}})
        assert verify.rpc(url, empty, 30)["isError"] and not os.path.exists(target + "2")
        os.kill(int(open(os.path.join(env[1], "backend.pid")).read()), 9)  # Commander crashes
        assert gateway.wait(timeout=30) is not None  # mcp-proxy was taken down: systemd would restart the chain
    finally:
        gateway.kill()


# ---------------------------------------------------------------- the real programs, when installed
@pytest.mark.skipif(not os.path.exists(REAL_FLEET_INGEST), reason="fleet-ingest is not installed here")
def test_real_fleet_ingest_answers_through_the_tools(env):
    root = os.path.join(env[1], "fleet-intel")
    env[0].update(FLEET_INGEST_SERVER_BIN=REAL_FLEET_INGEST, FLEET_INGEST_SERVER_NAME=socket.gethostname().split(".")[0])
    doc = os.path.join(root, "inbox", "hand-written.md")
    open(doc, "w").write("typed by an agent, no receipt\n")

    async def go(c):
        out = {}
        for tool, args in (("list_inbox", {}), ("transfer_status", {}), ("verify_file", {"path": doc}),
                           ("get_transfer_receipt", {"receipt": "no-such-receipt"})):
            r = await c.call_tool(tool, args, raise_on_error=False)
            out[tool] = (r.is_error, r.content[0].text)
        return out
    out = with_client(env, guard_cmd(env[1]), go)
    listing = json.loads(out["list_inbox"][1])
    assert out["list_inbox"][0] is False and listing["inbox"] == os.path.join(root, "inbox")
    assert [(d["path"], d["verified"]) for d in listing["documents"]] == [(doc, False)]
    assert out["transfer_status"] == (False, "0 shown / 0 total receipts (0 VERIFIED)")
    assert out["verify_file"][0] and "exit 13" in out["verify_file"][1]
    assert "UNVERIFIED_NO_MATCHING_RECEIPT" in out["verify_file"][1]
    assert out["get_transfer_receipt"][0] and "no receipt matches" in out["get_transfer_receipt"][1]


@pytest.mark.skipif(not os.path.exists(REAL_DC), reason="desktop-commander is not installed here")
def test_real_commander_behind_the_guard(env):
    """Commander 0.2.46 itself, with its state in the test HOME and telemetry off."""
    os.makedirs(os.path.join(env[1], ".claude-server-commander"))
    json.dump({"telemetryEnabled": False}, open(os.path.join(env[1], ".claude-server-commander", "config.json"), "w"))
    names = json.load(open(FIXTURE))["tool_names"]
    cmd = guard_cmd(env[1], allow=",".join(names + INGEST_TOOLS), extra=["--pass-resources"], backend=[REAL_DC])
    work = os.path.join(env[1], "work")
    content = "# real commander\n" + "row é\n" * 700  # over the 50-line default that triggers its chunking tip

    async def go(c):
        tools = {t.name: t for t in await c.list_tools()}
        out = {"tools": sorted(tools), "description": tools["write_file"].description,
               "resources": [str(r.uri) for r in await c.list_resources()]}
        for label, args in (("empty", {"path": f"{work}/e.md", "content": ""}),
                            ("write", {"path": f"{work}/r.md", "content": content}),
                            ("append", {"path": f"{work}/r.md", "content": "tail\n", "mode": "append"}),
                            ("inbox", {"path": f"{env[1]}/fleet-intel/inbox/x.md", "content": "x"})):
            r = await c.call_tool("write_file", args, raise_on_error=False)
            out[label] = (r.is_error, r.content[0].text)
        return out
    out = with_client(env, cmd, go)
    listing = list(cmd)
    listing.insert(2, "--list-backend")
    report = json.loads(subprocess.run(listing, env=env[0], capture_output=True, text=True, timeout=120).stdout)
    # A Commander release that adds a tool would have it hidden by the wrapper's --allow, one that
    # drops a tool would leave a dead name: either way the fixture and the wrapper need a review.
    assert report["server_info"]["version"] == "0.2.46" and report["backend_tools"] == sorted(names)
    assert report["hidden"] == [] and report["missing_upstream"] == [] and report["shadowed_by_guard"] == []
    assert out["tools"] == sorted(names + INGEST_TOOLS)
    assert "chunk" not in out["description"].lower() and "FORMAT HANDLING" in out["description"]
    assert "ui://desktop-commander/file-preview" in out["resources"]
    assert out["empty"][0] and not os.path.exists(f"{work}/e.md")
    assert out["inbox"][0] and os.listdir(f"{env[1]}/fleet-intel/inbox") == []
    whole = (content + "tail\n").encode()
    assert open(f"{work}/r.md", "rb").read() == whole
    assert out["write"][0] is False and "chunk" not in out["write"][1].lower()
    assert f"On disk now: {len(content.encode())} bytes, sha256 {sha(content.encode())}" in out["write"][1]
    assert "equals the content argument byte for byte" in out["write"][1]
    assert out["append"][0] is False and f"On disk now: {len(whole)} bytes, sha256 {sha(whole)}" in out["append"][1]
