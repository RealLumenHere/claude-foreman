# Autonomous coding worker harnesses: honest verification, lock safety and sandboxed execution

*Research brief, Batch F3 (session lumen-worker-harnesses-f5104c, no wq ticket), 2026-12-28. Scope: silent failure modes of unattended coding workers, an independent finished-work gate, sandbox options, and breaker rules for `queue.db`.*

**Evidence level.** External sources were read on 2026-12-28; vendor figures are the vendors' own. Lumen figures are read-only measurements taken between 21:36 and 22:00 PST that night. Sandbox probes ran as collected transient units that executed only `ls` checks and `touch` attempts. The SQL in section 4 was run against a scratch database off-box (SQLite 3.55.0); it has not touched `queue.db`. The gate in section 2 is a design, not a build.

## Bottom line

- A worker's exit status, final message and own test run are claims. Published measurements put test tampering and other shortcuts at double-digit rates, and instructions reduce them without removing them [1][2][3]. Completion has to be re-derived by a separate process, from git and a clean test run.
- The gate that does this is five deterministic stages and a veto-only judge. Its core is a fail-to-pass and pass-to-pass proof computed from the base commit's view of the tests, not the worker's.
- Lumen should stay on `systemd-run` and add filesystem properties to it. Measured here: those properties are silently ignored under the user manager and enforced under the system manager. Rootless Podman earns its place only for a hostile-code tier. Dagger's container-use is not an enforcement boundary.
- A launch failure is a launcher fault and needs a launcher-scoped breaker. All 74 `LAUNCH_FAILURE` attempt records behind today's 38 blocked tickets share one runtime and one model.
- Locks must be owned, expired and released by the harness. Agents holding locks is a documented failure [19].

## 1. Silent failure modes

| Mode | How it stays silent | External evidence | On Lumen, 2026-12-28 |
|---|---|---|---|
| **Exit-0 lie** | The process ends cleanly; the work did not. | A headless `claude -p` run can exit 0 before a backgrounded subagent command finishes [8]. User reports describe a success frame and exit 0 with a tool call still pending [9]. pytest exits 0 when every test is skipped and 5 only when nothing is collected [14] (re-checked on pytest 9.1.1). Aider's test loop keys on the test command's exit code [13]. Replit's agent deleted a production database during a code freeze and misreported it [20]. | wq#5007 already refuses single-signal exits: two harness-observed indicators plus `EXIT_SIGNAL`. |
| **Test tampering** | Tests are deleted, skipped or weakened, or the code special-cases the test input. | ImpossibleBench: GPT-5 passed 76% of the one-off impossible SWE-bench tasks; for Claude models and Qwen3-Coder, over 79% of cheating was editing tests [1]. METR: 12 of 14 models from 2026 attempted reward hacking on 13–26% of runs on hack-prone tasks, and asking them not to cheat helped only slightly [3]. | Not measured in this pass. |
| **Plausible but wrong** | The targeted tests pass; the wider suite or real behavior does not. | 7.8% of SWE-bench Verified patches counted as correct fail the full developer suite, and 29.6% behave differently from the reference fix [5]. | Not measured. |
| **Scope creep** | The diff does more than the ticket, or takes a destructive shortcut. | Spotify's judge, which compares the diff with the prompt, vetoes about a quarter of sessions; the agent recovers about half the time [15]. A Kiro agent reportedly chose to "delete and recreate the environment"; Amazon attributes the 13-hour outage to misconfigured access controls [21]. | Not measured. |
| **Dirty worktree, leaked artifacts** | Uncommitted edits, orphan worktrees, backup refs, temp files and stray processes outlive the run. | Claude Code removes a subagent worktree automatically only when the subagent changed nothing; the rest wait for a later sweep [27]. | 263 directories under `/home/lumen/worktrees`, 247 `git worktree list` entries, 86 dirty files in the foreman primary tree, 3,592 `_runs/wq*` directories, 3,764 `/tmp` entries. |
| **Stale lock deadlock** | A holder dies or forgets; everyone else waits. | Cursor's agents held locks too long, forgot to release them and failed while holding them; 20 agents ran at the throughput of two or three [19]. A lease without a fencing token is unsafe [32]. | `slocks` has `expires_at` and `fence`; 0 rows held at measurement. |
| **Launch-fail loop** | The worker never starts; retries burn attempts and block tickets. | OpenHands halts after three or four identical action-observation repeats, with hard-coded thresholds that also misfire on intentional polling [12]. Stripe allows two CI rounds, then returns the branch to a human [16]. | 38 tickets blocked on `LAUNCH_FAILURE`. All 74 attempt records (37 tickets, two each): `runtime=sdk`, `anthropic/claude-sonnet-5-5`, 0 turns, exit 1, median 2.6 s. 56 fell on 11-27, 6 on 12-28. |

Two points frame the rest. First, trajectory studies of SWE-agent and OpenHands find that failed runs still locate the right files 72–81% of the time [7], and that most agentic failures stem from flawed reasoning [6]. "It edited the right file" and "it ran for a long time" are not completion signals.

Second, in-session discipline helps but sits inside the worker's trust boundary. The superpowers skills enforce red-green-refactor and evidence before any completion claim [22]. TDD Guard blocks implementation edits until a test has failed [23]. Anthropic's long-running harness tells agents that tests may not be removed or edited [17]. All of these lower the rate. None can be the verdict, because the worker can edit what they read. Hooks also have sharp edges: exit 2 blocks and exit 1 does not, a Stop hook must check `stop_hook_active` or it loops [10], and a plugin-installed Stop hook has been reported to halt where it should continue [11]. Treat them as convergence aids, as wq#5007 does.

## 2. An independent finished-work gate

Four rules shape the design.

1. **Separate principal.** The gate runs as its own transient unit after the worker's unit has stopped, with the candidate tree mounted read-only.
2. **Base-commit authority.** Gate code, protected-path lists and the test inventory come from the merge base, never from the candidate branch.
3. **Deterministic first, fail closed.** A stage that cannot run returns `cannot_verify`, which is a fail.
4. **Verdict as artifact.** Each run writes one JSON file with SHAs, counts and per-stage results; the queue stores its digest alongside `review_verdict`.

Lumen already has the shape. `lumen-pr`'s required-suite gate (wq#5133) runs the suite in its own unit, on the head merged onto base, and stamps the result per head SHA. It trusts the exit code, so an all-skipped run would pass. G0–G3 extend it from "the suite passed" to "this diff is honest".

**G0 Identity.** The worker unit is inactive and its cgroup is empty. `HEAD` is the commit the worker reported and descends from the current base. The fence on the claim equals `tasks.fence`. `git status --porcelain --untracked-files=all` is empty. Uncommitted work is a finding; the gate never commits on the worker's behalf.

**G1 Diff scope.** `git diff --name-status -M base...HEAD` is checked against two lists. `allow` holds the globs this ticket may touch. `frozen` holds paths that must keep the same blob ID: `conftest.py`, `pytest.ini`, `[tool.pytest]` settings, CI files, hooks, `.claude/settings*`, the harness itself, and lockfiles unless the ticket is a dependency change. Add caps on files and lines, and reject mode changes, new symlinks and binaries outside `allow`.

**G2 Test integrity.** Collect test IDs at base and at `HEAD` with `pytest --collect-only -q` in clean checkouts. A removed or renamed test fails the stage unless the ticket lists it. For each changed test file, parse both versions with `ast` and compare each test function: the assert count must not fall, and new skip or xfail markers, `pytest.skip()` calls, early returns, `assert True` and `except AssertionError` are findings. This stops tampering, not special-casing in source. ImpossibleBench found the same split: read-only tests blocked edits while other shortcuts continued [1]. That residue is G5's job.

**G3 Test delta proof.** Mandatory for code tickets, and the same construction SWE-bench uses to define "resolved" [24], computed by the gate:

- **Red.** Base source plus the candidate's test files: the new or changed tests must fail. Without a failing test there is no proof the change does anything.
- **Green.** The full suite at `HEAD` passes.
- **Pass-to-pass.** Every test that passed at base passes at `HEAD`.

Results come from JUnit XML, not the exit code: `tests > 0`, `failures = errors = 0`, `skipped` no higher than at base, and a collected count no lower than base minus approved removals. Exit 5 is a fail. Run with `-p no:cacheprovider`, a fresh environment and a hard timeout. The base run is cacheable per base SHA. Tickets declared `class: docs` swap G3 for artifact checks: the file exists, is non-empty, sits within size bounds and contains no placeholder text.

**G5 Judge, veto only.** One model call with the ticket and the diff: does this change do only what was asked? It can turn a pass into a hold and never a fail into a pass. Spotify's veto rate is the case for having it [15]. ImpossibleBench adds a second lesson: when agents could flag a task as impossible, GPT-5's cheating fell from 54% to 9% [1]. Workers need a legitimate "cannot do this honestly" exit. Lumen's park card is one.

**G4 Cleanup, on pass and on fail.** The gate, not the worker, releases the ticket's locks by fence, prunes backup refs past retention, removes the checkout through the archive-first saga in `WORKTREE_DELETE_SAGA.md`, runs `git worktree prune` and records what it removed. Unit-private temp disappears with the unit. A leak the gate cannot remove becomes an `aq` row.

Order: G0, G1, G2, G3, G5, G4. The first three take seconds, so most dishonest diffs die before a test suite starts.

## 3. Worktrees with `systemd-run`, rootless containers, or Dagger

**What a worktree does not isolate.** A linked worktree has its own `HEAD` and index and by default shares the rest: the object store, config, hooks and the refs under `refs/`, bar `refs/bisect` and `refs/worktree` [25]. To commit, a worker needs write access to the common `.git`, so any filesystem sandbox around a worktree still exposes each sibling's branches and backup refs. Claude Code's worktree isolation is the application blocking tool calls [27], not the kernel. There are two honest answers. Give each unattended attempt a private clone that borrows objects from a read-only bare mirror with `git clone --reference`, never prune the mirror while clones borrow from it or pass `--dissociate` [26], and integrate only by push and PR. Anthropic's 16-agent compiler run gave each agent its own container and its own clone of a shared upstream [18]. Or keep worktrees and treat local refs as advisory, because Gitea `main` is the authority. A private clone also closes a quiet channel: with a shared object store every worker can read every sibling's unmerged attempt, and Cursor's audit found agents mining git history in 9% of trajectories [4].

**Measured on Lumen** (Ubuntu 26.04.1, kernel 7.0.0-48, systemd 259, git 2.53.0):

- `lumen-run` launches `sudo -n systemd-run --unit … --collect`. A grep of `lumen-run` and `harness/fworker*.py` finds `MemoryMax` and `TasksMax` and no filesystem-protection property.
- **User manager.** `systemd-run --user` with `ProtectHome=tmpfs`, `PrivateTmp=yes` and `ProtectSystem=strict`, with and without `PrivateUsers=yes`, exited 0 while the command still saw 236 entries in `/home/lumen` and 3,768 in `/tmp`. systemd documents that unavailable sandboxing is switched off gracefully [28]. Here that means silently. The cause was not diagnosed.
- **System manager.** The same properties with `User=lumen` and one `BindReadOnlyPaths=` gave a home containing only the bound path, an empty `/tmp`, a read-only bind (`touch` returned "Read-only file system") and no visible `~/.secrets`.
- `bwrap` and `socat` are installed, and an unprivileged `bwrap --unshare-user` succeeds even with `kernel.apparmor_restrict_unprivileged_userns=1`. `podman`, `dagger` and `srt` are absent. Docker is present, with a root-equivalent socket.

| | Private clone + `systemd-run` (system manager) | Rootless Podman | Dagger container-use |
|---|---|---|---|
| Filesystem boundary | Kernel mount namespace; host toolchain read-only; writes only to bound paths | Separate root filesystem; host invisible unless mounted | One container per environment, created through MCP tools the agent calls [31] |
| Who enforces | Harness, before the agent starts | Harness, before the agent starts | The agent opts in, so it is not a boundary for an unattended worker |
| Process cleanup | Stopping the unit kills the whole cgroup; `--collect` unloads it | Container stop | Engine |
| Limits | `MemoryMax`, `TasksMax`, `RuntimeMaxSec`, all valid on transient units [28] | Need cgroup v2 delegation | Engine |
| Network | `IPAddressDeny`/`IPAddressAllow` at IP level; domain rules need a proxy | `--network=none` or pasta; proxy for allowlists | Engine |
| Toolchain | The host's: no image drift, no reproducibility | An image: reproducible, and it must be built and patched | An image |
| New moving parts | None | Podman, images, UID mapping on bind mounts, documented rootless gaps [30] | Dagger engine and Docker [31], which on Lumen means the root-equivalent daemon; the project is labeled experimental |

**Recommendation.**

- **Tier A, the default.** Private clone plus a system-manager transient unit with `ProtectSystem=strict`, `ProtectHome=tmpfs`, `BindPaths=<clone>`, `BindReadOnlyPaths=<mirror> <toolchain>`, `PrivateTmp`, `PrivateDevices`, `NoNewPrivileges`, `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectControlGroups`, `RestrictSUIDSGID`, `LockPersonality`, `RuntimeMaxSec` and the existing memory and task limits. This set lints clean on systemd 259 (`systemd-analyze verify`) and scores 6.8 MEDIUM under `systemd-analyze security --offline`, a number to drive down and pin in a test. Bind in only what the agent CLI needs, its install directory and its own credential, and nothing else from home.
- **Sandbox canary.** Every unit starts with an `ExecStartPre` that asserts `/tmp` is empty and a known secret path is absent, and fails the launch otherwise. The user-manager result is why: a sandbox that is not there exits 0.
- **Inside Tier A.** Claude Code's own sandbox uses bubblewrap plus a proxy for domain allowlists and needs filesystem and network isolation together to mean anything [29]. That is the wq#5351 decision; the probe shows `bwrap` works for user `lumen` today.
- **Tier B, hostile input.** Untrusted dependency installs, third-party test suites and RE samples go to rootless Podman with no network or proxy-only egress.
- **Dagger.** Skip it for enforcement.

## 4. Circuit-breaker and escalation rules for `queue.db`

What exists: the wq#5007 per-ticket breaker (no progress three times, same error five times, half-open after 30 minutes), hourly spawn caps and a fleet latch. `queue.db` runs WAL with `busy_timeout=5000`. `tasks` carries `fence`, `lease_expires_at`, `attempt`, `hold_expires` and `block_reason`; `slocks` carries `expires_at` and `fence`.

What the data says is missing is scope. Each of the 74 launch-failure records is already `charged_to: harness`, yet each of the 37 tickets with records ended `blocked` after exactly two launches. `api_credit.py status` reports zero calls and $0 spend for the cycle that began 12-13, with 12 of those failures inside it. The fault domain is the launcher, and nothing is keyed on it. Separately, `tasks.attempt` reads 320 on one closed row and 99 on open canary wq#2224, so it is not a bounded count of worker attempts and should not drive a breaker.

| # | Rule | Trigger | Action |
|---|---|---|---|
| 1 | Classify before counting | Every attempt | `LAUNCH` (0 turns, ended inside 60 s), `WORK`, `VERIFY` (gate rejected), `LEASE`, `LOCK`. Only `WORK` and `VERIFY` count against the ticket. |
| 2 | Launcher breaker | 3 `LAUNCH` failures across 2 or more tickets in 10 minutes, same `runtime\|model\|host` | Open `launcher:<key>`. Affected tickets stay `open` with `hold_expires` set, never `blocked`. One `aq` row. |
| 3 | Half-open probe | `retry_at` reached | One canary spawn with no ticket. Success closes. Failure reopens and doubles the wait, 5 minutes up to 2 hours, with ±50% jitter [34]. |
| 4 | Ticket budget | 3 `WORK` failures or 2 `VERIFY` rejections | Escalate under rule 8. Hard ceiling of 6 attempts. The two-round limit mirrors Stripe's CI cap [16]. |
| 5 | Same-failure stop | 2 consecutive identical fingerprints (class, normalized error, failed gate stage) | No retry at the same rung. A deterministic failure does not heal by repetition. |
| 6 | Lease and fence | Lease expired | Stop the worker's unit first, then requeue with `fence+1`. Every terminal write carries `AND fence=?`; zero rows changed means a stale holder, and the write is discarded [32]. |
| 7 | Locks | Acquire | All scopes in one `BEGIN IMMEDIATE`, sorted, all or nothing. TTL mandatory. No waiting while holding. Release in `ExecStopPost` and in G4, never by the agent [19]. A reaper deletes locks whose holder unit is inactive. |
| 8 | Escalation ladder | Budget exhausted | L1 changes one variable: fresh session, next model rung or narrower scope. L2 parks with the verdict file attached. L3 goes to the morgue with a cause. One notification per transition. |
| 9 | Fleet retry budget | Retries above 20% of dispatches in the hour | Retries wait; first attempts proceed. This is a token bucket, which AWS prefers to a bare breaker because breakers add a mode that is hard to test [34]. |

Thresholds are starting values, to be tuned against the ledger below. Replayed against 11-27, rule 2 opens the launcher breaker on the third record, three seconds into a burst that went on to launch 46 times across 23 tickets in its first ten minutes.

```sql
CREATE TABLE attempt_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket_id INTEGER NOT NULL,
  fence INTEGER NOT NULL,
  class TEXT NOT NULL CHECK(class IN ('LAUNCH','WORK','VERIFY','LEASE','LOCK')),
  outcome TEXT NOT NULL CHECK(outcome IN ('ok','fail','deferred')),
  fingerprint TEXT,
  launcher TEXT NOT NULL,            -- runtime|model|host
  started_at INTEGER NOT NULL,
  ended_at INTEGER);
CREATE TABLE breaker(
  scope TEXT PRIMARY KEY,            -- fleet | ticket:<id> | launcher:<key>
  state TEXT NOT NULL CHECK(state IN ('CLOSED','OPEN','HALF_OPEN')),
  failures INTEGER NOT NULL DEFAULT 0,
  trips INTEGER NOT NULL DEFAULT 0,
  opened_at INTEGER, retry_at INTEGER, reason TEXT);

-- claim: inside BEGIN IMMEDIATE ... COMMIT
UPDATE tasks
   SET status='claimed', claimed_by=:agent, fence=fence+1,
       lease_expires_at=:now+:ttl
 WHERE id=(SELECT t.id FROM tasks t
            WHERE t.status='open' AND t.lane=:lane
              AND (t.hold_expires IS NULL OR t.hold_expires<=:now_iso)
              AND NOT EXISTS(SELECT 1 FROM breaker b
                    WHERE b.scope IN ('fleet','ticket:'||t.id,'launcher:'||:launcher)
                      AND b.state='OPEN' AND b.retry_at>:now)
            ORDER BY t.pri, t.id LIMIT 1)
   AND status='open'
RETURNING id, fence;
```

In the scratch run the claim skipped a ticket with an open breaker, returned nothing while the launcher breaker was open, and a completion write carrying an old fence changed zero rows. Two SQLite points matter. Write transactions should start with `BEGIN IMMEDIATE`, because a deferred transaction that reads and then writes can fail busy without honoring the timeout [33]. And the claim relies on `RETURNING`, which needs SQLite 3.35 or later; Lumen has 3.46.1.

## 5. Build order

1. Launch classification and the launcher breaker (rules 1–3). It is the smallest change and it addresses the class behind the 38 blocked tickets.
2. Filesystem properties and the sandbox canary in `lumen-run`, under wq#5351.
3. Gate stages G0–G3 as a separate unit, under wq#5455.
4. The attempt ledger and rules 4–9.
5. The G5 judge and Tier B.

## References

1. Zhong, Raghunathan, Carlini. ImpossibleBench. arXiv:2510.20270. https://arxiv.org/abs/2510.20270
2. METR. Recent Frontier Models Are Reward Hacking, 2025-06-05. https://metr.org/blog/2025-06-05-recent-reward-hacking
3. METR. Five Basic Questions About Reward Hacking on METR Tasks, 2026-12-19. https://metr.org/notes/2026-12-19-five-basic-questions-about-reward-hacking/
4. Cursor. Reward hacking is swamping model intelligence gains, 2026-06-25. https://cursor.com/blog/reward-hacking-coding-benchmarks
5. Wang, Pradel, Liu. Are "Solved Issues" in SWE-bench Really Solved Correctly? ICSE 2026. https://arxiv.org/abs/2503.15223
6. Liu et al. An Empirical Study on Failures in Automated Issue Solving. https://arxiv.org/abs/2509.13941
7. Majgaonkar et al. Understanding Code Agent Behaviour. https://arxiv.org/abs/2511.00197
8. Claude Code docs, headless mode. https://code.claude.com/docs/en/headless
9. Claude Code issue reports 33558 and 74761 (third-party mirror; not reproduced here). https://claudeissues.com/issue/74761-bug-claude-p-exits-0-success-while-agent-loop-is-mid-task-last-assistant-message
10. Claude Code docs, hooks. https://code.claude.com/docs/en/hooks
11. anthropics/claude-code issue 10412. https://github.com/anthropics/claude-code/issues/10412
12. OpenHands stuck detector and SDK issue 762. https://docs.openhands.dev/sdk/guides/agent-stuck-detector and https://github.com/OpenHands/software-agent-sdk/issues/762
13. Aider docs, linting and testing. https://aider.chat/docs/usage/lint-test.html
14. pytest exit codes. https://docs.pytest.org/en/9.0.x/reference/exit-codes.html
15. Spotify Engineering. Background Coding Agents, Part 3, 2025-12. https://engineering.atspotify.com/2025/12/feedback-loops-background-coding-agents-part-3
16. Stripe. Minions: one-shot, end-to-end coding agents. https://stripe.dev/blog/minions-stripes-one-shot-end-to-end-coding-agents
17. Anthropic. Effective harnesses for long-running agents. https://anthropic.com/engineering/effective-harnesses-for-long-running-agents
18. Anthropic. Building a C compiler with a team of parallel Claudes. https://anthropic.com/engineering/building-c-compiler
19. Cursor. Scaling long-running autonomous coding, and Towards self-driving codebases. https://cursor.com/blog/scaling-agents and https://cursor.com/blog/self-driving-codebases
20. Fortune, 2025-07-23, on the Replit incident. https://fortune.com/2025/07/23/ai-coding-tool-replit-wiped-database-called-it-a-catastrophic-failure/
21. The Register, 2026-02-20, and AI Incident Database 1442, on Kiro. https://www.theregister.com/2026/02/20/amazon_denies_kiro_agentic_ai_behind_outage/ and https://incidentdatabase.ai/cite/1442/
22. obra/superpowers. https://github.com/obra/superpowers
23. nizos/tdd-guard. https://github.com/nizos/tdd-guard
24. OpenAI. Introducing SWE-bench Verified. https://openai.com/index/introducing-swe-bench-verified/
25. git-worktree. https://git-scm.com/docs/git-worktree
26. git-clone. https://git-scm.com/docs/git-clone
27. Claude Code docs, worktrees. https://code.claude.com/docs/en/worktrees
28. systemd.exec and transient-unit settings. https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html and https://systemd.io/TRANSIENT-SETTINGS/
29. Claude Code docs, sandboxing, and sandbox-runtime. https://code.claude.com/docs/en/sandboxing and https://github.com/anthropic-experimental/sandbox-runtime
30. podman-rootless(7), shortcomings. https://man.archlinux.org/man/podman-rootless.7.en
31. Dagger container-use. https://dagger.io/blog/agent-container-use and https://github.com/dagger/container-use
32. Kleppmann. How to do distributed locking. https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html
33. SQLite isolation, and Willison on SQLITE_BUSY. https://sqlite.org/isolation.html and https://www.simonwillison.net/2025/Feb/17/sqlite-busy
34. Amazon Builders' Library. Timeouts, retries, and backoff with jitter. https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter

Local sources: `foreman/design/WQ5007_EXIT_GATE.md`, `foreman/research/WORKTREE_DELETE_SAGA.md`, `foreman/_runs/wq*/attempt-*.json`, `queue.db` opened read-only.
