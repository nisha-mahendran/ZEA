"""Read error details from Jaeger traces (api/v3). Read-only."""

import json
from datetime import datetime, timedelta, timezone

import httpx

from app.config import settings

MAX_TRACES = 5
MAX_GROUPS = 10
MAX_TEXT = 300


class JaegerError(Exception):
    pass


def _get(path: str, params: dict | None = None) -> dict:
    try:
        response = httpx.get(f"{settings.jaeger_url}{path}", params=params, timeout=10.0)
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise JaegerError(f"Jaeger request failed: {exc}") from exc
    if not isinstance(body, dict):
        raise JaegerError("Jaeger returned an unexpected response")
    # Some Jaeger versions wrap the answer in "result".
    return body.get("result", body)


def _text(value) -> str:
    # Trace text is untrusted: keep it short and storable in Postgres.
    return str(value or "").replace("\x00", "")[:MAX_TEXT]


def _attributes(items: list) -> dict:
    return {
        item.get("key"): item.get("value", {}).get("stringValue", "")
        for item in items or []
    }


def find_error_trace_ids(service: str, minutes: int) -> list[str]:
    now = datetime.now(timezone.utc)
    stamp = "%Y-%m-%dT%H:%M:%S.000Z"
    body = _get(
        "/api/v3/trace-summaries",
        {
            "query.serviceName": service,
            "query.startTimeMin": (now - timedelta(minutes=minutes)).strftime(stamp),
            "query.startTimeMax": now.strftime(stamp),
            "query.searchDepth": MAX_TRACES,
            "query.attributes": json.dumps({"error": "true"}),
        },
    )
    summaries = body.get("summaries") or []
    return [item["traceId"] for item in summaries if item.get("traceId")][:MAX_TRACES]


def error_spans(trace: dict) -> list[dict]:
    """Return one small record for each failed span in a trace."""
    found = []
    for group in trace.get("resourceSpans") or []:
        resource = _attributes(group.get("resource", {}).get("attributes"))
        service = _text(resource.get("service.name")) or "unknown"
        for scope in group.get("scopeSpans") or []:
            for span in scope.get("spans") or []:
                status = span.get("status") or {}
                if status.get("code") not in (2, "STATUS_CODE_ERROR"):
                    continue
                exceptions = []
                for event in span.get("events") or []:
                    if event.get("name") != "exception":
                        continue
                    details = _attributes(event.get("attributes"))
                    exceptions.append(
                        {
                            "type": _text(details.get("exception.type")),
                            "message": _text(details.get("exception.message")),
                        }
                    )
                found.append(
                    {
                        "service": service,
                        "operation": _text(span.get("name")),
                        "status_message": _text(status.get("message")),
                        "exceptions": exceptions[:3],
                    }
                )
    return found


def error_summary(service: str, minutes: int = 60) -> dict:
    """Group identical errors from recent failed traces of one service."""
    trace_ids = find_error_trace_ids(service, minutes)
    groups: dict[str, dict] = {}
    for trace_id in trace_ids:
        if not trace_id.isalnum():
            continue
        for record in error_spans(_get(f"/api/v3/traces/{trace_id}")):
            key = json.dumps(record, sort_keys=True)
            if key not in groups:
                groups[key] = {**record, "count": 0, "example_trace_id": trace_id}
            groups[key]["count"] += 1
    # Errors that carry an exception say the most, so list them first.
    ordered = sorted(
        groups.values(), key=lambda g: (not g["exceptions"], -g["count"], g["service"])
    )
    return {"traces_read": len(trace_ids), "errors": ordered[:MAX_GROUPS]}