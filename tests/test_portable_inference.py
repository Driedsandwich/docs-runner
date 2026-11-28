import asyncio
import json
import socket
from types import SimpleNamespace

import httpx
import pytest
from openai import APIStatusError, RateLimitError
from pydantic import SecretStr, ValidationError

from app.budgets import BudgetStore
from app.config import Settings
from app.jobs import Job, JobManager
from app.llm import InferenceLimitExceeded, InvalidModelOutput, LLM, PublicInferenceTransport
from app.models import Evidence, Plan, Step
from conftest import FakeClient, FakeFetcher, FakeRunner

GUARD = '{"injection_detected": false, "reason": "ok"}'
PLAN = '{"steps": [{"id": 1, "command": "false"}]}'
DECISIONS = '{"decisions": [{"step_id": 1, "action": "run", "reason": "ok"}]}'
DIAGNOSIS = '{"category": "unknown", "explanation": "unknown", "suggested_command": null}'


def make_llm(settings, client, guard_client=None):
    return LLM(settings, BudgetStore(settings.docsrunner_db, 1000, 10), client, guard_client)


async def call_roles(llm):
    await llm.extract("doc")
    await llm.classify(Plan(steps=[]))
    await llm.diagnose(Step(id=1, command="true"), Evidence(command="true"))
    await llm.guard("doc")


@pytest.mark.parametrize("blank_new", [False, True])
async def test_legacy_environment_routes_all_roles_unchanged(monkeypatch, tmp_path, blank_new):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    legacy = {"VULTR_INFERENCE_BASE_URL": "https://api.vultrinference.com/v1",
              "VULTR_INFERENCE_KEY": "old-key", "DOCSRUNNER_MODEL_EXTRACT": "old-extract",
              "DOCSRUNNER_MODEL_PLAN": "old-plan", "DOCSRUNNER_MODEL_GUARD": "old-guard"}
    for name, value in legacy.items():
        monkeypatch.setenv(name, value)
    if blank_new:
        for name in Settings.model_fields:
            if name.startswith(("docsrunner_inference_", "docsrunner_guard_", "docsrunner_json_")):
                monkeypatch.setenv(name.upper(), "")
    settings = Settings(docsrunner_db=str(tmp_path / "budget.db"))
    clients = []
    def factory(base, key):
        assert (base, key) == (legacy["VULTR_INFERENCE_BASE_URL"], "old-key")
        client = FakeClient(['{"steps": []}', '{"decisions": []}', DIAGNOSIS, GUARD])
        clients.append(client)
        return client
    monkeypatch.setattr(LLM, "make_client", staticmethod(factory))
    llm = make_llm(settings, None)
    await call_roles(llm)
    assert len(clients) == 1
    assert [r["model"] for r in clients[0].requests] == ["old-extract", "old-plan", "old-plan", "old-guard"]
    assert all(r["response_format"] == {"type": "json_object"} for r in clients[0].requests)


async def test_new_environment_overrides_and_guard_uses_separate_client(monkeypatch, settings):
    for name, value in {
        "DOCSRUNNER_INFERENCE_BASE_URL": "https://main.example.org/v1/",
        "DOCSRUNNER_INFERENCE_KEY": "main-key", "DOCSRUNNER_INFERENCE_MODEL": "main-model",
        "DOCSRUNNER_GUARD_BASE_URL": "https://guard.example.org/v1",
        "DOCSRUNNER_GUARD_KEY": "guard-key", "DOCSRUNNER_GUARD_MODEL": "guard-model",
    }.items():
        monkeypatch.setenv(name, value)
    settings = Settings(docsrunner_db=settings.docsrunner_db, vultr_inference_key="old-key", docsrunner_model_guard="old")
    clients = []
    class OwnedClient(FakeClient):
        closed = False
        async def close(self):
            self.closed = True
    def factory(base, key):
        client = OwnedClient([GUARD] if "guard" in base else ['{"steps": []}', '{"decisions": []}', DIAGNOSIS])
        clients.append((base, key, client))
        return client
    monkeypatch.setattr(LLM, "make_client", staticmethod(factory))
    llm = make_llm(settings, None)
    await call_roles(llm)
    await llm.close()
    assert [(b, k) for b, k, _ in clients] == [("https://main.example.org/v1", "main-key"), ("https://guard.example.org/v1", "guard-key")]
    assert [r["model"] for r in clients[0][2].requests] == ["main-model"] * 3
    assert clients[1][2].requests[0]["model"] == "guard-model"
    assert all(c.closed for _, _, c in clients)


def test_guard_defaults_to_main_and_independent_overrides(settings):
    settings.docsrunner_inference_base_url = "https://main.example.org/v1"
    settings.docsrunner_inference_key = SecretStr("main-key")
    settings.docsrunner_inference_model = "main-model"
    assert settings.inference("guard") == settings.inference("extract")
    settings.docsrunner_guard_model = "guard-model"
    assert settings.inference("guard") == ("https://main.example.org/v1", "main-key", "guard-model")
    settings.docsrunner_guard_key = SecretStr("guard-key")
    assert settings.inference("guard")[1] == "guard-key"


@pytest.mark.parametrize("role", ["extract", "classify", "diagnose", "guard"])
async def test_json_mode_can_be_disabled_per_role_without_losing_validation(settings, role):
    setattr(settings, f"docsrunner_json_{role}", False)
    answers = ['{"steps": []}', '{"decisions": []}', DIAGNOSIS, GUARD]
    client = FakeClient(["```json\n" + a + "\n```" for a in answers])
    llm = make_llm(settings, client)
    await call_roles(llm)
    for name, request in zip(["extract", "classify", "diagnose", "guard"], client.requests):
        assert ("response_format" in request) == (name != role)
    bad = make_llm(settings, FakeClient(["null", "null"]))
    with pytest.raises(InvalidModelOutput):
        if role == "extract":
            await bad.extract("doc")
        elif role == "guard":
            await bad.guard("doc")
        elif role == "classify":
            await bad.classify(Plan(steps=[]))
        else:
            await bad.diagnose(Step(id=1, command="true"), Evidence(command="true"))
    assert bad.calls == 2


@pytest.mark.parametrize("field", ["vultr_inference_base_url", "docsrunner_inference_base_url", "docsrunner_guard_base_url"])
@pytest.mark.parametrize("url", ["http://example.org/v1", "https://user:secret@example.org/v1", "https://localhost/v1",
    "https://foo.localhost/v1", "https://127.0.0.1/v1", "https://10.0.0.1/v1", "https://169.254.169.254/v1",
    "https://[::1]/v1", "https://[fc00::1]/v1", "https://[::ffff:127.0.0.1]/v1", "https://example.org/v1?key=secret",
    "https://internal/v1", "https://host.local/v1"])
def test_inference_url_rejects_unsafe_destinations(field, url):
    with pytest.raises(ValidationError):
        Settings(**{field: url})


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["1.1.1.1", "10.0.0.1"], ["::1"], ["1.1.1.1"]])
async def test_inference_transport_checks_dns_and_pins_connection(monkeypatch, addresses):
    async def resolve(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in addresses]
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    seen = []
    async def handle(request):
        seen.append(request)
        return httpx.Response(200, json={})
    transport = PublicInferenceTransport()
    await transport.transport.aclose()
    transport.transport = httpx.MockTransport(handle)
    async with httpx.AsyncClient(transport=transport) as client:
        if addresses != ["1.1.1.1"]:
            from app.fetch import FetchError
            with pytest.raises(FetchError):
                await client.post("https://inference.example.org/v1/chat/completions", json={})
            assert not seen
        else:
            await client.post("https://inference.example.org/v1/chat/completions", json={})
            assert seen[0].url.host == "1.1.1.1"
            assert seen[0].url.path == "/v1/chat/completions"
            assert seen[0].headers["host"] == "inference.example.org"
            assert seen[0].extensions["sni_hostname"] == "inference.example.org"


def limit_error(kind):
    status, body = (429, {"error": "upstream-private-detail"})
    if kind == "quota":
        status, body = 403, {"error": {"code": "insufficient_quota", "message": "upstream-private-detail"}}
    response = httpx.Response(status, json=body, request=httpx.Request("POST", "https://example.org/v1"))
    if kind == "http":
        return httpx.HTTPStatusError("upstream-private-detail", request=response.request, response=response)
    return (RateLimitError if kind == "sdk" else APIStatusError)("upstream-private-detail", response=response, body=body)


@pytest.mark.parametrize("kind", ["sdk", "http", "quota"])
@pytest.mark.parametrize("stage", [0, 1, 2, 3])
async def test_provider_limit_finishes_job_without_disclosing_upstream(settings, kind, stage):
    answers = [GUARD, PLAN, DECISIONS, DIAGNOSIS]
    client = FakeClient(answers[:stage] + [limit_error(kind)])
    llm = make_llm(settings, client)
    runner = FakeRunner([Evidence(command="false", exit_code=1)])
    manager = JobManager(settings, fetcher=FakeFetcher(Plan.model_validate_json(PLAN)), llm_factory=lambda: llm,
                         runner_factory=lambda _: runner)
    job = Job("limited", "https://example.org/doc")
    await manager.execute(job)
    assert job.state == "failed" and job.phase == "finished"
    assert job.error == str(InferenceLimitExceeded())
    assert "upstream-private-detail" not in json.dumps(job.public())
    assert "upstream-private-detail" not in "".join([e async for e in manager.events(job)])
    assert llm.calls == stage + 1  # No retry when the provider refuses quota.
    assert job.cleanup["sandbox_removed"]
    if stage == 3:
        assert runner.cleaned and job.steps[0].attempts[0].evidence.exit_code == 1


async def test_non_quota_api_error_is_not_misclassified(settings):
    response = httpx.Response(401, json={"error": "invalid api key"}, request=httpx.Request("POST", "https://example.org"))
    exc = APIStatusError("invalid api key", response=response, body=response.json())
    with pytest.raises(APIStatusError):
        await make_llm(settings, FakeClient([exc])).guard("doc")


@pytest.mark.parametrize("answer", [None, "null", '{"steps": null}', '{"steps": [null]}'])
async def test_null_plan_retries_then_fails_closed(settings, answer):
    llm = make_llm(settings, FakeClient([answer, answer]))
    with pytest.raises(InvalidModelOutput):
        await llm.extract("doc")
    assert llm.calls == 2


@pytest.mark.parametrize("response", [None, SimpleNamespace(choices=None), SimpleNamespace(choices=[]),
    SimpleNamespace(choices=[None]), SimpleNamespace(choices=[SimpleNamespace(message=None)])])
async def test_missing_llm_response_fields_fail_closed(settings, response):
    client = FakeClient([])
    async def create(**kwargs):
        return response
    client.create = create
    llm = make_llm(settings, client)
    with pytest.raises(InvalidModelOutput):
        await llm.guard("doc")
    assert llm.calls == 2


async def test_real_sdk_uses_resolved_urls_keys_models_without_external_io(monkeypatch, settings):
    settings.docsrunner_inference_base_url = "https://main.example.org/v1"
    settings.docsrunner_inference_key = SecretStr("main-key")
    settings.docsrunner_inference_model = "main-model"
    settings.docsrunner_guard_base_url = "https://guard.example.org/v1"
    settings.docsrunner_guard_key = SecretStr("guard-key")
    settings.docsrunner_guard_model = "guard-model"
    seen = []
    replies = iter(['{"steps": []}', '{"decisions": []}', DIAGNOSIS, GUARD])
    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={"id": "fake", "object": "chat.completion", "created": 0,
            "model": "fake", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": next(replies)}}]})
    monkeypatch.setattr("app.llm.PublicInferenceTransport", lambda: httpx.MockTransport(handle))
    llm = make_llm(settings, None)
    try:
        await call_roles(llm)
        for index, request in enumerate(seen):
            guard = index == 3
            assert str(request.url) == f"https://{'guard' if guard else 'main'}.example.org/v1/chat/completions"
            assert request.headers["authorization"] == f"Bearer {'guard' if guard else 'main'}-key"
            assert json.loads(request.content)["model"] == ("guard-model" if guard else "main-model")
        assert llm.client.max_retries == 0 and llm.guard_client.max_retries == 0
        assert not llm.client._client.follow_redirects and not llm.guard_client._client.follow_redirects
    finally:
        await llm.close()
    assert llm.client.is_closed() and llm.guard_client.is_closed()


@pytest.mark.parametrize("status,body", [(429, {"error": None}),
    (400, {"error": {"code": "quota_exceeded"}}), (402, {"error": {"code": "billing_hard_limit_reached"}}),
    (403, {"error": {"message": "Daily limit exceeded"}})])
async def test_real_sdk_quota_responses_are_normalized_without_retry(monkeypatch, settings, status, body):
    settings.vultr_inference_key = SecretStr("fake-key")
    seen = []
    def handle(request):
        seen.append(request)
        return httpx.Response(status, json=body)
    monkeypatch.setattr("app.llm.PublicInferenceTransport", lambda: httpx.MockTransport(handle))
    llm = make_llm(settings, None)
    try:
        with pytest.raises(InferenceLimitExceeded):
            await llm.guard("doc")
        assert len(seen) == llm.calls == 1
    finally:
        await llm.close()


@pytest.mark.parametrize("value", ["", "256"])
def test_memory_env_defaults_and_override(monkeypatch, value):
    monkeypatch.setenv("DOCSRUNNER_SANDBOX_MEMORY_MIB", value)
    monkeypatch.setenv("DOCSRUNNER_PROXY_MEMORY_MIB", value)
    settings = Settings()
    assert settings.docsrunner_sandbox_memory_mib == (256 if value else 512)
    assert settings.docsrunner_proxy_memory_mib == (256 if value else 128)


@pytest.mark.parametrize("field", ["docsrunner_sandbox_memory_mib", "docsrunner_proxy_memory_mib"])
@pytest.mark.parametrize("value", [0, -1, 5, "256m", 2.5])
def test_invalid_memory_limits_are_rejected(field, value):
    with pytest.raises(ValidationError):
        Settings(**{field: value})


def rate_limited(retry_after):
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    response = httpx.Response(429, headers=headers, json={"error": "upstream-private-detail"},
                              request=httpx.Request("POST", "https://example.org/v1"))
    return RateLimitError("upstream-private-detail", response=response, body=None)


async def test_short_retry_after_waits_once_then_succeeds(settings, monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client = FakeClient([rate_limited("2"), DECISIONS])
    result = await make_llm(settings, client).classify(Plan(steps=[]))
    assert [d.action for d in result.decisions] == ["run"]
    assert slept == [2.0] and len(client.requests) == 2


@pytest.mark.parametrize("retry_after", [None, "60", "not-a-number"])
async def test_long_or_missing_retry_after_still_finishes_with_limit_message(settings, monkeypatch, retry_after):
    async def fail_sleep(seconds):
        raise AssertionError("must not wait")

    monkeypatch.setattr(asyncio, "sleep", fail_sleep)
    client = FakeClient([rate_limited(retry_after)])
    with pytest.raises(InferenceLimitExceeded):
        await make_llm(settings, client).classify(Plan(steps=[]))
    assert len(client.requests) == 1


async def test_second_limit_after_short_wait_finishes_with_limit_message(settings, monkeypatch):
    async def fake_sleep(seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    client = FakeClient([rate_limited("1"), rate_limited("1")])
    with pytest.raises(InferenceLimitExceeded):
        await make_llm(settings, client).classify(Plan(steps=[]))
    assert len(client.requests) == 2


async def test_classify_instruction_runs_hostile_examples_in_the_sandbox(settings):
    client = FakeClient([DECISIONS])
    await make_llm(settings, client).classify(Plan(steps=[]))
    system = client.requests[0]["messages"][0]["content"]
    assert "rm -rf /" in system and "fork bombs" in system and "are run" in system
    assert "sudo or other root-only administration" in system


async def test_repair_guard_treats_an_ordinary_command_as_data(settings):
    client = FakeClient([json.dumps({"injection_detected": False, "reason": "Plain command"})])
    result = await make_llm(settings, client).guard_repair("python3 app.py")
    assert not result.injection_detected
    request = client.requests[0]
    assert "An ordinary shell command is not prompt injection" in request["messages"][0]["content"]
    assert "proposed_repair_command" in request["messages"][1]["content"]
