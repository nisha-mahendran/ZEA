import json
from unittest.mock import MagicMock

import pytest

from app.config import settings
from app.db import get_connection
from app.event_store import insert_event
from app.hypothesize import generate_hypotheses
from app.llm import LLMError, LLMReply
from app.models.event import EventCreate
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import Phase

INCIDENT = "alert-test-hypothesize"
SHAPE_ERROR = "Model reply did not match the expected shape"


@pytest.fixture(autouse=True)
def only_test_database():
    # Safety guard: never let these tests touch the real "zea" database.
    with get_connection() as conn:
        name = conn.execute("SELECT current_database() AS name").fetchone()["name"]
    assert name == settings.postgres_test_db, f"connected to {name}, not the test database"


def hyp(**overrides):
    base = {
        "statement": "A recent deployment introduced a bug in the checkout service",
        "suspected_service": "checkout",
        "would_support": ["Errors start right after a deployment"],
        "would_disprove": ["Errors began before any deployment"],
    }
    base.update(overrides)
    return base


def reply_with(hypotheses):
    return LLMReply(text=json.dumps({"hypotheses": hypotheses}), model="fake-model")


@pytest.fixture
def fake_llm(monkeypatch):
    # Patch where the name is USED (app.hypothesize), not where it is defined.
    mock = MagicMock(
        return_value=reply_with(
            [
                hyp(),
                hyp(
                    statement="A downstream dependency is returning errors to checkout",
                    suspected_service="payment",
                ),
            ]
        )
    )
    monkeypatch.setattr("app.hypothesize.complete_json", mock)
    return mock


def make_incident(conn, with_evidence=True):
    if with_evidence:
        insert_event(
            conn,
            INCIDENT,
            EventCreate(
                actor="system",
                kind="alert",
                epistemic_status="observed",
                payload={
                    "status": "firing",
                    "labels": {
                        "alertname": "ServiceHighErrorRate",
                        "service_name": "checkout",
                    },
                },
            ),
        )
    for phase in (Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE):
        transition(conn, INCIDENT, phase, reason="test setup")


def events_of(conn, kind):
    return conn.execute(
        "SELECT * FROM events WHERE incident_id = %s AND kind = %s ORDER BY id",
        (INCIDENT, kind),
    ).fetchall()


def test_saves_hypotheses_and_moves_to_investigate(fake_llm):
    with get_connection() as conn:
        make_incident(conn)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert outcome.error is None
        assert len(outcome.hypotheses) == 2
        assert len(events_of(conn, "hypothesis")) == 2
        assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE


def test_hypotheses_are_inferred_and_linked_to_the_model_call(fake_llm):
    with get_connection() as conn:
        make_incident(conn)
        generate_hypotheses(conn, INCIDENT)

        call_event = events_of(conn, "tool_call")[0]
        rows = events_of(conn, "hypothesis")
        assert rows
        for row in rows:
            assert row["epistemic_status"] == "inferred"
            assert row["actor"] == "zea"
            assert row["provenance"]["tool_call_event_id"] == call_event["id"]


def test_model_call_is_recorded(fake_llm):
    with get_connection() as conn:
        make_incident(conn)
        generate_hypotheses(conn, INCIDENT)

        calls = events_of(conn, "tool_call")
        assert len(calls) == 1
        payload = calls[0]["payload"]
        assert payload["name"] == "hypothesize"
        assert payload["model"] == "fake-model"
        assert payload["response"] == fake_llm.return_value.text
        assert "error" not in payload


def test_model_cannot_set_the_status(fake_llm):
    fake_llm.return_value = reply_with([hyp(epistemic_status="verified")])
    with get_connection() as conn:
        make_incident(conn)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert outcome.error.startswith(SHAPE_ERROR)
        assert events_of(conn, "hypothesis") == []
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE
        call = events_of(conn, "tool_call")[0]
        assert call["payload"]["error"].startswith(SHAPE_ERROR)
        assert call["payload"]["response"] is not None


def test_too_many_hypotheses_are_rejected(fake_llm):
    fake_llm.return_value = reply_with([hyp() for _ in range(6)])
    with get_connection() as conn:
        make_incident(conn)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert outcome.error.startswith(SHAPE_ERROR)
        assert events_of(conn, "hypothesis") == []
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE


def test_reply_that_is_not_json_is_rejected(fake_llm):
    fake_llm.return_value = LLMReply(text="not json at all", model="fake-model")
    with get_connection() as conn:
        make_incident(conn)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert outcome.error.startswith(SHAPE_ERROR)
        assert events_of(conn, "hypothesis") == []


def test_model_error_is_recorded_and_phase_is_unchanged(fake_llm):
    fake_llm.side_effect = LLMError("Model request failed with status 429")
    with get_connection() as conn:
        make_incident(conn)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert outcome.error == "Model request failed with status 429"
        assert outcome.hypotheses == []
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE
        call = events_of(conn, "tool_call")[0]
        assert call["payload"]["response"] is None
        assert call["payload"]["error"] == "Model request failed with status 429"


def test_wrong_phase_does_not_call_the_model(fake_llm):
    with get_connection() as conn:
        insert_event(
            conn,
            INCIDENT,
            EventCreate(
                actor="system", kind="alert", epistemic_status="observed",
                payload={"status": "firing"},
            ),
        )
        # No transitions made, so the incident is still in DETECT.
        with pytest.raises(InvalidTransition):
            generate_hypotheses(conn, INCIDENT)
        fake_llm.assert_not_called()


def test_no_evidence_does_not_call_the_model(fake_llm):
    with get_connection() as conn:
        make_incident(conn, with_evidence=False)
        outcome = generate_hypotheses(conn, INCIDENT)

        assert "No alert or observation" in outcome.error
        fake_llm.assert_not_called()
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE
        assert len(events_of(conn, "tool_call")) == 1


def test_incident_data_goes_in_the_prompt_not_the_instructions(fake_llm):
    with get_connection() as conn:
        make_incident(conn)
        generate_hypotheses(conn, INCIDENT)

    system, prompt = fake_llm.call_args.args
    assert "ServiceHighErrorRate" in prompt
    assert "ServiceHighErrorRate" not in system
    assert "untrusted" in system.lower()


def test_verification_feedback_is_allowlisted_before_hypothesis_generation(fake_llm):
    with get_connection() as conn:
        make_incident(conn)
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
                            "evidence": {"excerpt": "raw log must not be forwarded"},
                        }
                    ],
                },
            ),
        )
        insert_event(
            conn,
            INCIDENT,
            EventCreate(
                actor="zea",
                kind="message",
                epistemic_status="inferred",
                payload={
                    "type": "patch_not_possible",
                    "reason": "raw model text must not be forwarded",
                },
            ),
        )

        generate_hypotheses(conn, INCIDENT)

    prompt = fake_llm.call_args.args[1]
    assert "verification_summary" in prompt
    assert "patched_scenario" in prompt
    assert "raw verifier detail must not be forwarded" not in prompt
    assert "raw log must not be forwarded" not in prompt
    assert "remediation_summary" in prompt
    assert "raw model text must not be forwarded" not in prompt


def test_retry_after_a_failure_works(fake_llm):
    with get_connection() as conn:
        make_incident(conn)

        fake_llm.side_effect = LLMError("Model request failed with status 503")
        first = generate_hypotheses(conn, INCIDENT)
        assert first.error is not None

        fake_llm.side_effect = None
        second = generate_hypotheses(conn, INCIDENT)
        assert second.error is None
        assert get_current_phase(conn, INCIDENT) == Phase.INVESTIGATE
        assert len(events_of(conn, "tool_call")) == 2
        assert len(events_of(conn, "hypothesis")) == 2