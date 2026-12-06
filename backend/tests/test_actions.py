from datetime import datetime, timedelta, timezone
import subprocess

import pytest
from fastapi import BackgroundTasks

from app.code_tools import default_scope
from app.config import settings
from app.api import actions
from app.db import get_connection
from app.deployment import DeploymentError
from app.event_store import insert_event
from app.github import GitHubTarget, PullRequest
from app.models.event import EventCreate
from app.models.patch import Patch
from app.patches import apply_verified_patch, file_fingerprints
from app.remediate import _build_diff
from app.state_machine import transition
from app.states import Phase


def alert(client, incident_id, status="firing", starts_at=None):
    return client.post(
        f"/incidents/{incident_id}/events",
        json={
            "actor": "system",
            "kind": "alert",
            "epistemic_status": "observed",
            "payload": {
                "status": status,
                "startsAt": starts_at or datetime.now(timezone.utc).isoformat(),
            },
        },
    )


def defer_background_tasks(monkeypatch):
    scheduled = []

    def defer(self, func, *args, **kwargs):
        scheduled.append((func, args, kwargs))

    monkeypatch.setattr(BackgroundTasks, "add_task", defer)
    return scheduled


def stub_github_publishers(monkeypatch):
    def prepare(_root, branch, _token, *, resume=False):
        return GitHubTarget(
            owner="acme",
            repository="shop",
            default_branch="main",
            branch=branch,
            base_sha="a" * 40,
        )

    def publish(
        _root,
        target,
        _incident_id,
        _patch_event_id,
        _verification_event_id,
        _files,
        _expected_file_hashes,
        _token,
    ):
        return PullRequest(
            number=17,
            url="https://github.com/acme/shop/pull/17",
            head=target.branch,
            base=target.default_branch,
        )

    monkeypatch.setattr(actions, "prepare_resolve_branch", prepare)
    monkeypatch.setattr(actions, "create_pull_request", publish)


def prepare_verified_patch(
    conn, tmp_path, monkeypatch, incident_id, include_report=True
):
    repo = tmp_path / "shop"
    source = repo / "src" / "checkout" / "main.go"
    source.parent.mkdir(parents=True)
    source.write_text(
        "package checkout\n\n"
        "func allowed(quantity int) bool {\n"
        "\tif quantity >= 10 {\n"
        "\t\treturn false\n"
        "\t}\n"
        "\treturn true\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "zea-test@example.invalid"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "ZEA test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "test fixture"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    monkeypatch.setattr(settings, "shop_repo_path", str(repo))
    monkeypatch.setattr(settings, "shop_allowed_dirs", "src/checkout")
    stub_github_publishers(monkeypatch)

    insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="system",
            kind="alert",
            epistemic_status="observed",
            payload={"status": "firing"},
        ),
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
        transition(conn, incident_id, phase, reason="test setup")

    diagnosis = insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="inferred",
            payload={
                "type": "diagnosis",
                "root_cause": "The maximum allowed quantity was rejected",
                "evidence_for": ["The checkout condition rejected the boundary value"],
                "citations": [
                    {
                        "path": "src/checkout/main.go",
                        "start_line": 4,
                        "end_line": 4,
                    }
                ],
            },
        ),
    )
    patch = Patch(
        summary="Allow the maximum quantity",
        diagnosis_event_id=diagnosis["id"],
        edits=[
            {
                "path": "src/checkout/main.go",
                "old_text": "if quantity >= 10 {",
                "new_text": "if quantity > 10 {",
                "reason": "The maximum is inclusive",
            }
        ],
        risk_notes=["One additional boundary quantity is accepted"],
    )
    problems, diff, files = _build_diff(
        default_scope(), patch, {"src/checkout/main.go"}, diagnosis["id"]
    )
    assert problems == []
    patch_event = insert_event(
        conn,
        incident_id,
        EventCreate(
            actor="zea",
            kind="message",
            epistemic_status="inferred",
            payload={
                "type": "patch",
                **patch.model_dump(),
                "diff": diff,
                "files": files,
            },
        ),
    )
    if include_report:
        insert_event(
            conn,
            incident_id,
            EventCreate(
                actor="zea",
                kind="verification",
                epistemic_status="verified",
                payload={
                    "type": "report",
                    "patch_event_id": patch_event["id"],
                    "verdict": "checks_passed",
                    "checks": [
                        {"name": "reproduce_unpatched", "result": "pass"},
                        {"name": "patched_scenario", "result": "pass"},
                        {"name": "patched_after_restart", "result": "pass"},
                    ],
                    "not_covered": ["load ramp"],
                },
                provenance={
                    "shop": {
                        "file_sha256": file_fingerprints(
                            repo, ("src/checkout",), files
                        )
                    }
                },
            ),
        )
    return source, patch_event


def test_investigation_action_records_start_and_rejects_duplicate(client, monkeypatch):
    scheduled = defer_background_tasks(monkeypatch)
    alert(client, "inc-investigate")

    response = client.post("/incidents/inc-investigate/actions/investigate")

    assert response.status_code == 202
    accepted = response.json()
    assert accepted["action"] == "investigate"
    assert accepted["status"] == "running"
    assert len(scheduled) == 1

    events = client.get("/incidents/inc-investigate/events").json()
    started = events[-1]
    assert started["kind"] == "message"
    assert started["payload"]["type"] == "action_started"
    assert started["payload"]["action_id"] == accepted["action_id"]

    duplicate = client.post("/incidents/inc-investigate/actions/investigate")
    assert duplicate.status_code == 409


def test_verification_action_needs_patch_and_returns_accepted(client, monkeypatch):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-verify"
    alert(client, incident_id)
    with get_connection() as conn:
        for phase in (
            Phase.GROUP,
            Phase.GATHER,
            Phase.HYPOTHESIZE,
            Phase.INVESTIGATE,
            Phase.DIAGNOSE,
            Phase.REMEDIATE,
        ):
            transition(conn, incident_id, phase, reason="test setup")

    missing_patch = client.post(f"/incidents/{incident_id}/actions/verify")
    assert missing_patch.status_code == 409
    assert "patch" in missing_patch.json()["detail"].lower()

    client.post(
        f"/incidents/{incident_id}/events",
        json={
            "actor": "zea",
            "kind": "message",
            "epistemic_status": "inferred",
            "payload": {"type": "patch", "diff": "--- a/file\n+++ b/file\n"},
        },
    )

    response = client.post(f"/incidents/{incident_id}/actions/verify")
    assert response.status_code == 202
    assert response.json()["action"] == "verify"
    assert response.json()["status"] == "running"
    assert len(scheduled) == 1


def test_reinvestigation_restarts_hypotheses_after_failed_verification(
    client, monkeypatch
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-remediate-retry"
    alert(client, incident_id)
    with get_connection() as conn:
        for phase in (
            Phase.GROUP,
            Phase.GATHER,
            Phase.HYPOTHESIZE,
            Phase.INVESTIGATE,
            Phase.DIAGNOSE,
            Phase.REMEDIATE,
        ):
            transition(conn, incident_id, phase, reason="test setup")

    patch_response = client.post(
        f"/incidents/{incident_id}/events",
        json={
            "actor": "zea",
            "kind": "message",
            "epistemic_status": "inferred",
            "payload": {"type": "patch", "diff": "the failed diff"},
        },
    )
    patch_id = patch_response.json()["id"]
    client.post(
        f"/incidents/{incident_id}/events",
        json={
            "actor": "zea",
            "kind": "verification",
            "epistemic_status": "rejected",
            "payload": {
                "type": "report",
                "patch_event_id": patch_id,
                "verdict": "failed",
                "checks": [
                    {"name": "reproduce_unpatched", "result": "pass"},
                    {"name": "patched_scenario", "result": "fail"},
                ],
            },
        },
    )

    blocked_verify = client.post(f"/incidents/{incident_id}/actions/verify")
    assert blocked_verify.status_code == 409
    response = client.post(f"/incidents/{incident_id}/actions/reinvestigate")

    assert response.status_code == 202
    assert response.json()["action"] == "reinvestigate"
    assert len(scheduled) == 1
    events = client.get(f"/incidents/{incident_id}/events").json()
    retry = next(
        event
        for event in events
        if event["payload"].get("type") == "reinvestigation_started"
    )
    assert retry["payload"]["round"] == 1
    transitions = [event for event in events if event["kind"] == "state_transition"]
    assert transitions[-1]["payload"]["to"] == "HYPOTHESIZE"
    with get_connection() as conn:
        assert actions._reinvestigation_ready(
            conn, incident_id, Phase.HYPOTHESIZE
        ) is False


def test_new_firing_episode_restarts_same_incident(client, monkeypatch):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-new-firing-episode"
    previous_start = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    alert(client, incident_id, starts_at=previous_start)

    with get_connection() as conn:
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
            transition(conn, incident_id, phase, reason="test setup")

    client.post(
        f"/incidents/{incident_id}/events",
        json={
            "actor": "system",
            "kind": "alert",
            "epistemic_status": "observed",
            "payload": {"status": "resolved", "startsAt": previous_start},
        },
    )
    new_start = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    alert(client, incident_id, starts_at=new_start)
    alert(client, incident_id, status="resolved", starts_at=new_start)

    response = client.post(f"/incidents/{incident_id}/actions/investigate")

    assert response.status_code == 202
    assert len(scheduled) == 1
    events = client.get(f"/incidents/{incident_id}/events").json()
    cycle = next(
        event for event in events
        if event["payload"].get("type") == "investigation_cycle_started"
    )
    assert cycle["payload"]["startsAt"] == new_start
    transitions = [event for event in events if event["kind"] == "state_transition"]
    assert transitions[-1]["payload"]["to"] == "DETECT"


def test_same_firing_episode_cannot_restart_a_completed_run(client):
    incident_id = "inc-same-firing-episode"
    starts_at = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    alert(client, incident_id, starts_at=starts_at)

    with get_connection() as conn:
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
            transition(conn, incident_id, phase, reason="test setup")

    response = client.post(f"/incidents/{incident_id}/actions/investigate")

    assert response.status_code == 409
    assert "new firing episode" in response.json()["detail"]


def test_unknown_action_and_incident_are_rejected(client):
    unknown_action = client.post("/incidents/inc-1/actions/deploy")
    assert unknown_action.status_code == 404

    missing_incident = client.post("/incidents/missing/actions/investigate")
    assert missing_incident.status_code == 404


def test_apply_action_requires_current_verified_source_and_records_approval(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-apply"
    with get_connection() as conn:
        source, patch_event = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )
    deployed_roots = []

    def rebuild(root):
        deployed_roots.append(root)
        return {"service": "checkout", "health": "healthy"}

    monkeypatch.setattr(actions, "rebuild_checkout", rebuild)

    response = client.post(f"/incidents/{incident_id}/actions/apply")

    assert response.status_code == 202
    assert response.json()["status"] == "running"
    assert len(scheduled) == 1
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    assert "if quantity > 10" in source.read_text(encoding="utf-8")
    assert deployed_roots == [source.parents[2]]
    events = client.get(f"/incidents/{incident_id}/events").json()
    approval = next(event for event in events if event["kind"] == "approval")
    applied = next(
        event
        for event in events
        if event["payload"].get("type") == "patch_applied"
    )
    assert approval["payload"]["patch_event_id"] == patch_event["id"]
    assert applied["payload"]["approval_event_id"] == approval["id"]
    assert any(event["payload"].get("type") == "deployment_succeeded" for event in events)
    assert events[-1]["payload"]["status"] == "pr_created_report_recorded"
    assert events[-1]["payload"]["pull_request_url"] == (
        "https://github.com/acme/shop/pull/17"
    )
    transitions = [event for event in events if event["kind"] == "state_transition"]
    assert transitions[-2]["payload"]["to"] == "RESOLVE"
    assert transitions[-1]["payload"]["to"] == "REPORT"
    pull_request = next(
        event
        for event in events
        if event["payload"].get("type") == "pull_request_created"
    )
    assert pull_request["payload"]["number"] == 17
    handoff = next(event for event in events if event["kind"] == "report")
    assert handoff["payload"]["root_cause"]["statement"] == (
        "The maximum allowed quantity was rejected"
    )
    assert handoff["payload"]["verification"]["not_covered"] == ["load ramp"]
    assert handoff["payload"]["resolution"]["production_deployed"] is False


def test_apply_action_resumes_after_patch_applied_before_phase_transition(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-apply-resume-partial"
    with get_connection() as conn:
        source, patch_event = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )
        apply_verified_patch(conn, incident_id)

    monkeypatch.setattr(
        actions,
        "rebuild_checkout",
        lambda _root: {"service": "checkout", "health": "healthy"},
    )
    response = client.post(f"/incidents/{incident_id}/actions/apply")
    assert response.status_code == 202
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    events = client.get(f"/incidents/{incident_id}/events").json()
    assert "if quantity > 10" in source.read_text(encoding="utf-8")
    assert sum(event["kind"] == "approval" for event in events) == 1
    assert sum(
        event["payload"].get("type") == "patch_applied"
        for event in events
    ) == 1
    assert sum(
        event["payload"].get("type") == "pull_request_created"
        for event in events
    ) == 1
    assert events[-1]["payload"]["status"] == "pr_created_report_recorded"
    assert any(event["id"] == patch_event["id"] for event in events)


def test_apply_action_rejects_source_changed_since_verification(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-apply-stale"
    with get_connection() as conn:
        source, _ = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )
    source.write_text(
        source.read_text(encoding="utf-8").replace("quantity >= 10", "quantity > 12"),
        encoding="utf-8",
    )

    response = client.post(f"/incidents/{incident_id}/actions/apply")
    assert response.status_code == 202
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    events = client.get(f"/incidents/{incident_id}/events").json()
    assert not any(event["payload"].get("type") == "patch_applied" for event in events)
    assert "changed after verification" in events[-1]["payload"]["error"]


def test_apply_action_rejects_patch_without_passing_report(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-apply-unverified"
    with get_connection() as conn:
        source, _ = prepare_verified_patch(
            conn,
            tmp_path,
            monkeypatch,
            incident_id,
            include_report=False,
        )
    original = source.read_text(encoding="utf-8")

    response = client.post(f"/incidents/{incident_id}/actions/apply")
    assert response.status_code == 202
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    assert source.read_text(encoding="utf-8") == original
    events = client.get(f"/incidents/{incident_id}/events").json()
    assert "no verification report" in events[-1]["payload"]["error"]


def test_apply_action_reports_checkout_rebuild_failure(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-apply-build-failed"
    with get_connection() as conn:
        source, _ = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )

    def fail_rebuild(_root):
        raise DeploymentError("health check timed out")

    monkeypatch.setattr(actions, "rebuild_checkout", fail_rebuild)
    response = client.post(f"/incidents/{incident_id}/actions/apply")

    assert response.status_code == 202
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    events = client.get(f"/incidents/{incident_id}/events").json()
    assert "if quantity > 10" in source.read_text(encoding="utf-8")
    assert any(event["payload"].get("type") == "patch_applied" for event in events)
    assert any(event["payload"].get("type") == "deployment_failed" for event in events)
    assert "checkout rebuild failed" in events[-1]["payload"]["error"]
    assert not any(event["kind"] == "report" for event in events)
    assert [
        event["payload"]["to"]
        for event in events
        if event["kind"] == "state_transition"
    ][-1] == "RESOLVE"

    def rebuild_success(_root):
        return {"service": "checkout", "health": "healthy"}

    monkeypatch.setattr(actions, "rebuild_checkout", rebuild_success)
    retry = client.post(f"/incidents/{incident_id}/actions/apply")
    assert retry.status_code == 202
    retry_func, retry_args, retry_kwargs = scheduled[1]
    retry_func(*retry_args, **retry_kwargs)

    retried_events = client.get(f"/incidents/{incident_id}/events").json()
    assert sum(event["kind"] == "approval" for event in retried_events) == 1
    assert sum(
        event["payload"].get("type") == "patch_applied"
        for event in retried_events
    ) == 1
    assert sum(event["kind"] == "report" for event in retried_events) == 1
    assert retried_events[-1]["payload"]["status"] == "pr_created_report_recorded"


def test_redeploy_eligibility_requires_approved_applied_patch_and_matching_source(
    client, monkeypatch, tmp_path
):
    incident_id = "inc-redeploy-eligibility"
    with get_connection() as conn:
        source, patch_event = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )

    unavailable = client.get(f"/incidents/{incident_id}/actions/redeploy")
    assert unavailable.status_code == 200
    assert unavailable.json()["eligible"] is False

    with get_connection() as conn:
        apply_verified_patch(conn, incident_id)

    available = client.get(f"/incidents/{incident_id}/actions/redeploy")
    assert available.status_code == 200
    assert available.json() == {
        "eligible": True,
        "patch_event_id": patch_event["id"],
        "reason": None,
    }

    source.write_text(
        source.read_text(encoding="utf-8").replace("quantity > 10", "quantity > 12"),
        encoding="utf-8",
    )
    stale = client.get(f"/incidents/{incident_id}/actions/redeploy")
    assert stale.status_code == 200
    assert stale.json()["eligible"] is False
    assert "no longer matches" in stale.json()["reason"]


def test_redeploy_requires_fresh_confirmation_and_records_health(
    client, monkeypatch, tmp_path
):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-redeploy"
    with get_connection() as conn:
        source, patch_event = prepare_verified_patch(
            conn, tmp_path, monkeypatch, incident_id
        )
        apply_verified_patch(conn, incident_id)
    deployed_roots = []

    def rebuild(root):
        deployed_roots.append(root)
        return {"service": "checkout", "health": "healthy"}

    monkeypatch.setattr(actions, "rebuild_checkout", rebuild)

    response = client.post(f"/incidents/{incident_id}/actions/redeploy")

    assert response.status_code == 202
    assert response.json()["action"] == "redeploy"
    assert len(scheduled) == 1
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    assert deployed_roots == [source.parents[2]]
    events = client.get(f"/incidents/{incident_id}/events").json()
    approval = next(
        event
        for event in events
        if event["payload"].get("type") == "deployment_approval"
    )
    assert approval["payload"]["decision"] == "approved"
    assert approval["payload"]["patch_event_id"] == patch_event["id"]
    assert any(
        event["payload"].get("type") == "deployment_succeeded" for event in events
    )
    assert events[-1]["payload"]["status"] == "restarted_healthy"
    availability = client.get(f"/incidents/{incident_id}/actions/redeploy")
    assert availability.json() == {
        "eligible": False,
        "patch_event_id": patch_event["id"],
        "reason": None,
    }


def test_redeploy_records_checkout_health_failure(client, monkeypatch, tmp_path):
    scheduled = defer_background_tasks(monkeypatch)
    incident_id = "inc-redeploy-failed"
    with get_connection() as conn:
        source, _ = prepare_verified_patch(conn, tmp_path, monkeypatch, incident_id)
        apply_verified_patch(conn, incident_id)

    def fail_rebuild(root):
        assert root == source.parents[2]
        raise DeploymentError("health check timed out")

    monkeypatch.setattr(actions, "rebuild_checkout", fail_rebuild)
    response = client.post(f"/incidents/{incident_id}/actions/redeploy")

    assert response.status_code == 202
    func, args, kwargs = scheduled[0]
    func(*args, **kwargs)

    events = client.get(f"/incidents/{incident_id}/events").json()
    assert any(event["payload"].get("type") == "deployment_failed" for event in events)
    assert not any(
        event["payload"].get("type") == "deployment_succeeded" for event in events
    )
    assert "health check timed out" in events[-1]["payload"]["error"]


@pytest.mark.parametrize(
    ("failure", "event_type"),
    [(False, "action_finished"), (True, "action_failed")],
)
def test_background_worker_records_completion_or_error(
    client, monkeypatch, failure, event_type
):
    incident_id = "inc-worker"
    alert(client, incident_id)

    def run_investigation(_incident_id):
        if failure:
            raise RuntimeError("model unavailable")
        return {"status": "completed", "phase": "REMEDIATE"}

    monkeypatch.setattr(actions, "_run_investigation", run_investigation)
    actions._run_action(incident_id, "action-123", "investigate")

    events = client.get(f"/incidents/{incident_id}/events").json()
    terminal = events[-1]["payload"]
    assert terminal["type"] == event_type
    assert terminal["action_id"] == "action-123"
    if failure:
        assert terminal["error"] == "model unavailable"
    else:
        assert terminal["status"] == "completed"
        assert terminal["phase"] == "REMEDIATE"
