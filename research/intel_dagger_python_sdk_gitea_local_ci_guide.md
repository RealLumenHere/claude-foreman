# Dagger 1.0 for local-first CI with Gitea: what held up and what broke

*Research brief, Batch W4 (session lumen-dagger-gitea-ci-4e9e4d), 2026-12-29. Local open-source engine only; no Dagger Cloud.*

**Evidence level.** "Tested" means run on 2026-12-28/29 in a disposable cloud sandbox (2 vCPU, 7.8 GiB, Docker 29.10) with engine and CLI v1.0.0, Python SDK v1.14.2, a snapshot of `e-waste-flasher` at `ad3aebd`, and Gitea 28.5.0 with Gitea Runner 6.2.1. Nothing was installed on Lumen. Set was unreachable. Timings are from 2 cores and will differ elsewhere.

## Bottom line

- Pilot Dagger for polyglot builds. It ran the same checks on a workstation and in Gitea Actions, and repeat runs took seconds.
- Do not treat it as a security boundary for untrusted code.
- Fix one correctness trap first: with a cached cargo `target/`, **broken code passed**.
- Keep plain Python and shell for services, git hooks and static verifiers.

Two assumptions to drop. First, this is no longer a BuildKit-solver engine: caching moved to DagQL in v0.21.0 (May 2026), and 1.0 (2026-12-21) builds on that. Second, I found no supported rootless mode: the CLI starts the engine with `--privileged`.

## 1. What Dagger actually solves

| Concern | Script plus `docker run` | Gitea Actions YAML | Dagger |
|---|---|---|---|
| Same run locally and in CI | If you maintain it | Needs re-implementing locally | Yes, `dagger check` |
| Step caching | Hand-built | Per action | By operation inputs |
| Toolchain pinning | Image tags you manage | Label images | `dagger.lock` records image digests |
| Extra daemon | No | Runner | Privileged engine, plus runner in CI |
| Cost to learn | Low | Low | Real: new 1.0 concepts |

The value is the second run. An unchanged tree passed both checks in 2.7 s against 19 s (Python) and 198 s (Rust) cold. Pipelines are typed Python functions, so shared logic is a function call instead of copied YAML.

It does not remove the need to understand your build. It adds a cache with its own rules, and two of those rules bit during testing.

## 2. Python SDK blueprint

In 1.0 the Python SDK is itself an installed module, the client is `core()` from `dagger_clients.core`, and configuration lives in `dagger.toml` plus `dagger-module.toml`.

```bash
# on the build host, engine already running (Lumen commands: appendix)
cd /home/lumen/build/e-waste-flasher
dagger module install dagger.io/sdk/python@v1.14.2
dagger module init python --name ci -y
# replace .dagger/modules/ci/src/ci/__init__.py with the code below
dagger generate -y
dagger check
# export outside the repo, so output never re-enters the source upload
dagger api call ci bundle -o /home/lumen/build/ewf-dagger-dist
```

Commit `dagger.toml`, `dagger.lock` and `.dagger/`.

```python
"""Local-first CI for e-waste-flasher: Python validator, React UI, Tauri backend."""

from __future__ import annotations

from typing import Annotated

from dagger import Doc, check, function, object_type
from dagger_clients.core import (
    CacheSharingMode,
    Container,
    Directory,
    Workspace,
    core,
)

PYTHON_IMAGE = "python:3.14-slim-trixie"
NODE_IMAGE = "node:22-trixie-slim"
RUST_IMAGE = "rust:1.100-trixie"
APT_SNAPSHOT = "20261221T000000Z"  # bump deliberately, like any other dependency

TAURI_DEPS = [
    "libwebkit2gtk-4.1-dev",
    "libxdo-dev",
    "libssl-dev",
    "libayatana-appindicator3-dev",
    "librsvg2-dev",
]

# Never upload these to the engine, whatever .gitignore says.
DENY = [
    "**/.git", "**/.dagger", "**/node_modules", "**/target", "**/dist",
    "**/__pycache__", "**/.env*", "**/*.pem", "**/*.key", "**/.secrets",
]


# Without the touch, a persistent target/ volume can pass broken code.
CARGO_TEST = (
    "find . -path ./src-tauri/target -prune -o -type f -exec touch {} + && "
    "cargo test --locked --manifest-path src-tauri/Cargo.toml"
)


def profile_tests(tree: Directory) -> Container:
    """The Python gate, shared by trusted checks and hostile-candidate runs."""
    return (
        core().container().from_(PYTHON_IMAGE)
        .with_exec(["pip", "install", "--no-cache-dir", "PyYAML==6.0.3"])
        .with_workdir("/src")
        .with_directory("/src", tree.filter(include=["profiles/**", "tools/**"]))
        .with_exec(["python", "tools/validate_profiles.py", "profiles"])
        .with_exec(["python", "-m", "unittest", "tools.test_validate_profiles"])
    )


def rust_base() -> Container:
    """Rust toolchain plus Tauri's system libraries from a dated Debian snapshot."""
    snap = f"https://snapshot.debian.org/archive/debian/{APT_SNAPSHOT}/"
    return (
        core().container().from_(RUST_IMAGE)
        .with_exec(["rm", "-f", "/etc/apt/sources.list.d/debian.sources"])
        .with_new_file(
            "/etc/apt/sources.list",
            f"deb [check-valid-until=no] {snap} trixie main\n",
        )
        .with_exec(["apt-get", "update"])
        .with_exec(
            ["apt-get", "install", "-y", "--no-install-recommends", *TAURI_DEPS]
        )
    )


@object_type
class Ci:
    source: Directory

    @classmethod
    def create(cls, ws: Workspace) -> Ci:
        return cls(source=ws.directory("/", exclude=DENY, gitignore=True))

    def _node_deps(self, cached: bool = True) -> Container:
        # Lockfile only, so editing source does not re-run npm ci.
        manifests = self.source.filter(include=["package.json", "package-lock.json"])
        node = core().container().from_(NODE_IMAGE)
        if cached:
            node = node.with_mounted_cache("/root/.npm", core().cache_volume("npm"))
        return (
            node.with_workdir("/src")
            .with_directory("/src", manifests)
            .with_exec(["npm", "ci", "--no-audit", "--no-fund"])
        )

    def _dist(self, cached: bool) -> Directory:
        ui = self.source.filter(
            include=["index.html", "*.json", "*.config.*", "src/**", "public/**"]
        )
        return (
            self._node_deps(cached)
            .with_directory("/src", ui)
            .with_exec(["npm", "run", "build"])
            .directory("/src/dist")
        )

    @function
    def frontend(self) -> Directory:
        """Type-check and build the React UI; returns dist/."""
        return self._dist(cached=True)

    def _app(self, base: Container, cached: bool = True) -> Container:
        return (
            base.with_workdir("/src")
            .with_directory("/src", self.source)
            .with_directory("/src/dist", self._dist(cached))
        )

    @function
    @check
    async def profiles(self) -> None:
        """Validate board profiles and run the validator's mutation tests."""
        await profile_tests(self.source).sync()

    @function
    @check
    async def rust_test(self) -> None:
        """cargo test with persistent caches. Speed matters here, not purity."""
        cargo = "/usr/local/cargo"
        await (
            self._app(rust_base())
            .with_mounted_cache(f"{cargo}/registry", core().cache_volume("cargo-registry"))
            .with_mounted_cache(f"{cargo}/git", core().cache_volume("cargo-git"))
            .with_mounted_cache(
                "/src/src-tauri/target",
                core().cache_volume("cargo-target"),
                sharing=CacheSharingMode.LOCKED,
            )
            # Cargo trusts mtimes; the engine can replay old ones. See CARGO_TEST.
            .with_exec(["sh", "-c", CARGO_TEST])
            .sync()
        )

    @function
    def bundle(
        self,
        nonce: Annotated[str, Doc("Any new value forces a rebuild")] = "",
    ) -> Directory:
        """Release .deb plus SHA256SUMS. Mounts no cache volume."""
        node = core().container().from_(NODE_IMAGE)
        tauri = ["node", "node_modules/@tauri-apps/cli/tauri.js", "build"]
        # Tauri stamps build time into the .deb; dpkg-deb clamps it to the epoch.
        collect = (
            "set -e; mkdir /out; "
            "for f in src-tauri/target/release/bundle/deb/*.deb; do "
            'dpkg-deb -R "$f" /tmp/deb; '
            'dpkg-deb --root-owner-group -b /tmp/deb "/out/${f##*/}"; done; '
            "cp src-tauri/target/release/e-waste-flasher /out/; "
            "cd /out; sha256sum * > SHA256SUMS"
        )
        return (
            self._app(rust_base(), cached=False)
            .with_file("/usr/local/bin/node", node.file("/usr/local/bin/node"))
            .with_directory(
                "/src/node_modules",
                self._node_deps(cached=False).directory("/src/node_modules"),
            )
            .with_env_variable("SOURCE_DATE_EPOCH", "1797811200")
            .with_env_variable("BUILD_NONCE", nonce)
            .with_exec(
                tauri
                + ["--bundles", "deb", "--config",
                   '{"build":{"beforeBuildCommand":""}}', "--", "--locked"]
            )
            .with_exec(["sh", "-c", collect])
            .directory("/out")
        )

    @function
    async def untrusted_profiles(
        self,
        candidate: Annotated[Directory, Doc("A worker's tree, treated as hostile")],
    ) -> str:
        """Run our test commands on a candidate tree: no caches, no secrets."""
        return await profile_tests(candidate).stderr()
```

Design choices that matter:

- **Checks cache, releases do not.** `rust_test` mounts cargo volumes for speed. `bundle` mounts none, so a poisoned or stale cache cannot reach a shipped file.
- **Lockfile first.** `npm ci` reruns only when the manifests change.
- **Deny list.** `.env*`, keys and build output never upload, even if `.gitignore` misses them. No function takes a `Secret`.
- **Pinned inputs.** Images are locked by digest and Debian packages come from a dated snapshot. That also freezes out security updates to build dependencies until you bump it.

### The trap: broken code passed

With `target/` in a cache volume, this sequence reproduced twice, the second time on a new volume:

1. A tree with a failing test ran and failed.
2. The fixed tree ran and passed.
3. The broken tree, byte-identical to step 1, ran again and **passed, 36 of 36**.

Inside the container, step 3's files carried step 1's timestamps. The engine had reused the earlier snapshot of identical content. Cargo compares modification times, so it judged the newer (good) binary fresh and ran it. Content-checksum freshness in Cargo is still an unstable `-Z checksum-freshness` flag.

The fix is the `touch` in `CARGO_TEST`. With it, step 3 failed as it should. Only the workspace crate rebuilds (about 4 to 5 s here); dependencies stay cached. I infer any timestamp-based tool with a persistent output volume, `make` included, has the same exposure; only cargo was tested.

### Deterministic export

Two cache-free rebuilds produced an identical binary but different `.deb` files. The contents matched; Tauri had stamped build time into the archive. Repacking with `dpkg-deb` under `SOURCE_DATE_EPOCH` made two rebuilds byte-identical. It also switches compression, which took the package from 3.0 MB to 2.2 MB. This proves repeatability on one machine and day, not across hosts. AppImage was left out because its bundler was not tested here.

### Measured run

| Step | Time |
|---|---|
| Python gate, cold | 19 s |
| `cargo test`, cold | 173 to 198 s |
| Both checks, unchanged tree | 2.7 s |
| Rust rebuild after a source change | about 5 s compile |
| Release bundle, no caches | 332 to 413 s |

### Gitea Actions

Host-mode runner on the build machine, CLI on the host, one persistent engine. This workflow passed on a good tree and failed with the test's panic in the log on a broken one (18 s, warm):

```yaml
name: ci
on:
  push:
    branches: [main]
jobs:
  check:
    runs-on: dagger
    steps:
      - uses: actions/checkout@v4
      - name: dagger check
        run: env -u TRACEPARENT dagger check
        env:
          DAGGER_ENGINE: container://dagger-engine
          DAGGER_NO_NAG: "1"
          DO_NOT_TRACK: "1"
```

The `env -u` is deliberate. With an inherited `TRACEPARENT` variable, `dagger check` printed nothing at all, even on failure (the exit code stayed correct). The runner did not set it, but instrumented agent harnesses can.

A host-mode job runs on the machine itself, and a user with Docker access is effectively root. Use it only for repositories you fully trust. A job container with the Docker socket mounted is no safer. A remote engine over TCP needs mTLS, because plain TCP has no authentication. Keep CLI and engine on the same version.

Gitea Runner is the new name of `act_runner` and needs Gitea 1.26.2 or newer. Check Gitea's own security releases before registering any runner: fork pull requests have bypassed Actions approval in recent versions.

## 3. Disk, RAM and cache pruning

| Item | Measured |
|---|---|
| Engine image | 2.23 GB |
| Idle engine memory | 174 MiB |
| Peak during release build (2 cores) | 2.7 GiB |
| State after checks and a bundle | about 9.4 GB |

More cores mean more parallel `rustc` and more memory; set `CARGO_BUILD_JOBS` on the pipeline's Rust container to cap it. The engine's peak on a many-core node is unmeasured.

Put state on a data disk and set limits explicitly in `engine.json`:

```json
{
  "logLevel": "info",
  "security": { "insecureRootCapabilities": false },
  "gc": { "maxUsedSpace": "100GB", "reservedSpace": "20GB", "minFreeSpace": "50GB" }
}
```

The defaults are 75% of the disk for maximum use, 10% (up to 10 GB) reserved, and 20% minimum free. That last one is the surprise. When the sandbox disk fell just under 20% free, the engine evicted the cargo and npm cache volumes mid-session, and a 5 s rebuild became 2.5 minutes. If a disk is already below the floor, caching will barely work.

Pruning:

```bash
# Housekeeping: applies the gc policy. Cache volumes survived while under the limits.
dagger -m core api call engine local-cache prune --use-default-policy
# Destructive: removes everything releasable, cache volumes included (9.3 GB to 57 MB).
dagger -m core api call engine local-cache prune
# Current usage in bytes
dagger -m core api call engine local-cache entry-set disk-space-bytes
```

**Traces without Cloud.** Setting `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` and `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` delivered traces to a local stub receiver. Any OTLP/HTTP collector should work; keep it private, since spans carry command lines. Do not set `DAGGER_CLOUD_TOKEN`.

**Which nodes.** Lumen is the sensible host. The 64 GB Edge Gateway (i9-9900T, fanless) was already rejected as a build runner in the Dell Edge playbook. The Ryzen 9900X node is a proposal, not hardware. Set needs its own test once it is back.

## 4. Adoption framework

| Workload | Decision | Why |
|---|---|---|
| Mixed Python, Rust, React builds | Pilot | Pinned toolchains, fast reruns, same command in CI |
| Release artifacts | Pilot, cache-free function | Repeatable, no shared mutable state |
| Coding-worker test runs | Only as a runner inside a real boundary | See below |
| `systemd` services | Keep plain | Long-running host processes are not builds |
| Gitea git hooks | Keep plain | Must be fast and have no daemon dependency |
| Static verifiers | Keep plain | No toolchain problem to solve |
| One-language repo with a lockfile | Keep plain | Little to gain |

### Why it is not a sandbox for untrusted code

**A repository can run commands on your host.** A `dagger.toml` setting such as `token = "cmd://..."`, read by the repo's own check, executed on the host when I ran `dagger check`. No prompt appeared in a non-interactive run, and engine source comments say secrets declared in workspace settings are not prompted for. This is how workspace configuration is designed to work, so treat a repository's `dagger.toml` like its `Makefile`.

**Caches are shared by module name and path.** Two unrelated repositories with a module called `ci` in `.dagger/modules/ci` read and wrote the same cache volume. A hostile repository can pick those names on purpose and poison your build cache.

**The network is open.** A step ran as root inside its container with Docker's default capabilities, and reached a service listening on the host's Docker bridge. I found no per-step network off switch in the API. The engine itself is privileged.

### If you use it for worker code anyway

1. Never run `dagger` from inside the candidate tree. Call a trusted module and pass the tree as data: `dagger api call ci untrusted-profiles --candidate=/path`. A hostile `dagger.toml` in that tree did not execute.
2. Use a separate engine for untrusted work, so caches cannot cross.
3. Firewall the engine's network (tested rules in the appendix).
4. Add a host policy, and point `DAGGER_CONFIG` at it:

```toml
[host_policy]
version = 1
reason = "untrusted worktree"
registry_auth = true

[host_policy.secrets]
providers = []

[host_policy.files]
read = ["/path/to/trusted/repo", "/path/to/candidate"]
```

With this, the hostile `cmd://` failed with "host access denied" and the trusted call still passed. `registry_auth = true` was needed for image resolution, and it does expose the host's registry credentials to the session, so use an account with none. According to its source comments, a policy also blocks file export. It appears in the source (`engine/client/hostpolicy.go`) but I found it in no docs, so expect change.

Even with all four, the boundary is a privileged container. For hostile input, follow the Batch F3 harness brief instead: rootless Podman with no network or proxy-only egress (F3 found Podman not yet installed on Lumen).

## Open items

- Untested: rootless Podman as the engine host, AppImage, cross-host reproducibility, many-core memory, TCP engine with mTLS.
- Before publishing on the blog: strip the appendix, and decide whether to report the timestamp and workspace-secret behaviors upstream.

---

## Appendix (internal: strip before publishing)

### Lumen facts, read 2026-12-29

- `/` is 466 GB with 71 GB free (about 15%), below Dagger's default 20% floor, and Docker's root is on it. `/scratch` (XFS on RAID0) has 837 GB free. State belongs there; losing a cache is harmless.
- LiteLLM listens on the Docker bridge (`172.17.0.1:4000`), port 11434 (Ollama's default) on all interfaces, among others. An unfirewalled Dagger step could reach them.
- Gitea on Anubis is 1.27.3. Approval-bypass CVE-2026-94205 is fixed in 28.0.0 and a December batch only in 28.5.0, with no 1.27 backport. Registration is disabled. Ticket **wq#5605** (Frank-gated). **Do not register a runner before that upgrade.**

### Adoption commands (not yet run on Lumen)

Engine state, config and network:

```bash
ssh lumen@192.168.8.160 'mkdir -p /scratch/dagger/state /scratch/dagger/etc && printf "%s\n" "{\"logLevel\":\"info\",\"security\":{\"insecureRootCapabilities\":false},\"gc\":{\"maxUsedSpace\":\"100GB\",\"reservedSpace\":\"20GB\",\"minFreeSpace\":\"50GB\"}}" > /scratch/dagger/etc/engine.json'
ssh lumen@192.168.8.160 'docker network create -o com.docker.network.bridge.name=br-dagger dagger-net'
```

Firewall first, then the engine. The first rule blocks host services, the loop blocks LAN and tailnet. Neither survives a reboot, so persist them before relying on this. Lumen's `ens1` resolvers are public; MagicDNS (`100.100.100.100`) will be blocked.

```bash
ssh -t lumen@192.168.8.160 'sudo iptables -I INPUT -i br-dagger -m conntrack --ctstate NEW -j DROP && for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10; do sudo iptables -I DOCKER-USER -i br-dagger -d $n -j DROP; done'
ssh lumen@192.168.8.160 'docker run -d --name dagger-engine --network dagger-net --privileged --restart always -v /scratch/dagger/state:/var/lib/dagger -v /scratch/dagger/etc/engine.json:/etc/dagger/engine.json:ro registry.dagger.io/engine:v1.0.0'
ssh lumen@192.168.8.160 'docker cp dagger-engine:/usr/local/bin/dagger /home/lumen/.local/bin/dagger && /home/lumen/.local/bin/dagger version'
```

Then initialize the module:

```bash
ssh lumen@192.168.8.160 'cd /home/lumen/build/e-waste-flasher && export DAGGER_ENGINE=container://dagger-engine DO_NOT_TRACK=1 && /home/lumen/.local/bin/dagger module install dagger.io/sdk/python@v1.14.2 && /home/lumen/.local/bin/dagger module init python --name ci -y'
```

Paste the section 2 code into `/home/lumen/build/e-waste-flasher/.dagger/modules/ci/src/ci/__init__.py`, then:

```bash
ssh lumen@192.168.8.160 'cd /home/lumen/build/e-waste-flasher && export DAGGER_ENGINE=container://dagger-engine DO_NOT_TRACK=1 && /home/lumen/.local/bin/dagger generate -y && /home/lumen/.local/bin/dagger check && /home/lumen/.local/bin/dagger api call ci bundle -o /home/lumen/build/ewf-dagger-dist'
```

The firewall was tested with the sandbox's egress proxy, so direct DNS and internet access from the engine on Lumen still need checking.

Rollback:

```bash
ssh -t lumen@192.168.8.160 'docker rm -f dagger-engine && docker network rm dagger-net && rm -f /home/lumen/.local/bin/dagger && sudo rm -rf /scratch/dagger && sudo iptables -D INPUT -i br-dagger -m conntrack --ctstate NEW -j DROP && for n in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10; do sudo iptables -D DOCKER-USER -i br-dagger -d $n -j DROP; done'
```

## Sources

- Dagger v1.0.0 source and docs (github.com/dagger/dagger, tag `v1.0.0`): `CHANGELOG.md`, `engine/client/hostpolicy.go`, `engine/server/secret_approval.go`, `core/schema/cache.go`, `docs/current_docs/reference/config-files/engine-json.mdx`
- Dagger Python SDK v1.14.2 (github.com/dagger/python-sdk)
- Cargo unstable features: https://doc.rust-lang.org/cargo/reference/unstable.html ; mtime behavior: https://github.com/rust-lang/cargo/issues/8100
- Gitea Runner: https://gitea.com/gitea/runner
- Gitea advisories (secondary sources): https://security-tracker.debian.org/tracker/CVE-2026-94205 , https://corgea.com/research/gitea-28-5-0-push-mirror-lfs-rce-december-2026 , https://securityonline.info/gitea-security-update-28/
