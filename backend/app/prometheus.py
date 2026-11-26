import httpx

from app.config import settings


class PrometheusError(Exception):
    pass


def query(promql: str) -> list[dict]:
    try:
        response = httpx.get(
            f"{settings.prometheus_url}/api/v1/query",
            params={"query": promql},
            timeout=10.0,
        )
        response.raise_for_status()
        body = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise PrometheusError(f"Prometheus request failed: {exc}") from exc

    if body.get("status") != "success":
        raise PrometheusError(f"Prometheus returned an error: {body.get('error', 'unknown')}")
    return body["data"]["result"]