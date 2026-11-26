import pytest

from app.db import get_connection
from app.event_store import insert_event
from app.models.event import EventCreate
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import ALLOWED_TRANSITIONS, INITIAL_PHASE, Phase, can_transition

INCIDENT = "inc-1"

ALL_PAIRS = [(a, b) for a in Phase for b in Phase]
LEGAL_PAIRS = [
    pytest.param(a, b, id=f"{a.value}->{b.value}")
    for a, b in ALL_PAIRS
    if b in ALLOWED_TRANSITIONS[a]
]
ILLEGAL_PAIRS = [
    pytest.param(a, b, id=f"{a.value}->{b.value}")
    for a, b in ALL_PAIRS
    if b not in ALLOWED_TRANSITIONS[a]
]


# ---------- helpers ----------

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


def count_events(conn, incident_id):
    row = conn.execute(
        "SELECT count(*) AS n FROM events WHERE incident_id = %s", (incident_id,)
    ).fetchone()
    return row["n"]


# ---------- rulebook tests (no database) ----------

def test_every_phase_has_a_rule_entry():
    assert set(ALLOWED_TRANSITIONS) == set(Phase)


def test_no_phase_can_move_to_itself():
    for phase in Phase:
        assert phase not in ALLOWED_TRANSITIONS[phase]


@pytest.mark.parametrize("phase", [Phase.REPORT, Phase.ESCALATED])
def test_ending_phases_have_no_exits(phase):
    assert ALLOWED_TRANSITIONS[phase] == set()


@pytest.mark.parametrize(
    "phase", [p for p in Phase if p not in (Phase.REPORT, Phase.ESCALATED, Phase.RESOLVE)]
)
def test_unfinished_phases_can_escalate(phase):
    assert can_transition(phase, Phase.ESCALATED)


def test_resolve_cannot_escalate():
    assert not can_transition(Phase.RESOLVE, Phase.ESCALATED)


def test_every_phase_is_reachable_from_the_start():
    seen = {INITIAL_PHASE}
    todo = [INITIAL_PHASE]
    while todo:
        for nxt in ALLOWED_TRANSITIONS[todo.pop()]:
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    assert seen == set(Phase)


@pytest.mark.parametrize(
    "current, target",
    [
        (Phase.DETECT, Phase.VERIFY),
        (Phase.GATHER, Phase.REMEDIATE),
        (Phase.DIAGNOSE, Phase.RESOLVE),
        (Phase.REMEDIATE, Phase.RESOLVE),
        (Phase.VERIFY, Phase.RESOLVE),
        (Phase.REPORT, Phase.DETECT),
    ],
)
def test_important_skips_are_forbidden(current, target):
    assert not can_transition(current, target)


# ---------- database tests ----------

def test_new_incident_starts_at_detect():
    with get_connection() as conn:
        assert get_current_phase(conn, INCIDENT) == Phase.DETECT


def test_transition_writes_a_state_transition_event():
    with get_connection() as conn:
        event = transition(conn, INCIDENT, Phase.GROUP, reason="alert received")
    assert event["kind"] == "state_transition"
    assert event["actor"] == "zea"
    assert event["epistemic_status"] == "observed"
    assert event["incident_id"] == INCIDENT
    assert event["payload"] == {"from": "DETECT", "to": "GROUP", "reason": "alert received"}


def test_current_phase_follows_the_latest_transition():
    with get_connection() as conn:
        transition(conn, INCIDENT, Phase.GROUP, reason="r1")
        transition(conn, INCIDENT, Phase.GATHER, reason="r2")
        assert get_current_phase(conn, INCIDENT) == Phase.GATHER


def test_illegal_transition_raises_and_writes_nothing():
    with get_connection() as conn:
        with pytest.raises(InvalidTransition):
            transition(conn, INCIDENT, Phase.VERIFY, reason="skipping ahead")
        assert count_events(conn, INCIDENT) == 0
        assert get_current_phase(conn, INCIDENT) == Phase.DETECT


def test_human_actor_is_recorded():
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, Phase.AWAIT_APPROVAL)
        event = transition(
            conn, INCIDENT, Phase.RESOLVE, reason="approved", actor="human:asha"
        )
    assert event["actor"] == "human:asha"


def test_two_incidents_have_independent_phases():
    with get_connection() as conn:
        transition(conn, "inc-a", Phase.GROUP, reason="r")
        assert get_current_phase(conn, "inc-a") == Phase.GROUP
        assert get_current_phase(conn, "inc-b") == Phase.DETECT


def test_full_happy_path_detect_to_report():
    path = [
        Phase.GROUP, Phase.GATHER, Phase.HYPOTHESIZE, Phase.INVESTIGATE,
        Phase.EXPERIMENT, Phase.DIAGNOSE, Phase.REMEDIATE, Phase.VERIFY,
        Phase.AWAIT_APPROVAL, Phase.RESOLVE, Phase.REPORT,
    ]
    with get_connection() as conn:
        for step in path:
            transition(conn, INCIDENT, step, reason="happy path")
        assert get_current_phase(conn, INCIDENT) == Phase.REPORT
        assert count_events(conn, INCIDENT) == len(path)


def test_failed_verification_loops_back_to_remediate():
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, Phase.VERIFY)
        transition(conn, INCIDENT, Phase.REMEDIATE, reason="patch stayed red")
        assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE


@pytest.mark.parametrize("current, target", LEGAL_PAIRS)
def test_every_legal_move_succeeds(current, target):
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, current)
        transition(conn, INCIDENT, target, reason="legal")
        assert get_current_phase(conn, INCIDENT) == target


@pytest.mark.parametrize("current, target", ILLEGAL_PAIRS)
def test_every_illegal_move_is_rejected(current, target):
    with get_connection() as conn:
        put_in_phase(conn, INCIDENT, current)
        before = count_events(conn, INCIDENT)
        with pytest.raises(InvalidTransition):
            transition(conn, INCIDENT, target, reason="illegal")
        assert count_events(conn, INCIDENT) == before
        assert get_current_phase(conn, INCIDENT) == current