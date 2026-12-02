import copy
import json

import httpx
import pytest
from pydantic import SecretStr

from app.agent_client import audit, summarize
from app.fetch import FetchError, extract_body
from app.jobs import Job, JobManager
from app.main import create_app
from app.models import Plan, Step
from conftest import FakeFetcher, FakeLLM, FakeRunner
from test_agent_client import JOB
from test_fetch import ScriptedFetcher


@pytest.mark.parametrize("markup", [
    '<div style="display: none"><span style="color: red">hidden</span></div>',
    '<div style="visibility:hidden"><span style="display:none"><b style="color:red">hidden</b></span></div>',
    '<nav><nav style="display:none">hidden</nav></nav>',
    '<div hidden><span hidden>hidden</span></div>',
])
def test_nested_removed_html_nodes_do_not_call_get_on_none(markup):
    assert extract_body('<main><pre>printf hello</pre>' + markup + '</main>', 'text/html') == 'printf hello'


@pytest.mark.parametrize("kind,raw", [("text/plain", ""), ("text/plain", " \n"), ("text/html", ""),
    ("text/html", '<main><div style="display:none"><span style="color:red">hidden</span></div></main>')])
async def test_empty_fetched_page_has_controlled_error(kind, raw):
    fetcher = ScriptedFetcher([(404, {}, ""), (200, {"content-type": kind}, raw)])
    with pytest.raises(FetchError, match="no readable content"):
        await fetcher.fetch("https://example.org/doc")


@pytest.mark.parametrize("attempts", [None, [], [None], [{}], [{"evidence": None}]])
def test_summary_null_steps_attempts_evidence_and_diagnosis(attempts):
    job = copy.deepcopy(JOB)
    job["steps"][0].update(step=None, diagnosis=None, attempts=attempts)
    job["steps"].append(None)
    job.update(injection=None, cleanup=None, presentation={"containment_events": [None]})
    result = summarize(job, "https://example.org")
    assert len(result["steps"]) == 1
    assert result["steps"][0]["exit_code"] is None
    assert result["steps"][0]["has_suggested_fix"] is False
    assert result["containment_events"] == []
    labelled = summarize(job, "https://example.org", include_untrusted=True)
    assert labelled["steps"][0]["untrusted"]["suggested_fix"] is None
    assert labelled["steps"][0]["untrusted"]["command"] is None


@pytest.mark.parametrize("steps", [None, []])
def test_summary_empty_steps_and_null_events(steps):
    result = summarize({"steps": steps, "presentation": {"containment_events": None}}, "https://example.org")
    assert result["steps"] == [] and result["containment_events"] == []
    assert summarize(None, "https://example.org") == {"error": "Invalid job response"}


@pytest.mark.parametrize("stage", ["refusal", "submit", "poll"])
async def test_null_api_objects_do_not_raise_attribute_error(stage):
    def handle(request):
        if stage == "refusal":
            return httpx.Response(429, content="null", headers={"content-type": "application/json"})
        if stage == "submit" or request.method == "GET":
            return httpx.Response(202 if request.method == "POST" else 200, content="null", headers={"content-type": "application/json"})
        return httpx.Response(202, json={"id": "abc"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result = await audit("https://example.org/doc", base="https://example.org", client=client, poll=0)
    assert result["error"] == ("Request refused" if stage == "refusal" else "Invalid job response")


async def test_full_traceback_is_logged_but_api_and_sse_stay_short_and_redacted(settings, caplog):
    settings.vultr_inference_key = SecretStr("old-private-value")
    settings.docsrunner_inference_key = SecretStr("main-private-value")
    settings.docsrunner_guard_key = SecretStr("guard-private-value")
    def inner_failure():
        try:
            raise ValueError("old-private-value main-private-value guard-private-value")
        except ValueError as exc:
            raise AttributeError("'NoneType' object has no attribute 'get' " + "x" * 700) from exc
    class Broken(FakeLLM):
        async def extract(self, body):
            inner_failure()
    plan = Plan(steps=[])
    manager = JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: Broken(plan))
    job = Job("traceback", "https://example.org/doc")
    manager.jobs[job.id] = job
    await manager.execute(job)
    assert "Traceback (most recent call last)" in caplog.text
    assert "inner_failure" in caplog.text and "ValueError" in caplog.text and "AttributeError" in caplog.text
    assert "x" * 700 in caplog.text  # No old 500-character truncation.
    assert not any(secret in caplog.text for secret in settings.inference_secrets)
    app = create_app(settings, manager)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            report = await client.get(f"/api/jobs/{job.id}")
            sse = await client.get(f"/api/jobs/{job.id}/events")
    assert report.json()["error"] == "Processing failed; check configuration or document format"
    assert "AttributeError" not in report.text + sse.text
    assert "Traceback" not in report.text + sse.text


async def test_new_secrets_redacted_from_fetch_api_and_sse(settings):
    settings.docsrunner_inference_key = SecretStr("main-private-value")
    settings.docsrunner_guard_key = SecretStr("guard-private-value")
    plan = Plan(steps=[])
    llm = FakeLLM(plan)
    manager = JobManager(settings, fetcher=FakeFetcher(plan, raw="main-private-value guard-private-value"), llm_factory=lambda: llm)
    job = Job("secrets", "https://example.org/doc")
    manager.jobs[job.id] = job
    await manager.execute(job)
    assert llm.raw_seen == "[REDACTED] [REDACTED]"
    job.error = "main-private-value guard-private-value"
    await job.emit("finished")
    app = create_app(settings, manager)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            report = await client.get(f"/api/jobs/{job.id}")
            sse = await client.get(f"/api/jobs/{job.id}/events")
    assert "main-private-value" not in report.text + sse.text
    assert "guard-private-value" not in report.text + sse.text


async def test_cleanup_exception_logs_traceback_and_preserves_short_error(settings, caplog):
    plan = Plan(steps=[Step(id=1, command="true")])
    runner = FakeRunner()
    async def broken_cleanup():
        raise AttributeError("cleanup detail")
    runner.cleanup = broken_cleanup
    manager = JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: FakeLLM(plan), runner_factory=lambda _: runner)
    job = Job("cleanup", "https://example.org/doc")
    await manager.execute(job)
    assert job.error == "Cleanup could not be verified"
    assert "broken_cleanup" in caplog.text and "Traceback" in caplog.text


@pytest.mark.parametrize("sandbox,proxy", [(512, 128), (256, 64)])
async def test_job_reports_configured_memory_to_ui(settings, sandbox, proxy):
    settings.docsrunner_sandbox_memory_mib = sandbox
    settings.docsrunner_proxy_memory_mib = proxy
    plan = Plan(steps=[])
    manager = JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: FakeLLM(plan))
    job = Job("limits", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "completed"
    assert job.public()["presentation"]["limits"]["memory_mib"] == sandbox
    assert job.public()["presentation"]["limits"]["proxy_memory_mib"] == proxy
