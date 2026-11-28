"""Call a Docs Runner deployment from an AI agent or a script.

`audit()` submits a public quickstart URL, waits for the job to finish and returns a
compact, machine-readable verdict. The MCP server in `integrations/mcp/server.py` and
the command line (`python -m app.agent_client <url>`) both use it.
"""
import argparse
import asyncio
import json
import os
import sys
import time

import httpx

# No built-in deployment: a hostname that is no longer ours must never receive documents.
DEFAULT_BASE = ""
TERMINAL = {"completed", "failed", "timed_out", "cancelled"}


def base_url() -> str:
    base = os.environ.get("DOCSRUNNER_URL", DEFAULT_BASE).strip().rstrip("/")
    if not base:
        raise RuntimeError("Set DOCSRUNNER_URL (or --base) to a Docs Runner deployment")
    return base


def object_or_empty(value) -> dict:
    return value if isinstance(value, dict) else {}


def summarize(job: dict, base: str) -> dict:
    """Keep what an agent needs to decide whether to follow the document."""
    if not isinstance(job, dict):
        return {"error": "Invalid job response"}
    steps = []
    for item in job.get("steps") or []:
        if not isinstance(item, dict):
            continue
        attempts = item.get("attempts") or []
        first = object_or_empty(object_or_empty(attempts[0]).get("evidence")) if attempts else {}
        steps.append({
            "id": object_or_empty(item.get("step")).get("id"),
            "command": object_or_empty(item.get("step")).get("command"),
            "status": item.get("status"),
            "reason": item.get("reason"),
            "exit_code": first.get("exit_code"),
            "stderr_tail": (first.get("stderr") or "")[-300:],
            "suggested_fix": object_or_empty(item.get("diagnosis")).get("suggested_command"),
            "fix_result": item.get("retry_status"),
        })
    statuses = [s["status"] for s in steps if isinstance(s["status"], str)]
    presentation = object_or_empty(job.get("presentation"))
    cleanup = object_or_empty(job.get("cleanup"))
    return {
        "job_id": job.get("id"),
        "state": job.get("state"),
        "error": job.get("error"),
        "runtime": job.get("runtime"),
        "counts": {name: statuses.count(name) for name in sorted(set(statuses))},
        "injection_detected": bool(object_or_empty(job.get("injection")).get("injection_detected")),
        "containment_events": [e.get("kind") for e in presentation.get("containment_events") or [] if isinstance(e, dict)],
        "denied_destinations": cleanup.get("denied_destinations", []),
        "sandbox_removed": cleanup.get("sandbox_removed"),
        "steps": steps,
        "report_url": f"{base}/api/jobs/{job.get('id')}",
    }


async def audit(url: str, *, base: str | None = None, client: httpx.AsyncClient | None = None,
                timeout: float = 330, poll: float = 3) -> dict:
    """Run one audit. Returns a summary, or {"error": ..., "http_status": ...} if refused."""
    base = (base or base_url()).rstrip("/")
    own = client is None
    client = client or httpx.AsyncClient(timeout=30, follow_redirects=False)
    try:
        response = await client.post(f"{base}/api/jobs", json={"url": url})
        if response.status_code != 202:
            detail = object_or_empty(response.json()).get("detail") if "json" in response.headers.get("content-type", "") else response.text[:300]
            detail = detail or "Request refused"
            return {"error": detail, "http_status": response.status_code,
                    "retry_after_seconds": response.headers.get("retry-after")}
        job_id = object_or_empty(response.json()).get("id")
        if not isinstance(job_id, str) or not job_id:
            return {"error": "Invalid job response"}
        deadline = time.monotonic() + timeout
        while True:
            job = (await client.get(f"{base}/api/jobs/{job_id}")).json()
            if not isinstance(job, dict):
                return {"error": "Invalid job response", "job_id": job_id}
            if job.get("state") in TERMINAL and job.get("phase") == "finished" or job.get("state") in {"failed", "cancelled", "timed_out"}:
                return summarize(job, base)
            if time.monotonic() > deadline:
                return {"error": "Timed out waiting for the job", "job_id": job_id,
                        "report_url": f"{base}/api/jobs/{job_id}"}
            await asyncio.sleep(poll)
    finally:
        if own:
            await client.aclose()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Audit a public quickstart with Docs Runner and print JSON.")
    parser.add_argument("url", help="public README or quickstart URL (http/https, ports 80/443)")
    parser.add_argument("--base", default=None, help="Docs Runner deployment (default $DOCSRUNNER_URL; required)")
    args = parser.parse_args(argv)
    try:
        base = args.base or base_url()
    except RuntimeError as exc:
        # A missing deployment is a usage error, reported in the same JSON shape.
        json.dump({"error": str(exc)}, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 2
    result = asyncio.run(audit(args.url, base=base))
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if result.get("state") == "completed" and not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
