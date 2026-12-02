import base64
import json

import pytest

from proxy.config import DEFAULT_DOMAINS, complete_audit, denied_hosts, render
from sandbox.runner import Capture, DockerRunner, SandboxError


def test_output_tail_is_bounded_and_matches_across_chunks():
    capture = Capture(["hello world"])
    capture.feed(b"hello ")
    capture.feed(b"world" + b"x" * 10000)
    assert capture.matches == [True]
    assert len(capture.tail) == 4096
    assert "hello" not in capture.text()


def test_multibyte_tail_is_within_byte_limit():
    capture = Capture()
    capture.feed(("語" * 5000).encode())
    assert len(capture.text().encode()) <= 4096


def test_proxy_domains_are_exact_and_deny_private_first():
    config = render()
    allowed = next(line for line in config.splitlines() if line.startswith("acl allowed "))
    assert allowed.split() == ["acl", "allowed", "dstdomain", "-n", *sorted(DEFAULT_DOMAINS)]
    assert "docs.example.org" not in config
    assert "http_access deny nonpublic" in config
    assert "ssl_bump peek bump_step1 allowed ssl_ports !controller_dst !nonpublic" in config
    assert config.index("http_access deny nonpublic") < config.index("http_access allow bumped safe_method")
    assert "169.254.0.0/16" in config and "fc00::/7" in config


def test_proxy_bumps_tls_and_checks_inner_requests():
    lines = render().splitlines()
    assert next(line for line in lines if line.startswith("http_port ")).split()[2] == "ssl-bump"
    assert [line for line in lines if line.startswith("ssl_bump ")] == [
        "ssl_bump peek bump_step1 allowed ssl_ports !controller_dst !nonpublic",
        "ssl_bump bump bump_step2 matching_sni mark_bumped",
        "ssl_bump terminate mark_tls_denied",
    ]
    assert "on_unsupported_protocol respond all" in lines
    assert "logformat denial DENIED %sn %Ss %>rd" in lines
    assert lines.index("http_access deny connect bumped") < lines.index("http_access allow connect")
    assert [line for line in lines if line.startswith("http_access allow bumped ")] == [
        "http_access allow bumped safe_method matching_https_host",
        "http_access allow bumped post github matching_https_host git_upload_pack",
    ]


def test_proxy_bounds_what_one_job_can_transfer():
    from proxy import config
    lines = render().splitlines()
    assert f"reply_body_max_size {config.REPLY_MAX_KB} KB" in lines
    assert f"request_body_max_size {config.REQUEST_MAX_KB} KB" in lines
    assert config.REPLY_MAX_KB <= 200 * 1024 and config.REQUEST_MAX_KB <= 1024
    pools = [line for line in lines if line.startswith("delay_")]
    rate = config.RATE_BYTES_PER_SECOND
    assert pools == ["delay_pools 1", "delay_class 1 1", f"delay_parameters 1 {rate}/{rate}", "delay_access 1 allow all"]
    assert 0 < rate <= 4_000_000


@pytest.mark.parametrize("address", [
    "93.184.216.34\nhttp_access allow all",
    "*.example.org", "127.0.0.1 93.184.216.34", "localhost", "93.184.216.34:443",
])
def test_proxy_configuration_injection_is_rejected(address):
    with pytest.raises(ValueError):
        render(controller_ips=[address])


def test_denials_expose_only_destinations():
    log = (
        "DENIED 1 TCP_DENIED blocked.invalid\n"
        "DENIED 2 TCP_DENIED blocked.invalid\n"
        "DENIED 3 TCP_DENIED https://bad.invalid/?token=secret\n"
        "DENIED 4 NONE_NONE tunnel.example.org\n"
        "DENIED 5 NONE_NONE -\n"
    )
    assert denied_hosts(log) == ["blocked.invalid", "tunnel.example.org"]


def test_rotated_denial_logs_do_not_claim_complete_audit():
    assert complete_audit("DENIED 1 TCP_DENIED blocked.invalid\n")
    assert complete_audit("Squid startup diagnostic\nDENIED 0 NONE_NONE blocked.invalid\n")
    assert not complete_audit("DENIED 50000 TCP_DENIED blocked.invalid\n")
    assert not complete_audit("")


def test_proxy_also_denies_controller_public_ip():
    config = render(controller_ips=["93.184.216.34"])
    assert "acl controller_dst dst 93.184.216.34" in config
    assert config.index("http_access deny controller_dst") < config.index("http_access allow bumped safe_method")


@pytest.mark.parametrize("runtimes,expected", [({"runc": {}}, "runc"), ({"runc": {}, "runsc": {}}, "runsc")])
@pytest.mark.parametrize("sandbox_memory,proxy_memory", [(512, 128), (256, 64)])
async def test_container_contract(monkeypatch, settings, runtimes, expected, sandbox_memory, proxy_memory):
    settings.docsrunner_sandbox_memory_mib = sandbox_memory
    settings.docsrunner_proxy_memory_mib = proxy_memory
    calls = []
    async def fake_docker(*args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == "version":
            return b'{"Version":"28.0.1"}'
        if args[0] == "info":
            return json.dumps(runtimes).encode()
        if args[0] == "inspect":
            return b"172.30.0.2\n"
        return b""
    monkeypatch.setattr("sandbox.runner.docker", fake_docker)
    runner = DockerRunner("test", settings)
    await runner.start()
    create = next(args for args, _ in calls if args[:3] == ("create", "--name", runner.name))
    assert "egress:172.30.0.2" in create
    for option in ("--read-only", "--cap-drop", "--security-opt", "--memory", "--memory-swap", "--pids-limit", "--cpus", "--tmpfs", "--user", "--dns", "--add-host"):
        assert option in create
    assert "128" in create and "65532:65532" in create
    proxy_create = next(args for args, _ in calls if args[:3] == ("create", "--name", runner.proxy))
    assert proxy_create[-2] == settings.docsrunner_proxy_image
    config = base64.b64decode(proxy_create[-1]).decode()
    assert "http_port 3128 ssl-bump" in config
    assert "example.org" not in config
    for args, memory in ((create, sandbox_memory), (proxy_create, proxy_memory)):
        assert args[args.index("--memory") + 1] == f"{memory}m"
        assert args[args.index("--memory-swap") + 1] == f"{memory}m"
    assert "--env" not in create and "--volume" not in create and "--privileged" not in create
    assert "--publish" not in create and "--network=host" not in create
    assert runner.runtime == expected
    net = calls[2][0]
    assert "--internal" in net and "com.docker.network.bridge.gateway_mode_ipv4=isolated" in net
    assert "--network-alias" in next(args for args, _ in calls if args[:3] == ("create", "--name", runner.proxy))
    cleanup = await runner.cleanup()
    assert cleanup.sandbox_removed and cleanup.proxy_removed and cleanup.network_removed


async def test_old_docker_fails_closed(monkeypatch, settings):
    async def fake(*args, **kwargs):
        return b'{"Version":"27.5.0"}'
    monkeypatch.setattr("sandbox.runner.docker", fake)
    with pytest.raises(SandboxError):
        await DockerRunner("test", settings).start()


@pytest.mark.parametrize("requested", ["runc", "runsc"])
async def test_explicit_runtime_is_used(monkeypatch, settings, requested):
    calls = []

    async def fake(*args, **kwargs):
        calls.append(args)
        if args[0] == "version":
            return b'{"Version":"28.0.1"}'
        if args[0] == "info":
            return b'{"runc":{},"runsc":{}}'
        if args[0] == "inspect":
            return b"172.30.0.2\n"
        return b""

    monkeypatch.setattr("sandbox.runner.docker", fake)
    settings.docsrunner_runtime = requested
    runner = DockerRunner("explicit", settings)
    await runner.start()
    create = next(args for args in calls if args[:3] == ("create", "--name", runner.name))
    assert create[create.index("--runtime") + 1] == requested
    assert runner.runtime == requested


async def test_missing_requested_runtime_fails_before_creating_resources(monkeypatch, settings):
    calls = []

    async def fake(*args, **kwargs):
        calls.append(args)
        return b'{"Version":"28.0.1"}' if args[0] == "version" else b'{"runc":{}}'

    monkeypatch.setattr("sandbox.runner.docker", fake)
    settings.docsrunner_runtime = "runsc"
    with pytest.raises(SandboxError, match="runtime is not registered"):
        await DockerRunner("missing", settings).start()
    assert [args[0] for args in calls] == ["version", "info"]


async def test_daemon_failure_does_not_claim_cleanup(monkeypatch, settings):
    async def failed(*args, **kwargs):
        raise SandboxError("offline")
    monkeypatch.setattr("sandbox.runner.docker", failed)
    result = await DockerRunner("test", settings).cleanup()
    assert not result.sandbox_removed and not result.proxy_removed and not result.network_removed



def test_request_helpers_answer_line_by_line():
    # Squid keeps helper stdin open; mawk buffers input unless it runs interactively.
    from proxy.config import render
    helpers = [line for line in render().splitlines() if line.startswith("external_acl_type")]
    assert len(helpers) == 2
    assert all("/usr/bin/mawk -W interactive -f /usr/local/libexec/docsrunner-request.awk" in line for line in helpers)
