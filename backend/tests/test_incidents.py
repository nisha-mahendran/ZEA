from app.db import get_connection
from app.event_store import insert_event
from app.models.event import EventCreate


def add_event(conn, incident_id, kind, payload):
    event = EventCreate(
        actor="system",
        kind=kind,
        epistemic_status="observed",
        payload=payload,
    )
    return insert_event(conn, incident_id, event)


def test_list_incidents_summarizes_event_log(client):
    with get_connection() as conn:
        add_event(
            conn,
            "older-incident",
            "alert",
            {"status": "firing"},
        )
        add_event(
            conn,
            "older-incident",
            "state_transition",
            {"from": "DETECT", "to": "INVESTIGATE"},
        )
        add_event(
            conn,
            "newer-incident",
            "alert",
            {"status": "firing"},
        )

    response = client.get("/incidents")

    assert response.status_code == 200
    summaries = response.json()
    assert [item["incident_id"] for item in summaries] == [
        "newer-incident",
        "older-incident",
    ]
    assert summaries[1]["event_count"] == 2
    assert summaries[1]["alert_count"] == 1
    assert summaries[1]["phase"] == "INVESTIGATE"
    assert summaries[1]["latest_event_kind"] == "state_transition"


def test_list_incidents_returns_empty_list_when_event_log_is_empty(client):
    response = client.get("/incidents")

    assert response.status_code == 200
    assert response.json() == []
