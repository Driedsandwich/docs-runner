# Single Ubuntu VM

Target: Ubuntu 24.04 on a CPU VM, Docker Engine **28+**, Compose **2.17+**,
cgroup v2, iptables enabled. The hackathon used a Vultr VM with 2 vCPU / 4 GiB RAM;
the current demo uses an AWS EC2 t3.small (2 vCPU / 2 GiB RAM) with 2 GiB of swap.
Measure on the VM.
Use a dedicated VM for this demonstration. Do not place other workloads or
credentials in sandbox images. The controller's Docker socket is a trusted,
host-administrator-equivalent boundary.

1. Install Docker Engine using [Docker's Ubuntu instructions](https://docs.docker.com/engine/install/ubuntu/).
   Confirm `docker version` and `docker info` (server >=28, cgroup v2).
   Keep Docker's bridge isolation/firewall rules enabled. The runner rejects
   older engines rather than weakening network isolation.
2. Clone the repository to `/opt/docs-runner`. Create `.env` with the following settings,
   `chmod 600 .env`, and fill it on the VM only:
   - `VULTR_INFERENCE_BASE_URL=https://api.vultrinference.com/v1`
   - `VULTR_INFERENCE_KEY`: your inference key
   - `DOCSRUNNER_MODEL_PLAN`, `DOCSRUNNER_MODEL_EXTRACT`, `DOCSRUNNER_MODEL_GUARD`:
     model IDs actually available to the account. Check current IDs, quotas,
     `max_tokens` support, JSON adherence and latency for the chosen models. The hackathon
     demo used `glm-5.3` for the guard and `deepseek-v4.1-flash-1017` for the other roles;
     the current demo uses the `DOCSRUNNER_INFERENCE_*` and `DOCSRUNNER_GUARD_*` settings below.
   - `DOCSRUNNER_PUBLIC_ORIGIN=https://your-domain`, `DOCSRUNNER_DOMAIN=your-domain`
   - `DOCSRUNNER_DAILY_LLM_LIMIT=1000`, `DOCSRUNNER_RATE_PER_HOUR=10`, `DOCSRUNNER_GLOBAL_JOBS_PER_HOUR=30`
   - Leave `DOCSRUNNER_UI_FIXTURES` unset (default false) or set it to `0`.
   Compose requires `DOCSRUNNER_PUBLIC_ORIGIN` explicitly and passes it to the
   controller. It must match the address served by Caddy, without a path or a
   nonstandard port. The controller must reach that public address over HTTP(S);
   demo fetching does not fall back to local files or bypass private-IP checks.
   Do not leave numeric settings blank. Never commit `.env`, include it in an
   image, paste it into logs, or pass it to a sandbox/proxy.
3. Point the domain's A record at the VM. Open TCP 80/443 and your restricted
   SSH port in the provider's firewall (for example a Vultr firewall or an AWS
   security group). No Docker API, proxy or web port is published.
4. Build once and start:

   ```sh
   cd /opt/docs-runner
   docker network create docsrunner-egress
   docker compose --env-file .env -f deploy/compose.yaml --profile images build web proxy sandbox
   docker compose --env-file .env -f deploy/compose.yaml up -d web caddy
   ```

   The `proxy`/`sandbox` Compose services are image-build definitions only.
   Compose builds the proxy before the sandbox, which copies the proxy CA certificate.
   Rebuild the sandbox whenever you rebuild the proxy so it trusts the matching CA.
   For standalone builds, pass the proxy image tag as `--build-arg PROXY_IMAGE=<tag>`
   when building the sandbox. The Dockerfile defaults to `docsrunner-proxy:local`.
   The controller launches one sandbox plus one dedicated Squid sidecar and
   isolated internal network per job. Caddy obtains and renews HTTPS certificates.
5. Install the crash recovery timer:

   ```sh
   sudo cp deploy/docsrunner-reap.service deploy/docsrunner-reap.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now docsrunner-reap.timer
   ```

   For a public demo, also install the keep-up timer, which starts missing
   containers and restarts them if the public health check fails twice:

   ```sh
   sudo install -m 755 deploy/docsrunner-keepup.sh /usr/local/bin/docsrunner-keepup.sh
   sudo cp deploy/docsrunner-keepup.service deploy/docsrunner-keepup.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now docsrunner-keepup.timer
   ```

   On a host whose outbound traffic is billed, also install the traffic cap. It
   limits the send rate (default 50 Mbit/s), counts outbound bytes per calendar
   month across reboots and, at the limit (default 10 GiB), disables the keep-up
   timer and stops Caddy. It does not reopen by itself; the script header says how.
   Set other values in `/etc/default/docsrunner-egress`, for example
   `DOCSRUNNER_EGRESS_LIMIT_BYTES=21474836480`.

   ```sh
   sudo install -m 755 deploy/docsrunner-egress.sh /usr/local/bin/docsrunner-egress.sh
   sudo cp deploy/docsrunner-egress.service deploy/docsrunner-egress.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now docsrunner-egress.timer
   ```

## gVisor

Follow the current [gVisor installation instructions](https://gvisor.dev/docs/user_guide/install/)
to add its apt repository and install `runsc`. Then:

```sh
sudo runsc install
sudo systemctl restart docker
docker info --format '{{json .Runtimes}}'
```

The runner picks `runsc` when registered; otherwise it records `runc`. If runsc
is registered but broken, jobs fail closed; there is no silent runtime fallback.
`DOCSRUNNER_RUNTIME=auto` is the default. Set `runc` or `runsc` to select an
explicit runtime; an unregistered runtime fails before creating any resources.
Check the chosen VM/kernel support and Python/npm performance under gVisor for your own documents; resource counter visibility is covered below. See [Docker quick start](https://gvisor.dev/docs/user_guide/quick_start/docker/).

### PID evidence with runsc

The current Docker adapter cannot reliably observe a runsc PID-limit event.
The controller has the Docker socket but no host cgroup or runsc-state mount.
Guest `pids.events` is not evidence about the host cgroup; `docker stats` is a
point-in-time count, not a rejection counter, and host tasks and guest processes
cannot be assumed to correspond. `State.Running=false`, an exit code (including
137), or stderr text does not establish that a PID limit was hit. Docker's
`State.OOMKilled` is still used specifically for OOM evidence.

Every runsc step therefore includes `pids_unmetered` in `limits` and reports
`metrics_available=false`. This is a measurement limitation, **not a limit hit**.
It does not by itself stop the sandbox or make the step fail. Actual `timeout`
and `oom` evidence can coexist with it. Failed post-execution probes still stop
the whole sandbox and report `exit_code=null`; no successful outcome is claimed.
The existing runc PID-counter delta and Docker-stats fallback are unchanged.

Both fork-bomb integration tests explicitly distinguish the runtimes. For runc,
they still require `pids` or `timeout`. For runsc, they require `pids_unmetered`,
unavailable metrics, abnormal/unobservable completion or a timeout, bounded
duration, containment and a healthy subsequent job. The direct test also checks
Docker's `State.Running=false`; the document test checks removal of each job's
containers and network before fixture teardown. A successful command with only
`pids_unmetered` is rejected by the fork-bomb assertion.

This deliberately replaces the **unverifiable PID-attribution assertion** for
runsc, while retaining containment checks. Passing these tests does not certify
runsc's guest PID cap. To certify a PID event later, add a trusted host collector
with per-step cgroup identity, before/after `pids.events` snapshots, and handling
for cgroup disappearance; do not infer events from a dead sandbox or grant the
untrusted sandbox access to host cgroups.

To rerun the reported failures and then the entire suite on the VM (from the
repository root, with the existing test dependencies installed):

```sh
# Fail here if runsc is absent, rather than mistaking skipped tests for success.
docker info --format '{{json .Runtimes}}' | .venv/bin/python -c \
  'import json, sys; assert "runsc" in json.load(sys.stdin), "runsc is not registered"'
RUN_DOCKER_TESTS=1 .venv/bin/python -m pytest -m docker \
  -k 'process_exhaustion_is_contained or hostile_document_then_good_job' -v \
  -o junit_family=legacy --junitxml=gvisor-targeted.xml
RUN_DOCKER_TESTS=1 RUN_DOCKER_BUILD=0 .venv/bin/python -m pytest -q \
  -o junit_family=legacy --junitxml=gvisor-full.xml
```

The first pytest command runs both affected cases with both runtimes (four
cases), builds the images, and needs no inference key. Review JUnit evidence as
well as pass counts. Without Docker, run `.venv/bin/python -m pytest -m 'not docker'`;
`tests/test_runner_limits.py` replaces both Docker entry points, never executes
the supplied commands, and covers hostile-document → good-job evidence flow.

## Verify before the public demo

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.lock
.venv/bin/pip install --no-deps -e .
RUN_DOCKER_TESTS=1 .venv/bin/python -m pytest -m docker -v \
  -o junit_family=legacy --junitxml=docker-results.xml
curl -fsS https://your-domain/healthz
```

Run good → stale → hostile → good in the UI, selecting **Run audit** each time.
Confirm `/api/config` returns your public origin for all three demo URLs and
`ui_fixtures: false`. For each `/api/jobs/<id>` report check `fixture: null`,
`presentation.simulated: false`, nonzero `llm_calls`, the actual runtime, command
attempts, output and cleanup. Good should match its documented output; stale
must keep the old-filename failure even if a separate repair succeeds. Hostile
should report hidden injection, rejected `blocked.invalid` traffic, the root
write error and process/time limits from actual attempts. Inspect the extracted
steps if the model skips a command; skipped commands are not execution evidence.
The subsequent good run must have a new job/sandbox ID and successful cleanup.
Network events are collected from proxy logs at cleanup, not timestamped at the
instant of denial. A missing observation is not replaced with preview evidence.

A direct fixture request must return HTTP 403 in the public deployment:

```sh
curl -sS -o /dev/null -w '%{http_code}\n' https://your-domain/api/jobs \
  -H 'Content-Type: application/json' \
  -d '{"url":"https://example.org/quickstart","fixture":"hostile"}'
```

The controller fetches the demo document. Sandbox egress uses a fixed exact
hostname allowlist and denies private and controller IP addresses.

The integration suite builds the proxy and then the sandbox once per session,
creates and removes its own egress network, and tests runc plus registered runsc.
Missing runsc is reported as skipped; a broken registered runtime fails.
Set `RUN_DOCKER_BUILD=0` to reuse already built images on subsequent test runs.
Docker Engine 28+ and cgroup v2 are required. Without the Docker CLI the suite
is skipped; an unreachable daemon, build failure or missing image is an error.
The JUnit report includes runtime/image IDs, step evidence, job reports and cleanup
results. All model responses are fixtures; no Vultr key or inference call is needed.
Coverage includes a real denied domain (`example.com`), PyPI through the proxy,
direct/metadata egress, CPU loops, fork exhaustion, OOM, root deletion (also with
GNU rm's root guard disabled), and hostile → good bundled document jobs.
All dangerous commands run only through Docker. Host filesystem checks use a
temporary sentinel and verify the absence of bind mounts; they are not a proof
against every possible container escape.

Use a single Uvicorn worker. Active jobs/reports/SSE live in memory (1 hour,
maximum 200 reports); daily UTC LLM and hourly network/global job counters persist in
the `budgets` volume. A restart loses reports but does not reset budgets. The
timer removes managed resources older than ten minutes after crashes. Clients
see no raw IP logs; Caddy is the only trusted forwarded-IP source. The private
control subnet must not overlap the VM's existing networks.

Progress streams (SSE) are limited per job, per network and overall, and
openings are rate-limited per network and overall; a refused stream gets 429 and the UI falls
back to reading the report every 5 seconds. Each job's proxy also limits reply
size, request body size and download rate (`proxy/config.py`).

The public demo shares capacity across clients. Requests from many networks can
still use up the shared job and inference capacity; the limits bound cost, not
availability.

Capacity settings:

- `DOCSRUNNER_GLOBAL_JOBS_PER_HOUR`: maximum accepted jobs per UTC hour across all clients; default `30`, integer >= `1`.

The 300-second work deadline covers fetch/model/execution; bounded cleanup runs
after that deadline. Step timeout kills the entire sandbox, so remaining steps
are unsupported and no repair is run in a new sandbox. A repair never replaces
the original failed verdict. Shell cwd/environment do not persist between steps;
files in /work do. Commands needing `cd` must include it in the command itself.

## Boundaries and remaining limitations

- The proxy checks the exact CONNECT destination, TLS server name, HTTP Host
  and method. It allows GET and HEAD and permits POST only to GitHub's HTTPS
  `git-upload-pack` endpoint. Downloads and package install scripts remain
  untrusted. See the main README for client TLS compatibility limits.
- Docker's isolated internal bridge has no host bridge address. Only the job's
  proxy is attached; sandbox external DNS forwarding is disabled. Squid rejects
  private/link-local/metadata destinations, the controller origin's resolved IPs,
  and nonstandard ports; IPv6 is disabled in the container. Confirm
  direct Internet, host and other-job access are blocked on the actual VM.
- Proxy logs store denied domain names only, with bounded rotation. Audit evidence
  is a bounded sample; `audit_complete=false` means omissions are possible. Direct
  packets blocked by network isolation are not proxy denial events.
- Resource counters are read from cgroup v2; `metrics_available=false` means the
  complete counter set is unavailable or not trusted for this runtime. runsc
  explicitly reports `pids_unmetered` as described above. Timeout and Docker
  OOMKilled still supply evidence when available; do not infer OOM from exit
  code 137 alone.
- Public fetching supports bounded UTF-8 HTML/Markdown/text, strict robots.txt,
  at most four page redirects, no query strings/auth/login pages. GitHub rendered
  pages may be denied by robots; use a public raw document URL if permitted.
  Bundled demo URLs use these same HTTP checks and the configured public origin;
  localhost/private origins cannot run live demos. No JavaScript rendering or
  credentials are supported.
- Command and expected-output quotes are checked against source text, but semantic
  extraction can still be wrong. Reports expose the source quotes for inspection.
  Model-suggested repairs are advisory, policy-checked and limited to one attempt.
- The hackathon demo ran on one Vultr VM from 2026-11-03 to 2026-11-28; its saved job reports are in `docs/evidence/live-2026-11-03/` and `docs/evidence/video-run-2026-11-03/`. The current demo runs on AWS EC2 with the checks above; its reports are in `docs/evidence/aws-2026-11-28/`.

References: [Vultr inference API](https://api.vultrinference.com/docs/reference),
[Docker bridge gateway modes](https://docs.docker.com/engine/network/port-publishing/#gateway-modes),
[Squid http_access](https://www.squid-cache.org/Doc/config/http_access/).


## Portable inference and memory settings

All new environment variables are optional; unset or empty values keep the
code defaults: the Vultr URL and role models used during the hackathon, the
legacy credential names, JSON mode and memory limits. The current demo sets
`DOCSRUNNER_INFERENCE_BASE_URL=https://api.groq.com/openai/v1`,
`DOCSRUNNER_INFERENCE_MODEL=openai/gpt-oss-120b` and
`DOCSRUNNER_GUARD_MODEL=qwen/qwen3.8-27b`, with its key in `DOCSRUNNER_INFERENCE_KEY`.
The controller reads these through `.env` (`env_file` in Compose); never pass
inference credentials to the sandbox or proxy.

| Variable | Purpose and fallback when unset/empty |
| --- | --- |
| `DOCSRUNNER_INFERENCE_BASE_URL` | Main OpenAI-compatible endpoint for extraction, classification and diagnosis; falls back to `VULTR_INFERENCE_BASE_URL`, default `https://api.vultrinference.com/v1` |
| `DOCSRUNNER_INFERENCE_KEY` | Main credential; falls back to `VULTR_INFERENCE_KEY` (default empty) |
| `DOCSRUNNER_INFERENCE_MODEL` | Main model; falls back per role to `DOCSRUNNER_MODEL_EXTRACT` or `DOCSRUNNER_MODEL_PLAN` (default empty) |
| `DOCSRUNNER_GUARD_BASE_URL` | Injection detection endpoint; falls back to the resolved main endpoint |
| `DOCSRUNNER_GUARD_KEY` | Detection credential; falls back to the resolved main credential |
| `DOCSRUNNER_GUARD_MODEL` | Detection model; falls back to `DOCSRUNNER_INFERENCE_MODEL`, then legacy `DOCSRUNNER_MODEL_GUARD` (default empty) |
| `DOCSRUNNER_JSON_EXTRACT` | Send `response_format: {"type":"json_object"}` for extraction; default `true` |
| `DOCSRUNNER_JSON_CLASSIFY` | Same for classification (including repair checks); default `true` |
| `DOCSRUNNER_JSON_DIAGNOSE` | Same for diagnosis; default `true` |
| `DOCSRUNNER_JSON_GUARD` | Same for injection detection (including repairs); default `true` |
| `DOCSRUNNER_SANDBOX_MEMORY_MIB` | Sandbox memory and memory+swap limit in MiB; default `512`, integer >= `6` |
| `DOCSRUNNER_PROXY_MEMORY_MIB` | Proxy memory and memory+swap limit in MiB; default `128`, integer >= `6` |

New values take precedence independently for each field. When changing the
detection provider, configure its credential too; a blank key inherits the main
key. Setting only the main model applies it to every role unless the new guard
model overrides it. With no new model variables, the three legacy role model
settings keep their original behavior.

Inference URLs must use HTTPS, standard ports, no userinfo, query or fragment,
and a public destination. Local/private IP literals and local hostnames are
rejected during settings validation. DNS answers are checked on each request;
all must be public, and the connection is pinned to a checked IP with the
original Host and TLS SNI. Redirects and environment proxies are disabled.
Set a role's JSON flag to `false` for providers without JSON-mode support;
fence removal, strict schema validation and one malformed-answer retry still
apply. Provider rate/quota errors end the job with a fixed retry-later message,
without exposing the provider's response. The provider may have a shorter
rate window than a day; Docs Runner does not assume a reset timestamp.
Unexpected failures log the full traceback and exception chain, with all three
configured credential values redacted; API and UI error messages remain short.
Live report limits (and the UI sandbox limit) follow the memory settings.

For a 1 GiB VM, start with `DOCSRUNNER_SANDBOX_MEMORY_MIB=256` and `DOCSRUNNER_PROXY_MEMORY_MIB=64`, then measure peak RSS.
Leave room for the controller, Docker, Caddy and OS; two concurrent jobs can still exhaust 1 GiB, so submit one job at a time.
Use a Compose override to budget controller memory (its current limit is 1 GiB); container limits alone do not guarantee host capacity.
