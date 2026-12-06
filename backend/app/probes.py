import json
import re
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
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
CARD_NUMBER_PATTERN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
CARD_FIELD_PATTERN = re.compile(
    r"""((?:credit[_\s-]*)?card(?:[_\s-]*(?:number|no\.?|#))?\s*[:=]\s*["']?)[A-Z0-9][A-Z0-9-]{2,}\b""",
    re.IGNORECASE,
)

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
    price: str | None = None  # item price shown in a successful order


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
    text = text.replace("\x00", "")
    text = EMAIL_PATTERN.sub("[REDACTED_EMAIL]", text)
    text = CARD_FIELD_PATTERN.sub(r"\1[REDACTED_CARD]", text)
    text = CARD_NUMBER_PATTERN.sub("[REDACTED_CARD]", text)
    return text[:EXCERPT_CHARS]


def read_price(response: httpx.Response, product_id: str) -> str | None:
    """The price of the ordered product, as text such as "CAD 12.500000000"."""
    try:
        for entry in response.json()["items"]:
            if entry["item"]["productId"] == product_id:
                cost = entry["cost"]
                units = int(cost.get("units", 0))
                nanos = int(cost.get("nanos", 0))
                code = str(cost["currencyCode"])[:3]
                return f"{code} {units}.{nanos:09d}"
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    return None


def place_order(
    client: httpx.Client,
    base_url: str,
    product_id: str,
    person: dict,
    quantity: int = 1,
) -> OrderResult:
    currency = person["userCurrency"]
    user = str(uuid.uuid4())
    try:
        # The same three calls the load generator makes for one checkout.
        client.get(f"{base_url}/api/products/{product_id}")
        added = client.post(
            f"{base_url}/api/cart",
            json={
                "item": {"productId": product_id, "quantity": quantity},
                "userId": user,
            },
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
        return OrderResult(
            currency, "ok", code, "", "", read_price(response, product_id)
        )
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


def reference_price(
    base_url: str,
    product_id: str,
    people: list[dict] | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Price the non-USD shopper gets when nobody has ordered before them.

    Call this only on a freshly started checkout.
    """
    _, other = pick_people(people if people is not None else load_people())
    owned = client is None
    client = client or httpx.Client(timeout=REQUEST_TIMEOUT)
    try:
        order = place_order(client, base_url.rstrip("/"), product_id, other)
    finally:
        if owned:
            client.close()
    if order.outcome != "ok":
        raise ProbeError(
            f"the reference order did not succeed (status {order.status_code}). "
            f"{order.reason}".strip()
        )
    if order.price is None:
        raise ProbeError("the reference order response had no readable price")
    return order.price


def _evidence(orders: list[OrderResult]) -> dict:
    return {
        "orders": [
            {
                "currency": order.currency,
                "outcome": order.outcome,
                "status_code": order.status_code,
                "excerpt": order.excerpt,
                "reason": order.reason,
                "price": order.price,
            }
            for order in orders
        ]
    }


def evaluate(
    name: CheckName,
    orders: list[OrderResult],
    required_text: str | None = None,
    expected_price: str | None = None,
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
        succeeded = f"Both orders ({first.currency}, then {second.currency}) succeeded"
        if expected_price is None:
            return result("pass", f"{succeeded}.")
        if second.price is None:
            return result("error", "The second order response had no readable price.")
        if second.price != expected_price:
            return result(
                "fail",
                f"Wrong price: the second order showed {second.price}, but the same "
                f"order on a fresh checkout showed {expected_price}.",
            )
        return result("pass", f"{succeeded}, and the price was {second.price} as expected.")
    return result(
        "fail",
        f"The second order ({second.currency}) failed with status {second.status_code} "
        f"after a successful {first.currency} order.",
    )


def run_quantity_boundary_check(
    name: CheckName,
    base_url: str,
    product_id: str,
    people: list[dict] | None = None,
    client: httpx.Client | None = None,
) -> CheckResult:
    try:
        person, _ = pick_people(people if people is not None else load_people())
    except ProbeError as exc:
        return CheckResult(name=name, result="error", detail=f"Probe setup failed: {exc}")

    owned = client is None
    client = client or httpx.Client(timeout=REQUEST_TIMEOUT)
    base = base_url.rstrip("/")
    evidence: list[dict] = []

    def order(quantity: int) -> OrderResult:
        result = place_order(client, base, product_id, person, quantity)
        evidence.append(
            {
                "quantity": quantity,
                "outcome": result.outcome,
                "status_code": result.status_code,
                "excerpt": result.excerpt,
                "reason": result.reason,
            }
        )
        return result

    def check(result: str, detail: str) -> CheckResult:
        return CheckResult(
            name=name,
            result=result,
            detail=detail,
            evidence={"orders": evidence},
        )

    try:
        control = order(1)
        if control.outcome != "ok":
            return check(
                "error",
                "The control order (quantity 1) did not succeed; the boundary "
                f"probe is invalid. {control.reason}".strip(),
            )

        at_limit = order(10)
        if at_limit.outcome == "invalid":
            return check(
                "error",
                "The quantity-10 request could not be judged. "
                f"{at_limit.reason}".strip(),
            )

        if name == "reproduce_unpatched":
            if at_limit.outcome == "failed":
                return check(
                    "pass",
                    "The control order succeeded and quantity 10 failed on the "
                    "unpatched build.",
                )
            return check(
                "fail",
                "The control order succeeded, but quantity 10 also succeeded on "
                "the unpatched build; the boundary failure was not reproduced.",
            )

        if at_limit.outcome != "ok":
            return check(
                "fail",
                "Quantity 10 should succeed on the patched build, but checkout "
                f"returned status {at_limit.status_code}.",
            )

        over_limit = order(11)
        if over_limit.outcome == "invalid":
            return check(
                "error",
                "The quantity-11 request could not be judged. "
                f"{over_limit.reason}".strip(),
            )
        if over_limit.outcome == "failed":
            return check(
                "pass",
                "Quantity 10 succeeded and quantity 11 remained rejected.",
            )
        return check(
            "fail",
            "Quantity 11 succeeded; the maximum-quantity validation regressed.",
        )
    except ProbeError as exc:
        return check("error", f"The quantity probe could not run: {exc}")
    finally:
        if owned:
            client.close()


def run_check(
    name: CheckName,
    base_url: str,
    product_id: str,
    people: list[dict] | None = None,
    client: httpx.Client | None = None,
    required_text: str | None = None,
    expected_price: str | None = None,
    scenario: Literal["currency_cache", "quantity_boundary"] = "currency_cache",
) -> CheckResult:
    if scenario == "quantity_boundary":
        return run_quantity_boundary_check(
            name,
            base_url,
            product_id,
            people=people,
            client=client,
        )
    try:
        orders = run_sequence(base_url, product_id, people=people, client=client)
    except ProbeError as exc:
        return CheckResult(
            name=name, result="error", detail=f"The probe could not run: {exc}"[:500]
        )
    return evaluate(
        name, orders, required_text=required_text, expected_price=expected_price
    )