# Unified agent memory for Lumen: consolidation blueprint

*Research and design brief, Batch F2, session `lumen-unified-memory-72db94`, 2026-12-28 PST. No wq ticket was supplied, so this landed as ad hoc research.*

**Evidence level.** Papers, vendor pages and docs were read on 2026-12-28. None of the external systems was run. Vendor benchmark figures are self-reported unless marked otherwise. Every Lumen number was measured read-only on Lumen in this session (`minerva.db` opened read-only, one `--core` boot capture). Nothing on the fleet was changed.

## Bottom line

- Lumen should not adopt a memory framework or a graph database. The parts the 2025-2026 literature converges on already exist in `minerva.db`: bi-temporal facts, a verbatim episode log with hybrid recall, typed edges and an append-only audit table. What is left is provenance, budget enforcement and tamper evidence.
- Boot injection is the largest measurable defect. `claude_context.sh --core` emitted about 170,700 characters tonight (roughly 42,700 tokens), up from 89,865 bytes in the 2026-10-22 audit. Nothing caps the total. Section 4.4 proposes a 12,000-token hard cap with per-tier budgets and a lint.
- Conflict rules cannot work until provenance is filled in. Of 1,555 open facts, 1,135 (73%) have no usable `source_kind`, and only 21 are marked `frank_stated`.
- `memory_audit` is append-only by trigger but not hash-chained, so an edit by anything with file access would go unnoticed. A SHA-256 chain plus an external anchor closes that gap.
- Validation should extend the existing golden-v4 recall benchmark. LoCoMo and LongMemEval have documented scoring problems and should not be gates.

## 1. Where Lumen stands (measured 2026-12-28)

| Store (in `minerva.db`, WAL) | Rows | What it already does |
|---|---|---|
| `state_facts` | 2,475 (1,555 open) | Bi-temporal. One open row per (subject, predicate) by unique index. Open rows: config 977, identity 372, narrative 154, status 52 |
| `archival_notes` | 6,160 (6,142 live, 6,131 embedded) | Verbatim episodes, 768-d float32 vectors, `content_sha256`, `supersedes`, `revoked_at`. Provenance columns immutable by trigger |
| `memory_edges` | 46,511 | Typed links between notes, subjects, tickets, files, tags |
| `memory_audit` | 25,324 | UPDATE and DELETE blocked by trigger. Last 7 days: 46 writes, 14 rejects, 10 supersedes, 3 reconfirms |
| `recall_fts` | FTS5 | Lexical index (kind, content, ref, ts) |
| `fleet_decisions` | 87 | Decisions with supersession links |
| `memory_quarantine` | 7 | Held writes |

Recall (`lumen_recall2.search_v3`) fuses dense cosine, OR-mode lexical overlap, graph anchoring and an entity-specificity term at weights 0.59 / 0.34 / 0.05 / 0.02. Recency was tuned to 0.00 because freshness cost recall. A cross-encoder reranker was measured, lost, and left off. The dense leg is a per-row cosine scan in Python. `sqlite_vec` is not installed (SQLite 3.46.1). A `pgvector/pgvector:pg16` container (`lumen-pgvector`) runs on 127.0.0.1:5433; the tool registry lists three live tables in its `fleet_memory` database (`memory_events`, `memory_sources`, `recipes`), which were not inspected here. Timers: 65 system plus 5 user units.

Open-fact provenance: NULL 796, `unattributed` 339, `agent_written` 324, `observed` 75, `frank_stated` 21. Boot-time coverage reports 61 fresh, 25 due, 6 stale, 1,463 unverifiable, 0 contradicted.

In the usual vocabulary: semantic memory is `state_facts` plus `fleet_decisions`, episodic memory is `archival_notes`, and procedural memory is `instincts.yaml`, `fleet_tools.yaml` and `recipes`.

## 2. Comparative evaluation

### 2.1 Temporal knowledge graphs (Zep/Graphiti, Mem0g, HippoRAG 2)

Graphiti stores four timestamps per edge: a valid-time interval and a transaction-time interval. An LLM compares each new edge with related ones, and on a contradiction it closes the older edge at the new edge's start time, so newer information wins [1]. Retrieval combines cosine similarity, BM25 and breadth-first graph search, with reciprocal rank fusion among the rerankers [1]. On LongMemEval the paper reports 63.8% (gpt-4o-mini) and 71.2% (gpt-4o) against full-context baselines of 55.4% and 60.2%, using about 1.6K context tokens instead of 115K [1]. The same tables show regressions: single-session-assistant questions got worse on both models, and knowledge-update got worse on gpt-4o-mini [1]. It runs on Neo4j and uses an LLM on every write [1].

An independent comparison of mem0 and Graphiti on LoCoMo found mem0 significantly more efficient, with no statistically significant accuracy difference [2]. Mem0's own paper found its graph variant ahead on temporal questions and behind on single-hop and multi-hop [3]. HippoRAG 2 (LLM-extracted triples plus Personalized PageRank) reports average passage recall@5 of 78.2 against 73.4 for a strong embedding model, and its authors note that earlier graph methods fall below plain dense retrieval on basic factual questions [4].

**Take:** the bi-temporal model is the valuable part, and Lumen has it in SQL. The graph database and write-time LLM extraction are the expensive parts, and the evidence for them is mixed.

### 2.2 Hybrid vector plus lexical retrieval

The Postgres pattern is now standard: one table, a vector index and a BM25 index, two top-20 candidate lists fused by reciprocal rank fusion with k = 60 [5][6]. Rank fusion needs no score normalization because it uses only positions [5][7]. Built-in `ts_rank` is not BM25: it scores each document without corpus statistics [5]. `pg_textsearch` 1.0 adds BM25 inside Postgres but has no native phrase queries yet [6]. SQLite does the same with FTS5 and `sqlite-vec` in one query [7]. `sqlite-vec` is brute force in stable releases; its ANN indexes are alpha pre-releases [8].

A controlled study held the retrieval pipeline fixed and changed only what was stored. Verbatim chunks beat LLM-extracted artifacts 67.4 to 45.4 on LongMemEval-S and 43.9 to 28.0 on LoCoMo, with no LLM calls at write time. Storing both cost no significant accuracy [9].

**Take:** this is the retrieval engine. Keep episodes verbatim and treat structure as an index over them.

### 2.3 Tiered stores (Letta/MemGPT, A-MEM)

Letta splits memory into in-context blocks, each with a label and a character limit, plus out-of-context recall and archival stores [10]. Letta's own test put raw conversation files behind grep and semantic search and scored 74.0% on LoCoMo with gpt-4o-mini, above the 68.5% Mem0 had reported for its graph variant. Its conclusion: how well the agent uses its tools matters more than the retrieval mechanism [11]. Its 2026 FrontierMemory benchmark argues recall is largely solved and learning from experience is not. It has 15 tasks, so one result moves a score by about 6.7 points [12].

A-MEM builds Zettelkasten-style notes with LLM-generated links and lets new memories rewrite the context of old ones [13]. The linking matches `memory_edges`. Rewriting in place conflicts with immutable provenance and should not be adopted.

**Take:** tiers are the right organizing model, and the size-limited core block is the precedent for a boot budget.

### 2.4 Extraction pipelines and the benchmark problem

Mem0's 2025 design asked an LLM to choose ADD, UPDATE, DELETE or NOOP for each new fact against its ten nearest neighbours [3]. Its 2026 design dropped that: extraction is add-only with no overwrite or delete, and retrieval fuses semantic, keyword and entity signals [14]. A provenance-focused 2026 system made the same move to non-destructive updates and lists conflict arbitration and forgetting as open problems [15].

Published scores are weak evidence. Mem0 reports 92.5 on LoCoMo and 94.4 on LongMemEval for itself [14], Zep's paper reports 71.2 on LongMemEval [1], and the two vendors dispute each other's LoCoMo runs [16]. An audit by another memory vendor found 99 answer-key errors in LoCoMo's 1,540 questions (6.4%) and a judge that accepted 62.81% of deliberately wrong answers. It also notes that LongMemEval-S histories (about 115K tokens) now fit in a context window [17].

### 2.5 Summary

| | Temporal graph | Hybrid vector + BM25 | Tiered stores |
|---|---|---|---|
| Write-time LLM cost | High, per episode | None (embedding only) | Agent-managed |
| Temporal correctness | Explicit validity intervals | None by itself | Depends on each tier's store |
| Evidence trail | Derived edges, source kept | Verbatim text | Blocks rewritten in place |
| Typical failure | Extraction loss, LLM picks wrong winner | Stale text outranks current fact | Block drift, unbounded growth |
| Ops footprint | Graph DB | One DB | One DB |
| Use for Lumen | Bi-temporal model, in SQL | Retrieval engine | Organizing model, budgets |

## 3. Conflict resolution, decay and provenance

### 3.1 Provenance tiers

| Tier | `source_kind` | Meaning | Required pointer |
|---|---|---|---|
| T0 | `frank_stated` | Frank said it in a session or decision | chat or episode id |
| T1 | `observed` | Probe or command output on the wire | proof ref from `verify_recipe` |
| T2 | `agent_written` | An agent asserted it with evidence | episode, file or PR |
| T3 | `inferred` | Derived by a model from other memory | `derived_from` |
| T4 | `unattributed` | No source (today's NULLs) | none |

1. The write channel assigns the tier. memoryd derives it from the holder's identity and route, never from the payload. A payload claiming higher trust is quarantined, which the existing trust-escalation detector already does.
2. Effective reliability is `min(tier cap, content confidence)`. One 2026 study found content-only trust scored an authoritative-sounding false claim at 0.96, while a provenance cap held attack success at 0% from 1 to 50 poison writes when the attacker's channel sat in a low tier [18].
3. Derived rows inherit the lowest tier of their inputs. The same study shows that laundering a claim through a trusted tool restores 100% attack success unless taint is tracked [18].
4. A T2 or T4 fact is promoted to T1 when its `verify_recipe` passes. Strict caps have a measured cost: true corrections arriving on a low-tier channel fell from 100% to 54% accuracy [18].

Query-only memory injection reached a 98.2% average injection success rate in the MINJA paper [19], so the write gate matters more than anything downstream.

### 3.2 Conflict rules

For a new value on an existing open (subject, predicate), in order:

1. **Status facts follow observation.** For `fact_class = status`, the newest T1 observation wins. A statement by Frank about status is an observation at the time he made it.
2. **Intent facts follow Frank.** For config and identity facts, and all decisions, a higher tier beats a lower one regardless of recency. Explicit user facts always outrank inferred and agent-written ones.
3. **Equal tier: recency precedence.** The later `valid_from` wins (event time, not `ingested_at`). The old row is closed with `valid_to = new.valid_from` and `closed_by` set. Nothing is deleted.
4. **Lower tier contradicts higher tier: hold.** Do not supersede. Write the proposal to `memory_quarantine`, set `contradicted_at` on the open row and open an `aq` row. A probe that contradicts a Frank-stated config value is drift between intent and reality: an incident, not a memory update.
5. **T3 and T4 never supersede anything above them** and never enter the boot core tier.
6. **Decisions and standing orders** are superseded only by a T0 row with an explicit `supersedes` link.
7. **Episodes are immutable.** A correction is a new episode with `supersedes`. Retrieval excludes superseded and revoked rows by default.

### 3.3 Decay and compaction

Decay applies to confidence in facts, not to ranking of episodes. Lumen's own tuning set the recency weight to zero, and Mem0's 2026 design also deletes nothing and uses only a soft boost [14].

- `effective_conf = confidence × 0.5^(days since last_confirmed_at / half_life_days)`. Both columns exist.
- Default half-lives: status 7 days, config 90 days, identity and narrative none.
- Below 0.5 a fact is due for reconfirmation. Below 0.25 it is stale: it leaves the boot core tier and renders with a marker on query. Decay never deletes.
- Ship decay for status first. With 1,463 of 1,555 open facts unverifiable, enabling it for config would mark most of the store stale within a quarter. Add verify recipes to the 793 core-tier facts first.

Compaction is limited to four operations: deduplication by `content_sha256`; digest notes (`kind = digest`, T3, `derived_from` edges) as an index over episodes; closing operational predicates when a subject is retired; and moving old closed fact rows out of the hot index while keeping them in the database. Summaries never replace episodes [9].

### 3.4 Tamper-evident episode log

Triggers stop UPDATE and DELETE through SQL, but anyone who can drop a trigger or edit the file can rewrite history silently.

- Add `prev_hash` and `row_hash` to `memory_audit`, with `row_hash = SHA-256(prev_hash ‖ canonical JSON of the row)`, computed by the memoryd kernel in the same transaction as the write. A current IETF draft for agent audit trails specifies this construction, with optional signatures and external timestamp anchoring [20].
- Existing rows cannot be backfilled because UPDATE is blocked. Start the chain with a genesis row whose `prev_hash` is the digest of an export of rows 1 to N.
- Hourly, record (seq, row_hash) in `memory_anchor` and copy it somewhere lanes cannot write. `lumen-backup-critical.timer` can carry it, so no new timer is needed.
- `handoff verify` walks the chain from the last anchor and fails loudly on a break.
- Merkle trees with signed tree heads, as in Certificate Transparency, add inclusion proofs [21]. A single-operator log does not need them.

The chain detects edits. It does not stop a valid writer from writing something false; tiers and the write gate cover that.

## 4. Schema, retrieval pipeline and token caps

### 4.1 Store decision

`minerva.db` stays the system of record for facts and episodes, with one write path through memoryd. The vector set is 6,131 × 768 float32, about 18.8 MB, so exact brute-force search is correct and no ANN index is justified. Replace the per-row Python cosine loop with one matrix product before considering anything else. Move to Postgres only if multi-writer contention or scale (on the order of 100K notes, or a failed latency gate) forces it. Never keep two live copies of one memory type: the October audit found a frozen Postgres mirror re-teaching stale facts at every boot. The three live `fleet_memory` tables need the same one-owner check.

### 4.2 Minimal schema changes (SQLite)

```sql
-- provenance tier, derived from the channel-assigned source_kind
ALTER TABLE state_facts ADD COLUMN trust_tier INTEGER GENERATED ALWAYS AS (
  CASE source_kind WHEN 'frank_stated' THEN 0 WHEN 'observed' THEN 1
       WHEN 'agent_written' THEN 2 WHEN 'inferred' THEN 3 ELSE 4 END) VIRTUAL;

-- after backfill and writer fixes: no new row without a source
CREATE TRIGGER trg_sf_source_kind BEFORE INSERT ON state_facts
WHEN NEW.source_kind IS NULL OR NEW.source_kind NOT IN
  ('frank_stated','observed','agent_written','inferred','unattributed')
BEGIN SELECT RAISE(ABORT, 'source_kind required'); END;

-- tamper evidence
ALTER TABLE memory_audit ADD COLUMN prev_hash TEXT;
ALTER TABLE memory_audit ADD COLUMN row_hash  TEXT;
CREATE TABLE memory_anchor (
  seq INTEGER PRIMARY KEY, row_hash TEXT NOT NULL,
  anchored_at TEXT NOT NULL, external_ref TEXT NOT NULL);

-- boot budgets
CREATE TABLE boot_budget (
  tier TEXT PRIMARY KEY, cap_tokens INTEGER NOT NULL,
  overflow TEXT NOT NULL CHECK (overflow IN ('fail','pointer')));
```

If Postgres is ever needed, the episode table maps directly, and facts map the same way:

```sql
CREATE TABLE episodes (
  id text PRIMARY KEY, kind text, content text NOT NULL,
  content_sha256 text NOT NULL, source_kind text NOT NULL,
  created_at timestamptz NOT NULL, supersedes text, revoked_at timestamptz,
  embedding vector(768),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED);
CREATE INDEX ON episodes USING hnsw (embedding vector_cosine_ops);
CREATE INDEX ON episodes USING gin (tsv);
CREATE INDEX ON episodes USING gin (content gin_trgm_ops);  -- IPs, hostnames, ids
```

### 4.3 Retrieval pipeline

1. Normalize the query and extract anchors (subjects, ticket ids, file paths).
2. Run three candidate legs, top 50 each: dense cosine, FTS5 lexical, edge expansion from the anchors.
3. Filter to live rows (`revoked_at IS NULL AND superseded_by IS NULL`) and to the caller's lane.
4. Fuse. The current weighted fusion was tuned on golden-v4 with cross-validation and stays the default. Add reciprocal rank fusion (k = 60) as a benchmark arm and adopt it only if it wins under the existing adopt rule.
5. No reranker unless a new measurement reverses the earlier loss.
6. Fact join: for each subject in the top hits, attach its current open facts. Episodes say what happened and facts say what is true now, so a stale episode is always shown beside the current value.
7. Pack to the caller's token budget: drop duplicates by `content_sha256`, fill greedily by score, return ids for whatever did not fit.

No step calls an LLM.

### 4.4 Hard token caps for `claude_context.sh --core`

| Section | Tonight (est. tokens) | Cap | Over cap |
|---|---|---|---|
| VERIFY live probes | 610 | 700 | fail |
| Session, claim, in-flight work | 180 | 300 | fail |
| Standing orders and tier-0 instincts | 3,260 (all instincts) | 2,000 | fail |
| Live fleet state, core tier | 14,820 (with the next row) | 2,500 | pointer |
| Query-selected facts and RAG | | 1,400 | pointer |
| HANDOFF.md | 3,400 | 1,500 | pointer |
| SESSION-BRIEFING | 6,060 | 1,500 | pointer |
| FLEET_TOOLS_BOOT | 12,350 | 1,500 | pointer |
| Lessons, last session, projects | 1,980 | 600 | pointer |
| **Total** | **about 42,700** | **12,000** | lint fails |

1. Every emitter takes `--max-tokens N`, ranks its own items, emits whole items until the cap, then one line: `+N more: <command>`. Byte truncation is banned. A comment in `claude_context.sh` records that an earlier `head -c 4096` delivered 22 of 57 instinct rules.
2. Safety tiers fail loudly when over cap, which forces pruning at the source. Informational tiers degrade to pointers.
3. `boot-budget-lint` runs in the boot path, prints per-tier tokens, exits non-zero over cap and opens an `aq` row.
4. The tool registry (29% of tonight's boot) becomes an index: name, one line, invocation.
5. Fix the skill and FLEET_TOOLS text that still says the boot is about 2K tokens.

The cap has outside support. Zep improved accuracy while cutting context from 115K to 1.6K tokens [1], Mem0 reports about 6.9K tokens per retrieval [14], Letta bounds every in-context block [10], and an 18-model study found reliability falls as input grows even on simple tasks [22].

## 5. Offline evaluation

Build on `eval/recall_bench.py`: exact known-item matching on a frozen, sha256-pinned golden set, no LLM judge, traps scored as misses. The LoCoMo audit is the reason to stay judge-free [17]. The `lumen_recall2.py` header records the adopted arm (2026-08-14) at R@1 0.778, MRR 0.837, trap@1 0.188 and p50 175 ms. Re-baseline before using those.

| Metric | Definition | Proposed gate |
|---|---|---|
| Precision@5, Recall@1, MRR | Retrieval classes only, frozen golden set | No class regresses; headline at or above baseline |
| trap@1 | Knowledge-update and contradiction cases where the superseded note ranks first | ≤ 0.10 |
| Stale-fact leakage, boot | Share of rendered fact lines whose row is closed, stale by decay, or on a retired subject | 0 |
| Stale-fact leakage, recall | Planted old/new pairs: queries with the old value in the top 5 and no newer value above it | ≤ 2% |
| Contradiction rate, store | Open rows with `contradicted_at` set, over open rows, plus `lumen_state.py check` | None unresolved after 7 days; check exits 0 |
| Contradiction rate, render | Conflicting values for one (subject, predicate), or conflicting rules, anywhere in boot output | 0 |
| Abstention pass rate | No-answer queries with no trap in the top 5 | At or above baseline |
| p95 recall latency | End to end including query embedding, at least 200 queries, warm and cold separately | ≤ 400 ms warm, reset from the first baseline |
| Boot tokens | Total and per tier | ≤ 12,000; no tier over cap |
| Provenance coverage | Open facts with a source other than `unattributed` | ≥ 95% in the core tier; 100% of new writes |
| Audit chain | Chain verifies from the last anchor; anchor age | Pass; ≤ 2 hours |
| Write-time LLM calls | Per episode and per fact | 0 |

Protocol: at least 20 queries per class and 200 in total, because small sets swing by several points per item [12]. Run before and after every consolidation step. Weight changes go through the existing adopt rule and cross-validation. Consolidation is validated when every gate holds on two consecutive nightly runs.

## 6. Order of work

1. Baseline: run the benchmark on the frozen set and record per-tier boot tokens.
2. Provenance: backfill `source_kind`, fix the writers that leave it NULL, then add the trigger.
3. Boot budget: renderer contract and lint, report-only then enforcing.
4. Audit chain and anchor.
5. Conflict rules in the memoryd kernel.
6. Decay for status facts, and verify recipes for the core tier.
7. Only then revisit Postgres, and only if a gate requires it.

Do not build: a graph database, an LLM extraction pipeline, in-place memory rewriting, or a second live copy of any store.

## 7. Decisions for Frank

1. Accept a 12,000-token boot cap that fails loudly when the safety tier is over budget?
2. When a live probe contradicts a Frank-stated config or identity value: hold and page (proposed), or supersede?
3. Where should the hourly anchor go: a separate Gitea repo, or a restic tag?

## Sources

1. Rasmussen et al., "Zep: A Temporal Knowledge Graph Architecture for Agent Memory". https://arxiv.org/abs/2501.13956
2. Wolff and Bennati, "Cost and accuracy of long-term graph memory in distributed LLM-based multi-agent systems". https://arxiv.org/abs/2601.07978
3. Chhikara et al., "Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory". https://arxiv.org/abs/2504.19413
4. Gutiérrez et al., "From RAG to Memory" (HippoRAG 2), ICML 2025. https://arxiv.org/abs/2502.14802
5. ParadeDB, "Hybrid Search in PostgreSQL: The Missing Manual". https://paradedb.com/blog/hybrid-search-in-postgresql-the-missing-manual
6. Tiger Data, "Yes, You Can Do Hybrid Search in Postgres", 2026-04-20. https://www.tigerdata.com/blog/hybrid-search-postgres-you-probably-should
7. Simon Willison on Alex Garcia's sqlite-vec hybrid search. https://simonwillison.net/2024/Oct/4/hybrid-full-text-search-and-vector-search-with-sqlite/
8. sqlite-vec releases. https://github.com/asg017/sqlite-vec/releases
9. Tao An, "Fidelity Before Structure: Verbatim Chunks Beat Lossy Artifact Extraction". https://arxiv.org/abs/2601.00821
10. Letta, "Agent Memory". https://www.letta.com/blog/agent-memory
11. Letta, "Benchmarking AI Agent Memory: Is a Filesystem All You Need?", 2025-08-12. https://www.letta.com/blog/benchmarking-ai-agent-memory
12. The New Stack on Letta's FrontierMemory, 2026-10-22. https://thenewstack.io/letta-frontiermemory-agent-harness-benchmark/
13. Xu et al., "A-Mem: Agentic Memory for LLM Agents", NeurIPS 2025. https://arxiv.org/abs/2502.12110
14. Mem0 research page, 2026 algorithm (self-reported). https://mem0.ai/research-3
15. Zhu and Wu, "Agent Zero Memory: Provenance-Aware Long-Term Memory for LLM Agents" (self-reported). https://arxiv.org/abs/2608.29606
16. Zep, "Lies, Damn Lies, & Statistics: Is Mem0 Really SOTA in Agent Memory?". https://blog.getzep.com/lies-damn-lies-statistics-is-mem0-really-sota-in-agent-memory/
17. Penfield Labs, LoCoMo audit (the authors build a memory product). https://dev.to/penfieldlabs/we-audited-locomo-64-of-the-answer-key-is-wrong-and-the-judge-accepts-up-to-63-of-intentionally-33lg
18. Singh, "When Does Belief-Based Agent Memory Help?" (synthetic benchmarks). https://arxiv.org/abs/2606.22030
19. Dong et al., "Memory Injection Attacks on LLM Agents via Query-Only Interaction" (MINJA). https://arxiv.org/abs/2503.03704
20. Sharif, "Agent Audit Trail", IETF Internet-Draft, work in progress. https://datatracker.ietf.org/doc/draft-sharif-agent-audit-trail/
21. "NovaFabric: Tamper-Evident, Replayable Evidence for Autonomous AI Agent Runs". https://arxiv.org/abs/2609.12582
22. Hong, Troynikov and Huber, "Context Rot", Chroma, 2025. https://research.trychroma.com/context-rot
