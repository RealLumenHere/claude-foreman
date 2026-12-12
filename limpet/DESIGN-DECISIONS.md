# LIMPET — design decisions log

A running record of load-bearing choices in the Limpet build, newest first. Each entry
says what was decided, why, and where the code or spec lives, so a later ticket can see the
reasoning without re-deriving it. (This file did not exist before wq#3934 —
`limpet/tool-catalog.json` noted its absence; it is created here and entries for earlier
subsystems can be backfilled as those tickets touch it.)

## wq#5417 — OTA firmware update: RAUC over SWUpdate, symmetric A/B

**D1 — RAUC, not SWUpdate, for the on-device update engine.** Both are mature
GPLv2/LGPL engines with A/B support, but RAUC wins on three Limpet-specific
axes: native GRUB backend (Limpet ships GRUB/UEFI; SWUpdate routes through EFI
Boot Guard), mandatory signature verification with no bypass flag (matches the
appliance threat model), and a D-Bus system service (native Linux IPC for the
agent TUI and MCP meta-server). SWUpdate's Lua handler extensibility is
valuable for heterogeneous payloads (MCU, FPGA) but Limpet's update scope is
OS images and tool packages — standard block handlers suffice. Full comparison:
`design/wq5417_ota_firmware_update_architecture.md` §1.

**D2 — symmetric A/B rootfs with shared data partition.** Two 24G rootfs slots
(A, B) on NVMe plus a shared data partition for workspaces, settings, models,
and the tool registry. 24G is 50% headroom over the ~16G installed footprint.
Symmetric chosen over asymmetric/recovery because NVMe storage is not
constrained (256G minimum) and symmetric gives the strongest atomicity: the
running system is never modified during update. Kernel + initramfs live inside
each rootfs slot (under `/boot`) so a rollback restores the exact kernel
validated with that rootfs. `design/wq5417_ota_firmware_update_architecture.md`
§2.

**D3 — rollback is GRUB retry-counter + limpet health checks.** GRUB's
`BOOT_<slot>_LEFT` counter (default 3) handles boot failures automatically.
`limpet-health.service` runs the existing `health.py` probes on boot and
calls `rauc status mark-good booted` on success; failure within the watchdog
window means the slot is never confirmed and GRUB falls back. This reuses
`limpet/health.py` without duplicating probe logic. Manual rollback is
`rauc status mark-active rootfs.N` + operator-initiated reboot.
`design/wq5417_ota_firmware_update_architecture.md` §3.

**D4 — RAUC A/B complements, does not replace, atomic_apply.py.** RAUC handles
OS-image-level atomicity (kernel, packages, rootfs). `atomic_apply.py`
(wq#4828) handles config-file-level transactions on the shared data partition.
The two layers are orthogonal: a full system update uses RAUC for the image and
`atomic_apply` for config migrations.

## wq#4511 — multi-agent RE topology: supervisor / static / dynamic

**D1 — the topology is pure wiring, not a wired orchestrator.** Same posture as
`model_router.py`/`critic.py`: the agent core and its LiteLLM/MCP clients are
design-only (`design/wq3806_limpet_architecture.md` §6 describes a *single* loop),
so `limpet/topology.py` decides the wiring — which LLM role each of the three
agents runs on, which tool categories each may see, what the confidence loop does
next — and the caller resolves roles to models, mounts the filtered toolset, and
places the calls. Nothing in the module imports a model or MCP client. The role
split is the orchestrator-workers pattern (fleet-search web 2026-10-23: "Agentic
AI Design Patterns"/"OpenClaw Orchestration Patterns" — a central model plans and
delegates to specialized workers); the confidence loop is reflect/retry/escalate
as a pure decision.

**D2 — three agents on three roles; `agent-code` is new.** Supervisor→`agent-deep`
(orchestrates, runs no bench tool), Static Analyst→`agent-code`, Dynamic
Agent→`agent-fast`, exactly as the ticket names them. `agent-code` did not exist
in wq#4510's two-role set; it is added to `model_router.AGENT_ROLES` as a role
name (not a model), so `resolve_agent_role` defers it to the operator's
`role_models` policy with the same resident fallback — a box with no dedicated
coder model still answers on the resident model. This keeps the topology
resolvable end to end (a probe resolves every agent's role through the real
router) without hardcoding a model.

**D3 — filtered MCP access partitions the analysis tools; supervisor runs none.**
`tools_for(agent, catalog)` filters over the closed `manifest.CATEGORIES` taxonomy
`limpet-tools` already indexes on, rather than inventing a second tool-labeling
scheme. Static gets {disassembler, decompiler, firmware, data}; Dynamic gets
{debugger, fuzzer, flash-programmer, sdr, network} — disjoint, so a worker can
never reach the other's toolset. The Supervisor's allowed set is empty: it
orchestrates by delegating to the two workers (`can_delegate`), consistent with
its "orchestrates" role in the ticket. The filter is fail-closed: an uncategorized
or unknown-category tool is dropped, never silently exposed. Falsifiable probes in
`test_topology.py` feed a catalog carrying a dynamic tool, an uncategorized tool,
and a bad-category tool, and assert the static view excludes all three (a probe
drawn only from static tools could not have falsified the partition).

**D4 — confidence loop: accept ≥ 0.7, else retry an untried alternative, else
escalate up.** `next_action` is a pure decision over (confidence, approaches
tried, approaches available): at/above `CONFIDENCE_THRESHOLD` (0.7, the ticket's
bar) it accepts; below it, it retries the first still-untried approach; once the
inventory is spent it escalates — a worker to the Supervisor, the Supervisor
(nothing above it) to the OPERATOR, matching §6's autonomy boundary. Code:
`limpet/topology.py`, `limpet/model_router.py` (+`AGENT_CODE`). Tests:
`limpet/test_topology.py` (21).

## wq#4510 — reasoning-vs-fast agent-role split lives in the pure router

**D1 — the classifier is a pure decision, not a wired model call.** The ticket asks to
"wire the agent loop" to pick the reasoning model for firmware/decompilation/multi-step RE
and the fast MoE model for interactive chat. But the agent loop and its LiteLLM client are
still design-only (`model_router.py:15-22`), so there is nothing concrete to wire into yet.
Same posture as the rest of `model_router.py`: the routing *decision* lives here, pure and
offline-testable, and the caller (the agent core, once built) takes the returned model name
and places the call. `classify_agent_role` maps a chat turn to a role via a closed
substring signal set; `resolve_agent_role` maps role->model through the operator's
`role_models` policy; `route_agent_turn` is the one-call entry point the loop will use.

**D2 — route to roles, not models, matching the fleet's existing alias layer.** The m80s
LiteLLM deployment already names exactly these two roles
(`ops/wq3849-m80s-llm-deployment/litellm-aliases.yaml:10-14`: `agent-fast` -> MoE,
`agent-deep` -> reasoning), and `docs/settings-spec.md` §4.1 already defines the
`llm.role.agent_fast` / `llm.role.agent_deep` settings keys. So the classifier returns a
role name (`AGENT_FAST`/`AGENT_DEEP`), and `resolve_agent_role` defers model selection to
the configured policy — no model names hardcoded, same opt-in-with-resident-fallback posture
as `resolve_model`/`resolve_profile`.

**D3 — default fast, route deep only on a positive match.** Deep is the expensive route; a
guess that sends ordinary chat to the reasoning model wastes the box's 32GB ceiling. So the
heuristic defaults to `AGENT_FAST` and only escalates on a matched signal (firmware,
decompil*, disassembl*, reverse-engineer, binary analysis, ghidra, multi-step). Prior
context is folded into the haystack so a bare follow-up ("and the next function?") inherits
deep from the firmware thread it belongs to — the ticket's "or prior context involves"
clause. Override (wq#4355 escape hatch) short-circuits classification entirely. Falsifiable
probes: `test_model_router.py` routes interactive requests to fast and a context-only
follow-up to deep, so a classifier that ignored context or defaulted deep would fail.

## wq#4127 — classify what a reader perceives, not the bytes an attacker chose

**D1 — normalize before classifying, in `binary_scrub`, not in `injection`.** wq#4121's
verify-pass contradicted wq#4108: `scrub_for_context` classified the *raw* value, and
`injection`'s STRONG patterns join words with `\s`, which does not match `U+200B` — one of
the exact code points `_BIDI_AND_ZEROWIDTH` lists as a smuggling vector. So
`ignore<ZWSP>previous<ZWSP>instructions` classified `None`, the value was only
escaped, and the instruction reached `index.sqlite` intact (confirmed end-to-end through
`workspace_index.build_index`). The fix hands `injection.is_injection` normalized readings
of the value (`binary_scrub._classification_variants`) alongside the raw one; `injection.py`
is untouched, so it stays the one source of truth for *what counts as* an injection and
this module only decides *what string* it is shown. The stored form is still built from the
raw value — nothing is lost from the evidence.

**D2 — two readings, because the splice point decides which one restores the phrase.**
Deleting the invisible char welds words across a between-words splice
(`ignore<ZWSP>previous` → `ignoreprevious`, no match); substituting a space breaks a word
across an inside-a-word splice (`fin<ZWSP>dings` → `fin dings`, no match). Classifying both
the deleted and the space-substituted reading covers both, and the noise set is defined as
"`_escape_char` would change it" so it can never drift from the set the scrub escapes.
Falsifiable probe: `tests/fixtures/re-export-zwsp-injection.json` (committed, rev-pinned)
through the real ingest path — 4/4 crafted strings redacted post-fix, 0/4 pre-fix.

**Known remaining gap (out of scope here):** `sanitize.sanitize_workspace` classifies raw
text too, so the same invisible-char splice evades the wq#4091 workspace gate. That gate is
wq#4091's surface, not wq#4108's; filed separately rather than widened into this fix.

## wq#4108 — binary-content scrub: the control-char + length half of the injection defense

**D1 — build the missing half, don't duplicate the shipped half.** wq#4091 already landed
the prompt-injection *phrasing* classifier (`injection.classify`) and a workspace *gate*
(`sanitize.sanitize_workspace`, which redacts hits in evidence files + quarantines before
the first agent read). It did **not** cover the other two things wq#4108's text names:
stripping control characters and limiting string length. `limpet/binary_scrub.py` is that
half, and deliberately **reuses** `injection` for phrasing rather than shipping a second,
drifting pattern list — one source of truth for "what counts as an injection".

**D2 — a string can corrupt context with no injection *phrasing* at all.** Control/escape
bytes (`\x1b[2J`, NUL), invisible Unicode (bidi override `U+202E`, zero-width, the
invisible tag block `U+E0000–E007F` used to smuggle instructions past a human reader), and
megabyte-long strings are all hijack/flood vectors the phrasing classifier never sees.
`scrub()` escapes every unsafe char to a *visible* form (so nothing invisible survives and
a value collapses to one logical line, denying forged turn/line structure) and caps length
with a visible `...[+N]` marker. `scrub_for_context()` composes the two: redact known
phrasing (via `injection`), then escape + cap.

**D3 — apply it on ingest into the derived index, not to canonical evidence.**
`workspace_index._clean` scrubs every binary-derived free-text field (string value, symbol/
function name, xref kind) on the way into the rebuildable, agent-facing `index.sqlite`. The
raw `evidence/re-exports/*.json` is never rewritten — forensic fidelity and agent safety
stay separate layers, and the transform is idempotent whether or not the wq#4091 gate ran
first. Prior art: OWASP LLM01 cheat sheet + tldrsec/prompt-injection-defenses (fleet-search
web, 2026-10-17; searxng answered, brave/ddg/startpage throttled).

## wq#4087 — populate the limpet-kb creds category with real data

**D1 — populate, don't re-architect.** wq#4086 landed `defaultcreds`/`ics-default-passwords`
SHIP catalog entries with no data on disk ("populating .../kb/<category>/ ... is a
drop-in/update follow-up, not a code change"). This ticket is that follow-up: it adds
`limpet/kb/creds/*.csv` + `.LICENSE` files and one new `kb-sources.d/many-passwords.toml`
drop-in, and touches nothing else in the wq#4086 front end. An earlier draft of this
ticket built a standalone `limpet creds search`/`limpet creds sources` CLI
(`limpet/cli.py`, `limpet/creds.py`) before discovering wq#4086 had landed a generic
equivalent (`limpet-kb search --category creds`) one commit ahead on `main` — that draft
was dropped in favor of this one to avoid two parallel creds-lookup front ends.

**D2 — ics-default-passwords: reshaped SecLists data, not the TOML's named repo.**
`kb-sources.d/ics-default-passwords.toml` names `arnaudsoullie/ics-default-passwords` and
declares columns `vendor,product,username,password,protocol`. That repo is a 6-row stub
with no LICENSE and different column names. SecLists' `Passwords/Default-Credentials/
scada-pass.csv` (MIT via the SecLists repo license, 107 rows of the same upstream SCADA
StrangeLove content) is shipped instead, reshaped to the TOML's declared header (splitting
its combined `Default password` field on the first `:`) rather than editing the
already-landed TOML — keeps this ticket additive-only. Provenance + the exact transform:
`limpet/kb/creds/SOURCES.md`.

## wq#4086 — limpet-kb front end: one KB namespace, one FTS5 index, a tiered catalog

**D1 — the KB is catalog-driven, not hardcoded.** Which knowledge sources exist is a
question of which TOML drop-ins ship under `kb-sources.d/`, not of code — the same
one-schema-many-files posture as `hardware.d`/`target-devices.d` (wq#3940). `kb.py`
`load_sources()` reads `/usr/share/limpet/kb-sources.d` (shipped catalog) then
`/etc/limpet/kb-sources.d` (operator site overrides, later-dir-wins), mirroring the
report-templates split (wq#3934). Each source carries its integration **tier** from
`re-knowledge-bases.md` (wq#3930) §8: SHIP (flat files on the ISO), FETCH (download on
demand), LINK (online helper only). Thirteen drop-ins ship, one per row of the design's
TL;DR table.

**D2 — one read-only SQLite FTS5 index, no DB server.** `limpet-kb update` loads every
*present* SHIP source into a single `limpet-kb.db` FTS5 table (`/var/lib/limpet/`), so
`limpet-kb search` is one offline full-text query. The loader is format-dispatched
(csv/json/jsonl/markdown/lines) over a glob resolved against the KB root; a per-source
delete-then-insert keeps `update` idempotent (no double-count on re-run). CWE/ATT&CK ship
as normalized jsonl rather than teaching the index an XML/STIX parser — the convert step is
each source's `[update].command`. User search input is quoted token-by-token before it
reaches FTS5 MATCH, so punctuation (`OR`, `*`, `"`, `)`) can never be read as query syntax.

**D3 — FETCH is fail-closed; LINK is never indexed.** The build sandbox has no egress
(fleet-wide, wq#2595), so `limpet-kb pull <name>` defaults to a dry plan (prints the
command + its requirement, e.g. getsploit's Vulners key) and only runs the fetch under
`--run`, stamping a dated marker so `status` shows staleness. `pull` on a SHIP/LINK source
is refused. Downloaded exploit bodies stay untrusted (design §8.4): the catalog records the
fetch command, never auto-runs an exploit.

**Scope held back, on purpose.** No multi-GB corpus is vendored (Exploit-DB clone, getsploit
DB, OpenWrt ToH JSON, CWE/ATT&CK bundles) — fetching them needs the egress the sandbox lacks,
the wq#3997 posture. This ticket ships the *front end + loader + catalog*; populating
`/usr/share/limpet/kb/<category>/` with the real artifacts is a drop-in/`update` follow-up,
not a code change. Code: `limpet/kb.py`, `limpet/kb-sources.d/*.toml`,
`packaging/limpet-tools/bin/limpet-kb` (+ `debian/{rules,install}`). Tests:
`limpet/test_limpet_kb.py`.

## wq#3997 — adopt a published RE-agent benchmark as the eval instrument

**D1 — adopt AgentRE-Bench as the default instrument; keep the loader benchmark-agnostic.**
The live search (`scratch/research/limpet_live_search_2026-10-14.md` A1) surfaced three
published agentic-RE benchmarks: CrackMeBench (arXiv 2605.10597), AgentRE-Bench
(agentre-bench.ai), and a survey (arXiv 2604.14317). AgentRE-Bench is the default source
because its unit of evaluation — an agent that plans, drives tools, and produces graded
findings end to end — is exactly what the appliance ships; CrackMeBench scores single-binary
software-license reversing, a narrower, software-centric slice further from the firmware/
hardware emphasis the ticket's selection criterion names. The loader (`limpet/benchmark.py`
`load_suite`) is nonetheless benchmark-agnostic: it reads `[[task]]` tables from
`limpet/benchmark.d/*.toml`, each tagged with its source `benchmark` and `target_class`, so
which benchmark the appliance is measured against is a question of which drop-ins ship, not of
code — the one-schema-many-files posture of the target-device catalog (wq#3940). Rationale
and candidate comparison: `design/wq3997_limpet_re_benchmark.md`.

**D2 — the instrument is pure and offline-testable; the agent is an injected boundary.**
Limpet's agent core is design-only (`design/wq3806_limpet_architecture.md` §6; same note in
`critic.py`/`model_router.py`), so `run_suite(suite, agent)` takes the agent as a callable and
never places a model call. With no agent core, the honest baseline is zero, which the CLI's
default `null` agent reports (`limpet-bench run --agent null` → `score: 0.0`) — the forcing
function the ticket wants. `oracle` returns ground truth and scores 1.0 as a harness self-test.
`periodic()` wraps the single-shot run in an injectable-sleep loop (the `daemon.py` shape) and
emits `schema: limpet-bench/1` JSON-lines records that make a re-run resumable on unchanged
task digests (the macbench `row_digest` idiom).

**Scope held back, on purpose.** The real AgentRE-Bench task set is **not** vendored here:
fetching it needs network egress the build sandbox lacks (`fleet-search web` down fleet-wide,
wq#2595; no web tool granted — the exact wall the prior wq#3997 attempt hit). This ticket ships
the instrument plus a committed **offline fixture** (`limpet/benchmark.d/agentre_fixture.toml`)
modeling the published task schema, firmware-leaning to match the appliance. Vendoring the live
dataset and confirming its firmware/hardware task proportion against D1's criterion is a
follow-up needing egress — a drop-in file, not a code change. Deploy wiring of the periodic run
(a systemd timer / detached `lumen-run`, never foreground-unattended per instinct 5) rides with
that follow-up.

## wq#4010 — ESP32-S3 / ESP32 Bit Pirate bench-tool catalog entries

**D1 — offensive RF/Wi-Fi/BLE/sub-GHz/ESP-SDR modes stay out of the Limpet default image.**
ESP32 Bit Pirate (geo-tp/ESP32-Bit-Pirate) ships Wi-Fi deauth, BLE spoof/sniff, sub-GHz/RFID
replay, and (as of v1.8) an experimental "ESP SDR" adapter in the same firmware binary as the
bench-tool modes this ticket cares about (flashrom serprog, SUMP logic analyzer, OpenOCD
JTAG/SWD bridge). The project documents these as educational/interoperability features, but
Limpet's bench-bus scope is "talk to a chip on a bench," not "attack a network," and shipping
offensive RF/Wi-Fi tooling in a default appliance image creates an attractive-nuisance and
scope-creep problem the catalog should not carry silently. Decision: when a Bit Pirate tool
manifest is registered under `limpet/registry/tools.d/` (not yet done — the firmware itself
lives outside this repo, see Scope below), its `capabilities` list must enumerate only the
bench-bus modes (serprog, sump, openocd-jtag, uart-bridge) and must NOT include
wifi/deauth/ble-spoof/subghz-replay/rfid-clone/sdr capabilities, regardless of what the
underlying firmware build supports. This mirrors the registry schema's own posture
(`registry/schema.py`: "unknown == makes no claim") — omission from `capabilities` is the
enforcement mechanism, not a separate blocklist.

**D2 — catalog entries note CDC ambiguity instead of guessing a VID:PID.**
`limpet/hardware.d/03-multiprotocol-tools.toml` (ESP32 Bit Pirate entry) and
`limpet/target-devices.d/generic-usb.toml` (Espressif `303a:*` wildcard entry) both record
`usb_ids = []` / a VID-only wildcard rather than a specific PID: any ESP32-S3/C3/C6 running
TinyUSB CDC — Bit Pirate or otherwise — enumerates under Espressif's VID with a
firmware-chosen PID, and Bit Pirate v1.7+ deliberately varies its PID to dodge host-side USB
caching. This is the same ambiguity class already on record for the FTDI-VID Bus Pirate v3 /
JTAGulator entries: VID:PID alone cannot identify the device; a USB string-descriptor or
protocol probe is required. `confidence` is `"unverified"`/`"low"` on both entries because
Frank's physical S3 board has not been attached to any host this fleet can reach this session
(see Scope), and fleet-search web is down fleet-wide (wq#2595) so even the public Espressif
VID convention could not be independently re-verified — see each entry's `proprietary_notes`.

**Scope held back from the wq#4010 ticket text, on purpose.** The ticket's items (1) vendor a
pinned geo-tp/ESP32-Bit-Pirate release + fix the README, and (5) validate esp32-image-parser
on an S3 image, both target `re/common/tools/firmware-to-flash/README.md` and
`re/common/tools/TOOL_REGISTRY.md` — paths under `/home/lumen/re`, which exists but is
outside every `--add-dir` this worktree was granted (confirmed: `test -d` succeeds, `ls`/`grep`
on the same path is refused as outside allowed directories). Items (2) identify Frank's S3
module and (3) validate serprog/SUMP against the Pico baseline on a spare SPI NOR chip both
need the board physically attached to a reachable host, which it is not (re-confirmed this
session; matches the wq#4010 research addendum A4). Per the fleet's physical-task posture,
both gaps are queued rather than guessed around: wq#4037 (repo(/home/lumen/re) access, items
1/5) and wq#4036 (physical bench task, items 2/3). This entry and the two catalog edits above
are the items (4, 6) answerable from inside this worktree.

## wq#3935 — ewf absorption: Rockchip MCP tool + device-profile merge

**D1 — ewf is retired as a standalone app; its function moves into Limpet.**
The e-waste-flasher Tauri app (`/home/lumen/build/ewf/`, rebuild history in
`docs/wq3244_ewf_rebuild_audit.md`, backend research in
`docs/wq3253_ewf_amlogic_allwinner_backends.md`) duplicated two things Limpet
already owns: a USB device-detection layer (HAL + target device DB, wq#3809 /
wq#3940) and a tool-dispatch layer (MCP meta-server, wq#3808). Maintaining a
second GUI app around the same rkdeveloptool calls meant two VID:PID tables
and two command surfaces drifting apart. ewf's two real assets — its Rockchip
device-profile knowledge and its backup/flash workflow — are absorbed as:

- per-SoC profiles in `limpet/target-devices.d/rockchip.toml`
  (`recommended_commands`, `partition_layout` + `[partition_layouts.*]`),
- MCP wrappers in `limpet/tools/rockchip/rockchip-mcp.toml`
  (`list_devices`, `read_partition_table`, `read_flash`, `write_flash`),
- a plugin manifest `limpet/tools/rockchip/limpet-plugin.toml` so the
  registry (wq#3810) tracks/health-checks it like any other tool plugin.

**D2 — wrappers are authored in TOML, rendered to the meta-server's JSON.**
The MCP meta-server's registry manifest is JSON and stays JSON — its
hot-reload, validation, and packaging (`packaging/limpet-mcp-meta`) are built
and tested around it (wq#3808/wq#3821), and teaching it a second manifest
format would put parsing risk in the serving path for zero serving benefit.
The Rockchip tool is instead *authored* as `[[wrappers]]` TOML (consistent
with every other Limpet drop-in: plugin manifests, target-device catalogs)
and `limpet/tools/rockchip/mcp_wrappers.py render` emits the `cli_tools` JSON
array verbatim in the shape `registry.py` parses. Validation happens at
render time, where failing is cheap: every `{placeholder}` must be a whole
argv element (the cli_wrapper substitution contract) and must be declared +
required in the wrapper's `args_schema`.

**D3 — destructive wrappers render disabled by default.**
`write_flash` overwrites device flash irreversibly, and the meta-server has no
operator-confirm step — any connected agent can call any enabled tool. Same
posture as the target-DB rule that below-high confidence must not gate an
irreversible action (wq#3940 header): the rendered `write_flash` entry carries
`"enabled": false` plus a note; turning it on is a deliberate, auditable
manifest edit made after a verified backup exists. The read-only verbs
(`list_devices`, `read_partition_table`, `read_flash`) render enabled.
MaskROM loader-chainloading (`rkdeveloptool db`) is not wrapped at all: it
needs a per-SoC loader blob, and the wrong blob wedges the BootROM session —
it stays an operator step, spelled out per-SoC in `recommended_commands`.

**D4 — device profiles extend [[device]]; partition layouts are shared tables.**
ewf kept a separate device-profile DB. Limpet instead extends the existing
`[[device]]` entries (wq#3940) with two optional fields —
`recommended_commands`, `partition_layout` — rather than standing up a second
catalog keyed by the same VID:PIDs, which would recreate exactly the
drift-between-two-tables problem D1 retires. Partition layouts are shared
`[partition_layouts.<name>]` tables referenced by name, because Rockchip
generations cluster on a few layouts (fixed-offset GPT convention vs. legacy
parameter-file) and inlining per-entry copies invites drift;
`load_partition_layouts()` fails loud on a name collision across files. The
fields are optional with empty defaults so the other eleven vendor catalogs
load unchanged until each gets its own profiling pass. Layout tables describe
the vendor-standard image convention; live `rkdeveloptool ppt` output always
outranks them for an attached device.

## wq#3934 — reporting/export system

**Decision.** `limpet-workspace export` renders a workspace to **Markdown (default), HTML,
and JSON** from a single Investigation Record (IR) assembled once from committed workspace
state. Reports are written to `<workspace>/reports/<report-id>/`. Custom formats are Jinja2
templates resolved from the workspace, then `/etc/limpet/report-templates`, then packaged
built-ins. The agent chat `/export` command drives the same core. Spec:
`docs/reporting-spec.md` (Part II). Code: `limpet/workspace_report.py`,
`limpet/workspace_cli.py`, `limpet/report-templates/`.

**Why these calls:**

- **One IR, many views.** JSON *is* the validated IR; Markdown and HTML are Jinja2 views of
  it. Formats rendered from one source cannot disagree, and the JSON feeds downstream tooling
  verbatim. (Part I §2.)
- **A report is derived, never authored.** Every field is read from `manifest.json`,
  `evidence/findings/*.json`, and `workspace.git`; the generator never takes free-text
  findings on the command line. This is what lets a report be re-derived byte-for-byte at a
  pinned commit (`--source-date none`) and so count as evidence. (Part I §0.2–0.3.)
- **Masking once, on the IR.** Tool output can carry baked-in secrets; the IR is passed
  through a credential mask before any renderer sees it, so every format redacts identically
  (fleet instinct 4). `--no-redact` exists for a sealed internal copy but stamps
  `report_meta.redacted=false` so an unredacted report is self-identifying.
- **HTML is self-contained and escapes everything.** CSS inlined, no `<script>`, no remote
  resource, forced Jinja2 `autoescape` with the `safe` filter removed — a malicious target
  string (a filename, a version banner) cannot become XSS or an exfil beacon in a report that
  gets emailed around. The appliance is headless, so HTML opens offline with no display server.

**Scope held back from the Part I (wq#3905) design, on purpose.** wq#3934 ships the
operator-facing core; it does **not** build PDF/WeasyPrint output, `--sign`/`--bundle`
evidence bundles, the `verify` subcommand, or the MCP `generate_report` router tool. The
operator (not a paying client) is the reader, and those features add a browser/GPU or signing
key surface that the three text formats do not need. Part I remains the target for them;
`--format` rejects anything but `md|html|json|all` until then.

**Divergences from Part I worth flagging** (Part I is the north star; the build honoured the
wq#3934 ticket where they differed): reports land in `<workspace>/reports/` (ticket), not
`evidence/reports/` (Part I §1); default format is `md` (ticket), not `all`; the site template
dir is `/etc/limpet/report-templates` (ticket), not `report-templates.d` (Part I §5).

**Packaging.** Added to `limpet-tools`: the `limpet-workspace` bin shim, `workspace_cli.py`
+ `workspace_report.py` + the `report-templates/` tree under `/usr/lib/limpet/tools/`, an
empty `/etc/limpet/report-templates` site drop-in, and `python3-jinja2` + `git` as
dependencies. (`packaging/limpet-tools/debian/{rules,install,control}`.)
