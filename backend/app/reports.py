from collections.abc import Callable
from typing import Any


def _text(payload: dict[str, Any], key: str, limit: int = 500) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def _string_list(value: object, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        item.strip()[:500]
        for item in value
        if isinstance(item, str) and item.strip()
    ][:limit]


def _latest(
    events: list[dict[str, Any]],
    predicate: Callable[[dict[str, Any]], bool],
) -> dict[str, Any] | None:
    return next((event for event in reversed(events) if predicate(event)), None)


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    value = event.get("payload")
    return value if isinstance(value, dict) else {}


def build_incident_report(
    incident_id: str,
    events: list[dict[str, Any]],
    patch_event_id: int,
    verification_event_id: int,
    pull_request: dict[str, Any],
    checkout_health: str,
) -> dict[str, Any]:
    alert = _latest(events, lambda event: event.get("kind") == "alert")
    diagnosis = _latest(
        events,
        lambda event: event.get("kind") == "message"
        and _payload(event).get("type") == "diagnosis",
    )
    patch = _latest(
        events,
        lambda event: event.get("kind") == "message"
        and event.get("id") == patch_event_id
        and _payload(event).get("type") == "patch",
    )
    verification = _latest(
        events,
        lambda event: event.get("kind") == "verification"
        and event.get("id") == verification_event_id
        and _payload(event).get("type") == "report",
    )
    if patch is None or verification is None:
        raise ValueError("The report requires its recorded patch and verification events.")

    alert_payload = _payload(alert) if alert else {}
    labels = alert_payload.get("labels", {})
    annotations = alert_payload.get("annotations", {})
    if not isinstance(labels, dict):
        labels = {}
    if not isinstance(annotations, dict):
        annotations = {}

    alert_summary = (
        _text(annotations, "summary")
        or _text(labels, "alertname")
        or "Alert details were not recorded."
    )
    service = (
        _text(labels, "service_name")
        or _text(labels, "service")
        or _text(labels, "job")
        or "Service not identified"
    )
    diagnosis_payload = _payload(diagnosis) if diagnosis else {}
    patch_payload = _payload(patch)
    verification_payload = _payload(verification)
    root_cause = _text(diagnosis_payload, "root_cause") or "No diagnosis was recorded."
    patch_summary = _text(patch_payload, "summary") or "Patch summary was not recorded."
    verdict = _text(verification_payload, "verdict") or "unknown"
    files = _string_list(patch_payload.get("files"))
    checks = verification_payload.get("checks")
    if not isinstance(checks, list):
        checks = []
    checks = [
        {
            "name": _text(check, "name", 100),
            "result": _text(check, "result", 40),
            "detail": _text(check, "detail"),
            "evidence": check.get("evidence")
            if isinstance(check.get("evidence"), dict)
            else {},
        }
        for check in checks
        if isinstance(check, dict)
    ][:8]
    not_covered = _string_list(verification_payload.get("not_covered"))
    evidence_for = _string_list(diagnosis_payload.get("evidence_for"), 5)
    evidence_against = _string_list(diagnosis_payload.get("evidence_against"), 5)
    not_checked = _string_list(diagnosis_payload.get("not_checked"), 5)
    citations = diagnosis_payload.get("citations")
    if not isinstance(citations, list):
        citations = []
    citations = [
        {
            "path": _text(citation, "path", 300),
            "start_line": citation.get("start_line"),
            "end_line": citation.get("end_line"),
            "commit": _text(citation, "commit", 40),
        }
        for citation in citations
        if isinstance(citation, dict)
    ][:5]
    pr_number = pull_request.get("number")
    pr_url = pull_request.get("url")
    if (
        not isinstance(pr_number, int)
        or isinstance(pr_number, bool)
        or not isinstance(pr_url, str)
    ):
        raise ValueError("The report requires a recorded GitHub pull request.")

    summary = (
        f"{alert_summary} The recorded root cause was {root_cause} "
        f"({service}). ZEA applied {patch_summary} to the local checkout; "
        f"verification verdict: {verdict}. GitHub PR #{pr_number} was opened. "
        f"Local checkout health check: {checkout_health}. Production was not deployed."
    )
    source_event_ids = [
        event["id"]
        for event in (alert, diagnosis, patch, verification)
        if isinstance(event, dict) and isinstance(event.get("id"), int)
    ]
    source_event_ids.extend(
        event["id"]
        for event in events
        if event.get("kind") == "approval"
        and _payload(event).get("type") == "patch_approval"
        and str(_payload(event).get("patch_event_id")) == str(patch_event_id)
        and isinstance(event.get("id"), int)
    )
    source_event_ids.extend(
        event["id"]
        for event in events
        if event.get("kind") == "message"
        and _payload(event).get("type") == "patch_applied"
        and str(_payload(event).get("patch_event_id")) == str(patch_event_id)
        and isinstance(event.get("id"), int)
    )

    follow_up = ["Review and merge the pull request through the normal GitHub workflow."]
    if not_covered:
        follow_up.append("Verification did not cover: " + "; ".join(not_covered))
    if not_checked:
        follow_up.append("Diagnosis left these items unchecked: " + "; ".join(not_checked))
    follow_up.append("ZEA did not deploy this patch to production.")

    return {
        "type": "incident_handoff",
        "incident_id": incident_id,
        "patch_event_id": patch_event_id,
        "summary": summary,
        "alert": {
            "summary": alert_summary,
            "service": service,
            "severity": _text(labels, "severity", 40) or "unspecified",
            "description": _text(annotations, "description"),
            "event_id": alert.get("id") if alert else None,
        },
        "root_cause": {
            "statement": root_cause,
            "service": _text(diagnosis_payload, "root_cause_service") or service,
            "evidence_for": evidence_for,
            "evidence_against": evidence_against,
            "not_checked": not_checked,
            "citations": citations,
            "event_id": diagnosis.get("id") if diagnosis else None,
        },
        "patch": {
            "summary": patch_summary,
            "files": files,
            "risk_notes": _string_list(patch_payload.get("risk_notes"), 5),
            "event_id": patch_event_id,
        },
        "verification": {
            "verdict": verdict,
            "summary": _text(verification_payload, "summary"),
            "checks": checks,
            "not_covered": not_covered,
            "event_id": verification_event_id,
        },
        "resolution": {
            "pull_request": {
                "number": pr_number,
                "url": pr_url,
                "branch": _text(pull_request, "head", 200),
                "base": _text(pull_request, "base", 200),
            },
            "checkout_health": checkout_health,
            "production_deployed": False,
        },
        "follow_up": follow_up,
        "source_event_ids": sorted(set(source_event_ids)),
    }
