# FastMCP chat archive → Hugo → Cloudflare: fail-closed publishing pipeline

Batch W6 · 2026-12-29 · research plus tested reference code in [`research/publishing_pipeline/`](publishing_pipeline/). Nothing installed or deployed.

## Bottom line

- **The chat-export service in the brief does not exist.** I found no Postgres chat table and no FastMCP chat server on Lumen. The pieces to build on do exist: the CCC exporter (`/home/lumen/publish/inbox/<uuid>/`) and the `publish_flags` table.
- **"Hugo extended" is gone** as of [0.170.0](https://github.com/gohugoio/hugo/releases/tag/v0.170.0). Use the standard build and pin it (current: 0.172.4).
- **Existing scanners do not stop infrastructure leaks.** Gitleaks defaults, `cmd-secret-lint`, `mask-secrets` and `chat-export` all passed a planted private IP, Tailscale IP, MAC, home path, hostnames and ticket id. Tiny Whale's `check-dist.py` caught 0 of 6 leaks seeded into a copy of its build.
- **KV is the wrong tool for counters and search.** Use Durable Objects and Pagefind.
- **Keep Tiny Whale on Astro.** It is an Astro 5 site on Cloudflare Pages, not Hugo. Start any new technical blog on Hugo plus Workers static assets; feed both through one gate.

## 1. Architecture

```text {provenance="unverified"}
CCC "publish"  -> publish_flags: state=queued, destination
  export       -> inbox/<uuid>/{conversation.json, images/, manifest.json}
  mask.py      -> evidence.jsonl          deterministic, no model involved
  gate         -> evidence clean, or stop
  draft        -> LiteLLM sees evidence only
  ground.py    -> commands, outputs, numbers, versions must exist in tool logs
  gate + PR    -> private Gitea repo; state=review
  Frank reads and approves
  hugo -> gate public/ -> pagefind -> wrangler deploy; state=live
```

**Intake.** The CCC export keeps `tool_use` and `tool_result` blocks, which makes fact-checking possible; the two sessions in the inbox have 95 and 244 messages. The `chat-export` archive (180 chats) holds only summaries, so it cannot ground anything. The account export (1,513 conversations) has 516 with secret-pattern hits. Never hand a model raw text.

**Queue.** `publish_flags(session_id, destination, state, session_title, updated_at)` already exists in the `litellm` database. CCC writes `off`/`queued`; `review`/`live` belong to the export pipeline. `session_title` is free text, so mask it too. No new table needed.

**FastMCP surface.** One read tool, stdio transport, no tool that returns raw text (`chat_mcp.py`, tested with FastMCP 4.2.12's in-memory client):

```python {provenance="unverified"}
@mcp.tool
def masked_evidence(uuid: str) -> str:
    """Masked JSONL evidence for one exported session. No tool returns raw text."""
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid):
        raise ValueError("bad uuid")
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "evidence.jsonl"
        mask.main(INBOX / uuid / "conversation.json", out, DENY)
        return out.read_text()
```

**Masking** happens before the model call because LiteLLM routes to third-party providers. `mask.py` drops thinking and image blocks and rewrites values to stable placeholders: documentation IPs ([RFC 5737](https://www.rfc-editor.org/rfc/rfc5737)), documentation MACs (`00:00:5e:00:53:xx`, [IANA](https://www.iana.org/assignments/ethernet-numbers)), `node-N` for hosts.

**Drafting rules.** Evidence only. Copy commands and output verbatim. Record source block ids in an `evidence:` front-matter list for the reviewer. Mark anything not run as `unverified`.

**Grounding.** `ground.py` fails the draft if a code line, a number with a unit, or a three-part version is absent from tool inputs or results. Assistant prose is not evidence: a model saying "it should drop to 5 ms" proves nothing. It checks presence, not meaning; a real number attached to the wrong claim still passes, so a human reads every post.

That human step also follows Google's guidance to [fact-check and review generated content](https://developers.google.com/search/docs/fundamentals/using-gen-ai-content), titles, descriptions, structured data and alt text included. The fleet rule stands: publishing needs Frank's explicit request.

## 2. The redaction gate

Two jobs, two programs. The masker rewrites. The gate (`publish_gate.py`) only rejects; a gate that auto-fixes hides upstream bugs.

| Class | What blocks |
|---|---|
| IP | Any IPv4/IPv6 literal outside documentation ranges and loopback, so `192.168.*`, all Tailscale `100.*`, ULA; also `192.168.8.x` partials and dashed forms |
| MAC | Any address outside the documentation range; colon, dash, dotted |
| Hosts | `.ts.net`, `.lumennode.uk`, `.local`, `.lan`, `.internal`, `.home.arpa`; live tailnet names |
| Paths | `/home`, `/root`, `/scratch`, `/data`, `/mnt`, `/srv`, `/Users`, `~/.ssh`, `~/.secrets`, `~/.config`, `C:\Users` |
| Access | `ssh`/`scp`/`rsync` targets, `curl -u`, URL credentials, private-key headers, token shapes, `password=` assignments |
| Identity | Email addresses, ticket ids, chat links, UUIDs |

`/etc`, `/var` and `/opt` pass on purpose: tutorials need them. Add sensitive ones to the denylist.

**What it reads.** Every text file in full, including meta tags, JSON-LD, comments, feeds and filenames. It checks three views: raw; decoded (Unicode NFKC, HTML entities, URL encoding, `\uXXXX`, zero-width characters); and tag-stripped, because syntax highlighters split an IP across spans. JSON is judged by decoded values.

**Fail closed.** Exit 0 clean, 1 findings, 2 could not verify.

| Condition | Exit |
|---|---|
| Denylist missing, empty or older than 7 days | 2 |
| `gitleaks` missing, undecodable file, bad JSON, symlink, nothing scanned | 2 |
| Unknown file type, unapproved image or font, EXIF/XMP present | 1 |

Findings print file, line, rule and a hash prefix, not the matched text.

**Images.** No OCR exists on Lumen, so pixels are unchecked by machine. Screenshots carry hostnames. Look at each one, then approve its SHA-256:

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'cd /home/lumen/bench-log && find public -name "*.avif" -o -name "*.webp" | xargs sha256sum'
```

Append approved hashes (first column only) to `/home/lumen/.config/publish-gate/images.sha256`.

**Wrapper and hook.** `gate.sh` runs gitleaks, then the gate. Gitleaks is [feature-complete and gets security fixes only](https://github.com/gitleaks/gitleaks); its author's successor is Betterleaks, worth a later trial. The `pre-push` hook scans **every unpushed commit**, not just the tip, plus commit messages and the branch name. Tested: a leak added then removed in a later commit still blocked the push.

```bash {provenance="unverified"}
for c in $(git rev-list "$sha" --not --remotes); do
  d=$tmp/$c; mkdir "$d"
  mapfile -t p < <(git ls-tree --name-only "$c" content static data)
  ((${#p[@]})) && git archive "$c" "${p[@]}" | tar -x -C "$d"
  { echo "$ref"; git log -1 --format=%B "$c"; } > "$d/message.txt"
  "$G" "$d" || { echo "push blocked at ${c:0:9}" >&2; exit 1; }
done
```

Hooks can be skipped with `--no-verify`, so the deploy script gates the built site again. Install the gate outside any content repo, once this PR is on Lumen's `main`:

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'set -e
install -d -m 700 /home/lumen/.config/publish-gate /home/lumen/.local/lib/publish-gate
cd /home/lumen/foreman/research/publishing_pipeline
install -m 755 publish_gate.py gate.sh pre-push roster.py /home/lumen/.local/lib/publish-gate/
cd /home/lumen/.config/publish-gate && touch allow.txt images.sha256
python3 /home/lumen/.local/lib/publish-gate/roster.py
python3 selfcheck.py'
```

In each content repo, copy `pre-push` to `.git/hooks/pre-push`.

`roster.py` rebuilds the denylist from `tailscale status`, so it cannot go stale the way a hand-typed list does (`check-dist.py` lacks `lumen`, `thor` and others). Host names that are English words (`set`, `sia`) match only as SSH targets. Pass extra files for retired nodes and banned terms. For Tiny Whale, include the vendor and tool names its editorial rules ban.

**Measured on real data**

| Input | Result |
|---|---|
| Self-check | 35 planted leaks blocked, 9 clean strings passed, 8 failure modes closed |
| Live Tiny Whale build, 22 files | 16 hits, all two public project names; 0 with a 3-line allow list |
| Real 4.2 MB session, 1,532 blocks | 3,272 values masked; first pass left 6 false positives from JSON escaping, and gitleaks caught a `curl -u` password the rules missed. Both fixed; then 0 findings from both |

The allow list is global and exact. `Lumen` is both brand and hostname, so allowing it means leaks about that box are caught only by IP, path and SSH rules. A clean run is not proof: unknown hostnames, shapeless secrets and text inside images still pass.

**Do this first.** In Tiny Whale's `deploy.sh`, between `npm run build` and `wrangler pages deploy`, add:

```bash {provenance="unverified"}
PATH=/home/lumen/bin:$PATH /home/lumen/.local/lib/publish-gate/gate.sh dist
```

`set -e` is already on, so any finding stops the deploy. Seed the allow list once:

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'printf "%s\n" Lumen spectrio-tf1 "Spectrio TF1" >> /home/lumen/.config/publish-gate/allow.txt'
```

## 3. Hugo and Cloudflare

**Layout.** One page bundle per post, `content/posts/<slug>/index.md`, with `title`, `date`, `lastmod`, `description`, `series`, `series_order`, `evidence`. Declare `series = "series"` under `[taxonomies]`.

**Images: fix this default.** Hugo published the original page-bundle JPEG, GPS and camera model intact, alongside its clean WebP. Turn that off:

```toml {provenance="unverified"}
[[cascade]]
  [cascade.build]
    publishResources = false
```

Other bundle files then publish only when a template asks for their permalink.

Then a render hook (`layouts/_markup/render-image.html`) emits AVIF ([added in 0.162](https://github.com/gohugoio/hugo/releases/tag/v0.162.0)) with WebP fallback:

```go-html-template {provenance="unverified"}
{{ $img := .Page.Resources.GetMatch .Destination }}
{{ if not $img }}{{ errorf "image %q not in bundle" .Destination }}{{ end }}
{{ $w := math.Min $img.Width 1200 | int }}
{{ $avif := $img.Resize (printf "%dx avif" $w) }}
{{ $webp := $img.Resize (printf "%dx webp" $w) }}
<picture>
  <source srcset="{{ $avif.RelPermalink }}" type="image/avif">
  <img src="{{ $webp.RelPermalink }}" width="{{ $webp.Width }}" height="{{ $webp.Height }}" alt="{{ .PlainText }}" loading="lazy">
</picture>
```

**Code provenance** (`render-codeblock.html`). Unlabelled blocks mean "from the session log", which `ground.py` enforces:

```go-html-template {provenance="unverified"}
{{ $p := .Attributes.provenance | default "session" }}
{{ if not (in (slice "session" "unverified") $p) }}{{ errorf "bad provenance %q" $p }}{{ end }}
<figure data-provenance="{{ $p }}"><figcaption>{{ $p }}</figcaption>
<pre><code class="language-{{ .Type }}">{{ .Inner }}</code></pre></figure>
```

**Series navigation** (partial):

```go-html-template {provenance="unverified"}
{{ range .GetTerms "series" }}
<nav aria-label="Series" data-pagefind-ignore><p>{{ .LinkTitle }}</p><ol>
{{ range sort .Pages "Params.series_order" }}
<li><a href="{{ .RelPermalink }}"{{ if eq .RelPermalink $.RelPermalink }} aria-current="page"{{ end }}>{{ .LinkTitle }}</a></li>
{{ end }}</ol></nav>
{{ end }}
```

**JSON-LD.** Build a `dict` and emit `{{ $ld | jsonify | safeJS }}` inside an `application/ld+json` script: `BlogPosting`, `headline`, `description`, `datePublished`, `dateModified`, `author` (a `Person` with a real about page), `mainEntityOfPage`. Google's [Article documentation](https://developers.google.com/search/docs/appearance/structured-data/article) names `Article`, `NewsArticle` and `BlogPosting`; it has no required properties. Skip FAQ markup ([rich results removed](https://searchengineland.com/google-to-no-longer-support-faq-rich-results-476957)) and HowTo. Markup does not create E-E-A-T; dated, first-hand evidence does the work.

**Search.** Mark the article `data-pagefind-body`, run [Pagefind](https://github.com/Pagefind/pagefind/blob/main/CHANGELOG.md) 1.6.0 after the gate, and add the component UI:

```html {provenance="unverified"}
<link href="/pagefind/pagefind-component-ui.css" rel="stylesheet">
<script src="/pagefind/pagefind-component-ui.js" type="module"></script>
<pagefind-modal-trigger></pagefind-modal-trigger><pagefind-modal></pagefind-modal>
```

**Hosting.** Cloudflare [points new projects to Workers](https://developers.cloudflare.com/workers/best-practices/workers-best-practices/). Static requests are [free and unlimited](https://developers.cloudflare.com/workers/static-assets/billing-and-limitations). Scope `run_worker_first` tightly: past the free limit, matching routes return 429 rather than the asset. Free plan caps: [20,000 files, 25 MiB each](https://developers.cloudflare.com/workers/platform/limits); Pagefind fragments count.

```jsonc {provenance="unverified"}
{
  "name": "bench-log",
  "main": "src/index.js",
  "compatibility_date": "2026-12-01",
  "workers_dev": false,
  "preview_urls": false,
  "assets": { "directory": "./public", "binding": "ASSETS",
              "not_found_handling": "404-page", "run_worker_first": ["/api/*"] },
  "kv_namespaces": [{ "binding": "META", "id": "REPLACE_WITH_YOUR_KV_ID" }],
  "durable_objects": { "bindings": [{ "name": "VIEWS", "class_name": "Views" }] },
  "migrations": [{ "tag": "v1", "new_sqlite_classes": ["Views"] }]
}
```

```js {provenance="unverified"}
import { DurableObject } from "cloudflare:workers";

export class Views extends DurableObject {
  hit(slug) {
    this.ctx.storage.sql.exec("CREATE TABLE IF NOT EXISTS v (slug TEXT PRIMARY KEY, n INTEGER)");
    return this.ctx.storage.sql.exec(
      "INSERT INTO v VALUES (?, 1) ON CONFLICT(slug) DO UPDATE SET n = n + 1 RETURNING n", slug
    ).one().n;
  }
}

export default {
  async fetch(req, env) {
    const [, api, kind, slug] = new URL(req.url).pathname.split("/");
    if (api !== "api" || !/^[a-z0-9-]{1,80}$/.test(slug ?? "")) return new Response(null, { status: 404 });
    const meta = await env.META.get(slug, "json");
    if (!meta) return new Response(null, { status: 404 });
    if (kind === "meta" && req.method === "GET") return Response.json(meta);
    if (kind === "hit" && req.method === "POST")
      return Response.json({ views: await env.VIEWS.getByName("site").hit(slug) });
    return new Response(null, { status: 405 });
  },
};
```

Tested locally with wrangler 4.177.0: pages, redirect, 404, metadata read, counter, unknown slug.

| Need | Use | Why |
|---|---|---|
| Post metadata | KV, written only at deploy | Read-mostly. Changes can take [60 s or more](https://developers.cloudflare.com/kv/concepts/how-kv-works/) to appear |
| View counts | SQLite Durable Object, [on the free plan](https://developers.cloudflare.com/durable-objects/platform/pricing) | KV allows [1 write/s per key, 1,000/day](https://developers.cloudflare.com/kv/platform/limits) free |
| Search | Pagefind | Static files, no requests to a Worker |
| Redirects | `_redirects` | [2,000 static + 100 dynamic](https://developers.cloudflare.com/workers/static-assets/redirects/); KV only beyond that |
| Previews | `hugo server` on the tailnet | Worker preview URLs are [public unless behind Access](https://developers.cloudflare.com/workers/versions-and-deployments/preview-urls/), and the fleet has no Access apps today |

Wrangler 4 KV commands [default to local storage](https://developers.cloudflare.com/workers/wrangler/migration/update-v3-to-v4); seeding production needs `--remote`. The counter endpoint is unauthenticated and can be inflated, so ship without it first.

**Build and deploy on Lumen**, sending exactly the gated bytes. Hugo, Pagefind and Wrangler are not installed there; `/home/lumen/bench-log` is a proposed new private repo. **Frank supplies:** a Cloudflare API token with Workers Scripts and KV edit rights, and a domain.

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'set -e
B=https://github.com/gohugoio/hugo/releases/download/v0.172.4
cd "$(mktemp -d)"
curl -fsSLO $B/hugo_0.172.4_linux-amd64.tar.gz
curl -fsSL $B/hugo_0.172.4_checksums.txt | grep " hugo_0.172.4_linux-amd64.tar.gz$" | sha256sum -c
tar -xzf hugo_0.172.4_linux-amd64.tar.gz -C /home/lumen/bin hugo
/home/lumen/bin/hugo version'
```

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'set -e; export PATH=/home/lumen/bin:$PATH; cd /home/lumen/bench-log
python3 /home/lumen/.local/lib/publish-gate/roster.py
rm -rf public
hugo --gc --minify
/home/lumen/.local/lib/publish-gate/gate.sh public
npx -y pagefind@1.6.0 --site public
npx -y wrangler@4.177.0 deploy'
```

## 4. Editorial rubric

Hard gates first, all pass/fail: gate clean, grounding clean, every image approved, Frank has read it. Then score 0–2 per line.

| # | A bench log… |
|---|---|
| 1 | Opens on the symptom or goal, in three sentences or fewer |
| 2 | Names hardware, software versions and date |
| 3 | Shows at least one dead end with its real output |
| 4 | Has copy-pasteable commands; trimmed output is marked as trimmed |
| 5 | Gives every number a unit and how it was measured |
| 6 | States what was not tested |
| 7 | Explains why each fix worked, or says the cause is unknown |
| 8 | Lists prerequisites and how to undo |

Publish at 12/16 or better, with no zero on lines 3 or 6. A second model may score it, but must quote the passage behind each score; it never overrides a hard gate.

**Filler lint.** Any hit goes back for rewrite:

```bash {provenance="unverified"}
ssh lumen@192.168.8.160 'grep -rniE "delve|seamless|game.?chang|robust|leverage|unlock|in today.s|let.s dive|worth noting|in conclusion" /home/lumen/bench-log/content'
```

**Voice.** First person, past tense, specific. "I tried X; it printed Y; so I did Z." No summary paragraph that repeats the post. No invented frustration or success. Say in one line that a model drafted it from session logs and a person checked it.

**Tiny Whale walkthroughs** also keep the existing rules: no hosts, IPs, paths, node names, ticket ids, serials, hashes, spend or fleet vendor names; only projects with real progress; no company-is-defunct claims without a current outside source.

## Rollout

1. Gate in Tiny Whale's deploy script.
2. Run one queued session through mask, draft, grounding and PR, with no deploy.
3. Create the Hugo repo, then deploy once token and domain exist.
4. Automate the `publish_flags` consumer only after several clean manual runs.

## Not verified

Nothing was deployed to Cloudflare. The drafting model step was not run. Hugo templates were checked on 0.172.1 and build without errors on 0.172.4. The hook test used a stub gitleaks; the real-data runs used the real one, and were repeated on the committed code. The install and deploy commands above have not been run on Lumen.
