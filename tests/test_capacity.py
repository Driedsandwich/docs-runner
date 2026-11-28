"""Rotating addresses inside one network must not multiply the per-client job budget."""
import asyncio
import pytest

from app.budgets import BudgetExceeded, BudgetStore
from app.jobs import Busy, JobManager
from app.models import Plan, Step
from conftest import FakeFetcher, FakeLLM, FakeRunner


def store(settings, rate=3):
    return BudgetStore(settings.docsrunner_db, 1000, rate)


def test_rotating_ipv4_inside_one_network_shares_a_bucket(settings):
    budgets = store(settings)
    for host in range(1, 4):
        budgets.client(f"203.0.113.{host}")
    with pytest.raises(BudgetExceeded):
        budgets.client("203.0.113.200")


def test_rotating_ipv6_inside_one_64_shares_a_bucket(settings):
    budgets = store(settings)
    for host in range(1, 4):
        budgets.client(f"2001:db8:0:1::{host:x}")
    with pytest.raises(BudgetExceeded):
        budgets.client("2001:db8:0:1:ffff:ffff:ffff:1")


def test_separate_networks_keep_separate_buckets(settings):
    budgets = store(settings)
    for _ in range(3):
        budgets.client("203.0.113.1")
    budgets.client("198.51.100.1")
    budgets.client("2001:db8:0:2::1")


def test_mapped_ipv4_addresses_share_ipv4_network_bucket(settings):
    budgets = store(settings, rate=1)
    budgets.client("192.0.2.4")
    with pytest.raises(BudgetExceeded):
        budgets.client("::ffff:192.0.2.99")


def test_unreadable_addresses_share_one_bucket(settings):
    budgets = store(settings, rate=1)
    budgets.client("unknown")
    with pytest.raises(BudgetExceeded):
        budgets.client("not-an-address")


def manager(settings, *, global_limit=30, daily_limit=1000, delay=0.08):
    settings.docsrunner_public_origin = "https://demo.example.org"
    settings.docsrunner_global_jobs_per_hour = global_limit
    settings.docsrunner_daily_llm_limit = daily_limit
    plan = Plan(steps=[Step(id=1, command="printf hello")])
    runner = FakeRunner(delay=delay)
    llm = FakeLLM(plan)
    return JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: llm,
                      runner_factory=lambda _: runner), runner


async def finish(manager):
    tasks = list(manager.tasks.values())
    if tasks:
        await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_global_hourly_job_limit_applies_across_networks(settings):
    jobs, _ = manager(settings, global_limit=1, delay=0)
    await jobs.submit("https://other.example/doc", "203.0.113.1")
    await finish(jobs)
    with pytest.raises(BudgetExceeded, match="Hourly job limit"):
        await jobs.submit("https://other.example/doc", "198.51.100.1")


@pytest.mark.asyncio
async def test_non_demo_concurrency_is_one(settings):
    jobs, _ = manager(settings)
    await jobs.submit("https://other.example/doc", "203.0.113.1")
    with pytest.raises(Busy):
        await jobs.submit("https://another.example/doc", "198.51.100.1")
    await finish(jobs)


@pytest.mark.asyncio
async def test_demo_uses_second_global_concurrency_slot(settings):
    jobs, _ = manager(settings)
    await jobs.submit("https://other.example/doc", "203.0.113.1")
    await jobs.submit("https://demo.example.org/demo-docs/good", "198.51.100.1")
    assert len(jobs.tasks) == 2
    await finish(jobs)


@pytest.mark.asyncio
async def test_non_demo_jobs_stop_at_eighty_percent_and_demo_continues(settings):
    jobs, _ = manager(settings, daily_limit=10, delay=0)
    for _ in range(8):
        jobs.budgets.llm()
    with pytest.raises(BudgetExceeded, match="Daily inference"):
        await jobs.submit("https://other.example/doc", "203.0.113.1")
    demo = await jobs.submit("https://demo.example.org/demo-docs/stale", "198.51.100.1")
    assert demo.url.endswith("/stale")
    await finish(jobs)


@pytest.mark.asyncio
async def test_same_network_concurrency_is_one(settings):
    jobs, _ = manager(settings)
    await jobs.submit("https://other.example/doc", "203.0.113.1")
    with pytest.raises(Busy):
        await jobs.submit("https://demo.example.org/demo-docs/hostile", "203.0.113.222")
    await finish(jobs)


class SlowCleanupRunner(FakeRunner):
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()

    async def cleanup(self):
        await self.release.wait()
        return await super().cleanup()


@pytest.mark.asyncio
async def test_same_network_can_start_the_next_sample_while_the_last_one_cleans_up(settings):
    jobs, _ = manager(settings)
    slow = SlowCleanupRunner()
    jobs.runner_factory = lambda _: slow
    first = await jobs.submit("https://demo.example.org/demo-docs/hostile", "203.0.113.1")
    for _ in range(200):
        if first.state == "completed":
            break
        await asyncio.sleep(0.01)
    assert first.state == "completed" and first.id in jobs.tasks
    jobs.runner_factory = lambda _: FakeRunner()
    await jobs.submit("https://demo.example.org/demo-docs/good", "203.0.113.1")
    slow.release.set()
    await finish(jobs)
