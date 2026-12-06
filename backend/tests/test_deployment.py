import subprocess

import pytest

from app import deployment
from app.deployment import DeploymentError, patch_is_applied, rebuild_checkout


def test_patch_is_applied_checks_the_reverse_diff(tmp_path):
    source = tmp_path / "main.go"
    source.write_text("if quantity > 10 {\n", encoding="utf-8")
    diff = (
        "--- a/main.go\n"
        "+++ b/main.go\n"
        "@@ -1 +1 @@\n"
        "-if quantity >= 10 {\n"
        "+if quantity > 10 {\n"
    )

    assert patch_is_applied(tmp_path, diff)

    source.write_text("if quantity > 12 {\n", encoding="utf-8")
    assert not patch_is_applied(tmp_path, diff)


def test_rebuild_checkout_builds_and_waits_for_local_health(monkeypatch, tmp_path):
    (tmp_path / "compose.yaml").write_text("services:\n  checkout:\n", encoding="utf-8")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(deployment.subprocess, "run", run)

    result = rebuild_checkout(tmp_path)

    command, options = calls[0]
    assert command == [
        "docker",
        "compose",
        "up",
        "--detach",
        "--build",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        "180",
        "checkout",
    ]
    assert options["cwd"] == tmp_path
    assert options["timeout"] == deployment.COMPOSE_TIMEOUT_SECONDS
    assert result == {"service": "checkout", "health": "healthy"}


def test_rebuild_checkout_reports_compose_failure(monkeypatch, tmp_path):
    (tmp_path / "compose.yaml").write_text("services:\n  checkout:\n", encoding="utf-8")

    def run(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 1, stdout="", stderr="health check timed out"
        )

    monkeypatch.setattr(deployment.subprocess, "run", run)

    with pytest.raises(DeploymentError, match="health check timed out"):
        rebuild_checkout(tmp_path)


def test_rebuild_checkout_requires_compose_file(tmp_path):
    with pytest.raises(DeploymentError, match="No compose.yaml"):
        rebuild_checkout(tmp_path)
