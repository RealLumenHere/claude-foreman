# AGENT_DEFINITION_TABLE: runtimes as data for multi-runtime fworkers (wq#4867)

Status: DESIGN ONLY. No code, no config file, no wq schema change in this ticket.
Author: fworker-wq4867, 2026-12-13.
Parent research: scratch/research/paradev_ccc_patterns.md section 4 (wq#4862).
Siblings from the same research: EVENT_STREAM_DISPATCH_SPEC.md (wq#4868), WORKTREE_DELETE_SAGA.md (wq#4866).

## 0. Summary

Paradev describes each coding agent as a record of command strings. The parent research proposed lifting that table into foreman so `wq` model and effort columns could pick codex, opencode or gemini workers.

Reading fworker changed the shape of the job. Foreman already runs three runtimes (`claude`, `aider`, `sdk`), selected by a hardcoded tuple and about twenty lines in fworker.py that test which runtime is active. The argv is the smallest part of what differs between them. The parts that matter are the event stream, the guard, the session model, the auth pool and who lands the PR. Paradev's record has none of those fields because Paradev types a command into a terminal on a developer's desktop and a human watches it.

So the proposal is a wider record than Paradev's, in a new file `harness/runtimes.yaml`, with the three existing runtimes as its first rows. Section 3 has the schema. Section 4 has the rows. Section 5 maps `wq` model and effort onto it. Section 9 lists the build order, where the first phase changes no behaviour and has a test that can fail.

One finding cuts against the ticket's framing. "Zero Anthropic API spend" holds for all three new runtimes, but only codex is a zero-spend path overall, and only if it runs on a ChatGPT plan login. Gemini needs a paid API key. Opencode spends whatever its provider charges. Sections 4.2 to 4.4 have the detail.

## 1. Verified state in foreman, 2026-12-13

All paths are relative to the foreman repo at this branch's base.

| fact | where |
|---|---|
| The runtime set is a tuple, `("claude", "aider", "sdk")` | harness/fworker.py:4028 |
| Runtime comes from `--runtime`, then `FOREMAN_RUNTIME`, then `claude` | harness/fworker.py:4046-4051 |
| The dispatcher forwards its own `FOREMAN_RUNTIME` into the spawn env | dispatcher/foreman_dispatcher.py:2073-2076 |
| The spawn argv carries `--model`, `--effort`, `--archetype` and no runtime | orchestrator/router.py:1730-1735 |
| `wq` stores `model`, `effort`, `archetype`. It has no runtime column | `wq show 4867`, router.py:1195 |
| The claude argv is built in one function | harness/fworker.py:3035-3071 |
| The aider argv is built in a second function | harness/fworker.py:4066-4080 |
| The sdk runtime takes the claude argv and emits the same stream-json | harness/fworker.py:4029-4033 |
| aider prints plain text, so the harness writes the result frame itself | harness/fworker.py:4162-4207 |
| The pool gate branches per runtime | harness/fworker.py:4211-4223 |
| Runtime choice order is explicit, session owner, ticket marker, config, eligibility, credit | harness/api_credit.py:356-392 |
| A session belongs to the runtime that made it, told apart by the `sdk-` prefix | harness/api_credit.py:366-370 |
| Auth is chosen by pool, static OAuth bearer for cloud and gateway key for local | harness/fworker.py:2799-2864 |
| The ops-apply lane refuses every runtime except cloud `claude -p` | harness/fworker.py:4701-4708 |
| The supervisor reads session id from the init frame and the verdict from the result frame | harness/classifier.py:212-214, 336-350 |
| The guard is a Claude Code PreToolUse hook, with Stop and lifecycle hooks beside it | harness/worker-settings.json:136-185 |
| Rung grammar is `model@effort(condition)`, with `@local` as a pool marker | orchestrator/router.py:296-313 |
| `harness/agents.yaml` already exists and means archetypes, not runtimes | harness/agents.yaml:1-7 |

Three things follow.

The name `agents.yaml` is taken. It holds per-archetype knobs from wq#1301. The new table is `runtimes.yaml` and its rows are runtimes. Calling them agents would confuse two files that sit in the same directory.

Foreman has already met the three integration shapes a new runtime can have. `claude` speaks the native stream. `sdk` is a child that imitates the claude argv and stream so `run_child()` supervises it unchanged. `aider` speaks nothing structured, so the harness watches for output, then lands the diff and writes a synthetic result frame. Any new runtime is one of these three.

Runtime is invisible to `wq` and to the router. A ticket cannot be routed to a runtime. It can only inherit one from the dispatcher's environment or from the API credit heuristic.

## 2. Paradev's record

Source: `packages/shared/src/builtin-terminal-agents.ts` on main, fetched 2026-12-13 from https://raw.githubusercontent.com/ParadevAI/Paradev/main/packages/shared/src/builtin-terminal-agents.ts. MIT per the parent research.

Fields: `id`, `label`, `description`, `command`, `promptCommand`, `promptCommandSuffix`, `resumeCommand`, `forkCommand` with a `{sessionId}` token, `nonInteractiveCommand`, `promptTransport` of `args` or `stdin`, `taskPromptTemplate`.

Rows worth copying from, quoted from that file:

| id | nonInteractiveCommand | resumeCommand | forkCommand |
|---|---|---|---|
| claude | `claude --strict-mcp-config -p` | `claude --dangerously-skip-permissions --resume` | `claude --dangerously-skip-permissions --resume {sessionId} --fork-session` |
| codex | `codex exec --skip-git-repo-check` | `codex --dangerously-bypass-approvals-and-sandbox --dangerously-bypass-hook-trust resume` | same prefix, then `fork {sessionId}` |
| opencode | `opencode run --agent plan` | `opencode --session` | `opencode --session {sessionId} --fork` |
| agy | `agy -p` | `agy --dangerously-skip-permissions --conversation` | none |
| amp | `amp -x`, prompt on stdin | `amp threads continue` | none |

Two differences from the parent research, which read commit bcc2455 on 2026-11-04. Main no longer has a `gemini` row. It has `agy`, Google's Antigravity CLI. And the list has grown to include `omp`, `pi` and `pdev`.

What foreman should not copy:

- Shell strings. Paradev types the command into a PTY, so a string is natural. fworker calls `subprocess` with an argv list. A string template would need a shell or a splitter, and a prompt would pass through both. The schema below uses argv lists, and section 3 has the token rules.
- The permission flags. Every interactive Paradev command disables the agent's own approvals and sandbox. That is a choice for a desktop with a person at it. The Codex docs say to avoid `--dangerously-bypass-approvals-and-sandbox` outside a dedicated sandbox (https://learn.chatgpt.com/docs/developer-commands.md, fetched 2026-12-13). No row in the foreman table may carry a bypass flag. The lint in section 9 enforces that.
- The assumption that a command string is the whole integration. Section 1 shows it is not.

## 3. Proposed schema

File: `harness/runtimes.yaml`, loaded by a new `harness/runtimes_spec.py` built the same way as `agents_spec.py`. One top-level `runtimes:` map keyed by runtime id.

```yaml
version: 1
runtimes:
  <id>:                      # what --runtime / FOREMAN_RUNTIME / models.yaml `runtime:` name
    label: str
    status: live | staged | dark
      # live: selectable. staged: selectable only by explicit --runtime, for canaries.
      # dark: row is documentation, loader refuses to select it.
    bin:
      env: str | null        # env var that overrides the path, e.g. FOREMAN_AIDER_BIN
      flag: str | null       # fworker flag that overrides it, e.g. --claude-bin
      default: str           # absolute path, or a bare name resolved on PATH

    shape: native | emulated | text | adapted
      # native:   child emits Claude Code stream-json. run_child() reads it as is.
      # emulated: child is a fleet-owned program that takes the claude argv and
      #           emits the same stream-json (today: fworker_sdk.py).
      # text:     child emits unstructured text. Harness judges by diff and writes
      #           the result frame (today: aider).
      # adapted:  child emits its own JSONL. `adapter` names the translator.
    adapter: str | null      # required when shape=adapted. A function name in
                             # harness/runtime_adapters.py, section 7.

    commands:                # argv lists. Each element is a literal or one {token}.
      run:    [str, ...]     # first attempt
      resume: [str, ...] | null         # continue session {sessionId} in place
      fork:   [str, ...] | null         # new session branched from {sessionId}
      resume_no_prompt: [str, ...] | null
        # the wq#4765 grant-approval shape. null means the runtime cannot hold a
        # deferred tool call, so hold_gate and park-resume are off for it.

    prompt:
      transport: args | stdin
      template: worker | ticket-message
        # worker: the full fworker prompt (rules, wq, lumen-pr, evidence gate).
        # ticket-message: title + detail + "edit files, do not commit" (aider today).

    model:
      argv: [str, ...] | null   # e.g. ["--model", "{model}"]. null = fixed by `fixed`.
      fixed: str | null         # runtime ignores the wq model column and uses this
      id_map: {wq_id: vendor_id} | passthrough
    effort:
      argv: [str, ...] | null   # e.g. ["--effort", "{effort}"]
      env: str | null           # e.g. CLAUDE_CODE_EFFORT_LEVEL
      ladder: {low: str, medium: str, high: str, xhigh: str, max: str} | none
        # maps the wq ladder to the vendor's names. A wq level may map to the same
        # vendor level as its neighbour. `none` means the runtime has no effort knob
        # and the wq effort column is recorded but not passed.
    turns:
      argv: [str, ...] | null   # e.g. ["--max-turns", "{maxTurns}"]
      count_from: str | null    # adapted shapes: which frame type counts as a turn
    dirs:
      cwd: process | [str, ...] # process = subprocess cwd. Or a flag, e.g. ["-C", "{worktree}"]
      add_dir: [str, ...] | null   # repeated once per granted dir

    session:
      id_prefix: str            # "" for claude, "sdk-" today. New runtimes get one each
                                # so a stored resume_session names its owner.
      resumable: bool

    auth:
      kind: oauth_file | gateway_key | env_file | cli_login | api_key_file
      source: str               # a path or env var NAME. Never a value.
      pool: str                 # a key of models.yaml `pools:`
      spend: max_subscription | api_credit | local | other_subscription | vendor_api
    gate: governor | api_credit | none | vendor_window
      # what dispatch_gate() consults before a claim. Replaces fworker.py:4211-4223.

    guard:
      kind: claude_hooks | vendor_sandbox | none
      settings: str | null      # claude_hooks: the settings/permission profile path
      sandbox_argv: [str, ...] | null   # vendor_sandbox: e.g. ["--sandbox", "workspace-write"]
      tools_for_worker: bool    # may the child run wq / lumen-pr itself
    lands_pr: worker | harness
      # worker: the child commits, opens, lands and runs `wq done` (claude today).
      # harness: the child only edits. fworker stages, lands and closes (aider today).

    allowed_archetypes: [str, ...] | all
    denied_lanes: [str, ...]    # ops-apply is denied for every guard.kind != claude_hooks
    verify: always | routed
      # always: every diff this runtime authors gets the sonnet verify-pass,
      # as verify_pass.local_author_always does for local models today.
      # routed: the archetype's own routing decides, as it does for claude today.
      # The key is `verify`, not `verify_pass`. A key ending in pass, key, token or
      # secret followed by a 12-character value matches the kv-secret tripwire
      # (harness/tests/test_masking.py:293), and the first draft of this doc failed
      # the required suite that way. Phase 1 should name runtimes.yaml keys with
      # the same care.
```

### Tokens

`{bin}`, `{prompt}`, `{model}`, `{effort}`, `{maxTurns}`, `{sessionId}`, `{settingsFile}`, `{worktree}`, `{addDir}`, `{runDir}`, `{attempt}`, `{mcpConfig}`.

Tokens come in two classes and the loader treats them differently.

Free-text tokens are `{prompt}` and `{mcpConfig}`. Each must be a whole argv element. The loader rejects a row that embeds one inside a longer string. Since fworker passes a list to `subprocess` and never a shell, a prompt with spaces, quotes or newlines cannot split into extra arguments. A prompt that starts with a dash is the remaining risk, because the child's own parser may read it as a flag. A row with `transport: args` must therefore put `{prompt}` directly after the flag that takes it, or after a `--` separator. For `transport: stdin` the `{prompt}` token must not appear in argv at all.

Closed tokens are the rest. fworker validates each against a fixed set or pattern before rendering: `{model}` against models.yaml ids, `{effort}` against the row's ladder values, `{sessionId}` against the row's id pattern, `{attempt}` and `{maxTurns}` as integers, the path tokens as absolute paths fworker itself built. A closed token may sit inside a longer element, as in `{runDir}/aider-chat-a{attempt}.md` or `model_reasoning_effort={effort}`.

The `{model...}`, `{effort...}`, `{turns...}`, `{addDir...}` and `{sandbox...}` forms in the rows below are shorthand for "insert that block's argv here if it applies, repeated per value for add-dirs". The real file needs an explicit syntax for this. Choosing it is phase 1 work.

### Why each field beyond Paradev's exists

| field | the branch in fworker it replaces |
|---|---|
| `shape`, `adapter` | `run_aider_child` vs `run_child` vs sdk swap, fworker.py:4162, 4259 |
| `gate` | `dispatch_gate`, fworker.py:4211-4223 |
| `auth.pool`, `auth.kind` | `build_env` pool split, fworker.py:2809-2815, 2849-2855, and `aider_backend_env`, 4054-4063 |
| `session.id_prefix` | `startswith("sdk-")`, api_credit.py:368 and fworker.py:4246 |
| `guard`, `denied_lanes` | ops-apply refusal, fworker.py:4701-4708 |
| `lands_pr` | `land_aider_changes`, fworker.py:4192 |
| `prompt.template` | the aider ticket message, fworker.py:4070-4073 |
| `commands.resume_no_prompt` | `resume_no_prompt` in `build_claude_cmd`, fworker.py:3045-3052 |

## 4. Rows

### 4.1 Existing runtimes, transcribed from the code

These three rows must reproduce today's argv exactly. That is the phase 1 acceptance test.

```yaml
  claude:
    label: Claude Code
    status: live
    bin: {env: null, flag: --claude-bin, default: /home/lumen/.npm-global/bin/claude}   # fworker.py:6570
    shape: native
    adapter: null
    commands:
      run:    ["{bin}", "-p", "{prompt}", "{model...}", "{effort...}", "{turns...}",
               "--settings", "{settingsFile}", "--permission-mode", "acceptEdits",
               "{addDir...}", "--output-format", "stream-json", "--verbose",
               "--include-hook-events", "--mcp-config", "{mcpConfig}"]
      resume: [run..., "--resume", "{sessionId}"]
      fork:   [run..., "--resume", "{sessionId}", "--fork-session"]   # not used today, section 8
      resume_no_prompt: ["{bin}", "-p", rest-of-run-without-prompt..., "--resume", "{sessionId}"]
    prompt: {transport: args, template: worker}
    model:  {argv: ["--model", "{model}"], fixed: null, id_map: passthrough}
    effort: {argv: ["--effort", "{effort}"], env: CLAUDE_CODE_EFFORT_LEVEL,
             ladder: {low: low, medium: medium, high: high, xhigh: xhigh, max: max}}
    turns:  {argv: ["--max-turns", "{maxTurns}"], count_from: null}
    dirs:   {cwd: process, add_dir: ["--add-dir", "{addDir}"]}
    session: {id_prefix: "", resumable: true}
    auth:   {kind: oauth_file, source: FOREMAN_OAUTH_TOKEN_FILE, pool: session, spend: max_subscription}
    gate: governor
    guard: {kind: claude_hooks, settings: harness/worker-settings.json, sandbox_argv: null, tools_for_worker: true}
    lands_pr: worker
    allowed_archetypes: all
    denied_lanes: []
    verify: routed

  sdk:
    label: Anthropic SDK via LiteLLM
    status: live
    bin: {env: FOREMAN_SDK_BIN, default: harness/fworker_sdk.py}
    shape: emulated            # same commands block as claude, different bin
    session: {id_prefix: "sdk-", resumable: true}
    auth:   {kind: gateway_key, source: foreman-apicredit, pool: api_credit, spend: api_credit}
    gate: api_credit
    lands_pr: worker
    denied_lanes: [ops-apply]

  aider:
    label: aider on lumen/code
    status: live
    bin: {env: FOREMAN_AIDER_BIN, default: /home/lumen/.local/bin/aider}
    shape: text
    commands:
      run: ["{bin}", "--model", "{model}", "--message", "{prompt}", "--yes-always",
            "--no-auto-commits", "--no-dirty-commits", "--no-gitignore",
            "--no-show-model-warnings", "--no-check-update", "--no-analytics",
            "--no-pretty", "--no-stream", "--no-fancy-input",
            "--no-suggest-shell-commands", "--no-restore-chat-history",
            "--chat-history-file", "{runDir}/aider-chat-a{attempt}.md",
            "--input-history-file", "{runDir}/aider-input-a{attempt}"]
      resume: null
      fork: null
      resume_no_prompt: null
    prompt: {transport: args, template: ticket-message}
    model:  {argv: null, fixed: openai/lumen/code, id_map: passthrough}
    effort: {argv: null, env: null, ladder: none}
    turns:  {argv: null, count_from: null}
    session: {id_prefix: "aider-", resumable: false}
    auth:   {kind: env_file, source: /etc/lumen-aider-fworker.env, pool: local, spend: local}
    gate: none
    guard: {kind: none, settings: null, sandbox_argv: null, tools_for_worker: false}
    lands_pr: harness
    denied_lanes: [ops-apply]
    verify: always
```

Notes on the transcription. The `claude` `local_profile` flags and the gateway env for local-pool models stay a property of the model's pool, not of the runtime, as they are today in `build_env`. The claude `run` row puts `{prompt}` directly after `-p`, which is where `build_claude_cmd` puts it. The aider row puts it directly after `--message`.

### 4.2 codex, proposed, status staged

Verified from https://learn.chatgpt.com/docs/non-interactive-mode.md and https://learn.chatgpt.com/docs/developer-commands.md, both fetched 2026-12-13:

- `codex exec "<task>"` runs without interaction. Progress goes to stderr and the final message to stdout.
- `--json` turns stdout into JSONL. Event types are `thread.started` with a `thread_id`, `turn.started`, `turn.completed` with a `usage` object, `turn.failed`, `item.*` and `error`. Item types include agent messages, reasoning, command executions, file changes and MCP tool calls.
- The default sandbox is read-only. `--sandbox workspace-write` allows edits inside the workspace. `--add-dir` adds a writable root. `-C` sets the working directory. `--full-auto` no longer exists.
- `codex exec resume <SESSION_ID>` continues a session. `codex exec fork <SESSION_ID> [PROMPT]` copies it into a new one. A prompt of `-` reads the prompt from stdin.
- `-o <path>` writes the final message to a file.
- Auth is the saved CLI login by default, or `CODEX_API_KEY` for one invocation. Running as a ChatGPT account in automation is a documented path. The docs call it advanced, say to treat `~/.codex/auth.json` as a password, and say Codex refreshes that file in place.
- `-c key=value` overrides config for one invocation.
- Codex refuses to run outside a git repository unless told otherwise. A fworker worktree is one, so the row does not need `--skip-git-repo-check`.

Not verified, to be checked with `codex exec --help` on a host that has the CLI before the row goes live:

- UNVERIFIED: the model flag is `-m` / `--model`. The flag tables on the reference page render client-side and did not come through the fetch.
- UNVERIFIED: effort is set with `-c model_reasoning_effort=<level>`. The same page confirms a reasoning effort setting exists (`/model --reasoning=high`) but not the exec-time spelling or the level names.
- Unknown: a turn ceiling flag. Searched "codex exec --json resume non-interactive documentation" and read both pages. Neither names one.
- UNVERIFIED: Codex has a hooks mechanism. Paradev passes `--dangerously-bypass-hook-trust`, which implies one. Whether a Codex hook can run `guard.sh` before each command is the open question that decides how far this runtime can be trusted. See section 6.

```yaml
  codex:
    label: OpenAI Codex CLI
    status: staged
    bin: {env: FOREMAN_CODEX_BIN, default: codex}
    shape: adapted
    adapter: codex_jsonl
    commands:
      run:    ["{bin}", "exec", "--json", "{sandbox...}", "-C", "{worktree}", "{addDir...}",
               "{model...}", "{effort...}", "-o", "{runDir}/codex-last-a{attempt}.md", "-"]
      resume: ["{bin}", "exec", "{sandbox...}", "-C", "{worktree}", "{addDir...}",
               "resume", "{sessionId}", "--json", "-"]
      fork:   ["{bin}", "exec", "fork", "{sessionId}", "--json", "-"]
      resume_no_prompt: null
    prompt: {transport: stdin, template: ticket-message}
    model:  {argv: ["--model", "{model}"], fixed: null, id_map: passthrough}      # UNVERIFIED flag
    effort: {argv: ["-c", "model_reasoning_effort={effort}"], env: null,          # UNVERIFIED key
             ladder: {low: low, medium: medium, high: high, xhigh: high, max: high}}   # level names UNVERIFIED
    turns:  {argv: null, count_from: turn.started}
    dirs:   {cwd: ["-C", "{worktree}"], add_dir: ["--add-dir", "{addDir}"]}
    session: {id_prefix: "codex-", resumable: true}
    auth:   {kind: cli_login, source: CODEX_HOME, pool: codex_plan, spend: other_subscription}
    gate: vendor_window
    guard: {kind: vendor_sandbox, settings: null, sandbox_argv: ["--sandbox", "workspace-write"], tools_for_worker: false}
    lands_pr: harness
    allowed_archetypes: [mechanical-edit, probe-build, standard-engineering]   # never fire-response
    denied_lanes: [ops-apply]
    verify: always
```

The docs place `--sandbox`, `-C` and `--add-dir` before the `resume` subcommand, and the resume row follows that. The exact position of `--json` and `-` on `resume` and `fork` needs the same `--help` check.

Prompt goes on stdin. The full worker prompt is long and argv has a size limit. More to the point, `ps` shows argv to every user on the box, and the prompt carries ticket text.

### 4.3 opencode, proposed, status staged

Verified from https://opencode.ai/docs/cli/commands/, fetched 2026-12-13:

- `opencode run "<message>"` runs without the interactive interface.
- `--format json` emits newline-delimited JSON.
- `--session <id>` continues a specific session and `--continue` continues the last one. Session ids look like `ses_4f2a1c`.
- `--model <provider>/<model>` selects the model. `--agent <name>` selects an agent profile. `--file` attaches files.
- `--auto` approves every permission that is not explicitly denied.
- In CI the docs pass a provider API key in the environment and use `--standalone` so a private server receives it.
- `opencode acp` starts an Agent Client Protocol server on stdin and stdout.

Not verified:

- Unknown: the event names in `--format json` output. The commands page does not list them. A third-party cheatsheet exists (littlebearapps.com) and I did not use it as a source. Capture a real run instead.
- Unknown: an effort or variant flag. Searched "opencode run --format json --session CLI docs". The page has no match for `--variant`.
- Unknown: fork in run mode. Paradev lists `opencode --session {sessionId} --fork` for the interactive command. The commands page has no match for `--fork`.
- Unknown: a turn ceiling.

Opencode is provider-neutral, and that is its use here. Pointed at the LiteLLM gateway, it is a second way to drive the local pool, with a JSON event stream that aider lacks. ISSUE-LOG row 1451 records the aider runtime killed twice for inactivity at 240s while it scanned the repo map and printed nothing. With plain text the supervisor's only liveness signal is "a line arrived". A structured stream gives it real frames to watch. That is the reason to try it, and the local pool's 0 of 166 success record (models.yaml:413-419) is the reason not to expect much until a local model passes the re-entry bar.

```yaml
  opencode:
    label: opencode on the LiteLLM gateway
    status: staged
    bin: {env: FOREMAN_OPENCODE_BIN, default: opencode}
    shape: adapted
    adapter: opencode_jsonl
    commands:
      run:    ["{bin}", "run", "--format", "json", "--standalone", "{model...}", "{prompt}"]
      resume: ["{bin}", "run", "--format", "json", "--standalone", "--session", "{sessionId}", "{prompt}"]
      fork: null                 # unknown in run mode
      resume_no_prompt: null
    prompt: {transport: args, template: ticket-message}     # stdin support unknown
    model:  {argv: ["--model", "{model}"], fixed: null, id_map: {local-worker: litellm/local-worker}}
    effort: {argv: null, env: null, ladder: none}
    turns:  {argv: null, count_from: null}                  # event names unknown
    dirs:   {cwd: process, add_dir: null}
    session: {id_prefix: "oc-", resumable: true}
    auth:   {kind: gateway_key, source: token-engine, pool: local, spend: local}
    gate: none
    guard: {kind: none, settings: null, sandbox_argv: null, tools_for_worker: false}
    lands_pr: harness
    allowed_archetypes: [mechanical-edit, probe-build]
    denied_lanes: [ops-apply]
    verify: always
```

The row leaves `--auto` out on purpose. With it, opencode approves anything not explicitly denied, and foreman has no deny list in opencode's format yet. Without it, a permission request in a headless run presumably stalls or fails. Which of the two is something the canary must find out. If the answer is "stalls", the row needs an opencode permission config that mirrors the guard's deny list before it can do real work.

### 4.4 gemini, proposed, status dark

Verified from https://geminicli.com/docs/cli/headless/, fetched 2026-12-13, page dated 2026-03-10:

- `gemini -p "<prompt>"` or any non-TTY run is headless.
- `--output-format stream-json` emits JSONL events `init` (session id, model), `message`, `tool_use`, `tool_result`, `error` and `result` (aggregated stats and per-model token usage).
- Exit codes are 0 success, 1 general or API error, 42 input error, 53 turn limit exceeded.

The same page carries a banner: "Unpaid tier and Google One users: Gemini CLI was replaced by Antigravity CLI on June 18th, 2026", and says Gemini CLI is not optimized for Gemini 4 Neon. Paradev's main branch swapped its `gemini` row for `agy` in the same period.

Unknown: the headless resume flag and the turn limit flag. The headless page names neither. Searched "gemini cli headless mode --output-format stream-json".

The row stays dark for a reason that has nothing to do with flags. research/GEMINI_ACCESS.md (wq#2627) found that Google restricts consumer OAuth quota to first-party clients and suspends accounts over third-party use. Running the first-party CLI itself is not third-party use, but an unattended fleet worker on a consumer login is close enough to the line that I would not put Frank's Google account behind it. That leaves a paid API key, which is vendor pay-per-token and needs Frank's approval under standing rule 14. models.yaml already stages `gemini-3-flash` as DARK behind the same key (models.yaml:298-305). The runtime row waits on the same decision.

The event stream is the closest of the three to Claude Code's: an init frame with a session id, tool_use and tool_result frames, a result frame. If the key arrives, the `gemini_jsonl` adapter is the smallest of the three to write.

## 5. Mapping wq model and effort onto the table

### 5.1 Where runtime comes from

No new `wq` column in the first version. A model already implies its runtime in every case that exists today, and the ticket says no runtime change. The proposal adds one optional key per model in research/models.yaml:

```yaml
  - id: gpt-codex-default        # placeholder id. The real Codex model ids are not verified here.
    status: DARK
    runtime: codex               # new key. Absent means claude.
    pools: [codex_plan]
    efforts: [low, medium, high]
```

The router keeps stamping `model` and `effort` (router.py:1195). fworker resolves runtime in this order, which is the existing order in api_credit.py:356-392 with one rung added:

1. `--runtime` or `FOREMAN_RUNTIME`.
2. The owner of the stored `resume_session`, read from `session.id_prefix`.
3. Ticket markers such as `[sdk]` and `[no-sdk]`.
4. The `runtime:` key of the stamped model in models.yaml. This is the new rung.
5. The API credit heuristic, which may swap `claude` for `sdk`.
6. `claude`.

A routing chain can then mix runtimes with no grammar change, because a rung is still `model@effort`:

```yaml
  mechanical-edit: [sonnet-5-5@low, gpt-codex-default@medium]
```

A fails-walk that advances from rung 1 to rung 2 changes runtime as a side effect. Rule 2 above stops it from trying to resume a Claude session under codex. The retry starts a fresh session and gets attempt 1's context through the reflexion critique, the way a cross-model retry does today.

A `runtime` column on `wq` becomes worth adding only when the same model id is reachable through two runtimes and the router needs to choose between them. That already holds for `sdk` and `claude`, and the credit heuristic covers it. I would wait for a second case.

### 5.2 Effort

`wq` keeps the five-level ladder from models.yaml:503-517. Each row's `effort.ladder` translates it. Three rules:

- If the row's ladder is `none`, fworker passes nothing and records the wq effort in the attempt record as requested but not applied.
- If a level has no vendor equivalent, the row maps it down, never up. This is the existing downgrade rule at models.yaml:517.
- The attempt record gains `effort_requested` and `effort_applied`. Without both, a CAL-1 style comparison across runtimes would compare numbers that mean different things. The note at models.yaml:428-431 already warns that effort names do not carry the same depth across model versions. Across vendors they carry even less.

### 5.3 Pools and gates

Each runtime names a pool, and the pool must exist in models.yaml `pools:`. Two new pools are needed:

```yaml
  codex_plan:  {kind: vendor_window, source: codex_cli, note: "ChatGPT plan limits. Window length and meter source unverified."}
  api_credit:  {kind: monthly_grant, source: api_credit_ledger, note: "already real, harness/api_credit.py. Not yet listed as a pool."}
```

`gate: vendor_window` is a new gate kind with no implementation. Until someone finds a way to read Codex plan usage, it should behave as a fixed concurrency cap of 1 plus the existing backend cooldown file, so a rate-limited codex rung cools off the way a hung local backend does (fworker.py:243-257).

## 6. What the table cannot turn into data

This section is the reason the new rows are `staged` and not `live`.

A cloud claude worker is trusted to run `wq done` and `lumen-pr land` because five things hold at once. A PreToolUse hook runs `guard.sh` before every tool call. A per-command allowlist bounds Bash. A Stop hook refuses to end the session without evidence. The supervisor masks secrets in every frame. And the session can pause on a deferred tool call and resume without a prompt. Four of those five are Claude Code features. Only masking is runtime-neutral, because it runs on the child's stdout inside `run_child()`.

A runtime without those hooks gets the aider treatment, which the code already has:

| control | claude | aider today | codex, opencode proposed |
|---|---|---|---|
| deny list before each command | guard.sh hook | none, aider is told not to run shell | vendor sandbox for codex, nothing for opencode |
| may run wq, lumen-pr | yes | no, harness lands | no, harness lands |
| evidence gate | Stop hook | harness checks the diff is non-empty | same as aider |
| verify-pass on the diff | by archetype | always | always |
| hold and park | yes | no | no |
| ops-apply lane | yes | refused | refused |

Two consequences.

First, `lands_pr: harness` runtimes cannot satisfy an evidence gate that asks the worker to write `evidence.json` with a citation. The harness would have to write it, and a harness-written citation proves only that a diff exists. For these runtimes the mandatory verify-pass is the real check. That is the existing arrangement for local-authored diffs and I would keep it.

Second, the codex sandbox is weaker than the guard in one specific way. `workspace-write` limits where files can be written. It does not stop the child reading a credential file that uid lumen can read, and the guard's deny list does. research/UID_SPLIT_FWORKER.md is the fix for that class and applies to every runtime. I would not run a codex worker on a host that holds fleet secrets until either the uid split lands or someone confirms a Codex hook can run `guard.sh`.

## 7. Adapters

"An agent is data, not code" is true for argv, auth and gates. It is false for the event stream. Somebody has to turn `{"type":"thread.started","thread_id":...}` into something the classifier reads.

The proposal is that adapters produce Claude Code shaped frames, and nothing downstream changes. The sdk runtime already works this way, and aider's synthetic result frame is a one-frame version of it. An adapter is a pure function from one vendor line to zero or more frames, in `harness/runtime_adapters.py`, selected by the row's `adapter` name.

| classifier needs | codex `--json` | gemini `stream-json` |
|---|---|---|
| `system/init` with `session_id` | `thread.started.thread_id` | `init` |
| `assistant` with a `tool_use` block | `item.started` of type `command_execution`, `file_change`, MCP call | `tool_use` |
| `user` with a `tool_result` block | `item.completed` for the same item | `tool_result` |
| `assistant` text | `item.completed` of type `agent_message` | `message` |
| `result` success, with `usage` | last `turn.completed`, usage summed over turns | `result` |
| `result` error | `turn.failed` or `error` | `error`, exit 1, 42, 53 |
| `num_turns` | count of `turn.started` | from `result` stats, field name unverified |
| `total_cost_usd` | not provided. Leave null | not provided. Leave null |

Two cautions for whoever builds it. The loop tracker and the hold frames read Claude-specific frames that an adapter cannot invent. `run_aider_child` already passes `loop_tracker=None` for this reason (fworker.py:4185). An adapted row must declare those features off, as `resume_no_prompt: null` does for holds, and not let them silently see nothing. And every adapter needs a recorded fixture: a real JSONL capture from the vendor CLI, committed under `harness/tests/fixtures/`, so the test does not depend on a doc page's sample line.

## 8. Fork

Today a retry either starts cold or resumes the prior session in place with `--resume` (the `do_attempt(..., resume_session=state.session_id)` calls from fworker.py:5014 onward). In-place resume appends to the failed attempt's transcript. If attempt 2 also fails, attempt 3 inherits both.

`fork` gives a retry the prior context in a new session and leaves the original as it was. Paradev's claude row uses `--resume {sessionId} --fork-session`. Whether Claude Code 2.1.296 accepts that flag in `-p` mode is UNVERIFIED here, and `dispatcher/cli_canary.py` is the place to check it.

Proposed use, for a later ticket:

- Retry ladder, attempt N+1 after a classified failure: fork from attempt N.
- Grant resume and park resume: stay in place. They must reach the same session to re-fire the deferred call.
- Limit resume after a usage window: stay in place. Nothing went wrong with the session.

Codex has `codex exec fork <SESSION_ID>`. Opencode in run mode is unknown. Aider has no sessions.

## 9. Build order

Each phase is one ticket. Only phase 1 is needed for the others to start.

**Phase 1. Table for the three existing runtimes. No behaviour change.**
Add `harness/runtimes.yaml` with the claude, sdk and aider rows, `harness/runtimes_spec.py`, and a `lint` subcommand. `RUNTIMES` becomes the table's keys. `build_claude_cmd` and `build_aider_cmd` stay and stay authoritative.
Acceptance: a golden test renders argv from the table and compares it to the two builders' output for a fixture matrix. The matrix must include cases the table could get wrong: a resume, a `resume_no_prompt`, a local-profile model, no effort, no max-turns, two add-dirs, and a prompt that starts with `--` and contains a quote and a newline. That last case is the one that fails if the free-text token rule is broken.
Lint rules: every `auth.pool` exists in models.yaml; every `adapter` names a real function; no argv element in any row matches `dangerously|bypass|skip-permissions|--auto$`; `guard.kind != claude_hooks` implies `lands_pr: harness`, `tools_for_worker: false`, `verify: always` and `ops-apply` in `denied_lanes`; `status: dark` rows are not selectable.

**Phase 2. Replace the branches.**
`dispatch_gate`, the ops-apply refusal, the `startswith("sdk-")` checks and the `aider_runtime` flags read row fields. The builders become thin calls into the table renderer. Acceptance is the existing fworker test suite plus the phase 1 golden test, unchanged.

**Phase 3. Codex canary.**
Needs a host with the Codex CLI and a login. CLAUDE.md lists Codex on Set and Maksoor. Whether it is on Lumen is not verified: `command -v codex` is outside this worker's allowlist. fworkers run on Lumen today, so this phase either installs the CLI on Lumen or runs a fworker on Set, and the second fits standing rule 8 better.
Steps: confirm the UNVERIFIED flags with `codex exec --help`; capture a `--json` run of a trivial edit in a scratch worktree as a fixture; write `codex_jsonl`; run one `mechanical-edit` ticket end to end with `--runtime codex`.
The login is a physical task for Frank, since it is a credential on his personal account. Queue it as one and do not block phases 1 and 2 on it.

**Phase 4. Routing.**
Add the `runtime:` key and the `codex_plan` pool to models.yaml, the resolution rung in section 5.1, and `effort_requested` / `effort_applied` to the attempt record. Add a codex rung behind sonnet on `mechanical-edit` only after phase 3 has a success rate worth routing to.

**Phase 5. Opencode on the local pool.**
Capture the `--format json` event stream, settle the `--auto` question from section 4.3, write `opencode_jsonl`. Worth doing only once a local model passes the re-entry bar at models.yaml:416-419.

Gemini has no phase. It waits on the paid key decision already open under wq#2627.

## 10. Open questions

1. Can a Codex hook run `guard.sh` before each command? If yes, codex could move toward `lands_pr: worker`. If no, it stays at the aider trust level for good.
2. Is concurrent use of one `~/.codex/auth.json` safe? Codex refreshes it in place. Claude Code had a refresh race under the same arrangement, which is why fworker uses a static bearer (fworker.py:2810-2815). Until tested, cap codex at one worker.
3. How does a headless codex or opencode run report a rate limit, and can the adapter turn it into the `rate_limit_event` frame that `handle_limit` expects?
4. What does Frank's ChatGPT plan allow for Codex? Not looked up. fleet-intel/subscriptions/current.md is outside this worker's readable directories.
5. How does `council` invoke codex and gemini today? `/home/lumen/bin/council` is not readable from this worker. Attempt 1 of this ticket died retrying that read. If council already wraps `codex exec`, its argv is prior art for the row in 4.2 and should be compared before phase 3.

## 11. Sources

External, all fetched 2026-12-13:

- Paradev agent table: https://raw.githubusercontent.com/ParadevAI/Paradev/main/packages/shared/src/builtin-terminal-agents.ts
- Codex non-interactive mode: https://learn.chatgpt.com/docs/non-interactive-mode.md
- Codex command reference: https://learn.chatgpt.com/docs/developer-commands.md
- Gemini CLI headless reference: https://geminicli.com/docs/cli/headless/
- opencode CLI commands: https://opencode.ai/docs/cli/commands/

Search queries run through `fleet-search web`: "codex exec --json resume non-interactive documentation", "opencode run --format json --session CLI docs", "gemini cli headless mode --output-format stream-json".

Internal: scratch/research/paradev_ccc_patterns.md section 4; research/GEMINI_ACCESS.md; research/models.yaml; harness/agents.yaml; kb/ISSUE-LOG.md row 1451 for the aider runtime's inactivity kills.

Anything marked UNVERIFIED comes from Paradev's source or from memory and has not been checked against the vendor's own `--help`. Anything marked unknown was searched for and not found.
