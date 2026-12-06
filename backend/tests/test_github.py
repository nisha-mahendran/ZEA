import hashlib
import subprocess

import pytest

from app import github
from app.github import GitHubIntegrationError


def run_git(root, *args):
    return subprocess.run(
        ["git", "--no-pager", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )


def make_repository(tmp_path):
    repo = tmp_path / "shop"
    repo.mkdir()
    run_git(repo, "init", "-b", "main")
    run_git(repo, "config", "user.email", "zea-test@example.invalid")
    run_git(repo, "config", "user.name", "ZEA test")
    source = repo / "src" / "checkout" / "main.go"
    source.parent.mkdir(parents=True)
    source.write_text("package checkout\n\nfunc valid() bool { return false }\n", encoding="utf-8")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "base")
    bare = tmp_path / "origin.git"
    subprocess.run(
        ["git", "clone", "--bare", str(repo), str(bare)],
        check=True,
        capture_output=True,
        text=True,
    )
    run_git(repo, "remote", "add", "origin", str(bare))
    return repo, bare, source


def mock_github_origin_and_api(monkeypatch, repo):
    real_git = github._git

    def git_with_github_origin(root, args, **kwargs):
        if args == ["remote", "get-url", "origin"]:
            return subprocess.CompletedProcess(
                ["git"], 0, stdout="https://github.com/acme/shop.git\n", stderr=""
            )
        return real_git(root, args, **kwargs)

    monkeypatch.setattr(github, "_git", git_with_github_origin)
    calls = []

    def api_request(owner, repository, path, token, *, method="GET", body=None):
        calls.append((owner, repository, path, token, method, body))
        if path == "":
            return {"default_branch": "main"}
        if path.startswith("pulls?"):
            return []
        if path == "pulls" and method == "POST":
            return {
                "number": 17,
                "html_url": "https://github.com/acme/shop/pull/17",
                "head": {"ref": body["head"]},
                "base": {"ref": body["base"]},
            }
        raise AssertionError(f"Unexpected GitHub request: {method} {path}")

    monkeypatch.setattr(github, "_api_request", api_request)
    return calls


def test_prepare_branch_and_create_pr_publish_only_verified_files(
    tmp_path, monkeypatch
):
    repo, bare, source = make_repository(tmp_path)
    calls = mock_github_origin_and_api(monkeypatch, repo)

    branch = github.incident_branch_name("alert/example 1", 42)
    target = github.prepare_resolve_branch(repo, branch, "test-token")
    source.write_text(
        "package checkout\n\nfunc valid() bool { return true }\n",
        encoding="utf-8",
    )

    pull_request = github.create_pull_request(
        repo,
        target,
        "alert/example 1",
        42,
        51,
        ["src/checkout/main.go"],
        {
            "src/checkout/main.go": hashlib.sha256(source.read_bytes()).hexdigest()
        },
        "test-token",
    )

    assert pull_request.number == 17
    assert pull_request.url == "https://github.com/acme/shop/pull/17"
    assert pull_request.head == branch
    assert pull_request.base == "main"
    assert calls[-1][4] == "POST"
    assert calls[-1][5]["head"] == branch
    assert "test-token" not in repr(calls[-1][5])
    pushed = subprocess.run(
        [
            "git",
            "--git-dir",
            str(bare),
            "show",
            f"refs/heads/{branch}:src/checkout/main.go",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "return true" in pushed.stdout


def test_prepare_branch_refuses_unrelated_working_tree_changes(tmp_path, monkeypatch):
    repo, _bare, _source = make_repository(tmp_path)
    mock_github_origin_and_api(monkeypatch, repo)
    (repo / "notes.txt").write_text("keep this change\n", encoding="utf-8")

    with pytest.raises(GitHubIntegrationError, match="uncommitted changes"):
        github.prepare_resolve_branch(
            repo, github.incident_branch_name("inc-1", 7), "test-token"
        )

    assert run_git(repo, "branch", "--show-current").stdout.strip() == "main"


@pytest.mark.parametrize(
    "remote",
    [
        "https://github.com/acme/shop.git",
        "git@github.com:acme/shop.git",
        "ssh://git@github.com/acme/shop.git",
    ],
)
def test_github_repository_accepts_common_remote_formats(remote):
    assert github._github_repository(remote) == ("acme", "shop")


def test_github_repository_rejects_non_github_remote():
    with pytest.raises(GitHubIntegrationError, match="must point to github.com"):
        github._github_repository("https://example.com/acme/shop.git")


def test_incident_branch_name_is_safe_and_deterministic():
    first = github.incident_branch_name("incident/with spaces", 12)

    assert first == "zea/incident-with-spaces-12"
    assert github.incident_branch_name("incident/with spaces", 12) == first


def test_patch_publish_rejects_files_outside_verified_list(tmp_path, monkeypatch):
    repo, _bare, source = make_repository(tmp_path)
    mock_github_origin_and_api(monkeypatch, repo)
    branch = github.incident_branch_name("inc-1", 8)
    target = github.prepare_resolve_branch(repo, branch, "test-token")
    (repo / "README.md").write_text("unrelated\n", encoding="utf-8")
    source.write_text(
        "package checkout\n\nfunc valid() bool { return true }\n",
        encoding="utf-8",
    )

    with pytest.raises(GitHubIntegrationError, match="outside the verified patch"):
        github.create_pull_request(
            repo,
            target,
            "inc-1",
            8,
            9,
            ["src/checkout/main.go"],
            {
                "src/checkout/main.go": hashlib.sha256(
                    source.read_bytes()
                ).hexdigest()
            },
            "test-token",
        )


def test_patch_publish_rejects_file_changed_after_application(tmp_path, monkeypatch):
    repo, _bare, source = make_repository(tmp_path)
    mock_github_origin_and_api(monkeypatch, repo)
    branch = github.incident_branch_name("inc-1", 9)
    target = github.prepare_resolve_branch(repo, branch, "test-token")
    source.write_text(
        "package checkout\n\nfunc valid() bool { return true }\n",
        encoding="utf-8",
    )
    expected_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    source.write_text(
        "package checkout\n\nfunc valid() bool { return false }\n",
        encoding="utf-8",
    )

    with pytest.raises(GitHubIntegrationError, match="changed after it was applied"):
        github.create_pull_request(
            repo,
            target,
            "inc-1",
            9,
            10,
            ["src/checkout/main.go"],
            {"src/checkout/main.go": expected_hash},
            "test-token",
        )
