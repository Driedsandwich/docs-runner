import time

import httpx
import pytest

from app.jobs import Busy, Job, JobManager
from app.main import create_app


def running_job(manager, job_id):
    job = Job(job_id, "https://example.org/doc", state="running", phase="running")
    manager.jobs[job_id] = job
    return job


async def finished_job(manager, job_id):
    job = Job(job_id, "https://example.org/doc", state="completed")
    manager.jobs[job_id] = job
    await job.emit("finished")
    return job


def test_concurrent_streams_are_capped_per_job(settings):
    manager = JobManager(settings)
    job = running_job(manager, "a" * 32)
    tokens = [manager.open_stream(job, f"203.0.113.{n}") for n in range(settings.docsrunner_streams_per_job)]
    with pytest.raises(Busy):
        manager.open_stream(job, "198.51.100.7")
    manager.close_stream(tokens[0])
    manager.close_stream(tokens[0])  # Closing twice is harmless.
    manager.open_stream(job, "198.51.100.7")


def test_concurrent_streams_are_capped_per_network_across_jobs(settings):
    manager = JobManager(settings)
    jobs = [running_job(manager, f"{n:032x}") for n in range(settings.docsrunner_streams_per_network + 1)]
    # Rotating addresses inside one /24 does not add streams.
    for n, job in enumerate(jobs[:-1]):
        manager.open_stream(job, f"203.0.113.{n + 1}")
    with pytest.raises(Busy):
        manager.open_stream(jobs[-1], "203.0.113.200")
    manager.open_stream(jobs[-1], "198.51.100.7")


def test_concurrent_streams_are_capped_overall(settings):
    settings = settings.model_copy(update={"docsrunner_streams_total": 2})
    manager = JobManager(settings)
    jobs = [running_job(manager, f"{n:032x}") for n in range(3)]
    manager.open_stream(jobs[0], "203.0.113.1")
    manager.open_stream(jobs[1], "198.51.100.1")
    with pytest.raises(Busy):
        manager.open_stream(jobs[2], "192.0.2.1")


async def test_replays_are_rate_limited_per_network(settings):
    manager = JobManager(settings)
    job = await finished_job(manager, "b" * 32)
    for n in range(settings.docsrunner_stream_opens_per_minute):
        manager.close_stream(manager.open_stream(job, f"203.0.113.{n % 200 + 1}"))
    with pytest.raises(Busy):
        manager.open_stream(job, "203.0.113.250")
    manager.close_stream(manager.open_stream(job, "198.51.100.7"))


def test_stale_stream_tokens_expire(settings):
    manager = JobManager(settings)
    job = running_job(manager, "c" * 32)
    tokens = [manager.open_stream(job, "203.0.113.1") for _ in range(settings.docsrunner_streams_per_job)]
    for token in tokens:
        manager.streams[token]["opened_at"] = time.monotonic() - settings.docsrunner_job_seconds - 120
    manager.open_stream(job, "203.0.113.1")


async def test_events_endpoint_returns_429_and_releases_streams(settings):
    manager = JobManager(settings)
    app = create_app(settings, manager)
    async with app.router.lifespan_context(app):
        job = await finished_job(manager, "d" * 32)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            # More replays than the per-job concurrency cap: each finished stream must give its slot back.
            for _ in range(settings.docsrunner_stream_opens_per_minute):
                response = await client.get(f"/api/jobs/{job.id}/events")
                assert response.status_code == 200
                assert "finished" in response.text
            refused = await client.get(f"/api/jobs/{job.id}/events")
            assert refused.status_code == 429
            assert refused.headers["Retry-After"] == "60"
    assert manager.streams == {}


async def test_replays_are_rate_limited_overall(settings):
    settings = settings.model_copy(update={"docsrunner_stream_opens_total_per_minute": 5})
    manager = JobManager(settings)
    job = await finished_job(manager, "e" * 32)
    for n in range(5):
        manager.close_stream(manager.open_stream(job, f"192.0.{n}.1"))
    with pytest.raises(Busy):
        manager.open_stream(job, "198.51.100.7")
