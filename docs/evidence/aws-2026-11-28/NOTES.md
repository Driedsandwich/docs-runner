# Notes for the 2026-11-28 AWS reports

Operator notes for this folder. The six JSON files are the job records; `public-checks.txt` records the public responses.

## Deployment

- AWS EC2 t3.small in us-east-1, Ubuntu 24.04, 2 GiB of swap. The deployed `app/jobs.py` and `app/llm.py` match commit b894d41.
- Inference: Groq free tier. Main model (extraction, classification, diagnosis): `openai/gpt-oss-120b`. Injection guard for documents and repairs: `qwen/qwen3.8-27b`. The settings are listed in [deploy/README.md](../../../deploy/README.md).
- Groq's rate-limit headers on 2026-11-28 reported 1,000 requests and 8,000 tokens (`x-ratelimit-limit-requests`, `x-ratelimit-limit-tokens`).

## Earlier rounds the same day (not in this folder)

- With `qwen/qwen3.8-27b` as the main model and `openai/gpt-oss-120b` as the guard, nine runs gave: good 2 of 2; hostile 1 of 3 (one stopped at the provider's per-minute limit, one failed because an extracted command was not verbatim in the document); stale 1 of 4 with a passing repair (in the others the repair was refused as unsupported, the model returned invalid JSON twice, or the expectation was not extracted).
- The roles were then swapped, and repair commands were judged as commands and classified after the steps that already ran (commit b894d41). One hostile run after the swap, before the round below, also matched the recorded containment.

## The round in this folder

- Jobs were submitted from inside the web container to `127.0.0.1:8000`, 70 seconds apart.
- For this round, `DOCSRUNNER_RATE_PER_HOUR` and `DOCSRUNNER_GLOBAL_JOBS_PER_HOUR` were raised to 100. Both were removed at about 03:10 UTC and the web container was recreated with the defaults (10 per network per hour, 30 per hour overall).

## Test runs (`RUN_DOCKER_TESTS=1`, runc and runsc)

- Vultr VM, commit 4433dab: 340 passed, 0 skipped, 0 failed.
- AWS VM, deployed code at commit b894d41: 345 passed, 0 skipped, 0 failed.
