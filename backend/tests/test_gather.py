import pytest

from app.db import get_connection
from app.event_store import insert_event
from app.gather import QUERIES, gather_context
from app.models.event import EventCreate
from app.prometheus import PrometheusError
from app.state_machine import InvalidTransition, get_current_phase
from app.states import Phase

INCIDENT = "inc-gather"


# ---------- helpers ----------

def sample(service, value):
    """One item shaped like a real Prometheus answer."""
    return {"metric": {"service_name": service}, "value": [1700000000.0, value]}


def fake_prometheus(monkeypatch, answers):
    """Replace the real query() that gather.py uses with one that returns canned answers."""
    def fake_query(promql):
        return answers[promql]
    monkeypatch.setattr("app.gather.query", fake_query)


def normal_answers():
    return {
        QUERIES["request_rate_now"]: [sample("payment", "4.0"), sample("checkout", "2.0")],
        QUERIES["request_rate_15m_ago"]: [sample("payment", "4.5"), sample("checkout", "2.5")],
        QUERIES["error_ratio_now"]: [sample("checkout", "0.31")],
    }


def put_in_phase(conn, incident_id, phase):
    """Test setup only: put an incident in a phase without going through the rules."""
    insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="system",
            kind="state_transition",
            epistemic_status="observed",
            payload={"from": "test-setup", "to": phase.value},
        ),
    )


def observations(conn):
    return conn.execute(
        "SELECT * FROM events WHERE incident_id = %s AND kind = 'observation' ORDER BY id",
        (INCIDENT,),
    ).fetchall()


def transitions(conn):
    rows = conn.execute(
        "SELECT payload FROM events WHERE incident_id = %s AND kind = 'state_transition' ORDER BY id",
        (INCIDENT,),
    ).fetchall()
    return [(r["payload"]["from"], r["payload"]["to"]) for r in rows]


def count_events(conn):
    return conn.execute(
        "SELECT count(*) AS n FROM events WHERE incident_id = %s", (INCIDENT,)
    ).fetchone()["n"]


# ---------- tests ----------

def test_saves_one_observation_per_query(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        returned = gather_context(conn, INCIDENT)
        saved = observations(conn)
    assert len(returned) == 3
    assert [o["id"] for o in saved] == [e["id"] for e in returned]
    assert [o["payload"]["name"] for o in saved] == list(QUERIES)
    assert [o["payload"]["promql"] for o in saved] == list(QUERIES.values())


def test_observation_results_are_numbers_sorted_by_service(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        saved = {o["payload"]["name"]: o["payload"] for o in observations(conn)}
    assert saved["request_rate_now"]["results"] == [
        {"service": "checkout", "value": 2.0},
        {"service": "payment", "value": 4.0},
    ]
    assert saved["error_ratio_now"]["results"] == [{"service": "checkout", "value": 0.31}]
    assert "error" not in saved["request_rate_now"]


def test_observation_records_who_and_where_from(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        saved = observations(conn)
    for o in saved:
        assert o["actor"] == "zea"
        assert o["epistemic_status"] == "observed"
        assert o["provenance"]["source"] == "prometheus"
        assert "queried_at" in o["provenance"]


def test_incident_walks_detect_group_gather_hypothesize(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE
        assert transitions(conn) == [
            ("DETECT", "GROUP"),
            ("GROUP", "GATHER"),
            ("GATHER", "HYPOTHESIZE"),
        ]


def test_nan_infinite_and_malformed_values_are_dropped(monkeypatch):
    answers = normal_answers()
    answers[QUERIES["request_rate_now"]] = [
        sample("a", "NaN"),
        sample("b", "+Inf"),
        sample("e", "abc"),
        {"metric": {"service_name": "c"}, "value": [1]},
        {"metric": {"service_name": "d"}},
        sample("good", "1.5"),
    ]
    fake_prometheus(monkeypatch, answers)
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        first = observations(conn)[0]
    assert first["payload"]["results"] == [{"service": "good", "value": 1.5}]


def test_missing_service_label_becomes_unknown(monkeypatch):
    answers = normal_answers()
    answers[QUERIES["request_rate_now"]] = [{"metric": {}, "value": [1, "2.0"]}]
    fake_prometheus(monkeypatch, answers)
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        first = observations(conn)[0]
    assert first["payload"]["results"] == [{"service": "unknown", "value": 2.0}]


def test_prometheus_down_is_recorded_not_hidden(monkeypatch):
    def broken(promql):
        raise PrometheusError("boom")
    monkeypatch.setattr("app.gather.query", broken)
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
        saved = observations(conn)
        assert get_current_phase(conn, INCIDENT) == Phase.HYPOTHESIZE
    assert len(saved) == 3
    for o in saved:
        assert o["payload"]["results"] == []
        assert "boom" in o["payload"]["error"]


def test_running_gather_twice_is_rejected(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        gather_context(conn, INCIDENT)
    with get_connection() as conn:
        with pytest.raises(InvalidTransition):
            gather_context(conn, INCIDENT)
        assert len(observations(conn)) == 3


def test_incident_already_in_group_skips_the_group_step(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, Phase.GROUP)
        gather_context(conn, INCIDENT)
        assert transitions(conn) == [
            ("test-setup", "GROUP"),
            ("GROUP", "GATHER"),
            ("GATHER", "HYPOTHESIZE"),
        ]


def test_gather_from_a_late_phase_is_rejected_and_writes_nothing(monkeypatch):
    fake_prometheus(monkeypatch, normal_answers())
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, Phase.VERIFY)
        with pytest.raises(InvalidTransition):
            gather_context(conn, INCIDENT)
        assert observations(conn) == []
        assert get_current_phase(conn, INCIDENT) == Phase.VERIFY


def test_unexpected_error_rolls_back_everything(monkeypatch):
    calls = {"n": 0}

    def flaky(promql):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("a bug, not a Prometheus problem")
        return []

    monkeypatch.setattr("app.gather.query", flaky)
    with pytest.raises(RuntimeError):
        with get_connection() as conn:
            gather_context(conn, INCIDENT)
    with get_connection() as conn:
        assert count_events(conn) == 0
        assert get_current_phase(conn, INCIDENT) == Phase.DETECT