import base64
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen


GIT_TIMEOUT_SECONDS = 120
GITHUB_TIMEOUT_SECONDS = 30
_BRANCH_COMPONENT = re.compile(r"[^A-Za-z0-9._-]+")


class GitHubIntegrationError(Exception):
    pass


@dataclass(frozen=True)
class GitHubTarget:
    owner: str
    repository: str
    default_branch: str
    branch: str
    base_sha: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    url: str
    head: str
    base: str


def incident_branch_name(incident_id: str, patch_event_id: int) -> str:
    component = _BRANCH_COMPONENT.sub("-", incident_id).strip(".-")[:48]
    if not component:
        component = "incident"
    return f"zea/{component}-{patch_event_id}"


def _git_environment(token: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    for key in list(env):
        if key.startswith("GIT_TRACE") or key == "GIT_CURL_VERBOSE":
            env.pop(key, None)

    if token:
        try:
            config_count = int(env.get("GIT_CONFIG_COUNT", "0"))
        except ValueError:
            config_count = 0
        credential = base64.b64encode(
            f"x-access-token:{token}".encode("utf-8")
        ).decode("ascii")
        env["GIT_CONFIG_COUNT"] = str(config_count + 1)
        env[f"GIT_CONFIG_KEY_{config_count}"] = "http.extraheader"
        env[f"GIT_CONFIG_VALUE_{config_count}"] = (
            f"AUTHORIZATION: basic {credential}"
        )
    return env


def _git(
    root: Path,
    args: list[str],
    *,
    token: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", "--no-pager", *args],
            cwd=root.resolve(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_SECONDS,
            env=_git_environment(token),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitHubIntegrationError(
            f"Git could not complete {args[0]} in the shop repository."
        ) from exc
    if check and result.returncode != 0:
        raise GitHubIntegrationError(
            f"Git {args[0]} failed (exit code {result.returncode}); "
            "check the shop repository and its GitHub credentials."
        )
    return result


def _github_repository(remote: str) -> tuple[str, str]:
    if "://" in remote:
        parsed = urlsplit(remote)
        if parsed.hostname != "github.com" or parsed.scheme not in (
            "https",
            "ssh",
            "git",
        ):
            raise GitHubIntegrationError(
                "The shop repository's origin must point to github.com."
            )
        path = parsed.path
    else:
        match = re.fullmatch(
            r"(?:[^@/]+@)?github\.com:([^/]+)/(.+)", remote
        )
        if not match:
            raise GitHubIntegrationError(
                "The shop repository's origin must point to github.com."
            )
        path = f"/{match.group(1)}/{match.group(2)}"

    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if (
        len(parts) != 2
        or any(not part or part in {".", ".."} for part in parts)
        or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) for part in parts)
    ):
        raise GitHubIntegrationError(
            "The shop repository's GitHub origin has an invalid owner/repository path."
        )
    return parts[0], parts[1]


def _api_request(
    owner: str,
    repository: str,
    path: str,
    token: str,
    *,
    method: str = "GET",
    body: dict | None = None,
) -> object:
    url = (
        "https://api.github.com/repos/"
        f"{quote(owner, safe='')}/{quote(repository, safe='')}/{path.lstrip('/')}"
    )
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ZEA",
            "Content-Type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=GITHUB_TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code in (401, 403):
            raise GitHubIntegrationError(
                "GitHub rejected GITHUB_TOKEN; check that it can write repository "
                "contents and create pull requests."
            ) from exc
        if exc.code == 404:
            raise GitHubIntegrationError(
                "GitHub could not find the configured shop repository."
            ) from exc
        raise GitHubIntegrationError(
            f"GitHub API returned HTTP {exc.code} while processing the pull request."
        ) from exc
    except (URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise GitHubIntegrationError(
            "Could not complete the GitHub API request; check network access and try again."
        ) from exc


def _validated_branch(root: Path, branch: str) -> None:
    _git(root, ["check-ref-format", "--branch", branch])


def _status_paths(root: Path) -> set[str]:
    output = _git(
        root,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
    ).stdout
    entries = output.split("\0")
    paths: set[str] = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry:
            continue
        if len(entry) < 4:
            raise GitHubIntegrationError(
                "Git returned an unexpected working-tree status."
            )
        status = entry[:2]
        paths.add(entry[3:].replace("\\", "/"))
        if "R" in status or "C" in status:
            if index >= len(entries) or not entries[index]:
                raise GitHubIntegrationError(
                    "Git returned an incomplete rename status."
                )
            paths.add(entries[index].replace("\\", "/"))
            index += 1
    return paths


def prepare_resolve_branch(
    root: Path,
    branch: str,
    token: str,
    *,
    resume: bool = False,
) -> GitHubTarget:
    if not token or any(char in token for char in "\r\n"):
        raise GitHubIntegrationError(
            "Set a valid GITHUB_TOKEN in backend/.env before creating a pull request."
        )
    _validated_branch(root, branch)
    remote = _git(root, ["remote", "get-url", "origin"]).stdout.strip()
    owner, repository = _github_repository(remote)
    repo_info = _api_request(owner, repository, "", token)
    if not isinstance(repo_info, dict):
        raise GitHubIntegrationError("GitHub returned an unexpected repository response.")
    default_branch = repo_info.get("default_branch")
    if not isinstance(default_branch, str) or not default_branch:
        raise GitHubIntegrationError(
            "GitHub did not return a default branch for the shop repository."
        )
    _validated_branch(root, default_branch)

    _git(
        root,
        [
            "fetch",
            "--no-tags",
            "origin",
            f"+refs/heads/{default_branch}:refs/remotes/origin/{default_branch}",
        ],
        token=token,
    )
    default_head = _git(
        root, ["rev-parse", f"refs/remotes/origin/{default_branch}"]
    ).stdout.strip()
    current_branch = _git(root, ["branch", "--show-current"]).stdout.strip()
    target = GitHubTarget(owner, repository, default_branch, branch, default_head)

    def require_base_match() -> None:
        merge_base = _git(
            root,
            ["merge-base", branch, f"refs/remotes/origin/{default_branch}"],
        ).stdout.strip()
        if merge_base != default_head:
            raise GitHubIntegrationError(
                "The Resolve branch no longer matches GitHub's default branch. "
                "Re-verify the patch against the current source."
            )

    if current_branch == branch:
        require_base_match()
        return target

    paths = _status_paths(root)
    if paths:
        raise GitHubIntegrationError(
            "Refusing to switch branches while the shop checkout has uncommitted "
            "changes; preserve or commit them, then retry."
        )

    existing = _git(
        root,
        ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        check=False,
    )
    if resume:
        if existing.returncode != 0:
            raise GitHubIntegrationError(
                "The approved Resolve branch is missing; escalate for human review."
            )
        _git(root, ["switch", branch], token=token)
        require_base_match()
        return target

    if existing.returncode == 0:
        _git(root, ["switch", branch], token=token)
        require_base_match()
        return target

    current_head = _git(root, ["rev-parse", "HEAD"]).stdout.strip()
    if current_head != default_head:
        raise GitHubIntegrationError(
            "The shop checkout is not at GitHub's current default branch. "
            "Update it and re-run verification before resolving."
        )
    _git(
        root,
        ["switch", "--create", branch, f"refs/remotes/origin/{default_branch}"],
        token=token,
    )
    return target


def _validated_files(files: list[str]) -> set[str]:
    if not files:
        raise GitHubIntegrationError("The verified patch has no files to publish.")
    paths: set[str] = set()
    for value in files:
        path = PurePosixPath(value)
        if (
            not value
            or path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)
            or value.startswith("-")
        ):
            raise GitHubIntegrationError(
                "The verified patch contains an unsafe file path."
            )
        paths.add(path.as_posix())
    if len(paths) != len(files):
        raise GitHubIntegrationError(
            "The verified patch contains duplicate file paths."
        )
    return paths


def _changed_since_base(root: Path, base_branch: str) -> set[str]:
    output = _git(
        root,
        [
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            f"refs/remotes/origin/{base_branch}...HEAD",
        ],
    ).stdout
    return {path.replace("\\", "/") for path in output.split("\0") if path}


def _git_blob_id(root: Path, path: str) -> str:
    return _git(root, ["hash-object", "--path", path, path]).stdout.strip()


def _pr_from_response(value: object, *, owner: str, repository: str, branch: str, base: str) -> PullRequest:
    if not isinstance(value, dict):
        raise GitHubIntegrationError("GitHub returned an unexpected pull-request response.")
    number = value.get("number")
    url = value.get("html_url")
    head = value.get("head")
    head_ref = head.get("ref") if isinstance(head, dict) else None
    base_data = value.get("base")
    base_ref = base_data.get("ref") if isinstance(base_data, dict) else None
    expected_prefix = f"https://github.com/{owner}/{repository}/pull/"
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(url, str)
        or not url.startswith(expected_prefix)
        or head_ref != branch
        or base_ref != base
    ):
        raise GitHubIntegrationError(
            "GitHub returned a pull request that does not match the requested branch."
        )
    return PullRequest(number, url, branch, base)


def create_pull_request(
    root: Path,
    target: GitHubTarget,
    incident_id: str,
    patch_event_id: int,
    verification_event_id: int,
    files: list[str],
    expected_file_hashes: dict[str, str],
    token: str,
) -> PullRequest:
    allowed_files = _validated_files(files)
    if (
        set(expected_file_hashes) != allowed_files
        or any(
            not isinstance(value, str)
            or not re.fullmatch(r"[a-f0-9]{64}", value)
            for value in expected_file_hashes.values()
        )
    ):
        raise GitHubIntegrationError(
            "The applied patch is missing its verified file fingerprints."
        )
    current_branch = _git(root, ["branch", "--show-current"]).stdout.strip()
    if current_branch != target.branch:
        raise GitHubIntegrationError(
            "The shop checkout is not on the approved Resolve branch."
        )
    _git(
        root,
        [
            "fetch",
            "--no-tags",
            "origin",
            (
                f"+refs/heads/{target.default_branch}:"
                f"refs/remotes/origin/{target.default_branch}"
            ),
        ],
        token=token,
    )
    base_sha = _git(
        root,
        ["rev-parse", f"refs/remotes/origin/{target.default_branch}"],
    ).stdout.strip()
    merge_base = _git(
        root,
        ["merge-base", target.branch, f"refs/remotes/origin/{target.default_branch}"],
    ).stdout.strip()
    if base_sha != target.base_sha or merge_base != target.base_sha:
        raise GitHubIntegrationError(
            "GitHub's default branch changed during Resolve; re-verify before creating a PR."
        )

    changed = _status_paths(root)
    if changed - allowed_files:
        raise GitHubIntegrationError(
            "Refusing to include files outside the verified patch in the pull request."
        )
    expected_blob_ids: dict[str, str] = {}
    for path in allowed_files:
        try:
            current_hash = hashlib.sha256(
                (root / PurePosixPath(path)).read_bytes()
            ).hexdigest()
        except OSError as exc:
            raise GitHubIntegrationError(
                "Git could not read a verified patch file before publishing."
            ) from exc
        if current_hash != expected_file_hashes[path]:
            raise GitHubIntegrationError(
                "A patch file changed after it was applied; refusing to publish it."
            )
        expected_blob_ids[path] = _git_blob_id(root, path)

    if changed:
        _git(root, ["add", "--", *sorted(allowed_files)], token=token)
        staged = _git(
            root,
            ["diff", "--cached", "--name-only", "--no-renames", "-z"],
        ).stdout
        staged_files = {path.replace("\\", "/") for path in staged.split("\0") if path}
        if staged_files != allowed_files:
            raise GitHubIntegrationError(
                "The staged files do not match the verified patch; refusing to commit."
            )
        if any(
            _git(root, ["rev-parse", f":{path}"]).stdout.strip()
            != expected_blob_ids[path]
            for path in allowed_files
        ):
            raise GitHubIntegrationError(
                "The staged files differ from the applied patch; refusing to commit."
            )
        _git(
            root,
            [
                "-c",
                "user.name=ZEA",
                "-c",
                "user.email=zea-bot@users.noreply.github.com",
                "commit",
                "-m",
                f"fix: resolve incident {incident_id}",
            ],
        )
    elif _changed_since_base(root, target.default_branch) != allowed_files:
        raise GitHubIntegrationError(
            "No verified patch changes are available on the Resolve branch."
        )

    if _changed_since_base(root, target.default_branch) != allowed_files:
        raise GitHubIntegrationError(
            "The Resolve branch contains changes outside the verified patch."
        )
    if any(
        _git(root, ["rev-parse", f"HEAD:{path}"]).stdout.strip()
        != expected_blob_ids[path]
        for path in allowed_files
    ):
        raise GitHubIntegrationError(
            "The Resolve branch differs from the applied patch; refusing to publish it."
        )

    _git(
        root,
        ["push", "--set-upstream", "origin", target.branch],
        token=token,
    )

    head = f"{target.owner}:{target.branch}"
    query = urlencode({"head": head, "base": target.default_branch, "state": "open"})
    existing = _api_request(
        target.owner,
        target.repository,
        f"pulls?{query}",
        token,
    )
    if not isinstance(existing, list):
        raise GitHubIntegrationError("GitHub returned an unexpected pull-request list.")
    for item in existing:
        pull_request = _pr_from_response(
            item,
            owner=target.owner,
            repository=target.repository,
            branch=target.branch,
            base=target.default_branch,
        )
        return pull_request

    safe_incident_id = incident_id.replace("`", "")[:120]
    body = (
        f"ZEA recovery for incident `{safe_incident_id}`.\n\n"
        f"- Patch event: `{patch_event_id}`\n"
        f"- Verification report: `{verification_event_id}`\n"
        f"- Verified files: {len(allowed_files)}\n\n"
        "Review the code diff and verification evidence before merging."
    )
    response = _api_request(
        target.owner,
        target.repository,
        "pulls",
        token,
        method="POST",
        body={
            "title": f"fix: resolve incident {safe_incident_id}",
            "head": target.branch,
            "base": target.default_branch,
            "body": body,
        },
    )
    return _pr_from_response(
        response,
        owner=target.owner,
        repository=target.repository,
        branch=target.branch,
        base=target.default_branch,
    )
