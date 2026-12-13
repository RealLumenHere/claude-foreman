# wq#5398: Desktop Commander write_file guard and fleet-ingest tools

**Status: built and tested, NOT deployed.** The deploy changes the live Commander path, so it is
attended only. Spec: `fleet-intel/designs/fleet-ingest-rca-design-and-integration-2026-11-26.md`
section 3. RCA: wq#5353.

## What it does

Commander runs behind `lumen_mcp_guard.py` with the plugin `commander_write_guard.py`. Nothing in
the npm package is patched, so an update of `@wonderwhy-er/desktop-commander` cannot undo it.

| Spec item | Behaviour | Code |
|---|---|---|
| 1. Reject empty content | `write_file` with `content: ""` is refused before Commander sees it; nothing is created or truncated. `allow_empty: true` writes the empty file on purpose (the guard strips the flag before forwarding). | `before_call` |
| 2. Reply from disk | After Commander reports success the guard opens the file and replies with its byte count and SHA-256, plus whether the file equals (rewrite) or ends with (append) the content argument. A reported success with no readable file, or 0 bytes after non-empty content, is returned as an error. Commander's own "Successfully wrote (N lines)" text is not passed on. | `after_call` |
| 3. No chunking order | The "ALWAYS write in chunks of 25-30 lines" block and the "Files over 50 lines" line are cut from the description. If a later release rewords the order so the cut misses it, a plain description is shown instead. | `describe` |
| 4. Inbox and research | `write_file` under `/home/lumen/fleet-intel/inbox` is refused (symlinks and `..` resolved). A write under `fleet-intel/research` succeeds and its reply ends with a note pointing at `ingest_file`. | `before_call`, `after_call` |
| 5. Ingest tools | `ingest_file`, `list_inbox`, `verify_file`, `transfer_status`, `get_transfer_receipt` run `/home/lumen/bin/fleet-ingest` (`pull`, `list-inbox`, `verify`, `status`, `receipt`) with an argv list, no shell. They take references and metadata only. A non-zero exit is a tool error carrying the exit code and fleet-ingest's output. | `TOOLS` |

Item 4 covers `write_file` only, as specified. `edit_block`, `move_file` and a shell can still put
a file in the inbox; `verify_file` and `list_inbox` show such a file as unverified.

The guard gained three general features for this (`ops/wq4514-mcp-install-batch/lumen_mcp_guard.py`):
`--plugin FILE` (the hooks above), `--pass-resources` (Commander's tool definitions point at its
`ui://` widgets), and backend log notifications are now dropped for every guarded server (in front
of Commander they put 29 lines of its log text on the guard's stderr in a five-call session).

## What else changes for agents on Commander

Found by running the real Commander 0.2.46 behind the guard:

- A tool call with an argument the tool does not declare is refused with a correctable error.
  Commander alone ignores unknown keys.
- MCP prompts are not listed (the `get_prompts` tool is unaffected). Resources are forwarded.
- `serverInfo` is the guard's (`desktop-commander`, the mcp library version), not Commander's.
- `PYTHONPATH=/home/lumen/opt/mcp-proxy/lib`, which mcp-proxy leaks into Commander today, is
  scrubbed from Commander's environment and so from every process it starts (wq#4944).
- A tool that a later Commander release adds stays hidden until it is added to `--allow` in
  `dc-guarded-wrapper.sh`. `deploy.sh` fails its tests when the installed Commander's tool list
  differs from `fixtures/commander-0.2.46.json`, so an update is noticed at the next deploy, not
  before: after any Commander update, re-run the tests (below).

## Deploy (attended, on Lumen)

The restart in step 3 ends every Commander session and the processes started through it. Check
first: Commander `list_sessions`, and that no fleet job is mid-run through Commander.

1. Land this branch and update the checkout:

       ssh lumen@100.117.66.102 'git -C /home/lumen/foreman pull --ff-only'

2. Stage 1, as lumen. Runs the tests (real Commander in a throwaway HOME, real fleet-ingest in a
   throwaway root, the shipped wrapper behind the real mcp-proxy on a spare port), then copies the
   guard, the plugin and the wrapper. dc-gateway is not touched:

       ssh lumen@100.117.66.102 '/home/lumen/foreman/ops/wq5398-commander-write-guard/deploy.sh'

   The new `lumen_mcp_guard.py` is shared: the other guarded MCP servers (gitea, docker, grafana,
   playwright, ...) pick it up when they next start. Their suites are part of the test run.

3. Stage 2, as root, detached. Adds the drop-in, restarts dc-gateway, waits up to 90 s for
   `verify_deploy.py` to pass, and removes the drop-in and restarts again if it does not:

       ssh lumen@100.117.66.102 'sudo systemd-run --unit=wq5398-dc-guard --collect /home/lumen/foreman/ops/wq5398-commander-write-guard/apply-root.sh'
       ssh lumen@100.117.66.102 'tail -n 5 /home/lumen/logs/wq5398-apply.log'

   The last log line is `LIVE: OK ...`, `ROLLED BACK: ...` or `ROLLBACK INCOMPLETE: ...`.

4. Check from a claude.ai session on Commander: `write_file` with empty content is refused; a
   normal write answers with bytes and sha256; `transfer_status` answers; a file preview widget
   still renders.

5. Record it: `lumen_state.py ingest` the fact that Commander runs behind the guard, update
   `fleet-intel/infrastructure/commander.md` and the Status line of the design doc, section 3.

## Verify (read-only, any time)

    ssh lumen@100.117.66.102 'python3 /home/lumen/foreman/ops/wq5398-commander-write-guard/verify_deploy.py'

Exit 0 `OK`, 1 with one `MISS` line per gap (the guard is not in front), 2 if the gateway does not
answer. Guard decisions: `/home/lumen/.local/state/lumen-mcp-guard/desktop-commander.jsonl`
(tool names and argument keys, never values).

## Rollback

    ssh lumen@100.117.66.102 'sudo systemd-run --unit=wq5398-dc-guard-rollback --collect /home/lumen/foreman/ops/wq5398-commander-write-guard/apply-root.sh --rollback'

Removes the drop-in and restarts dc-gateway on `dc-stdio-wrapper.sh`, which this bundle never
edits. The staged files can stay. The previous guard is at
`/home/lumen/.local/share/mcp/_guard/lumen_mcp_guard.py.bak.<timestamp>`.

## Tests

    ssh lumen@100.117.66.102 '/home/lumen/.local/share/mcp/_guard/venv/bin/python -m pytest -q /home/lumen/foreman/ops/wq5398-commander-write-guard'

38 tests. The stand-in backend carries the tool definition captured from Commander 0.2.46 and
answers the way its handler does; the first test reproduces the defect on it without the plugin.
Three tests run the real programs and skip where they are not installed.
