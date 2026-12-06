import os
import re
import subprocess

import pytest

from app.code_tools import (
    CodeScope,
    ToolError,
    git_log,
    git_show,
    list_files,
    read_file,
    search_code,
)
from app.config import settings
from app.db import get_connection
from app.safe_paths import UnsafePath, resolve_inside
from app.state_machine import transition
from app.states import Phase
from app.tool_runner import READ_PHASES, TOOLS, run_tool

MAIN_V1 = "package main\n\nfunc price(id string) int {\n\treturn lookup(id)\n}\n"
MAIN_V2 = "package main\n\nfunc price(id string) int {\n\treturn tableLookup(id)\n}\n"
PAY_V1 = "package payment\n\nfunc charge() int {\n\treturn 1\n}\n"
PAY_V2 = "package payment\n\nfunc charge() int {\n\treturn 2\n}\n"

MAIN = "src/checkout/main.go"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def git(repo, *args):
    subprocess.run(
        [
            "git",
            "-c", "user.name=Test",
            "-c", "user.email=test@example.com",
            "-c", "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def scope(tmp_path):
    repo = tmp_path / "shop"
    write(repo / "src/checkout/main.go", MAIN_V1)
    write(repo / "src/checkout/notes.txt", "checkout notes\n")
    write(repo / "src/checkout/.env", "SECRETKEY=abc\n")
    write(repo / "src/checkout/server.pem", "PEMDATA\n")
    write(repo / "src/payment/pay.go", PAY_V1)
    write(repo / "src/other/secret.go", "needle_outside\n")
    write(repo / "outside.txt", "needle_outside ROOTSECRET\n")

    git(repo, "init", "-q")
    git(repo, "add", "src", "outside.txt")
    git(repo, "commit", "-q", "-m", "Initial commit")

    write(repo / "src/checkout/main.go", MAIN_V2)
    write(repo / "src/payment/pay.go", PAY_V2)
    git(repo, "add", "src/checkout/main.go", "src/payment/pay.go")
    git(repo, "commit", "-q", "-m", "Change lookup behaviour")

    return CodeScope(root=repo, allowed_dirs=("src/checkout", "src/payment"))


# ---------------------------------------------------------------- safe_paths


def test_allowed_path_resolves(scope):
    got = resolve_inside(scope.root, scope.allowed_dirs, MAIN)
    assert got == (scope.root / MAIN).resolve()


def test_missing_file_in_allowed_folder_still_resolves(scope):
    # Existence is the tool's job, not the path check's.
    got = resolve_inside(scope.root, scope.allowed_dirs, "src/checkout/nope.go")
    assert got == (scope.root / "src/checkout/nope.go").resolve()


@pytest.mark.parametrize(
    "requested",
    [
        "../outside.txt",
        "src/checkout/../../outside.txt",
        "src/checkout/../other/secret.go",
        "src/other/secret.go",
        "outside.txt",
        "src/checkoutevil/x.go",
        "src/checkout/.env",
        "src/checkout/.ENV",
        "src/checkout/.env.local",
        "src/checkout/server.pem",
        "src/checkout/.git/config",
        "",
        "src/checkout/main.go\x00.txt",
    ],
)
def test_unsafe_paths_are_rejected(scope, requested):
    with pytest.raises(UnsafePath):
        resolve_inside(scope.root, scope.allowed_dirs, requested)


def test_absolute_paths_are_rejected(scope):
    absolute = str((scope.root / MAIN).resolve())
    with pytest.raises(UnsafePath):
        resolve_inside(scope.root, scope.allowed_dirs, absolute)
    with pytest.raises(UnsafePath):
        resolve_inside(scope.root, scope.allowed_dirs, "C:\\Windows\\win.ini")


# ---------------------------------------------------------------- list_files


def test_list_files_at_root_shows_only_allowed_folders(scope):
    result = list_files(scope)
    assert [e["path"] for e in result["entries"]] == ["src/checkout", "src/payment"]
    assert result["truncated"] is False


def test_list_files_at_allowed_folder_parent_shows_only_allowed_children(scope):
    result = list_files(scope, "src")

    assert result == {
        "path": "src",
        "entries": [
            {"path": "src/checkout", "type": "dir"},
            {"path": "src/payment", "type": "dir"},
        ],
        "truncated": False,
    }


def test_list_files_hides_secrets(scope):
    names = [e["path"] for e in list_files(scope, "src/checkout")["entries"]]
    assert "src/checkout/main.go" in names
    assert "src/checkout/notes.txt" in names
    assert "src/checkout/.env" not in names
    assert "src/checkout/server.pem" not in names


def test_list_files_outside_allowed_folder_is_rejected(scope):
    with pytest.raises(UnsafePath):
        list_files(scope, "src/other")


def test_list_files_on_a_file_is_an_error(scope):
    with pytest.raises(ToolError):
        list_files(scope, MAIN)


# ----------------------------------------------------------------- read_file


def test_read_file_returns_numbered_lines(scope):
    result = read_file(scope, MAIN, start_line=3, end_line=4)
    assert result["path"] == MAIN
    assert result["lines"][0] == {"n": 3, "text": "func price(id string) int {"}
    assert result["lines"][1] == {"n": 4, "text": "\treturn tableLookup(id)"}
    assert result["total_lines"] == 5
    assert result["more_lines_after"] is True

    whole = read_file(scope, MAIN)
    assert len(whole["lines"]) == 5
    assert whole["more_lines_after"] is False


def test_read_file_refuses_env_file(scope):
    with pytest.raises(UnsafePath):
        read_file(scope, "src/checkout/.env")


def test_read_file_rejects_bad_line_numbers(scope):
    with pytest.raises(ToolError):
        read_file(scope, MAIN, start_line=0)
    with pytest.raises(ToolError):
        read_file(scope, MAIN, start_line=True)
    with pytest.raises(ToolError):
        read_file(scope, MAIN, start_line=3, end_line=2)
    with pytest.raises(ToolError):
        read_file(scope, MAIN, start_line=99)
    with pytest.raises(ToolError):
        read_file(scope, MAIN, end_line="5")


def test_read_file_caps_long_files(scope):
    write(scope.root / "src/checkout/long.txt", "".join(f"line {i}\n" for i in range(1, 501)))

    first = read_file(scope, "src/checkout/long.txt")
    assert len(first["lines"]) == 200
    assert first["end_line"] == 200
    assert first["total_lines"] == 500
    assert first["more_lines_after"] is True

    last = read_file(scope, "src/checkout/long.txt", start_line=450)
    assert last["end_line"] == 500
    assert last["more_lines_after"] is False


def test_read_file_rejects_binary_files(scope):
    (scope.root / "src/checkout/blob.bin").write_bytes(b"abc\x00def")
    with pytest.raises(ToolError):
        read_file(scope, "src/checkout/blob.bin")


def test_read_file_missing_file_is_an_error(scope):
    with pytest.raises(ToolError):
        read_file(scope, "src/checkout/nope.go")


def test_tools_reject_non_text_paths(scope):
    with pytest.raises(ToolError):
        read_file(scope, 5)


# --------------------------------------------------------------- search_code


def test_search_finds_text_ignoring_case(scope):
    result = search_code(scope, "LOOKUP")
    assert any(m["path"] == MAIN and m["line"] == 4 for m in result["matches"])
    assert result["truncated"] is False

    only_payment = search_code(scope, "return", "src/payment")
    assert {m["path"] for m in only_payment["matches"]} == {"src/payment/pay.go"}


def test_search_skips_secrets_and_files_outside_allowed_folders(scope):
    for needle in ("secretkey", "pemdata", "needle_outside", "rootsecret"):
        assert search_code(scope, needle)["matches"] == []


def test_search_rejects_short_or_non_text_patterns(scope):
    with pytest.raises(ToolError):
        search_code(scope, " a ")
    with pytest.raises(ToolError):
        search_code(scope, 5)


def test_search_outside_allowed_folder_is_rejected(scope):
    with pytest.raises(UnsafePath):
        search_code(scope, "needle", "src/other")
    with pytest.raises(UnsafePath):
        search_code(scope, "needle", "..")


def test_symlinks_cannot_escape(scope, tmp_path):
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("FARAWAY needle_outside\n", encoding="utf-8")
    try:
        os.symlink(scope.root / "outside.txt", scope.root / "src/checkout/link_in.txt")
        os.symlink(elsewhere, scope.root / "src/checkout/link_out.txt")
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlinks here (Windows needs Developer Mode or admin)")

    names = [e["path"] for e in list_files(scope, "src/checkout")["entries"]]
    assert "src/checkout/link_in.txt" not in names
    assert "src/checkout/link_out.txt" not in names

    with pytest.raises(UnsafePath):
        read_file(scope, "src/checkout/link_in.txt")
    with pytest.raises(UnsafePath):
        read_file(scope, "src/checkout/link_out.txt")

    assert search_code(scope, "faraway")["matches"] == []
    assert search_code(scope, "rootsecret")["matches"] == []


# ----------------------------------------------------------------------- git


def test_git_log_lists_newest_first(scope):
    commits = git_log(scope, MAIN)["commits"]
    assert [c["subject"] for c in commits] == ["Change lookup behaviour", "Initial commit"]
    assert all(re.fullmatch(r"[0-9a-f]{40}", c["commit"]) for c in commits)
    assert commits[0]["author"] == "Test"


def test_git_log_respects_max_count(scope):
    assert len(git_log(scope, MAIN, max_count=1)["commits"]) == 1
    for bad in (0, 21, True, "5"):
        with pytest.raises(ToolError):
            git_log(scope, MAIN, max_count=bad)


def test_git_log_refuses_blocked_and_disallowed_paths(scope):
    with pytest.raises(UnsafePath):
        git_log(scope, "src/other")
    with pytest.raises(UnsafePath):
        git_log(scope, "src/checkout/.env")


def test_git_show_is_limited_to_the_requested_path(scope):
    commit = git_log(scope, MAIN)["commits"][0]["commit"]
    for ref in (commit, commit[:7]):
        result = git_show(scope, ref, MAIN)
        assert "-\treturn lookup(id)" in result["diff"]
        assert "+\treturn tableLookup(id)" in result["diff"]
        assert "pay.go" not in result["diff"]
        assert result["truncated"] is False


@pytest.mark.parametrize(
    "bad_commit",
    ["--output=x", "HEAD", "abc", "ABCDEF1", "abc123; rm -rf", ""],
)
def test_git_show_rejects_anything_that_is_not_a_commit_hash(scope, bad_commit):
    with pytest.raises(ToolError):
        git_show(scope, bad_commit, MAIN)


def test_git_show_unknown_commit_is_an_error(scope):
    with pytest.raises(ToolError, match="git failed"):
        git_show(scope, "0123456789abcdef", MAIN)


def test_git_show_refuses_blocked_path(scope):
    commit = git_log(scope, MAIN)["commits"][0]["commit"]
    with pytest.raises(UnsafePath):
        git_show(scope, commit, "src/checkout/.env")


# --------------------------------------------------------------- tool_runner

INCIDENT = "alert-test-tools"
INVESTIGATE_PATH = (Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE, Phase.INVESTIGATE)


@pytest.fixture
def conn():
    with get_connection() as connection:
        name = connection.execute("SELECT current_database() AS name").fetchone()["name"]
        assert name == settings.postgres_test_db, f"connected to {name}, not the test database"
        yield connection


def go_to(conn, *phases):
    for phase in phases:
        transition(conn, INCIDENT, phase, reason="test setup")


def tool_events(conn):
    return conn.execute(
        "SELECT * FROM events WHERE incident_id = %s AND kind = 'tool_call' ORDER BY id",
        (INCIDENT,),
    ).fetchall()


def test_runner_runs_a_tool_and_records_it(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(
        conn, INCIDENT, "read_file",
        {"relative": MAIN, "start_line": 3, "end_line": 4},
        scope=scope,
    )

    assert outcome.ok is True
    assert outcome.error is None
    assert outcome.result["lines"][0]["n"] == 3

    events = tool_events(conn)
    assert len(events) == 1
    event = events[0]
    assert event["id"] == outcome.event["id"]
    assert event["actor"] == "zea"
    assert event["epistemic_status"] == "observed"
    assert event["payload"]["name"] == "read_file"
    assert event["payload"]["phase"] == "INVESTIGATE"
    assert event["payload"]["result"] == outcome.result
    assert "error" not in event["payload"]


def test_runner_blocks_tools_in_hypothesize_phase(conn, scope):
    go_to(conn, Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE)
    outcome = run_tool(conn, INCIDENT, "read_file", {"relative": MAIN}, scope=scope)

    assert outcome.ok is False
    assert outcome.result is None
    assert "not allowed in phase HYPOTHESIZE" in outcome.error
    event = tool_events(conn)[0]
    assert event["payload"]["error"] == outcome.error
    assert event["payload"]["result"] is None


@pytest.mark.parametrize("name", list(TOOLS))
def test_runner_blocks_every_tool_before_investigation(conn, scope, name):
    # No transitions made, so the incident is still in DETECT.
    outcome = run_tool(conn, INCIDENT, name, {}, scope=scope)

    assert outcome.ok is False
    assert "not allowed in phase DETECT" in outcome.error
    events = tool_events(conn)
    assert len(events) == 1
    assert events[0]["payload"]["name"] == name


def test_runner_rejects_unknown_tools(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)

    outcome = run_tool(conn, INCIDENT, "write_file", {"relative": "x"}, scope=scope)
    assert outcome.ok is False
    assert outcome.error == "Unknown tool"

    outcome = run_tool(conn, INCIDENT, 123, {}, scope=scope)
    assert outcome.ok is False
    assert outcome.error == "Unknown tool"

    names = [e["payload"]["name"] for e in tool_events(conn)]
    assert names == ["write_file", "invalid"]


def test_runner_rejects_unknown_arguments(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(
        conn, INCIDENT, "read_file", {"relative": MAIN, "scope": "evil"}, scope=scope
    )
    assert outcome.ok is False
    assert outcome.error == "Unknown arguments: scope"


def test_runner_rejects_missing_arguments(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(conn, INCIDENT, "read_file", {}, scope=scope)
    assert outcome.ok is False
    assert outcome.error == "Missing arguments: relative"


def test_runner_rejects_arguments_that_are_not_an_object(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(conn, INCIDENT, "read_file", [MAIN], scope=scope)
    assert outcome.ok is False
    assert outcome.error == "Arguments must be an object with text keys"


def test_runner_records_blocked_paths_as_failed_calls(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)

    escape = run_tool(conn, INCIDENT, "read_file", {"relative": "../outside.txt"}, scope=scope)
    assert escape.ok is False
    assert "outside the repository" in escape.error
    assert escape.result is None

    secret = run_tool(
        conn, INCIDENT, "read_file", {"relative": "src/checkout/.env"}, scope=scope
    )
    assert secret.ok is False
    assert "blocked" in secret.error

    events = tool_events(conn)
    assert len(events) == 2
    assert all("error" in e["payload"] for e in events)


def test_runner_does_not_store_huge_arguments(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(conn, INCIDENT, "read_file", {"relative": "x" * 3000}, scope=scope)

    assert outcome.ok is False
    assert "too large" in outcome.error
    logged = tool_events(conn)[0]["payload"]["arguments"]
    assert "_omitted" in logged
    assert "xxxx" not in str(logged)


def test_runner_does_not_store_arguments_that_are_not_json(conn, scope):
    go_to(conn, *INVESTIGATE_PATH)
    outcome = run_tool(conn, INCIDENT, "read_file", {"relative": {1, 2}}, scope=scope)

    assert outcome.ok is False
    assert outcome.error == "Arguments are too large or not valid JSON"
    logged = tool_events(conn)[0]["payload"]["arguments"]
    assert logged == {"_omitted": "arguments were not valid JSON"}


def test_every_tool_is_limited_to_read_phases():
    never = {
        Phase.DETECT, Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE,
        Phase.VERIFY, Phase.AWAIT_APPROVAL, Phase.RESOLVE, Phase.REPORT,
        Phase.ESCALATED,
    }
    assert READ_PHASES.isdisjoint(never)
    for tool in TOOLS.values():
        assert tool.phases <= READ_PHASES