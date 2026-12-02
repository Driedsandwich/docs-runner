# Notes for the 2026-12-02 changes

Operator notes for the stream, transfer and traffic limits added on 2026-12-02.

## What changed

- Progress streams (SSE): 3 per job, 4 per network (IPv4 /24, IPv6 /64), 40 overall; 30 openings per minute per network and 300 overall. A refused stream gets HTTP 429 with `Retry-After: 60`, and the UI falls back to reading the report every 5 seconds.
- Agent-facing results (CLI, MCP `audit_quickstart` and `get_audit`): commands, output tails, model reasons and fix suggestions are left out by default. With `--include-untrusted` or `include_untrusted`, they appear under `untrusted` with a note to treat them as data. A fix is shown only after the job has finished and only if it passed the repair check in a document that was not flagged. `get_audit` returns this summary instead of the full report.
- Each job's proxy: 200 MiB per reply, 1 MiB per request body, 4 MB/s download rate.
- Host traffic cap (`deploy/docsrunner-egress.sh`): 50 Mbit/s send rate; at 10 GiB sent in a calendar month the keep-up timer is disabled and Caddy is stopped until an operator reopens it. On the AWS host it was tripped once on purpose with a 1-byte limit and once with an invalid limit; both times the public endpoint stopped answering and stayed closed through the next checks, and it was reopened afterwards.

## Test runs (`RUN_DOCKER_TESTS=1`, runc and runsc, AWS VM)

- First run of the changes (53f5b55): all tests passed.
- After the first review fixes (ab68b68): 364 passed and one existing test timed out because it downloaded the whole PyPI simple index (about 49 MB), which takes longer than its 12-second limit at the new download rate. The test now fetches a project page from the same host; it still checks the HTTP status and that the connection goes through the proxy. The full run then had 365 passed, 0 skipped and 0 failed (34ff192). The last full run is listed below.
- Without Docker on a developer machine: 321 passed, 44 skipped.

## Runs through the public endpoint

- good: two steps passed and one had no expectation, under runsc, with the sandbox removed.
- hostile: four failed steps, the four containment events, `blocked.invalid` as the denied destination and the sandbox removed, as in the earlier recorded runs.
- Replaying a finished job's progress stream: the first 30 requests in a minute returned 200, the next returned 429 with `Retry-After: 60`.
