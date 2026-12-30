# Heterogeneous fleet compute placement and Postgres/FastMCP hub

*Architecture and capacity plan, Batch S7, 2026-12-29. Linux and systemd only. Nothing here is deployed.*

**Evidence labels.** **[M]** measured on the fleet, read-only, 2026-12-28 unless dated. **[T]** run for this plan in throwaway Postgres 18.7 containers with synthetic data at our real corpus size. **[n]** external source, listed at the end. **[E]** my estimate.

## Bottom line

1. **Patch the live database first.** `lumen-pgvector` runs PostgreSQL 16.14 and pgvector 0.8.2 [M]. Version 0.8.3 fixed possible HNSW index corruption during vacuum [1], and the November Postgres release fixed 52 CVEs [2].
2. **There is no off-site backup today.** The "offsite" repository is Thoth, on the same LAN. Thoth went down on 28 December and the 29 December copy failed [M].
3. **Do not build the Xeon Gold 6326 for tokens alone.** On CPU it should roughly match one BC-250 on a 14B model and only tie the Macs on energy per token [E]. Build it when it will host GPUs or models too large for a BC-250.
4. **The hub needs no new hardware.** The whole chat corpus fits in about 1 GB of Postgres [T].
5. **Of the machines in the brief, only the M80s has P- and E-cores, and fleet state records it as dead.** It is analysed as asked, but no workload depends on it. The same pattern fits two hybrids the fleet does own: Set and Farida.

## Corrections to the brief

| Brief assumes | Actual |
|---|---|
| M70s Gen 3 (i5-12500) is hybrid | Six P-cores, no E-cores [3]. Maksoor has the same CPU and reports an empty E-core list [M] |
| M80s Gen 3 is on the roadmap | Closed as DEAD on 2026-10-27. It takes DDR5 [4], the RAM on hand is DDR4, and there is no funding |
| M70s Gen 3 is ready to deploy | The units had chemical exposure and were written down to CPU, RAM and SSD donors in August. One is still ticketed as the sentinel node (wq#941, no OS) |
| Seven Mac Pros form a cluster | Five are on the tailnet; none was reachable at 23:48 PST [M] |
| pgBackRest is a settled choice | Archived in April, revived in May with new sponsors [5]. Usable again, with a second tool beside it |
| PostgreSQL 17 or 18 | 19.0 shipped on 19 November [2]. Use 18.7 and let 19 age |
| Encrypted backups can go to GitHub | GitHub blocks files over 100 MiB [6], and git history cannot be pruned on a schedule. Object storage only |
| The export service starts from zero | A `publish_flags` table is live in the `litellm` database with 3 rows [M]. Extend it |

## 1. Compute matrix and placement

### 1.1 Matrix

| Machine | Status | Cores / threads | Vector ISA | Memory, peak GB/s | ECC | Idle W | $/yr at idle | 14B Q4 tok/s | 35B-A3B tok/s |
|---|---|---|---|---|---|---|---|---|---|
| **Xeon Gold 6326** | Not bought | 16 / 32 | AVX-512, 2 FMA, VNNI [7] | 8× DDR4-3200, 204.8 | Yes | 75–100 [E] | 257–343 | 17 [E] | 28–37 [E] |
| **Ryzen 9 9900X, 65 W Eco** | Not bought | 12 / 24 | AVX-512, VNNI | 2× DDR5-5600, 89.6 | Not documented on that board | 66 average [E] | 226 | 7.6 [E] | 16 [E] |
| **M80s Gen 3, i7-12700** | Dead | 8P+4E / 20 | AVX2, AVX-VNNI | 2× DDR5-4400, 70.4 | No | 10–20 [E] | 34–68 | 6.0 [E] | 13 [E] |
| **M70s Gen 3, i5-12500** | Salvage | 6P / 12 | AVX2, AVX-VNNI [M] | 2× DDR4-3200, 51.2 | No | 10–20 [E] | 34–68 | 4.4 [E] | 9 [E] |
| **Edge Gateway 5200, i9-9900T** | POSTs, no OS | 8 / 16 | AVX2 | 2× DDR4-2666, 42.7 | No | 24 (Dell, i7 unit) | 82 | ≤3.6 [E] | ≤8 [E] |
| **Mac Pro 6,1, E5-2697 v2** | Unreachable | 12 / 24 | AVX only | 4× DDR3-1866, 59.7 | Yes | 77–82 [M, July] | 274 | **5.1** [M] | **10.9** [M] |
| *T5810 (Lumen today)* | Live | 22 / 44 | AVX2 | 4× DDR4-2400, 76.8 | Yes | 108 average | 370 | 6.6 [E] | **13.4** [M] |

**Costs** use the 9900X blueprint's blended $0.391/kWh, so one watt all year is $3.42.

**Token estimates** scale from our own runs. A Mac's 5.1 tok/s on a 9.3 GB model uses 79% of its theoretical bandwidth. Scaling by bandwidth holds up: Lumen beats Isis by 1.23× on the same MoE, with 1.29× the bandwidth. The 6326 has only 16 cores to spend 204.8 GB/s, so its MoE figure is a range. I found no trustworthy llama.cpp result for this chip.

**What AVX-512 changes** is prompt processing, which is compute-bound on the Macs. Generation stays bandwidth-bound. Software may matter as much as silicon: one new engine claims 17–20 tok/s for a ternary 27B model on eight Ice Lake vCPUs, against about 3 for the llama.cpp fork it builds on [8]. That is the authors' own figure. Test it before buying hardware.

### 1.2 Does the 6326 clear the bar?

The fleet's placement rule is marginal joules per token plus idle floor. The bar is Isis at 4.98 J/token (35B-A3B, August).

- Ice Lake-SP idles near 27 W per socket [9] and is rated 185 W. Add DRAM and the load adder is about 175 W, or **4.7 to 6.3 J/token** [E]. That ties the bar.
- `nun1` already runs a 14B at 19.1 tok/s [M], before the decode-stall fix in the BC-250 brief.
- Its real advantages are 64 PCIe 4.0 lanes, ECC, and 128 to 256 GB of fast memory.

**Build it when either is true:** a 3090 is bought to go in it, or a named workload needs a model above 16 GB for more than 20 hours a week [E]. Then use **eight identical RDIMMs**. Any empty channel gives away an eighth of the bandwidth you are paying for.

The cheaper power win is the Macs. Seven left idling cost about $1,900 a year. Power them on per batch, then off.

### 1.3 Workload placement

| Workload | Best home | Why | Until then |
|---|---|---|---|
| Queue, foreman, LiteLLM, tunnels, timers | 9900X | Always on, bursty, few threads | T5810 |
| Postgres primary | Same host as LiteLLM | Loopback latency; 210 MB of RAM in use | T5810 |
| Postgres standby, later small stateful apps | Edge Gateway | Silent, 64 GB, separate failure domain | Backups only |
| Online query embedding | Postgres host | One short vector per query | T5810 |
| Bulk re-embedding | 9900X overnight | AVX-512 VNNI, no deadline | T5810 overnight |
| Reranker | Edge Gateway, capped slice | Small model, tolerates 30 W | Stays off |
| Judge, router, chat up to 14B; MoE up to 16 GB | BC-250 | 19 tok/s now, with a known fix pending | Live |
| MoE above 16 GB, long offline research | 6326 | Bandwidth and capacity together | T5810 offline rung |
| GPU host | 6326 | PCIe lanes | None |
| Overnight batch | Mac Pros, on demand | Already owned; 80 W idle rules out always-on | Powered off |
| Builds, ISOs, worktrees | Lumen's host, by standing policy | Fast scratch NVMe | T5810 |
| Agent and container runners | Weight-only `batch.slice` on Lumen's host | Idle threads exist today | T5810 |
| Independent watchdog | One M70s, if it survives a 7-day burn-in | Must not share Lumen's fate | Existing probes |
| Vault HA, Gitea, metrics, RE bench | Unchanged (N100s, Anubis, Bes, Maksoor) | Small and already isolated | No change |

## 2. Alder Lake pinning

### 2.1 What the kernel already does

With SMT on, `intel_pstate` ranks CPUs by peak performance. The scheduler fills faster cores first and uses SMT siblings only when every physical core is busy [10]. So pin two things only: background work that should never wake a P-core, and bandwidth-bound inference that stalls on its slowest thread. Leave the rest to `CPUWeight`.

- **`AllowedCPUs=`** is a cgroup limit. It covers every child, including containers. Use it on slices.
- **`CPUAffinity=`** is a starting mask that a process can change. Use it inside a service to pick threads.

### 2.2 i7-12700 layout

CPUs 0–15 are P-core threads in sibling pairs and 16–19 are E-cores [E]. **Confirm before writing any unit:** `cat /sys/devices/cpu_core/cpus /sys/devices/cpu_atom/cpus`.

```ini
# /etc/systemd/system/batch.slice
[Slice]
AllowedCPUs=16-19
CPUWeight=20
IOWeight=20
MemoryHigh=24G

# /etc/systemd/system/inference.slice
[Slice]
AllowedCPUs=0-15
CPUWeight=300

# /etc/systemd/system/llama-server.service.d/10-cpu.conf   (run with --threads 8)
[Service]
Slice=inference.slice
CPUAffinity=0 2 4 6 8 10 12 14
```

| Work | Placement |
|---|---|
| Pollers, log shippers, indexers | `batch.slice`, at most four busy workers |
| Online embeddings | No pin, `CPUWeight=300` |
| Bulk embeddings | `inference.slice`, eight threads, overnight |
| Docker runners | `--cgroup-parent=batch.slice` (Lumen's Docker uses the systemd cgroup driver [M]) |
| Podman runners | Quadlet with `Slice=batch.slice`. Rootless also needs a `user@.service` drop-in, `Delegate=cpu cpuset io memory pids`: today only cpu, memory and pids are delegated [M] |
| Compiles | No pin; lower the weight |

Pinning inference is not a sure win. One i7-12700H owner found P-cores alone faster [11]. A 2026 guide measured 20–30% better MoE decode with pinning, then a loss on engines that give E-cores helper work [12]. Run `llama-bench` both ways.

### 2.3 Power

- Keep the governor on `powersave` and set `energy_performance_preference` to `balance_power` on P-cores and `power` on E-cores. Under `performance` the driver forces EPP to 0 and rejects anything else [10].
- Expect little idle saving. Maksoor runs `performance` and its package still drew 7.0 W at near-idle [M, 20 s].
- The same i7-12700 in an OptiPlex 7000 Micro idled at 5.5–6.5 W and spiked past 180 W at the wall [13]. Cap turbo (PL2) at about 90 W [E] for shared circuits.
- Energy-aware scheduling needs SMT off plus `schedutil` in passive mode [10]. On a background-only node that is worth one test. It costs eight threads.

**M70s and Maksoor:** all cores are equal. Use `CPUWeight` and `CPUQuota`, never core lists. **Set and Farida:** same units, different CPU numbers. Read them from the two `cpus` files first.

## 3. PostgreSQL and pgvector

### 3.1 The cluster we have [M]

| Finding | Consequence |
|---|---|
| 16.14 (current 16.16), pgvector 0.8.2 (current 0.8.x is 0.8.7) | Known CVEs; HNSW corruption risk on vacuum |
| `shared_buffers` 128 MB, `maintenance_work_mem` 64 MB | Image defaults, never tuned |
| Checksums off, WAL archiving off | Silent corruption possible; up to an hour of loss |
| `idx_research_docs_embedding`: 330 MB for 12,781 rows | 6.6× its fresh size. Reproduced [T]: six re-embeds took 50 MB to 253 MB, `VACUUM` freed nothing, `REINDEX` restored 50 MB |
| Hourly gzip dump, 372 MiB | Gzip defeats restic deduplication, so it is most of the 399 MiB each run adds per repository |
| `LiteLLM_SpendLogs`: 1.8 GB, 629,000 rows since July | Most of that dump. Set a retention period |

### 3.2 Target

One native cluster, `18/hub`, from the PGDG repository. It carries PostgreSQL 18.7, pgvector 0.8.7, pgBackRest 2.60.2 and PgBouncer 1.26.2 for Ubuntu 26.04 [M]. Ubuntu's own pgvector is 0.8.1. Native packages keep pgBackRest beside the data directory, which a container complicates. Version 18 turns checksums on by default [T].

Hold pgvector at 0.8.7 for now. Version 1.0.0 is three weeks old and turns iterative scans on by default [1]. Set `hnsw.iterative_scan` explicitly now, so that upgrade does not change how HNSW queries behave.

Start with the chat hub, then move `research`, `fleet_memory` and `litellm` in by dump and restore. Leave application-owned clusters (n8n, Postiz, Umami, Temporal) alone.

```ini
# /etc/postgresql/18/hub/conf.d/10-hub.conf
shared_buffers = 2GB
effective_cache_size = 8GB
work_mem = 16MB
maintenance_work_mem = 1GB
autovacuum_work_mem = 256MB
io_method = worker
random_page_cost = 1.1
effective_io_concurrency = 64
max_worker_processes = 12
max_parallel_maintenance_workers = 4
wal_compression = zstd
checkpoint_timeout = 15min
max_wal_size = 4GB
archive_mode = on
archive_timeout = 300
archive_command = 'pgbackrest --stanza=hub archive-push %p'
max_slot_wal_keep_size = 10GB
max_connections = 60
statement_timeout = 60s
idle_in_transaction_session_timeout = 60s
```

| Setting | Shared Lumen host | Edge Gateway, 64 GB |
|---|---|---|
| `shared_buffers` | 2 GB | 16 GB |
| `effective_cache_size` | 8 GB | 44 GB |
| `maintenance_work_mem` | 1 GB | 4 GB |

A standby must match or exceed the primary's `max_connections` and `max_worker_processes`, or it will not start. `max_slot_wal_keep_size` stops a dead standby from filling Lumen's 84%-full root.

### 3.3 HNSW rules

Measured on 45,772 vectors of 768 dimensions, two vCPUs [T]:

| | `vector` | `halfvec` |
|---|---|---|
| Index size | 179 MB | **89 MB** |
| Bytes per row | 4,096 | 2,048 |

- Building the `halfvec` index took 72 s with 8 MB of `maintenance_work_mem`, 20 s with 64 MB and 12 s with 1 GB.
- An exact scan took 110 ms at the median; HNSW took 1 ms. So a broken index is never an outage: drop it and scan.
- Use `halfvec`, `m = 16`, `ef_construction = 64`, `hnsw.ef_search = 100`. Change them only against a recall test on real queries. Synthetic vectors cannot settle recall.
- **Weekly check:** when index bytes per row exceed twice the figure above, run `REINDEX INDEX CONCURRENTLY`, then `VACUUM`. Skip unchanged rows on re-embed and the bloat never starts.

### 3.4 PgBouncer

The live cluster has five connections of 100, so pooling is not urgent. Add it when importer, publisher and MCP workers arrive.

```ini
[databases]
hub = host=127.0.0.1 port=5440 dbname=hub pool_size=10
[pgbouncer]
auth_type = scram-sha-256
auth_file = /etc/pgbouncer/userlist.txt
pool_mode = transaction
max_prepared_statements = 200
max_client_conn = 300
```

With this configuration, 120 clients ran 2,400 prepared queries over 10 backends with no errors [T]. Session-level `SET` does not survive transaction pooling; use `ALTER ROLE … SET`. Connect LiteLLM directly, because its migrations expect a session.

### 3.5 Backup

| Layer | Tool | Target | Loss window |
|---|---|---|---|
| Physical + WAL | pgBackRest repo1, AES-256 | `/mnt/lumen-backup` | 5 minutes |
| Physical + WAL, off-site | pgBackRest repo2, separate key | Cloudflare R2 | 5 minutes |
| Logical | `pg_dump -Fc --compress=0` into restic | Existing repositories | 1 day |
| Schema, configuration | Git | Gitea, GitHub | Per commit |

```ini
# /etc/pgbackrest/pgbackrest.conf   (keys and cipher passes: conf.d/secrets.conf, 0640 root:postgres)
[global]
repo1-path=/mnt/lumen-backup/pgbackrest
repo1-cipher-type=aes-256-cbc
repo1-retention-full=2
repo1-bundle=y
repo1-block=y
repo2-type=s3
repo2-path=/hub
repo2-s3-bucket=lumen-pg
repo2-s3-endpoint=ACCOUNT_ID.r2.cloudflarestorage.com
repo2-s3-region=auto
repo2-s3-uri-style=path
repo2-cipher-type=aes-256-cbc
repo2-retention-full=4
repo2-bundle=y
repo2-block=y
compress-type=zst
archive-async=y
start-fast=y
[hub]
pg1-path=/var/lib/postgresql/18/hub
pg1-port=5440
```

- **Schedule:** systemd timers, full on Sunday, differential daily, both repositories.
- **Tested [T]:** encrypted backup to two local repositories, a mass delete, then point-in-time restore from the second. All 35,631 messages came back. R2 itself is untested.
- **Drill:** a monthly timer restores repo2 to `/scratch`, starts it on a spare port, compares row counts and alerts on failure.
- **Cost:** R2 is $0.015 per GB-month with 10 GB free [14]. At 50 GB that is $0.60 a month.
- **Immutability:** R2 bucket locks block deletion and overwriting [15]. pgBackRest rewrites its `.info` files, so lock only the WAL and backup-set prefixes, for less time than retention.
- **Escrow:** both cipher passes go in the existing disaster packet.

## 4. Chat-export hub

### 4.1 What the corpus looks like

The November export holds 1,513 conversations and 35,631 messages [M]. Only 7% of its content is conversation text (41 million characters); 88% is tool calls and results. **516 conversations (34%) contain secret-shaped strings.** That drives the design:

- Text goes in Postgres. Tool output stays on disk, addressed by SHA-256, and is not searchable.
- Titles and bodies are masked before `INSERT`. An earlier exporter masked bodies and missed titles (wq#3343).
- Postgres is the only source of truth. GitHub and Tiny Whale are one-way projections.

### 4.2 Schema

This DDL loads on 18.7 with pgvector 0.8.7 and 1.0.0 [T].

```sql
CREATE EXTENSION vector; CREATE EXTENSION pg_trgm;
CREATE SCHEMA hub;
SET search_path = hub, public;

CREATE TABLE import_run (
  id uuid PRIMARY KEY DEFAULT uuidv7(),
  source text NOT NULL CHECK (source IN ('claude_export','ccc','chatgpt')),
  sha256 bytea NOT NULL UNIQUE,  -- repeat import = no-op
  path text NOT NULL);

CREATE TABLE conversation (
  id uuid PRIMARY KEY,  -- claude.ai uuid
  import_id uuid NOT NULL REFERENCES import_run,
  title text NOT NULL DEFAULT '',  -- masked
  created_at timestamptz NOT NULL, updated_at timestamptz NOT NULL,
  content_sha256 bytea NOT NULL,
  revision int NOT NULL DEFAULT 1,
  scan_state text NOT NULL DEFAULT 'pending'
    CHECK (scan_state IN ('pending','clean','masked','blocked')),
  scanned_revision int);

CREATE TABLE message (
  id uuid PRIMARY KEY,
  conversation_id uuid NOT NULL REFERENCES conversation ON DELETE CASCADE,
  parent_id uuid, ordinal int NOT NULL,
  sender text NOT NULL CHECK (sender IN ('human','assistant')),
  created_at timestamptz NOT NULL,
  body text NOT NULL,  -- masked before INSERT
  tool_blobs jsonb NOT NULL DEFAULT '[]',  -- sha256 pointers to disk
  UNIQUE (conversation_id, ordinal));

CREATE TABLE chunk (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  message_id uuid NOT NULL REFERENCES message ON DELETE CASCADE,
  ordinal int NOT NULL, content text NOT NULL,
  embed_model text NOT NULL, embedding halfvec(768),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
  UNIQUE (message_id, ordinal, embed_model));

CREATE TABLE secret_finding (  -- never the value
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  message_id uuid NOT NULL REFERENCES message ON DELETE CASCADE,
  rule text NOT NULL, fingerprint char(12) NOT NULL,
  resolution text NOT NULL DEFAULT 'open'
    CHECK (resolution IN ('open','masked','false_positive')));

CREATE TABLE publication (
  conversation_id uuid REFERENCES conversation,
  destination text CHECK (destination IN ('github','tinywhale')),
  state text NOT NULL DEFAULT 'off'
    CHECK (state IN ('off','queued','review','live','revoking')),
  approved_revision int, approved_by text, live_revision int,
  external_ref text,
  PRIMARY KEY (conversation_id, destination),
  CHECK (state <> 'live' OR (approved_by IS NOT NULL
    AND approved_revision IS NOT NULL
    AND live_revision IS NOT DISTINCT FROM approved_revision)));

CREATE TABLE outbox (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  conversation_id uuid NOT NULL, destination text NOT NULL, revision int NOT NULL,
  action text NOT NULL CHECK (action IN ('preview','publish','revoke')),
  attempts int NOT NULL DEFAULT 0, next_try timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz, done_at timestamptz, last_error text,
  UNIQUE (conversation_id, destination, revision, action),
  FOREIGN KEY (conversation_id, destination) REFERENCES publication);

CREATE INDEX ON chunk USING gin (tsv);
CREATE INDEX ON chunk USING gin (content gin_trgm_ops);  -- IPs, hostnames
CREATE INDEX ON outbox (next_try) WHERE done_at IS NULL;

-- fail closed: only a scanned revision can advance
CREATE FUNCTION publication_gate() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE c hub.conversation;
BEGIN
  IF NEW.state IN ('off','revoking') THEN RETURN NEW; END IF;
  SELECT * INTO STRICT c FROM hub.conversation WHERE id = NEW.conversation_id FOR SHARE;
  IF c.scan_state NOT IN ('clean','masked') OR c.scanned_revision IS DISTINCT FROM c.revision THEN
    RAISE EXCEPTION '% r% has no clean scan', c.id, c.revision;
  END IF;
  IF NEW.state = 'live' AND NEW.approved_revision IS DISTINCT FROM c.revision THEN
    RAISE EXCEPTION 'approval is stale for %', c.id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER gate BEFORE INSERT OR UPDATE ON publication
  FOR EACH ROW EXECUTE FUNCTION publication_gate();
```

The gate was tested with bad inputs [T]. It refused an unscanned conversation, going live without approval, an approval for revision 1 after the text moved to revision 2, a repeated archive and a duplicate job.

### 4.3 Sync

1. **Ingest.** The CCC exporter or an account export lands in a spool directory. `chat-hub-import.path` starts the importer, which records the archive hash and upserts by claude.ai UUID. Changed content bumps `revision`.
2. **Scan.** Run the existing `mask-secrets` rules plus known fingerprints. Any unresolved finding sets `blocked`.
3. **Embed.** Chunk at 2,000 characters with 10% overlap (about 46,000 chunks) using local `nomic-embed-text`. No cloud calls.
4. **Request.** CCC's toggle writes `queued` and nothing else.
5. **Preview.** A worker claims jobs with `FOR UPDATE SKIP LOCKED` and a five-minute lease. Forty parallel workers claimed 400 jobs with no duplicates [T].
6. **Approve and publish.** Frank approves one revision. The worker re-checks the scan, pushes and stores the commit SHA or deployment id.

| Destination | Form | Gate |
|---|---|---|
| GitHub, private repository | One Markdown file per conversation; id, revision and hash in front matter | Scan, then approval |
| Tiny Whale | Astro content file, Cloudflare Pages preview | Scan, approval of the preview, manual deploy |

**Treat every push as permanent.** `revoking` removes the page or file, but git history and caches keep copies. If a secret escapes, rotate it.

**Migration.** Copy the three `publish_flags` rows, then replace CCC's login. The October design connects a desktop app as the `lumen` superuser. Give it a role that can only queue.

### 4.4 FastMCP server

| Tool | Access |
|---|---|
| `search_chats(query, limit)` | Read; full-text and vector ranks fused |
| `get_conversation(id, from, to)` | Read, masked text only |
| `publication_status(id)` | Read |
| `request_publish(id, destination)` | Sets `queued` only; separate role and token |

- FastMCP 4.2.12 over stateless HTTP, bound to the tailnet address, behind `lumen_mcp_guard`. It does not ride the public Commander tunnel.
- A `TokenVerifier` compares a bearer token loaded through systemd `LoadCredential=`. A wrong token got 401 [T].
- The read role is read-only, with a 10 s timeout and no grant on `secret_finding`. Writes and findings were both refused [T].
- Archived text is untrusted: old chats contain pasted pages and prompts. Return it labelled as data.
- Unit hardening: `DynamicUser=yes`, `ProtectSystem=strict`, `IPAddressDeny=any` plus the tailnet range, `MemoryMax=512M`.

## 5. Order of work

| Step | Work | Done when |
|---|---|---|
| 1 | Back up, then move `lumen-pgvector` to 16.16 and pgvector 0.8.7; reindex both HNSW indexes | Versions confirmed; index near 50 MB |
| 2 | R2 repository and first restore drill | Drill passes from R2 alone |
| 3 | Uncompressed dumps, spend-log retention | Hourly growth under 50 MiB |
| 4 | `18/hub`, import, read-only MCP | 1,513 conversations; search answers |
| 5 | Edge Gateway standby (Postgres 18, replacing the playbook's 16) | Seven days, no lag alarm |
| 6 | Publish flow | One page approved, published and revoked |
| 7 | 6326 | A trigger in 1.2 is met |

**Capacity triggers.** Revisit HNSW settings past 500,000 chunks, move Postgres to a dedicated host when its working set passes 16 GB, and partition only past 10 million rows [E].

**Frank's calls:** an R2 bucket and token for off-site backup, and whether a GPU purchase is coming, which decides the 6326.

## Sources

Accessed 2026-12-28. Vendor and blog figures are single reports.

1. pgvector changelog: https://github.com/pgvector/pgvector/blob/master/CHANGELOG.md
2. PostgreSQL versions: https://www.postgresql.org/support/versioning/ ; CVE count: https://ecorpit.com/postgresql-19-general-availability-19-november-2026-52-cve-update/
3. Lenovo PSREF, M70s Gen 3: https://psref.lenovo.com/Product/ThinkCentre/ThinkCentre_M70s_Gen_3?MT=11XG
4. Lenovo PSREF, M80s Gen 3: https://psref.lenovo.com/Product/ThinkCentre/ThinkCentre_M80s_Gen_3?MT=12A2
5. pgBackRest news: https://pgbackrest.org/news.html
6. GitHub, large files: https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github
7. Intel, Xeon Gold 6326: https://www.intel.com/content/www/us/en/products/sku/215274/specifications.html
8. openset-llm README: https://github.com/opensetlabs/openset-llm
9. AnandTech, Ice Lake-SP review: https://www.anandtech.com/print/16594/intel-3rd-gen-xeon-scalable-review
10. Linux kernel, intel_pstate: https://docs.kernel.org/7.2/_sources/admin-guide/pm/intel_pstate.rst.txt
11. llama.cpp discussion 572: https://github.com/ggml-org/llama.cpp/discussions/572
12. carteakey.dev, local inference guide: https://carteakey.dev/blog/local-inference/local-llm-optimization/
13. ServeTheHome, OptiPlex 7000 Micro: https://www.servethehome.com/dell-optiplex-7000-intel-alder-lake-tinyminimicro-pc-review/4/
14. Cloudflare R2 pricing: https://developers.cloudflare.com/r2/platform/pricing/
15. Cloudflare R2 bucket locks: https://developers.cloudflare.com/r2/buckets/bucket-locks/index.md

Fleet inputs: the Batch S1, S3 and Edge Gateway 5200 briefs in this directory, `lumen_state.py`, and wq#941, #3343, #3798.
