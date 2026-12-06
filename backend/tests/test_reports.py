from app.reports import build_incident_report


def test_report_summarizes_recorded_events_and_uncovered_checks():
    events = [
        {
            "id": 1,
            "kind": "alert",
            "payload": {
                "labels": {"service": "checkout", "severity": "critical"},
                "annotations": {
                    "summary": "Checkout errors exceeded threshold",
                    "description": "Error rate is above 5%",
                },
            },
        },
        {
            "id": 2,
            "kind": "message",
            "payload": {
                "type": "diagnosis",
                "root_cause": "Quantity boundary rejected a valid order",
                "root_cause_service": "checkout",
                "evidence_for": ["The trace shows a rejected quantity of 10"],
                "evidence_against": [],
                "not_checked": ["Other checkout versions"],
                "citations": [
                    {
                        "path": "src/checkout/main.go",
                        "start_line": 14,
                        "end_line": 16,
                        "commit": "abcdef1",
                    }
                ],
            },
        },
        {
            "id": 3,
            "kind": "message",
            "payload": {
                "type": "patch",
                "summary": "Allow the maximum quantity",
                "files": ["src/checkout/main.go"],
                "risk_notes": ["One additional boundary quantity is accepted"],
            },
        },
        {
            "id": 4,
            "kind": "verification",
            "payload": {
                "type": "report",
                "verdict": "checks_passed",
                "summary": "Red then green, including after restart.",
                "checks": [
                    {
                        "name": "reproduce_unpatched",
                        "result": "pass",
                        "detail": "Red",
                        "evidence": {"http_status": 500},
                    },
                    {"name": "patched_scenario", "result": "pass", "detail": "Green"},
                ],
                "not_covered": ["load ramp"],
            },
        },
        {
            "id": 5,
            "kind": "approval",
            "payload": {
                "type": "patch_approval",
                "decision": "approved",
                "patch_event_id": 3,
            },
        },
        {
            "id": 6,
            "kind": "message",
            "payload": {"type": "patch_applied", "patch_event_id": 3},
        },
    ]

    report = build_incident_report(
        incident_id="alert-123",
        events=events,
        patch_event_id=3,
        verification_event_id=4,
        pull_request={
            "number": 17,
            "url": "https://github.com/acme/shop/pull/17",
            "head": "zea/alert-123-3",
            "base": "main",
        },
        checkout_health="healthy",
    )

    assert report["type"] == "incident_handoff"
    assert "Checkout errors exceeded threshold" in report["summary"]
    assert "Production was not deployed" in report["summary"]
    assert report["root_cause"]["statement"] == (
        "Quantity boundary rejected a valid order"
    )
    assert report["verification"]["not_covered"] == ["load ramp"]
    assert report["verification"]["checks"][0]["evidence"] == {
        "http_status": 500
    }
    assert report["resolution"]["pull_request"]["number"] == 17
    assert "Review and merge" in report["follow_up"][0]
    assert "load ramp" in report["follow_up"][1]
    assert report["source_event_ids"] == [1, 2, 3, 4, 5, 6]
