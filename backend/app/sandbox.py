import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from app.config import settings

LABEL = "zea.sandbox"
DOCKER_TIMEOUT = 60
BUILD_TIMEOUT = 900
HEALTHY_TIMEOUT = 90
FRONTEND_TIMEOUT = 150
SKIP_DIRS = (".git", "node_modules", ".next")

# Sandbox telemetry goes to a dead address, so it never reaches Prometheus and
# cannot fire a real alert while we reproduce a failure.
QUIET_TELEMETRY = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:1",
    "PUBLIC_OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://127.0.0.1:1/v1/traces",
    "OTEL_SDK_DISABLED": "true",
}


class SandboxError(Exception):
    pass


def run_docker(args: list[str], timeout: int = DOCKER_TIMEOUT) -> str:
    try:
        done = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxError(f"docker could not run: {exc}") from exc
    if done.returncode != 0:
        raise SandboxError(f"docker {args[0]} failed: {done.stderr.strip()[-400:]}")
    return done.stdout


def parse_env(entries: list[str]) -> dict[str, str]:
    env = {}
    for entry in entries:
        key, separator, value = entry.partition("=")
        if separator and key:
            env[key] = value
    return env


def build_env(real: dict[str, str], overrides: dict[str, str]) -> dict[str, str]:
    return {**real, **QUIET_TELEMETRY, **overrides}


def env_args(env: dict[str, str]) -> list[str]:
    args: list[str] = []
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    return args


def port_number(env: dict[str, str], key: str) -> int:
    value = env.get(key, "")
    if not value.isdigit():
        raise SandboxError(f"{key} is missing or not a number in the container's environment")
    return int(value)


def inspect_container(name: str) -> dict:
    try:
        data = json.loads(run_docker(["inspect", name]))
        return data[0]
    except (ValueError, IndexError, TypeError) as exc:
        raise SandboxError(f"could not read container {name}") from exc


def describe_source(root: Path) -> dict:
    def git(*args: str) -> str:
        try:
            done = subprocess.run(
                ["git", "--no-pager", *args],
                cwd=root, capture_output=True, text=True, timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SandboxError(f"git could not run: {exc}") from exc
        if done.returncode != 0:
            raise SandboxError(f"git failed: {done.stderr.strip()[:300]}")
        return done.stdout

    return {
        "commit": git("rev-parse", "HEAD").strip(),
        "uncommitted_changes": bool(git("status", "--porcelain").strip()),
    }


def apply_diff(source: Path, diff: str) -> None:
    # The copy has no .git folder. Without a limit, git searches parent folders,
    # may find an unrelated repo, and then skips the patch while reporting success.
    env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(source.resolve().parent)}
    try:
        done = subprocess.run(
            ["git", "--no-pager", "apply", "--verbose", "--whitespace=nowarn", "-"],
            cwd=source,
            env=env,
            input=diff.encode("utf-8"),
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SandboxError(f"git could not run: {exc}") from exc
    message = done.stderr.decode("utf-8", "replace").strip()
    if done.returncode != 0:
        raise SandboxError("the patch did not apply to the copy: " + message[:300])
    if "Skipped patch" in message:
        raise SandboxError("git skipped part of the patch: " + message[:300])


def cleanup_leftovers() -> int:
    ids = run_docker(["ps", "-aq", "--filter", f"label={LABEL}"]).split()
    for container_id in ids:
        run_docker(["rm", "-f", container_id])
    return len(ids)


class Sandbox:
    def __init__(self, shop_root: Path | None = None):
        self.run_id = uuid.uuid4().hex[:8]
        self.root = Path(shop_root or settings.shop_repo_path)
        self.checkout_name = f"zea-sbx-checkout-{self.run_id}"
        self.frontend_name = f"zea-sbx-frontend-{self.run_id}"
        self.workdir: Path | None = None
        self.containers: list[str] = []
        self.images: list[str] = []
        self.frontend_url: str | None = None

    def __enter__(self) -> "Sandbox":
        try:
            self.workdir = Path(tempfile.mkdtemp(prefix="zea-sbx-"))
            checkout = inspect_container(settings.sandbox_checkout_container)
            frontend = inspect_container(settings.sandbox_frontend_container)
            self.checkout_env = parse_env(checkout["Config"]["Env"])
            self.frontend_env = parse_env(frontend["Config"]["Env"])
            self.frontend_image = frontend["Image"]
            self.network = next(iter(checkout["NetworkSettings"]["Networks"]))
            self.checkout_port = port_number(self.checkout_env, "CHECKOUT_PORT")
            self.frontend_port = port_number(self.frontend_env, "PORT")
        except (KeyError, StopIteration, TypeError) as exc:
            self.close()
            raise SandboxError(f"unexpected container details: {exc!r}") from exc
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        for name in self.containers:
            try:
                run_docker(["rm", "-f", name])
            except SandboxError:
                pass
        for tag in self.images:
            try:
                run_docker(["rmi", "-f", tag])
            except SandboxError:
                pass
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)

    def build(self, label: str, diff: str | None) -> str:
        source = self.workdir / label
        shutil.copytree(
            self.root, source, symlinks=True, ignore=shutil.ignore_patterns(*SKIP_DIRS)
        )
        if diff:
            apply_diff(source, diff)

        tag = f"zea-sbx-checkout:{self.run_id}-{label}"
        self.images.append(tag)
        run_docker(
            [
                "build",
                "-f", str(source / settings.sandbox_checkout_dockerfile),
                "-t", tag,
                "--label", f"{LABEL}={self.run_id}",
                str(source),
            ],
            timeout=BUILD_TIMEOUT,
        )
        shutil.rmtree(source, ignore_errors=True)
        return tag

    def use_checkout(self, tag: str) -> None:
        """Run this image as the sandbox checkout, then give it a fresh frontend."""
        self._remove(self.checkout_name)
        self._start_checkout(tag)
        self._start_frontend()

    def restart_checkout(self) -> None:
        run_docker(["restart", self.checkout_name])
        self._wait_healthy(self.checkout_name)
        self._start_frontend()

    def _remove(self, name: str) -> None:
        try:
            run_docker(["rm", "-f", name])
        except SandboxError:
            pass

    def _start_checkout(self, tag: str) -> None:
        env = build_env(
            self.checkout_env,
            {"OTEL_SERVICE_NAME": "checkout-sandbox"},
        )
        self.containers.append(self.checkout_name)
        run_docker(
            [
                "run", "-d",
                "--name", self.checkout_name,
                "--network", self.network,
                "--label", f"{LABEL}={self.run_id}",
                "--memory", "128m",
                "--pids-limit", "200",
                "--read-only", "--tmpfs", "/tmp",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                *env_args(env),
                tag,
            ]
        )
        self._wait_healthy(self.checkout_name)

    def _start_frontend(self) -> None:
        self._remove(self.frontend_name)
        env = build_env(
            self.frontend_env,
            {
                "OTEL_SERVICE_NAME": "frontend-sandbox",
                "CHECKOUT_ADDR": f"{self.checkout_name}:{self.checkout_port}",
            },
        )
        if self.frontend_name not in self.containers:
            self.containers.append(self.frontend_name)
        run_docker(
            [
                "run", "-d",
                "--name", self.frontend_name,
                "--network", self.network,
                "--label", f"{LABEL}={self.run_id}",
                "--memory", "250m",
                "--pids-limit", "500",
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "-p", f"127.0.0.1::{self.frontend_port}",
                *env_args(env),
                self.frontend_image,
            ]
        )
        mapping = run_docker(["port", self.frontend_name, f"{self.frontend_port}/tcp"])
        host_port = mapping.splitlines()[0].rpartition(":")[2].strip()
        if not host_port.isdigit():
            raise SandboxError("could not find the sandbox frontend's port")
        self.frontend_url = f"http://127.0.0.1:{host_port}"
        self._wait_http(self.frontend_url, FRONTEND_TIMEOUT)

    def _wait_healthy(self, name: str) -> None:
        # The checkout image has no shell, so Docker's --health-cmd cannot work.
        # We run the probe program directly inside the container instead.
        deadline = time.monotonic() + HEALTHY_TIMEOUT
        last = "no probe result"
        while time.monotonic() < deadline:
            state = run_docker(["inspect", "--format", "{{.State.Status}}", name]).strip()
            if state != "running":
                raise SandboxError(f"{name} is not running (state: {state or 'unknown'})")
            try:
                run_docker(
                    ["exec", name, "/bin/grpc_health_probe", f"-addr=:{self.checkout_port}"],
                    timeout=10,
                )
                return
            except SandboxError as exc:
                last = str(exc)
            time.sleep(2)
        raise SandboxError(f"{name} was not healthy after {HEALTHY_TIMEOUT}s ({last})")

    def _wait_http(self, url: str, timeout: int) -> None:
        deadline = time.monotonic() + timeout
        last = "no response"
        while time.monotonic() < deadline:
            try:
                if httpx.get(url, timeout=5.0).status_code < 500:
                    return
                last = "server error"
            except httpx.HTTPError as exc:
                last = type(exc).__name__
            time.sleep(2)
        raise SandboxError(f"sandbox frontend was not ready after {timeout}s ({last})")