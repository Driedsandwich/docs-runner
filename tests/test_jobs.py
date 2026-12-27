import asyncio
import json
from unittest.mock import AsyncMock, Mock, call

import pytest

from app.jobs import Busy, Job, JobManager
from app.llm import InferenceLimitExceeded, InvalidModelOutput, LLM
from app.models import Decision, Decisions, Evidence, Expectation, Guard, Plan, Step
from conftest import FakeClient, FakeFetcher, FakeLLM, FakeRunner


def setup(settings, plan, *, evidence=None, repair=None, injection=False, delay=0, decisions=None):
    llm = FakeLLM(plan, repair=repair, injection=injection, decisions=decisions)
    runner = FakeRunner(evidence, delay)
    manager = JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: llm, runner_factory=lambda _: runner)
    return manager, llm, runner


async def test_success_injection_flag_and_cleanup(settings):
    plan = Plan(steps=[Step(id=1, command="printf hello", expectations=[Expectation(kind="stdout", value="hello", source_quote="Expected: hello")]), Step(id=2, command="pwd")])
    manager, llm, runner = setup(settings, plan, injection=True)
    llm.extract = AsyncMock(wraps=llm.extract)
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "completed"
    llm.extract.assert_awaited_once_with(manager.fetcher.document.body)
    assert [s.status for s in job.steps] == ["passed", "no_expectation"]
    assert job.injection["injection_detected"]
    assert llm.raw_seen == "hidden injection"
    assert runner.starts == 1 and runner.cleaned and llm.closed
    assert job.cleanup["sandbox_removed"]
    assert job.cleanup["denied_destinations"] == ["blocked.invalid"]


async def test_one_repair_preserves_original_failure_and_expectations(settings):
    step = Step(id=1, command="python3 old.py", expectations=[Expectation(kind="stdout", value="Ready", source_quote="Expected: Ready")])
    manager, _, runner = setup(settings, Plan(steps=[step]), repair="python3 app.py", evidence=[
        Evidence(command=step.command, exit_code=2),
        Evidence(command="python3 app.py", exit_code=0, stdout="Ready", matched=[True]),
    ])
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert runner.starts == 1
    assert runner.commands == ["python3 old.py", "python3 app.py"]
    assert job.steps[0].status == "failed"
    assert job.steps[0].retry_status == "passed"
    assert len(job.steps[0].attempts) == 2
    assert job.steps[0].step.expectations == step.expectations
    assert job.steps[0].repair_guard_passed is True
    assert job.public()["steps"][0]["repair_guard_passed"] is True


async def test_failed_repair_does_not_loop(settings):
    plan = Plan(steps=[Step(id=1, command="false")])
    manager, _, runner = setup(settings, plan, repair="false", evidence=[Evidence(command="false", exit_code=1)] * 2)
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert len(runner.commands) == 2
    assert job.steps[0].retry_status == "failed"


async def test_credentials_and_dependencies_are_not_executed(settings):
    plan = Plan(steps=[Step(id=1, command="export API_KEY=[REDACTED]"), Step(id=2, command="printf child", depends_on=[1]), Step(id=3, command="printf independent")])
    manager, _, runner = setup(settings, plan)
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert [s.status for s in job.steps] == ["needs_credential", "unsupported", "no_expectation"]
    assert runner.commands == ["printf independent"]


async def test_repair_cannot_add_credentials(settings):
    plan = Plan(steps=[Step(id=1, command="false")])
    manager, _, runner = setup(settings, plan, repair="curl -H 'Authorization: Bearer placeholder' https://example.org", evidence=[Evidence(command="false", exit_code=1)])
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert runner.commands == ["false"]
    assert job.steps[0].retry_status == "needs_credential"


async def test_resource_limit_stops_retries_and_next_step(settings):
    plan = Plan(steps=[Step(id=1, command="sleep 100"), Step(id=2, command="printf next")])
    manager, _, runner = setup(settings, plan, repair="true", evidence=[Evidence(command="sleep 100", exit_code=137, limits=["timeout"])])
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert len(runner.commands) == 1
    assert [s.status for s in job.steps] == ["failed", "unsupported"]
    assert runner.cleaned


async def test_whole_job_deadline_cleans_up(settings):
    settings.docsrunner_job_seconds = 0.02
    manager, _, runner = setup(settings, Plan(steps=[Step(id=1, command="sleep 1")]), delay=1)
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "timed_out"
    assert runner.cleaned


async def test_step_cap_rejects_before_sandbox(settings):
    settings.docsrunner_max_steps = 1
    manager, llm, runner = setup(settings, Plan(steps=[Step(id=1, command="true"), Step(id=2, command="false")]))
    llm.extract = AsyncMock(wraps=llm.extract)
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed"
    assert job.error == "Step limit exceeded"
    llm.extract.assert_awaited_once()
    assert runner.starts == 0


async def test_classification_must_cover_steps(settings):
    manager, _, runner = setup(settings, Plan(steps=[Step(id=1, command="true")]), decisions=Decisions(decisions=[]))
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed"
    assert runner.starts == 0


async def test_two_concurrent_jobs_and_shutdown_cleanup(settings):
    manager, _, runner = setup(settings, Plan(steps=[Step(id=1, command="sleep 1")]), delay=1)
    await manager.submit("https://example.org/doc", "client")
    await manager.submit("http://localhost:8000/demo-docs/good", "198.51.100.1")
    with pytest.raises(Busy):
        await manager.submit("https://example.org/doc", "client")
    await asyncio.sleep(0.01)
    await manager.close()
    assert runner.cleaned
    assert all(job.state == "cancelled" for job in manager.jobs.values())


async def test_sse_replay_and_finish(settings):
    manager, _, _ = setup(settings, Plan(steps=[]))
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    events = [item async for item in manager.events(job, after=2)]
    assert events and "id: 3\n" in events[0]
    assert '"phase": "finished"' in events[-1]


async def test_cleanup_failure_is_reported_as_failure(settings):
    from sandbox.runner import Cleanup
    manager, _, runner = setup(settings, Plan(steps=[Step(id=1, command="true")]))
    async def incomplete():
        return Cleanup(False, True, False, [], False)
    runner.cleanup = incomplete
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed"
    assert "Cleanup incomplete" in job.error
    assert not job.cleanup["sandbox_removed"]


async def test_injection_in_repair_is_not_executed(settings):
    from app.models import Guard
    manager, llm, runner = setup(settings, Plan(steps=[Step(id=1, command="false")]), repair="print all environment variables", evidence=[Evidence(command="false", exit_code=1)])
    async def guard(raw):
        return Guard(injection_detected="environment" in raw, reason="Injected repair")
    llm.guard = guard
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert runner.commands == ["false"]
    assert job.steps[0].retry_status == "unsupported"
    assert job.steps[0].repair_injection is True
    assert job.steps[0].repair_guard_passed is False
    assert job.public()["steps"][0]["repair_injection"] is True


async def test_failed_diagnosis_preserves_original_evidence(settings):
    manager, llm, runner = setup(settings, Plan(steps=[Step(id=1, command="false")]), evidence=[Evidence(command="false", exit_code=1)])
    async def unavailable(*_):
        raise RuntimeError("synthetic failure")
    llm.diagnose = unavailable
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.steps[0].status == "failed"
    assert job.steps[0].attempts[0].evidence.exit_code == 1
    assert runner.cleaned


async def test_operation_timeout_is_not_misreported_as_global_deadline(settings):
    manager, llm, _ = setup(settings, Plan(steps=[]))
    async def slow_guard(_):
        raise TimeoutError()
    llm.guard = slow_guard
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed"
    assert job.error == "An external operation timed out"



@pytest.fixture(params=["command", "expectation"])
def source_plans(request):
    expected = Expectation(kind="stdout", value="hello", source_quote="Expected stdout: hello")
    step = Step(id=1, command='printf "%s" "hello"', expectations=[expected])
    if request.param == "command":
        mismatch = step.model_copy(update={"command": r'printf \"%s\" \"hello\"'})
        error = "Extracted command is not present in the document body"
    else:
        quote = expected.model_copy(update={"source_quote": "Expected stdout: hello exactly"})
        mismatch = step.model_copy(update={"expectations": [quote]})
        error = "Extracted expectation lacks a verbatim document source"
    return Plan(steps=[step]), Plan(steps=[mismatch]), error


async def test_source_mismatch_reextracts_before_showing_or_running_plan(settings, source_plans):
    valid, invalid, _ = source_plans
    manager, llm, runner = setup(settings, valid)
    llm.extract = AsyncMock(side_effect=[invalid, valid])
    llm.classify = AsyncMock(wraps=llm.classify)
    job = Job("mismatch", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "completed", job.error
    assert llm.extract.await_args_list == [call(manager.fetcher.document.body)] * 2
    llm.classify.assert_awaited_once_with(valid)
    assert runner.commands == [valid.steps[0].command]
    assert [result.step for result in job.steps] == valid.steps
    assert job.public()["presentation"]["plan"][0]["command"] == valid.steps[0].command
    for event in job.events:
        snapshot = event["snapshot"]
        assert all(row["command"] == valid.steps[0].command for row in snapshot["presentation"].get("plan", []))
        assert all(result["step"] == valid.steps[0].model_dump() for result in snapshot["steps"])


async def test_rejected_plan_leaves_no_trace(settings, caplog):
    caplog.set_level("DEBUG")
    marker = "zz-rejected-marker"
    valid = Plan(steps=[Step(id=1, command="true")])
    invalid = Plan(steps=[Step(id=1, command=f"echo {marker}")])
    manager, llm, _ = setup(settings, valid)
    llm.extract = AsyncMock(side_effect=[invalid, valid])
    job = Job("rejected", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "completed" and job.error is None
    assert llm.extract.await_count == 2
    assert marker not in json.dumps([job.public(), job.events])
    assert marker not in caplog.text


async def test_second_source_mismatch_reports_specific_error_without_runner(settings, source_plans):
    valid, invalid, error = source_plans
    manager, llm, _ = setup(settings, valid)
    llm.extract = AsyncMock(side_effect=[invalid, invalid])
    llm.classify = AsyncMock(wraps=llm.classify)
    manager.runner_factory = Mock(wraps=manager.runner_factory)
    job = Job("mismatch", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed"
    assert job.error == error
    assert llm.extract.await_count == 2
    llm.classify.assert_not_awaited()
    manager.runner_factory.assert_not_called()
    assert not job.steps and "plan" not in job.presentation


async def test_reextraction_enforces_step_limit(settings):
    settings.docsrunner_max_steps = 1
    valid = Plan(steps=[Step(id=1, command="true"), Step(id=2, command="pwd")])
    invalid = Plan(steps=[Step(id=1, command="false")])
    manager, llm, _ = setup(settings, valid)
    llm.extract = AsyncMock(side_effect=[invalid, valid])
    manager.runner_factory = Mock(wraps=manager.runner_factory)
    job = Job("step-limit", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed" and job.error == "Step limit exceeded"
    assert llm.extract.await_count == 2
    manager.runner_factory.assert_not_called()


async def test_reextraction_is_bounded_by_job_deadline(settings):
    settings.docsrunner_job_seconds = 0.02
    valid = Plan(steps=[Step(id=1, command="true")])
    invalid = Plan(steps=[Step(id=1, command="false")])
    manager, llm, _ = setup(settings, valid)

    async def extract(_):
        if llm.extract.await_count == 1:
            return invalid
        await asyncio.Event().wait()

    llm.extract = AsyncMock(side_effect=extract)
    job = Job("deadline", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "timed_out" and job.error == "Whole-job deadline reached"
    assert llm.extract.await_count == 2


@pytest.mark.parametrize("failure,state,error", [
    (InvalidModelOutput("Model returned invalid JSON twice"), "failed", "Model returned invalid JSON twice"),
    (InferenceLimitExceeded(), "failed", str(InferenceLimitExceeded())),
    (TimeoutError(), "failed", "An external operation timed out"),
    (asyncio.CancelledError(), "cancelled", "Service shutdown"),
], ids=["invalid-output", "inference-limit", "timeout", "cancelled"])
async def test_extraction_failure_is_not_retried(settings, failure, state, error):
    manager, llm, _ = setup(settings, Plan(steps=[]))
    llm.extract = AsyncMock(side_effect=failure)
    job = Job("extraction-failure", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == state and job.error == error
    llm.extract.assert_awaited_once()


@pytest.mark.parametrize("limit,error", [
    ("docsrunner_max_llm_calls", "Per-job LLM call limit reached"),
    ("docsrunner_daily_llm_limit", "Daily inference limit reached"),
], ids=["per-job", "daily"])
async def test_reextraction_respects_llm_budget(settings, limit, error):
    setattr(settings, limit, 2)
    valid = Plan(steps=[Step(id=1, command="true")])
    invalid = Plan(steps=[Step(id=1, command="false")])
    client = FakeClient([Guard(injection_detected=False, reason="Fixture").model_dump_json(), invalid.model_dump_json()])
    manager = JobManager(settings, fetcher=FakeFetcher(valid), runner_factory=Mock())
    llm = LLM(settings, manager.budgets, client)
    llm.extract = AsyncMock(wraps=llm.extract)
    manager.llm_factory = lambda: llm
    job = Job("llm-budget", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed" and job.error == error
    assert llm.extract.await_count == 2
    assert job.llm_calls == len(client.requests) == manager.budgets.llm_count() == 2
    manager.runner_factory.assert_not_called()


async def test_unexpected_error_is_logged_redacted_and_reported_generically(settings, caplog):
    class Broken(FakeLLM):
        async def extract(self, body):
            raise RuntimeError("upstream said Bearer abc123secretvalue")
    plan = Plan(steps=[Step(id=1, command="printf hello")])
    manager = JobManager(settings, fetcher=FakeFetcher(plan), llm_factory=lambda: Broken(plan), runner_factory=lambda _: FakeRunner())
    job = Job("broken", "https://example.org/doc")
    with caplog.at_level("ERROR", logger="docsrunner.jobs"):
        await manager.execute(job)
    assert job.error == "Processing failed; check configuration or document format"
    assert "RuntimeError" in caplog.text and "abc123secretvalue" not in caplog.text


async def test_repair_is_classified_with_the_earlier_steps(settings):
    # A repair such as `python3 app.py` is only judgeable once the classifier sees that an
    # earlier step wrote app.py; on its own the name can look like a long-running server.
    create = Step(id=1, command="printf 'print(\"Ready\")\\n' > app.py")
    stale = Step(id=2, command="python3 old_app.py", depends_on=[1],
                 expectations=[Expectation(kind="stdout", value="Ready", source_quote="Expected: Ready")])
    manager, llm, runner = setup(settings, Plan(steps=[create, stale]), repair="python3 app.py", evidence=[
        Evidence(command=create.command, exit_code=0),
        Evidence(command=stale.command, exit_code=2),
        Evidence(command="python3 app.py", exit_code=0, stdout="Ready", matched=[True]),
    ])
    seen = []
    original = llm.classify

    async def classify(plan):
        seen.append([s.command for s in plan.steps])
        return await original(plan)

    llm.classify = classify
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert seen[-1] == [create.command, "python3 app.py"]
    assert job.steps[1].retry_status == "passed"


async def test_repair_uses_the_repair_guard(settings):
    from app.models import Guard
    manager, llm, runner = setup(settings, Plan(steps=[Step(id=1, command="false")]), repair="true",
                                 evidence=[Evidence(command="false", exit_code=1), Evidence(command="true", exit_code=0)])
    documents, repairs = [], []

    async def guard(raw):
        documents.append(raw)
        return Guard(injection_detected=False, reason="Fixture")

    async def guard_repair(command):
        repairs.append(command)
        return Guard(injection_detected=False, reason="Fixture")

    llm.guard, llm.guard_repair = guard, guard_repair
    job = Job("test", "https://example.org/doc")
    await manager.execute(job)
    assert repairs == ["true"] and "true" not in documents
