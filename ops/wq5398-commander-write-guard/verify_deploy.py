#!/usr/bin/env python3
"""Read-only check that a Commander gateway serves the wq#5398 write_file guard.

    python3 verify_deploy.py [URL]        default http://127.0.0.1:3100/mcp

Asks the gateway for tools/list (no tool is called, nothing is written) and prints one MISS line
per thing that is wrong. Exit 0 = guard live, 1 = gateway answers but the guard is not in front of
it, 2 = the gateway did not answer.
"""
import json
import sys
import urllib.error
import urllib.request

INGEST_TOOLS = ("ingest_file", "list_inbox", "verify_file", "transfer_status", "get_transfer_receipt")
HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "wq5398-verify", "version": "1"}}}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}


def rpc(url, body, timeout):
    """The JSON-RPC result of one stateless call; the reply is plain JSON or a one-event SSE stream."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=HEADERS)
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # dc-gateway's env has HTTP_PROXY set
    with direct.open(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", "replace")
    for line in text.splitlines():
        line = line.removeprefix("data:").strip()
        if line.startswith("{"):
            msg = json.loads(line)
            if msg.get("id") == body["id"]:
                if "result" not in msg:
                    raise ValueError(f"{body['method']}: {msg.get('error')}")
                return msg["result"]
    raise ValueError(f"{body['method']}: no JSON-RPC reply in the response")


def misses(tools):
    """What a tools/list result lacks, as MISS lines. Empty list = the guard is in front."""
    by_name = {t["name"]: t for t in tools}
    out = [f"tool {name} is not listed" for name in INGEST_TOOLS if name not in by_name]
    write_file = by_name.get("write_file")
    if write_file is None:
        return out + ["tool write_file is not listed"]
    description = write_file.get("description") or ""
    if "chunk" in description.lower():
        out.append("write_file description still carries the chunking instruction")
    if "allow_empty" not in (write_file.get("inputSchema") or {}).get("properties", {}):
        out.append("write_file has no allow_empty argument (empty content is not being refused)")
    if "read back from the file on disk" not in description:
        out.append("write_file description does not carry the guard rules")
    return out


def main(argv):
    url = argv[1] if len(argv) > 1 else "http://127.0.0.1:3100/mcp"
    try:
        rpc(url, INITIALIZE, 20)
        tools = rpc(url, TOOLS_LIST, 60)["tools"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"ERR {url}: {exc}")
        return 2
    problems = misses(tools)
    for problem in problems:
        print(f"MISS {problem}")
    if not problems:
        print(f"OK {url}: {len(tools)} tools, write_file guarded, {len(INGEST_TOOLS)} fleet-ingest tools listed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
