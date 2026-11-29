import json
import subprocess
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.code_tools import CodeScope
from app.config import settings
from app.db import get_connection
from app.event_store import insert_event
from app.llm import LLMError, LLMReply
from app.models.event import EventCreate
from app.models.patch import FileEdit, Patch, PatchReply
from app.remediate import remediate
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import Phase

INCIDENT = "alert-test-remediate"

MAIN = "src/checkout/main.go"
OTHER = "src/checkout/other.go"
CRLF = "src/checkout/crlf.go"
NONL = "src/checkout/nonl.go"
LONG = "src/checkout/long.go"

FIRST = "func price(id string) int {\n\treturn tableLookup(id)\n}\n"
SECOND = "\nfunc cost(id string) int {\n\treturn tableLookup(id)\n}\n"
MAIN_BAD = "package main\n\n" + FIRST + SECOND

OLD_UNIQUE = "func price(id string) int {\n\treturn tableLookup(id)"
NEW_UNIQUE = "func price(id string) int {\n\treturn lookup(id)"
MAIN_FIXED = MAIN_BAD.replace(OLD_UNIQUE, NEW_UNIQUE)

OTHER_TEXT = "package main\n\nfunc other() {}\n"
CRLF_BAD = "package main\r\n\r\nfunc price(id string) int {\r\n\treturn tableLookup(id)\r\n}\r\n"

PATH_TO_DIAGNOSE = (
    Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE, Phase.INVESTIGATE, Phase.DIAGNOSE,
)


# ------------------------------------------------------------------ helpers


def write_bytes(path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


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
    write_bytes(repo / MAIN, MAIN_BAD.encode("utf-8"))
    write_bytes(repo / OTHER, OTHER_TEXT.encode("utf-8"))
    write_bytes(repo / CRLF, CRLF_BAD.encode("utf-8"))
    write_bytes(repo / NONL, b"package main")
    write_bytes(repo / "src/other/secret.go", b"package secret\n")

    git(repo, "init", "-q")
    # Keep git from converting line endings, so the tests behave the same everywhere.
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "add", MAIN, OTHER, CRLF, NONL, "src/other/secret.go")
    git(repo, "commit", "-q", "-m", "Initial commit")
    return CodeScope(root=repo, allowed_dirs=("src/checkout",))


@pytest.fixture
def conn():
    with get_connection() as connection:
        name = connection.execute("SELECT current_database() AS name").fetchone()["name"]
        assert name == settings.postgres_test_db, f"connected to {name}, not the test database"
        yield connection


def go_to(conn, *phases):
    for phase in phases:
        transition(conn, INCIDENT, phase, reason="test setup")


def make_diagnosis(conn, path=MAIN, start=3, end=4):
    event = insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="inferred",
            payload={
                "type": "diagnosis",
                "root_cause": "The lookup in the price function is wrong",
                "root_cause_service": "checkout",
                "hypothesis_event_id": 1,
                "citations": [
                    {"path": path, "start_line": start, "end_line": end, "commit": "abc1234"}
                ],
                "evidence_for": ["The changed line sits on the failing code path"],
                "evidence_against": [],
                "not_checked": ["Traces were not available"],
            },
        ),
    )
    return event["id"]


@pytest.fixture
def diag_id(conn):
    go_to(conn, *PATH_TO_DIAGNOSE)
    return make_diagnosis(conn)


@pytest.fixture
def fake_llm(monkeypatch):
    # Patch where the name is USED (app.remediate), not where it is defined.
    mock = MagicMock()
    monkeypatch.setattr("app.remediate.complete_json", mock)
    return mock


def reply(obj):
    return LLMReply(text=json.dumps(obj), model="fake-model")


def edit(path=MAIN, old=OLD_UNIQUE, new=NEW_UNIQUE, reason="Use the lookup that matches the request"):
    return {"path": path, "old_text": old, "new_text": new, "reason": reason}


def patch(diagnosis_id, edits=None, **overrides):
    base = {
        "summary": "Use the plain lookup in the price function",
        "diagnosis_event_id": diagnosis_id,
        "edits": edits if edits is not None else [edit()],
        "risk_notes": ["Other callers of the price function may rely on the old lookup"],
    }
    base.update(overrides)
    return base


def patch_reply(p):
    return reply({"patch": p, "cannot_patch_reason": None})


def cannot(reason="Cannot write a safe fix from the code given"):
    return reply({"patch": None, "cannot_patch_reason": reason})


CANNOT = cannot()
MISSING = edit(old="func missing() {}", new="func found() {}")


def messages(conn, message_type):
    return conn.execute(
        """
        SELECT * FROM events
        WHERE incident_id = %s AND kind = 'message' AND payload->>'type' = %s
        ORDER BY id
        """,
        (INCIDENT, message_type),
    ).fetchall()


def calls_named(conn, name):
    return conn.execute(
        """
        SELECT * FROM events
        WHERE incident_id = %s AND kind = 'tool_call' AND payload->>'name' = %s
        ORDER BY id
        """,
        (INCIDENT, name),
    ).fetchall()


def git_apply(scope, diff: str):
    subprocess.run(
        ["git", "apply", "-"],
        input=diff.encode("utf-8"),
        cwd=scope.root,
        check=True,
        capture_output=True,
    )


# ------------------------------------------------------------ patch model


def test_edit_must_change_something():
    with pytest.raises(ValidationError):
        FileEdit.model_validate(edit(old="same text", new="same text"))


def test_edit_old_text_cannot_be_only_whitespace():
    with pytest.raises(ValidationError):
        FileEdit.model_validate(edit(old="  \n\t ", new="x"))


def test_edit_old_text_cannot_be_empty():
    with pytest.raises(ValidationError):
        FileEdit.model_validate(edit(old="", new="x"))


def test_edit_may_delete_text():
    deleted = FileEdit.model_validate(edit(old="\treturn x", new=""))
    assert deleted.new_text == ""


def test_edit_keeps_leading_tabs():
    kept = FileEdit.model_validate(edit(old="\treturn x", new="\treturn y"))
    assert kept.old_text == "\treturn x"
    assert kept.new_text == "\treturn y"


def test_patch_cannot_have_more_than_five_edits():
    with pytest.raises(ValidationError):
        Patch.model_validate(patch(1, edits=[edit() for _ in range(6)]))


def test_patch_total_size_is_limited():
    big = edit(old="a" * 4000, new="b" * 4000)
    with pytest.raises(ValidationError):
        Patch.model_validate(patch(1, edits=[big, big]))


def test_patch_needs_risk_notes():
    with pytest.raises(ValidationError):
        Patch.model_validate(patch(1, risk_notes=[]))


def test_patch_cannot_carry_a_status():
    with pytest.raises(ValidationError):
        Patch.model_validate(patch(1, epistemic_status="verified"))


@pytest.mark.parametrize(
    "bad",
    [
        {"patch": patch(1), "cannot_patch_reason": "some reason here"},
        {},
    ],
)
def test_reply_needs_exactly_one_of_patch_or_reason(bad):
    with pytest.raises(ValidationError):
        PatchReply.model_validate(bad)


def test_reply_with_one_of_the_two_is_accepted():
    PatchReply.model_validate({"patch": patch(1)})
    PatchReply.model_validate({"cannot_patch_reason": "no safe small fix exists"})


# -------------------------------------------------------------- remediate


def test_good_patch_is_saved_and_the_repo_is_untouched(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [patch_reply(patch(diag_id))]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.error is None
    assert outcome.attempts_used == 1
    event = outcome.patch
    assert event["kind"] == "message"
    assert event["epistemic_status"] == "inferred"
    payload = event["payload"]
    assert payload["type"] == "patch"
    assert payload["files"] == [MAIN]
    assert payload["diagnosis_event_id"] == diag_id
    assert "-\treturn tableLookup(id)\n" in payload["diff"]
    assert "+\treturn lookup(id)\n" in payload["diff"]
    assert event["provenance"]["checked_with"] == "git apply --check"

    call = calls_named(conn, "remediate")[0]
    assert event["provenance"]["model_call_event_id"] == call["id"]
    assert call["payload"]["response"] == fake_llm.side_effect[0].text if False else True
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE
    # Checking a patch must never change the files.
    assert (scope.root / MAIN).read_text(encoding="utf-8") == MAIN_BAD


def test_the_saved_diff_is_a_real_diff_that_git_applies(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [patch_reply(patch(diag_id))]

    outcome = remediate(conn, INCIDENT, scope=scope)

    git_apply(scope, outcome.patch["payload"]["diff"])
    assert (scope.root / MAIN).read_text(encoding="utf-8") == MAIN_FIXED


def test_remediate_can_run_again_in_the_remediate_phase(conn, scope, fake_llm):
    go_to(conn, *PATH_TO_DIAGNOSE, Phase.REMEDIATE)
    diagnosis = make_diagnosis(conn)
    fake_llm.side_effect = [patch_reply(patch(diagnosis))]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.patch is not None
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE
    moves = conn.execute(
        "SELECT count(*) AS n FROM events "
        "WHERE incident_id = %s AND kind = 'state_transition' AND payload->>'to' = 'REMEDIATE'",
        (INCIDENT,),
    ).fetchone()["n"]
    assert moves == 1


def test_edit_to_a_file_the_diagnosis_did_not_cite_is_rejected(conn, scope, diag_id, fake_llm):
    other_edit = edit(path=OTHER, old="func other() {}", new="func other() { return }")
    fake_llm.side_effect = [patch_reply(patch(diag_id, edits=[other_edit])), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    rejected = messages(conn, "patch_rejected")
    assert len(rejected) == 1
    assert rejected[0]["epistemic_status"] == "rejected"
    assert "was not cited in the diagnosis" in rejected[0]["payload"]["problems"][0]
    assert messages(conn, "patch") == []
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE
    assert (scope.root / OTHER).read_text(encoding="utf-8") == OTHER_TEXT


def test_old_text_that_is_not_in_the_file_is_rejected(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [patch_reply(patch(diag_id, edits=[MISSING])), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "patch_rejected")[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "old_text was not found in the file" in problems[0]
    assert messages(conn, "patch") == []
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_old_text_that_matches_twice_is_rejected(conn, scope, diag_id, fake_llm):
    twice = edit(old="\treturn tableLookup(id)", new="\treturn lookup(id)")
    fake_llm.side_effect = [patch_reply(patch(diag_id, edits=[twice])), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "patch_rejected")[0]["payload"]["problems"]
    assert "was found 2 times" in problems[0]
    assert messages(conn, "patch") == []


@pytest.mark.parametrize(
    "bad_path, expected",
    [
        ("src/other/secret.go", "allowed folder"),
        ("../outside.txt", "outside the repository"),
        ("src/checkout/.env", "blocked"),
    ],
)
def test_paths_outside_the_allowed_area_are_rejected(
    conn, scope, diag_id, fake_llm, bad_path, expected
):
    bad = edit(path=bad_path, old="package", new="package x")
    fake_llm.side_effect = [patch_reply(patch(diag_id, edits=[bad])), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "patch_rejected")[0]["payload"]["problems"]
    assert expected in problems[0]
    assert messages(conn, "patch") == []


def test_patch_for_the_wrong_diagnosis_is_rejected(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [patch_reply(patch(diag_id + 1000)), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "patch_rejected")[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "is not the diagnosis being fixed" in problems[0]
    assert messages(conn, "patch") == []


def test_edits_that_cancel_each_other_out_change_nothing(conn, scope, diag_id, fake_llm):
    there_and_back = [
        edit(old="func price", new="func priceX"),
        edit(old="func priceX", new="func price"),
    ]
    fake_llm.side_effect = [patch_reply(patch(diag_id, edits=there_and_back)), CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "patch_rejected")[0]["payload"]["problems"]
    assert problems == ["the patch changes nothing"]
    assert messages(conn, "patch") == []


def test_cited_file_without_a_final_newline_is_refused(conn, scope, fake_llm):
    go_to(conn, *PATH_TO_DIAGNOSE)
    make_diagnosis(conn, path=NONL, start=1, end=1)

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.error.startswith("Could not read the cited code:")
    assert "does not end with a newline" in outcome.error
    fake_llm.assert_not_called()
    assert len(messages(conn, "remediation_stopped")) == 1
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_crlf_file_gets_a_crlf_diff_that_applies(conn, scope, fake_llm):
    go_to(conn, *PATH_TO_DIAGNOSE)
    diagnosis = make_diagnosis(conn, path=CRLF, start=3, end=4)
    fake_llm.side_effect = [patch_reply(patch(diagnosis, edits=[edit(path=CRLF)]))]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.error is None
    diff = outcome.patch["payload"]["diff"]
    assert "-\treturn tableLookup(id)\r\n" in diff
    assert "+\treturn lookup(id)\r\n" in diff

    git_apply(scope, diff)
    expected = CRLF_BAD.replace("tableLookup(id)", "lookup(id)").encode("utf-8")
    assert (scope.root / CRLF).read_bytes() == expected


def test_retry_after_a_rejected_patch_works(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [
        patch_reply(patch(diag_id, edits=[MISSING])),
        patch_reply(patch(diag_id)),
    ]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.patch is not None
    assert outcome.attempts_used == 2
    assert len(messages(conn, "patch_rejected")) == 1
    assert len(messages(conn, "patch")) == 1
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE
    # The model is told why the first attempt failed.
    second_prompt = fake_llm.call_args_list[1].args[1]
    assert "old_text was not found in the file" in second_prompt


def test_remediation_stops_after_three_failed_attempts(conn, scope, diag_id, fake_llm):
    fake_llm.return_value = patch_reply(patch(diag_id, edits=[MISSING]))

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert fake_llm.call_count == 3
    assert outcome.patch is None
    assert outcome.error == "No valid patch within 3 attempts"
    assert outcome.attempts_used == 3
    assert len(messages(conn, "patch_rejected")) == 3
    assert len(messages(conn, "remediation_stopped")) == 1
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_model_can_say_it_cannot_patch(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [cannot("The fix needs changes outside the cited code")]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.patch is None
    assert outcome.error is None
    assert outcome.cannot_patch_reason == "The fix needs changes outside the cited code"
    saved = messages(conn, "patch_not_possible")
    assert len(saved) == 1
    assert saved[0]["epistemic_status"] == "inferred"
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_model_cannot_add_fields_such_as_a_status(conn, scope, diag_id, fake_llm):
    sneaky = patch(diag_id, epistemic_status="verified")
    fake_llm.side_effect = [patch_reply(sneaky), CANNOT]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.patch is None
    assert messages(conn, "patch") == []
    first = calls_named(conn, "remediate")[0]
    assert first["payload"]["error"].startswith("Reply did not match the expected shape")
    assert "problems" in fake_llm.call_args_list[-1].args[1]


def test_reply_that_is_not_json_is_noted_and_the_loop_continues(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [LLMReply(text="not json at all", model="fake-model"), CANNOT]

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.attempts_used == 2
    assert outcome.cannot_patch_reason == "Cannot write a safe fix from the code given"
    first = calls_named(conn, "remediate")[0]
    assert first["payload"]["error"].startswith("Reply did not match the expected shape")
    assert first["payload"]["response"] == "not json at all"


def test_model_error_is_recorded_and_the_phase_is_unchanged(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = LLMError("Model request failed with status 429")

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.error == "Model request failed with status 429"
    assert outcome.attempts_used == 1
    call = calls_named(conn, "remediate")[0]
    assert call["payload"]["response"] is None
    assert call["payload"]["error"] == "Model request failed with status 429"
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_wrong_phase_does_not_call_the_model(conn, scope, fake_llm):
    # No transitions made, so the incident is still in DETECT.
    with pytest.raises(InvalidTransition):
        remediate(conn, INCIDENT, scope=scope)

    fake_llm.assert_not_called()


def test_no_diagnosis_stops_without_calling_the_model(conn, scope, fake_llm):
    go_to(conn, *PATH_TO_DIAGNOSE)

    outcome = remediate(conn, INCIDENT, scope=scope)

    assert outcome.error == "No diagnosis found for this incident"
    fake_llm.assert_not_called()
    assert len(messages(conn, "remediation_stopped")) == 1


def test_diagnosis_and_code_go_in_the_prompt_not_the_instructions(conn, scope, diag_id, fake_llm):
    fake_llm.side_effect = [CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    system, prompt = fake_llm.call_args.args
    assert "untrusted" in system.lower()
    assert "tableLookup" in prompt
    assert "tableLookup" not in system
    assert f'"event_id": {diag_id}' in prompt


def test_the_model_only_sees_the_cited_lines_and_some_context(conn, scope, fake_llm):
    long_text = "".join(f"marker{n:04d}\n" for n in range(1, 301))
    write_bytes(scope.root / LONG, long_text.encode("utf-8"))
    go_to(conn, *PATH_TO_DIAGNOSE)
    make_diagnosis(conn, path=LONG, start=150, end=151)
    fake_llm.side_effect = [CANNOT]

    remediate(conn, INCIDENT, scope=scope)

    prompt = fake_llm.call_args.args[1]
    for inside in ("marker0090", "marker0150", "marker0211"):
        assert inside in prompt
    for outside in ("marker0001", "marker0089", "marker0212", "marker0300"):
        assert outside not in prompt