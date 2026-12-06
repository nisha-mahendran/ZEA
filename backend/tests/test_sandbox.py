import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import sandbox
from app.sandbox import Sandbox, SandboxError


def _inspect_checkout():
    return {
        "Config": {"Env": ["CHECKOUT_PORT=5050", "OTEL_SDK_DISABLED=false"]},
        "NetworkSettings": {"Networks": {"demo-network": {}}},
    }


def _inspect_frontend():
    return {
        "Config": {"Env": ["PORT=8080", "CHECKOUT_ADDR=checkout:5050"]},
        "Image": "frontend-image",
    }


def _env_from_args(args):
    return [
        args[index + 1]
        for index, value in enumerate(args[:-1])
        if value == "-e"
    ]


def test_parse_env_splits_only_on_first_equals():
    assert sandbox.parse_env(["A=one=two", "EMPTY=", "NO_SEPARATOR", "=ignored"]) == {
        "A": "one=two",
        "EMPTY": "",
    }


def test_build_env_quarantines_telemetry_and_applies_overrides():
    env = sandbox.build_env(
        {"OTEL_SDK_DISABLED": "false", "EXISTING": "kept"},
        {"OTEL_SERVICE_NAME": "checkout-sandbox"},
    )

    assert env["OTEL_SDK_DISABLED"] == "true"
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://127.0.0.1:1"
    assert env["PUBLIC_OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"].startswith(
        "http://127.0.0.1:1/"
    )
    assert env["OTEL_SERVICE_NAME"] == "checkout-sandbox"
    assert env["EXISTING"] == "kept"


def test_env_args_preserves_values():
    assert sandbox.env_args({"A": "one two", "B": "three"}) == [
        "-e", "A=one two", "-e", "B=three",
    ]


def test_port_number_reads_integer_port():
    assert sandbox.port_number({"PORT": "8080"}, "PORT") == 8080


@pytest.mark.parametrize("value", ["", "not-a-port", "8080.5"])
def test_port_number_rejects_missing_or_non_numeric_value(value):
    with pytest.raises(SandboxError, match="missing or not a number"):
        sandbox.port_number({"PORT": value}, "PORT")


def test_run_docker_passes_timeout_and_returns_stdout(monkeypatch):
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="done", stderr="")

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)

    assert sandbox.run_docker(["ps"], timeout=12) == "done"
    assert captured["command"] == ["docker", "ps"]
    assert captured["timeout"] == 12
    assert captured["capture_output"] is True


def test_run_docker_reports_command_failure_without_running_docker(monkeypatch):
    monkeypatch.setattr(
        sandbox.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="container not found"
        ),
    )

    with pytest.raises(SandboxError, match="docker rm failed: container not found"):
        sandbox.run_docker(["rm", "missing"])


@pytest.mark.parametrize(
    "failure",
    [
        OSError("docker executable unavailable"),
        subprocess.TimeoutExpired(["docker", "inspect"], 1),
    ],
)
def test_run_docker_wraps_execution_errors(monkeypatch, failure):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(sandbox.subprocess, "run", fail)

    with pytest.raises(SandboxError, match="docker could not run"):
        sandbox.run_docker(["inspect", "container"], timeout=1)


@pytest.mark.parametrize("output", ["not-json", "[]"])
def test_inspect_container_rejects_unexpected_output(monkeypatch, output):
    monkeypatch.setattr(sandbox, "run_docker", lambda args: output)

    with pytest.raises(SandboxError, match="could not read container checkout"):
        sandbox.inspect_container("checkout")


def test_apply_diff_refuses_to_write_outside_copy(tmp_path):
    source = tmp_path / "shop-copy"
    source.mkdir()
    escaped = tmp_path / "outside.txt"
    diff = (
        "diff --git a/../outside.txt b/../outside.txt\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        "+++ b/../outside.txt\n"
        "@@ -0,0 +1 @@\n"
        "+outside the copied source\n"
    )

    with pytest.raises(SandboxError, match="patch did not apply"):
        sandbox.apply_diff(source, diff)

    assert not escaped.exists()


def test_cleanup_leftovers_removes_only_labelled_container_ids(monkeypatch):
    calls = []

    def fake_run_docker(args, timeout=sandbox.DOCKER_TIMEOUT):
        calls.append(args)
        return "container-one\ncontainer-two\n" if args[0] == "ps" else ""

    monkeypatch.setattr(sandbox, "run_docker", fake_run_docker)

    assert sandbox.cleanup_leftovers() == 2
    assert calls == [
        ["ps", "-aq", "--filter", f"label={sandbox.LABEL}"],
        ["rm", "-f", "container-one"],
        ["rm", "-f", "container-two"],
    ]


def test_enter_reads_running_container_configuration_and_close_removes_workdir(
    tmp_path, monkeypatch
):
    workdir = tmp_path / "sandbox-work"

    def make_workdir(**kwargs):
        workdir.mkdir()
        return str(workdir)

    monkeypatch.setattr(sandbox.tempfile, "mkdtemp", make_workdir)
    monkeypatch.setattr(
        sandbox,
        "inspect_container",
        lambda name: _inspect_checkout() if name == "checkout" else _inspect_frontend(),
    )
    box = Sandbox(tmp_path / "shop-copy")

    with box as entered:
        assert entered is box
        assert box.checkout_env["CHECKOUT_PORT"] == "5050"
        assert box.frontend_env["PORT"] == "8080"
        assert box.frontend_image == "frontend-image"
        assert box.network == "demo-network"
        assert box.checkout_port == 5050
        assert box.frontend_port == 8080
        assert workdir.is_dir()

    assert not workdir.exists()


def test_enter_cleans_workdir_when_container_details_are_invalid(tmp_path, monkeypatch):
    workdir = tmp_path / "sandbox-work"

    def make_workdir(**kwargs):
        workdir.mkdir()
        return str(workdir)

    monkeypatch.setattr(sandbox.tempfile, "mkdtemp", make_workdir)
    monkeypatch.setattr(sandbox, "inspect_container", lambda name: {})

    with pytest.raises(SandboxError, match="unexpected container details"):
        Sandbox(tmp_path / "shop-copy").__enter__()

    assert not workdir.exists()


def test_close_attempts_all_resource_cleanup_and_removes_workdir(tmp_path, monkeypatch):
    workdir = tmp_path / "sandbox-work"
    workdir.mkdir()
    calls = []

    def fake_run_docker(args, timeout=sandbox.DOCKER_TIMEOUT):
        calls.append(args)
        if args == ["rm", "-f", "checkout-sandbox"]:
            raise SandboxError("already removed")
        return ""

    monkeypatch.setattr(sandbox, "run_docker", fake_run_docker)
    box = Sandbox(tmp_path / "shop-copy")
    box.workdir = workdir
    box.containers = ["checkout-sandbox", "frontend-sandbox"]
    box.images = ["checkout-image"]

    box.close()

    assert calls == [
        ["rm", "-f", "checkout-sandbox"],
        ["rm", "-f", "frontend-sandbox"],
        ["rmi", "-f", "checkout-image"],
    ]
    assert not workdir.exists()


def test_build_copies_only_required_source_and_removes_staging_copy(
    tmp_path, monkeypatch
):
    shop = tmp_path / "shop-copy"
    shop.mkdir()
    (shop / "src" / "checkout").mkdir(parents=True)
    (shop / "src" / "checkout" / "Dockerfile").write_text("FROM scratch\n")
    for skipped in sandbox.SKIP_DIRS:
        (shop / skipped).mkdir()
        (shop / skipped / "ignored.txt").write_text("ignored")

    workdir = tmp_path / "sandbox-work"
    workdir.mkdir()
    docker_calls = []
    diff_calls = []
    monkeypatch.setattr(sandbox, "run_docker", lambda args, timeout=0: docker_calls.append(args) or "")
    monkeypatch.setattr(sandbox, "apply_diff", lambda source, diff: diff_calls.append((source, diff)))
    box = Sandbox(shop)
    box.workdir = workdir

    tag = box.build("patched", "sample diff")

    staging = workdir / "patched"
    assert tag == f"zea-sbx-checkout:{box.run_id}-patched"
    assert box.images == [tag]
    assert not staging.exists()
    assert len(diff_calls) == 1
    assert diff_calls[0][0] == staging
    assert diff_calls[0][1] == "sample diff"
    assert docker_calls[0][0] == "build"
    assert "--label" in docker_calls[0]
    assert all(not (staging / skipped).exists() for skipped in sandbox.SKIP_DIRS)


def test_start_checkout_uses_restricted_container_settings_and_quiet_telemetry(
    tmp_path, monkeypatch
):
    calls = []
    monkeypatch.setattr(
        sandbox, "run_docker", lambda args, timeout=0: calls.append(args) or ""
    )
    box = Sandbox(tmp_path / "shop-copy")
    box.checkout_env = {"CHECKOUT_PORT": "5050", "OTEL_SDK_DISABLED": "false"}
    box.checkout_port = 5050
    box.network = "demo-network"
    box.containers = []
    monkeypatch.setattr(box, "_wait_healthy", lambda name: None)

    box._start_checkout("checkout-image")

    args = next(call for call in calls if call[0] == "run")
    env = _env_from_args(args)
    assert ["--read-only"] == [value for value in args if value == "--read-only"]
    assert ["--tmpfs", "/tmp"] == args[args.index("--tmpfs"):args.index("--tmpfs") + 2]
    assert ["--cap-drop", "ALL"] == args[args.index("--cap-drop"):args.index("--cap-drop") + 2]
    assert "no-new-privileges" in args
    assert "-v" not in args and "--volume" not in args
    assert "OTEL_SDK_DISABLED=true" in env
    assert "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:1" in env
    assert f"OTEL_SERVICE_NAME=checkout-sandbox" in env
    assert box.checkout_name in box.containers


def test_start_frontend_binds_loopback_and_points_to_sandbox_checkout(
    tmp_path, monkeypatch
):
    calls = []

    def fake_run_docker(args, timeout=0):
        calls.append(args)
        if args[0] == "port":
            return "127.0.0.1:49153\n"
        return ""

    monkeypatch.setattr(sandbox, "run_docker", fake_run_docker)
    box = Sandbox(tmp_path / "shop-copy")
    box.frontend_env = {"PORT": "8080", "CHECKOUT_ADDR": "checkout:5050"}
    box.frontend_port = 8080
    box.checkout_port = 5050
    box.checkout_name = "zea-sbx-checkout-test"
    box.network = "demo-network"
    box.frontend_image = "frontend-image"
    box.containers = []
    waited = []
    monkeypatch.setattr(box, "_wait_http", lambda url, timeout: waited.append((url, timeout)))

    box._start_frontend()

    args = next(call for call in calls if call[0] == "run")
    env = _env_from_args(args)
    assert ["-p", "127.0.0.1::8080"] == args[args.index("-p"):args.index("-p") + 2]
    assert "CHECKOUT_ADDR=zea-sbx-checkout-test:5050" in env
    assert "OTEL_SDK_DISABLED=true" in env
    assert "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:1" in env
    assert box.frontend_url == "http://127.0.0.1:49153"
    assert waited == [(box.frontend_url, sandbox.FRONTEND_TIMEOUT)]
    assert box.frontend_name in box.containers


def test_wait_healthy_fails_immediately_if_container_is_not_running(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sandbox, "run_docker", lambda args, timeout=0: "exited")
    box = Sandbox(tmp_path / "shop-copy")
    box.checkout_port = 5050

    with pytest.raises(SandboxError, match="is not running"):
        box._wait_healthy("checkout-sandbox")


def test_wait_http_returns_when_frontend_is_healthy(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sandbox.httpx,
        "get",
        lambda url, timeout: SimpleNamespace(status_code=200),
    )
    box = Sandbox(tmp_path / "shop-copy")

    box._wait_http("http://127.0.0.1:49153", timeout=1)


def test_remove_ignores_already_missing_container(tmp_path, monkeypatch):
    calls = []

    def fail_run_docker(args, timeout=sandbox.DOCKER_TIMEOUT):
        calls.append(args)
        raise SandboxError("container already missing")

    monkeypatch.setattr(sandbox, "run_docker", fail_run_docker)
    box = Sandbox(tmp_path / "shop-copy")

    box._remove("checkout-sandbox")

    assert calls == [["rm", "-f", "checkout-sandbox"]]
