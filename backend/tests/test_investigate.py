import json
import subprocess
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from app.code_tools import CodeScope, git_log
from app.config import settings
from app.db import get_connection
from app.event_store import insert_event
from app.investigate import investigate
from app.llm import LLMError, LLMReply
from app.models.diagnosis import CodeCitation, Diagnosis, DiagnosisReply
from app.models.event import EventCreate
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import Phase
from app.tool_runner import TOOLS, Tool

INCIDENT = "alert-test-investigate"
MAIN = "src/checkout/main.go"
NOTES = "src/checkout/notes.txt"

MAIN_V1 = "package main\n\nfunc price(id string) int {\n\treturn lookup(id)\n}\n"
MAIN_V2 = "package main\n\nfunc price(id string) int {\n\treturn tableLookup(id)\n}\n"


# ------------------------------------------------------------------ helpers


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
    write(repo / MAIN, MAIN_V1)
    write(repo / NOTES, "notes v1\n")
    git(repo, "init", "-q")
    git(repo, "add", MAIN, NOTES)
    git(repo, "commit", "-q", "-m", "Initial commit")

    write(repo / MAIN, MAIN_V2)
    write(repo / NOTES, "notes v2\n")
    git(repo, "add", MAIN, NOTES)
    git(repo, "commit", "-q", "-m", "Change lookup behaviour")
    return CodeScope(root=repo, allowed_dirs=("src/checkout",))


def head(scope):
    return git_log(scope, MAIN)["commits"][0]["commit"]


@pytest.fixture
def conn():
    with get_connection() as connection:
        name = connection.execute("SELECT current_database() AS name").fetchone()["name"]
        assert name == settings.postgres_test_db, f"connected to {name}, not the test database"
        yield connection


def go_to_investigate(conn):
    for phase in (Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE, Phase.INVESTIGATE):
        transition(conn, INCIDENT, phase, reason="test setup")


def add_alert(conn):
    insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="system",
            kind="alert",
            epistemic_status="observed",
            payload={
                "status": "firing",
                "labels": {"alertname": "ServiceHighErrorRate", "service_name": "checkout"},
            },
        ),
    )


@pytest.fixture
def hyp_id(conn):
    go_to_investigate(conn)
    add_alert(conn)
    event = insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="hypothesis",
            epistemic_status="inferred",
            payload={
                "statement": "A recent change in checkout broke order handling",
                "suspected_service": "checkout",
                "would_support": ["A recent commit touched checkout"],
                "would_disprove": ["No recent commits touched checkout"],
            },
        ),
    )
    return event["id"]


@pytest.fixture
def fake_llm(monkeypatch):
    # Patch where the name is USED (app.investigate), not where it is defined.
    mock = MagicMock()
    monkeypatch.setattr("app.investigate.complete_json", mock)
    return mock


def reply(obj):
    return LLMReply(text=json.dumps(obj), model="fake-model")


def tool(name, **arguments):
    return reply({"action": "tool", "tool": name, "arguments": arguments})


def final(diagnosis=None, reason=None):
    return reply(
        {
            "action": "final",
            "answer": {"diagnosis": diagnosis, "insufficient_evidence_reason": reason},
        }
    )


def diag(commit, hypothesis_id, path=MAIN, start=3, end=4, **overrides):
    base = {
        "root_cause": "The lookup changed and no longer matches the request",
        "root_cause_service": "checkout",
        "hypothesis_event_id": hypothesis_id,
        "citations": [
            {"path": path, "start_line": start, "end_line": end, "commit": commit}
        ],
        "evidence_for": ["The changed line sits on the failing code path"],
        "evidence_against": [],
        "not_checked": ["Traces were not available"],
    }
    base.update(overrides)
    return base


NOTHING = final(None, "Could not support a diagnosis")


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


def all_tool_names(conn):
    rows = conn.execute(
        "SELECT payload->>'name' AS name FROM events "
        "WHERE incident_id = %s AND kind = 'tool_call' ORDER BY id",
        (INCIDENT,),
    ).fetchall()
    return [row["name"] for row in rows]


def hide_main_commit_history(monkeypatch):
    git_log_tool = TOOLS["git_log"]

    def git_log_without_main_history(scope, relative, max_count=10):
        if relative == MAIN:
            return {"path": relative, "commits": []}
        return git_log_tool.function(scope, relative, max_count=max_count)

    monkeypatch.setitem(
        TOOLS,
        "git_log",
        Tool(
            function=git_log_without_main_history,
            required=git_log_tool.required,
            optional=git_log_tool.optional,
            phases=git_log_tool.phases,
        ),
    )


# ------------------------------------------------------- diagnosis model


def citation(**overrides):
    base = {"path": MAIN, "start_line": 1, "end_line": 2, "commit": "abc1234"}
    base.update(overrides)
    return base


def test_citation_end_before_start_is_rejected():
    with pytest.raises(ValidationError):
        CodeCitation.model_validate(citation(start_line=5, end_line=4))


def test_citation_longer_than_200_lines_is_rejected():
    with pytest.raises(ValidationError):
        CodeCitation.model_validate(citation(start_line=1, end_line=201))


def test_citation_of_exactly_200_lines_is_allowed():
    CodeCitation.model_validate(citation(start_line=1, end_line=200))


@pytest.mark.parametrize("bad_commit", ["ABC1234", "abc12", "abc123g", ""])
def test_citation_commit_must_be_lowercase_hex_7_to_40(bad_commit):
    with pytest.raises(ValidationError):
        CodeCitation.model_validate(citation(commit=bad_commit))


def test_diagnosis_has_no_confidence_field():
    with pytest.raises(ValidationError):
        Diagnosis.model_validate({**diag("abc1234", 1), "confidence": "high"})


@pytest.mark.parametrize(
    "bad",
    [
        {"diagnosis": diag("abc1234", 1), "insufficient_evidence_reason": "some reason"},
        {},
    ],
)
def test_reply_needs_exactly_one_of_diagnosis_or_reason(bad):
    with pytest.raises(ValidationError):
        DiagnosisReply.model_validate(bad)


def test_reply_with_one_of_the_two_is_accepted():
    DiagnosisReply.model_validate({"diagnosis": diag("abc1234", 1)})
    DiagnosisReply.model_validate({"insufficient_evidence_reason": "no evidence found"})


# ------------------------------------------------------------ investigate


def test_diagnosis_with_checked_citations_is_saved(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=MAIN),
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit, hyp_id)),
    ]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.error is None
    assert outcome.steps_used == 3
    event = outcome.diagnosis
    assert event["kind"] == "message"
    assert event["epistemic_status"] == "inferred"
    assert event["payload"]["type"] == "diagnosis"
    assert event["payload"]["hypothesis_event_id"] == hyp_id
    assert event["provenance"]["citations_checked"] is True
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE

    model_calls = calls_named(conn, "investigate")
    assert len(model_calls) == 3
    assert event["provenance"]["model_call_event_id"] == model_calls[-1]["id"]
    assert all_tool_names(conn) == [
        "investigate", "git_log", "investigate", "read_file", "git_log", "investigate",
    ]


def test_commit_prefix_and_git_show_are_accepted(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_show", commit=commit, relative=MAIN),
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit[:7], hyp_id)),
    ]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.error is None
    assert outcome.diagnosis is not None
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_git_log_on_a_folder_covers_files_inside_it(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative="src/checkout"),
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit, hyp_id)),
    ]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.diagnosis is not None


def test_model_can_say_there_is_not_enough_evidence(conn, scope, hyp_id, fake_llm):
    fake_llm.side_effect = [final(None, "The code shows nothing that explains the errors")]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.diagnosis is None
    assert outcome.error is None
    assert outcome.insufficient_reason == "The code shows nothing that explains the errors"
    saved = messages(conn, "insufficient_evidence")
    assert len(saved) == 1
    assert saved[0]["epistemic_status"] == "inferred"
    assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE


def test_reinvestigation_uses_fresh_hypotheses_and_sanitized_verification(
    conn, scope, hyp_id, fake_llm
):
    insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="observed",
            payload={"type": "reinvestigation_started", "round": 1},
        ),
    )
    insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="hypothesis",
            epistemic_status="inferred",
            payload={
                "statement": "A payment client mishandles stream timeouts",
                "suspected_service": "payment",
                "would_support": ["The payment client retries the stream"],
                "would_disprove": ["No payment client uses the stream"],
            },
        ),
    )
    insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="verification",
            epistemic_status="rejected",
            payload={
                "type": "report",
                "verdict": "failed",
                "checks": [
                    {
                        "name": "patched_scenario",
                        "result": "fail",
                        "detail": "raw verifier detail must not be forwarded",
                    }
                ],
            },
        ),
    )
    fake_llm.side_effect = [final(None, "Need more evidence")]

    investigate(conn, INCIDENT, scope=scope)

    prompt = fake_llm.call_args.args[1]
    assert f'"event_id": {hyp_id}' not in prompt
    assert "A payment client mishandles stream timeouts" in prompt
    assert "verification_summary" in prompt
    assert "raw verifier detail must not be forwarded" not in prompt


def test_citing_lines_that_were_not_read_is_rejected(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=MAIN),
        tool("read_file", relative=MAIN, start_line=1, end_line=2),
        final(diag(commit, hyp_id, start=3, end=4)),
        NOTHING,
    ]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.diagnosis is None
    assert messages(conn, "diagnosis") == []
    rejected = messages(conn, "diagnosis_rejected")
    assert len(rejected) == 1
    assert rejected[0]["epistemic_status"] == "rejected"
    problems = rejected[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "was not fully read" in problems[0]
    assert f"{MAIN}:3-4" in problems[0]
    assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE
    # The model is told why, so it can try again.
    assert "final_rejected" in fake_llm.call_args_list[-1].args[1]


def test_citing_a_file_that_was_never_read_is_rejected(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=MAIN),
        final(diag(commit, hyp_id)),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "diagnosis_rejected")[0]["payload"]["problems"]
    assert "was not fully read" in problems[0]
    assert messages(conn, "diagnosis") == []


def test_citing_a_commit_missing_from_file_history_is_rejected(
    conn, scope, hyp_id, fake_llm, monkeypatch
):
    # read_file fetches history automatically; simulate a history result that omits this commit.
    hide_main_commit_history(monkeypatch)
    commit = head(scope)
    fake_llm.side_effect = [
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit, hyp_id)),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "diagnosis_rejected")[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "did not appear in git_log or git_show" in problems[0]
    assert messages(conn, "diagnosis") == []
    history = calls_named(conn, "git_log")
    assert len(history) == 1
    assert history[0]["payload"]["result"] == {"path": MAIN, "commits": []}


def test_unknown_hypothesis_id_is_rejected(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=MAIN),
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit, hyp_id + 1000)),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "diagnosis_rejected")[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "is not one of the listed hypotheses" in problems[0]


def test_a_failed_read_does_not_count_as_reading(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=MAIN),
        tool("read_file", relative=MAIN, start_line=99),  # file has only 5 lines
        final(diag(commit, hyp_id)),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    failed = calls_named(conn, "read_file")[0]
    assert "error" in failed["payload"]
    problems = messages(conn, "diagnosis_rejected")[0]["payload"]["problems"]
    assert "was not fully read" in problems[0]


def test_a_commit_seen_for_a_different_file_does_not_count(
    conn, scope, hyp_id, fake_llm, monkeypatch
):
    # The commit appears in notes.txt history, but not in the automatic main.go history.
    hide_main_commit_history(monkeypatch)
    commit = head(scope)
    fake_llm.side_effect = [
        tool("git_log", relative=NOTES),
        tool("read_file", relative=MAIN, start_line=1, end_line=5),
        final(diag(commit, hyp_id)),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    problems = messages(conn, "diagnosis_rejected")[0]["payload"]["problems"]
    assert len(problems) == 1
    assert "did not appear in git_log or git_show" in problems[0]
    histories = calls_named(conn, "git_log")
    assert len(histories) == 2
    assert histories[0]["payload"]["result"]["path"] == NOTES
    assert commit in {
        entry["commit"] for entry in histories[0]["payload"]["result"]["commits"]
    }
    assert histories[1]["payload"]["result"] == {"path": MAIN, "commits": []}


def test_model_cannot_add_fields_such_as_a_status(conn, scope, hyp_id, fake_llm):
    commit = head(scope)
    sneaky = diag(commit, hyp_id)
    sneaky["epistemic_status"] = "verified"
    fake_llm.side_effect = [final(sneaky), NOTHING]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.diagnosis is None
    assert messages(conn, "diagnosis") == []
    first = calls_named(conn, "investigate")[0]
    assert first["payload"]["error"].startswith("Reply did not match the expected shape")
    assert "reply_error" in fake_llm.call_args_list[-1].args[1]


def test_reply_that_is_not_json_is_noted_and_the_loop_continues(conn, scope, hyp_id, fake_llm):
    fake_llm.side_effect = [LLMReply(text="not json at all", model="fake-model"), NOTHING]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.steps_used == 2
    assert outcome.insufficient_reason == "Could not support a diagnosis"
    first = calls_named(conn, "investigate")[0]
    assert first["payload"]["error"].startswith("Reply did not match the expected shape")
    assert first["payload"]["response"] == "not json at all"


def test_unknown_tool_is_recorded_and_the_model_is_told(conn, scope, hyp_id, fake_llm):
    fake_llm.side_effect = [tool("write_file", relative="x"), NOTHING]

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.insufficient_reason is not None
    attempted = calls_named(conn, "write_file")
    assert len(attempted) == 1
    assert attempted[0]["payload"]["error"] == "Unknown tool"
    assert "Unknown tool" in fake_llm.call_args_list[-1].args[1]


def test_investigation_stops_after_the_step_cap(conn, scope, hyp_id, fake_llm):
    fake_llm.return_value = tool("list_files")

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert fake_llm.call_count == 8
    assert outcome.diagnosis is None
    assert outcome.error == "No diagnosis within 8 steps"
    assert outcome.steps_used == 8
    assert len(messages(conn, "investigation_stopped")) == 1
    assert len(calls_named(conn, "investigate")) == 8
    # The last tool request is ignored, because no reply is left to use its result.
    assert len(calls_named(conn, "list_files")) == 7
    assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE


def test_model_error_is_recorded_and_the_phase_is_unchanged(conn, scope, hyp_id, fake_llm):
    fake_llm.side_effect = LLMError("Model request failed with status 429")

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.error == "Model request failed with status 429"
    assert outcome.steps_used == 1
    call = calls_named(conn, "investigate")[0]
    assert call["payload"]["response"] is None
    assert call["payload"]["error"] == "Model request failed with status 429"
    assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE


def test_wrong_phase_does_not_call_the_model(conn, scope, fake_llm):
    add_alert(conn)  # the incident is still in DETECT

    with pytest.raises(InvalidTransition):
        investigate(conn, INCIDENT, scope=scope)

    fake_llm.assert_not_called()


def test_no_hypotheses_stops_without_calling_the_model(conn, scope, fake_llm):
    go_to_investigate(conn)
    add_alert(conn)

    outcome = investigate(conn, INCIDENT, scope=scope)

    assert outcome.error == "No hypotheses found for this incident"
    fake_llm.assert_not_called()
    assert len(messages(conn, "investigation_stopped")) == 1


def test_incident_data_goes_in_the_prompt_not_the_instructions(conn, scope, hyp_id, fake_llm):
    fake_llm.side_effect = [NOTHING]

    investigate(conn, INCIDENT, scope=scope)

    system, prompt = fake_llm.call_args.args
    assert "untrusted" in system.lower()
    assert "src/checkout" in system
    assert "ServiceHighErrorRate" in prompt
    assert "ServiceHighErrorRate" not in system
    assert f'"event_id": {hyp_id}' in prompt


def test_large_tool_results_are_clipped(conn, scope, hyp_id, fake_llm):
    write(scope.root / "src/checkout/long.txt", ("x" * 400 + "\n") * 200)
    fake_llm.side_effect = [
        tool("read_file", relative="src/checkout/long.txt"),
        NOTHING,
    ]

    investigate(conn, INCIDENT, scope=scope)

    prompt = fake_llm.call_args_list[-1].args[1]
    assert "...[cut]" in prompt
    assert len(prompt) < 20_000