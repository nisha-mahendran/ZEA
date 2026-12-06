from datetime import datetime, timedelta, timezone

from fastapi import BackgroundTasks

from app.db import get_connection
from app.event_store import insert_event
from app.hypothesize import _load_evidence
from app.investigation_cycle import new_firing_episode
from app.investigate import _load_events, _what_zea_actually_saw
from app.models.event import EventCreate
from app.remediate import _latest_diagnosis
from app.state_machine import transition
from app.states import Phase
from app.verify import _latest_patch

INCIDENT = "inc-cycle-scope"


def add_event(conn, kind, payload, actor="system", status="observed"):
    return insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor=actor,
            kind=kind,
            epistemic_status=status,
            payload=payload,
        ),
    )


def test_new_cycle_only_uses_its_alert_evidence_and_patch(client, monkeypatch):
    with get_connection() as conn:
        old_start = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        add_event(conn, "alert", {"status": "firing", "startsAt": old_start})
        add_event(conn, "observation", {"name": "old observation"})
        add_event(conn, "hypothesis", {"statement": "old hypothesis"}, actor="zea", status="inferred")
        add_event(conn, "message", {"type": "diagnosis", "root_cause": "old diagnosis"}, actor="zea", status="inferred")
        add_event(conn, "message", {"type": "patch", "diff": "old diff"}, actor="zea", status="inferred")
        add_event(
            conn,
            "tool_call",
            {
                "name": "read_file",
                "result": {
                    "path": "src/checkout/main.go",
                    "start_line": 1,
                    "end_line": 1,
                },
            },
            actor="zea",
        )
        for phase in (
            Phase.GROUP,
            Phase.GATHER,
            Phase.HYPOTHESIZE,
            Phase.INVESTIGATE,
            Phase.DIAGNOSE,
            Phase.REMEDIATE,
            Phase.VERIFY,
            Phase.AWAIT_APPROVAL,
        ):
            transition(conn, INCIDENT, phase, reason="test setup")

    client.post(
        f"/incidents/{INCIDENT}/events",
        json={
            "actor": "system",
            "kind": "alert",
            "epistemic_status": "observed",
            "payload": {"status": "resolved", "startsAt": old_start},
        },
    )
    new_start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    new_alert_response = client.post(
        f"/incidents/{INCIDENT}/events",
        json={
            "actor": "system",
            "kind": "alert",
            "epistemic_status": "observed",
            "payload": {"status": "firing", "startsAt": new_start},
        },
    )
    new_alert_id = new_alert_response.json()["id"]
    client.post(
        f"/incidents/{INCIDENT}/events",
        json={
            "actor": "system",
            "kind": "alert",
            "epistemic_status": "observed",
            "payload": {"status": "resolved", "startsAt": new_start},
        },
    )

    monkeypatch.setattr(BackgroundTasks, "add_task", lambda *args, **kwargs: None)
    response = client.post(f"/incidents/{INCIDENT}/actions/investigate")
    assert response.status_code == 202

    with get_connection() as conn:
        assert new_firing_episode(conn, INCIDENT) is None
        add_event(conn, "observation", {"name": "new observation"}, actor="zea")
        new_hypothesis = add_event(
            conn,
            "hypothesis",
            {"statement": "new hypothesis"},
            actor="zea",
            status="inferred",
        )

        evidence = _load_evidence(conn, INCIDENT)
        assert evidence[0]["event_id"] == new_alert_id
        assert [event["kind"] for event in evidence] == [
            "alert",
            "alert",
            "observation",
        ]
        assert [event["payload"]["status"] for event in evidence[:2]] == [
            "firing",
            "resolved",
        ]
        assert evidence[2]["payload"]["name"] == "new observation"
        assert [event["event_id"] for event in _load_events(
            conn, INCIDENT, ("hypothesis",)
        )] == [new_hypothesis["id"]]
        assert _latest_diagnosis(conn, INCIDENT) is None
        assert _latest_patch(conn, INCIDENT) is None
        assert _what_zea_actually_saw(conn, INCIDENT) == ({}, [])

        new_diagnosis = add_event(
            conn,
            "message",
            {"type": "diagnosis", "root_cause": "new diagnosis"},
            actor="zea",
            status="inferred",
        )
        new_patch = add_event(
            conn,
            "message",
            {"type": "patch", "diff": "new diff"},
            actor="zea",
            status="inferred",
        )
        assert _latest_diagnosis(conn, INCIDENT)["id"] == new_diagnosis["id"]
        assert _latest_patch(conn, INCIDENT)["id"] == new_patch["id"]
