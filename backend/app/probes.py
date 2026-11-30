import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx

from app.config import settings
from app.models.verification import CheckName, CheckResult

PEOPLE_RELATIVE = "src/load-generator/people.json"
REQUEST_TIMEOUT = 60.0
EXCERPT_CHARS = 300

Outcome = Literal["ok", "failed", "invalid"]


class ProbeError(Exception):
    pass


@dataclass(frozen=True)
class OrderResult:
    currency: str
    outcome: Outcome
    status_code: int | None
    excerpt: str
    reason: str


def load_people(path: Path | None = None) -> list[dict]:
    path = path or Path(settings.shop_repo_path) / PEOPLE_RELATIVE
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ProbeError(f"could not read {path.name}: {exc}") from exc
    if not isinstance(data, list) or not all(
        isinstance(person, dict) and isinstance(person.get("userCurrency"), str)
        for person in data
    ):
        raise ProbeError(f"{path.name} does not have the expected shape")
    return data


def pick_people(people: list[dict]) -> tuple[dict, dict]:
    usd = next((p for p in people if p["userCurrency"] == "USD"), None)
    other = next((p for p in people if p["userCurrency"] != "USD"), None)
    if usd is None or other is None:
        raise ProbeError("need one person paying in USD and one in another currency")
    return usd, other


def _clean(text: str) -> str:
    return text.replace("\x00", "")[:EXCERPT_CHARS]


def place_order(
    client: httpx.Client, base_url: str, product_id: str, person: dict
) -> OrderResult:
    currency = person["userCurrency"]
    user = str(uuid.uuid4())
    try:
        # The same three calls the load generator makes for one checkout.
        client.get(f"{base_url}/api/products/{product_id}")
        added = client.post(
            f"{base_url}/api/cart",
            json={"item": {"productId": product_id, "quantity": 1}, "userId": user},
        )
        if added.status_code >= 400:
            return OrderResult(
                currency, "invalid", added.status_code, "",
                f"adding to the cart failed with status {added.status_code}",
            )
        response = client.post(
            f"{base_url}/api/checkout", json={**person, "userId": user}
        )
    except httpx.HTTPError as exc:
        return OrderResult(
            currency, "invalid", None, "", f"request failed: {type(exc).__name__}"
        )

    code = response.status_code
    if 200 <= code < 300:
        return OrderResult(currency, "ok", code, "", "")
    if code >= 500:
        return OrderResult(currency, "failed", code, _clean(response.text), "")
    return OrderResult(
        currency, "invalid", code, "", f"unexpected status {code} from checkout"
    )


def run_sequence(
    base_url: str,
    product_id: str,
    people: list[dict] | None = None,
    client: httpx.Client | None = None,
) -> list[OrderResult]:
    first_person, second_person = pick_people(people if people is not None else load_people())
    base = base_url.rstrip("/")

    owned = client is None
    client = client or httpx.Client(timeout=REQUEST_TIMEOUT)
    try:
        first = place_order(client, base, product_id, first_person)
        if first.outcome != "ok":
            return [first]  # no point ordering again with a broken start
        return [first, place_order(client, base, product_id, second_person)]
    finally:
        if owned:
            client.close()


def _evidence(orders: list[OrderResult]) -> dict:
    return {
        "orders": [
            {
                "currency": order.currency,
                "outcome": order.outcome,
                "status_code": order.status_code,
                "excerpt": order.excerpt,
                "reason": order.reason,
            }
            for order in orders
        ]
    }


def evaluate(
    name: CheckName, orders: list[OrderResult], required_text: str | None = None
) -> CheckResult:
    expect_failure = name == "reproduce_unpatched"
    evidence = _evidence(orders)

    def result(outcome: str, detail: str) -> CheckResult:
        return CheckResult(name=name, result=outcome, detail=detail, evidence=evidence)

    first = orders[0]
    if first.outcome != "ok":
        return result(
            "error",
            f"The first order ({first.currency}) did not succeed, so the probe is "
            f"not valid. {first.reason}".strip(),
        )
    if len(orders) < 2 or orders[1].outcome == "invalid":
        reason = orders[1].reason if len(orders) > 1 else "second order was not run"
        return result("error", f"The second order could not be judged. {reason}".strip())

    second = orders[1]
    if expect_failure:
        if second.outcome == "ok":
            return result(
                "fail",
                f"Both orders succeeded; the failure was not reproduced "
                f"(second order paid in {second.currency}).",
            )
        if required_text and required_text.lower() not in second.excerpt.lower():
            return result(
                "fail",
                "The second order failed, but not with the expected error text.",
            )
        return result(
            "pass",
            f"The second order ({second.currency}) failed with status "
            f"{second.status_code} after a successful {first.currency} order.",
        )

    if second.outcome == "ok":
        return result(
            "pass", f"Both orders ({first.currency}, then {second.currency}) succeeded."
        )
    return result(
        "fail",
        f"The second order ({second.currency}) failed with status {second.status_code} "
        f"after a successful {first.currency} order.",
    )


def run_check(
    name: CheckName,
    base_url: str,
    product_id: str,
    people: list[dict] | None = None,
    client: httpx.Client | None = None,
    required_text: str | None = None,
) -> CheckResult:
    try:
        orders = run_sequence(base_url, product_id, people=people, client=client)
    except ProbeError as exc:
        return CheckResult(
            name=name, result="error", detail=f"The probe could not run: {exc}"[:500]
        )
    return evaluate(name, orders, required_text=required_text)