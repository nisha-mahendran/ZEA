import subprocess
from pathlib import Path


COMPOSE_TIMEOUT_SECONDS = 900
HEALTH_TIMEOUT_SECONDS = 180
PATCH_CHECK_TIMEOUT_SECONDS = 15


class DeploymentError(Exception):
    pass


def patch_is_applied(repo_root: Path, diff: str) -> bool:
    try:
        result = subprocess.run(
            ["git", "--no-pager", "apply", "--reverse", "--check", "-"],
            cwd=repo_root.resolve(),
            input=diff.encode("utf-8"),
            capture_output=True,
            timeout=PATCH_CHECK_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeploymentError(f"Could not check the approved patch in source: {exc}") from exc
    return result.returncode == 0


def rebuild_checkout(repo_root: Path) -> dict:
    root = repo_root.resolve()
    if not (root / "compose.yaml").is_file():
        raise DeploymentError(f"No compose.yaml found in {root}")

    command = [
        "docker",
        "compose",
        "up",
        "--detach",
        "--build",
        "--no-deps",
        "--wait",
        "--wait-timeout",
        str(HEALTH_TIMEOUT_SECONDS),
        "checkout",
    ]
    try:
        result = subprocess.run(
            command,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=COMPOSE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DeploymentError(f"Could not rebuild checkout: {exc}") from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1000:]
        message = "docker compose could not rebuild and start checkout"
        if detail:
            message += f": {detail}"
        raise DeploymentError(message)

    return {"service": "checkout", "health": "healthy"}
