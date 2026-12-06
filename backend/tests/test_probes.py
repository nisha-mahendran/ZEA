import json

import httpx
import pytest

from app.probes import pick_people, run_check, run_sequence
from app.probes import place_order, run_quantity_boundary_check


PRODUCT_ID = "test-product"
BASE_URL = "http://sandbox.test/"


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=None):
        self.status_code = status_code
        self.text = text
        self._payload = {} if payload is None else payload

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, get_responses=None, post_responses=None):
        self.get_responses = iter(get_responses or [])
        self.post_responses = iter(post_responses or [])
        self.calls = []
        self.closed = False

    def get(self, url):
        self.calls.append(("GET", url, None))
        response = next(self.get_responses)
        if isinstance(response, Exception):
            raise response
        return response

    def post(self, url, json):
        self.calls.append(("POST", url, json))
        response = next(self.post_responses)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        self.closed = True


@pytest.fixture
def people():
    return [
        {
            "userCurrency": "CAD",
            "email": "cad.person@example.test",
            "creditCard": {"creditCardNumber": "TEST-CARD-CAD"},
        },
        {
            "userCurrency": "USD",
            "email": "usd.person@example.test",
            "creditCard": {"creditCardNumber": "TEST-CARD-USD"},
        },
    ]


def _two_order_client(first_checkout=None, second_checkout=None):
    return FakeClient(
        get_responses=[FakeResponse(), FakeResponse()],
        post_responses=[
            FakeResponse(201),
            first_checkout or FakeResponse(200),
            FakeResponse(201),
            second_checkout or FakeResponse(200),
        ],
    )


def test_pick_people_uses_first_usd_then_first_other_currency(people):
    usd, other = pick_people(people)

    assert usd["userCurrency"] == "USD"
    assert other["userCurrency"] == "CAD"


@pytest.mark.parametrize(
    "people",
    [
        [],
        [{"userCurrency": "USD"}],
        [{"userCurrency": "CAD"}],
    ],
)
def test_pick_people_requires_usd_and_another_currency(people):
    from app.probes import ProbeError

    with pytest.raises(ProbeError, match="need one person paying in USD"):
        pick_people(people)


def test_run_sequence_orders_usd_before_other_currency_and_matches_user_ids(people):
    client = _two_order_client()

    orders = run_sequence(BASE_URL, PRODUCT_ID, people=people, client=client)

    assert [order.currency for order in orders] == ["USD", "CAD"]
    assert [(method, url.rsplit("/", 1)[-1]) for method, url, _ in client.calls] == [
        ("GET", PRODUCT_ID),
        ("POST", "cart"),
        ("POST", "checkout"),
        ("GET", PRODUCT_ID),
        ("POST", "cart"),
        ("POST", "checkout"),
    ]
    first_cart, first_checkout = client.calls[1][2], client.calls[2][2]
    second_cart, second_checkout = client.calls[4][2], client.calls[5][2]
    assert first_cart["item"] == {"productId": PRODUCT_ID, "quantity": 1}
    assert first_cart["userId"] == first_checkout["userId"]
    assert second_cart["userId"] == second_checkout["userId"]
    assert first_cart["userId"] != second_cart["userId"]
    assert first_checkout["email"] == "usd.person@example.test"
    assert second_checkout["email"] == "cad.person@example.test"


def test_place_order_sends_requested_quantity_to_cart(people):
    client = FakeClient(
        get_responses=[FakeResponse()],
        post_responses=[FakeResponse(201), FakeResponse(200)],
    )

    order = place_order(client, BASE_URL, PRODUCT_ID, people[1], quantity=10)

    assert order.outcome == "ok"
    assert client.calls[1][2]["item"] == {"productId": PRODUCT_ID, "quantity": 10}


def _quantity_client(checkout_statuses):
    posts = []
    for status in checkout_statuses:
        posts.extend((FakeResponse(201), FakeResponse(status, "checkout failed")))
    return FakeClient(
        get_responses=[FakeResponse() for _ in checkout_statuses],
        post_responses=posts,
    )


def test_quantity_boundary_red_check_reproduces_quantity_ten_failure(people):
    client = _quantity_client([200, 500])

    check = run_quantity_boundary_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    assert check.result == "pass"
    assert [order["quantity"] for order in check.evidence["orders"]] == [1, 10]
    assert [call[2]["item"]["quantity"] for call in client.calls if call[0] == "POST" and call[1].endswith("/cart")] == [1, 10]


def test_quantity_boundary_green_check_requires_ten_success_and_eleven_failure(people):
    client = _quantity_client([200, 200, 500])

    check = run_quantity_boundary_check(
        "patched_scenario", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    assert check.result == "pass"
    assert [order["quantity"] for order in check.evidence["orders"]] == [1, 10, 11]


def test_quantity_boundary_green_check_fails_if_eleven_is_accepted(people):
    check = run_quantity_boundary_check(
        "patched_scenario",
        BASE_URL,
        PRODUCT_ID,
        people=people,
        client=_quantity_client([200, 200, 200]),
    )

    assert check.result == "fail"
    assert "Quantity 11 succeeded" in check.detail


def test_run_sequence_stops_if_first_cart_request_fails(people):
    client = FakeClient(
        get_responses=[FakeResponse()],
        post_responses=[FakeResponse(503)],
    )

    orders = run_sequence(BASE_URL, PRODUCT_ID, people=people, client=client)

    assert len(orders) == 1
    assert orders[0].outcome == "invalid"
    assert orders[0].status_code == 503
    assert [call[1].rsplit("/", 1)[-1] for call in client.calls] == [
        PRODUCT_ID,
        "cart",
    ]


def test_http_error_becomes_error_check_without_exposing_exception_text(people):
    client = FakeClient(
        get_responses=[httpx.ConnectError("synthetic transport detail")]
    )

    check = run_check(
        "reproduce_unpatched",
        BASE_URL,
        PRODUCT_ID,
        people=people,
        client=client,
    )

    assert check.result == "error"
    assert "ConnectError" in check.detail
    assert "synthetic transport detail" not in check.detail
    assert len(client.calls) == 1


def test_cart_client_error_is_invalid_not_a_reproduced_checkout_failure(people):
    client = FakeClient(
        get_responses=[FakeResponse()],
        post_responses=[FakeResponse(422, "cart rejected")],
    )

    check = run_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    assert check.result == "error"
    assert "first order" in check.detail
    assert len(client.calls) == 2


def test_second_order_server_failure_reproduces_expected_failure(people):
    client = _two_order_client(
        second_checkout=FakeResponse(500, "Generic checkout failure")
    )

    check = run_check(
        "reproduce_unpatched",
        BASE_URL,
        PRODUCT_ID,
        people=people,
        client=client,
        required_text="generic checkout failure",
    )

    assert check.result == "pass"
    assert check.evidence["orders"][1]["outcome"] == "failed"
    assert check.evidence["orders"][1]["status_code"] == 500


def test_red_check_fails_if_required_failure_text_is_not_present(people):
    client = _two_order_client(
        second_checkout=FakeResponse(500, "A different generic error")
    )

    check = run_check(
        "reproduce_unpatched",
        BASE_URL,
        PRODUCT_ID,
        people=people,
        client=client,
        required_text="expected generic error",
    )

    assert check.result == "fail"
    assert "not with the expected error text" in check.detail


def test_red_check_fails_when_both_orders_succeed(people):
    check = run_check(
        "reproduce_unpatched",
        BASE_URL,
        PRODUCT_ID,
        people=people,
        client=_two_order_client(),
    )

    assert check.result == "fail"
    assert "failure was not reproduced" in check.detail


def test_patched_check_fails_when_second_order_returns_server_error(people):
    client = _two_order_client(
        second_checkout=FakeResponse(500, "Generic checkout failure")
    )

    check = run_check(
        "patched_scenario", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    assert check.result == "fail"
    assert "second order" in check.detail


def test_unexpected_second_order_status_is_reported_as_error(people):
    client = _two_order_client(second_checkout=FakeResponse(422, "invalid request"))

    check = run_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    assert check.result == "error"
    assert "second order could not be judged" in check.detail


def test_failure_evidence_clips_excerpt_and_removes_null_characters(people):
    long_error = "generic failure\x00" + ("x" * 400)
    client = _two_order_client(second_checkout=FakeResponse(500, long_error))

    check = run_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )

    excerpt = check.evidence["orders"][1]["excerpt"]
    assert len(excerpt) == 300
    assert "\x00" not in excerpt


def test_evidence_does_not_store_request_bodies_or_shopper_data(people):
    client = _two_order_client(
        second_checkout=FakeResponse(500, "generic checkout failure")
    )

    check = run_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )
    serialized = json.dumps(check.evidence)

    assert "email" not in serialized
    assert "creditCard" not in serialized
    assert all(person["email"] not in serialized for person in people)
    assert all(
        person["creditCard"]["creditCardNumber"] not in serialized
        for person in people
    )


def test_failure_evidence_redacts_sensitive_text_echoed_by_checkout(people):
    echoed_data = "contact=person@example.test card=TEST-CARD-123"
    client = _two_order_client(second_checkout=FakeResponse(500, echoed_data))

    check = run_check(
        "reproduce_unpatched", BASE_URL, PRODUCT_ID, people=people, client=client
    )
    serialized = json.dumps(check.evidence)

    assert not any(
        marker in serialized
        for marker in ("person@example.test", "TEST-CARD-123")
    )
