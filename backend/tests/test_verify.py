import hashlib
from pathlib import Path

import pytest

from app.config import settings
from app.db import get_connection
from app.event_store import insert_event
from app.investigation_cycle import MAX_REINVESTIGATIONS
from app.models.event import EventCreate
from app.models.verification import (
    NOT_COVERED,
    CheckResult,
)
from app.sandbox import SandboxError
from app.state_machine import InvalidTransition, get_current_phase, transition
from app.states import Phase
from app.verify import GREEN, QUANTITY_BOUNDARY, RED, RESTART, _verification_scenario, verify

INCIDENT = "alert-test-verify"
PATCH_DIFF = "synthetic patch diff"
PRODUCT_ID = "test-product"
FRONTEND_URL = "http://sandbox.test"


@pytest.fixture
def conn():
    with get_connection() as connection:
        name = connection.execute(
            "SELECT current_database() AS name"
        ).fetchone()["name"]
        assert name == settings.postgres_test_db, (
            f"connected to {name}, not the test database"
        )
        yield connection


@pytest.fixture(autouse=True)
def fake_shop_description(monkeypatch):
    monkeypatch.setattr(
        "app.verify.describe_source",
        lambda root: {"commit": "test-commit", "uncommitted_changes": False},
    )


class FakeSandbox:
    def __init__(self, *, build_errors=(), checkout_errors=(), restart_error=False):
        self.run_id = "fake-run"
        self.root = Path("not-a-real-shop")
        self.frontend_url = FRONTEND_URL
        self.build_errors = set(build_errors)
        self.checkout_errors = set(checkout_errors)
        self.restart_error = restart_error
        self.calls = []
        self.closed = False

    def __enter__(self):
        self.calls.append(("enter",))
        return self

    def __exit__(self, *exc_info):
        self.calls.append(("exit",))
        self.closed = True

    def build(self, label, diff):
        self.calls.append(("build", label, diff))
        if label in self.build_errors:
            raise SandboxError(f"synthetic {label} build error")
        return f"{label}-image"

    def use_checkout(self, tag):
        self.calls.append(("use_checkout", tag))
        if tag in self.checkout_errors:
            raise SandboxError(f"synthetic {tag} startup error")

    def restart_checkout(self):
        self.calls.append(("restart_checkout",))
        if self.restart_error:
            raise SandboxError("synthetic restart error")


class FailingSandbox:
    def __enter__(self):
        raise SandboxError("synthetic setup error")

    def __exit__(self, *exc_info):
        return False


class CommitObserver:
    def __init__(self, connection):
        self.connection = connection
        self.snapshots = []

    def execute(self, *args, **kwargs):
        return self.connection.execute(*args, **kwargs)

    def commit(self):
        self.connection.commit()
        with get_connection(dbname=settings.postgres_test_db) as observer:
            rows = observer.execute(
                """
                SELECT payload->>'type' AS type
                FROM events
                WHERE incident_id = %s AND kind = 'verification'
                ORDER BY id
                """,
                (INCIDENT,),
            ).fetchall()
        self.snapshots.append([row["type"] for row in rows])


def go_to_remediate(conn):
    for phase in (
        Phase.GROUP,
        Phase.GATHER,
        Phase.HYPOTHESIZE,
        Phase.INVESTIGATE,
        Phase.DIAGNOSE,
        Phase.REMEDIATE,
    ):
        transition(conn, INCIDENT, phase, reason="test setup")


def add_patch(conn, diff=PATCH_DIFF, files=None):
    payload = {"type": "patch", "diff": diff}
    if files is not None:
        payload["files"] = files
    return insert_event(
        conn,
        INCIDENT,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="inferred",
            payload=payload,
        ),
    )


def verification_events(conn):
    return conn.execute(
        """
        SELECT * FROM events
        WHERE incident_id = %s AND kind = 'verification'
        ORDER BY id
        """,
        (INCIDENT,),
    ).fetchall()


def scripted_probe(results, calls):
    def probe(name, base_url, product_id, required_text=None, scenario="currency_cache"):
        calls.append((name, base_url, product_id, required_text, scenario))
        result = results[name]
        if isinstance(result, Exception):
            raise result
        return CheckResult(
            name=name,
            result=result,
            detail=f"synthetic {name} result",
            evidence={"source": "fake probe"},
        )

    return probe


def check_results(conn):
    return [
        event["payload"]
        for event in verification_events(conn)
        if event["payload"]["type"] == "check"
    ]


def test_all_stages_pass_and_each_step_is_committed(conn):
    go_to_remediate(conn)
    patch_event = add_patch(conn)
    box = FakeSandbox()
    probe_calls = []
    connection = CommitObserver(conn)

    outcome = verify(
        connection,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe(
            {RED: "pass", GREEN: "pass", RESTART: "pass"}, probe_calls
        ),
        product_id=PRODUCT_ID,
        required_text="generic failure",
    )

    assert outcome.verdict == "checks_passed"
    assert outcome.report["payload"]["type"] == "report"
    assert outcome.report["payload"]["patch_event_id"] == patch_event["id"]
    assert outcome.report["payload"]["verdict"] == "checks_passed"
    assert outcome.report["epistemic_status"] == "verified"
    assert outcome.report["payload"]["not_covered"] == list(NOT_COVERED)
    assert get_current_phase(conn, INCIDENT) == Phase.AWAIT_APPROVAL
    assert check_results(conn) == [
        {
            "type": "check",
            "patch_event_id": patch_event["id"],
            "name": RED,
            "result": "pass",
            "detail": f"synthetic {RED} result",
            "evidence": {"source": "fake probe"},
        },
        {
            "type": "check",
            "patch_event_id": patch_event["id"],
            "name": GREEN,
            "result": "pass",
            "detail": f"synthetic {GREEN} result",
            "evidence": {"source": "fake probe"},
        },
        {
            "type": "check",
            "patch_event_id": patch_event["id"],
            "name": RESTART,
            "result": "pass",
            "detail": f"synthetic {RESTART} result",
            "evidence": {"source": "fake probe"},
        },
    ]
    assert [call[:3] for call in probe_calls] == [
        (RED, FRONTEND_URL, PRODUCT_ID),
        (GREEN, FRONTEND_URL, PRODUCT_ID),
        (RESTART, FRONTEND_URL, PRODUCT_ID),
    ]
    assert probe_calls[0][3] == "generic failure"
    assert probe_calls[1][3] is None
    assert probe_calls[2][3] is None
    assert all(call[4] == "currency_cache" for call in probe_calls)
    assert box.calls == [
        ("enter",),
        ("build", "unpatched", None),
        ("use_checkout", "unpatched-image"),
        ("build", "patched", PATCH_DIFF),
        ("use_checkout", "patched-image"),
        ("restart_checkout",),
        ("exit",),
    ]
    assert box.closed is True
    assert connection.snapshots == [
        [],
        ["check"],
        ["check", "check"],
        ["check", "check", "check"],
        ["check", "check", "check", "report"],
    ]


def test_quantity_boundary_patch_selects_matching_probe_scenario():
    diff = (
        "diff --git a/src/checkout/main.go b/src/checkout/main.go\n"
        "@@ -580,1 +580,1 @@\n"
        "-\t\tif item.GetQuantity() >= maxQuantityPerItem {\n"
        "+\t\tif item.GetQuantity() > maxQuantityPerItem {\n"
    )
    extended_guard_diff = (
        "diff --git a/src/checkout/main.go b/src/checkout/main.go\n"
        "@@ -580,1 +580,1 @@\n"
        "-\t\tif item.GetQuantity() > maxQuantityPerItem {\n"
        "+\t\tif item.GetQuantity() > maxQuantityPerItem || item.GetQuantity() <= 0 {\n"
    )

    assert _verification_scenario(diff) == QUANTITY_BOUNDARY
    assert _verification_scenario(extended_guard_diff) == QUANTITY_BOUNDARY
    assert _verification_scenario("unrelated patch") == "currency_cache"


def test_verification_passes_detected_scenario_to_all_probe_stages(conn):
    go_to_remediate(conn)
    diff = (
        "diff --git a/src/checkout/main.go b/src/checkout/main.go\n"
        "@@ -580,1 +580,1 @@\n"
        "-\t\tif item.GetQuantity() >= maxQuantityPerItem {\n"
        "+\t\tif item.GetQuantity() > maxQuantityPerItem {\n"
    )
    add_patch(conn, diff=diff)
    calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=FakeSandbox,
        probe=scripted_probe(
            {RED: "pass", GREEN: "pass", RESTART: "pass"}, calls
        ),
    )

    assert outcome.verdict == "checks_passed"
    assert [call[4] for call in calls] == [QUANTITY_BOUNDARY] * 3


def test_extended_quantity_guard_uses_quantity_probe_and_stays_unverified(conn):
    go_to_remediate(conn)
    diff = (
        "diff --git a/src/checkout/main.go b/src/checkout/main.go\n"
        "@@ -580,1 +580,1 @@\n"
        "-\t\tif item.GetQuantity() > maxQuantityPerItem {\n"
        "+\t\tif item.GetQuantity() > maxQuantityPerItem || item.GetQuantity() <= 0 {\n"
    )
    add_patch(conn, diff=diff)
    calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=FakeSandbox,
        probe=scripted_probe({RED: "fail"}, calls),
    )

    assert outcome.verdict == "unverified"
    assert [call[0] for call in calls] == [RED]
    assert [call[4] for call in calls] == [QUANTITY_BOUNDARY]
    assert [check["name"] for check in check_results(conn)] == [RED]
    assert get_current_phase(conn, INCIDENT) == Phase.VERIFY


def test_verification_records_source_fingerprints_for_patch_files(
    conn, monkeypatch, tmp_path
):
    go_to_remediate(conn)
    source = tmp_path / "src" / "checkout" / "main.go"
    source.parent.mkdir(parents=True)
    source.write_text("package checkout\n", encoding="utf-8")
    monkeypatch.setattr(settings, "shop_allowed_dirs", "src/checkout")
    box = FakeSandbox()
    box.root = tmp_path
    add_patch(conn, files=["src/checkout/main.go"])

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe(
            {RED: "pass", GREEN: "pass", RESTART: "pass"}, []
        ),
    )

    assert outcome.verdict == "checks_passed"
    assert outcome.report["provenance"]["shop"]["file_sha256"] == {
        "src/checkout/main.go": hashlib.sha256(source.read_bytes()).hexdigest()
    }


def test_failure_not_reproduced_blocks_patched_stages_and_stays_in_verify(conn):
    go_to_remediate(conn)
    add_patch(conn)
    box = FakeSandbox()
    probe_calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe({RED: "fail"}, probe_calls),
    )

    assert outcome.verdict == "unverified"
    assert outcome.report["epistemic_status"] == "inferred"
    assert [check["name"] for check in check_results(conn)] == [RED]
    assert [call[0] for call in probe_calls] == [RED]
    assert [call[:2] for call in box.calls if call[0] in ("build", "use_checkout")] == [
        ("build", "unpatched"),
        ("use_checkout", "unpatched-image"),
    ]
    assert get_current_phase(conn, INCIDENT) == Phase.VERIFY


def test_green_failure_blocks_restart_and_returns_to_remediate(conn):
    go_to_remediate(conn)
    add_patch(conn)
    box = FakeSandbox()
    probe_calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe({RED: "pass", GREEN: "fail"}, probe_calls),
    )

    assert outcome.verdict == "failed"
    assert outcome.report["epistemic_status"] == "rejected"
    assert [check["name"] for check in check_results(conn)] == [RED, GREEN]
    assert [call[0] for call in probe_calls] == [RED, GREEN]
    assert ("restart_checkout",) not in box.calls
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE


def test_failed_verification_escalates_after_reinvestigation_limit(conn):
    go_to_remediate(conn)
    add_patch(conn)
    for round_number in range(1, MAX_REINVESTIGATIONS + 1):
        insert_event(
            conn,
            INCIDENT,
            EventCreate(
                actor="zea",
                kind="message",
                epistemic_status="observed",
                payload={"type": "reinvestigation_started", "round": round_number},
            ),
        )

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=FakeSandbox,
        probe=scripted_probe({RED: "pass", GREEN: "fail"}, []),
    )

    assert outcome.verdict == "failed"
    assert get_current_phase(conn, INCIDENT) == Phase.ESCALATED


def test_restart_failure_returns_to_remediate(conn):
    go_to_remediate(conn)
    add_patch(conn)
    box = FakeSandbox()
    probe_calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe(
            {RED: "pass", GREEN: "pass", RESTART: "fail"}, probe_calls
        ),
    )

    assert outcome.verdict == "failed"
    assert [check["name"] for check in check_results(conn)] == [RED, GREEN, RESTART]
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE


def test_sandbox_setup_error_records_red_error_and_stays_unverified(conn):
    go_to_remediate(conn)
    add_patch(conn)

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=FailingSandbox,
        probe=lambda *args, **kwargs: pytest.fail("probe must not run"),
    )

    assert outcome.verdict == "unverified"
    check = check_results(conn)[0]
    assert check["name"] == RED
    assert check["result"] == "error"
    assert "synthetic setup error" in check["detail"]
    assert get_current_phase(conn, INCIDENT) == Phase.VERIFY


def test_mid_run_sandbox_error_blocks_later_stages(conn):
    go_to_remediate(conn)
    add_patch(conn)
    box = FakeSandbox(build_errors={"patched"})
    probe_calls = []

    outcome = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: box,
        probe=scripted_probe({RED: "pass"}, probe_calls),
    )

    assert outcome.verdict == "unverified"
    assert [check["name"] for check in check_results(conn)] == [RED, GREEN]
    assert check_results(conn)[1]["result"] == "error"
    assert [call[0] for call in probe_calls] == [RED]
    assert ("restart_checkout",) not in box.calls
    assert get_current_phase(conn, INCIDENT) == Phase.VERIFY


@pytest.mark.parametrize("diff", [None, "", "   "])
def test_missing_or_blank_patch_diff_stops_before_sandbox(conn, diff):
    go_to_remediate(conn)
    add_patch(conn, diff=diff)
    factory_calls = []

    def sandbox_factory():
        factory_calls.append(True)
        pytest.fail("sandbox must not start without a patch diff")

    outcome = verify(conn, INCIDENT, sandbox_factory=sandbox_factory)

    assert outcome.report is None
    assert outcome.error == "The patch has no diff to verify"
    assert factory_calls == []
    assert verification_events(conn)[0]["payload"] == {
        "type": "stopped",
        "reason": "The patch has no diff to verify",
    }
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE


def test_no_patch_stops_before_sandbox(conn):
    go_to_remediate(conn)
    factory_calls = []

    def sandbox_factory():
        factory_calls.append(True)
        pytest.fail("sandbox must not start without a patch")

    outcome = verify(conn, INCIDENT, sandbox_factory=sandbox_factory)

    assert outcome.report is None
    assert outcome.error == "No patch found for this incident"
    assert factory_calls == []
    assert verification_events(conn)[0]["payload"]["type"] == "stopped"
    assert get_current_phase(conn, INCIDENT) == Phase.REMEDIATE


def test_wrong_phase_is_rejected_before_writing_verification_events(conn):
    for phase in (
        Phase.GROUP,
        Phase.GATHER,
        Phase.HYPOTHESIZE,
        Phase.INVESTIGATE,
        Phase.DIAGNOSE,
    ):
        transition(conn, INCIDENT, phase, reason="test setup")
    add_patch(conn)

    with pytest.raises(InvalidTransition, match="cannot verify in phase DIAGNOSE"):
        verify(
            conn,
            INCIDENT,
            sandbox_factory=lambda: pytest.fail("sandbox must not start"),
        )

    assert verification_events(conn) == []
    assert get_current_phase(conn, INCIDENT) == Phase.DIAGNOSE


def test_verification_can_be_retried_from_verify_phase(conn):
    go_to_remediate(conn)
    add_patch(conn)
    first_box = FakeSandbox()
    first = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: first_box,
        probe=scripted_probe({RED: "fail"}, []),
    )
    assert first.verdict == "unverified"
    assert get_current_phase(conn, INCIDENT) == Phase.VERIFY

    second_box = FakeSandbox()
    second_probe_calls = []
    second = verify(
        conn,
        INCIDENT,
        sandbox_factory=lambda: second_box,
        probe=scripted_probe(
            {RED: "pass", GREEN: "pass", RESTART: "pass"},
            second_probe_calls,
        ),
    )

    assert second.verdict == "checks_passed"
    assert get_current_phase(conn, INCIDENT) == Phase.AWAIT_APPROVAL
    verify_transitions = conn.execute(
        """
        SELECT count(*) AS count
        FROM events
        WHERE incident_id = %s
          AND kind = 'state_transition'
          AND payload->>'to' = 'VERIFY'
        """,
        (INCIDENT,),
    ).fetchone()["count"]
    assert verify_transitions == 1
    assert len(
        [event for event in verification_events(conn) if event["payload"]["type"] == "report"]
    ) == 2
    assert [call[0] for call in second_probe_calls] == [RED, GREEN, RESTART]
